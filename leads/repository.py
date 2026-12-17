"""SQL for leads (chat_info): list for the dashboard, update status, remarks, activity and contact details."""

import logging
from http import HTTPStatus
from typing import Any

from psycopg import sql
from psycopg.rows import dict_row

from core import config
from core.db_pool import with_connection

logger = logging.getLogger(__name__)


@with_connection
def _select_chat_info(conn) -> list[dict[str, Any]]:
    # Only chats where the visitor wrote at least one message. Opening the
    # widget saves the intro message, and the periodic summary then makes a
    # chat_info row for that session; those rows are not leads.
    query = sql.SQL("""
            SELECT
                session_id,
                COALESCE(contact_name, '') as name,
                COALESCE(email, '') as email,
                COALESCE(mobile, '') as mobile_number,
                COALESCE(country, '') as country,
                COALESCE(status, 'OPEN') as status,
                COALESCE(remarks, '') as remarks,
                COALESCE(summary, '') as summary,
                COALESCE(summary_update, '') as summary_update,
                summary_update_at,
                COALESCE(domain) as domain,
                COALESCE(channel, 'web') as channel,
                COALESCE(created_at) as time
            FROM chat_info
            WHERE is_active is TRUE
              AND EXISTS (
                  SELECT 1 FROM {table} h
                  WHERE h.session_id::text = chat_info.session_id
                    AND h.message->>'type' = 'human'
              )
            ORDER BY created_at DESC;
        """).format(table=sql.Identifier(config.table_name))
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(query)
        return cur.fetchall()


def get_all_chat_info() -> tuple[list[dict[str, Any]], HTTPStatus]:
    """
    Retrieve all stored chat info records.
    """
    try:
        return _select_chat_info(), HTTPStatus.OK

    except Exception:
        logger.exception("Error fetching chat-info")
        raise


@with_connection
def update_contact_info(
    conn,
    session_id: str,
    name: str | None = None,
    email: str | None = None,
    mobile: str | None = None,
    country: str | None = None,
):
    """Update the contact details for a session in chat_info."""
    try:
        with conn.cursor() as cur:
            # The column is contact_name. It read "name" before, so this
            # statement always failed.
            update_query = """
                UPDATE chat_info
                SET
                    contact_name = COALESCE(%s, contact_name),
                    email        = COALESCE(%s, email),
                    mobile       = COALESCE(%s, mobile),
                    country      = COALESCE(%s, country)
                WHERE session_id = %s
                RETURNING *;
            """

            cur.execute(update_query, (name, email, mobile, country, session_id))
            updated_row = cur.fetchone()

            given = {"name": name, "email": email, "mobile": mobile, "country": country}
            changed = ", ".join(field for field, value in given.items() if value) or "no new info"
            logger.info("[DATABASE] Contact updated for session %s: %s", session_id, changed)
            return bool(updated_row)

    except Exception as e:
        logger.error(f"[DATABASE ERROR] Failed to update contact for {session_id}: {e!s}")
        raise


@with_connection
def update_chat_info(
    conn,
    session_id: str,
    status: str | None = None,
    remarks: str | None = None,
    is_active: bool | None = None,
):
    """
    Insert or update a row in chat_info and return the updated row.
    """
    try:
        with conn.cursor() as cur:
            update_query = """
                UPDATE chat_info
                SET
                    status = COALESCE(%s, status),
                    remarks = COALESCE(%s, remarks),
                    is_active = COALESCE(%s, is_active)
                WHERE session_id = %s
                RETURNING *;
            """

            cur.execute(update_query, (status, remarks, is_active, session_id))

            updated_row = cur.fetchone()

            # Log what was updated
            given = {"status": status, "remarks": remarks, "is_active": is_active}
            changed = ", ".join(field for field, value in given.items() if value is not None) or "no new info"
            logger.info("[DATABASE] Info updated for session %s: %s", session_id, changed)
            return bool(updated_row)

    except Exception as e:
        logger.error(f"[DATABASE ERROR] Failed to update lead for {session_id}: {e!s}")
        raise


@with_connection
def append_remark(conn, session_id: str, note: str, max_chars: int) -> bool:
    """Add `note` to the end of a lead's remarks (a blank line between), in one statement so two notes never
    overwrite each other. False when there is no such lead or the remarks would exceed `max_chars`."""
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE chat_info
            SET remarks = CASE WHEN COALESCE(remarks, '') = '' THEN %(note)s
                               ELSE remarks || E'\\n\\n' || %(note)s END
            WHERE session_id = %(session)s
              AND char_length(COALESCE(remarks, '')) + 2 + char_length(%(note)s) <= %(max)s
            RETURNING 1;
            """,
            {"note": note, "session": session_id, "max": max_chars},
        )
        updated = cur.fetchone() is not None
    logger.info("[DATABASE] Note added for session %s: %s", session_id, updated)
    return updated


# -- tenant-scoped reads (the /api/leads* endpoints) ------------------------------------------------------


@with_connection
def list_leads(conn, tenant_id: int | None = None) -> list[dict[str, Any]]:
    """Leads of one tenant (None: every tenant), each with its tenant's name. Same rows as the legacy list."""
    query = sql.SQL("""
            SELECT
                chat_info.session_id,
                COALESCE(chat_info.contact_name, '') as name,
                COALESCE(email, '') as email,
                COALESCE(mobile, '') as mobile_number,
                COALESCE(country, '') as country,
                COALESCE(status, 'OPEN') as status,
                COALESCE(remarks, '') as remarks,
                COALESCE(summary, '') as summary,
                COALESCE(summary_update, '') as summary_update,
                summary_update_at,
                chat_info.domain,
                COALESCE(chat_info.channel, 'web') as channel,
                chat_info.created_at as time,
                (SELECT d.tenant_id FROM domains d WHERE d.key = chat_info.domain ORDER BY d.id LIMIT 1) AS tenant_id,
                (SELECT t.name FROM domains d JOIN tenants t ON t.id = d.tenant_id
                  WHERE d.key = chat_info.domain ORDER BY d.id LIMIT 1) AS tenant,
                c.id AS conversation_id,
                COALESCE(c.last_message_at, chat_info.created_at) AS last_message_at,
                COALESCE(c.needs_reply, FALSE) AS needs_reply,
                c.handoff_requested_at,
                c.suspected_bot_at,
                COALESCE(c.mode, 'bot') AS mode,
                (c.archived_at IS NOT NULL) AS archived
            FROM chat_info
            LEFT JOIN wa_conversations c ON c.session_id = chat_info.session_id
            WHERE is_active is TRUE
              AND chat_info.deleted_at IS NULL
              AND c.deleted_at IS NULL
              AND (%(tenant)s::int IS NULL
                   OR chat_info.domain IN (SELECT key FROM domains WHERE tenant_id = %(tenant)s::int))
              AND EXISTS (
                  SELECT 1 FROM {table} h
                  WHERE h.session_id::text = chat_info.session_id
                    AND h.message->>'type' = 'human'
              )
            ORDER BY COALESCE(c.last_message_at, chat_info.created_at) DESC, chat_info.created_at DESC;
        """).format(table=sql.Identifier(config.table_name))
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(query, {"tenant": tenant_id})
        return cur.fetchall()


@with_connection
def find_lead_owner(conn, session_id: str) -> dict[str, Any] | None:
    """{"tenant_id": int | None} for an existing lead (None tenant: its domain has no tenant); None if no such lead."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT (SELECT d.tenant_id FROM domains d WHERE d.key = c.domain ORDER BY d.id LIMIT 1) AS tenant_id "
            "FROM chat_info c WHERE c.session_id = %s",
            (session_id,),
        )
        return cur.fetchone()


# -- read-only queries for the MCP server (mcp_server/) ----------------------------------------------------

# A lead is a chat_info row whose visitor wrote at least one message (same rule as the lists above).
_LEAD_FILTER = """
    is_active is TRUE
    AND deleted_at IS NULL
    AND (%(domain)s::text IS NULL OR domain = %(domain)s::text)
    AND (%(status)s::text IS NULL OR COALESCE(status, 'OPEN') = %(status)s::text)
    AND (%(since)s::timestamptz IS NULL OR created_at >= %(since)s::timestamptz)
    AND (%(until)s::timestamptz IS NULL OR created_at < %(until)s::timestamptz)
    AND EXISTS (
        SELECT 1 FROM {table} h
        WHERE h.session_id::text = chat_info.session_id
          AND h.message->>'type' = 'human'
    )
"""

_LEAD_COLUMNS = """
    session_id,
    COALESCE(contact_name, '') AS name,
    COALESCE(email, '') AS email,
    COALESCE(mobile, '') AS mobile_number,
    COALESCE(country, '') AS country,
    COALESCE(status, 'OPEN') AS status,
    COALESCE(summary, '') AS summary,
    domain,
    COALESCE(channel, 'web') AS channel,
    created_at AS time
"""


def _lead_params(domain=None, since=None, until=None, status=None) -> dict[str, Any]:
    return {"domain": domain, "since": since, "until": until, "status": status}


@with_connection
def recent_leads(
    conn, domain: str | None, since, until, limit: int, status: str | None = None
) -> tuple[int, list[dict[str, Any]]]:
    """(all matching leads, the newest `limit` of them newest first): leads optionally of one domain key or status,
    created in [since, until)."""
    query = sql.SQL(
        "SELECT "
        + _LEAD_COLUMNS
        + ", COUNT(*) OVER () AS total_matches FROM chat_info WHERE "
        + _LEAD_FILTER
        + " ORDER BY created_at DESC LIMIT %(limit)s"
    ).format(table=sql.Identifier(config.table_name))
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(query, {**_lead_params(domain, since, until, status), "limit": limit})
        rows = cur.fetchall()
    total = rows[0]["total_matches"] if rows else 0
    for row in rows:
        del row["total_matches"]
    return total, rows


@with_connection
def lead_counts(conn, domain: str | None, since, until, status: str | None = None) -> dict[str, Any]:
    """Counts of leads (same filter as recent_leads): total, per domain, per status and per day (newest 31 days)."""
    where = sql.SQL(_LEAD_FILTER).format(table=sql.Identifier(config.table_name))
    params = _lead_params(domain, since, until, status)

    def grouped(expr: str, order: str, limit: int) -> sql.Composed:
        head = sql.SQL(f"SELECT {expr} AS k, COUNT(*) AS n FROM chat_info WHERE ")
        return head + where + sql.SQL(f" GROUP BY k ORDER BY {order} LIMIT {limit}")

    out: dict[str, Any] = {}
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql.SQL("SELECT COUNT(*) AS n FROM chat_info WHERE ") + where, params)
        out["total"] = cur.fetchone()["n"]
        for name, expr, order, limit in (
            ("by_domain", "COALESCE(domain, '')", "n DESC, k", 200),
            ("by_status", "COALESCE(status, 'OPEN')", "n DESC, k", 50),
            ("by_day", "created_at::date::text", "k DESC", 31),
        ):
            cur.execute(grouped(expr, order, limit), params)
            out[name] = {row["k"]: row["n"] for row in cur.fetchall()}
    return out


@with_connection
def find_lead(conn, session_id: str) -> dict[str, Any] | None:
    """One lead by session id (same columns and rule as recent_leads, plus summary_generated_at); None if absent."""
    query = sql.SQL(
        "SELECT "
        + _LEAD_COLUMNS
        + ", summary_generated_at FROM chat_info WHERE session_id = %(session)s AND "
        + _LEAD_FILTER
        + " LIMIT 1"
    ).format(table=sql.Identifier(config.table_name))
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(query, {**_lead_params(), "session": session_id})
        return cur.fetchone()


@with_connection
def transcript(conn, session_id: str, limit: int) -> tuple[int, list[dict[str, Any]]]:
    """(stored message count, the oldest `limit` messages as {type, content, time}) of one session, oldest first.

    `session_id` must be a UUID (the history table's column type). Read-only.
    """
    table = sql.Identifier(config.table_name)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql.SQL("SELECT COUNT(*) AS n FROM {} WHERE session_id = %s::uuid").format(table), (session_id,))
        total = cur.fetchone()["n"]
        cur.execute(
            sql.SQL(
                "SELECT message->>'type' AS type, COALESCE(message->'data'->>'content', '') AS content, "
                "created_at AS time FROM {} WHERE session_id = %s::uuid ORDER BY id LIMIT %s"
            ).format(table),
            (session_id, limit),
        )
        return total, cur.fetchall()


@with_connection
def chat_activity(conn, domain: str | None, since, until) -> list[dict[str, Any]]:
    """Per domain key, for the leads of recent_leads' filter (conversations started in [since, until)):
    conversations, those with a stored email or phone, and their stored messages (all, and the visitor's).
    Most conversations first. Counts only: no personal data.
    """
    query = sql.SQL(
        """
        WITH l AS (
            SELECT session_id, COALESCE(domain, '') AS domain,
                   (COALESCE(email, '') <> '' OR COALESCE(mobile, '') <> '') AS has_contact
            FROM chat_info
            WHERE """
        + _LEAD_FILTER
        + """
        ), m AS (
            SELECT h.session_id::text AS session_id,
                   COUNT(*) AS messages,
                   COUNT(*) FILTER (WHERE h.message->>'type' = 'human') AS visitor_messages
            FROM {table} h
            WHERE h.session_id::text IN (SELECT session_id FROM l)
            GROUP BY 1
        )
        SELECT l.domain,
               COUNT(*) AS conversations,
               COUNT(*) FILTER (WHERE l.has_contact) AS leads_with_contact,
               COALESCE(SUM(m.messages), 0)::bigint AS messages,
               COALESCE(SUM(m.visitor_messages), 0)::bigint AS visitor_messages
        FROM l LEFT JOIN m USING (session_id)
        GROUP BY l.domain
        ORDER BY conversations DESC, l.domain;
        """
    ).format(table=sql.Identifier(config.table_name))
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(query, _lead_params(domain, since, until))
        return cur.fetchall()
