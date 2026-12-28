"""
Website chats in the inbox: after the bot has answered a visitor, the exchange is recorded as a web conversation.

Recording is a side effect of the chat, never part of it: it runs after the answer is known (so no database
connection is held while the model works), it is one short transaction, and a failure is logged and swallowed. The
visitor always gets their answer.
"""

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout

from chat.engine import draft_reply
from chat.history import get_session_history, replace_last_ai_message
from core import config, db_pool
from inbox import alerts, handoff, repository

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


# -- person requests ("can I talk to someone?") ----------------------------------------------------------------------
# The same rules as WhatsApp (whatsapp/service.py, _draft_and_classify): the bot never hands the chat over. It stays
# in control, tells the visitor a team member was asked to join, keeps helping, and a person takes over later (for a
# website chat that arrives in a later release; until then the flag, the Slack alert and the reminder get a person to
# look at the chat).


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
