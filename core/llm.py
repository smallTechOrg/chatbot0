"""
The one place a chat model is built, so the endpoint, model and fallback are decided once.

Every LLM call (chat reply, lead capture, summaries) goes through router0, smallTech's OpenAI-compatible LLM gateway
(config.ROUTER0_BASE_URL, POST /chat/completions), with this deployment's router0 token (ROUTER0_API_KEY). router0
picks the upstream provider and keeps the cost ledger. A backup model (when set) answers any call the primary fails.
"""

from __future__ import annotations

import openai
from langchain_core.runnables import Runnable
from langchain_openai import ChatOpenAI

from core import config


class LLMNotConfigured(RuntimeError):
    """ROUTER0_API_KEY is not set: no LLM call can be made. Treated like an outage (see is_outage)."""


def _router0(model: str) -> ChatOpenAI:
    return ChatOpenAI(
        base_url=config.ROUTER0_BASE_URL,
        api_key=config.ROUTER0_API_KEY,
        model=model,
        timeout=config.LLM_TIMEOUT_SECONDS,
    )


def get_classifier_model() -> Runnable:
    """
    The small, fast model for yes/no classifiers (person-request detection): HANDOFF_MODEL, its own short timeout,
    temperature 0, a few output tokens, no backup model. Router0 only, like get_chat_model.
    Raises LLMNotConfigured without a token.
    """
    if not config.ROUTER0_API_KEY:
        raise LLMNotConfigured("ROUTER0_API_KEY is not set: no router0 token for this deployment")
    return ChatOpenAI(
        base_url=config.ROUTER0_BASE_URL,
        api_key=config.ROUTER0_API_KEY,
        model=config.HANDOFF_MODEL,
        timeout=config.HANDOFF_TIMEOUT_SECONDS,
        temperature=0,
        max_tokens=20,
        max_retries=0,  # one attempt: the reply never waits on retries
    )


def models_for() -> list[tuple[str, str, Runnable]]:
    """[(role, model name, chat model)] for the primary model and, when set, the backup."""
    if not config.ROUTER0_API_KEY:
        raise LLMNotConfigured("ROUTER0_API_KEY is not set: no router0 token for this deployment")
    pairs = [("primary", config.LLM_MODEL), ("backup", config.LLM_BACKUP_MODEL)]
    return [(role, name, _router0(name)) for role, name in pairs if name]


def get_chat_model() -> Runnable:
    """The chat model every LLM call uses: see the module docstring. Raises LLMNotConfigured without a token."""
    built = models_for()
    primary = built[0][2]
    if len(built) > 1:
        return primary.with_fallbacks([built[1][2]])
    return primary


def is_outage(exc: BaseException) -> bool:
    """
    Whether *exc* means the model service is unavailable right now: a rate limit (429), a timeout or lost
    connection, a 5xx, or no router0 token configured. Other errors (a bad key, a malformed request) are our bugs
    or a setup problem and stay errors.
    """
    if isinstance(exc, LLMNotConfigured):
        return True
    if isinstance(exc, (openai.RateLimitError, openai.APIConnectionError, openai.InternalServerError)):
        return True  # APIConnectionError includes APITimeoutError
    return isinstance(exc, openai.APIStatusError) and exc.status_code >= 500
