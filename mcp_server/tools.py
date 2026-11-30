"""The MCP tools: read-only, bounded, no LLM calls. Each handler takes the arguments dict, returns a JSON-able dict."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

from chat.prompt_store import prompt_domains, prompts_of_domain
from leads import repository

MAX_LEADS = 50
DEFAULT_LEADS = 20
SUMMARY_CHARS = 600
DEFAULT_PROMPT_CHARS = 20000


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


def list_recent_leads(args: dict[str, Any]) -> dict[str, Any]:
    domain, since, until = _filters(args)
    limit = _int(args, "limit", DEFAULT_LEADS, 1, MAX_LEADS)
    rows = repository.recent_leads(domain, since, until, limit)
    leads = []
    for row in rows:
        summary = row["summary"]
        leads.append(
            {
                **row,
                "summary": summary if len(summary) <= SUMMARY_CHARS else summary[:SUMMARY_CHARS] + "...",
                "time": row["time"].isoformat() if row["time"] else None,
            }
        )
    return {"count": len(leads), "limit": limit, "newest_first": True, "leads": leads}


def count_leads(args: dict[str, Any]) -> dict[str, Any]:
    domain, since, until = _filters(args)
    return repository.lead_counts(domain, since, until)


def list_prompt_domains(args: dict[str, Any]) -> dict[str, Any]:
    rows = prompt_domains()
    for row in rows:
        row["last_updated"] = row["last_updated"].isoformat() if row["last_updated"] else None
    return {"domains": rows}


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
    return {"domain": domain, "prompts": prompts, "truncated": truncated}


_FILTER_PROPS = {
    "domain": {"type": "string", "description": "Domain key of the website (see list_prompt_domains), e.g. COMMON."},
    "since": {"type": "string", "description": "Only leads created on or after this date (YYYY-MM-DD, UTC)."},
    "until": {"type": "string", "description": "Only leads created on or before this date (YYYY-MM-DD, UTC)."},
}

_WHEN = (
    "chatbot0 is the website chat agent (the sales chatbot visitors talk to on a company website): "
    "use it for questions about website leads and chat activity or how a site's chatbot is configured. "
    "Not for company docs or knowledge-base questions (use the documentation agent). "
)

TOOLS: dict[str, dict[str, Any]] = {
    "list_recent_leads": {
        "description": _WHEN
        + "List the most recent website-chat leads, newest first, optionally for one domain and a date range. "
        "Each lead has name, email, phone, country, status, a conversation summary, domain, channel and time. "
        f"Leads are personal data: only a bounded list (max {MAX_LEADS}) is ever returned; share it only with "
        "people who need it, and prefer count_leads for numbers.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **_FILTER_PROPS,
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LEADS, "default": DEFAULT_LEADS},
            },
            "additionalProperties": False,
        },
        "handler": list_recent_leads,
    },
    "count_leads": {
        "description": _WHEN
        + "Count website-chat leads (conversations where the visitor wrote a message): the total plus breakdowns "
        "by domain, by status and by day (newest 31 days), optionally for one domain and a date range. "
        "Contains no personal data.",
        "inputSchema": {"type": "object", "properties": dict(_FILTER_PROPS), "additionalProperties": False},
        "handler": count_leads,
    },
    "list_prompt_domains": {
        "description": _WHEN
        + "List the domain keys (websites) that have chatbot prompt configuration, with the number of prompts "
        "and when the newest changed. Use it to find the key for get_domain_prompts or the domain filters.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "handler": list_prompt_domains,
    },
    "get_domain_prompts": {
        "description": _WHEN
        + "Read the chatbot's prompts for one domain (agent type, prompt type and text: the persona, company "
        "facts, intro message, ...). Read-only; use it to explain or review how a site's chatbot is set up.",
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
