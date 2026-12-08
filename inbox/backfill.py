"""
Import of the WhatsApp conversations and bot history that existed before the inbox (architecture.md, "Backfill").

Runs at every start as a schema-bootstrap step, after ensure_inbox_tables. Two high-water marks (inbox_backfill_state)
make a start cheap once the first import is done. The step holds an advisory lock for its transaction, so two
instances starting together import once, and it never raises: a failure rolls the step back and is logged, and the
next start tries again. Raw SQL lives here, as in inbox/schema.py, because the step runs on the bootstrap connection.
"""

import logging
import re
import time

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
    WHERE h.id > %s
      AND h.message->>'type' IN ('human', 'ai')
      AND (c.live_since IS NULL OR h.created_at < c.live_since)
      AND COALESCE(h.message->'data'->'additional_kwargs'->>'chatbot0_sender', '') NOT IN ('human', 'template')
    ORDER BY h.id
    ON CONFLICT (legacy_history_id) WHERE legacy_history_id IS NOT NULL DO NOTHING
    RETURNING conversation_id
)
SELECT count(*), COALESCE(array_agg(DISTINCT conversation_id), '{{}}') FROM inserted
"""

_RECOMPUTE = """
UPDATE wa_conversations c
SET last_message_at = l.created_at,
    last_message_preview = left(l.body, 120),
    last_message_sender = l.sender,
    last_message_sender_name = NULL,
    last_inbound_at = i.at,
    needs_reply = ((c.mode = 'human' AND l.sender = 'customer') OR c.handoff_requested_at IS NOT NULL),
    updated_at = clock_timestamp()
FROM (SELECT DISTINCT ON (conversation_id) conversation_id, created_at, body, sender
      FROM wa_messages
      WHERE conversation_id = ANY(%s) AND direction <> 'event'
      ORDER BY conversation_id, created_at DESC, id DESC) l
LEFT JOIN (SELECT conversation_id, max(created_at) AS at
           FROM wa_messages WHERE conversation_id = ANY(%s) AND direction = 'in'
           GROUP BY conversation_id) i ON i.conversation_id = l.conversation_id
WHERE c.id = l.conversation_id
"""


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
        cur.execute("SELECT id, phone_number_id, domain_key FROM whatsapp_connections")
        connections = cur.fetchall()
        for _, session_id, mobile, contact_name, created_at in legacy:
            digits = re.sub(r"\D", "", mobile or "")
            owner = None
            if digits:
                owner = next((c for c in connections if _session_id_for(c[1], digits) == session_id), None)
            if owner is None:
                unmatched += 1
                continue
            connection_id, phone_number_id, domain_key = owner
            cur.execute(
                _INSERT_CONVERSATION,
                (
                    session_id,
                    connection_id,
                    phone_number_id,
                    digits,
                    domain_key,
                    domain_key,
                    contact_name,
                    created_at,
                    created_at,
                ),
            )
            created += cur.rowcount

    cur.execute(_IMPORT_MESSAGES.format(table=f'"{table_name}"'), (last_history_id,))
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
