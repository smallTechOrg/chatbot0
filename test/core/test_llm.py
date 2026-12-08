"""core.llm: every chat model is router0's OpenAI-compatible endpoint, with the backup model as a fallback."""

import httpx
import openai
import pytest
from langchain_core.runnables import RunnableWithFallbacks
from langchain_openai import ChatOpenAI

from core import config, llm

TOKEN = "router0-test-token"


@pytest.fixture
def router0(monkeypatch):
    monkeypatch.setattr(config, "ROUTER0_BASE_URL", "https://api.router0.smalltech.in/v1")
    monkeypatch.setattr(config, "ROUTER0_API_KEY", TOKEN)
    monkeypatch.setattr(config, "LLM_MODEL", "primary-model")
    monkeypatch.setattr(config, "LLM_BACKUP_MODEL", None)


def test_the_model_calls_router0_with_the_deployment_token(router0):
    model = llm.get_chat_model()
    assert isinstance(model, ChatOpenAI)
    assert model.model_name == "primary-model"
    assert str(model.openai_api_base) == "https://api.router0.smalltech.in/v1"
    assert model.openai_api_key.get_secret_value() == TOKEN


def test_the_classifier_model_makes_one_attempt_only(router0):
    model = llm.get_classifier_model()
    assert isinstance(model, ChatOpenAI)
    assert model.max_retries == 0
    assert model.request_timeout == config.HANDOFF_TIMEOUT_SECONDS


def test_backup_model_becomes_a_fallback(router0, monkeypatch):
    monkeypatch.setattr(config, "LLM_BACKUP_MODEL", "backup-model")
    model = llm.get_chat_model()
    assert isinstance(model, RunnableWithFallbacks)
    assert model.runnable.model_name == "primary-model"
    assert [m.model_name for m in model.fallbacks] == ["backup-model"]
    assert {str(m.openai_api_base) for m in (model.runnable, *model.fallbacks)} == {config.ROUTER0_BASE_URL}


def test_without_a_token_no_model_is_built_and_it_counts_as_an_outage(router0, monkeypatch):
    monkeypatch.setattr(config, "ROUTER0_API_KEY", "")
    with pytest.raises(llm.LLMNotConfigured) as caught:
        llm.get_chat_model()
    assert llm.is_outage(caught.value)


def _http_error(cls, status):
    request = httpx.Request("POST", "https://api.router0.smalltech.in/v1/chat/completions")
    return cls("x", response=httpx.Response(status, request=request), body=None)


@pytest.mark.parametrize(
    "exc",
    [
        _http_error(openai.RateLimitError, 429),
        _http_error(openai.InternalServerError, 503),
        openai.APITimeoutError(request=httpx.Request("POST", "https://x.test")),
    ],
)
def test_rate_limits_timeouts_and_5xx_are_outages(exc):
    assert llm.is_outage(exc)


def test_a_bad_token_is_not_an_outage():
    assert not llm.is_outage(_http_error(openai.AuthenticationError, 401))
