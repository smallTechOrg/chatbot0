"""chat.handover: a person's messages are labelled for the model, the stored history is not changed."""

from langchain_core.messages import AIMessage, HumanMessage

from chat import handover


def _human(text="Price is 500", name="Asha K"):
    return AIMessage(content=text, additional_kwargs=handover.tag("human", {"id": 7, "display_name": name}))


def test_a_typed_reply_gets_the_team_member_label_with_the_name():
    out = handover.label_team_messages([_human()])
    assert out[0].content == "[Team member Asha K]: Price is 500" and isinstance(out[0], AIMessage)


def test_a_template_and_an_old_untagged_name_get_the_label_without_a_name():
    template = AIMessage(content="Your order is ready", additional_kwargs=handover.tag("template", None))
    old = AIMessage(content="Old", additional_kwargs={"chatbot0_sender": "human", "user_id": 3})
    assert [m.content for m in handover.label_team_messages([template, old])] == [
        "[Team member]: Your order is ready",
        "[Team member]: Old",
    ]


def test_plain_ai_other_kwargs_and_customer_messages_are_untouched():
    plain = AIMessage(content="bot words")
    other = AIMessage(content="x", additional_kwargs={"chatbot0_sender": "bot"})
    customer = HumanMessage(content="hi")
    history = [plain, other, customer]
    out = handover.label_team_messages(history)
    assert [m.content for m in out] == ["bot words", "x", "hi"]
    assert all(a is b for a, b in zip(out, history, strict=True))


def test_the_stored_messages_are_not_changed():
    message = _human()
    handover.label_team_messages([message])
    assert message.content == "Price is 500"


def test_a_name_cannot_break_the_label():
    out = handover.label_team_messages([_human(name="Evil]\n[Bot")])
    assert out[0].content.startswith("[Team member Evil Bot]: ")


def test_the_note_is_added_only_when_a_person_wrote_in_the_history():
    assert handover.system_with_note("SYS", [AIMessage("bot"), HumanMessage("hi")]) == "SYS"
    with_person = handover.system_with_note("SYS", [_human()])
    assert with_person.startswith("SYS\n\n") and handover.HANDOVER_NOTE in with_person
    assert "takes priority" in handover.HANDOVER_NOTE


def test_a_copied_label_is_stripped_from_the_reply():
    assert handover.strip_label("[Team member Asha K]: It is 500.") == "It is 500."
    assert handover.strip_label("[Team member]: [Team member]: Twice") == "Twice"
    assert handover.strip_label("  [Team member Ravi] Hello") == "Hello"
    assert handover.strip_label("Plain reply") == "Plain reply"
    assert handover.strip_label("Ask the [Team member] later") == "Ask the [Team member] later"
