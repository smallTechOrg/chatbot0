"""Lead capture must not call the model when the domain has no contact-info prompt (router0 refuses empty messages)."""

from chat import lead_capture


def test_no_prompt_means_no_model_call(monkeypatch):
    monkeypatch.setattr(lead_capture, "get_prompt", lambda *a: "")
    monkeypatch.setattr(lead_capture, "get_chat_model", lambda: (_ for _ in ()).throw(AssertionError("model called")))
    assert lead_capture._detect_info_with_llm("I'm Asha, asha@shop.in", "sales", "NO_PROMPTS") is None


def test_a_prompt_is_sent_with_the_message(monkeypatch):
    seen = []

    class Model:
        def invoke(self, messages):
            seen.append(messages[0].content)
            return type("R", (), {"content": '{"contact_name": "Asha", "email": "", "mobile": "", "country": ""}'})()

    monkeypatch.setattr(lead_capture, "get_prompt", lambda *a: "Extract from: {message}")
    monkeypatch.setattr(lead_capture, "get_chat_model", lambda: Model())
    assert lead_capture._detect_info_with_llm("I'm Asha", "sales", "X")["contact_name"] == "Asha"
    assert seen == ["Extract from: I'm Asha"]
