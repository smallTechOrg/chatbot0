"""The summary JSON prompts on the real router0 model: one call returns the summary and the enquiry classification."""

from datetime import UTC, datetime, timedelta

import pytest

from summary import periodic


def conversation(*lines, start_minutes_ago=120):
    """lines: (type, content[, sender]) with type human | ai; sender "human" marks a person from the business."""
    base = datetime.now(UTC) - timedelta(minutes=start_minutes_ago)
    out = []
    for i, line in enumerate(lines):
        type_, content, *rest = line
        out.append(
            {
                "type": type_,
                "content": content,
                "sender": rest[0] if rest else "",
                "created_at": base + timedelta(minutes=i),
            }
        )
    return out


CASES = {
    "clear_enquiry": (
        conversation(
            ("ai", "Hi! How can I help?"),
            ("human", "How much is the pro plan for 5 users? And can I get a demo this Friday?"),
            ("ai", "The pro plan is 20 dollars per user per month. Could I take your email to arrange the demo?"),
        ),
        {"is_enquiry": True, "state": "open", "has_action": True},
    ),
    "just_hi": (
        conversation(("ai", "Hi! How can I help?"), ("human", "hi"), ("ai", "Hello! What would you like to know?")),
        {"is_enquiry": False},
    ),
    "spam_or_bot": (
        conversation(
            ("ai", "Hi! How can I help?"),
            (
                "human",
                "CONGRATULATIONS!!! You WON a free iPhone. Click http://bit.example/win now. Cheap SEO backlinks.",
            ),
            ("ai", "Sorry, I can only help with questions about our products."),
        ),
        {"is_enquiry": False},
    ),
    "handled_and_closed": (
        conversation(
            ("ai", "Hi! How can I help?"),
            ("human", "I want to order 10 notebooks. What is the price?"),
            ("ai", "10 notebooks are 50 dollars. Shall I arrange it?"),
            ("human", "Yes please, I paid just now."),
            (
                "ai",
                "Payment received and your order is confirmed. It ships tomorrow; you will get tracking by email.",
                "human",
            ),
            ("human", "Perfect, thank you, that is all."),
            ("ai", "You are welcome!", "human"),
        ),
        {"is_enquiry": True, "state": "closed", "has_action": False},
    ),
    "needs_a_follow_up": (
        conversation(
            ("ai", "Hi! How can I help?"),
            (
                "human",
                "My order 4471 arrived broken. I want a replacement. Please call me on 98765 43210 tomorrow morning.",
            ),
            ("ai", "I am sorry about that. I have noted your request; a team member will follow up."),
        ),
        {"is_enquiry": True, "state": "open", "has_action": True},
    ),
}


@pytest.mark.parametrize("name", list(CASES))
def test_the_first_summary_prompt_classifies_the_chat(name):
    messages, expected = CASES[name]
    analysis = periodic.analyse_conversation(messages)

    cls = analysis.classification
    print(name, "->", analysis.summary, "|", cls)
    assert analysis.summary and analysis.update is None
    assert cls is not None, "the model did not return the JSON with a classification"
    assert cls.is_enquiry is expected["is_enquiry"]
    if "state" in expected:
        assert cls.state == expected["state"]
    if "has_action" in expected:
        assert bool(cls.action) is expected["has_action"], cls.action
    if cls.action:
        assert len(cls.action) <= 120 and "\n" not in cls.action


def test_the_update_prompt_classifies_and_stays_one_call():
    base = datetime.now(UTC) - timedelta(hours=1)

    def msg(minutes, type_, content, sender=""):
        return {"type": type_, "content": content, "sender": sender, "created_at": base + timedelta(minutes=minutes)}

    messages = [
        msg(0, "ai", "Hi! How can I help?"),
        msg(1, "human", "How much is the pro plan for 5 users?"),
        msg(2, "ai", "The pro plan is 20 dollars per user per month."),
        msg(30, "human", "OK. Please send me a written quote at ravi@example.com, I need it by Monday."),
        msg(31, "ai", "I have asked a team member to prepare the quote."),
    ]
    analysis = periodic.analyse_conversation(
        messages, "Visitor asked the price of the pro plan for 5 users.", base + timedelta(minutes=10)
    )
    print("SUMMARY:", analysis.summary, "| UPDATE:", analysis.update, "|", analysis.classification)
    assert analysis.summary and analysis.update
    assert analysis.classification is not None
    assert analysis.classification.is_enquiry is True
    assert analysis.classification.state == "open" and analysis.classification.action
