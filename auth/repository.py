"""SQL for users. (The old password columns and tables stay in the schema, unused.)"""

from typing import Any

from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row

from core.db_pool import with_connection

User = dict[str, Any]

_USER_COLUMNS = "id, tenant_id, email, is_admin, session_version, created_at, last_login_at, zer0_sub, display_name"


@with_connection(autocommit=True)
def find_user_by_email(conn, email: str) -> User | None:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT {_USER_COLUMNS} FROM users WHERE lower(email) = lower(%s)", (email,))
        return cur.fetchone()


@with_connection(autocommit=True)
def find_user(conn, user_id: int) -> User | None:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT {_USER_COLUMNS} FROM users WHERE id = %s", (user_id,))
        return cur.fetchone()


@with_connection(autocommit=True)
def find_user_by_zer0_sub(conn, sub: str) -> User | None:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT {_USER_COLUMNS} FROM users WHERE zer0_sub = %s", (sub,))
        return cur.fetchone()


@with_connection
def set_zer0_staff(conn, user_id: int, sub: str, is_admin: bool) -> User | None:
    """Link the user to a Zer0 `sub` and set admin from the Zer0 role. A change of admin signs the user out of
    every other session (the session version goes up). None when the sub is linked to another user."""
    try:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "UPDATE users SET zer0_sub = %s, is_admin = %s, last_login_at = NOW(), "
                "session_version = session_version + CASE WHEN is_admin <> %s THEN 1 ELSE 0 END "
                f"WHERE id = %s RETURNING {_USER_COLUMNS}",
                (sub, is_admin, is_admin, user_id),
            )
            return cur.fetchone()
    except UniqueViolation:
        return None


@with_connection
def set_display_name(conn, user_id: int, display_name: str | None) -> User | None:
    """Store the user's display name (the Zer0 `name`); the updated user, or None when there is no such user."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"UPDATE users SET display_name = %s WHERE id = %s RETURNING {_USER_COLUMNS}", (display_name, user_id)
        )
        return cur.fetchone()


@with_connection
def create_user(conn, tenant_id: int, email: str, is_admin: bool = False) -> User | None:
    """The new user (no password: sign-in is through Zer0), or None when the email is taken."""
    try:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"INSERT INTO users (tenant_id, email, is_admin) VALUES (%s, %s, %s) RETURNING {_USER_COLUMNS}",
                (tenant_id, email, is_admin),
            )
            return cur.fetchone()
    except UniqueViolation:
        return None


@with_connection
def bump_session_version(conn, user_id: int) -> None:
    with conn.cursor() as cur:
        cur.execute("UPDATE users SET session_version = session_version + 1 WHERE id = %s", (user_id,))
