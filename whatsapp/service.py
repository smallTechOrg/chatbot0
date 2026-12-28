"""
Handle one WhatsApp webhook delivery for one connection: answer each message
with the same chat engine the web widget uses.

A WhatsApp chat is identified by (business number, sender). The connection
picks the domain, so prompts follow the domain hierarchy as on the web. Chats
are pull-only: the customer writes first, so free-form replies are allowed
(WhatsApp's 24-hour service window).
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout

from chat.engine import draft_reply
from chat.history import get_session_history
from chat.outage import BUSY_REPLY, LLMUnavailable
from core import config, db_pool
from core.config import agent_type
from inbox import alerts, bot_loop, handoff
from inbox import repository as inbox_repo
from summary.slack import notify_whatsapp_problem
from tenancy import service as tenancy
from whatsapp import repository
from whatsapp.client import GraphResult, send_text
from whatsapp.formatting import split_message, to_whatsapp

logger = logging.getLogger(__name__)

# WhatsApp chats use the sales agent: the lead details it captures are the point.
REQUEST_TYPE = agent_type.SALES.value

# Fixed namespace: a sender keeps their session across restarts and deploys.
_SESSION_NAMESPACE = uuid.UUID("5d1c1d8e-6a52-4a39-9d52-7b2f3a1e9c11")

FALLBACK_REPLY = "Sorry, something went wrong on our side. Please send your message again in a moment."
TEXT_ONLY_REPLY = "Sorry, I can only read text messages for now. Please type your question."

# Message types that get TEXT_ONLY_REPLY. Others (reaction, system, ...) are ignored.
_MEDIA_TYPES = {"image", "audio", "voice", "video", "document", "sticker", "location", "contacts", "unsupported"}


def session_id_for(phone_number_id: str, wa_id: str) -> str:
    """The chat session for one sender talking to one business number (a UUID, like web sessions)."""
    return str(uuid.uuid5(_SESSION_NAMESPACE, f"{phone_number_id}:{wa_id}"))


def _message_text(msg: dict) -> str | None:
    kind = msg.get("type")
    if kind == "text":
        return (msg.get("text") or {}).get("body")
    if kind == "button":  # a quick-reply button on a template
        return (msg.get("button") or {}).get("text")
    if kind == "interactive":
        inter = msg.get("interactive") or {}
        reply = inter.get("button_reply") or inter.get("list_reply") or {}
        return reply.get("title")
    return None


# Message types that carry a file Meta keeps for us to download.
_FILE_TYPES = {"image", "audio", "video", "document", "sticker"}


def _media_of(msg: dict) -> dict | None:
    """{media_id, mime, filename, caption} of an image/audio/video/document/sticker message, else None."""
    kind = "audio" if msg.get("type") == "voice" else msg.get("type")
    body = msg.get(msg.get("type") or "") if kind in _FILE_TYPES else None
    if not isinstance(body, dict) or not body.get("id"):
        return None

    def text(key: str, limit: int) -> str | None:
        value = body.get(key)
        return value.strip()[:limit] or None if isinstance(value, str) else None

    return {
        "media_id": str(body["id"])[:200],
        "mime": text("mime_type", 100),
        "filename": text("filename", 255),
        "caption": text("caption", 1024),
    }


def iter_events(payload: dict) -> Iterator[dict]:
    """
    Yield one event per message or delivery status in a webhook payload:
      {"kind": "text", phone_number_id, wa_id, name, message_id, text}
      {"kind": "media", phone_number_id, wa_id, message_id, type, media}   (media: see _media_of, or None)
      {"kind": "failed_status", phone_number_id, error}
      {"kind": "status", phone_number_id, message_id, status, error, code}   (sent, delivered, read or failed)
    """
    if payload.get("object") != "whatsapp_business_account":
        return
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            if change.get("field") != "messages":
                continue
            value = change.get("value") or {}
            pnid = (value.get("metadata") or {}).get("phone_number_id")
            if not pnid:
                continue
            names = {c.get("wa_id"): (c.get("profile") or {}).get("name") for c in value.get("contacts") or []}
            for msg in value.get("messages") or []:
                wa_id, mid = msg.get("from"), msg.get("id")
                if not (wa_id and mid):
                    continue
                text = (_message_text(msg) or "").strip()
                if text:
                    yield {
                        "kind": "text",
                        "phone_number_id": pnid,
                        "wa_id": wa_id,
                        "name": names.get(wa_id),
                        "message_id": mid,
                        "text": text,
                    }
                elif msg.get("type") in _MEDIA_TYPES:
                    yield {
                        "kind": "media",
                        "phone_number_id": pnid,
                        "wa_id": wa_id,
                        "message_id": mid,
                        "type": "audio" if msg.get("type") == "voice" else msg.get("type"),
                        "media": _media_of(msg),
                    }
            for status in value.get("statuses") or []:
                err = (status.get("errors") or [{}])[0]
                detail = (err.get("error_data") or {}).get("details") or err.get("message") or err.get("title")
                if status.get("id") and status.get("status") in ("sent", "delivered", "read", "failed"):
                    yield {
                        "kind": "status",
                        "phone_number_id": pnid,
                        "message_id": status["id"],
                        "status": status["status"],
                        "error": f"({err.get('code')}) {detail}" if status["status"] == "failed" else None,
                        "code": err.get("code") if status["status"] == "failed" else None,
                    }
                if status.get("status") == "failed":
                    yield {
                        "kind": "failed_status",
                        "phone_number_id": pnid,
                        "error": f"delivery failed ({err.get('code')}): {detail}",
                    }


def handle_payload(connection: dict, payload: dict) -> None:
    """
    Handle every event in a payload verified against *connection*'s app
    secret. One Meta app can carry several numbers to the same webhook: an
    event for another number is handled only when that number is connected
    with the same app secret. One bad event never stops the rest.
    """
    for event in iter_events(payload):
        try:
            conn = connection
            if event["phone_number_id"] != connection["phone_number_id"]:
                conn = repository.get_connection_by_number(event["phone_number_id"])
                if not conn or conn["app_secret"] != connection["app_secret"]:
                    logger.info(f"[WHATSAPP] event for unconnected number {event['phone_number_id']}; ignoring")
                    continue
            elif connection.get("removed_at"):
                logger.info(f"[WHATSAPP] event for removed connection {connection['id']}; ignoring")
                continue
            if event["kind"] == "status":
                _handle_status(conn, event)
                continue
            if event["kind"] == "failed_status":
                _record_failure(conn, event["error"], token_problem=False)
                continue
            repository.mark_inbound(conn["id"])
            if not repository.claim_message(event["message_id"]):
                logger.info(f"[WHATSAPP] message {event['message_id']} already handled; ignoring the redelivery")
                continue
            if event["kind"] == "media":
                handle_media(conn, event["wa_id"], event["message_id"], event["type"], event.get("media"))
            else:
                handle_text(conn, event["wa_id"], event["name"], event["text"], event["message_id"])
        except Exception:
            logger.exception(f"[WHATSAPP] failed handling {event['kind']} event")


@db_pool.connection_scope()  # two short writes on one connection
def _handle_status(conn: dict, event: dict) -> None:
    started = time.monotonic()
    repository.update_outbound_status(conn["id"], event["message_id"], event["status"], event["error"], event["code"])
    changed = inbox_repo.apply_status(event["message_id"], event["status"], event["error"], event["code"])
    if not changed:
        _retry_status_later(event)
    logger.info(
        f"[INBOX] action=status conversation=- tenant=- user=- outcome={event['status']}"
        f"{'' if changed else '_ignored'} latency_ms={_ms(started)}"
    )


STATUS_RETRY_SECONDS = 3.0


def _retry_status_later(event: dict) -> None:
    """A template's inbox row is written right after Meta accepts it; a very fast status can arrive first."""

    def retry() -> None:
        try:
            inbox_repo.apply_status(event["message_id"], event["status"], event["error"], event["code"])
        except Exception:
            logger.exception("[INBOX] status retry failed")

    timer = threading.Timer(STATUS_RETRY_SECONDS, retry)
    timer.daemon = True
    timer.start()


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _log_inbox(action: str, inbound: inbox_repo.Inbound, outcome: str, started: float) -> None:
    """One INFO line per record and per gate decision: ids and outcomes only, never text, names or numbers."""
    logger.info(
        f"[INBOX] action={action} conversation={inbound.conversation_id} "
        f"tenant={inbound.tenant_id if inbound.tenant_id is not None else '-'} user=- "
        f"outcome={outcome} latency_ms={_ms(started)}"
    )


def _conversation(inbound: inbox_repo.Inbound, wa_id: str, name: str | None) -> dict:
    """The few fields the Slack alerts read."""
    return {"id": inbound.conversation_id, "domain_key": inbound.domain_key, "wa_id": wa_id, "contact_name": name}


def _record(
    conn: dict, wa_id: str, name: str | None, wamid: str, kind: str, body: str | None, media: dict | None = None
):
    """Record the customer message in the inbox thread. None when it was already recorded (a redelivery)."""
    started = time.monotonic()
    inbound = inbox_repo.record_inbound(conn, wa_id, name, wamid, kind, body, media)
    _log_inbox("record_inbound", inbound, "recorded" if inbound.created else "duplicate", started)
    return inbound if inbound.created else None


def handle_media(conn: dict, wa_id: str, wamid: str, kind: str, media: dict | None = None) -> None:
    """
    A message that is not text: recorded in the thread (file messages with `media_status = pending` and the caption
    as body), the file is downloaded into private storage right away, and then the bot answers with the fixed
    text-only notice (a person who has the chat is only alerted). Saving never blocks the answer: any failure is a
    media status.
    """
    record = (
        {"media_id": media["media_id"], "mime": media["mime"], "filename": media["filename"], "status": "pending"}
        if media
        else None
    )
    inbound = _record(conn, wa_id, None, wamid, kind, media["caption"] if media else None, record)
    if inbound is None:
        return
    _remember_file(inbound, kind, media)
    if media:
        _save_media(conn, inbound, kind, media)
    if inbound.mode == "human":
        alerts.customer_waiting(_conversation(inbound, wa_id, None), f"[{kind}]")
        return
    if _stopped_for_bot_loop(conn, inbound, wa_id, None, f"[{kind}]"):
        return
    _send_through_gate(conn, inbound, wa_id, [TEXT_ONLY_REPLY])


_FILE_WORDS = {
    "image": "a photo",
    "audio": "an audio message",
    "video": "a video",
    "document": "a document",
    "sticker": "a sticker",
    "location": "a location",
    "contacts": "a contact card",
    "unsupported": "a message the bot cannot read",
}


def file_note(kind: str, media: dict | None) -> str:
    """What the bot's memory holds for a customer file: `[Customer sent a photo] caption`."""
    what = _FILE_WORDS.get(kind, "a file")
    filename = (media or {}).get("filename")
    if kind == "document" and filename:
        what = f"{what}: {filename}"
    caption = ((media or {}).get("caption") or "").strip()
    return f"[Customer sent {what}] {caption}".strip()


def _remember_file(inbound: inbox_repo.Inbound, kind: str, media: dict | None) -> None:
    """Both modes: after a hand back the bot reads the whole chat, so it must know a file was sent. Never raises."""
    try:
        get_session_history(inbound.session_id).add_user_message(file_note(kind, media))
    except Exception:
        logger.exception("[WHATSAPP] could not save the customer file note in the bot history")


def _save_media(conn: dict, inbound: inbox_repo.Inbound, kind: str, media: dict) -> None:
    from inbox import media as inbox_media

    try:
        inbox_media.fetch_and_store(
            conn,
            {
                "id": inbound.message_id,
                "conversation_id": inbound.conversation_id,
                "kind": kind,
                "media_id": media["media_id"],
                "media_mime": media["mime"],
                "media_filename": media["filename"],
            },
            inbound.tenant_id,
        )
    except Exception:  # fetch_and_store does not raise; this keeps the reply safe whatever happens
        logger.exception("[WHATSAPP] saving a customer file failed")


def handle_text(conn: dict, wa_id: str, name: str | None, text: str, wamid: str) -> None:
    inbound = _record(conn, wa_id, name, wamid, "text", text)
    if inbound is None:
        return
    session_id = inbound.session_id
    domain = conn["domain_key"]
    try:  # the bot needs the message in its memory in both modes (after a hand back it reads the whole chat)
        get_session_history(session_id).add_user_message(text)
    except Exception:
        logger.exception("[WHATSAPP] could not save the customer message in the bot history")
    conversation = _conversation(inbound, wa_id, name)
    if inbound.mode == "human":
        alerts.customer_waiting(conversation, text)
        return  # a person has the chat: no LLM call, no classifier, no send
    if _stopped_for_bot_loop(conn, inbound, wa_id, name, text):
        return  # a bot loop: no LLM call is spent on it
    save = False  # whether the bodies are bot words worth keeping in the bot's memory
    try:
        blocked = tenancy.block_reply(domain, session_id)
        if blocked is not None:  # trial or plan cap used up (WhatsApp is also locked for tenants not enabled)
            bodies = split_message(to_whatsapp(blocked)) or [FALLBACK_REPLY]
        else:
            repository.ensure_chat_info(session_id, domain, REQUEST_TYPE, f"+{wa_id}", name)
            bodies, save = _draft_and_classify(inbound, conversation, domain, text)
    except Exception:
        logger.exception("Unhandled error")
        bodies = [FALLBACK_REPLY]
    if not bodies:
        bodies = [FALLBACK_REPLY]
    _send_through_gate(conn, inbound, wa_id, bodies, save_to_history=save)


def _stopped_for_bot_loop(conn: dict, inbound: inbox_repo.Inbound, wa_id: str, name: str | None, text: str) -> bool:
    """
    The loop check (bot mode only, before any drafting). On a loop: send the fixed closing line through the bot gate,
    pause the chat with the system as actor, and alert Slack once. True when the message must not be answered. A
    failure of the check itself never blocks the reply.
    """
    started = time.monotonic()
    try:
        rows = inbox_repo.recent_for_loop(inbound.conversation_id, bot_loop.LOOKBACK_SECONDS, bot_loop.ROW_LIMIT)
        signal = bot_loop.check(rows)
    except Exception:
        logger.exception("[INBOX] the bot-loop check failed")
        return False
    if signal is None:
        return False
    _send_through_gate(conn, inbound, wa_id, [bot_loop.BOT_LOOP_REPLY], save_to_history=True)
    try:
        paused = inbox_repo.pause_for_bot_loop(inbound.conversation_id, inbound.mode_version, bot_loop.EVENT_LINE)
    except Exception:
        logger.exception("[INBOX] could not pause a chat that looks like a bot loop")
        return True
    _log_inbox("bot_loop", inbound, f"{signal}_{'paused' if paused else 'not_paused'}", started)
    if paused:
        alerts.bot_loop(_conversation(inbound, wa_id, name), text)
    return True


def reply_after_handback(conn: dict, conversation: dict, waiting: dict) -> bool:
    """
    The bot answers the customer message that was waiting when a person handed the chat back. *conversation* is the
    row read right after the hand back (its mode_version is the gate's, so a takeover landing meanwhile suppresses the
    reply), *waiting* the customer's latest message row. No person-request check: the customer wrote before. The
    request waits for the draft (no database connection is held meanwhile) and never raises: a failure here must
    not undo the hand back. True when a bot message was sent through the gate.
    """
    started = time.monotonic()
    session_id, domain, wa_id = conversation["session_id"], conversation["domain_key"], conversation["wa_id"]
    inbound = inbox_repo.Inbound(
        conversation_id=conversation["id"],
        session_id=session_id,
        tenant_id=conversation["tenant_id"],
        domain_key=domain,
        mode=conversation["mode"],
        mode_version=conversation["mode_version"],
        handoff_requested_at=None,
        message_id=waiting["id"],
        created=False,
    )
    text = waiting.get("body") if waiting["kind"] == "text" else file_note(waiting["kind"], _media_row(waiting))
    save = False
    try:
        blocked = tenancy.block_reply(domain, session_id)
        if blocked is not None:
            bodies = split_message(to_whatsapp(blocked)) or [FALLBACK_REPLY]
        else:
            repository.ensure_chat_info(session_id, domain, REQUEST_TYPE, f"+{wa_id}", conversation.get("contact_name"))
            bodies, save = split_message(to_whatsapp(_draft_without_connection(session_id, domain, text))), True
    except LLMUnavailable:
        bodies = [BUSY_REPLY]  # already logged and alerted by the engine
    except Exception:
        logger.exception("[WHATSAPP] the bot's reply after a hand back failed")
        return False  # nothing is sent: a person can still reply
    if not bodies:
        return False
    claimed = _send_through_gate(conn, inbound, wa_id, bodies, save_to_history=save)
    _log_inbox("handback_reply", inbound, "sent" if claimed else "suppressed", started)
    return bool(claimed)


def _media_row(message: dict) -> dict:
    return {"filename": message.get("media_filename"), "caption": message.get("body")}


def _draft_without_connection(
    session_id: str, domain: str, text: str, timeout: float | None = None, **draft_kwargs
) -> str:
    """
    draft_reply on another thread while this request lets its pooled connection go (the LLM can take seconds).
    *timeout* (seconds) raises TimeoutError when the draft is slower; the draft is then abandoned, not waited for.
    """
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        future = pool.submit(draft_reply, session_id, REQUEST_TYPE, domain, text or "", **draft_kwargs)
        with db_pool.released():
            return future.result(timeout=timeout)
    finally:
        pool.shutdown(wait=False)


def _draft_and_classify(
    inbound: inbox_repo.Inbound, conversation: dict, domain: str, text: str
) -> tuple[list[str], bool]:
    """
    Draft the bot's reply and ask whether the customer wants a person, in parallel (no database connection is held
    meanwhile). Returns (bodies to send, whether they are bot words to keep in the bot's memory).

    A person request is answered by the bot itself: the chat is flagged and Slack alerted, then the reply is written
    once more with PERSON_REQUESTED_NOTE (a team member was asked to join; keep helping; ask for what they need). If
    that second call fails or is too slow, the fixed HANDOFF_REPLY is sent. A chat already flagged, still in bot mode,
    gets PENDING note on its normal draft instead (no repeat of "someone will join", no denial), so a repeated request
    costs no second call. The bot never hands the chat over: only a person's takeover does.
    """
    already_flagged = inbound.handoff_requested_at is not None
    try:
        context = inbox_repo.recent_context(inbound.conversation_id, inbound.message_id, 4)
    except Exception:
        logger.exception("[WHATSAPP] could not read the chat context for the classifier")
        context = []
    pool = ThreadPoolExecutor(max_workers=2)
    try:
        extra = {"note": handoff.PERSON_PENDING_NOTE} if already_flagged else {}
        draft_f = pool.submit(draft_reply, inbound.session_id, REQUEST_TYPE, domain, text, **extra)
        verdict_f = pool.submit(handoff.detect, text, context, inbound.conversation_id)
        try:  # the reply never waits on the classifier beyond its own deadline
            verdict = verdict_f.result(timeout=config.HANDOFF_TIMEOUT_SECONDS)  # detect never raises
        except FuturesTimeout:
            verdict = handoff.Verdict(False, int(config.HANDOFF_TIMEOUT_SECONDS * 1000), "timeout")
            logger.info(
                f"[HANDOFF] conversation={inbound.conversation_id} wants_human=False "
                f"latency_ms={verdict.latency_ms} model={config.HANDOFF_MODEL} error=timeout"
            )
        drafted = True
        try:
            bodies, save = split_message(to_whatsapp(draft_f.result())) or [FALLBACK_REPLY], True
        except LLMUnavailable:
            bodies, save, drafted = [BUSY_REPLY], False, False  # already logged and alerted by the engine
        except Exception:
            logger.exception("Unhandled error")
            bodies, save, drafted = [FALLBACK_REPLY], False, False
    finally:
        pool.shutdown(wait=False)  # a stuck classifier call must not hold the reply
    if verdict.wants_human:
        newly_flagged = False
        try:
            newly_flagged = inbox_repo.flag_handoff(inbound.conversation_id)
        except Exception:
            logger.exception("[INBOX] could not flag the person request")
        in_bot_mode = newly_flagged or _still_in_bot_mode(inbound.conversation_id)
        if in_bot_mode:
            alerts.person_requested(conversation, text)  # throttled by the alerts module
        if not already_flagged and in_bot_mode:  # the first request: the reply says a team member was asked
            bodies, save = _person_requested_reply(inbound, domain, text) if drafted else _fixed_handoff_reply()
    return bodies, save


def _fixed_handoff_reply() -> tuple[list[str], bool]:
    return [handoff.HANDOFF_REPLY], True


def _person_requested_reply(inbound: inbox_repo.Inbound, domain: str, text: str) -> tuple[list[str], bool]:
    """
    The bot's reply to a person request: written again with the person-requested note, no lead capture (the message
    was captured with the first draft). A failure or a timeout gives the fixed HANDOFF_REPLY. Never raises.
    """
    try:
        reply = _draft_without_connection(
            inbound.session_id,
            domain,
            text,
            timeout=config.PERSON_REDRAFT_TIMEOUT_SECONDS,
            note=handoff.PERSON_REQUESTED_NOTE,
            capture_lead=False,
        )
        bodies = split_message(to_whatsapp(reply))
        if bodies:
            return bodies, True
    except Exception as exc:  # LLMUnavailable, a timeout or anything else: the customer still hears the team was asked
        logger.warning(f"[HANDOFF] conversation={inbound.conversation_id} redraft_failed={type(exc).__name__}")
    return _fixed_handoff_reply()


def _still_in_bot_mode(conversation_id: int) -> bool:
    """
    False only when a person has the chat (a takeover landed between detection and flagging: nothing to alert).
    An already-flagged chat in bot mode is True, so a repeat request reaches the throttled alert; unknown is True.
    """
    try:
        row = inbox_repo.get_conversation(conversation_id)
    except Exception:
        logger.exception("[INBOX] could not read the chat mode")
        return True
    return row is None or row["mode"] == "bot"


def _send_through_gate(
    conn: dict, inbound: inbox_repo.Inbound, wa_id: str, bodies: list[str], save_to_history: bool = False
) -> list[str]:
    """
    Send each body only while the chat is still in the bot mode the reply was started under (the bot gate): a
    takeover that committed first suppresses this part and the rest. Parts claimed are added to the bot's memory
    as one AI message when they are bot words (save_to_history). Returns the parts that were claimed.
    """
    claimed: list[str] = []
    for body in bodies:
        started = time.monotonic()
        message_id = inbox_repo.claim_bot_message(inbound.conversation_id, inbound.mode_version, body)
        if message_id is None:
            _log_inbox("bot_suppressed", inbound, "mode_changed", started)
            break
        claimed.append(body)
        result = send_text(conn["phone_number_id"], conn["access_token"], wa_id, body)
        if result.ok:
            wamid = (((result.data or {}).get("messages") or [{}])[0]).get("id")
            try:
                inbox_repo.mark_sent(message_id, True, wamid, None, None)
            except Exception as exc:  # the message went out: keep sending the other parts
                logger.error(f"[INBOX] could not mark a sent bot message: {type(exc).__name__}")
            _log_inbox("bot_sent", inbound, "ok", started)
            continue
        try:
            inbox_repo.mark_sent(message_id, False, None, result.error or "send failed", result.code)
        except Exception as exc:
            logger.error(f"[INBOX] could not mark a failed bot message: {type(exc).__name__}")
        _log_inbox("bot_sent", inbound, "failed", started)
        # Any error Meta answers with (bad token, recipient not allowed,
        # rate limit) needs a person; a network blip does not.
        _record_failure(
            conn, result.error or "send failed", token_problem=result.token_problem or result.code is not None
        )
        break
    if save_to_history and claimed:
        try:
            get_session_history(inbound.session_id).add_ai_message("\n\n".join(claimed))
        except Exception:
            logger.exception("[WHATSAPP] could not save the bot reply in the bot history")
    return claimed


def _record_failure(conn: dict, error: str, token_problem: bool) -> None:
    """
    Save the error on the connection. A problem a person must fix flags the
    connection 'needs attention'; Slack hears about it once, when it is first flagged, not
    on every failed message after.
    """
    logger.error(f"[WHATSAPP] connection {conn['id']}: {error}")
    newly_flagged = repository.mark_error(conn["id"], error, needs_attention=token_problem)
    if newly_flagged:
        notify_whatsapp_problem(conn, error)


__all__ = ["GraphResult", "handle_payload", "iter_events", "session_id_for"]
