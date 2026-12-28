"""
Person-request detection: does a WhatsApp or website customer ask to talk to a human?

One small classifier call per customer message (prompts/handoff_detect.txt) answers yes or no. It never raises: a
timeout, an outage or an unreadable answer all count as "no", because a missed request costs one more customer
message while a blocked chat costs the sale. Also holds HANDOFF_REPLY (the fixed fallback) and the prompt
notes for the bot's own reply to a request.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path

from langchain_core.messages import HumanMessage

from core import config
from core.llm import get_classifier_model

logger = logging.getLogger(__name__)

_PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"
_DETECT_PROMPT = (_PROMPTS_DIR / "handoff_detect.txt").read_text(encoding="utf-8").strip()
# What the customer is told when they ask for a person (a fixed text, no LLM).
# It is also the fallback when the bot's real reply to a person request cannot be written in time.
HANDOFF_REPLY = (_PROMPTS_DIR / "handoff_reply.txt").read_text(encoding="utf-8").strip()
# Added to the system prompt for the one reply to a person request (tell them a team member was asked, keep helping),
# and for the replies after it while the request is open and nobody has taken over (do not repeat it, do not deny it).
PERSON_REQUESTED_NOTE = (_PROMPTS_DIR / "person_requested_note.txt").read_text(encoding="utf-8").strip()
PERSON_PENDING_NOTE = (_PROMPTS_DIR / "person_pending_note.txt").read_text(encoding="utf-8").strip()

CONTEXT_BODY_LIMIT = 500
MESSAGE_LIMIT = 2000
NO_CONTEXT = "(none)"
_FENCE = re.compile(r"^```[a-zA-Z]*\s*(.*?)\s*```$", re.DOTALL)


@dataclass(frozen=True)
class Verdict:
    wants_human: bool
    latency_ms: int
    error: str | None  # exception type name, or "bad_json"; None on success


def _context_lines(context: list[dict]) -> str:
    """Earlier messages as "Customer: ..." / "Business: ..." lines (bot and human are both the business)."""
    lines = []
    for entry in context or []:
        who = "Customer" if entry.get("sender") == "customer" else "Business"
        lines.append(f"{who}: {str(entry.get('body') or '')[:CONTEXT_BODY_LIMIT]}")
    return "\n".join(lines) or NO_CONTEXT


def build_prompt(text: str, context: list[dict]) -> str:
    """The classifier prompt for one message. Plain replacement: the prompt itself contains JSON braces."""
    return _DETECT_PROMPT.replace("{context}", _context_lines(context)).replace(
        "{message}", (text or "")[:MESSAGE_LIMIT]
    )


def _parse(raw: object) -> bool | None:
    """True/False for exactly {"wants_human": <bool>} (code fences allowed); None for any other shape."""
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    fenced = _FENCE.match(cleaned)
    if fenced:
        cleaned = fenced.group(1)
    try:
        data = json.loads(cleaned)
    except ValueError:
        return None
    if not isinstance(data, dict) or set(data) != {"wants_human"} or not isinstance(data["wants_human"], bool):
        return None
    return data["wants_human"]


def detect(text: str, context: list[dict] | None = None, conversation_id: int | str | None = None) -> Verdict:
    """
    Whether the customer's last message asks for a person. *context* is up to 4 earlier messages, oldest first
    ([{"sender": "customer"|"bot"|"human", "body": str}]). *conversation_id* only labels the log line.
    Never raises: any failure is Verdict(False, ..., error=<exception type name or "bad_json">).
    """
    started = time.monotonic()
    wants_human, error = False, None
    try:
        reply = get_classifier_model().invoke([HumanMessage(content=build_prompt(text, context or []))])
        verdict = _parse(getattr(reply, "content", None))
        if verdict is None:
            error = "bad_json"
        else:
            wants_human = verdict
    except Exception as exc:  # the chat must never wait on, or fail because of, the classifier
        error = type(exc).__name__
    latency_ms = int((time.monotonic() - started) * 1000)
    logger.info(
        f"[HANDOFF] conversation={conversation_id if conversation_id is not None else '-'} "
        f"wants_human={wants_human} latency_ms={latency_ms} model={config.HANDOFF_MODEL} error={error or '-'}"
    )
    return Verdict(wants_human, latency_ms, error)
