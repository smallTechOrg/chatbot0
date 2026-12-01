"""The MCP tools: read-only, bounded, no LLM calls. Each handler takes the arguments dict, returns a JSON-able dict."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from chat.prompt_store import prompt_domains, prompts_of_domain
from core.config import status_type
from leads import repository
from mcp_server import links
from tenancy.repository import domain_key_tenants

MAX_LEADS = 50
DEFAULT_LEADS = 20
SUMMARY_CHARS = 600
DEFAULT_PROMPT_CHARS = 20000
DEFAULT_TRANSCRIPT_CHARS = 6000
MAX_TRANSCRIPT_CHARS = 30000
MAX_TRANSCRIPT_MESSAGES = 200
MAX_ACTIVITY_DOMAINS = 50
STATUSES = tuple(s.value for s in status_type)
ROLES = {"human": "visitor", "ai": "assistant"}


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


def _day(args: dict[str, Any], name: str, end: bool = False) -> datetime | None:
    value = _text(args, name)
    if value is None:
        return None
    try:
        day = date.fromisoformat(value)
    except ValueError:
        raise ToolError(f"'{name}' must be a date like 2026-12-31.") from None
    start = datetime(day.year, day.month, day.day, tzinfo=UTC)
    return start + timedelta(days=1) if end else start  # `until` is inclusive of its day


def _int(args: dict[str, Any], name: str, default: int, low: int, high: int) -> int:
    value = args.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ToolError(f"'{name}' must be a whole number from {low} to {high}.")
    return value


def _filters(args: dict[str, Any]):
    return _text(args, "domain"), _day(args, "since"), _day(args, "until", end=True)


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
    domain, since, until = _filters(args)
    status = _status(args)
    limit = _int(args, "limit", DEFAULT_LEADS, 1, MAX_LEADS)
    rows = repository.recent_leads(domain, since, until, limit, status)
    domain_urls = _domain_urls(row["domain"] for row in rows)
    leads = [_lead(row, domain_urls, SUMMARY_CHARS) for row in rows]
    return {"count": len(leads), "limit": limit, "newest_first": True, "leads": leads}


def count_leads(args: dict[str, Any]) -> dict[str, Any]:
    domain, since, until = _filters(args)
    counts = repository.lead_counts(domain, since, until, _status(args))
    return {**counts, "domain_urls": _domain_urls(counts["by_domain"])}


def get_lead_conversation(args: dict[str, Any]) -> dict[str, Any]:
    session_id = _text(args, "session_id", required=True)
    budget = _int(args, "max_chars", DEFAULT_TRANSCRIPT_CHARS, 200, MAX_TRANSCRIPT_CHARS)
    try:
        session_id = str(UUID(session_id))
    except ValueError:
        raise ToolError("'session_id' must be the session_id of a lead, from list_recent_leads.") from None
    row = repository.find_lead(session_id)
    if row is None:
        raise ToolError(f"No lead with session_id '{session_id}'. Use list_recent_leads for the valid ids.")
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
    domain, since, until = _filters(args)
    rows = repository.chat_activity(domain, since, until)
    domain_urls = _domain_urls(row["domain"] for row in rows)

    def rate(part: int, whole: int) -> float | None:
        return round(part / whole, 4) if whole else None

    fields = ("conversations", "leads_with_contact", "messages", "visitor_messages")
    total = {name: sum(row[name] for row in rows) for name in fields}
    total["conversion_rate"] = rate(total["leads_with_contact"], total["conversations"])
    domains = [
        _linked(
            {**row, "conversion_rate": rate(row["leads_with_contact"], row["conversations"])},
            url=domain_urls.get(row["domain"]),
        )
        for row in rows[:MAX_ACTIVITY_DOMAINS]
    ]
    return {
        "since": args.get("since") or None,
        "until": args.get("until") or None,
        "total": total,
        "domain_count": len(rows),
        "domains_truncated": len(rows) > MAX_ACTIVITY_DOMAINS,
        "domains": domains,
    }


def list_prompt_domains(args: dict[str, Any]) -> dict[str, Any]:
    rows = prompt_domains()
    domain_urls = _domain_urls(row["domain"] for row in rows)
    domains = [
        _linked({**row, "last_updated": _iso(row["last_updated"])}, url=domain_urls.get(row["domain"])) for row in rows
    ]
    return {"domains": domains}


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


_FILTER_PROPS = {
    "domain": {"type": "string", "description": "Domain key of the website (see list_prompt_domains), e.g. COMMON."},
    "since": {"type": "string", "description": "Only leads created on or after this date (YYYY-MM-DD, UTC)."},
    "until": {"type": "string", "description": "Only leads created on or before this date (YYYY-MM-DD, UTC)."},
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
        f"Leads are personal data: only a bounded list (max {MAX_LEADS}, most recent first) is ever returned; "
        "share it only with people who need it, and prefer count_leads or get_chat_activity for numbers." + _LINKS,
        "inputSchema": {
            "type": "object",
            "properties": {
                **_FILTER_PROPS,
                **_STATUS_PROP,
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LEADS, "default": DEFAULT_LEADS},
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
        "conversations), plus the same numbers in `total`. Use it for 'how is the chatbot doing on site X this "
        "week' questions. Busiest domains first, at most "
        f"{MAX_ACTIVITY_DOMAINS}. Counts only, no personal data. WhatsApp conversations always have a phone "
        "number, so they always count as leads_with_contact. Not stored, so not available: widget opens without "
        "a message, page views, the page a chat started on, and top questions. Each domain has `url`, an admin "
        "link to its account on the chatbot0 admin page (left out when none is available).",
        "inputSchema": {"type": "object", "properties": dict(_FILTER_PROPS), "additionalProperties": False},
        "handler": get_chat_activity,
        "min_role": "viewer",
    },
    "list_prompt_domains": {
        "description": _WHEN
        + "List the domain keys (websites) that have chatbot prompt configuration, with the number of prompts "
        "and when the newest changed. Use it to find the key for get_domain_prompts or the domain filters. "
        "Each domain has `url`, an admin link to its account on the chatbot0 admin page (left out when the key "
        "has no account).",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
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


def tool_list() -> list[dict[str, Any]]:
    return [
        {
            "name": name,
            "description": t["description"],
            "inputSchema": t["inputSchema"],
            "annotations": {"readOnlyHint": True},
        }
        for name, t in TOOLS.items()
    ]


def find_tool(name: str) -> Callable[[dict[str, Any]], dict[str, Any]] | None:
    tool = TOOLS.get(name)
    return tool["handler"] if tool else None


def min_role(name: str) -> str:
    """The Zer0 role a caller needs for a tool: viewer for numbers and configuration, editor for personal data
    (lead lists and transcripts). Unknown tools need admin (they are refused as unknown anyway)."""
    tool = TOOLS.get(name)
    return tool["min_role"] if tool else "admin"
