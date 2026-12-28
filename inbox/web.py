"""
Website chats in the inbox: every visitor message is recorded as part of a web conversation, and a person can take the
chat over exactly as on WhatsApp.

The order of one POST /chat (the same as a WhatsApp message): record the visitor's message (one short transaction that
also returns the chat's mode and `mode_version`), then, in bot mode only, draft the answer (no connection is held
meanwhile) and send it through the bot gate (`repository.claim_bot_message`): a person who took over meanwhile
suppresses it, so the visitor never gets a bot reply after a person has the chat. Recording is a side effect of the
chat, never part of it: a failure is logged and swallowed and the visitor still gets their answer.
"""

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout

from chat.engine import draft_reply
from chat.history import get_session_history, remove_last_ai_message, replace_last_ai_message
from chat.outage import BUSY_REPLY, LLMUnavailable
from core import config, db_pool
from core.config import agent_type
from inbox import alerts, bot_loop, handoff, repository
from tenancy import service as tenancy

logger = logging.getLogger(__name__)


def record_exchange(session_id: str, domain_key: str, visitor_text: str, bot_text: str, started: float) -> int | None:
    """
    Record what the visitor wrote and what they were shown in reply (the model's answer, or the busy or limit line).
    *started* is `time.monotonic()` taken when the request began: the visitor's message is dated from then.
    Returns the conversation id, or None when nothing was recorded. Never raises.
    """
    try:
        conversation_id = repository.record_web_exchange(
            session_id, domain_key, visitor_text, bot_text, time.monotonic() - started
        )
        if conversation_id is None:
            logger.warning("[INBOX] web exchange not recorded: the session belongs to another channel")
        return conversation_id
    except Exception:
        logger.exception("[INBOX] could not record the web exchange; the visitor's answer is unaffected")
        return None


def record_visitor_message(session_id: str, domain_key: str, text: str) -> repository.Inbound | None:
    """
    Record the visitor's message before it is answered (the chat's mode and version come back with it). None when
    nothing was recorded (a chat of another channel, or a database error): the caller answers without the gate.
    Never raises.
    """
    try:
        inbound = repository.record_web_message(session_id, domain_key, text)
        if inbound is None:
            logger.warning("[INBOX] web message not recorded: the session belongs to another channel")
        return inbound
    except Exception:
        logger.exception("[INBOX] could not record the web message; the visitor's answer is unaffected")
        return None


def remember_visitor_message(session_id: str, text: str) -> None:
    """Put the visitor's message in the bot's memory (a path where the engine does not: a person has the chat)."""
    try:
        get_session_history(session_id).add_user_message(text)
    except Exception:
        logger.exception("[INBOX] could not save the visitor's message in the bot history")


def _conversation(inbound: repository.Inbound) -> dict:
    """The fields the Slack alerts read."""
    return {
        "id": inbound.conversation_id,
        "domain_key": inbound.domain_key,
        "channel": "web",
        "contact_name": None,
    }


def alert_conversation(inbound: repository.Inbound) -> dict:
    """The conversation row for an alert (it has the visitor's name when they gave one); never raises."""
    try:
        return repository.get_conversation(inbound.conversation_id) or _conversation(inbound)
    except Exception:
        logger.exception("[INBOX] could not read the chat for an alert")
        return _conversation(inbound)


def visitor_waits(inbound: repository.Inbound, text: str) -> None:
    """
    A visitor wrote while a person has the chat: no model call, no classifier. The message is in the inbox (it
    sets "needs you"); the bot's memory gets it, so the bot has the context after a hand back; Slack is told (at
    most once per 15 minutes per chat).
    """
    remember_visitor_message(inbound.session_id, text)
    alerts.customer_waiting(alert_conversation(inbound), text)


def deliver(inbound: repository.Inbound, body: str) -> int | None:
    """
    Send the bot's reply through the bot gate: the id of the recorded bot message, or None when a person took over
    since the visitor's message was recorded (or the chat's mode changed in any way): the reply must not be shown.
    """
    started = time.monotonic()
    message_id = repository.claim_bot_message(inbound.conversation_id, inbound.mode_version, body, status="sent")
    outcome = "ok" if message_id is not None else "mode_changed"
    logger.info(
        "[INBOX] action=%s conversation=%s outcome=%s latency_ms=%d",
        "bot_sent" if message_id is not None else "bot_suppressed",
        inbound.conversation_id,
        outcome,
        (time.monotonic() - started) * 1000,
    )
    return message_id


def discard_unshown_reply(session_id: str, body: str) -> None:
    """The engine stored the reply in the bot's memory while drafting; it was never shown, so it goes. Never raises."""
    try:
        remove_last_ai_message(session_id, body)
    except Exception:
        logger.exception("[INBOX] could not remove a suppressed reply from the bot history")


def stopped_for_bot_loop(inbound: repository.Inbound, text: str) -> str | None:
    """
    The loop check for a visitor message in bot mode (the same signals and limits as WhatsApp, inbox/bot_loop.py),
    before any drafting. None when the chat does not look automated (or the check failed: it never blocks a reply).
    On a loop: the fixed closing line goes through the bot gate, the chat is paused with the system as actor, Slack is
    told (@channel). Returns the line the visitor is shown, or "" when a person got there first (nothing is shown).
    """
    try:
        rows = repository.recent_for_loop(inbound.conversation_id, bot_loop.LOOKBACK_SECONDS, bot_loop.ROW_LIMIT)
        signal = bot_loop.check(rows)
    except Exception:
        logger.exception("[INBOX] the bot-loop check failed")
        return None
    if signal is None:
        return None
    remember_visitor_message(inbound.session_id, text)
    shown = ""
    try:
        if deliver(inbound, bot_loop.BOT_LOOP_REPLY) is not None:
            shown = bot_loop.BOT_LOOP_REPLY
            get_session_history(inbound.session_id).add_ai_message(shown)
    except Exception:
        logger.exception("[INBOX] could not send the bot-loop closing line")
    try:
        paused = repository.pause_for_bot_loop(inbound.conversation_id, inbound.mode_version, bot_loop.EVENT_LINE)
    except Exception:
        logger.exception("[INBOX] could not pause a chat that looks like a bot loop")
        return shown
    logger.info(
        "[INBOX] action=bot_loop conversation=%s outcome=%s_%s",
        inbound.conversation_id,
        signal,
        "paused" if paused else "not_paused",
    )
    if paused:
        alerts.bot_loop(alert_conversation(inbound), text)
    return shown


def reply_after_handback(conversation: dict, waiting: dict) -> bool:
    """
    The bot answers the visitor message that was waiting when a person handed the chat back. *conversation* is the
    row read right after the hand back (its mode_version is the gate's: a takeover landing meanwhile suppresses the
    reply), *waiting* the visitor's latest message. The widget gets the answer on its next poll. No person-request
    check. No connection is held while the model works. Never raises; True when a reply was recorded.
    """
    session_id, domain = conversation["session_id"], conversation["domain_key"]
    inbound = repository.Inbound(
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
    save = False
    try:
        blocked = tenancy.block_reply(domain, session_id)
        if blocked is not None:
            reply = blocked
        else:
            pool = ThreadPoolExecutor(max_workers=1)
            try:
                future = pool.submit(draft_reply, session_id, agent_type.SALES.value, domain, waiting.get("body") or "")
                with db_pool.released():
                    reply, save = future.result().strip(), True
            finally:
                pool.shutdown(wait=False)
    except LLMUnavailable:
        reply = BUSY_REPLY  # already logged and alerted by the engine; not saved in the bot's memory
    except Exception:
        logger.exception("[INBOX] the bot's reply after a hand back (website chat) failed")
        return False
    if not reply:
        return False
    if deliver(inbound, reply) is None:
        return False
    if save:
        try:
            get_session_history(session_id).add_ai_message(reply)
        except Exception:
            logger.exception("[INBOX] could not save the reply after a hand back in the bot history")
    return True


# -- person requests ("can I talk to someone?") ----------------------------------------------------------------------
# The same rules as WhatsApp (whatsapp/service.py, _draft_and_classify): the bot never hands the chat over. It stays
# in control, tells the visitor a team member was asked to join, keeps helping, and a person takes over later (the
# flag, the Slack alert and the reminder get a person to look at the chat).


def person_request_pending(session_id: str) -> bool:
    """Whether this chat already has an open person request (so the bot should not repeat it). Never raises."""
    try:
        return repository.person_request_pending(session_id)
    except Exception:
        logger.exception("[HANDOFF] could not read the chat's person request")
        return False


class PersonCheck:
    """
    The classifier call for one visitor message, started before the bot's reply and running beside it on another
    thread. Its context is the last 4 messages of the chat's memory, read on that thread as well.
    """

    def __init__(self, session_id: str, text: str):
        self._started = time.monotonic()
        self._pool = ThreadPoolExecutor(max_workers=1)
        self._future = self._pool.submit(self._run, session_id, text)

    @staticmethod
    def _run(session_id: str, text: str) -> handoff.Verdict:
        try:
            messages = get_session_history(session_id).messages[-4:]
            context = [{"sender": "customer" if m.type == "human" else "bot", "body": str(m.content)} for m in messages]
        except Exception:
            logger.exception("[HANDOFF] could not read the chat memory for the classifier")
            context = []
        return handoff.detect(text, context, session_id)  # never raises

    def wants_person(self) -> bool:
        """The verdict; False when the classifier is slower than CHATBOT0_HANDOFF_TIMEOUT_SECONDS from its start."""
        try:
            left = max(0.0, config.HANDOFF_TIMEOUT_SECONDS - (time.monotonic() - self._started))
            return self._future.result(timeout=left).wants_human
        except FuturesTimeout:
            logger.info("[HANDOFF] conversation=- wants_human=False error=timeout (website chat)")
            return False
        finally:
            self._pool.shutdown(wait=False)  # a stuck classifier call must not hold the answer


def person_requested_reply(session_id: str, request_type: str, domain: str, text: str, drafted: bool) -> str:
    """
    The visitor's reply to a first person request: the bot's reply written again with PERSON_REQUESTED_NOTE, or the
    fixed HANDOFF_REPLY when that fails, is slower than CHATBOT0_PERSON_REDRAFT_TIMEOUT_SECONDS, or the bot is down.
    The chat memory holds what the visitor is shown: the first draft (*drafted*: the engine stored it) is replaced,
    or the reply is added when the engine stored none. No database connection is held during the model call. Never
    raises.
    """
    reply = handoff.HANDOFF_REPLY
    if drafted:
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            future = pool.submit(
                draft_reply,
                session_id,
                request_type,
                domain,
                text,
                note=handoff.PERSON_REQUESTED_NOTE,
                capture_lead=False,
                without_last_reply=True,
            )
            with db_pool.released():
                reply = future.result(timeout=config.PERSON_REDRAFT_TIMEOUT_SECONDS).strip() or reply
        except Exception as exc:  # LLMUnavailable, a timeout or anything else
            logger.warning(f"[HANDOFF] web redraft_failed={type(exc).__name__}")
        finally:
            pool.shutdown(wait=False)
    try:
        if drafted:
            replace_last_ai_message(session_id, reply)
        else:
            get_session_history(session_id).add_ai_message(reply)
    except Exception:
        logger.exception("[HANDOFF] could not store the person-request reply in the chat memory")
    return reply


def flag_person_request(conversation_id: int | None, visitor_text: str) -> None:
    """
    After the exchange is recorded: flag the chat (`handoff_requested_at`, needs_reply, an event line) and alert Slack
    (@channel; once per 30 minutes per chat). Not alerted when a person already has the chat. Never raises.
    """
    if conversation_id is None:
        return
    try:
        newly_flagged = repository.flag_handoff(conversation_id)
        conversation = repository.get_conversation(conversation_id)
        if conversation and (newly_flagged or conversation["mode"] == "bot"):
            alerts.person_requested(conversation, visitor_text)
    except Exception:
        logger.exception("[INBOX] could not flag the website person request")
