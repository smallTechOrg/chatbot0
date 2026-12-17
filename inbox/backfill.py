"""
Import of the WhatsApp and website conversations (and their bot history) that existed before the inbox
(architecture.md, "Backfill").

Runs at every start as a schema-bootstrap step, after ensure_inbox_tables. Two high-water marks (inbox_backfill_state)
make a start cheap once the first import is done. The step holds an advisory lock for its transaction, so two
instances starting together import once, and it never raises: a failure rolls the step back and is logged, and the
next start tries again. Raw SQL lives here, as in inbox/schema.py, because the step runs on the bootstrap connection.
"""

import logging
import re
import time
import uuid

from core import config
from core.config import table_name

logger = logging.getLogger(__name__)

_LEGACY_CHATS = """
SELECT ci.id, ci.session_id, ci.mobile, ci.contact_name, ci.created_at
FROM chat_info ci
WHERE ci.channel = 'whatsapp'
  AND ci.id > %s
  AND NOT EXISTS (SELECT 1 FROM wa_conversations c WHERE c.session_id = ci.session_id)
ORDER BY ci.id
"""

# tenant_id: the owner of the key is the first domains row of the key (tenancy.repository.domain_key_tenant).
_INSERT_CONVERSATION = """
INSERT INTO wa_conversations (session_id, connection_id, phone_number_id, wa_id, tenant_id, domain_key,
                              contact_name, last_message_at, created_at, updated_at)
VALUES (%s, %s, %s, %s, (SELECT tenant_id FROM domains WHERE key = %s ORDER BY id LIMIT 1), %s,
        %s, %s, %s, clock_timestamp())
ON CONFLICT DO NOTHING
"""

# The one mapping of chat_table rows to wa_messages, used by the start-up backfill (scope: h.id > the high-water mark)
# and by record_inbound for a conversation it creates (scope: that conversation).
# One set-based import. `human` is the customer, `ai` the bot; messages the inbox itself wrote into the bot's memory
# (a person's reply or a template, tagged chatbot0_sender) are in wa_messages already and are skipped.
_IMPORT_MESSAGES = """
WITH inserted AS (
    INSERT INTO wa_messages (conversation_id, direction, sender, kind, body, status, legacy_history_id,
                             created_at, updated_at)
    SELECT c.id,
           CASE h.message->>'type' WHEN 'human' THEN 'in' ELSE 'out' END,
           CASE h.message->>'type' WHEN 'human' THEN 'customer' ELSE 'bot' END,
           'text',
           h.message->'data'->>'content',
           CASE h.message->>'type' WHEN 'human' THEN 'received' ELSE NULL END,
           h.id, h.created_at, h.created_at
    FROM {table} h
    JOIN wa_conversations c ON h.session_id = c.session_id::uuid
    WHERE {scope}
      AND h.message->>'type' IN ('human', 'ai')
      AND (c.live_since IS NULL OR h.created_at < c.live_since)
      AND COALESCE(h.message->'data'->'additional_kwargs'->>'chatbot0_sender', '') NOT IN ('human', 'template')
    ORDER BY h.id
    ON CONFLICT (legacy_history_id) WHERE legacy_history_id IS NOT NULL DO NOTHING
    RETURNING conversation_id
)
SELECT count(*), COALESCE(array_agg(DISTINCT conversation_id), '{{}}') FROM inserted
"""

# Moves the latest-message fields FORWARD only: a conversation that already holds newer (live) messages keeps its
# preview, sender, sender name and last_inbound_at. The sender name is kept while the last message stays the same and
# is set only when the new last message is human (imported rows never are).
# A backfilled conversation starts with last_message_at = chat_info.created_at and no sender: nothing to protect yet.
_NEWER = "(c.last_message_sender IS NULL OR c.last_message_at IS NULL OR l.created_at > c.last_message_at)"
_RECOMPUTE = f"""
UPDATE wa_conversations c
SET last_message_at = CASE WHEN {_NEWER} THEN l.created_at ELSE c.last_message_at END,
    last_message_preview = CASE WHEN {_NEWER} THEN left(l.body, 120) ELSE c.last_message_preview END,
    last_message_sender = CASE WHEN {_NEWER} THEN l.sender ELSE c.last_message_sender END,
    last_message_sender_name = CASE WHEN {_NEWER} THEN (CASE WHEN l.sender = 'human' THEN l.sender_name END)
                                    ELSE c.last_message_sender_name END,
    last_inbound_at = GREATEST(c.last_inbound_at, i.at),
    needs_reply = (
        (c.mode = 'human' AND (CASE WHEN {_NEWER} THEN l.sender ELSE c.last_message_sender END) = 'customer')
        OR c.handoff_requested_at IS NOT NULL OR c.suspected_bot_at IS NOT NULL),
    updated_at = clock_timestamp()
FROM (SELECT DISTINCT ON (conversation_id) conversation_id, created_at, body, sender, sender_name
      FROM wa_messages
      WHERE conversation_id = ANY(%s) AND direction <> 'event'
      ORDER BY conversation_id, created_at DESC, id DESC) l
LEFT JOIN (SELECT conversation_id, max(created_at) AS at
           FROM wa_messages WHERE conversation_id = ANY(%s) AND direction = 'in'
           GROUP BY conversation_id) i ON i.conversation_id = l.conversation_id
WHERE c.id = l.conversation_id
"""


def import_session_history(cur, conversation_id: int) -> int:
    """
    Import the legacy bot history of ONE conversation (by session id), whatever the high-water marks say, with the
    same mapping and cut-off as the backfill: only rows created before the conversation's `live_since`. The caller
    sets `live_since` first and inserts its own live message afterwards (so imported rows get the lower ids).
    Idempotent through legacy_history_id. Returns the number of rows imported.
    """
    cur.execute(_IMPORT_MESSAGES.format(table=f'"{table_name}"', scope="c.id = %s"), (conversation_id,))
    return cur.fetchone()[0]


def _national_candidates(digits: str, display_number: str | None) -> list[str]:
    """
    The sender numbers a short (national) mobile may stand for. Rule: a mobile of exactly 10 digits (lead capture
    stores what the customer typed, often without the country code) is tried with the connection's country calling
    code, taken as the leading digits of the connection's display number when that has 11 to 13 digits (a 10-digit
    national number plus a 1-3 digit code, e.g. "+91 91878 78068" -> 91). Anything else yields no candidate.
    """
    own = re.sub(r"\D", "", display_number or "")
    if len(digits) == 10 and 11 <= len(own) <= 13:
        return [own[: len(own) - 10] + digits]
    return []


def _owner_of(connections: list, session_id: str, digits: str):
    """
    The connection a legacy chat belongs to, or None. First the exact digits; otherwise the digits with the
    connection's country code, accepted only when exactly one connection yields this session id (never a guess).
    Returns (connection row, the wa_id).
    """
    for c in connections:
        if _session_id_for(c[1], digits) == session_id:
            return c, digits
    found = []
    for c in connections:
        for candidate in _national_candidates(digits, c[3]):
            if _session_id_for(c[1], candidate) == session_id:
                found.append((c, candidate))
    return found[0] if len(found) == 1 else (None, digits)


def _session_id_for(phone_number_id: str, wa_id: str) -> str:
    # Imported here: whatsapp.service pulls in the chat engine, which must not load while the schema module loads.
    from whatsapp.service import session_id_for

    return session_id_for(phone_number_id, wa_id)


def _import(cur) -> tuple[int, int, int]:
    """The four steps of the backfill on one cursor. Returns (conversations_created, unmatched, messages_imported)."""
    cur.execute("SELECT pg_advisory_xact_lock(hashtext('inbox_backfill'))")
    cur.execute("SET LOCAL statement_timeout = '300s'")

    # Read after the lock: a second instance that waited sees the first one's marks.
    cur.execute("SELECT last_chat_info_id, last_history_id FROM inbox_backfill_state WHERE id = 1")
    row = cur.fetchone()
    if row is None:
        cur.execute("INSERT INTO inbox_backfill_state (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
        row = (0, 0)
    last_chat_info_id, last_history_id = row
    cur.execute("SELECT COALESCE(max(id), 0) FROM chat_info")
    max_chat_info_id = max(cur.fetchone()[0], last_chat_info_id)
    cur.execute(f'SELECT COALESCE(max(id), 0) FROM "{table_name}"')
    max_history_id = max(cur.fetchone()[0], last_history_id)

    created = unmatched = 0
    cur.execute(_LEGACY_CHATS, (last_chat_info_id,))
    legacy = [r for r in cur.fetchall() if r[0] <= max_chat_info_id]
    if legacy:
        cur.execute("SELECT id, phone_number_id, domain_key, display_number FROM whatsapp_connections")
        connections = cur.fetchall()
        for _, session_id, mobile, contact_name, created_at in legacy:
            digits = re.sub(r"\D", "", mobile or "")
            owner, wa_id = _owner_of(connections, session_id, digits) if digits else (None, digits)
            if owner is None:
                unmatched += 1
                continue
            connection_id, phone_number_id, domain_key, _ = owner
            cur.execute(
                _INSERT_CONVERSATION,
                (
                    session_id,
                    connection_id,
                    phone_number_id,
                    wa_id,
                    domain_key,
                    domain_key,
                    contact_name,
                    created_at,
                    created_at,
                ),
            )
            created += cur.rowcount

    cur.execute(_IMPORT_MESSAGES.format(table=f'"{table_name}"', scope="h.id > %s"), (last_history_id,))
    imported, touched = cur.fetchone()
    if touched:
        cur.execute(_RECOMPUTE, (touched, touched))

    cur.execute(
        "UPDATE inbox_backfill_state SET last_chat_info_id = %s, last_history_id = %s, updated_at = clock_timestamp() "
        "WHERE id = 1",
        (max_chat_info_id, max_history_id),
    )
    return created, unmatched, imported


def import_legacy_whatsapp(sync_connection) -> None:
    """
    Bootstrap step: import the existing WhatsApp chats and their bot history into the inbox. Idempotent and
    bounded; never raises. On a SQL failure the whole step is rolled back (marks included) and logged.
    """
    started = time.monotonic()
    try:
        with sync_connection.cursor() as cur:
            created, unmatched, imported = _import(cur)
        sync_connection.commit()
    except Exception:
        logger.exception("[INBOX] backfill failed and was rolled back; it runs again at the next start")
        try:
            sync_connection.rollback()
        except Exception:
            logger.exception("[INBOX] backfill rollback failed")
        return
    duration_ms = int((time.monotonic() - started) * 1000)
    logger.info(
        f"[INBOX] backfill conversations_created={created} unmatched={unmatched} messages_imported={imported} "
        f"duration_ms={duration_ms}"
    )


# -- website chats ----------------------------------------------------------------------------------------------
#
# Existing web chats (chat_info, channel web) whose visitor wrote within the summary window become web conversations,
# with their chat_table history as messages (the same mapping as above). The work is split into small batches, each
# its own short transaction with its own high-water mark (inbox_backfill_state.last_web_chat_info_id), because the
# database is a small shared instance: a start that runs out of its time budget stops, and the next start goes on.

WEB_BATCH = 100  # chat_info rows looked at per transaction
WEB_BUDGET_SECONDS = 60.0  # per start; the rest waits for the next start

_WEB_CANDIDATES = """
SELECT id, session_id, domain FROM chat_info
WHERE id > %s AND COALESCE(channel, 'web') = 'web'
ORDER BY id
LIMIT %s
"""

# Only chats where the visitor wrote within the window (a greeting-only session is not a conversation), and only
# when no conversation exists yet (live recording may have made one). The owner of the key is its first domains row.
_INSERT_WEB_CONVERSATIONS = """
INSERT INTO wa_conversations (channel, session_id, tenant_id, domain_key, contact_name, last_message_at, created_at,
                              updated_at)
SELECT 'web', ci.session_id, (SELECT tenant_id FROM domains WHERE key = ci.domain ORDER BY id LIMIT 1), ci.domain,
       NULLIF(btrim(ci.contact_name), ''), ci.created_at, ci.created_at, clock_timestamp()
FROM chat_info ci
WHERE ci.id = ANY(%s) AND ci.domain IS NOT NULL
  AND EXISTS (SELECT 1 FROM {table} h
              WHERE h.session_id = ci.session_id::uuid AND h.message->>'type' = 'human'
                AND h.created_at >= clock_timestamp() - make_interval(days => %s))
ON CONFLICT (session_id) DO NOTHING
RETURNING id
"""


def _web_batch(cur) -> tuple[bool, int, int]:
    """
    One batch on one cursor (the caller commits). Returns (more, conversations_created, messages_imported); `more`
    is False when no chat_info row is left after the mark.
    """
    cur.execute("SELECT pg_advisory_xact_lock(hashtext('inbox_backfill_web'))")
    cur.execute("SET LOCAL statement_timeout = '60s'")
    # Read after the lock: a second instance that waited sees the first one's mark.
    cur.execute("SELECT last_web_chat_info_id FROM inbox_backfill_state WHERE id = 1")
    row = cur.fetchone()
    if row is None:
        cur.execute("INSERT INTO inbox_backfill_state (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
    mark = row[0] if row else 0
    cur.execute(_WEB_CANDIDATES, (mark, WEB_BATCH))
    candidates = cur.fetchall()
    if not candidates:
        return False, 0, 0
    ids = [c[0] for c in candidates if _is_uuid(c[1])]  # the history table's session id is a uuid
    created_ids: list[int] = []
    if ids:
        cur.execute(_INSERT_WEB_CONVERSATIONS.format(table=f'"{table_name}"'), (ids, config.SUMMARY_WINDOW_DAYS))
        created_ids = [r[0] for r in cur.fetchall()]
    imported = 0
    if created_ids:
        cur.execute(_IMPORT_MESSAGES.format(table=f'"{table_name}"', scope="c.id = ANY(%s)"), (created_ids,))
        imported, touched = cur.fetchone()
        if touched:
            cur.execute(_RECOMPUTE, (touched, touched))
    cur.execute(
        "UPDATE inbox_backfill_state SET last_web_chat_info_id = %s, updated_at = clock_timestamp() WHERE id = 1",
        (candidates[-1][0],),
    )
    return len(candidates) == WEB_BATCH, len(created_ids), imported


def _is_uuid(text: str | None) -> bool:
    try:
        uuid.UUID(str(text))
    except ValueError:
        return False
    return True


def import_legacy_web(sync_connection) -> None:
    """
    Bootstrap step: import the existing website chats into the inbox, in small committed batches, within a time
    budget per start. Idempotent (the mark, ON CONFLICT on the session, legacy_history_id) and safe when two
    instances start together (an advisory lock per batch). Never raises: a failed batch is rolled back and logged,
    and the next start tries again.
    """
    started = time.monotonic()
    created = imported = batches = 0
    try:
        while True:
            with sync_connection.cursor() as cur:
                more, made, brought = _web_batch(cur)
            sync_connection.commit()
            batches += 1
            created += made
            imported += brought
            if not more or time.monotonic() - started > WEB_BUDGET_SECONDS:
                break
    except Exception:
        logger.exception("[INBOX] web backfill failed and the batch was rolled back; it runs again at the next start")
        try:
            sync_connection.rollback()
        except Exception:
            logger.exception("[INBOX] web backfill rollback failed")
    duration_ms = int((time.monotonic() - started) * 1000)
    logger.info(
        f"[INBOX] web backfill batches={batches} conversations_created={created} messages_imported={imported} "
        f"duration_ms={duration_ms}"
    )
