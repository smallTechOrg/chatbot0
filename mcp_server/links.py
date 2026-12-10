"""Absolute links into the chatbot0 dashboard for MCP results. None when no base URL is configured.

The base is CHATBOT0_PUBLIC_URL (this service's own public URL) or, without it, the scheme and host of
CHATBOT0_DASHBOARD_URL. Only scheme, host and port are used: an old dashboard URL carries a secret in its query string
(`?h=...`), which must never reach a tool result. The paths are the real frontend routes (frontend/src/app).
"""

from __future__ import annotations

from urllib.parse import quote, urlsplit

from core import config


def base_url() -> str | None:
    for raw in (config.CHATBOT0_PUBLIC_URL, config.CHATBOT0_DASHBOARD_URL):
        try:
            parts = urlsplit((raw or "").strip())
            port = parts.port
        except ValueError:
            continue
        if parts.scheme in ("http", "https") and parts.hostname:
            host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
            return f"{parts.scheme}://{host}" + (f":{port}" if port else "")
    return None


def lead_url(session_id: str) -> str | None:
    """The leads dashboard (/dashboard/), naming the lead. The page lists leads newest first; open the row there."""
    base = base_url()
    return f"{base}/dashboard/?lead={quote(session_id, safe='')}" if base else None


def domain_url(tenant_id: int | None) -> str | None:
    """The admin page's card of the account that owns the domain key (/admin/#tenant-<id>, admins only)."""
    base = base_url()
    return f"{base}/admin/#tenant-{tenant_id}" if base and tenant_id is not None else None
