"""The MCP tools: bounded, no LLM calls. Each handler takes the arguments dict (and, for tools marked `identity`,
the verified Zer0 identity claims) and returns a JSON-able dict.

Most tools only read. The write tools (`write`: True; no readOnlyHint, so Zer0 asks the person to confirm first)
go through the same services as the dashboard: leads.service for leads, tenancy.sites for prompts.
"""

from __future__ import annotations

import difflib
import hashlib
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

from auth import zer0
from chat.prompt_store import prompt_domains, prompts_of_domain
from core.config import status_type
from core.errors import ServiceError
from leads import repository
from leads import service as leads_service
from mcp_server import links
from tenancy import sites
from tenancy.repository import domain_key_tenants

# List tools (agent standard): `limit` defaults to 20, at most 50; the result has `total` and `truncated`.
MAX_LIMIT = 50
DEFAULT_LIMIT = 20
SUMMARY_CHARS = 600
DEFAULT_PROMPT_CHARS = 20000
DEFAULT_TRANSCRIPT_CHARS = 6000
MAX_TRANSCRIPT_CHARS = 30000
MAX_TRANSCRIPT_MESSAGES = 200
STATUSES = tuple(s.value for s in status_type)
ROLES = {"human": "visitor", "ai": "assistant"}
EDITABLE_PROMPTS = ("company", "intro-message")  # of tenancy.sites.PROMPT_TYPES: company info and intro message
MAX_NOTE = 2000
MAX_DIFF_CHARS = 8000
# The MCP server sees every tenant (as the read tools do); the Zer0 role check in routes.py is the gate. The
# dashboard services take a user: this one reaches every lead and website, like a chatbot0 admin.
ZER0_SCOPE = {"is_admin": True, "tenant_id": None}


class ToolError(Exception):
    """A bad argument or unknown thing: reported to the caller as an `isError` tool result."""


def _text(args: dict[str, Any], name: str, required: bool = False) -> str | None:
    value = args.get(name)
    if value is None or value == "":
        if required:
            raise ToolError(f"'{name}' is required.")
        return None
    if not isinstance(value, str) or len(value) > 200:
        raise ToolError(f"'{name}' must be a short text.")
    return value.strip()


def _moment(args: dict[str, Any], name: str) -> datetime | None:
    """An ISO 8601 date (midnight UTC) or date-time (UTC when it has no offset)."""
    value = _text(args, name)
    if value is None:
        return None
    try:
        if len(value) <= 10:
            day = date.fromisoformat(value)
            return datetime(day.year, day.month, day.day, tzinfo=UTC)
        moment = datetime.fromisoformat(value)
    except ValueError:
        raise ToolError(f"'{name}' must be an ISO date (2026-12-01) or date-time (2026-12-01T09:00:00Z).") from None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _int(args: dict[str, Any], name: str, default: int, low: int, high: int) -> int:
    value = args.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ToolError(f"'{name}' must be a whole number from {low} to {high}.")
    return value


def _filters(args: dict[str, Any]):
    """(domain, from, to): `from` inclusive, `to` exclusive (agent standard)."""
    start, end = _moment(args, "from"), _moment(args, "to")
    if start and end and end <= start:
        raise ToolError("'to' must be later than 'from' ('to' is exclusive).")
    return _text(args, "domain"), start, end


def _limit(args: dict[str, Any]) -> int:
    return _int(args, "limit", DEFAULT_LIMIT, 1, MAX_LIMIT)


def _status(args: dict[str, Any]) -> str | None:
    value = _text(args, "status")
    if value is None:
        return None
    if value.upper() not in STATUSES:
        raise ToolError(f"'status' must be one of {', '.join(STATUSES)}.")
    return value.upper()


def _iso(value: Any) -> str | None:
    return value.isoformat() if value else None


def _linked(item: dict[str, Any], **urls: str | None) -> dict[str, Any]:
    """`item` plus each link that exists: a link is left out, never null, when there is no base URL or target."""
    return {**item, **{name: url for name, url in urls.items() if url}}


def _domain_urls(keys) -> dict[str, str]:
    """{domain key: admin link} for the keys that have an owning account, when a base URL is configured."""
    wanted = sorted({k for k in keys if k})
    if not wanted or links.base_url() is None:
        return {}
    return {key: links.domain_url(tenant) for key, tenant in domain_key_tenants(wanted).items()}


def _lead(row: dict[str, Any], domain_urls: dict[str, str], summary_chars: int) -> dict[str, Any]:
    summary = row["summary"]
    lead = {
        **row,
        "summary": summary if len(summary) <= summary_chars else summary[:summary_chars] + "...",
        "time": _iso(row["time"]),
    }
    return _linked(lead, url=links.lead_url(row["session_id"]), domain_url=domain_urls.get(row["domain"]))


def list_recent_leads(args: dict[str, Any]) -> dict[str, Any]:
    domain, start, end = _filters(args)
    status = _status(args)
    limit = _limit(args)
    total, rows = repository.recent_leads(domain, start, end, limit, status)
    domain_urls = _domain_urls(row["domain"] for row in rows)
    leads = [_lead(row, domain_urls, SUMMARY_CHARS) for row in rows]
    return {"total": total, "truncated": total > len(leads), "limit": limit, "newest_first": True, "leads": leads}


def count_leads(args: dict[str, Any]) -> dict[str, Any]:
    domain, start, end = _filters(args)
    counts = repository.lead_counts(domain, start, end, _status(args))
    return {**counts, "domain_urls": _domain_urls(counts["by_domain"])}


def _session_id(args: dict[str, Any]) -> str:
    session_id = _text(args, "session_id", required=True)
    try:
        return str(UUID(session_id))
    except ValueError:
        raise ToolError("'session_id' must be the session_id of a lead, from list_recent_leads.") from None


def _find_lead(session_id: str) -> dict[str, Any]:
    row = repository.find_lead(session_id)
    if row is None:
        raise ToolError(f"No lead with session_id '{session_id}'. Use list_recent_leads for the valid ids.")
    return row


def get_lead_conversation(args: dict[str, Any]) -> dict[str, Any]:
    session_id = _session_id(args)
    budget = _int(args, "max_chars", DEFAULT_TRANSCRIPT_CHARS, 200, MAX_TRANSCRIPT_CHARS)
    row = _find_lead(session_id)
    total, stored = repository.transcript(session_id, MAX_TRANSCRIPT_MESSAGES)
    messages, truncated = [], total > len(stored)
    for message in stored:
        if budget <= 0:
            truncated = True
            break
        content = message["content"]
        if len(content) > budget:
            content, truncated = content[:budget], True
        budget -= len(content)
        messages.append(
            {
                "role": ROLES.get(message["type"], message["type"]),
                "content": content,
                "time": _iso(message["time"]),
            }
        )
    generated = row.pop("summary_generated_at")
    lead = _lead(row, _domain_urls([row["domain"]]), MAX_TRANSCRIPT_CHARS)
    lead["summary_generated_at"] = _iso(generated)
    return {
        "lead": lead,
        "message_count": total,
        "messages_returned": len(messages),
        "oldest_first": True,
        "truncated": truncated,
        "messages": messages,
    }


def get_chat_activity(args: dict[str, Any]) -> dict[str, Any]:
    domain, start, end = _filters(args)
    limit = _limit(args)
    rows = repository.chat_activity(domain, start, end)
    domain_urls = _domain_urls(row["domain"] for row in rows[:limit])

    def rate(part: int, whole: int) -> float | None:
        return round(part / whole, 4) if whole else None

    fields = ("conversations", "leads_with_contact", "messages", "visitor_messages")
    totals = {name: sum(row[name] for row in rows) for name in fields}
    totals["conversion_rate"] = rate(totals["leads_with_contact"], totals["conversations"])
    domains = [
        _linked(
            {**row, "conversion_rate": rate(row["leads_with_contact"], row["conversations"])},
            url=domain_urls.get(row["domain"]),
        )
        for row in rows[:limit]
    ]
    return {
        "from": args.get("from") or None,
        "to": args.get("to") or None,
        "totals": totals,
        "total": len(rows),
        "truncated": len(rows) > limit,
        "limit": limit,
        "domains": domains,
    }


def list_prompt_domains(args: dict[str, Any]) -> dict[str, Any]:
    limit = _limit(args)
    rows = prompt_domains()
    shown = rows[:limit]
    domain_urls = _domain_urls(row["domain"] for row in shown)
    domains = [
        _linked({**row, "last_updated": _iso(row["last_updated"])}, url=domain_urls.get(row["domain"])) for row in shown
    ]
    return {"total": len(rows), "truncated": len(rows) > limit, "limit": limit, "domains": domains}


def get_domain_prompts(args: dict[str, Any]) -> dict[str, Any]:
    domain = _text(args, "domain", required=True)
    budget = _int(args, "max_chars", DEFAULT_PROMPT_CHARS, 100, 100000)
    rows = prompts_of_domain(domain)
    if not rows:
        raise ToolError(f"No prompts for domain '{domain}'. Use list_prompt_domains for the valid keys.")
    prompts, truncated = [], False
    for row in rows:
        text = row["text"]
        if len(text) > budget:
            text, truncated = text[:budget], True
        budget -= len(text)
        prompts.append(
            {
                "agent_type": row["agent_type"],
                "type": row["type"],
                "text": text,
                "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
            }
        )
        budget = max(budget, 0)
    result = {"domain": domain, "prompts": prompts, "truncated": truncated}
    return _linked(result, url=_domain_urls([domain]).get(domain))


# ---------------------------------------------------------------- writes and the steps before them


def _service(call, *args):
    """Run a dashboard service call; its safe message becomes the tool's error."""
    try:
        return call(*args)
    except ServiceError as e:
        raise ToolError(e.message) from None


def set_lead_status(args: dict[str, Any]) -> dict[str, Any]:
    session_id = _session_id(args)
    status = _status(args)
    if status is None:
        raise ToolError(f"'status' is required: one of {', '.join(STATUSES)}.")
    before = _find_lead(session_id)["status"]
    _service(leads_service.update_lead, ZER0_SCOPE, session_id, {"status": status})
    result = {
        "session_id": session_id,
        "changed": before != status,
        "status_before": before,
        "status": status,
        "message": f"Lead status changed from {before} to {status}." if before != status else f"Already {status}.",
    }
    return _linked(result, url=links.lead_url(session_id))


def add_lead_note(args: dict[str, Any], identity: dict[str, Any]) -> dict[str, Any]:
    session_id = _session_id(args)
    note = args.get("note")
    if not isinstance(note, str) or not note.strip():
        raise ToolError("'note' is required: the text to add to the lead's remarks.")
    if len(note) > MAX_NOTE:
        raise ToolError(f"'note' must be at most {MAX_NOTE} characters.")
    _find_lead(session_id)
    who = identity.get("name") or identity.get("email") or "Zer0"
    stamped = f"[{datetime.now(UTC).date().isoformat()}, via Zer0, {who}] {note.strip()}"
    _service(leads_service.add_note, ZER0_SCOPE, session_id, stamped)
    result = {
        "session_id": session_id,
        "note_added": stamped,
        "message": "Note added to the end of the lead's remarks (earlier remarks are kept).",
    }
    return _linked(result, url=links.lead_url(session_id))


def prepare_sales0_handover(args: dict[str, Any]) -> dict[str, Any]:
    session_id = _session_id(args)
    row = _find_lead(session_id)
    lead_url = links.lead_url(session_id)
    handover = {
        "name": row["name"] or None,
        "email": row["email"] or None,
        "phone": row["mobile_number"] or None,
        "company": None,  # chatbot0 does not capture the company
        "country": row["country"] or None,
        "notes": row["summary"][:SUMMARY_CHARS] or None,
        "source": _linked(
            {
                "system": "chatbot0",
                "session_id": session_id,
                "domain": row["domain"],
                "channel": row["channel"],
                "created_at": _iso(row["time"]),
            },
            url=lead_url,
        ),
    }
    return {
        "delivered": False,
        "has_contact": bool(handover["email"] or handover["phone"]),
        "handover": handover,
        "message": "chatbot0 has no connection to sales0, so nothing was sent. Pass `handover` to sales0 to "
        "create the prospect.",
    }


def _prompt_change(args: dict[str, Any]) -> dict[str, Any]:
    """The checked arguments of a prompt change and the prompt as it is now (resolved through the parents)."""
    domain = _text(args, "domain", required=True)
    kind = _text(args, "prompt", required=True)
    if kind not in EDITABLE_PROMPTS:
        raise ToolError(f"'prompt' must be one of {', '.join(EDITABLE_PROMPTS)}.")
    text = _service(sites.check_prompt, kind, args.get("text"))
    current = _service(sites.get_prompts, ZER0_SCOPE, domain)[kind]
    before = current["text"]
    diff = "\n".join(difflib.unified_diff(before.splitlines(), text.splitlines(), "before", "after", lineterm="", n=2))
    return {
        "domain": domain,
        "prompt": kind,
        "text": text,
        "before": before,
        "inherited": not current["own"],
        "changed": before != text,
        "base_hash": hashlib.sha256(before.encode()).hexdigest()[:16],
        "diff": diff[:MAX_DIFF_CHARS],
        "diff_truncated": len(diff) > MAX_DIFF_CHARS,
    }


def _prompt_result(change: dict[str, Any], **extra: Any) -> dict[str, Any]:
    domain = change["domain"]
    result = {
        "domain": domain,
        "prompt": change["prompt"],
        "changed": change["changed"],
        "inherited_before": change["inherited"],
        "chars_before": len(change["before"]),
        "chars_after": len(change["text"]),
        "diff": change["diff"],
        "diff_truncated": change["diff_truncated"],
        **extra,
    }
    return _linked(result, url=_domain_urls([domain]).get(domain))


def preview_prompt_change(args: dict[str, Any], identity: dict[str, Any]) -> dict[str, Any]:
    change = _prompt_change(args)
    can_apply = zer0_has_role(identity, "admin")
    if not change["changed"]:
        message = "The new text is the same as the current one: nothing would change."
    elif change["inherited"]:
        message = (
            "This site has no own text yet: it uses its parent's. Saving gives this site its own text; the "
            "parent and other sites are not changed."
        )
    else:
        message = "Saving replaces this site's own text."
    if not can_apply:
        message += " Only a chatbot0 admin can save prompt changes."
    return _prompt_result(change, base_hash=change["base_hash"], you_can_apply=can_apply, message=message)


def update_prompt(args: dict[str, Any], identity: dict[str, Any]) -> dict[str, Any]:
    expected = _text(args, "base_hash", required=True)
    change = _prompt_change(args)
    if expected != change["base_hash"]:
        raise ToolError(
            "The prompt changed since the preview. Run preview_prompt_change again and confirm the new diff."
        )
    if change["changed"]:
        _service(sites.set_prompts, ZER0_SCOPE, change["domain"], {change["prompt"]: change["text"]})
        message = f"Saved the {change['prompt']} prompt of {change['domain']}. The chatbot uses it from the next reply."
    else:
        message = "The new text is the same as the current one: nothing was saved."
    return _prompt_result(change, message=message)


def zer0_has_role(identity: dict[str, Any], needed: str) -> bool:
    return zer0.has_role(identity.get("roles"), needed)


_FILTER_PROPS = {
    "domain": {"type": "string", "description": "Domain key of the website (see list_prompt_domains), e.g. COMMON."},
    "from": {
        "type": "string",
        "description": "Only leads created at or after this moment: an ISO 8601 date (2026-12-01, midnight UTC) or "
        "date-time (2026-12-01T09:00:00Z; UTC when it has no offset).",
    },
    "to": {
        "type": "string",
        "description": "Only leads created before this moment (exclusive): an ISO 8601 date or date-time, as `from`. "
        "For all of 31 December, pass 2027-01-01.",
    },
}
_LIMIT_PROP = {
    "limit": {
        "type": "integer",
        "minimum": 1,
        "maximum": MAX_LIMIT,
        "default": DEFAULT_LIMIT,
        "description": "How many to return. `total` is the number that matched; `truncated` is true when that is "
        "more than were returned.",
    }
}
_STATUS_PROP = {
    "status": {
        "type": "string",
        "enum": list(STATUSES),
        "description": "Only leads with this status (the status staff set on the dashboard; new leads are OPEN).",
    }
}

_WHEN = (
    "chatbot0 is the website chat agent (the sales chatbot visitors talk to on a company website): "
    "use it for questions about website leads and chat activity or how a site's chatbot is configured. "
    "Not for company docs or knowledge-base questions (use the documentation agent). "
)
_LINKS = (
    " Results include admin links: each lead has `url` (the chatbot0 leads dashboard, where its row opens the "
    "full conversation) and each domain has a link to its account on the chatbot0 admin page. Give these links "
    "to the user; they need a chatbot0 sign-in. A link is left out when none is available."
)

TOOLS: dict[str, dict[str, Any]] = {
    "list_recent_leads": {
        "description": _WHEN
        + "List the most recent website-chat leads, newest first, optionally for one domain, one status and a "
        "date range. Each lead has session_id, name, email, phone, country, status, a conversation summary, "
        "domain, channel and time. Use it to see who wrote in; pass a lead's session_id to "
        "get_lead_conversation for the transcript. "
        "`total` is the number of matching leads and `truncated` is true when more matched than were returned. "
        f"Leads are personal data: only a bounded list (max {MAX_LIMIT}, most recent first) is ever returned; "
        "share it only with people who need it, and prefer count_leads or get_chat_activity for numbers." + _LINKS,
        "inputSchema": {
            "type": "object",
            "properties": {
                **_FILTER_PROPS,
                **_STATUS_PROP,
                **_LIMIT_PROP,
            },
            "additionalProperties": False,
        },
        "handler": list_recent_leads,
        "min_role": "editor",
    },
    "count_leads": {
        "description": _WHEN
        + "Count website-chat leads (conversations where the visitor wrote a message): the total plus breakdowns "
        "by domain, by status and by day (newest 31 days), optionally for one domain, one status and a date "
        "range. Use it for 'how many leads' questions. Contains no personal data. `domain_urls` maps each domain "
        "key to its account on the chatbot0 admin page (admin link; keys without one are left out).",
        "inputSchema": {
            "type": "object",
            "properties": {**_FILTER_PROPS, **_STATUS_PROP},
            "additionalProperties": False,
        },
        "handler": count_leads,
        "min_role": "viewer",
    },
    "get_lead_conversation": {
        "description": _WHEN
        + "Read the stored chat transcript of one lead: the lead's details (name, email, phone, status, domain, "
        "the stored conversation summary and when it was written), the number of stored messages, and the "
        "messages oldest first (as the dashboard shows them) with role (visitor or assistant), content and time. "
        "Use it when someone asks what a specific lead said or wants; get the session_id from list_recent_leads. "
        "The text is cut at `max_chars` (and at "
        f"{MAX_TRANSCRIPT_MESSAGES} messages); `truncated` says so, and the lead's `url` opens the whole "
        "conversation. Nothing is summarised here: `summary` is the one already stored (empty if none yet). "
        "Transcripts are personal data: one conversation per call, bounded; quote only what the asker needs." + _LINKS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "The lead's session_id, from list_recent_leads."},
                "max_chars": {
                    "type": "integer",
                    "minimum": 200,
                    "maximum": MAX_TRANSCRIPT_CHARS,
                    "default": DEFAULT_TRANSCRIPT_CHARS,
                    "description": "Total message text budget; a longer transcript is cut and `truncated` is true.",
                },
            },
            "required": ["session_id"],
            "additionalProperties": False,
        },
        "handler": get_lead_conversation,
        "min_role": "editor",
    },
    "get_chat_activity": {
        "description": _WHEN
        + "Chat activity per website (domain key) for conversations started in a date range: `conversations` "
        "(chats where the visitor wrote at least once; the same thing count_leads counts), `messages` and "
        "`visitor_messages` stored in those conversations, `leads_with_contact` (conversations with a stored "
        "email or phone number) and `conversion_rate` (leads_with_contact / conversations, 0 to 1; null without "
        "conversations), plus the same numbers over all domains in `totals`. Use it for 'how is the chatbot doing "
        "on site X this week' questions. Busiest domains first, up to `limit`; `total` is the number of domains "
        "and `truncated` says more were left out. Counts only, no personal data. WhatsApp conversations always "
        "have a phone number, so they always count as leads_with_contact. Not stored, so not available: widget "
        "opens without a message, page views, the page a chat started on, and top questions. Each domain has "
        "`url`, an admin link to its account on the chatbot0 admin page (left out when none is available).",
        "inputSchema": {
            "type": "object",
            "properties": {**_FILTER_PROPS, **_LIMIT_PROP},
            "additionalProperties": False,
        },
        "handler": get_chat_activity,
        "min_role": "viewer",
    },
    "list_prompt_domains": {
        "description": _WHEN
        + "List the domain keys (websites) that have chatbot prompt configuration, with the number of prompts "
        "and when the newest changed, by key, up to `limit` (`total` and `truncated` say whether there are more). "
        "Use it to find the key for get_domain_prompts or the domain filters. "
        "Each domain has `url`, an admin link to its account on the chatbot0 admin page (left out when the key "
        "has no account).",
        "inputSchema": {"type": "object", "properties": dict(_LIMIT_PROP), "additionalProperties": False},
        "handler": list_prompt_domains,
        "min_role": "viewer",
    },
    "get_domain_prompts": {
        "description": _WHEN
        + "Read the chatbot's prompts for one domain (agent type, prompt type and text: the persona, company "
        "facts, intro message, ...). Read-only; use it to explain or review how a site's chatbot is set up. "
        "The result has `url`, an admin link to the domain's account on the chatbot0 admin page (left out when "
        "the key has no account).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "domain": {"type": "string", "description": "Domain key, from list_prompt_domains."},
                "max_chars": {
                    "type": "integer",
                    "minimum": 100,
                    "maximum": 100000,
                    "default": DEFAULT_PROMPT_CHARS,
                    "description": "Total text budget; longer prompts are cut and `truncated` is true.",
                },
            },
            "required": ["domain"],
            "additionalProperties": False,
        },
        "handler": get_domain_prompts,
        "min_role": "viewer",
    },
}


_SESSION_PROP = {"session_id": {"type": "string", "description": "The lead's session_id, from list_recent_leads."}}
_ASKER_PROP = {
    "asker_slack_id": {
        "type": "string",
        "description": "Slack user id of the person who asked (filled in by Zer0; recorded in the audit log).",
    }
}
_PROMPT_PROPS = {
    "domain": {"type": "string", "description": "Domain key of the website, from list_prompt_domains."},
    "prompt": {
        "type": "string",
        "enum": list(EDITABLE_PROMPTS),
        "description": "Which prompt: `company` (the facts about the company the chatbot uses) or "
        "`intro-message` (the first message the widget shows).",
    },
    "text": {
        "type": "string",
        "maxLength": sites.MAX_PROMPT,
        "description": f"The whole new text (it replaces the old one; 1 to {sites.MAX_PROMPT} characters).",
    },
}
_WRITE = (
    " This CHANGES data in chatbot0: call it only after the person confirmed this exact change. The result says "
    "what changed and has `url`, an admin link to check it (left out when none is available)."
)

TOOLS.update(
    {
        "set_lead_status": {
            "description": _WHEN
            + "Change the status of one website lead (the status staff set on the leads dashboard: "
            f"{', '.join(STATUSES)}). Get the session_id from list_recent_leads." + _WRITE,
            "inputSchema": {
                "type": "object",
                "properties": {
                    **_SESSION_PROP,
                    "status": {"type": "string", "enum": list(STATUSES), "description": "The new status."},
                    **_ASKER_PROP,
                },
                "required": ["session_id", "status"],
                "additionalProperties": False,
            },
            "handler": set_lead_status,
            "min_role": "editor",
            "write": True,
            "audit_ids": ("session_id", "status"),
            "why": "changes a lead",
        },
        "add_lead_note": {
            "description": _WHEN
            + "Add a note to one website lead: it goes at the end of the lead's remarks on the leads dashboard, "
            "stamped with the date and who asked; earlier remarks are kept. Get the session_id from "
            f"list_recent_leads. At most {MAX_NOTE} characters." + _WRITE,
            "inputSchema": {
                "type": "object",
                "properties": {
                    **_SESSION_PROP,
                    "note": {"type": "string", "maxLength": MAX_NOTE, "description": "The note to add."},
                    **_ASKER_PROP,
                },
                "required": ["session_id", "note"],
                "additionalProperties": False,
            },
            "handler": add_lead_note,
            "min_role": "editor",
            "write": True,
            "identity": True,
            "audit_ids": ("session_id",),
            "why": "changes a lead",
        },
        "prepare_sales0_handover": {
            "description": _WHEN
            + "Prepare a website lead for handing over to sales0 as a new prospect. chatbot0 has no connection to "
            "sales0, so this sends nothing and changes nothing: it returns `handover` (name, email, phone, "
            "company (always null: chatbot0 does not capture it), country, the conversation summary as notes, and "
            "`source` with the chatbot0 session_id, domain and admin link). Give `handover` to sales0's tool for "
            "creating a prospect. `has_contact` is false when the lead left no email or phone. Personal data: "
            "one lead per call.",
            "inputSchema": {
                "type": "object",
                "properties": dict(_SESSION_PROP),
                "required": ["session_id"],
                "additionalProperties": False,
            },
            "handler": prepare_sales0_handover,
            "min_role": "editor",
        },
        "preview_prompt_change": {
            "description": _WHEN
            + "Step 1 of changing a site's chatbot prompt (company info or intro message): shows what would "
            "change, changes nothing. Returns the unified `diff` (before -> after), the sizes, whether the site "
            "now inherits the text from a parent site (`inherited_before`), `base_hash` (pass it to "
            "update_prompt) and `you_can_apply` (only chatbot0 admins can save). Show the diff to the person; "
            "if they confirm, call update_prompt with the same domain, prompt, text and the base_hash. `url` is an "
            "admin link to the site's account on the chatbot0 admin page (left out when none is available).",
            "inputSchema": {
                "type": "object",
                "properties": dict(_PROMPT_PROPS),
                "required": ["domain", "prompt", "text"],
                "additionalProperties": False,
            },
            "handler": preview_prompt_change,
            "min_role": "viewer",
            "identity": True,
        },
        "update_prompt": {
            "description": _WHEN
            + "Step 2 of changing a site's chatbot prompt: saves the new company info or intro message for that "
            "site only (its parent and other sites keep theirs), with the same size limit as the dashboard. Call "
            "preview_prompt_change first and pass its `base_hash`: if the prompt changed since, nothing is saved. "
            "Needs the chatbot0 admin role. The result has the diff that was applied." + _WRITE,
            "inputSchema": {
                "type": "object",
                "properties": {
                    **_PROMPT_PROPS,
                    "base_hash": {"type": "string", "description": "`base_hash` from preview_prompt_change."},
                    **_ASKER_PROP,
                },
                "required": ["domain", "prompt", "text", "base_hash"],
                "additionalProperties": False,
            },
            "handler": update_prompt,
            "min_role": "admin",
            "write": True,
            "identity": True,
            "audit_ids": ("domain", "prompt"),
            "why": "changes what a website's chatbot says",
        },
    }
)


def tool_list() -> list[dict[str, Any]]:
    """Read tools carry readOnlyHint; write tools carry none, so Zer0 asks the person to confirm before calling."""
    return [
        {
            "name": name,
            "description": t["description"],
            "inputSchema": t["inputSchema"],
            **({} if t.get("write") else {"annotations": {"readOnlyHint": True}}),
        }
        for name, t in TOOLS.items()
    ]


def exists(name: str) -> bool:
    return name in TOOLS


def is_write(name: str) -> bool:
    return bool(TOOLS.get(name, {}).get("write"))


def audit_ids(name: str) -> tuple[str, ...]:
    """The arguments of a write tool that name what it changes (ids only), for the audit log."""
    return TOOLS.get(name, {}).get("audit_ids", ())


def why(name: str) -> str:
    """What a tool does that needs its role, for the refusal."""
    return TOOLS.get(name, {}).get("why", "returns personal data (website leads' contact details and conversations)")


def run(name: str, arguments: dict[str, Any], identity: dict[str, Any]) -> dict[str, Any]:
    tool = TOOLS[name]
    # The schemas allow no other arguments. Refuse one instead of ignoring it, so a filter a caller still sends
    # under an old name (`since`, `until`) is an error rather than an unfiltered result.
    unknown = sorted(set(arguments) - set(tool["inputSchema"]["properties"]))
    if unknown:
        allowed = ", ".join(tool["inputSchema"]["properties"]) or "none"
        raise ToolError(f"Unknown argument(s): {', '.join(unknown)}. This tool takes: {allowed}.")
    return tool["handler"](arguments, identity) if tool.get("identity") else tool["handler"](arguments)


def min_role(name: str) -> str:
    """The Zer0 role a caller needs for a tool: viewer for numbers and configuration, editor for personal data
    (lead lists and transcripts) and lead changes, admin for prompt changes. Unknown tools need admin (they are
    refused as unknown anyway)."""
    tool = TOOLS.get(name)
    return tool["min_role"] if tool else "admin"
