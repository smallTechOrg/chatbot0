"""
Who may see and change which enquiry (a user reaches their own tenant's; admins reach all), the shape of a card for
the Overview page, and the action line.

The action line of an open enquiry is computed, in this order: the chat's own state (a possible bot, the customer
asked for a person, a reply is waiting for a person who has the chat), else the AI's `action_needed`, else none.
Closed, archived and "not an enquiry" rows never show an action.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from core import config
from enquiries import repository
from enquiries.repository import Filters
from enquiries.rules import STATES
from inbox import service as inbox_service
from inbox.service import InboxError, check_id

logger = logging.getLogger(__name__)

PAGE_DEFAULT = 30
PAGE_MAX = 100
BULK_MAX = 100
MAX_NOTES = 5000
LIST_STATES = (*STATES, "not")
BULK_ACTIONS = ("open", "close", "archive", "delete", "not_enquiry")
_STATE_ACTION = {"open": "open", "closed": "close", "archived": "archive"}

ACTION_TEXT = {
    "possible_bot": "Possible bot",
    "person_requested": "Customer asked for a person",
    "reply_waiting": "Reply waiting",
    "none": "No action needed",
}


def _iso(moment: datetime | None) -> str | None:
    return moment.astimezone(UTC).isoformat() if moment else None


def action_line(row: dict[str, Any]) -> dict[str, Any]:
    """{"kind", "text", "since"}: kind is possible_bot | person_requested | reply_waiting | ai | none."""
    if row["state"] == "open" and row["is_enquiry"] is not False:
        if row["suspected_bot_at"] is not None:
            return {"kind": "possible_bot", "text": ACTION_TEXT["possible_bot"], "since": _iso(row["suspected_bot_at"])}
        if row["handoff_requested_at"] is not None:
            return {
                "kind": "person_requested",
                "text": ACTION_TEXT["person_requested"],
                "since": _iso(row["handoff_requested_at"]),
            }
        if row["mode"] == "human" and row["last_message_sender"] == "customer":
            return {
                "kind": "reply_waiting",
                "text": ACTION_TEXT["reply_waiting"],
                "since": _iso(row["last_inbound_at"]),
            }
        if row["action_needed"]:
            return {"kind": "ai", "text": row["action_needed"], "since": _iso(row["action_at"])}
    return {"kind": "none", "text": ACTION_TEXT["none"], "since": None}


def card(row: dict[str, Any], *, admin: bool = False) -> dict[str, Any]:
    """One enquiry as the Overview card needs it."""
    badges = []
    if row["email"] or row["mobile"]:
        badges.append("contact_left")
    if row["mode"] == "human":
        badges.append("with_team")
    if not row["classified"]:
        badges.append("unclassified")
    name = (
        row["name"]
        or row["mobile"]
        or row["email"]
        or ("WhatsApp customer" if row["channel"] == "whatsapp" else "Web visitor")
    )
    out = {
        "session_id": row["session_id"],
        "conversation_id": row["conversation_id"],
        "name": name,
        "contact": {"email": row["email"], "phone": row["mobile"], "country": row["country"]},
        "channel": row["channel"],
        "site": row["site"],
        "last_message_at": _iso(row["last_activity"]),
        "created_at": _iso(row["created_at"]),
        "summary": row["summary"],
        "update": {"text": row["summary_update"], "at": _iso(row["summary_update_at"])}
        if row["summary_update"]
        else None,
        "action": action_line(row),
        "badges": badges,
        "state": row["state"],
        "state_source": row["state_source"],
        "is_enquiry": row["is_enquiry"],
        "enquiry_source": row["enquiry_source"],
        "classified": row["classified"],
        "notes": row["notes"],
        "mode": row["mode"],
        "needs_reply": row["needs_reply"],
    }
    if admin:
        out["tenant"] = row["tenant"]
    return out


# -- cursor and filters ------------------------------------------------------------------------------------------


def _encode_cursor(row: dict[str, Any]) -> str:
    return inbox_service._encode([row["last_activity"].astimezone(UTC).isoformat(), row["ci_id"]])


def _decode_cursor(text: str) -> tuple[datetime, int]:
    value = inbox_service._decode(text, "cursor")
    try:
        at, row_id = value[0], value[1]
    except (TypeError, IndexError, KeyError) as exc:
        raise InboxError("Invalid cursor.", 400) from exc
    return inbox_service._moment(at, "cursor"), check_id(row_id, "cursor")


def _day_or_moment(text: str, what: str, *, end: bool) -> datetime:
    """A date (the day in the business timezone; `end`: up to and excluding the next day) or a full ISO moment."""
    try:
        if len(text) == 10:
            start = datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(config.PERIODIC_SUMMARY_TIMEZONE))
            moment = start + timedelta(days=1) if end else start
        else:
            moment = datetime.fromisoformat(text)
            moment = moment if moment.tzinfo else moment.replace(tzinfo=UTC)
    except (ValueError, OverflowError) as exc:
        raise InboxError(f"Invalid {what}.", 400) from exc
    return inbox_service._moment(moment.astimezone(UTC).isoformat(), what)


def _filters(params: Mapping[str, str]) -> Filters:
    state = params.get("state") or "open"
    if state not in LIST_STATES:
        raise InboxError(f"state must be one of {', '.join(LIST_STATES)}.", 400)
    channel = params.get("channel") or None
    if channel not in (None, "whatsapp", "web"):
        raise InboxError("channel must be whatsapp or web.", 400)
    site = (params.get("site") or "").strip() or None
    if site and len(site) > 200:
        raise InboxError("Invalid site.", 400)
    q = (params.get("q") or "").strip()
    if len(q) > 100:
        raise InboxError("The search is too long.", 400)
    date_from, date_to = params.get("from"), params.get("to")
    return Filters(
        state=state,
        attention=(params.get("attention") or "").lower() in ("1", "true", "yes"),
        channel=channel,
        site=site,
        date_from=_day_or_moment(date_from, "from", end=False) if date_from else None,
        date_to=_day_or_moment(date_to, "to", end=True) if date_to else None,
        q=q,
    )


def _limit(params: Mapping[str, str]) -> int:
    raw = params.get("limit")
    if raw in (None, ""):
        return PAGE_DEFAULT
    if not raw.isdigit() or not 1 <= int(raw) <= PAGE_MAX:
        raise InboxError(f"limit must be 1 to {PAGE_MAX}.", 400)
    return int(raw)


# -- reads -------------------------------------------------------------------------------------------------------


def list_enquiries(user: dict, params: Mapping[str, str]) -> dict[str, Any]:
    """The Overview cards, newest activity first: {"enquiries": [card], "next_cursor": str | None}."""
    filters, limit = _filters(params), _limit(params)
    cursor = params.get("cursor")
    rows = repository.list_enquiries(
        inbox_service._tenant_scope(user, params), filters, _decode_cursor(cursor) if cursor else None, limit + 1
    )
    page = rows[:limit]
    return {
        "enquiries": [card(r, admin=bool(user["is_admin"])) for r in page],
        "next_cursor": _encode_cursor(page[-1]) if len(rows) > limit else None,
    }


def stats(user: dict, params: Mapping[str, str]) -> dict[str, Any]:
    row = repository.stats(inbox_service._tenant_scope(user, params), config.PERIODIC_SUMMARY_TIMEZONE)
    return {
        "open": row["open"],
        "needing_action": row["needing_action"],
        "new_today": row["new_today"],
        "counts": {
            "open": row["open"],
            "closed": row["closed"],
            "archived": row["archived"],
            "not": row["not_enquiry"],
        },
    }


_EVENT_LABELS = {
    "reopened": "Reopened: new message",
    "auto_archive": "Archived: no activity for 30 days",
    "deleted": "Deleted",
}


def _event_label(e: dict[str, Any]) -> str:
    kind, new = e["kind"], e["to_value"]
    who = e["user_name"] or ("the AI" if kind in ("state", "enquiry") else None)
    if kind in _EVENT_LABELS:
        label = _EVENT_LABELS[kind]
        return f"{label} by {e['user_name']}" if e["user_name"] and kind == "deleted" else label
    if kind == "state":
        return f"{(new or '').capitalize()} by {who}" if new else "State changed"
    if kind == "enquiry_contact":
        return "Marked as an enquiry: left contact details"
    if kind == "enquiry":
        text = "Marked as an enquiry" if new == "true" else "Marked as not an enquiry"
        return f"{text} by {who}"
    return kind


def events(user: dict, session_id: str) -> dict[str, Any]:
    """The history of one enquiry the user may see, newest first."""
    _visible(user, session_id)
    return {
        "events": [
            {
                "id": e["id"],
                "kind": e["kind"],
                "from": e["from_value"],
                "to": e["to_value"],
                "label": _event_label(e),
                "user": {"id": e["user_id"], "name": e["user_name"]} if e["user_id"] is not None else None,
                "at": _iso(e["created_at"]),
            }
            for e in repository.events(session_id)
        ]
    }


# -- changes -----------------------------------------------------------------------------------------------------


def _visible(user: dict, session_id: str) -> dict[str, Any]:
    if not isinstance(session_id, str) or not 1 <= len(session_id) <= 100:
        raise InboxError("No such enquiry.", 404)
    row = repository.get_enquiry(inbox_service._tenant_scope(user), session_id)
    if row is None:
        raise InboxError("No such enquiry.", 404)
    return row


def patch(user: dict, session_id: str, data: Mapping[str, Any]) -> dict[str, Any]:
    """A person's change: state (open | closed | archived), notes and/or is_enquiry. Returns {"enquiry": card}."""
    inbox_service._require_active(user)
    state, notes, is_enquiry = data.get("state"), data.get("notes"), data.get("is_enquiry")
    if state is None and notes is None and is_enquiry is None:
        raise InboxError("Send state, notes or is_enquiry.", 400)
    if state is not None and state not in _STATE_ACTION:
        raise InboxError(f"state must be one of {', '.join(STATES)}.", 400)
    if notes is not None and (not isinstance(notes, str) or len(notes) > MAX_NOTES):
        raise InboxError(f"notes must be text of at most {MAX_NOTES} characters.", 400)
    if is_enquiry is not None and not isinstance(is_enquiry, bool):
        raise InboxError("is_enquiry must be true or false.", 400)
    scope = inbox_service._tenant_scope(user)
    if not repository.patch(scope, user, session_id, _STATE_ACTION.get(state), notes, is_enquiry):
        raise InboxError("No such enquiry.", 404)
    logger.info("[ENQUIRIES] patch session=%s user=%s state=%s", session_id, user["id"], state)
    return {"enquiry": card(repository.get_enquiry(scope, session_id) or _gone(), admin=bool(user["is_admin"]))}


def _gone() -> dict[str, Any]:
    raise InboxError("No such enquiry.", 404)


def bulk(user: dict, data: Mapping[str, Any]) -> dict[str, Any]:
    """{ids (session ids, at most 100), action: open | close | archive | delete | not_enquiry} ->
    {"results": {session_id: changed | unchanged | not_found}}."""
    inbox_service._require_active(user)
    action, raw = data.get("action"), data.get("ids")
    if action not in BULK_ACTIONS:
        raise InboxError("Unknown action.", 400)
    if not isinstance(raw, list) or not raw:
        raise InboxError("Choose at least one enquiry.", 400)
    if len(raw) > BULK_MAX:
        raise InboxError(f"Choose at most {BULK_MAX} enquiries at a time.", 400)
    if not all(isinstance(i, str) and 1 <= len(i) <= 100 for i in raw):
        raise InboxError("Invalid ids.", 400)
    ids = list(dict.fromkeys(raw))
    results = repository.apply_manual(inbox_service._tenant_scope(user), user, ids, action)
    logger.info(
        "[ENQUIRIES] bulk action=%s count=%d user=%s changed=%d",
        action, len(ids), user["id"], sum(r == "changed" for r in results.values()),
    )  # fmt: skip
    return {"results": results}
