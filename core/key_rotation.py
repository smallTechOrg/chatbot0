"""
Re-encrypt every stored credential with the current CHATBOT0_SECRET_KEY.

Runs at startup while CHATBOT0_SECRET_KEY_PREVIOUS is set (see core/schema.py), and by hand with
scripts/reencrypt_secrets.py. For each encrypted column a value on the previous key is rewritten with the current
key, a value already on the current key is left alone (so running it again changes nothing), and a value neither
key opens is left as it is and counted. Only counts are logged, never a value.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from psycopg import sql

from core import crypto

logger = logging.getLogger(__name__)

# Every column that holds a crypto.encrypt value: (table, primary key, columns).
ENCRYPTED_COLUMNS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("whatsapp_connections", "id", ("access_token_enc", "app_secret_enc")),
    ("tenants", "id", ("slack_webhook_enc",)),
    ("ai_provider_settings", "id", ("api_key_enc",)),
)


@dataclass
class ColumnCounts:
    reencrypted: int = 0
    current: int = 0
    undecryptable: int = 0


def reencrypt_all(conn) -> dict[str, ColumnCounts]:
    """
    Rewrite, on *conn*, every stored value still on the previous key. Does not commit: the caller does. Rows are
    locked while they are rewritten, so two instances starting together do not both rewrite the same value.
    Returns {"table.column": ColumnCounts}.
    """
    results: dict[str, ColumnCounts] = {}
    select = "SELECT {key}, {col} FROM {table} WHERE {col} IS NOT NULL ORDER BY {key} FOR UPDATE"
    with conn.cursor() as cur:
        for table, key, columns in ENCRYPTED_COLUMNS:
            for column in columns:
                counts = ColumnCounts()
                cur.execute(
                    sql.SQL(select).format(
                        key=sql.Identifier(key), col=sql.Identifier(column), table=sql.Identifier(table)
                    )
                )
                for row_id, token in cur.fetchall():
                    try:
                        rewritten = crypto.reencrypt(token)
                    except crypto.InvalidToken:
                        counts.undecryptable += 1
                        continue
                    if rewritten is None:
                        counts.current += 1
                        continue
                    cur.execute(
                        sql.SQL("UPDATE {table} SET {col} = %s WHERE {key} = %s").format(
                            key=sql.Identifier(key), col=sql.Identifier(column), table=sql.Identifier(table)
                        ),
                        (rewritten, row_id),
                    )
                    counts.reencrypted += 1
                results[f"{table}.{column}"] = counts
    return results


def log_counts(results: dict[str, ColumnCounts]) -> None:
    for name, c in results.items():
        log = logger.warning if c.undecryptable else logger.info
        log(
            "[KEYS] %s: re-encrypted=%d already-current=%d undecryptable=%d",
            name,
            c.reencrypted,
            c.current,
            c.undecryptable,
        )


def reencrypt_on_startup(sync_connection) -> None:
    """The startup step: only while CHATBOT0_SECRET_KEY_PREVIOUS is set. Never raises (the app must still start)."""
    if not crypto.rotation_in_progress():
        return
    try:
        results = reencrypt_all(sync_connection)
        sync_connection.commit()
    except Exception as exc:
        sync_connection.rollback()
        # The exception type only: a database error could quote a value.
        logger.error("[KEYS] re-encryption with the current CHATBOT0_SECRET_KEY failed (%s)", type(exc).__name__)
        return
    log_counts(results)
