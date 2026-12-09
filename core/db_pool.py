"""
Shared PostgreSQL connection pool. All database access uses it, including
/health. The pool tests each connection before use, replaces old connections,
and retries when the database is not available.
"""

from __future__ import annotations

import atexit
import contextlib
import functools
import logging
import signal
import threading
import time
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg_pool import ConnectionPool

from core import config

logger = logging.getLogger(__name__)

# Settings come from core/config.py. This module does not read the environment.

# Retry these. The server stopped, restarted, or the pool gave no connection.
# All psycopg_pool errors are OperationalError subclasses. Do not retry a
# programming error: the same SQL fails again.
RETRYABLE_ERRORS = (psycopg.OperationalError, psycopg.InterfaceError)

# Do not retry our own timeouts. QueryCanceled (57014) means the database is
# slow. LockNotAvailable (55P03) means another process holds the lock. A retry
# adds load or waits again.
NON_RETRYABLE_ERRORS = (
    psycopg.errors.QueryCanceled,
    psycopg.errors.LockNotAvailable,
)


def _is_retryable(exc: BaseException) -> bool:
    return isinstance(exc, RETRYABLE_ERRORS) and not isinstance(exc, NON_RETRYABLE_ERRORS)


class DatabaseUnavailable(psycopg.OperationalError):
    """Raised when no working connection could be obtained after retrying."""


# ---------------------------------------------------------------------------
# Pool lifecycle
# ---------------------------------------------------------------------------

_pool: ConnectionPool | None = None
_pool_lock = threading.Lock()


def _on_reconnect_failed(pool: ConnectionPool) -> None:
    """Report a long outage. Do not fail without a message."""
    logger.error(
        f"Pool {pool.name!r} could not reconnect within {config.DB_RECONNECT_TIMEOUT}s. "
        "The app stays up and keeps retrying; /health reports the database as "
        "down until it succeeds."
    )


def _build_pool() -> ConnectionPool:
    pool = ConnectionPool(
        conninfo=config.DATABASE_URL,
        min_size=config.DB_POOL_MIN_SIZE,
        max_size=config.DB_POOL_MAX_SIZE,
        timeout=config.DB_POOL_TIMEOUT,
        max_idle=config.DB_POOL_MAX_IDLE,
        max_lifetime=config.DB_POOL_MAX_LIFETIME,
        reconnect_timeout=config.DB_RECONNECT_TIMEOUT,
        reconnect_failed=_on_reconnect_failed,
        # Test the connection on checkout, and replace one that a restart
        # killed. This is how the pool recovers: no timer polls it.
        check=ConnectionPool.check_connection,
        kwargs={
            "connect_timeout": config.DB_CONNECT_TIMEOUT,
            "application_name": config.DB_APPLICATION_NAME,
            # Server limits for one query and one transaction.
            "options": (
                f"-c statement_timeout={config.DB_STATEMENT_TIMEOUT_MS} "
                f"-c lock_timeout={config.DB_LOCK_TIMEOUT_MS} "
                f"-c idle_in_transaction_session_timeout={config.DB_IDLE_TX_TIMEOUT_MS}"
            ),
            # Kernel limits, for a server that stops to answer.
            "keepalives": 1,
            "keepalives_idle": config.DB_KEEPALIVES_IDLE,
            "keepalives_interval": config.DB_KEEPALIVES_INTERVAL,
            "keepalives_count": config.DB_KEEPALIVES_COUNT,
            "tcp_user_timeout": config.DB_TCP_USER_TIMEOUT_MS,
        },
        name="chatdb",
        open=False,
    )
    # wait=False: the app must start when the database is down. /health then
    # reports the fault.
    pool.open(wait=False)
    logger.info(
        f"Database pool opened (min={config.DB_POOL_MIN_SIZE} max={config.DB_POOL_MAX_SIZE} "
        f"timeout={config.DB_POOL_TIMEOUT}s)"
    )
    return pool


def get_pool() -> ConnectionPool:
    """Return the process-wide pool, creating it on first use."""
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = _build_pool()
    return _pool


def _take_pool() -> ConnectionPool | None:
    """Detach the current pool, if any, so it can be closed exactly once."""
    global _pool
    with _pool_lock:
        pool, _pool = _pool, None
    return pool


def close_pool() -> None:
    """Close the pool and all its connections. Safe to call more than once."""
    pool = _take_pool()
    if pool is not None:
        pool.close()
        logger.info("Database pool closed")


def _close_pool_at_exit() -> None:
    """Release the connections. Silent: the output stream can be closed."""
    pool = _take_pool()
    if pool is not None:
        pool.close()


def _handle_sigterm(signum, frame):
    """
    Close the pool when the app is stopped. Python does not run atexit
    handlers on SIGTERM. SIGINT needs no handler.
    """
    _close_pool_at_exit()
    raise SystemExit(128 + signum)


atexit.register(_close_pool_at_exit)

with contextlib.suppress(ValueError, OSError):  # not the main thread
    signal.signal(signal.SIGTERM, _handle_sigterm)


# ---------------------------------------------------------------------------
# Borrowing a connection
# ---------------------------------------------------------------------------

# A request must not take a second connection while it holds the first. With
# two connections, two such requests wait for each other. The test uses this
# counter: the most connections one thread held at the same moment.
_held = threading.local()
max_borrow_depth_seen = 0


def held_connections() -> int:
    """How many pooled connections the calling thread holds right now (0 or 1 unless something nests)."""
    return getattr(_held, "value", 0)


def _hold(pool: ConnectionPool, attempts: int, timeout: float | None) -> psycopg.Connection:
    """Take a connection and count it against the calling thread."""
    global max_borrow_depth_seen
    conn = _getconn_with_retry(pool, attempts, timeout)
    depth = held_connections() + 1
    _held.value = depth
    max_borrow_depth_seen = max(max_borrow_depth_seen, depth)
    if depth > 1:
        logger.warning(
            "Nested database connection (depth %d) in thread %r. With max_size=%d this risks deadlocking under "
            "concurrency: finish the outer query and release before borrowing again.\n%s",
            depth,
            threading.current_thread().name,
            config.DB_POOL_MAX_SIZE,
            "".join(traceback.format_stack()),
        )
    return conn


def _give_back(pool: ConnectionPool, conn: psycopg.Connection) -> None:
    """Return a connection (putconn rolls back an open transaction and discards a broken connection)."""
    _held.value = held_connections() - 1
    pool.putconn(conn)


class _Scope:
    """The one connection a `connection_scope` block shares, taken on first use."""

    def __init__(self, pool: ConnectionPool) -> None:
        self.pool = pool
        self.conn: psycopg.Connection | None = None
        self.busy = False  # a get_connection block is using it right now

    def drop(self) -> None:
        if self.conn is not None:
            conn, self.conn = self.conn, None
            _give_back(self.pool, conn)


_scope = threading.local()


def _current_scope() -> _Scope | None:
    return getattr(_scope, "value", None)


@contextmanager
def connection_scope() -> Iterator[None]:
    """
    Share one pooled connection between every get_connection / run_with_retry /
    @with_connection call of this thread inside the block, instead of taking
    and checking a connection for each one. Each call is still its own
    transaction (committed or rolled back when it ends); only the connection
    is shared. The connection is taken on first use and returned at the end.

    A remote call (Meta's Graph API, ...) inside the block must go through
    `released()`, which hands the connection back for its duration: a request
    never holds a connection across a network call. whatsapp.client does this
    for every Graph call. Nested scopes are one scope. Also usable as a
    decorator.
    """
    if _current_scope() is not None:
        yield
        return
    scope = _Scope(get_pool())
    _scope.value = scope
    try:
        yield
    finally:
        _scope.value = None
        scope.drop()


@contextmanager
def released() -> Iterator[None]:
    """
    Give the scope's connection back to the pool for the duration of the
    block (a remote call), so other requests can use it. The next query
    takes one again. Outside a scope, or while a query block is open (a bug
    of its own), it changes nothing.
    """
    scope = _current_scope()
    if scope is not None and not scope.busy:
        scope.drop()
    yield


def _rollback_quietly(conn: psycopg.Connection) -> None:
    """Roll back without masking the error that got us here."""
    with contextlib.suppress(Exception):  # the connection may already be gone
        conn.rollback()


def _getconn_with_retry(
    pool: ConnectionPool,
    attempts: int,
    timeout: float | None = None,
) -> psycopg.Connection:
    """Take a connection from the pool, retrying while the database is away."""
    delay = config.DB_RETRY_BASE_DELAY
    last_error: BaseException | None = None

    for attempt in range(1, attempts + 1):
        try:
            return pool.getconn(timeout=timeout)
        except RETRYABLE_ERRORS as exc:
            if not _is_retryable(exc):
                raise
            last_error = exc
            if attempt == attempts:
                break
            logger.warning(f"Database unreachable (attempt {attempt}/{attempts}): {exc} -- retrying in {delay:.1f}s")
            time.sleep(delay)
            delay = min(delay * 2, config.DB_RETRY_MAX_DELAY)

    raise DatabaseUnavailable(f"No database connection after {attempts} attempt(s): {last_error}") from last_error


@contextmanager
def _transaction(conn: psycopg.Connection, autocommit: bool) -> Iterator[psycopg.Connection]:
    """
    One unit of work: commit on success, roll back on an error. With
    autocommit each statement commits by itself and no BEGIN / COMMIT round
    trips are spent: only for a block that reads, or runs one statement.
    """
    if autocommit:
        conn.autocommit = True  # client-side only; the connection is idle here
    try:
        yield conn
    except Exception:
        _rollback_quietly(conn)
        raise
    else:
        try:
            conn.commit()  # nothing to send in autocommit
        except Exception:
            _rollback_quietly(conn)
            raise
    finally:
        if autocommit:
            with contextlib.suppress(Exception):  # a broken connection is discarded anyway
                conn.autocommit = False


@contextmanager
def get_connection(
    *,
    attempts: int | None = None,
    timeout: float | None = None,
    autocommit: bool = False,
) -> Iterator[psycopg.Connection]:
    """
    Take one connection from the pool. Commit on success, roll back on an
    error, then return the connection. This retries only the request for a
    connection. Use run_with_retry to retry the operation.

    Inside a `connection_scope` the scope's connection is used (and kept).
    `autocommit`: see _transaction.
    """
    attempts = config.DB_RETRY_ATTEMPTS if attempts is None else attempts
    scope = _current_scope()
    if scope is not None and not scope.busy:
        if scope.conn is None:
            scope.conn = _hold(scope.pool, attempts, timeout)
        scope.busy = True
        try:
            with _transaction(scope.conn, autocommit) as conn:
                yield conn
        except RETRYABLE_ERRORS:
            scope.drop()  # lost: the next call (or a retry) takes a fresh one
            raise
        finally:
            scope.busy = False
        return

    pool = get_pool()
    conn = _hold(pool, attempts, timeout)
    try:
        with _transaction(conn, autocommit):
            yield conn
    finally:
        # putconn discards a connection that it cannot reset.
        _give_back(pool, conn)


def run_with_retry[T](
    operation: Callable[[psycopg.Connection], T],
    *,
    attempts: int | None = None,
    timeout: float | None = None,
    label: str | None = None,
    autocommit: bool = False,
) -> T:
    """
    Run operation(conn) on a pooled connection. Retry on a new connection if
    the connection fails. operation must be safe to run two times.
    """
    attempts = config.DB_RETRY_ATTEMPTS if attempts is None else attempts
    what = label or getattr(operation, "__name__", "database operation")
    delay = config.DB_RETRY_BASE_DELAY
    last_error: BaseException | None = None

    for attempt in range(1, attempts + 1):
        try:
            # attempts=1: this loop applies the delay.
            with get_connection(attempts=1, timeout=timeout, autocommit=autocommit) as conn:
                return operation(conn)
        except RETRYABLE_ERRORS as exc:
            if not _is_retryable(exc):
                raise
            last_error = exc
            if attempt == attempts:
                break
            logger.error(
                f"{what} failed on a lost connection (attempt {attempt}/{attempts}): {exc} -- retrying in {delay:.1f}s"
            )
            time.sleep(delay)
            delay = min(delay * 2, config.DB_RETRY_MAX_DELAY)

    raise DatabaseUnavailable(f"{what} failed after {attempts} attempt(s): {last_error}") from last_error


def with_connection(fn: Callable[..., Any] | None = None, *, autocommit: bool = False) -> Any:
    """
    Give a function a pooled connection as the first argument, with retry. For
    a method, use run_with_retry: this decorator puts the connection before
    self. `@with_connection(autocommit=True)` for a function that only reads or
    runs a single statement (saves the BEGIN and COMMIT round trips).
    """

    def decorate[T](f: Callable[..., T]) -> Callable[..., T]:
        @functools.wraps(f)
        def wrapper(*args: Any, **kwargs: Any) -> T:
            return run_with_retry(
                lambda conn: f(conn, *args, **kwargs),
                label=f.__qualname__,
                autocommit=autocommit,
            )

        return wrapper

    return decorate(fn) if fn is not None else decorate
