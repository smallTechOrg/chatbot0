"""Person-request detection (inbox/handoff.py) with the classifier model stubbed."""

import logging

import httpx
import openai
import pytest

from core.llm import LLMNotConfigured
from inbox import handoff


class _Reply:
    def __init__(self, content):
        self.content = content


class _Model:
    """A stand-in classifier: returns *answer* (or raises it if it is an exception) and records its prompts."""

    def __init__(self, answer):
        self.answer = answer
        self.prompts = []

    def invoke(self, messages):
        self.prompts.append(messages[0].content)
        if isinstance(self.answer, Exception):
            raise self.answer
        return _Reply(self.answer)


@pytest.fixture
def stub(monkeypatch):
    def install(answer):
        model = _Model(answer)
        monkeypatch.setattr(handoff, "get_classifier_model", lambda: model)
        return model

    return install


def test_true(stub):
    stub('{"wants_human": true}')
    v = handoff.detect("Can I talk to a real person?", [])
    assert v.wants_human is True and v.error is None and v.latency_ms >= 0


def test_false(stub):
    stub('{"wants_human": false}')
    v = handoff.detect("What are your prices?", [])
    assert v.wants_human is False and v.error is None


@pytest.mark.parametrize(
    "raw",
    ['```json\n{"wants_human": true}\n```', '```\n{"wants_human": true}\n```', '  ```json {"wants_human": true}```  '],
)
def test_code_fences_are_stripped(stub, raw):
    stub(raw)
    v = handoff.detect("x", [])
    assert v.wants_human is True and v.error is None


@pytest.mark.parametrize(
    "raw",
    [
        '{"wants_human": "true"}',
        '{"wants_human": 1}',
        '{"wants_human": null}',
        '{"wants_human": true, "reason": "asked"}',
        '{"other": true}',
        "{}",
        "[true]",
        '[{"wants_human": true}]',
        "true",
        "yes",
        "",
        "not json {",
        None,
    ],
)
def test_bad_json_is_no(stub, raw):
    stub(raw)
    v = handoff.detect("x", [])
    assert v.wants_human is False and v.error == "bad_json"


def test_timeout_and_openai_errors_are_no(stub):
    request = httpx.Request("POST", "http://router0.test/v1/chat/completions")
    stub(openai.APITimeoutError(request=request))
    v = handoff.detect("x", [])
    assert v.wants_human is False and v.error == "APITimeoutError"
    stub(openai.APIConnectionError(request=request))
    assert handoff.detect("x", []).error == "APIConnectionError"
    stub(RuntimeError("boom"))
    v = handoff.detect("x", [])
    assert v.wants_human is False and v.error == "RuntimeError"


def test_llm_not_configured_is_no(monkeypatch):
    def refuse():
        raise LLMNotConfigured("no key")

    monkeypatch.setattr(handoff, "get_classifier_model", refuse)
    v = handoff.detect("x", [])
    assert v.wants_human is False and v.error == "LLMNotConfigured"


def test_context_formatting(stub):
    model = stub('{"wants_human": false}')
    handoff.detect(
        "yes please",
        [
            {"sender": "customer", "body": "hello"},
            {"sender": "bot", "body": "Would you like someone to call you?"},
            {"sender": "human", "body": "Hi, this is Asha"},
        ],
    )
    prompt = model.prompts[0]
    assert "Customer: hello\nBusiness: Would you like someone to call you?\nBusiness: Hi, this is Asha" in prompt
    assert prompt.rstrip().endswith("Last customer message:\nyes please")
    assert "{context}" not in prompt and "{message}" not in prompt
    assert '{"wants_human": true}' in prompt  # the prompt's own JSON braces survive


def test_no_context(stub):
    model = stub('{"wants_human": false}')
    handoff.detect("hi", [])
    assert "Earlier messages:\n(none)" in model.prompts[0]


def test_clipping(stub):
    model = stub('{"wants_human": false}')
    handoff.detect("m" * 3000, [{"sender": "customer", "body": "c" * 900}])
    prompt = model.prompts[0]
    assert "Customer: " + "c" * 500 + "\n" in prompt and "c" * 501 not in prompt
    assert "m" * 2000 in prompt and "m" * 2001 not in prompt


def test_log_line_has_no_message_text(stub, caplog):
    stub('{"wants_human": true}')
    with caplog.at_level(logging.INFO, logger="inbox.handoff"):
        handoff.detect("my secret message 9876543210", [{"sender": "customer", "body": "earlier secret"}], 42)
    lines = [r.getMessage() for r in caplog.records if "[HANDOFF]" in r.getMessage()]
    assert len(lines) == 1
    line = lines[0]
    assert line.startswith("[HANDOFF] conversation=42 wants_human=True latency_ms=")
    assert " model=" in line and line.endswith("error=-")
    assert "secret" not in line and "9876543210" not in line


def test_log_line_carries_error_type(stub, caplog):
    stub("garbage")
    with caplog.at_level(logging.INFO, logger="inbox.handoff"):
        handoff.detect("x", [])
    assert any(
        "conversation=- wants_human=False" in r.getMessage() and "error=bad_json" in r.getMessage()
        for r in caplog.records
    )


def test_handoff_reply_is_the_fixed_text():
    assert handoff.HANDOFF_REPLY == (
        "Thanks! I've asked someone from our team to join this chat. They'll reply here as soon as they can."
    )
