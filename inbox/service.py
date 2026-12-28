"""
What the WhatsApp inbox lets a person see and do: who may open which chat, the list / thread / incremental reads
shaped for the API (opaque `since` and `cursor` strings), take over, hand back, and send a text as a person.

The tenant rule lives here and nowhere else: a user sees the chats of their own tenant, an admin all of them; a chat
of another tenant answers "No such chat." (404) so ids leak nothing. Writes also need an enabled tenant or an admin.
No database connection is held across the Graph call.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from cryptography.fernet import InvalidToken

from core import config
from core.errors import ServiceError
from inbox import media as inbox_media
from inbox import media_rules, media_store, repository, web
from tenancy import repository as tenants
from whatsapp import client
from whatsapp import repository as whatsapp_repository
from whatsapp import service as whatsapp_service
from whatsapp.client import TOKEN_ERROR_CODES
from whatsapp.input import SEND_HINTS

logger = logging.getLogger(__name__)

WINDOW = timedelta(hours=24)
WINDOW_MARGIN = timedelta(seconds=60)
MAX_TEXT = 4096
LIST_DEFAULT, LIST_MAX = 30, 50
THREAD_DEFAULT, THREAD_MAX = 50, 100
CHANGES_MAX = 200
REASONS = ("button", "typing")
_NO_TENANT = -1  # a non-admin without a tenant sees nothing (None would mean "every tenant")


class InboxError(ServiceError):
    """An inbox request the API answers with `status`, a safe message and an optional machine `code`."""

    def __init__(self, message: str, status: int, code: str | None = None):
        super().__init__(message, status)
        self.code = code


def _no_chat() -> InboxError:
    return InboxError("No such chat.", 404)


def _require_whatsapp(conversation: dict) -> None:
    """Templates and files only exist for WhatsApp chats (a website chat has no 24-hour window, no Meta): 409."""
    if conversation["channel"] != "whatsapp":
        raise InboxError("Templates and files are only for WhatsApp chats.", 409, "web_not_supported")


# -- cursors ---------------------------------------------------------------------------------------------------


def _encode(payload: Any) -> str:
    raw = json.dumps(payload, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode(text: str, what: str) -> Any:
    try:
        return json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))
    except (ValueError, binascii.Error, RecursionError) as exc:
        raise InboxError(f"Invalid {what}.", 400) from exc


# Bounds that keep a hostile value from reaching SQL or datetime arithmetic (BIGINT ids; plausible moments only).
MAX_ID = 2**63 - 1
_MIN_MOMENT = datetime(2000, 1, 1, tzinfo=UTC)
_MAX_MOMENT = datetime(2200, 1, 1, tzinfo=UTC)


def _moment(value: Any, what: str) -> datetime:
    """An ISO timestamp from a cursor, in UTC, within a plausible range; anything else is a 400."""
    try:
        moment = datetime.fromisoformat(value)
        moment = moment if moment.tzinfo else moment.replace(tzinfo=UTC)
        moment = moment.astimezone(UTC)
    except (TypeError, ValueError, OverflowError) as exc:
        raise InboxError(f"Invalid {what}.", 400) from exc
    if not _MIN_MOMENT <= moment <= _MAX_MOMENT:
        raise InboxError(f"Invalid {what}.", 400)
    return moment


def check_id(value: Any, what: str) -> int:
    """A positive BIGINT id, else a 400 (`what` names the parameter)."""
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_ID:
        raise InboxError(f"Invalid {what}.", 400)
    return value


def encode_since(moment: datetime) -> str:
    return _encode(moment.astimezone(UTC).isoformat())


def decode_since(text: str | None) -> datetime:
    if not text:
        raise InboxError("since is required.", 400)
    return _moment(_decode(text, "since"), "since")


def _encode_cursor(row: dict) -> str:
    return _encode([row["last_message_at"].astimezone(UTC).isoformat(), row["id"]])


def _decode_cursor(text: str) -> tuple[datetime, int]:
    value = _decode(text, "cursor")
    try:
        at, row_id = value[0], value[1]
    except (TypeError, IndexError, KeyError) as exc:
        raise InboxError("Invalid cursor.", 400) from exc
    return _moment(at, "cursor"), check_id(row_id, "cursor")


# -- access ----------------------------------------------------------------------------------------------------


def _tenant_scope(user: dict, params: Mapping[str, str] | None = None) -> int | None:
    """The tenant id a query is limited to; None = every tenant (admins without a tenant filter)."""
    if not user["is_admin"]:
        return user["tenant_id"] if user.get("tenant_id") is not None else _NO_TENANT
    raw = (params or {}).get("tenant_id")
    if raw in (None, ""):
        return None
    try:
        tenant_id = int(raw)
    except ValueError as exc:
        raise InboxError("Invalid tenant_id.", 400) from exc
    if not -(2**31) <= tenant_id < 2**31:
        raise InboxError("Invalid tenant_id.", 400)
    return tenant_id


def _require_active(user: dict) -> None:
    tenant = tenants.find_tenant(user["tenant_id"]) if user.get("tenant_id") is not None else None
    if not user["is_admin"] and not (tenant and tenant["enabled"]):
        raise InboxError("Your account is not active yet, so the inbox is read-only.", 403)


def _visible(user: dict, conversation_id: int) -> dict:
    if not 1 <= conversation_id <= MAX_ID:  # no such id can exist (and BIGINT would overflow)
        raise _no_chat()
    row = repository.get_conversation(conversation_id)
    if row is None or row["deleted_at"] is not None:  # a deleted chat is gone for everyone
        raise _no_chat()
    if not user["is_admin"] and row["tenant_id"] != user.get("tenant_id"):
        raise _no_chat()
    return row


# -- shaping ---------------------------------------------------------------------------------------------------


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment else None


def _display_name(row: dict) -> str:
    """The contact's name; else the number (WhatsApp) or "Web visitor" with the tail of the chat session (web)."""
    if row["contact_name"]:
        return row["contact_name"]
    if row["channel"] == "web":
        return f"Web visitor {row['session_id'][-4:]}"
    return f"+{row['wa_id']}"


def conversation_json(row: dict) -> dict:
    inbound = row.get("last_inbound_at")
    whatsapp = row["channel"] == "whatsapp"  # only WhatsApp has the 24-hour window and the number fields
    return {
        "id": row["id"],
        "channel": row["channel"],
        "session_id": row["session_id"],
        "connection_id": row["connection_id"],
        "business_number": (row.get("display_number") or row["phone_number_id"]) if whatsapp else None,
        "domain_key": row["domain_key"],
        "tenant_id": row["tenant_id"],
        "tenant_name": row.get("tenant_name"),
        "wa_id": row["wa_id"],
        "contact_name": row["contact_name"],
        "display_name": _display_name(row),
        "mode": row["mode"],
        "mode_changed_at": _iso(row["mode_changed_at"]),
        "mode_changed_by_name": row.get("mode_changed_by_name"),
        "handoff_requested_at": _iso(row["handoff_requested_at"]),
        "suspected_bot_at": _iso(row.get("suspected_bot_at")),
        "needs_reply": row["needs_reply"],
        "connection_removed": row.get("connection_removed_at") is not None,
        "archived_at": _iso(row.get("archived_at")),
        "last_inbound_at": _iso(inbound),
        "window_closes_at": _iso(inbound + WINDOW) if inbound and whatsapp else None,
        "last_message_at": _iso(row["last_message_at"]),
        "last_message_preview": row["last_message_preview"],
        "last_message_sender": row["last_message_sender"],
        "last_message_sender_name": row["last_message_sender_name"],
        "last_outbound_failed": row["last_outbound_failed"],
        "updated_at": _iso(row["updated_at"]),
    }


def media_json(row: dict) -> dict | None:
    """The file of a message (api.md "Message.media"); the URL is the authenticated endpoint, never a storage link."""
    if not row.get("media_status"):
        return None
    return {
        "url": f"/api/inbox/media/{row['id']}",
        "mime": row.get("media_mime"),
        "filename": row.get("media_filename"),
        "size": row.get("media_size"),
        "status": row["media_status"],
    }


def message_json(row: dict) -> dict:
    return {
        "id": row["id"],
        "conversation_id": row["conversation_id"],
        "direction": row["direction"],
        "sender": row["sender"],
        "sender_user_id": row["sender_user_id"],
        "sender_name": row["sender_name"],
        "kind": row["kind"],
        "body": row["body"],
        "event": row["event"],
        "template_name": row["template_name"],
        "status": row["status"],
        "error": row["error"],
        "error_code": row["error_code"],
        "hint": SEND_HINTS.get(row["error_code"]) if row["error_code"] is not None else None,
        "media": media_json(row),
        "created_at": _iso(row["created_at"]),
        "updated_at": _iso(row["updated_at"]),
    }


# -- reads -----------------------------------------------------------------------------------------------------


def _int_param(params: Mapping[str, str], name: str, default: int, low: int, high: int) -> int:
    raw = params.get(name)
    if raw in (None, ""):
        return default
    try:
        return max(low, min(high, int(raw)))
    except ValueError as exc:
        raise InboxError(f"Invalid {name}.", 400) from exc


def _range_bound(params: Mapping[str, str], name: str) -> datetime | None:
    raw = (params.get(name) or "").strip()
    return _moment(raw, name) if raw else None


def _filters(user: dict, params: Mapping[str, str]) -> repository.Filters:
    view = (params.get("view") or "all").strip()
    if view not in ("all", "needs_reply", "mine", "archived"):
        raise InboxError("Unknown view.", 400)
    channel = (params.get("channel") or "").strip()
    if channel not in ("", "whatsapp", "web"):
        raise InboxError("Unknown channel.", 400)
    return repository.Filters(
        view=view,
        channel=channel or None,
        date_from=_range_bound(params, "from"),
        date_to=_range_bound(params, "to"),
        user_id=user["id"],
        q=(params.get("q") or "").strip()[:100],
        connection_id=(params.get("connection_id") or "").strip() or None,
        domain_key=(params.get("domain") or "").strip() or None,
    )


def list_conversations(user: dict, params: Mapping[str, str]) -> dict:
    since = repository.db_now()
    limit = _int_param(params, "limit", LIST_DEFAULT, 1, LIST_MAX)
    cursor = params.get("cursor")
    rows = repository.list_conversations(
        _tenant_scope(user, params),
        _filters(user, params),
        _decode_cursor(cursor) if cursor else None,
        limit + 1,
    )
    page = rows[:limit]
    return {
        "conversations": [conversation_json(r) for r in page],
        "next_cursor": _encode_cursor(page[-1]) if len(rows) > limit else None,
        "since": encode_since(since),
    }


def conversation_changes(user: dict, params: Mapping[str, str]) -> dict:
    since = repository.db_now()
    after = decode_since(params.get("since"))
    rows = repository.changed_conversations(_tenant_scope(user, params), _filters(user, params), after, CHANGES_MAX)
    return {
        "conversations": [{**conversation_json(r), "matches": bool(r["matches"])} for r in rows],
        "since": encode_since(since),
    }


def open_conversation(user: dict, conversation_id: int) -> dict:
    since = repository.db_now()
    conversation = _visible(user, conversation_id)
    rows = repository.thread(conversation_id, None, THREAD_DEFAULT + 1)
    return {
        "conversation": conversation_json(conversation),
        "messages": [message_json(r) for r in reversed(rows[:THREAD_DEFAULT])],
        "has_more": len(rows) > THREAD_DEFAULT,
        "since": encode_since(since),
    }


def older_messages(user: dict, conversation_id: int, before_id: int, limit: int = THREAD_DEFAULT) -> dict:
    _visible(user, conversation_id)
    before_id = check_id(before_id, "before")
    limit = max(1, min(THREAD_MAX, limit))
    rows = repository.thread(conversation_id, before_id, limit + 1)
    return {"messages": [message_json(r) for r in reversed(rows[:limit])], "has_more": len(rows) > limit}


def thread_changes(user: dict, conversation_id: int, since: str | None) -> dict:
    now = repository.db_now()
    conversation = _visible(user, conversation_id)
    after = decode_since(since)
    rows = repository.changed_messages(conversation_id, after, CHANGES_MAX)
    return {
        "conversation": conversation_json(conversation),
        "messages": [message_json(r) for r in rows],
        "since": encode_since(now),
    }


def attention_count(user: dict) -> dict:
    """The number on the Inbox menu item: chats waiting for a person, in the user's account."""
    return {"count": repository.count_needing_a_person(_tenant_scope(user))}


def filters(user: dict) -> dict:
    options = repository.filter_options(_tenant_scope(user))
    return {
        "connections": [
            {
                "id": c["id"],
                "business_number": c["display_number"] or c["phone_number_id"],
                "verified_name": c["verified_name"],
                "domain_key": c["domain_key"],
            }
            for c in options["connections"]
        ],
        "domain_keys": options["domain_keys"],
    }


# -- writes ----------------------------------------------------------------------------------------------------


def _log_write(action: str, conversation: dict, user: dict, outcome: str, started: float) -> None:
    logger.info(
        "[INBOX] action=%s conversation=%s tenant=%s user=%s outcome=%s latency_ms=%d",
        action,
        conversation["id"],
        conversation["tenant_id"],
        user["id"],
        outcome,
        (time.monotonic() - started) * 1000,
    )


def _set_mode(user: dict, conversation_id: int, mode: str, reason: str, action: str) -> tuple[dict, bool]:
    """Change the mode. Returns the conversation row as it is afterwards and whether the mode changed."""
    started = time.monotonic()
    _require_active(user)
    conversation = _visible(user, conversation_id)
    try:
        changed = repository.set_mode(conversation_id, mode, user, reason)
    except repository.ConversationNotFound as exc:
        raise _no_chat() from exc
    _log_write(action, conversation, user, "changed" if changed else "unchanged", started)
    return repository.get_conversation(conversation_id), changed


def _change_mode(user: dict, conversation_id: int, mode: str, reason: str, action: str) -> dict:
    row, changed = _set_mode(user, conversation_id, mode, reason, action)
    return {"conversation": conversation_json(row), "changed": changed}


def take_over(user: dict, conversation_id: int, reason: str) -> dict:
    if reason not in REASONS:
        raise InboxError("Unknown reason.", 400)
    return _change_mode(user, conversation_id, "human", reason, "takeover")


def hand_back(user: dict, conversation_id: int) -> dict:
    """
    Hand the chat back to the bot. When the customer's latest message is still unanswered (they wrote while a person
    had the chat) and the 24-hour window is open, the bot answers it now, inside this request. `bot_replied` says
    whether it did. A failure of that reply never undoes the hand back.
    """
    started = time.monotonic()
    row, changed = _set_mode(user, conversation_id, "bot", "button", "handback")
    replied = False
    if changed and row["last_message_sender"] == "customer" and (row["channel"] == "web" or _window_open(row)):
        replied = _answer_waiting_message(row)
        _log_write("handback_reply", row, user, "replied" if replied else "none", started)
        if replied:
            row = repository.get_conversation(conversation_id)
    return {"conversation": conversation_json(row), "changed": changed, "bot_replied": replied}


def _answer_waiting_message(conversation: dict) -> bool:
    """The bot answers the customer's latest message. Never raises; False when nothing was sent."""
    try:
        waiting = repository.latest_message(conversation["id"])
        if waiting is None or waiting["sender"] != "customer":
            return False
        if conversation["channel"] == "web":  # no number, no window: the widget gets the answer on its next poll
            return web.reply_after_handback(conversation, waiting)
        return whatsapp_service.reply_after_handback(_credentials(conversation), conversation, waiting)
    except InboxError:  # the number is no longer connected: nothing can be sent
        return False
    except Exception:
        logger.exception("[INBOX] conversation=%s the reply after the hand back failed", conversation["id"])
        return False


def _clean_text(text: Any) -> str:
    value = text.strip() if isinstance(text, str) else ""
    if not value:
        raise InboxError("Type a message.", 400)
    if len(value) > MAX_TEXT:
        raise InboxError(f"A message can be at most {MAX_TEXT} characters.", 400)
    return value


def _window_open(conversation: dict) -> bool:
    inbound = conversation.get("last_inbound_at")
    return inbound is not None and datetime.now(UTC) < inbound + WINDOW - WINDOW_MARGIN


def _credentials(conversation: dict) -> dict:
    """The connection with its decrypted token; `no_connection` when it was removed or cannot be decrypted."""
    try:
        connection = whatsapp_repository.get_connection_with_credentials(conversation["connection_id"])
    except InvalidToken:
        connection = None
    if connection is None:
        raise InboxError("This chat's WhatsApp number is no longer connected.", 409, "no_connection")
    return connection


def _remember_in_bot_history(conversation: dict, user: dict, text: str) -> None:
    """The bot must know what the person said: an AI message tagged with who wrote it."""
    from langchain_core.messages import AIMessage

    from chat import handover
    from chat.history import get_session_history

    try:
        get_session_history(conversation["session_id"]).add_messages(
            [AIMessage(content=text, additional_kwargs=handover.tag("human", user))]
        )
    except Exception:
        logger.exception("[INBOX] conversation=%s sent but the bot history write failed", conversation["id"])


def _send_web_text(user: dict, conversation: dict, body: str, started: float) -> dict:
    """
    A person's reply in a website chat: nothing to send to Meta. It is claimed under the row lock (taking over first
    when the bot has the chat), stored as an outgoing person message, and added to the bot's memory like a WhatsApp
    reply; the visitor's widget gets it on its next poll.
    """
    try:
        message_id, _ = repository.claim_human_message(conversation["id"], user, "text", body, status="sent")
    except repository.ConversationNotFound as exc:
        raise _no_chat() from exc
    _remember_in_bot_history(conversation, user, body)
    _log_write("send", conversation, user, "sent", started)
    return {
        "message": message_json(repository.get_message(message_id)),
        "conversation": conversation_json(repository.get_conversation(conversation["id"])),
    }


def send_text(user: dict, conversation_id: int, text: str) -> dict:
    started = time.monotonic()
    _require_active(user)
    conversation = _visible(user, conversation_id)
    body = _clean_text(text)
    if conversation["channel"] == "web":
        return _send_web_text(user, conversation, body, started)
    if not _window_open(conversation):
        _log_write("send", conversation, user, "window_closed", started)
        raise InboxError("The 24-hour window is closed. Only an approved template can be sent.", 409, "window_closed")
    try:
        connection = _credentials(conversation)
    except InboxError:
        _log_write("send", conversation, user, "no_connection", started)
        raise
    try:
        message_id, _ = repository.claim_human_message(conversation_id, user, "text", body)
    except repository.ConversationNotFound as exc:
        raise _no_chat() from exc

    # No database connection is held here: the Graph call can take seconds.
    result = client.send_text(connection["phone_number_id"], connection["access_token"], conversation["wa_id"], body)

    if result.ok:
        messages = (result.data or {}).get("messages") or [{}]
        repository.mark_sent(message_id, True, messages[0].get("id"), None, None)
        _remember_in_bot_history(conversation, user, body)
        outcome = "sent"
    else:
        token = connection["access_token"]
        error = (result.error or "send failed").replace(token, "[token]")
        repository.mark_sent(message_id, False, None, error, result.code)
        if result.token_problem:
            whatsapp_repository.mark_error(connection["id"], error, needs_attention=True)
        outcome = f"failed_{result.code}" if result.code is not None else "failed"
    _log_write("send", conversation, user, outcome, started)
    return {
        "message": message_json(repository.get_message(message_id)),
        "conversation": conversation_json(repository.get_conversation(conversation_id)),
    }


# -- templates (phase 2) ---------------------------------------------------------------------------------------


def _template_fields(data: Mapping[str, Any]) -> tuple[str, str, Any, Any]:
    name, language = data.get("template"), data.get("language")
    if not (isinstance(name, str) and name.strip() and isinstance(language, str) and language.strip()):
        raise InboxError("Choose a template.", 400)
    return name.strip(), language.strip(), data.get("body_params"), data.get("header_params")


def _send_template_into(
    user: dict,
    conversation: dict,
    connection: dict,
    data: Mapping[str, Any],
    started: float,
    action: str,
    validated: bool = False,
) -> dict:
    """Take over, send the template into *conversation* and record it. Returns {message, conversation}."""
    from whatsapp import outreach

    name, language, body_params, header_params = _template_fields(data)
    try:
        # Validation first (no Graph call, nothing recorded) so a bad request never takes the chat over.
        # `validated`: the caller just did it (and created the chat after), so do not ask Meta's list again.
        if not validated:
            outreach.check_template_request(
                connection, conversation["wa_id"], name, language, body_params, header_params
            )
    except outreach.OutreachError as exc:
        _log_write(action, conversation, user, f"rejected_{exc.status}", started)
        raise InboxError(exc.message, exc.status) from exc
    try:
        repository.set_mode(conversation["id"], "human", user, "template")
    except repository.ConversationNotFound as exc:
        raise _no_chat() from exc
    try:
        result = outreach.send_template(
            connection,
            conversation["wa_id"],
            name,
            language,
            body_params,
            header_params,
            sender=user,
            conversation_id=conversation["id"],
        )
    except outreach.OutreachError as exc:
        _log_write(action, conversation, user, f"rejected_{exc.status}", started)
        raise InboxError(exc.message, exc.status) from exc
    if not result["ok"] and result.get("code") in TOKEN_ERROR_CODES:
        whatsapp_repository.mark_error(connection["id"], result["error"], needs_attention=True)
    _log_write(action, conversation, user, "sent" if result["ok"] else f"failed_{result.get('code')}", started)
    message_id = result.get("message_id")
    if message_id is None:
        raise InboxError("The template was sent but could not be recorded in the inbox. Refresh the chat.", 502)
    final_id = result.get("conversation_id") or conversation["id"]
    if final_id != conversation["id"]:
        # Meta's wa_id belongs to a chat that already existed: the message went there, so a person has it now.
        repository.set_mode(final_id, "human", user, "template")
    return {
        "message": message_json(repository.get_message(message_id)),
        "conversation": conversation_json(repository.get_conversation(final_id)),
    }


def send_template(user: dict, conversation_id: int, data: Mapping[str, Any]) -> dict:
    started = time.monotonic()
    _require_active(user)
    conversation = _visible(user, conversation_id)
    _require_whatsapp(conversation)
    connection = _credentials(conversation)
    return _send_template_into(user, conversation, connection, data, started, "send_template")


ORGANISE_ACTIONS = ("archive", "unarchive", "delete")
BULK_MAX = 100


def organise(user: dict, conversation_id: int, action: str) -> dict:
    """Archive, restore or delete one chat (anyone who can see it may). Returns {"changed", "conversation"?}."""
    started = time.monotonic()
    _require_active(user)
    check_id(conversation_id, "conversation")
    result = repository.organise(_tenant_scope(user), [conversation_id], action, user)[conversation_id]
    if result == "not_found":
        raise _no_chat()
    logger.info(
        "[INBOX] action=%s conversation=%s user=%s outcome=%s latency_ms=%d",
        action, conversation_id, user["id"], result, (time.monotonic() - started) * 1000,
    )  # fmt: skip
    payload: dict[str, Any] = {"changed": result == "changed"}
    if action != "delete":
        payload["conversation"] = conversation_json(repository.get_conversation(conversation_id))
    return payload


def organise_many(user: dict, data: Mapping[str, Any]) -> dict:
    """Bulk archive / restore / delete: {ids, action} -> {results: {id: changed | unchanged | not_found}}."""
    started = time.monotonic()
    _require_active(user)
    action, raw = data.get("action"), data.get("ids")
    if action not in ORGANISE_ACTIONS:
        raise InboxError("Unknown action.", 400)
    if not isinstance(raw, list) or not raw:
        raise InboxError("Choose at least one chat.", 400)
    if len(raw) > BULK_MAX:
        raise InboxError(f"Choose at most {BULK_MAX} chats at a time.", 400)
    ids = list(dict.fromkeys(check_id(i, "ids") for i in raw))
    results = repository.organise(_tenant_scope(user), ids, action, user)
    logger.info(
        "[INBOX] action=bulk_%s count=%d user=%s changed=%d latency_ms=%d",
        action, len(ids), user["id"], sum(r == "changed" for r in results.values()),
        (time.monotonic() - started) * 1000,
    )  # fmt: skip
    return {"results": {str(i): r for i, r in results.items()}}


def start_chat(user: dict, data: Mapping[str, Any]) -> tuple[dict, bool]:
    """Start (or continue) the chat with a number by template. Returns ({conversation, message}, created)."""
    import uuid

    from whatsapp import management, outreach

    started = time.monotonic()
    _require_active(user)
    raw_connection = data.get("connection_id")
    try:
        connection_id = str(uuid.UUID(str(raw_connection)))
    except ValueError:
        raise InboxError("Choose the WhatsApp number to send from.", 400) from None
    try:
        management.get_connection(user, connection_id)  # 404 / 403 by tenant
        connection = management.credentials_for_send(user, connection_id)
    except management.WhatsAppError as exc:
        raise InboxError(exc.message, exc.status) from exc
    except InvalidToken:
        raise InboxError("This chat's WhatsApp number is no longer connected.", 409, "no_connection") from None
    to = outreach.normalize_recipient(str(data.get("to") or ""))
    _template_fields(data)
    existing = repository.find_conversation(connection["phone_number_id"], to)
    if existing is not None:
        if existing["deleted_at"] is not None and (user["is_admin"] or existing["tenant_id"] == user.get("tenant_id")):
            raise InboxError("The chat with this number was deleted, so a new chat cannot start here.", 409, "deleted")
        conversation, created = _visible(user, existing["id"]), False
    else:
        # Validate before creating anything, so a bad request leaves no empty chat behind.
        name, language, body_params, header_params = _template_fields(data)
        try:
            outreach.check_template_request(connection, to, name, language, body_params, header_params)
        except outreach.OutreachError as exc:
            raise InboxError(exc.message, exc.status) from exc
        conversation, created = repository.get_or_create_conversation(connection, to, "human", user)
    payload = _send_template_into(user, conversation, connection, data, started, "start_chat", validated=created)
    if payload["conversation"]["id"] != conversation["id"]:
        created = False  # Meta's wa_id was a chat we already had: the new empty one is gone
    return {"conversation": payload["conversation"], "message": payload["message"]}, created


# -- images and files (phase 3) --------------------------------------------------------------------------------

MEDIA_FAILED_TEXT = "Couldn't save the file, so nothing was sent."


def _read_chunks(stream, size: int = media_store.CHUNK) -> Iterator[bytes]:
    while chunk := stream.read(size):
        yield chunk


def _media_error(upload_error: media_rules.Rejected) -> InboxError:
    return InboxError(upload_error.message, upload_error.status)


def send_media(user: dict, conversation_id: int, filename: str | None, stream, caption: Any) -> dict:
    """
    Send an image or document as a person. Order: validate (type, size, caption; nothing recorded or sent on a
    refusal), claim the message (takes over like any human send), keep our private copy, upload to Meta, send.
    `stream` is a seekable file object (the upload, already limited by the API layer); it is never read into memory
    whole. A storage failure answers 502 with the message marked failed and nothing sent.
    """
    started = time.monotonic()
    _require_active(user)
    conversation = _visible(user, conversation_id)
    _require_whatsapp(conversation)
    try:
        upload = media_rules.check_upload(filename, stream)
        text = media_rules.clean_caption(caption)
    except media_rules.Rejected as exc:
        _log_write("send_media", conversation, user, f"rejected_{exc.status}", started)
        raise _media_error(exc) from exc
    if not _window_open(conversation):
        _log_write("send_media", conversation, user, "window_closed", started)
        raise InboxError("The 24-hour window is closed. Only an approved template can be sent.", 409, "window_closed")
    try:
        connection = _credentials(conversation)
    except InboxError:
        _log_write("send_media", conversation, user, "no_connection", started)
        raise
    name = media_store.display_name(upload.filename) or "file"  # shown and sent as typed; the storage key is sanitized
    try:
        message_id, _ = repository.claim_human_message(
            conversation_id,
            user,
            upload.kind,
            text,
            media={"mime": upload.mime, "filename": name, "status": "pending"},
        )
    except repository.ConversationNotFound as exc:
        raise _no_chat() from exc

    key = media_store.make_key(conversation["tenant_id"], conversation_id, message_id, name)
    try:
        size = media_store.put_stream(key, _read_chunks(stream), upload.mime, config.MEDIA_UPLOAD_MAX_BYTES)
    except (media_store.StorageUnavailable, media_store.TooLarge) as exc:
        logger.warning("[MEDIA] message=%s upload not stored: %s", message_id, type(exc).__name__)
        repository.set_media(message_id, None, upload.mime, name, None, None, "failed")
        repository.mark_sent(message_id, False, None, MEDIA_FAILED_TEXT, None)
        _log_write("send_media", conversation, user, "storage_failed", started)
        raise InboxError(MEDIA_FAILED_TEXT + " Try again in a moment.", 502, "storage_unavailable") from exc
    repository.set_media(message_id, None, upload.mime, name, size, key, "stored")

    stream.seek(0)
    token = connection["access_token"]
    uploaded = client.upload_media(connection["phone_number_id"], token, name, upload.mime, stream)
    media_id = (uploaded.data or {}).get("id") if uploaded.ok else None
    if uploaded.ok and media_id:
        result = client.send_media(
            connection["phone_number_id"],
            token,
            conversation["wa_id"],
            upload.kind,
            str(media_id),
            caption=text,
            filename=name if upload.kind == "document" else None,
        )
    else:
        result = uploaded if not uploaded.ok else client.GraphResult(False, error="Meta did not return a file id")
    if result.ok:
        messages = (result.data or {}).get("messages") or [{}]
        repository.set_media(message_id, str(media_id), None, None, None, None, "stored")
        repository.mark_sent(message_id, True, messages[0].get("id"), None, None)
        label = "photo" if upload.kind == "image" else "file"
        _remember_in_bot_history(conversation, user, f"[Sent a {label}: {name}] {text or ''}".strip())
        outcome = "sent"
    else:
        error = (result.error or "send failed").replace(token, "[token]")
        repository.mark_sent(message_id, False, None, error, result.code)
        if result.token_problem:
            whatsapp_repository.mark_error(connection["id"], error, needs_attention=True)
        outcome = f"failed_{result.code}" if result.code is not None else "failed"
    _log_write("send_media", conversation, user, outcome, started)
    return {
        "message": message_json(repository.get_message(message_id)),
        "conversation": conversation_json(repository.get_conversation(conversation_id)),
    }


_SAFE_INLINE = ("image/jpeg", "image/png", "image/gif", "image/webp")


@dataclass
class MediaResponse:
    status: int
    headers: dict[str, str]
    chunks: Iterator[bytes]


def _inline_ok(mime: str) -> bool:
    base = mime.split(";")[0].strip().lower()
    return base in _SAFE_INLINE or base.startswith(("audio/", "video/"))


def _byte_range(header: str | None, size: int | None) -> tuple[int, int] | None | str:
    """(first, last) of a single `bytes=a-b` range; None when absent or not understood (serve everything);
    "unsatisfiable" when it lies outside the file."""
    if not header or size is None or not header.startswith("bytes=") or "," in header:
        return None
    first, _, last = header[6:].strip().partition("-")
    try:
        if first == "":  # the last N bytes
            count = int(last)
            if count <= 0:
                return "unsatisfiable"
            return max(0, size - count), size - 1
        start = int(first)
        end = min(int(last), size - 1) if last else size - 1
    except ValueError:
        return None
    if start >= size or start < 0 or end < start:
        return "unsatisfiable"
    return start, end


def serve_media(user: dict, message_id: int, range_header: str | None = None) -> MediaResponse:
    """
    The bytes of a message's file for the authenticated endpoint. A chat of another tenant, or a message without a
    file, is 404. A customer's file that is not stored (never saved, or gone) is fetched from Meta once more and
    kept; when that fails too (or storage is down) the answer is 502 `media_unavailable`.
    """
    if not 1 <= message_id <= MAX_ID:
        raise InboxError("No such file.", 404)
    row = repository.get_message(message_id)
    if row is None or not row.get("media_status"):
        raise InboxError("No such file.", 404)
    conversation = _visible(user, row["conversation_id"])  # 404 for another tenant
    if row["media_status"] == "too_large":
        raise InboxError("This file is too large to keep.", 404, "too_large")

    opened = None
    if row["media_status"] == "stored" and row.get("media_object"):
        plan = _range_plan(row, range_header)
        opened = _open_stored(row, plan[0], plan[1])
    if opened is None and row["direction"] == "in" and row.get("media_id"):
        row = _fetch_again(conversation, row)
        if row["media_status"] == "too_large":
            raise InboxError("This file is too large to keep.", 404, "too_large")
        if row["media_status"] == "stored" and row.get("media_object"):
            plan = _range_plan(row, range_header)
            opened = _open_stored(row, plan[0], plan[1])
    if opened is None:
        raise InboxError("This file isn't available right now.", 502, "media_unavailable")
    start, length, wanted = plan
    end = start + length - 1 if length is not None else None
    size = row.get("media_size")
    mime = row.get("media_mime") or "application/octet-stream"
    name = media_store.safe_filename(row.get("media_filename"))
    headers = {
        "Content-Type": mime,
        "Content-Disposition": f'inline; filename="{name}"' if _inline_ok(mime) else f'attachment; filename="{name}"',
        "Cache-Control": "private, max-age=3600",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox; default-src 'none'",
        "Accept-Ranges": "bytes",
    }
    if length is not None:
        headers["Content-Length"] = str(length)
    status = 200
    if wanted is not None:
        status = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return MediaResponse(status, headers, opened)


def _range_plan(row: dict, range_header: str | None) -> tuple[int, int | None, tuple[int, int] | None]:
    """(first byte, number of bytes or None for "to the end", the range asked for or None) from the Range header."""
    size = row.get("media_size")
    wanted = _byte_range(range_header, size)
    if wanted == "unsatisfiable":
        raise InboxError("Requested range not satisfiable.", 416)
    if isinstance(wanted, tuple):
        return wanted[0], wanted[1] - wanted[0] + 1, wanted
    return 0, size if size else None, None


def _open_stored(row: dict, start: int | None, length: int | None):
    """The stored object's chunk iterator, or None when it is missing or storage fails (never raises)."""
    try:
        return media_store.open_stream(row["media_object"], start or 0, length)
    except media_store.StorageUnavailable as exc:
        if not isinstance(exc, media_store.NotStored):
            logger.warning("[MEDIA] message=%s storage unavailable: %s", row["id"], exc)
        return None


def _fetch_again(conversation: dict, row: dict) -> dict:
    """One more try at Meta for a customer's file that is not stored. Returns the message row as it is afterwards."""
    try:
        connection = _credentials(conversation)
    except InboxError:
        raise InboxError("This file isn't available right now.", 502, "media_unavailable") from None
    inbox_media.fetch_and_store(connection, row, conversation["tenant_id"])
    return repository.get_message(row["id"]) or row
