"""
The chat engine: one visitor message in, the bot's reply out.

The reply and the lead capture (spotting a name, email or phone in the message) are independent, so they run at
the same time and the request waits for both. They stay inside the request on purpose: Cloud Run gives an
instance CPU only while a request is open, so work left running after the response could freeze mid-way.
"""

import logging
from concurrent.futures import ThreadPoolExecutor

from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder
from langchain_core.runnables.history import RunnableWithMessageHistory

from chat import handover, outage
from chat.history import get_session_history
from chat.lead_capture import process_conversation
from chat.outage import LLMUnavailable
from chat.prompts import get_prompt
from core.llm import get_chat_model, is_outage

logger = logging.getLogger(__name__)

_PROMPT = ChatPromptTemplate.from_messages(
    [("system", "{system}"), MessagesPlaceholder(variable_name="history"), ("human", "{input}")]
)

_DRAFT_PROMPT = ChatPromptTemplate.from_messages([("system", "{system}"), MessagesPlaceholder(variable_name="history")])


def get_bot_response(input_text: str, session_id: str, request_type: str, domain: str, note: str | None = None) -> str:
    """
    The bot's reply to *input_text*, with the session's earlier messages as memory. Lead capture runs
    concurrently and never raises: a failure there must not cost the visitor their answer. *note* (optional) is
    added to the system prompt for this reply (the "a person was already asked to join" note).
    Raises LLMUnavailable when every model is down (rate limit, timeout, 5xx); the caller shows BUSY_REPLY.
    """
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(_capture_lead, input_text, session_id, request_type, domain)
        return _generate_reply(input_text, session_id, request_type, domain, note)


def draft_reply(
    session_id: str,
    request_type: str,
    domain: str,
    input_text: str,
    note: str | None = None,
    capture_lead: bool = True,
    without_last_reply: bool = False,
) -> str:
    """
    A reply to the session's latest message, written without touching the history. The history already ends
    with *input_text* (the caller stored it), so the prompt is the system text plus the history as it stands.
    Lead capture runs on *input_text* concurrently, as in get_bot_response, and never raises. The caller
    decides whether the draft is sent and stores it. Raises LLMUnavailable when every model is down.
    A person's earlier messages in the history get a "[Team member ...]:" label and a handover note joins the system
    prompt (chat/handover.py); a label the model copies into its reply is removed.
    *note* (optional) is added to the system prompt for this reply only (a person request, inbox/person_request.py).
    *capture_lead* False skips lead capture (a second draft of a message already captured). *without_last_reply*
    True leaves out a bot reply that ends the history (a website chat stores the first draft, which is being replaced).
    """
    with ThreadPoolExecutor(max_workers=1) as pool:
        if capture_lead:
            pool.submit(_capture_lead, input_text, session_id, request_type, domain)
        system_prompt = get_prompt(domain, request_type, "system")
        try:
            history = get_session_history(session_id).messages
            if without_last_reply and history and history[-1].type == "ai":
                history = history[:-1]
            if note:
                system_prompt = f"{system_prompt}\n\n{note}"
            system_prompt = handover.system_with_note(system_prompt, history)
            history = handover.label_team_messages(history)
            response = (_DRAFT_PROMPT | get_chat_model()).invoke({"system": system_prompt, "history": history})
        except Exception as exc:
            if not is_outage(exc):
                raise
            outage.report(exc, domain)
            raise LLMUnavailable(str(exc)) from exc
        return handover.strip_label(response.content)


def _generate_reply(input_text: str, session_id: str, request_type: str, domain: str, note: str | None = None) -> str:
    system_prompt = get_prompt(domain, request_type, "system")
    if note:
        system_prompt = f"{system_prompt}\n\n{note}"
    try:
        chain_with_history = RunnableWithMessageHistory(
            _PROMPT | get_chat_model(),
            get_session_history,
            input_messages_key="input",
            history_messages_key="history",
        )
        response = chain_with_history.invoke(
            {"input": input_text, "system": system_prompt},
            config={"configurable": {"session_id": session_id}},
        )
    except Exception as exc:
        if not is_outage(exc):
            raise
        _save_unanswered(input_text, session_id)
        outage.report(exc, domain)
        raise LLMUnavailable(str(exc)) from exc
    return response.content


def _save_unanswered(input_text: str, session_id: str) -> None:
    """
    Keep the visitor's message in the history, without any bot reply. RunnableWithMessageHistory writes the
    human and AI messages together once the model answers, so a failed call saves neither; the busy text is
    not something the model said and must not become part of the conversation it reads next time.
    """
    try:
        get_session_history(session_id).add_user_message(input_text)
    except Exception:
        logger.exception("[LLM_API] could not save the unanswered message")


def _capture_lead(input_text: str, session_id: str, request_type: str, domain: str) -> None:
    try:
        process_conversation(input_text, session_id, request_type, domain)
        logger.info("[LLM_API] Lead capture completed")
    except Exception as exc:
        logger.warning(f"[LLM_API] Warning: lead capture failed: {exc}")
