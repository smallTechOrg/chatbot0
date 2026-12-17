"""inbox.bot_loop.check: the two signals on plain rows (no database, no LLM)."""

from datetime import UTC, datetime, timedelta

from core import config
from inbox import bot_loop

T0 = datetime(2026, 12, 17, 10, 0, 0, tzinfo=UTC)


def row(sender: str, seconds: float, body: str | None = "hello", kind: str = "text") -> dict:
    return {"sender": sender, "kind": kind, "body": body, "created_at": T0 + timedelta(seconds=seconds)}


def newest_first(*rows: dict) -> list[dict]:
    return sorted(rows, key=lambda r: r["created_at"], reverse=True)


def test_normalise_ignores_case_spaces_and_digits():
    assert bot_loop.normalise("  Your Code  is 4821 ") == bot_loop.normalise("your code is 77")
    assert bot_loop.normalise("Hi") != bot_loop.normalise("Hello")


def test_the_same_text_three_times_in_ten_minutes_is_a_repeat():
    rows = newest_first(
        row("customer", 0, "Thanks for your message, order 123"),
        row("customer", 200, "thanks for your message, order 456"),
        row("customer", 500, "THANKS FOR YOUR MESSAGE, ORDER 7"),
    )
    assert bot_loop.check(rows) == "repeat"


def test_short_texts_never_count_as_repeats():
    """A waiting customer who sends "hi" or "ok?" again and again is a person, not a loop."""
    for text in ("hi", "ok?", "hello are you there"):
        rows = newest_first(*(row("customer", i * 60, text) for i in range(5)))
        assert bot_loop.check(rows) is None


def test_the_same_text_twice_or_spread_over_more_than_ten_minutes_is_not():
    assert bot_loop.check(newest_first(row("customer", 0, "hi"), row("customer", 30, "hi"))) is None
    spread = newest_first(row("customer", 0, "hi"), row("customer", 400, "hi"), row("customer", 700, "hi"))
    assert bot_loop.check(spread) is None


def test_bot_and_person_messages_never_count_as_repeats():
    rows = newest_first(row("customer", 0, "different"), *(row("bot", i, "Same answer") for i in range(1, 5)))
    assert bot_loop.check(rows) is None


def test_media_without_text_never_repeats():
    rows = newest_first(*(row("customer", i * 20, None, "image") for i in range(3)))
    assert bot_loop.check(rows) is None


def test_more_than_ten_customer_messages_in_two_minutes_is_a_burst():
    eleven = newest_first(*(row("customer", i * 10, f"m{chr(97 + i)}") for i in range(11)))
    assert bot_loop.check(eleven) == "burst"
    ten = newest_first(*(row("customer", i * 10, f"m{chr(97 + i)}") for i in range(10)))
    assert bot_loop.check(ten) is None


def test_eleven_messages_over_more_than_two_minutes_is_not_a_burst():
    slow = newest_first(*(row("customer", i * 15, f"m{chr(97 + i)}") for i in range(11)))
    assert bot_loop.check(slow) is None


def _ping_pong(pairs: int, gap: float, bot_after: float = 0.5) -> list[dict]:
    """customer, bot, customer, bot ... each customer message `gap` seconds after the bot's reply."""
    rows, t = [], 0.0
    for i in range(pairs + 1):
        rows.append(row("customer", t, f"line {chr(97 + i)}"))
        t += bot_after
        rows.append(row("bot", t, "Reply"))
        t += gap
    return newest_first(*rows[:-1])  # the customer message being answered is the newest


def test_four_bot_replies_each_answered_within_three_seconds_is_fast():
    assert bot_loop.check(_ping_pong(4, gap=1)) == "fast"


def test_three_quick_answers_are_not_enough():
    assert bot_loop.check(_ping_pong(3, gap=1)) is None


def test_one_slow_answer_breaks_the_run():
    rows = _ping_pong(4, gap=1)
    slow = [r for r in rows if r["sender"] == "customer"][1]  # the third customer message
    slow["created_at"] += timedelta(seconds=5)
    # shifting one row also shifts nothing else: the gap before it is now 5 s, so the run restarts
    assert bot_loop.check(newest_first(*rows)) is None


def test_a_person_message_ends_the_run():
    rows = _ping_pong(4, gap=1)
    rows.append(row("human", 3.2, "I am here"))
    assert bot_loop.check(newest_first(*rows)) is None


def test_a_quick_human_chat_is_not_flagged():
    rows = newest_first(
        *(row("customer", i * 12, text) for i, text in enumerate(["hi", "price?", "for 2 people", "ok", "thanks"]))
    )
    assert bot_loop.check(rows) is None


def test_the_check_can_be_turned_off(monkeypatch):
    monkeypatch.setattr(config, "BOT_LOOP_ENABLED", False)
    assert bot_loop.check(_ping_pong(4, gap=1)) is None


def test_no_rows_no_signal():
    assert bot_loop.check([]) is None
