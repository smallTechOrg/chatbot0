"""
All SQL of the inbox (WhatsApp and web chats): conversations, the thread, participants, the bot gate, delivery
statuses and the list / incremental reads. Nothing here calls the LLM, Graph or Slack, and no connection is held
across such a call.

Two rules run through every write:
- a conversation row is locked (SELECT ... FOR UPDATE) before its mode is read or changed, so the bot gate, a
  takeover and a human send are serialized per chat;
- `updated_at` is written with clock_timestamp() (NOW() is the transaction start), because the incremental reads
  order and filter by it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg.rows import dict_row

from core import config
from core.db_pool import with_connection
from enquiries.reopen import reopen_on_message
from inbox.backfill import import_session_history

#: Incremental reads re-send rows changed this long before `since`: it covers a transaction that committed after a
#: later one. Clients merge by id, so a repeat is harmless.
CHANGES_OVERLAP = timedelta(seconds=15)

UNARCHIVED_LINE = "Un-archived: new message"

PREVIEW_CHARS = 120
ERROR_CHARS = 500

# Delivery progress of an outbound message only moves forward; a failure always wins (data.md, "Status rank").
_STATUS_RANK = {"pending": 0, "accepted": 1, "sent": 2, "delivered": 3, "read": 4, "failed": 9}

_MEDIA_LABELS = {
    "image": "[Photo]",
    "document": "[Document]",
    "audio": "[Audio]",
    "video": "[Video]",
    "sticker": "[Sticker]",
    "location": "[Location]",
    "contacts": "[Contact]",
    "unsupported": "[Unsupported message]",
}


class ConversationNotFound(LookupError):
    """No conversation with this id (conversations are never deleted, so this means a wrong id)."""


@dataclass(frozen=True)
class Inbound:
    conversation_id: int
    session_id: str
    tenant_id: int | None
    domain_key: str
    mode: str
    mode_version: int
    handoff_requested_at: datetime | None
    message_id: int
    created: bool  # False: the message was already recorded (a redelivery)


@dataclass(frozen=True)
class Filters:
    view: str = "all"  # "all" | "needs_reply" | "mine" | "archived" (every view hides deleted chats)
    user_id: int | None = None  # required for "mine"
    q: str = ""  # name or number
    connection_id: str | None = None
    domain_key: str | None = None
    channel: str | None = None  # "whatsapp" | "web" | None (both)
    date_from: datetime | None = None  # last_message_at >= date_from
    date_to: datetime | None = None  # last_message_at < date_to


# -- small helpers ---------------------------------------------------------------------------------------------


def _needs_reply(
    sender: str, mode: str = "mode", handoff: str = "handoff_requested_at", suspected: str = "suspected_bot_at"
) -> str:
    """The one needs_reply rule (data.md) as SQL over the NEW values (a literal or a column/expression each)."""
    return f"(({mode} = 'human' AND {sender} = 'customer') OR {handoff} IS NOT NULL OR {suspected} IS NOT NULL)"


def _user_name(user: dict) -> str | None:
    return user.get("display_name") or user.get("email")


def _preview(kind: str, body: str | None, filename: str | None = None) -> str | None:
    """`[Photo] caption`, `[Document] name.pdf` (a document's file name stands for a missing caption)."""
    text = (body or "").strip()
    label = _MEDIA_LABELS.get(kind)
    if label:
        if kind == "document" and filename and not text:
            text = filename
        text = f"{label} {text}".strip()
    return text[:PREVIEW_CHARS] or None


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _lock(cur, conversation_id: int) -> dict:
    """Lock the conversation row and read what the gate and the writes decide on."""
    cur.execute(
        "SELECT id, mode, mode_version, last_message_sender, handoff_requested_at, archived_at, deleted_at "
        "FROM wa_conversations WHERE id = %s FOR UPDATE",
        (conversation_id,),
    )
    row = cur.fetchone()
    if row is None:
        raise ConversationNotFound(conversation_id)
    return row


def _insert_message(
    cur,
    conversation_id: int,
    direction: str,
    sender: str,
    kind: str,
    body: str | None,
    status: str | None,
    user: dict | None = None,
    event: str | None = None,
    wa_message_id: str | None = None,
    template_name: str | None = None,
    template_language: str | None = None,
    media: dict | None = None,
    age_seconds: float = 0.0,
) -> tuple[int, bool]:
    """
    Insert a thread row. Returns (id, inserted); inserted is False when the wamid was already recorded.
    `media` (phase 3): keys media_id, mime, filename, status. `age_seconds`: the row happened this long ago (a web
    visitor's message is recorded after the bot answered it).
    """
    media = media or {}
    cur.execute(
        """
        INSERT INTO wa_messages (conversation_id, direction, sender, sender_user_id, sender_name, kind, body, event,
                                 template_name, template_language, wa_message_id, status,
                                 media_id, media_mime, media_filename, media_status, created_at, updated_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                clock_timestamp() - make_interval(secs => %s), clock_timestamp() - make_interval(secs => %s))
        ON CONFLICT (wa_message_id) WHERE wa_message_id IS NOT NULL DO NOTHING
        RETURNING id
        """,
        (
            conversation_id,
            direction,
            sender,
            user["id"] if user else None,
            _user_name(user) if user else None,
            kind,
            body,
            event,
            template_name,
            template_language,
            wa_message_id,
            status,
            media.get("media_id"),
            media.get("mime"),
            media.get("filename"),
            media.get("status"),
            age_seconds,
            age_seconds,
        ),
    )
    row = cur.fetchone()
    if row is not None:
        return row["id"], True
    cur.execute("SELECT id FROM wa_messages WHERE wa_message_id = %s", (wa_message_id,))
    return cur.fetchone()["id"], False


def _unarchive_for_new_message(cur, conversation_id: int) -> None:
    """A customer wrote in an archived chat: it comes back to the list, with an event line (no person did it)."""
    cur.execute("UPDATE wa_conversations SET archived_at = NULL, archived_by = NULL WHERE id = %s", (conversation_id,))
    _insert_message(cur, conversation_id, "event", "system", "event", UNARCHIVED_LINE, None, event="unarchived")


def _touch_participant(cur, conversation_id: int, user: dict) -> None:
    cur.execute(
        """
        INSERT INTO wa_participants (conversation_id, user_id, last_action_at)
        VALUES (%s, %s, clock_timestamp())
        ON CONFLICT (conversation_id, user_id) DO UPDATE SET last_action_at = clock_timestamp()
        """,
        (conversation_id, user["id"]),
    )


def _switch_mode(cur, locked: dict, mode: str, user: dict | None, loop_line: str | None = None) -> None:
    """
    Change the mode of a locked conversation: version, who/when, event line, participant. The caller checked.
    *user* None is the system pausing a looping chat (*loop_line* is the event line): nobody is recorded as the actor
    and `suspected_bot_at` is set. Any person's switch clears `suspected_bot_at`.
    """
    if user is None:
        event, line = "bot_loop", loop_line
    else:
        event = "takeover" if mode == "human" else "handback"
        name = _user_name(user) or "Someone"
        line = f"{name} took over" if mode == "human" else f"{name} handed the chat back to the bot"
    suspected = "clock_timestamp()" if user is None else "NULL"
    cur.execute(
        f"""
        UPDATE wa_conversations SET
            mode = %(mode)s, mode_version = mode_version + 1, mode_changed_at = clock_timestamp(),
            mode_changed_by = %(user)s, handoff_requested_at = NULL, suspected_bot_at = {suspected},
            needs_reply = {_needs_reply("last_message_sender", mode="%(mode)s", handoff="NULL", suspected=suspected)},
            live_since = COALESCE(live_since, clock_timestamp()), updated_at = clock_timestamp()
        WHERE id = %(id)s
        """,
        {"mode": mode, "user": user["id"] if user else None, "id": locked["id"]},
    )
    _insert_message(cur, locked["id"], "event", "system", "event", line, None, user=user, event=event)
    if user is not None:
        _touch_participant(cur, locked["id"], user)


# -- recording and the bot gate --------------------------------------------------------------------------------


@with_connection
def record_inbound(
    conn,
    connection: dict,
    wa_id: str,
    profile_name: str | None,
    wa_message_id: str,
    kind: str,
    body: str | None,
    media: dict | None = None,
) -> Inbound:
    """
    Record one customer message (both modes). One transaction: find or create the conversation (locked), insert the
    `in` message with status `received`, move the conversation's latest-message fields and `needs_reply`, and read
    the mode under the same lock. A redelivery of the same wamid changes nothing and returns `created=False`.

    `connection` is the whatsapp_connections row (keys id, phone_number_id, domain_key). `media` (a media message):
    media_id, mime, filename, status (`pending`: the download has not happened yet); `body` is then its caption.
    """
    from whatsapp.service import session_id_for  # lazy: whatsapp.service imports this module

    session_id = session_id_for(connection["phone_number_id"], wa_id)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT tenant_id FROM domains WHERE key = %s ORDER BY id LIMIT 1", (connection["domain_key"],))
        owner = cur.fetchone()
        tenant_id = owner["tenant_id"] if owner else None
        cur.execute(
            """
            INSERT INTO wa_conversations (session_id, connection_id, phone_number_id, wa_id, tenant_id, domain_key)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT DO NOTHING
            """,
            (session_id, connection["id"], connection["phone_number_id"], wa_id, tenant_id, connection["domain_key"]),
        )
        is_new = cur.rowcount == 1
        cur.execute(
            "SELECT id FROM wa_conversations WHERE phone_number_id = %s AND wa_id = %s",
            (connection["phone_number_id"], wa_id),
        )
        conversation_id = cur.fetchone()["id"]
        locked = _lock(cur, conversation_id)
        if is_new:
            # A sender the backfill could not match (or a brand-new one): bring in the bot's older history now, before
            # the live message so it gets the lower ids. whatsapp.service adds the user message to chat_table only
            # after this returns, so everything in it is older than live_since (set here, as the cut-off).
            cur.execute("UPDATE wa_conversations SET live_since = clock_timestamp() WHERE id = %s", (conversation_id,))
            with conn.cursor() as plain:  # the shared import reads its result by position
                import_session_history(plain, conversation_id)
        message_id, inserted = _insert_message(
            cur, conversation_id, "in", "customer", kind, body, "received", wa_message_id=wa_message_id, media=media
        )
        if inserted:
            if locked["archived_at"] is not None and locked["deleted_at"] is None:
                _unarchive_for_new_message(cur, conversation_id)
            reopen_on_message(cur, session_id, body)
            cur.execute(
                f"""
                UPDATE wa_conversations SET
                    connection_id = %(connection)s, domain_key = %(domain)s, tenant_id = %(tenant)s,
                    contact_name = COALESCE(%(name)s, contact_name),
                    last_inbound_at = clock_timestamp(), last_message_at = clock_timestamp(),
                    last_message_preview = %(preview)s, last_message_sender = 'customer',
                    last_message_sender_name = NULL,
                    needs_reply = {_needs_reply("'customer'")},
                    live_since = COALESCE(live_since, clock_timestamp()), updated_at = clock_timestamp()
                WHERE id = %(id)s
                """,
                {
                    "connection": connection["id"],
                    "domain": connection["domain_key"],
                    "tenant": tenant_id,
                    "name": (profile_name or "").strip() or None,
                    "preview": _preview(kind, body, (media or {}).get("filename")),
                    "id": conversation_id,
                },
            )
        cur.execute(
            "SELECT id, session_id, tenant_id, domain_key, mode, mode_version, handoff_requested_at "
            "FROM wa_conversations WHERE id = %s",
            (conversation_id,),
        )
        row = cur.fetchone()
    return Inbound(
        conversation_id=row["id"],
        session_id=row["session_id"],
        tenant_id=row["tenant_id"],
        domain_key=row["domain_key"],
        mode=row["mode"],
        mode_version=row["mode_version"],
        handoff_requested_at=row["handoff_requested_at"],
        message_id=message_id,
        created=inserted,
    )


#: A web visitor's message is dated from when the request started; a wait longer than this is a stuck request.
_MAX_WEB_AGE_SECONDS = 600.0


def _web_visitor_message(
    conn, cur, session_id: str, domain_key: str, visitor_text: str, age: float
) -> tuple[int, int] | None:
    """
    The part of every web recording that is the same: find or create the web conversation of the chat session (the
    upsert also takes the row lock), bring in the chat's older history when it is new, un-archive, reopen the
    enquiry and insert the visitor's message (dated *age* seconds back). Returns (conversation id, message id); None
    when *session_id* belongs to a chat of another channel (a visitor must never write into a WhatsApp chat).
    """
    cur.execute(
        """
        INSERT INTO wa_conversations (channel, session_id, tenant_id, domain_key, contact_name, live_since)
        VALUES ('web', %(session)s,
                (SELECT tenant_id FROM domains WHERE key = %(domain)s ORDER BY id LIMIT 1), %(domain)s,
                (SELECT NULLIF(btrim(contact_name), '') FROM chat_info WHERE session_id = %(session)s),
                clock_timestamp() - make_interval(secs => %(age)s))
        ON CONFLICT (session_id) DO UPDATE SET
            contact_name = COALESCE(EXCLUDED.contact_name, wa_conversations.contact_name),
            live_since = COALESCE(wa_conversations.live_since, EXCLUDED.live_since),
            updated_at = clock_timestamp()
        WHERE wa_conversations.channel = 'web'
        RETURNING id, (xmax = 0) AS created,
            -- the subquery reads the row as it was before this statement: was it archived (and not deleted)?
            COALESCE((SELECT w.archived_at IS NOT NULL AND w.deleted_at IS NULL
                      FROM wa_conversations w WHERE w.id = wa_conversations.id), FALSE) AS was_archived
        """,
        {"session": session_id, "domain": domain_key, "age": age},
    )
    row = cur.fetchone()
    if row is None:
        return None
    conversation_id = row["id"]
    if row["created"]:
        # Older bot history (the greeting, earlier messages from before the inbox): imported before the live
        # rows, up to live_since, so what the engine stores in chat_table next is not imported twice.
        with conn.cursor() as plain:  # the shared import reads its result by position
            import_session_history(plain, conversation_id)
    if row["was_archived"]:
        _unarchive_for_new_message(cur, conversation_id)
    reopen_on_message(cur, session_id, visitor_text)
    visitor_id, _ = _insert_message(
        cur, conversation_id, "in", "customer", "text", visitor_text, "received", age_seconds=age
    )
    return conversation_id, visitor_id


@with_connection
def record_web_exchange(
    conn, session_id: str, domain_key: str, visitor_text: str, bot_text: str, elapsed_seconds: float
) -> int | None:
    """
    Record one finished web exchange in one transaction: what the visitor wrote (dated `elapsed_seconds` back) and
    what the bot answered, with the latest-message fields and `needs_reply` by the same rule as WhatsApp. Returns the
    conversation id; None when *session_id* belongs to a chat of another channel. POST /chat records in two steps
    (record_web_message, then the bot gate) so a takeover can interleave; this is the one-step form for seeding.
    """
    age = max(0.0, min(float(elapsed_seconds), _MAX_WEB_AGE_SECONDS))
    with conn.cursor(row_factory=dict_row) as cur:
        recorded = _web_visitor_message(conn, cur, session_id, domain_key, visitor_text, age)
        if recorded is None:
            return None
        conversation_id, visitor_id = recorded
        bot_id, _ = _insert_message(cur, conversation_id, "out", "bot", "text", bot_text, "sent")
        cur.execute(
            f"""
            UPDATE wa_conversations SET
                last_inbound_at = (SELECT created_at FROM wa_messages WHERE id = %(visitor)s),
                last_message_at = (SELECT created_at FROM wa_messages WHERE id = %(bot)s),
                last_message_preview = %(preview)s, last_message_sender = 'bot', last_message_sender_name = NULL,
                last_outbound_failed = FALSE, needs_reply = {_needs_reply("'bot'")}, updated_at = clock_timestamp()
            WHERE id = %(id)s
            """,
            {"visitor": visitor_id, "bot": bot_id, "preview": _preview("text", bot_text), "id": conversation_id},
        )
        return conversation_id


@with_connection
def record_web_message(conn, session_id: str, domain_key: str, visitor_text: str) -> Inbound | None:
    """
    Record one visitor message of a website chat (both modes), before anything answers it: the web twin of
    record_inbound. One transaction under the conversation's row lock; the mode and `mode_version` it returns are the
    ones the bot gate checks later. None when *session_id* belongs to a chat of another channel.
    """
    with conn.cursor(row_factory=dict_row) as cur:
        recorded = _web_visitor_message(conn, cur, session_id, domain_key, visitor_text, 0.0)
        if recorded is None:
            return None
        conversation_id, message_id = recorded
        cur.execute(
            f"""
            UPDATE wa_conversations SET
                last_inbound_at = clock_timestamp(), last_message_at = clock_timestamp(),
                last_message_preview = %(preview)s, last_message_sender = 'customer',
                last_message_sender_name = NULL, needs_reply = {_needs_reply("'customer'")},
                updated_at = clock_timestamp()
            WHERE id = %(id)s
            RETURNING id, session_id, tenant_id, domain_key, mode, mode_version, handoff_requested_at
            """,
            {"preview": _preview("text", visitor_text), "id": conversation_id},
        )
        row = cur.fetchone()
    return Inbound(
        conversation_id=row["id"],
        session_id=row["session_id"],
        tenant_id=row["tenant_id"],
        domain_key=row["domain_key"],
        mode=row["mode"],
        mode_version=row["mode_version"],
        handoff_requested_at=row["handoff_requested_at"],
        message_id=message_id,
        created=True,
    )


#: The most messages one /chat/updates answer carries; the widget asks again at once when it is full.
UPDATES_LIMIT = 50


@with_connection(autocommit=True)
def web_updates(conn, session_id: str, domain_key: str, after_id: int) -> dict | None:
    """
    What the website widget polls for: the chat's mode, who has it, and the bot's and people's messages after
    *after_id* (oldest first, at most UPDATES_LIMIT). One statement on one connection: the conversation by its unique
    session id, joined to the thread index (conversation_id, id). None when this site has no web chat with that
    session (nothing to poll for yet). `last_id` is the newest message id the widget can have seen.
    """
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT c.mode, u.display_name AS agent, m.id, m.sender, m.sender_name, m.body, m.created_at
            FROM wa_conversations c
            LEFT JOIN users u ON u.id = c.mode_changed_by AND c.mode = 'human'
            LEFT JOIN wa_messages m ON m.conversation_id = c.id AND m.id > %(after)s AND m.direction = 'out'
                 AND m.kind = 'text' AND m.sender IN ('human', 'bot') AND m.body IS NOT NULL
            WHERE c.session_id = %(session)s AND c.channel = 'web' AND c.domain_key = %(domain)s
              AND c.deleted_at IS NULL
            ORDER BY m.id
            LIMIT %(limit)s
            """,
            {"session": session_id, "domain": domain_key, "after": after_id, "limit": UPDATES_LIMIT},
        )
        rows = cur.fetchall()
    if not rows:
        return None
    messages = [r for r in rows if r["id"] is not None]
    return {
        "mode": rows[0]["mode"],
        "agent": rows[0]["agent"],
        "messages": messages,
        "full": len(rows) >= UPDATES_LIMIT,
    }


@with_connection(autocommit=True)
def web_last_out_id(conn, session_id: str) -> int:
    """The newest bot or person message id of a web chat (0 for none): where the widget polls from after a reload."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT COALESCE(max(m.id), 0) FROM wa_conversations c JOIN wa_messages m ON m.conversation_id = c.id "
            "WHERE c.session_id = %s AND c.channel = 'web' AND m.direction = 'out'",
            (session_id,),
        )
        return cur.fetchone()[0]


@with_connection(autocommit=True)
def recent_context(conn, conversation_id: int, before_id: int, limit: int = 4) -> list[dict]:
    """The last `limit` customer/bot/human messages with text before message `before_id`, oldest first."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT sender, body FROM wa_messages
            WHERE conversation_id = %s AND id < %s AND direction IN ('in', 'out') AND body IS NOT NULL
            ORDER BY id DESC LIMIT %s
            """,
            (conversation_id, before_id, limit),
        )
        return list(reversed(cur.fetchall()))


@with_connection(autocommit=True)
def recent_for_loop(conn, conversation_id: int, seconds: int, limit: int) -> list[dict]:
    """
    The loop check's one query: the chat's customer, bot and person messages of the last *seconds*, newest first
    (the thread index serves it). Only messages after the last mode change count, so a hand back starts clean.
    Redeliveries are not stored twice, so they never appear here.
    """
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT sender, kind, body, created_at FROM wa_messages
            WHERE conversation_id = %s AND direction IN ('in', 'out')
              AND created_at >= clock_timestamp() - make_interval(secs => %s)
              AND created_at > COALESCE((SELECT mode_changed_at FROM wa_conversations WHERE id = %s), '-infinity')
            ORDER BY id DESC LIMIT %s
            """,
            (conversation_id, seconds, conversation_id, limit),
        )
        return cur.fetchall()


@with_connection
def pause_for_bot_loop(conn, conversation_id: int, mode_version: int, line: str) -> bool:
    """
    The system stops the bot in a chat that looks automated, under the row lock: human mode with nobody as the actor,
    `suspected_bot_at` set, the event line *line*, `needs_reply` true. False when the chat is no longer in bot mode
    under *mode_version* (a person got there first).
    """
    with conn.cursor(row_factory=dict_row) as cur:
        locked = _lock(cur, conversation_id)
        if locked["mode"] != "bot" or locked["mode_version"] != mode_version:
            return False
        _switch_mode(cur, locked, "human", None, line)
        return True


@with_connection
def claim_bot_message(conn, conversation_id: int, mode_version: int, body: str, status: str = "pending") -> int | None:
    """
    The bot gate. Under the conversation's row lock: when the chat is no longer in bot mode, or its `mode_version`
    is not the one the reply was started under, return None (the part must not be sent). Otherwise insert the
    `out`/`bot` message as *status* (`pending`: a WhatsApp send follows; `sent`: a website reply, delivered by the
    widget's next poll), move the latest-message fields, and return its id.
    """
    with conn.cursor(row_factory=dict_row) as cur:
        try:
            locked = _lock(cur, conversation_id)
        except ConversationNotFound:
            return None
        if locked["mode"] != "bot" or locked["mode_version"] != mode_version:
            return None
        message_id, _ = _insert_message(cur, conversation_id, "out", "bot", "text", body, status)
        cur.execute(
            f"""
            UPDATE wa_conversations SET
                last_message_at = clock_timestamp(), last_message_preview = %s, last_message_sender = 'bot',
                last_message_sender_name = NULL, last_outbound_failed = FALSE,
                needs_reply = {_needs_reply("'bot'")},
                live_since = COALESCE(live_since, clock_timestamp()), updated_at = clock_timestamp()
            WHERE id = %s
            """,
            (_preview("text", body), conversation_id),
        )
        return message_id


@with_connection
def claim_human_message(
    conn,
    conversation_id: int,
    user: dict,
    kind: str,
    body: str | None,
    template_name: str | None = None,
    template_language: str | None = None,
    media: dict | None = None,
    status: str = "pending",
) -> tuple[int, bool]:
    """
    A person's send, claimed before it goes to Meta. One transaction: lock, take over first when the chat is in
    bot mode (event line, `mode_version + 1`), insert the `out`/`human` message as *status* (`pending`; a website
    reply has nothing to send: `sent`), record the person as a participant, clear `handoff_requested_at`.
    Returns (message id, took_over). `media`: see _insert_message (a file send).
    """
    with conn.cursor(row_factory=dict_row) as cur:
        locked = _lock(cur, conversation_id)
        took_over = locked["mode"] != "human"
        if took_over:
            _switch_mode(cur, locked, "human", user)
        message_id, _ = _insert_message(
            cur,
            conversation_id,
            "out",
            "human",
            kind,
            body,
            status,
            user=user,
            template_name=template_name,
            template_language=template_language,
            media=media,
        )
        _touch_participant(cur, conversation_id, user)
        cur.execute(
            f"""
            UPDATE wa_conversations SET
                handoff_requested_at = NULL, suspected_bot_at = NULL,
                last_message_at = clock_timestamp(), last_message_preview = %(preview)s,
                last_message_sender = 'human', last_message_sender_name = %(name)s, last_outbound_failed = FALSE,
                needs_reply = {_needs_reply("'human'", mode="'human'", handoff="NULL", suspected="NULL")},
                live_since = COALESCE(live_since, clock_timestamp()), updated_at = clock_timestamp()
            WHERE id = %(id)s
            """,
            {
                "preview": _preview(kind, body, (media or {}).get("filename")),
                "name": _user_name(user),
                "id": conversation_id,
            },
        )
        return message_id, took_over


def _mark_conversation_failed(cur, message_id: int, conversation_id: int) -> None:
    """The conversation shows a red flag when the failed message is its latest outbound one."""
    cur.execute(
        """
        UPDATE wa_conversations SET
            last_outbound_failed = last_outbound_failed
                OR NOT EXISTS (SELECT 1 FROM wa_messages WHERE conversation_id = %(c)s AND direction = 'out'
                               AND id > %(m)s),
            updated_at = clock_timestamp()
        WHERE id = %(c)s
        """,
        {"c": conversation_id, "m": message_id},
    )


@with_connection
def get_or_create_conversation(conn, connection: dict, wa_id: str, mode: str, user: dict | None) -> tuple[dict, bool]:
    """
    The one conversation of (business number, customer), created when missing. Returns (conversation row as
    `get_conversation` reads it, created). Never a second row for the same pair (the unique key decides a race).

    A new chat starts in `mode`. A chat a person starts (`mode == "human"` with a `user`) is a takeover from the
    first moment: `mode_version` 1, who/when, the event line "<name> started this chat" (event `chat_started`) and
    the person as participant. An existing conversation is returned untouched (mode, preview and window included).
    `connection` has the keys id, phone_number_id and domain_key.
    """
    from whatsapp.service import session_id_for  # lazy: whatsapp.service imports this module

    if mode not in ("bot", "human"):
        raise ValueError(f"unknown mode {mode!r}")
    session_id = session_id_for(connection["phone_number_id"], wa_id)
    started_by_person = mode == "human" and user is not None
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT tenant_id FROM domains WHERE key = %s ORDER BY id LIMIT 1", (connection["domain_key"],))
        owner = cur.fetchone()
        cur.execute(
            """
            INSERT INTO wa_conversations (session_id, connection_id, phone_number_id, wa_id, tenant_id, domain_key,
                                          mode, mode_version, mode_changed_at, mode_changed_by, live_since)
            VALUES (%(session)s, %(connection)s, %(pnid)s, %(wa_id)s, %(tenant)s, %(domain)s, %(mode)s,
                    %(version)s, CASE WHEN %(person)s THEN clock_timestamp() END, %(by)s, clock_timestamp())
            ON CONFLICT DO NOTHING
            RETURNING id
            """,
            {
                "session": session_id,
                "connection": connection["id"],
                "pnid": connection["phone_number_id"],
                "wa_id": wa_id,
                "tenant": owner["tenant_id"] if owner else None,
                "domain": connection["domain_key"],
                "mode": mode,
                "version": 1 if started_by_person else 0,
                "person": started_by_person,
                "by": user["id"] if started_by_person else None,
            },
        )
        row = cur.fetchone()
        created = row is not None
        if created:
            conversation_id = row["id"]
            with conn.cursor() as plain:  # the shared import reads its result by position
                import_session_history(plain, conversation_id)
            if started_by_person:
                name = _user_name(user) or "Someone"
                _insert_message(
                    cur, conversation_id, "event", "system", "event", f"{name} started this chat", None,
                    user=user, event="chat_started",
                )  # fmt: skip
                _touch_participant(cur, conversation_id, user)
        else:
            cur.execute(
                "SELECT id FROM wa_conversations WHERE phone_number_id = %s AND wa_id = %s",
                (connection["phone_number_id"], wa_id),
            )
            conversation_id = cur.fetchone()["id"]
        cur.execute(_conversation_select() + "WHERE c.id = %s", (conversation_id,))
        return cur.fetchone(), created


@with_connection
def rekey_conversation(conn, conversation_id: int, wa_id: str) -> int:
    """
    Make *wa_id* (the customer's real WhatsApp ID, as Meta reports it) the key of conversation *conversation_id*.
    Returns the id of the conversation that now holds this customer.

    No conversation for (business number, wa_id) yet: the row gets the new `wa_id` and chat `session_id`, under the
    row lock. One exists already: its id is returned, and the given conversation is deleted when it holds nothing but
    event lines (a chat just made by "New chat" under the number as typed). A conversation with real messages is
    kept as it is. Unchanged when `wa_id` is already the key.
    """
    from whatsapp.service import session_id_for  # lazy: whatsapp.service imports this module

    with conn.cursor(row_factory=dict_row) as cur:
        _lock(cur, conversation_id)
        cur.execute("SELECT phone_number_id, wa_id FROM wa_conversations WHERE id = %s", (conversation_id,))
        mine = cur.fetchone()
        if mine["wa_id"] == wa_id:
            return conversation_id
        cur.execute(
            "SELECT id FROM wa_conversations WHERE phone_number_id = %s AND wa_id = %s",
            (mine["phone_number_id"], wa_id),
        )
        other = cur.fetchone()
        if other is None:
            cur.execute(
                "UPDATE wa_conversations SET wa_id = %s, session_id = %s, updated_at = clock_timestamp() WHERE id = %s",
                (wa_id, session_id_for(mine["phone_number_id"], wa_id), conversation_id),
            )
            return conversation_id
        cur.execute(
            "SELECT 1 FROM wa_messages WHERE conversation_id = %s AND direction <> 'event' LIMIT 1", (conversation_id,)
        )
        if cur.fetchone() is None:
            cur.execute("DELETE FROM wa_conversations WHERE id = %s", (conversation_id,))
        return other["id"]


@with_connection
def record_template(
    conn,
    conversation_id: int,
    sender: dict | None,
    text: str,
    template_name: str,
    language: str,
    ok: bool,
    wa_message_id: str | None,
    error: str | None,
    error_code: int | None,
) -> int:
    """
    Record a template send that already went to Meta: an `out` message of kind `template` (sender `human` with the
    user, or `system` without), status `accepted` + wamid, or `failed` + error and code. Moves the latest-message
    fields like a text send. It never touches `last_inbound_at` (a template does not reopen the 24-hour window) or
    the mode. A human send also clears `handoff_requested_at` and makes the person a participant.
    """
    with conn.cursor(row_factory=dict_row) as cur:
        _lock(cur, conversation_id)
        message_id, inserted = _insert_message(
            cur,
            conversation_id,
            "out",
            "human" if sender else "system",
            "template",
            text,
            "accepted" if ok else "failed",
            user=sender,
            wa_message_id=wa_message_id if ok else None,
            template_name=template_name,
            template_language=language,
        )
        if not ok:
            cur.execute(
                "UPDATE wa_messages SET error = %s, error_code = %s WHERE id = %s",
                ((error or None) and error[:ERROR_CHARS], error_code, message_id),
            )
        if not inserted:  # the same wamid was recorded before: nothing new to move
            return message_id
        if sender:
            _touch_participant(cur, conversation_id, sender)
        cur.execute(
            f"""
            UPDATE wa_conversations SET
                handoff_requested_at = CASE WHEN %(human)s THEN NULL ELSE handoff_requested_at END,
                suspected_bot_at = CASE WHEN %(human)s THEN NULL ELSE suspected_bot_at END,
                last_message_at = clock_timestamp(), last_message_preview = %(preview)s,
                last_message_sender = %(who)s, last_message_sender_name = %(name)s, last_outbound_failed = %(failed)s,
                needs_reply = {
                _needs_reply(
                    "%(who)s",
                    handoff="CASE WHEN %(human)s THEN NULL ELSE handoff_requested_at END",
                    suspected="CASE WHEN %(human)s THEN NULL ELSE suspected_bot_at END",
                )
            },
                live_since = COALESCE(live_since, clock_timestamp()), updated_at = clock_timestamp()
            WHERE id = %(id)s
            """,
            {
                "human": sender is not None,
                "preview": _preview("template", text),
                "who": "human" if sender else "system",
                "name": _user_name(sender) if sender else None,
                "failed": not ok,
                "id": conversation_id,
            },
        )
        return message_id


@with_connection
def mark_sent(
    conn, message_id: int, ok: bool, wa_message_id: str | None, error: str | None, error_code: int | None
) -> None:
    """
    The outcome of the Graph send of a claimed message. ok: status `accepted` (only when still `pending`: a
    delivery status may not move backwards) and the wamid is stored. Not ok: `failed` with Meta's error and code.
    """
    with conn.cursor(row_factory=dict_row) as cur:
        if ok:
            cur.execute(
                """
                UPDATE wa_messages SET
                    wa_message_id = COALESCE(%s, wa_message_id),
                    status = CASE WHEN status = 'pending' THEN 'accepted' ELSE status END,
                    updated_at = clock_timestamp()
                WHERE id = %s RETURNING conversation_id
                """,
                (wa_message_id, message_id),
            )
        else:
            cur.execute(
                """
                UPDATE wa_messages SET status = 'failed', error = %s, error_code = %s,
                    wa_message_id = COALESCE(%s, wa_message_id), updated_at = clock_timestamp()
                WHERE id = %s RETURNING conversation_id
                """,
                ((error or None) and error[:ERROR_CHARS], error_code, wa_message_id, message_id),
            )
        row = cur.fetchone()
        if row is None:
            return
        if ok:
            cur.execute(
                "UPDATE wa_conversations SET updated_at = clock_timestamp() WHERE id = %s", (row["conversation_id"],)
            )
        else:
            _mark_conversation_failed(cur, message_id, row["conversation_id"])


@with_connection(autocommit=True)
def set_media(
    conn,
    message_id: int,
    media_id: str | None,
    mime: str | None,
    filename: str | None,
    size: int | None,
    object_key: str | None,
    status: str,
) -> bool:
    """
    The outcome of saving (or fetching again) a message's file: status `stored`, `failed`, `too_large` (or `pending`).
    A value of None leaves the column as it is. Bumps `updated_at` so open threads pick the change up.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE wa_messages SET
                media_id = COALESCE(%s, media_id), media_mime = COALESCE(%s, media_mime),
                media_filename = COALESCE(%s, media_filename), media_size = COALESCE(%s, media_size),
                media_object = COALESCE(%s, media_object), media_status = %s, updated_at = clock_timestamp()
            WHERE id = %s
            """,
            (media_id, mime, filename, size, object_key, status, message_id),
        )
        return cur.rowcount == 1


@with_connection
def apply_status(conn, wa_message_id: str, status: str, error: str | None, error_code: int | None) -> bool:
    """
    Apply a Meta delivery status to the outbound message it is about. A status never moves backwards and `failed`
    always wins. True when the message changed (then its conversation shows in incremental reads too).
    """
    rank = _STATUS_RANK.get(status)
    if rank is None:
        return False
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT id, conversation_id, status FROM wa_messages "
            "WHERE wa_message_id = %s AND direction = 'out' FOR UPDATE",
            (wa_message_id,),
        )
        row = cur.fetchone()
        if row is None:
            return False
        current = _STATUS_RANK.get(row["status"], -1)  # NULL: imported history, delivery unknown
        if status != "failed" and current >= rank:
            return False
        cur.execute(
            """
            UPDATE wa_messages SET status = %s, error = COALESCE(%s, error), error_code = COALESCE(%s, error_code),
                updated_at = clock_timestamp()
            WHERE id = %s
            """,
            (status, (error or None) and error[:ERROR_CHARS], error_code, row["id"]),
        )
        if status == "failed":
            _mark_conversation_failed(cur, row["id"], row["conversation_id"])
        else:
            cur.execute(
                "UPDATE wa_conversations SET updated_at = clock_timestamp() WHERE id = %s", (row["conversation_id"],)
            )
        return True


@with_connection
def flag_handoff(conn, conversation_id: int) -> bool:
    """
    The customer asked for a person: set `handoff_requested_at`, `needs_reply`, and add the event line. True when
    newly flagged; False when already flagged or when a person already has the chat (nothing to ask for).
    """
    with conn.cursor(row_factory=dict_row) as cur:
        locked = _lock(cur, conversation_id)
        if locked["mode"] != "bot" or locked["handoff_requested_at"] is not None:
            return False
        cur.execute(
            """
            UPDATE wa_conversations SET handoff_requested_at = clock_timestamp(), handoff_reminder_sent_at = NULL,
                needs_reply = TRUE, live_since = COALESCE(live_since, clock_timestamp()), updated_at = clock_timestamp()
            WHERE id = %s
            """,
            (conversation_id,),
        )
        _insert_message(
            cur,
            conversation_id,
            "event",
            "system",
            "event",
            "Customer asked for a person",
            None,
            event="person_requested",
        )
        return True


@with_connection(autocommit=True)
def person_request_pending(conn, session_id: str) -> bool:
    """Whether the chat of *session_id* has an open person request (flagged, bot mode). False without a chat."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM wa_conversations "
            "WHERE session_id = %s AND mode = 'bot' AND handoff_requested_at IS NOT NULL",
            (session_id,),
        )
        return cur.fetchone() is not None


@with_connection
def claim_person_reminders(
    conn, older_than_seconds: float, limit: int = 50, max_age_seconds: float | None = None
) -> list[dict]:
    """
    The "still waiting for a person" reminders now due: chats asked for a person at least *older_than_seconds* ago,
    still in bot mode (nobody took over, which clears the flag), not archived or deleted, no reminder sent yet. Each
    is marked in the same statement (`handoff_reminder_sent_at`), so a reminder is claimed once even with several
    instances (FOR UPDATE SKIP LOCKED). Requests older than *max_age_seconds* (default
    config.PERSON_REMINDER_MAX_AGE_SECONDS) are skipped, so stale requests never fire. Returns what the alert needs:
    the conversation fields, `asked_at` and
    `customer_text` (the customer's latest message). The partial index idx_wac_handoff_reminder serves the scan.
    """
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            WITH due AS (
                SELECT id FROM wa_conversations
                WHERE handoff_requested_at IS NOT NULL AND handoff_reminder_sent_at IS NULL AND mode = 'bot'
                  AND archived_at IS NULL AND deleted_at IS NULL
                  AND handoff_requested_at <= clock_timestamp() - make_interval(secs => %s)
                  AND handoff_requested_at > clock_timestamp() - make_interval(secs => %s)
                ORDER BY handoff_requested_at LIMIT %s
                FOR UPDATE SKIP LOCKED
            )
            UPDATE wa_conversations c SET handoff_reminder_sent_at = clock_timestamp()
            FROM due WHERE c.id = due.id
            RETURNING c.id, c.channel, c.domain_key, c.tenant_id, c.contact_name, c.wa_id,
                      c.handoff_requested_at AS asked_at,
                      (SELECT m.body FROM wa_messages m
                       WHERE m.conversation_id = c.id AND m.direction = 'in' AND m.sender = 'customer'
                         AND m.body IS NOT NULL
                       ORDER BY m.id DESC LIMIT 1) AS customer_text
            """,
            (
                older_than_seconds,
                config.PERSON_REMINDER_MAX_AGE_SECONDS if max_age_seconds is None else max_age_seconds,
                limit,
            ),
        )
        return cur.fetchall()


@with_connection
def set_mode(conn, conversation_id: int, mode: str, user: dict, reason: str) -> bool:
    """
    Take over (`human`) or hand back (`bot`), under the row lock. True when the mode changed; False (and no new
    event line) when the chat was already in that mode. `reason` ("button" / "typing") is for the caller's log.
    """
    if mode not in ("bot", "human"):
        raise ValueError(f"unknown mode {mode!r}")
    with conn.cursor(row_factory=dict_row) as cur:
        locked = _lock(cur, conversation_id)
        if locked["mode"] == mode:
            return False
        _switch_mode(cur, locked, mode, user)
        return True


_ORGANISE_ACTIONS = {
    # action -> (column, event name, "<name> ..." line, applies when the column is currently set)
    "archive": ("archived", "archived", "archived this chat", False),
    "unarchive": ("archived", "restored", "restored this chat", True),
    "delete": ("deleted", "deleted", "deleted this chat", False),
}


@with_connection
def organise(conn, tenant_id: int | None, ids: list[int], action: str, user: dict) -> dict[int, str]:
    """
    Archive, restore or soft-delete chats, as one transaction for all *ids* (at most 100). Returns {id: result}:
    `changed`, `unchanged` (already in that state) or `not_found` (no such chat, another tenant's, or deleted).
    Rows are locked in id order, so two bulk calls cannot deadlock. Every changed chat gets an event line and moves
    in the incremental reads (`updated_at`). *tenant_id* None: every tenant (admins).
    """
    with conn.cursor(row_factory=dict_row) as cur:
        return organise_with(cur, tenant_id, ids, action, user)


def organise_with(cur, tenant_id: int | None, ids: list[int], action: str, user: dict) -> dict[int, str]:
    """organise() on the caller's cursor (dict rows, inside its transaction): an enquiry archives or deletes its chat
    in the same transaction as its own change."""
    column, event, text, wants_set = _ORGANISE_ACTIONS[action]
    line = f"{_user_name(user) or 'Someone'} {text}"
    if not ids:
        return {}
    cur.execute(
        """
        SELECT id, archived_at IS NOT NULL AS archived FROM wa_conversations
        WHERE id = ANY(%(ids)s) AND deleted_at IS NULL AND (%(t)s::int IS NULL OR tenant_id = %(t)s::int)
        ORDER BY id FOR UPDATE
        """,
        {"ids": ids, "t": tenant_id},
    )
    found = {row["id"]: row["archived"] for row in cur.fetchall()}
    todo = [i for i, archived in found.items() if action == "delete" or archived == wants_set]
    if todo:
        cur.execute(
            f"""
            UPDATE wa_conversations SET
                {column}_at = {"NULL" if action == "unarchive" else "clock_timestamp()"},
                {column}_by = {"NULL" if action == "unarchive" else "%(user)s"}, updated_at = clock_timestamp()
            WHERE id = ANY(%(todo)s)
            """,
            {"todo": todo, "user": user["id"]},
        )
        cur.execute(
            """
            INSERT INTO wa_messages (conversation_id, direction, sender, sender_user_id, sender_name, kind, body,
                                     event, created_at, updated_at)
            SELECT t, 'event', 'system', %(user)s, %(name)s, 'event', %(line)s, %(event)s,
                   clock_timestamp(), clock_timestamp()
            FROM unnest(%(todo)s::bigint[]) AS t
            """,
            {"todo": todo, "user": user["id"], "name": _user_name(user), "line": line, "event": event},
        )
    changed = set(todo)
    return {i: "not_found" if i not in found else "changed" if i in changed else "unchanged" for i in ids}


# -- reads -----------------------------------------------------------------------------------------------------

_CONVERSATION_SELECT = """
    SELECT c.*{extra}, t.name AS tenant_name, COALESCE(u.display_name, u.email) AS mode_changed_by_name,
           wc.display_number, wc.verified_name, wc.removed_at AS connection_removed_at
    FROM wa_conversations c
    LEFT JOIN tenants t ON t.id = c.tenant_id
    LEFT JOIN users u ON u.id = c.mode_changed_by
    LEFT JOIN whatsapp_connections wc ON wc.id = c.connection_id
"""


def _conversation_select(extra: str = "") -> str:
    return _CONVERSATION_SELECT.format(extra=extra)


@with_connection(autocommit=True)
def get_conversation(conn, conversation_id: int) -> dict | None:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(_conversation_select() + "WHERE c.id = %s", (conversation_id,))
        return cur.fetchone()


@with_connection(autocommit=True)
def latest_message(conn, conversation_id: int) -> dict | None:
    """The newest customer, bot or person message of a chat (event lines are not messages), or None."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT * FROM wa_messages WHERE conversation_id = %s AND direction IN ('in', 'out') "
            "ORDER BY id DESC LIMIT 1",
            (conversation_id,),
        )
        return cur.fetchone()


@with_connection(autocommit=True)
def find_conversation(conn, phone_number_id: str, wa_id: str) -> dict | None:
    """The conversation of (business number, customer), or None."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(_conversation_select() + "WHERE c.phone_number_id = %s AND c.wa_id = %s", (phone_number_id, wa_id))
        return cur.fetchone()


@with_connection(autocommit=True)
def get_message(conn, message_id: int) -> dict | None:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT * FROM wa_messages WHERE id = %s", (message_id,))
        return cur.fetchone()


def _scope_clauses(tenant_id: int | None, filters: Filters, params: dict[str, Any]) -> list[str]:
    """Who may see it (tenant) and the site/number/channel selects: these bound `changes` too."""
    clauses = []
    if tenant_id is not None:
        clauses.append("c.tenant_id = %(tenant)s")
        params["tenant"] = tenant_id
    if filters.connection_id:
        clauses.append("c.connection_id = %(connection)s")
        params["connection"] = filters.connection_id
    if filters.domain_key:
        clauses.append("c.domain_key = %(domain)s")
        params["domain"] = filters.domain_key
    if filters.channel:
        clauses.append("c.channel = %(channel)s")
        params["channel"] = filters.channel
    return clauses


def _view_clauses(filters: Filters, params: dict[str, Any]) -> list[str]:
    """
    What the tabs, the date range and the search box select (and that a chat is not deleted or archived out of the
    view): `changes` reports whether a row still fits these.
    """
    clauses = [
        "c.deleted_at IS NULL",
        "c.archived_at IS NOT NULL" if filters.view == "archived" else "c.archived_at IS NULL",
    ]
    if filters.view == "needs_reply":
        clauses.append("c.needs_reply")
    elif filters.view == "mine":
        if filters.user_id is None:
            raise ValueError("view 'mine' needs user_id")
        clauses.append("EXISTS (SELECT 1 FROM wa_participants p WHERE p.conversation_id = c.id AND p.user_id = %(me)s)")
        params["me"] = filters.user_id
    elif filters.view not in ("all", "archived"):
        raise ValueError(f"unknown view {filters.view!r}")
    if filters.date_from is not None:
        clauses.append("c.last_message_at >= %(date_from)s")
        params["date_from"] = filters.date_from
    if filters.date_to is not None:
        clauses.append("c.last_message_at < %(date_to)s")
        params["date_to"] = filters.date_to
    q = (filters.q or "").strip()[:100]
    if q:
        digits = re.sub(r"[+\s-]", "", q)
        if re.fullmatch(r"[0-9]{3,}", digits):
            clauses.append("c.wa_id LIKE %(q)s")
            params["q"] = f"%{_escape_like(digits)}%"
        else:
            clauses.append("lower(c.contact_name) LIKE %(q)s")
            params["q"] = f"%{_escape_like(q.lower())}%"
    return clauses


@with_connection(autocommit=True)
def list_conversations(
    conn, tenant_id: int | None, filters: Filters, after: tuple[datetime, int] | None, limit: int
) -> list[dict]:
    """
    One page, newest message first (`last_message_at DESC, id DESC`). `after` is the (last_message_at, id) of the
    last row of the previous page. tenant_id None: every tenant (admins).
    """
    params: dict[str, Any] = {"limit": limit}
    clauses = [*_scope_clauses(tenant_id, filters, params), *_view_clauses(filters, params)]
    if after is not None:
        clauses.append("(c.last_message_at, c.id) < (%(after_at)s, %(after_id)s)")
        params["after_at"], params["after_id"] = after
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"{_conversation_select()} {where} ORDER BY c.last_message_at DESC, c.id DESC LIMIT %(limit)s", params
        )
        return cur.fetchall()


@with_connection(autocommit=True)
def changed_conversations(conn, tenant_id: int | None, filters: Filters, since: datetime, limit: int) -> list[dict]:
    """
    Conversations of the scope (tenant, connection, site) changed after `since` minus the overlap, oldest change
    first, at most `limit`. Each row has `matches`: whether it still fits the view and the search (a client drops
    rows with matches false).
    """
    params: dict[str, Any] = {"limit": limit, "since": since - CHANGES_OVERLAP}
    scope = [*_scope_clauses(tenant_id, filters, params), "c.updated_at > %(since)s"]
    matches = " AND ".join(_view_clauses(filters, params))
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"{_conversation_select(f', ({matches}) AS matches')} WHERE {' AND '.join(scope)} "
            "ORDER BY c.updated_at, c.id LIMIT %(limit)s",
            params,
        )
        return cur.fetchall()


@with_connection(autocommit=True)
def thread(conn, conversation_id: int, before_id: int | None, limit: int) -> list[dict]:
    """Messages of a chat, newest first; `before_id` pages back (messages with a smaller id)."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT * FROM wa_messages WHERE conversation_id = %(c)s AND (%(b)s::bigint IS NULL OR id < %(b)s) "
            "ORDER BY id DESC LIMIT %(limit)s",
            {"c": conversation_id, "b": before_id, "limit": limit},
        )
        return cur.fetchall()


@with_connection(autocommit=True)
def changed_messages(conn, conversation_id: int, since: datetime, limit: int = 200) -> list[dict]:
    """Messages of a chat new or changed after `since` minus the overlap (status updates included), by id."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT * FROM wa_messages WHERE conversation_id = %s AND updated_at > %s ORDER BY id LIMIT %s",
            (conversation_id, since - CHANGES_OVERLAP, limit),
        )
        return cur.fetchall()


@with_connection(autocommit=True)
def filter_options(conn, tenant_id: int | None) -> dict:
    """The WhatsApp numbers and sites a tenant (None: all) can filter by."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT wc.id, wc.phone_number_id, wc.display_number, wc.verified_name, wc.domain_key
            FROM whatsapp_connections wc
            WHERE wc.removed_at IS NULL
              AND (%(t)s::int IS NULL
                   OR (SELECT d.tenant_id FROM domains d WHERE d.key = wc.domain_key
                       ORDER BY d.id LIMIT 1) = %(t)s::int)
            ORDER BY wc.created_at, wc.id
            """,
            {"t": tenant_id},
        )
        connections = cur.fetchall()
        # The sites of the tenant: web chats come from them, WhatsApp chats from the sites of the numbers.
        cur.execute(
            "SELECT DISTINCT key FROM domains WHERE %(t)s::int IS NULL OR tenant_id = %(t)s::int", {"t": tenant_id}
        )
        sites = {r["key"] for r in cur.fetchall()}
    return {"connections": connections, "domain_keys": sorted(sites | {c["domain_key"] for c in connections})}


@with_connection(autocommit=True)
def count_needing_a_person(conn, tenant_id: int | None) -> int:
    """How many visible chats need a person (needs_reply, not archived or deleted); tenant None: every tenant."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT count(*) FROM wa_conversations
            WHERE needs_reply AND archived_at IS NULL AND deleted_at IS NULL
              AND (%(t)s::int IS NULL OR tenant_id = %(t)s::int)
            """,
            {"t": tenant_id},
        )
        return cur.fetchone()[0]


@with_connection(autocommit=True)
def db_now(conn) -> datetime:
    """The database clock (the basis of every `since` cursor: one clock, not the web instances')."""
    with conn.cursor() as cur:
        cur.execute("SELECT clock_timestamp()")
        return cur.fetchone()[0].astimezone(UTC)
