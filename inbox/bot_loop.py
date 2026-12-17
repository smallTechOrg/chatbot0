"""
Bot-loop detection: does this WhatsApp chat look like two bots talking to each other?

Deterministic and cheap: no LLM, one query over the chat's recent messages (inbox_repo.recent_for_loop), then plain
counting here. Two signals (limits in core/config.py, BOT_LOOP_*):
  repeat: the same customer text (case, spaces and digits ignored; at least BOT_LOOP_REPEAT_MIN_CHARS long)
          several times within a few minutes.
  fast:   too many customer messages in a short time, or a run of bot replies each answered within seconds.
A redelivered message is never recorded twice, so it never counts. Also holds BOT_LOOP_REPLY, the fixed closing
line sent when a loop is found.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import timedelta
from pathlib import Path

from core import config

BOT_LOOP_REPLY = (
    (Path(__file__).resolve().parent.parent / "prompts" / "bot_loop_reply.txt").read_text(encoding="utf-8").strip()
)
# The event line in the thread.
EVENT_LINE = "Bot paused: this looks like an automated chat"

LOOKBACK_SECONDS = max(config.BOT_LOOP_REPEAT_MINUTES * 60, config.BOT_LOOP_BURST_SECONDS, 60)
ROW_LIMIT = 60  # enough for every signal at the default limits

_SPACES = re.compile(r"\s+")
_DIGITS = re.compile(r"\d+")


def normalise(text: str) -> str:
    """Lower case, one space between words, each run of digits as #: "Code 4821" and "code 77" are the same text."""
    return _DIGITS.sub("#", _SPACES.sub(" ", text.lower()).strip())


def check(rows: list[dict]) -> str | None:
    """
    The name of the signal that fired ("repeat", "burst" or "fast"), else None. *rows*: the chat's recent
    customer, bot and person messages, newest first, with sender, kind, body and created_at; the customer message
    being answered is the newest.
    """
    if not config.BOT_LOOP_ENABLED or not rows:
        return None
    customer = [r for r in rows if r["sender"] == "customer"]
    if not customer:
        return None
    newest = customer[0]["created_at"]
    return _repeat(customer, newest) or _burst(customer, newest) or _fast(list(reversed(rows)))


def _repeat(customer: list[dict], newest) -> str | None:
    since = newest - timedelta(minutes=config.BOT_LOOP_REPEAT_MINUTES)
    texts = Counter(
        normalise(r["body"]) for r in customer if r["kind"] == "text" and r["body"] and r["created_at"] >= since
    )
    for text in [t for t in texts if len(t) < config.BOT_LOOP_REPEAT_MIN_CHARS]:
        del texts[text]  # "hi", "ok", "?" sent again by a waiting person are not a loop
    return "repeat" if texts and max(texts.values()) >= config.BOT_LOOP_REPEAT_COUNT else None


def _burst(customer: list[dict], newest) -> str | None:
    since = newest - timedelta(seconds=config.BOT_LOOP_BURST_SECONDS)
    recent = sum(1 for r in customer if r["created_at"] >= since)
    return "burst" if recent > config.BOT_LOOP_BURST_COUNT else None


def _fast(rows: list[dict]) -> str | None:
    """Oldest first. A bot reply answered by the customer within the limit extends the run; anything else ends it."""
    limit = timedelta(seconds=config.BOT_LOOP_FAST_SECONDS)
    run, previous = 0, None
    for row in rows:
        if row["sender"] == "customer":
            run = (
                run + 1
                if previous is not None
                and previous["sender"] == "bot"
                and (row["created_at"] - previous["created_at"] <= limit)
                else 0
            )
        elif row["sender"] != "bot":
            run = 0
        if run >= config.BOT_LOOP_FAST_REPLIES:
            return "fast"
        previous = row
    return None
