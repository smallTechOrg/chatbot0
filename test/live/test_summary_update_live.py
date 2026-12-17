"""The summary update prompt on the real router0 model: JSON out, and an update about only what is new."""

from datetime import UTC, datetime, timedelta

from summary import periodic


def test_update_prompt_returns_summary_and_update():
    base = datetime.now(UTC) - timedelta(hours=1)

    def msg(minutes, type_, content, sender=""):
        return {"type": type_, "content": content, "sender": sender, "created_at": base + timedelta(minutes=minutes)}

    conversation = [
        msg(0, "ai", "Hi! How can I help?"),
        msg(1, "human", "How much is the pro plan for 5 users?"),
        msg(2, "ai", "The pro plan is 20 dollars per user per month."),
        # The earlier summary was written here.
        msg(30, "human", "Thanks. Can I book a demo for this Friday at 4 pm?"),
        msg(31, "ai", "I have asked a team member to confirm the slot.", sender="human"),
        msg(32, "ai", "Friday 4 pm works for us. I will send an invite.", sender="human"),
    ]
    since = base + timedelta(minutes=10)

    summary, update = periodic.summarise_update(
        conversation, "Visitor asked about the price of the pro plan for 5 users.", since
    )

    print("SUMMARY:", summary)
    print("UPDATE:", update)
    assert summary
    assert update, "the model did not return an update (bad JSON or empty)"
    assert len(update.split()) <= 30
    lowered = update.lower()
    assert "demo" in lowered or "friday" in lowered or "4" in lowered
    assert "pro plan" not in lowered
