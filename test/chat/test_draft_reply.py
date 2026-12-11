"""chat.engine.draft_reply: generates from the stored history, never writes it, captures leads concurrently."""

import time

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from chat import engine
from chat.outage import LLMUnavailable


class FakeHistory:
    def __init__(self, messages):
        self.messages = messages
        self.writes = 0

    def add_user_message(self, *a):
        self.writes += 1

    def add_messages(self, *a):
        self.writes += 1


class FakeModel:
    def __init__(self, text="drafted", error=None):
        self.text, self.error, self.seen = text, error, None

    def invoke(self, value, config=None):
        # the prompt | model chain hands the model a prompt value
        self.seen = value.to_messages()
        if self.error:
            raise self.error
        return AIMessage(content=self.text)

    # lets `prompt | model` treat it as a runnable
    def __call__(self, value):
        return self.invoke(value)


@pytest.fixture
def setup(monkeypatch):
    hist = FakeHistory([HumanMessage("earlier"), AIMessage("answer"), HumanMessage("latest")])
    monkeypatch.setattr(engine, "get_session_history", lambda sid: hist)
    monkeypatch.setattr(engine, "get_prompt", lambda *a: "SYSTEM")
    monkeypatch.setattr(engine, "process_conversation", lambda *a: None)
    model = FakeModel()
    monkeypatch.setattr(engine, "get_chat_model", lambda: model)
    return hist, model


def test_returns_model_text_from_system_plus_history_without_writing(setup):
    hist, model = setup
    assert engine.draft_reply("s1", "sales", "COMMON", "latest") == "drafted"
    assert [m.content for m in model.seen] == ["SYSTEM", "earlier", "answer", "latest"]
    assert hist.writes == 0
    assert len(hist.messages) == 3


def test_lead_capture_gets_input_text_and_overlaps(setup, monkeypatch):
    _hist, _model = setup
    calls = []

    def capture(*args):
        calls.append(args)
        time.sleep(0.3)

    monkeypatch.setattr(engine, "process_conversation", capture)
    started = time.monotonic()
    engine.draft_reply("s1", "sales", "COMMON", "latest")
    assert calls == [("latest", "s1", "sales", "COMMON")]
    assert time.monotonic() - started < 0.55


def test_failing_lead_capture_does_not_fail_the_reply(setup, monkeypatch):
    def boom(*a):
        raise RuntimeError("detection down")

    monkeypatch.setattr(engine, "process_conversation", boom)
    assert engine.draft_reply("s1", "sales", "COMMON", "latest") == "drafted"


def test_outage_reports_and_raises_llm_unavailable(setup, monkeypatch):
    hist, model = setup
    err = TimeoutError("down")
    model.error = err
    reported = []
    monkeypatch.setattr(engine, "is_outage", lambda e: e is err)
    monkeypatch.setattr(engine.outage, "report", lambda e, d: reported.append((e, d)))
    with pytest.raises(LLMUnavailable):
        engine.draft_reply("s1", "sales", "COMMON", "latest")
    assert reported == [(err, "COMMON")]
    assert hist.writes == 0


def test_other_exceptions_propagate(setup, monkeypatch):
    _hist, model = setup
    model.error = ValueError("bug")
    monkeypatch.setattr(engine, "is_outage", lambda e: False)
    with pytest.raises(ValueError):
        engine.draft_reply("s1", "sales", "COMMON", "latest")


def test_a_persons_messages_are_labelled_for_the_model_and_the_note_is_added(setup):
    from chat import handover

    hist, model = setup
    hist.messages = [
        HumanMessage("how much?"),
        AIMessage("It is 500.", additional_kwargs=handover.tag("human", {"id": 1, "display_name": "Asha"})),
        HumanMessage("so what was the price again?"),
    ]
    engine.draft_reply("s1", "sales", "COMMON", "so what was the price again?")
    assert model.seen[0].content.startswith("SYSTEM\n\n") and handover.HANDOVER_NOTE in model.seen[0].content
    assert [m.content for m in model.seen[1:]] == [
        "how much?",
        "[Team member Asha]: It is 500.",
        "so what was the price again?",
    ]
    assert hist.messages[1].content == "It is 500."  # the stored history is unchanged


def test_without_a_person_in_the_history_the_prompt_is_unchanged(setup):
    _hist, model = setup
    engine.draft_reply("s1", "sales", "COMMON", "latest")
    assert model.seen[0].content == "SYSTEM"


def test_a_label_the_model_copies_is_removed_from_the_reply(setup, monkeypatch):
    model = FakeModel(text="[Team member Asha]: Sure, 500.")
    monkeypatch.setattr(engine, "get_chat_model", lambda: model)
    assert engine.draft_reply("s1", "sales", "COMMON", "latest") == "Sure, 500."
