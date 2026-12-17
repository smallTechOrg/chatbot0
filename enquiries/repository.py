"""
All SQL of enquiries (chat_info rows marked as enquiries): the Overview list and stats, the manual changes (one
transaction each, rows locked in id order), the AI's classification, contact details, the quiet-for-30-days archive
rule and the history. Nothing here calls the LLM, and no connection is held across such a call.

A tenant owns a chat through chat_info.domain IN (SELECT key FROM domains WHERE tenant_id = ...). `tenant_id` None
means every tenant (admins); NO_TENANT matches nothing.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg.rows import dict_row

from core import config
from core.db_pool import with_connection
from enquiries import rules
from inbox import repository as inbox_repository

NO_TENANT = -1

#: Whether a visitor wrote in the chat: the conversation says so, and a chat that has no conversation yet falls back
#: to its stored history (same rule as the old leads list).
_VISITOR_WROTE = """(c.last_inbound_at IS NOT NULL OR (c.id IS NULL AND EXISTS (
    SELECT 1 FROM {history} h WHERE h.session_id::text = ci.session_id AND h.message->>'type' = 'human')))"""

#: Needs a person right now, by chat state or by the AI's action line.
_ATTENTION = "(COALESCE(c.needs_reply, FALSE) OR COALESCE(ci.action_needed, '') <> '')"

_COLUMNS = """
    ci.session_id, ci.id AS ci_id, ci.domain AS site, ci.created_at,
    COALESCE(NULLIF(btrim(ci.contact_name), ''), NULLIF(btrim(c.contact_name), ''), '') AS name,
    COALESCE(ci.email, '') AS email,
    COALESCE(NULLIF(ci.mobile, ''), CASE WHEN c.channel = 'whatsapp' THEN c.wa_id END, '') AS mobile,
    COALESCE(ci.country, '') AS country,
    COALESCE(c.channel, ci.channel, 'web') AS channel,
    COALESCE(c.last_message_at, ci.created_at) AS last_activity,
    COALESCE(ci.summary, '') AS summary,
    COALESCE(ci.summary_update, '') AS summary_update, ci.summary_update_at,
    COALESCE(ci.remarks, '') AS notes, ci.status,
    ci.is_enquiry, ci.enquiry_source,
    COALESCE(ci.enquiry_state, CASE WHEN ci.status = 'CLOSED' THEN 'closed' ELSE 'open' END) AS state,
    ci.state_source, COALESCE(ci.action_needed, '') AS action_needed, ci.action_at,
    (ci.classified_at IS NOT NULL) AS classified,
    c.id AS conversation_id, COALESCE(c.mode, 'bot') AS mode, COALESCE(c.needs_reply, FALSE) AS needs_reply,
    c.handoff_requested_at, c.suspected_bot_at, c.last_inbound_at, c.last_message_sender,
    (c.archived_at IS NOT NULL) AS chat_archived,
    (SELECT t.name FROM domains d JOIN tenants t ON t.id = d.tenant_id
      WHERE d.key = ci.domain ORDER BY d.id LIMIT 1) AS tenant
"""

_FROM = "FROM chat_info ci LEFT JOIN wa_conversations c ON c.session_id = ci.session_id"


def _visitor_wrote() -> str:
    return _VISITOR_WROTE.format(history='"' + config.table_name.replace('"', '""') + '"')


@dataclass(frozen=True)
class Filters:
    state: str = "open"  # open | closed | archived | not
    attention: bool = False  # only open enquiries that need a person
    channel: str | None = None  # whatsapp | web
    site: str | None = None  # a domain key
    date_from: datetime | None = None  # last activity >= date_from
    date_to: datetime | None = None  # last activity < date_to
    q: str = ""


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _where(tenant_id: int | None, f: Filters | None, params: dict[str, Any]) -> list[str]:
    """The clauses every read shares: not deleted, a visitor wrote, the tenant, then the filters."""
    clauses = ["ci.deleted_at IS NULL", "ci.is_active IS TRUE", "c.deleted_at IS NULL", _visitor_wrote()]
    params["tenant"] = tenant_id
    clauses.append(
        "(%(tenant)s::int IS NULL OR ci.domain IN (SELECT key FROM domains WHERE tenant_id = %(tenant)s::int))"
    )
    if f is None:
        return clauses
    if f.state == "not":
        clauses.append("ci.is_enquiry IS FALSE")
    else:
        params["state"] = "open" if f.attention else f.state
        clauses.append("ci.is_enquiry IS NOT FALSE AND ci.enquiry_state = %(state)s")
    if f.attention:
        clauses.append(_ATTENTION)
    if f.channel:
        params["channel"] = f.channel
        clauses.append("COALESCE(c.channel, ci.channel, 'web') = %(channel)s")
    if f.site:
        params["site"] = f.site
        clauses.append("ci.domain = %(site)s")
    if f.date_from:
        params["date_from"] = f.date_from
        clauses.append("COALESCE(c.last_message_at, ci.created_at) >= %(date_from)s")
    if f.date_to:
        params["date_to"] = f.date_to
        clauses.append("COALESCE(c.last_message_at, ci.created_at) < %(date_to)s")
    if f.q:
        params["q"] = f"%{_escape_like(f.q)}%"
        clauses.append(
            "(ci.contact_name ILIKE %(q)s OR c.contact_name ILIKE %(q)s OR ci.email ILIKE %(q)s "
            "OR ci.mobile ILIKE %(q)s OR c.wa_id ILIKE %(q)s OR ci.summary ILIKE %(q)s)"
        )
    return clauses


# -- reads -----------------------------------------------------------------------------------------------------


@with_connection(autocommit=True)
def list_enquiries(
    conn, tenant_id: int | None, f: Filters, after: tuple[datetime, int] | None, limit: int
) -> list[dict[str, Any]]:
    """Enquiries newest activity first, keyset-paged: `after` is (last_activity, chat_info id) of the last row seen."""
    params: dict[str, Any] = {"limit": limit}
    clauses = _where(tenant_id, f, params)
    if after is not None:
        params["after_at"], params["after_id"] = after
        clauses.append(
            "(COALESCE(c.last_message_at, ci.created_at), ci.id) < (%(after_at)s::timestamptz, %(after_id)s)"
        )
    query = (
        f"SELECT {_COLUMNS} {_FROM} WHERE {' AND '.join(clauses)} "
        "ORDER BY COALESCE(c.last_message_at, ci.created_at) DESC, ci.id DESC LIMIT %(limit)s"
    )
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(query, params)
        return cur.fetchall()


@with_connection(autocommit=True)
def get_enquiry(conn, tenant_id: int | None, session_id: str) -> dict[str, Any] | None:
    """One enquiry (any state, enquiry or not) the tenant may see; None when there is none."""
    params: dict[str, Any] = {"session": session_id}
    clauses = [*_where(tenant_id, None, params), "ci.session_id = %(session)s"]
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT {_COLUMNS} {_FROM} WHERE {' AND '.join(clauses)}", params)
        return cur.fetchone()


@with_connection(autocommit=True)
def stats(conn, tenant_id: int | None, timezone: str) -> dict[str, int]:
    """Counts for the Overview: per state (and "not" enquiries), open ones needing action, and chats started today."""
    params: dict[str, Any] = {"tz": timezone}
    clauses = _where(tenant_id, None, params)
    enquiry = "ci.is_enquiry IS NOT FALSE"
    query = f"""
        SELECT
            COUNT(*) FILTER (WHERE {enquiry} AND ci.enquiry_state = 'open') AS open,
            COUNT(*) FILTER (WHERE {enquiry} AND ci.enquiry_state = 'closed') AS closed,
            COUNT(*) FILTER (WHERE {enquiry} AND ci.enquiry_state = 'archived') AS archived,
            COUNT(*) FILTER (WHERE ci.is_enquiry IS FALSE) AS not_enquiry,
            COUNT(*) FILTER (WHERE {enquiry} AND ci.enquiry_state = 'open' AND {_ATTENTION}) AS needing_action,
            COUNT(*) FILTER (
                WHERE ci.created_at >= date_trunc('day', NOW() AT TIME ZONE %(tz)s) AT TIME ZONE %(tz)s
            ) AS new_today
        {_FROM} WHERE {" AND ".join(clauses)}
    """
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(query, params)
        return cur.fetchone()


@with_connection(autocommit=True)
def events(conn, session_id: str, limit: int = 100) -> list[dict[str, Any]]:
    """The history of one enquiry, newest first, with who did it (user_id NULL: the AI or a rule)."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT e.id, e.kind, e.from_value, e.to_value, e.user_id, e.created_at,
                   COALESCE(u.display_name, u.email) AS user_name
            FROM enquiry_events e LEFT JOIN users u ON u.id = e.user_id
            WHERE e.session_id = %s ORDER BY e.id DESC LIMIT %s
            """,
            (session_id, limit),
        )
        return cur.fetchall()


# -- manual changes ---------------------------------------------------------------------------------------------

_TARGET_STATE = {"open": "open", "close": "closed", "archive": "archived"}
MANUAL_ACTIONS = (*_TARGET_STATE, "delete", "not_enquiry", "mark_enquiry")


def _lock(cur, tenant_id: int | None, session_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Lock the visible enquiries among *session_ids*, in id order (two bulk calls cannot deadlock)."""
    cur.execute(
        """
        SELECT ci.session_id, ci.is_enquiry, ci.enquiry_source, ci.state_source, ci.status,
               COALESCE(ci.enquiry_state, CASE WHEN ci.status = 'CLOSED' THEN 'closed' ELSE 'open' END) AS state
        FROM chat_info ci
        WHERE ci.session_id = ANY(%(ids)s) AND ci.deleted_at IS NULL AND ci.is_active IS TRUE
          AND (%(t)s::int IS NULL OR ci.domain IN (SELECT key FROM domains WHERE tenant_id = %(t)s::int))
        ORDER BY ci.id FOR UPDATE
        """,
        {"ids": session_ids, "t": tenant_id},
    )
    return {row["session_id"]: row for row in cur.fetchall()}


def _events(cur, kind: str, items: list[tuple[str, str | None, str | None]], user_id: int | None) -> None:
    if not items:
        return
    cur.execute(
        """
        INSERT INTO enquiry_events (session_id, kind, from_value, to_value, user_id)
        SELECT v.s, %(kind)s, v.f, v.t, %(user)s FROM unnest(%(s)s::text[], %(f)s::text[], %(t)s::text[]) AS v(s, f, t)
        """,
        {
            "kind": kind,
            "user": user_id,
            "s": [i[0] for i in items],
            "f": [i[1] for i in items],
            "t": [i[2] for i in items],
        },
    )


def _chat_ids(cur, session_ids: list[str]) -> list[int]:
    if not session_ids:
        return []
    cur.execute("SELECT id FROM wa_conversations WHERE session_id = ANY(%s) AND deleted_at IS NULL", (session_ids,))
    return [row["id"] for row in cur.fetchall()]


def _apply(cur, rows: dict[str, dict[str, Any]], action: str, user: dict) -> list[str]:
    """Do *action* on the locked *rows*; returns the session ids that really changed."""
    sids = list(rows)
    if not sids:
        return []
    uid = user["id"]
    if action in _TARGET_STATE:
        target = _TARGET_STATE[action]
        cur.execute(
            """
            UPDATE chat_info SET enquiry_state = %(t)s, state_source = 'manual',
                status = CASE WHEN %(t)s = 'closed' THEN 'CLOSED' WHEN %(t)s = 'open' AND status = 'CLOSED'
                              THEN 'OPEN' ELSE status END
            WHERE session_id = ANY(%(ids)s)
            """,
            {"t": target, "ids": sids},
        )
        moved = [sid for sid, r in rows.items() if r["state"] != target]
        _events(cur, "state", [(sid, rows[sid]["state"], target) for sid in moved], uid)
        # The chat follows: archiving an enquiry archives its chat; leaving the archive brings the chat back.
        if target == "archived":
            inbox_repository.organise_with(cur, None, _chat_ids(cur, moved), "archive", user)
        else:
            left = [sid for sid in moved if rows[sid]["state"] == "archived"]
            inbox_repository.organise_with(cur, None, _chat_ids(cur, left), "unarchive", user)
        return moved
    if action in ("not_enquiry", "mark_enquiry"):
        flag = action == "mark_enquiry"
        cur.execute(
            "UPDATE chat_info SET is_enquiry = %s, enquiry_source = 'manual' WHERE session_id = ANY(%s)", (flag, sids)
        )
        moved = [sid for sid, r in rows.items() if r["is_enquiry"] is not flag or r["enquiry_source"] != "manual"]
        _events(cur, "enquiry", [(sid, rules.flag(rows[sid]["is_enquiry"]), rules.flag(flag)) for sid in moved], uid)
        return moved
    if action == "delete":
        cur.execute("UPDATE chat_info SET deleted_at = NOW(), deleted_by = %s WHERE session_id = ANY(%s)", (uid, sids))
        _events(cur, "deleted", [(sid, None, None) for sid in sids], uid)
        inbox_repository.organise_with(cur, None, _chat_ids(cur, sids), "delete", user)
        return sids
    raise ValueError(action)


@with_connection
def apply_manual(conn, tenant_id: int | None, user: dict, session_ids: list[str], action: str) -> dict[str, str]:
    """One transaction for all *session_ids*: {session_id: changed | unchanged | not_found}."""
    with conn.cursor(row_factory=dict_row) as cur:
        rows = _lock(cur, tenant_id, session_ids)
        changed = set(_apply(cur, rows, action, user))
    return {s: "not_found" if s not in rows else "changed" if s in changed else "unchanged" for s in session_ids}


@with_connection
def patch(
    conn,
    tenant_id: int | None,
    user: dict,
    session_id: str,
    state_action: str | None,
    notes: str | None,
    is_enquiry: bool | None,
) -> bool:
    """A person's change of one enquiry (state, notes and/or the enquiry mark) in one transaction. False: not found."""
    with conn.cursor(row_factory=dict_row) as cur:
        rows = _lock(cur, tenant_id, [session_id])
        if not rows:
            return False
        if is_enquiry is not None:
            _apply(cur, rows, "mark_enquiry" if is_enquiry else "not_enquiry", user)
        if state_action is not None:
            _apply(cur, rows, state_action, user)
        if notes is not None:
            cur.execute("UPDATE chat_info SET remarks = %s WHERE session_id = %s", (notes, session_id))
    return True


# -- the AI, contact details and rules ---------------------------------------------------------------------------


def apply_classification(cur, session_id: str, cls: rules.Classification) -> None:
    """Apply the summary call's classification on the caller's cursor (a plain or dict-row one, in its transaction)."""
    cur.execute(
        "SELECT is_enquiry, enquiry_source, enquiry_state, state_source, status, action_needed "
        "FROM chat_info WHERE session_id = %s FOR UPDATE",
        (session_id,),
    )
    found = cur.fetchone()
    if found is None:
        return
    keys = ("is_enquiry", "enquiry_source", "enquiry_state", "state_source", "status", "action_needed")
    row = found if isinstance(found, dict) else dict(zip(keys, found, strict=True))
    changes, events_ = rules.ai_changes(row, cls)
    sets = ["classified_at = NOW()"]
    values: dict[str, Any] = {"session": session_id}
    for column, value in changes.items():
        if value == "NOW":
            sets.append(f"{column} = NOW()")
        else:
            sets.append(f"{column} = %({column})s")
            values[column] = value
    cur.execute(f"UPDATE chat_info SET {', '.join(sets)} WHERE session_id = %(session)s", values)
    for kind, old, new in events_:
        _events(cur, kind, [(session_id, old, new)], None)


@with_connection
def mark_classified(conn, session_ids: list[str]) -> None:
    """The classification pass looked at these and got nothing usable: do not ask again."""
    with conn.cursor() as cur:
        cur.execute("UPDATE chat_info SET classified_at = NOW() WHERE session_id = ANY(%s)", (session_ids,))


def mark_contact(cur, session_id: str) -> None:
    """The visitor left an email or phone: the chat is an enquiry (unless a person said it is not). On the caller's
    cursor and transaction (lead capture's save)."""
    cur.execute(
        "SELECT is_enquiry, enquiry_source, (COALESCE(email, '') <> '' OR COALESCE(mobile, '') <> '') AS has_contact "
        "FROM chat_info WHERE session_id = %s FOR UPDATE",
        (session_id,),
    )
    found = cur.fetchone()
    if found is None:
        return
    is_enquiry, source, has_contact = found if not isinstance(found, dict) else tuple(found.values())
    if not has_contact or source == "manual" or (is_enquiry is True and source == "contact"):
        return
    cur.execute(
        "UPDATE chat_info SET is_enquiry = TRUE, enquiry_source = 'contact' WHERE session_id = %s", (session_id,)
    )
    if is_enquiry is not True:
        _events(cur, "enquiry_contact", [(session_id, rules.flag(is_enquiry), "true")], None)


@with_connection
def archive_quiet(conn, days: int = 30, limit: int = 200) -> int:
    """
    The quiet rule: an enquiry (decided, not set by a person) with no activity for *days* and nothing needing action
    is archived, together with its chat. At most *limit* a run. Returns how many.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            WITH q AS (
                SELECT ci.session_id, ci.enquiry_state FROM chat_info ci
                LEFT JOIN wa_conversations c ON c.session_id = ci.session_id
                WHERE ci.is_enquiry IS TRUE AND ci.enquiry_state IN ('open', 'closed')
                  AND ci.state_source IS DISTINCT FROM 'manual' AND ci.deleted_at IS NULL
                  AND COALESCE(ci.action_needed, '') = '' AND NOT COALESCE(c.needs_reply, FALSE)
                  AND COALESCE(c.last_message_at, ci.created_at) < NOW() - make_interval(days => %(days)s)
                ORDER BY ci.id LIMIT %(limit)s FOR UPDATE OF ci
            ), upd AS (
                UPDATE chat_info ci SET enquiry_state = 'archived', state_source = 'rule'
                FROM q WHERE ci.session_id = q.session_id RETURNING ci.session_id
            ), ev AS (
                INSERT INTO enquiry_events (session_id, kind, from_value, to_value)
                SELECT session_id, 'auto_archive', enquiry_state, 'archived' FROM q RETURNING 1
            ), chats AS (
                UPDATE wa_conversations w SET archived_at = clock_timestamp(), updated_at = clock_timestamp()
                FROM q WHERE w.session_id = q.session_id AND w.archived_at IS NULL AND w.deleted_at IS NULL
                RETURNING 1
            )
            SELECT COUNT(*) FROM upd
            """,
            {"days": days, "limit": limit},
        )
        return cur.fetchone()[0]


@with_connection(autocommit=True)
def find_unclassified(conn, limit: int, exclude: list[str]) -> list[dict[str, Any]]:
    """Chats a visitor wrote in that the AI has not classified yet, newest activity first (the classification pass)."""
    params = {"limit": limit, "exclude": exclude}
    clauses = [
        "ci.classified_at IS NULL",
        "ci.deleted_at IS NULL",
        "ci.is_active IS TRUE",
        "NOT (ci.session_id = ANY(%(exclude)s))",
        _visitor_wrote(),
    ]
    query = (
        f"SELECT ci.session_id, ci.summary {_FROM} WHERE {' AND '.join(clauses)} "
        "ORDER BY COALESCE(c.last_message_at, ci.created_at) DESC LIMIT %(limit)s"
    )
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(query, params)
        return cur.fetchall()
