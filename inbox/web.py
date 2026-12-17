"""
Website chats in the inbox: after the bot has answered a visitor, the exchange is recorded as a web conversation.

Recording is a side effect of the chat, never part of it: it runs after the answer is known (so no database
connection is held while the model works), it is one short transaction, and a failure is logged and swallowed. The
visitor always gets their answer.
"""

import logging
import time

from inbox import repository

logger = logging.getLogger(__name__)


def record_exchange(session_id: str, domain_key: str, visitor_text: str, bot_text: str, started: float) -> None:
    """
    Record what the visitor wrote and what they were shown in reply (the model's answer, or the busy or limit line).
    *started* is `time.monotonic()` taken when the request began: the visitor's message is dated from then.
    Never raises.
    """
    try:
        conversation_id = repository.record_web_exchange(
            session_id, domain_key, visitor_text, bot_text, time.monotonic() - started
        )
        if conversation_id is None:
            logger.warning("[INBOX] web exchange not recorded: the session belongs to another channel")
    except Exception:
        logger.exception("[INBOX] could not record the web exchange; the visitor's answer is unaffected")
