"""
The enquiry rules, as pure functions (no database): what the AI may change, given what is stored.

- An enquiry is marked by a person ("manual"), by contact details the visitor left ("contact") or by the AI ("ai").
  A manual choice wins over contact and AI; contact wins over the AI.
- The AI suggests open or closed. It never overrides a manual state, and never moves an archived enquiry.
- Rows with no state yet fall back to the legacy status (CLOSED -> closed, anything else -> open).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

STATES = ("open", "closed", "archived")
ACTION_LIMIT = 120

Event = tuple[str, str | None, str | None]  # (kind, from, to)


@dataclass(frozen=True)
class Classification:
    """What the summary call said about a chat. None: the model did not say (or said something unusable)."""

    is_enquiry: bool | None = None
    state: str | None = None  # "open" | "closed"
    action: str | None = None  # "" = nothing needed

    @property
    def empty(self) -> bool:
        return self.is_enquiry is None and self.state is None and self.action is None


def legacy_state(status: str | None) -> str:
    return "closed" if status == "CLOSED" else "open"


def current_state(row: dict[str, Any]) -> str:
    return row.get("enquiry_state") or legacy_state(row.get("status"))


def clean_action(value: Any) -> str | None:
    """One line of at most ACTION_LIMIT characters; None when the model sent no usable text."""
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    if len(text) > ACTION_LIMIT:
        text = text[: ACTION_LIMIT - 1] + "…"
    return text


def flag(value: bool | None) -> str | None:
    return None if value is None else ("true" if value else "false")


def ai_changes(row: dict[str, Any], cls: Classification) -> tuple[dict[str, Any], list[Event]]:
    """
    (column -> new value, events) for the AI's classification of the stored `row` (keys: is_enquiry, enquiry_source,
    enquiry_state, state_source, status, action_needed). The value "NOW" stands for the database clock (action_at).
    Empty when nothing changes.
    """
    changes: dict[str, Any] = {}
    events: list[Event] = []

    if cls.is_enquiry is not None and row.get("enquiry_source") in (None, "ai"):
        differs = row.get("is_enquiry") is not cls.is_enquiry
        if differs:
            events.append(("enquiry", flag(row.get("is_enquiry")), flag(cls.is_enquiry)))
        if differs or row.get("enquiry_source") is None:
            changes.update(is_enquiry=cls.is_enquiry, enquiry_source="ai")

    state = current_state(row)
    if (
        cls.state in ("open", "closed")
        and row.get("state_source") != "manual"
        and state in ("open", "closed")
        and cls.state != state
    ):
        changes.update(enquiry_state=cls.state, state_source="ai")
        events.append(("state", state, cls.state))
        state = cls.state

    if cls.action is not None:
        action = cls.action if state == "open" else ""
        if action != (row.get("action_needed") or ""):
            changes.update(action_needed=action, action_at="NOW")
    return changes, events
