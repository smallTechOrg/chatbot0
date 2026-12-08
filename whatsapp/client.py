"""
The WhatsApp Cloud API (Graph API): webhook signatures, sending a text, and
checking a number's token. Every call takes the connection's own credentials:
each tenant brings their own Meta app.

Nothing here logs or returns an access token or app secret.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass

import requests

from core import config

GRAPH = "{base}/{version}/{path}"  # base: config.WHATSAPP_GRAPH_BASE_URL (tests point it at a fake Graph)

# The recipient has not written in the last 24 hours: only a template may be sent.
OUTSIDE_SERVICE_WINDOW = 131047
# Access token invalid or expired.
TOKEN_ERROR_CODES = {190}


@dataclass
class GraphResult:
    ok: bool
    data: dict | None = None
    error: str | None = None
    code: int | None = None

    @property
    def token_problem(self) -> bool:
        return self.code in TOKEN_ERROR_CODES or (self.error or "").startswith("HTTP 401")


def signature_is_valid(raw_body: bytes, header: str | None, app_secret: str) -> bool:
    """Check Meta's X-Hub-Signature-256 ("sha256=<hex>") against the raw body."""
    if not app_secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[len("sha256=") :])


def _call(method: str, path: str, token: str, **kwargs) -> GraphResult:
    url = GRAPH.format(base=config.WHATSAPP_GRAPH_BASE_URL, version=config.WHATSAPP_GRAPH_VERSION, path=path)
    try:
        resp = requests.request(
            method,
            url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=config.WHATSAPP_TIMEOUT,
            **kwargs,
        )
    except requests.RequestException as exc:
        return GraphResult(False, error=f"network error: {type(exc).__name__}")
    try:
        body = resp.json()
    except ValueError:
        body = {}
    if resp.status_code >= 400:
        err = body.get("error") or {}
        code = err.get("code")
        message = err.get("error_user_msg") or err.get("message") or resp.text[:200]
        suffix = f" (code {code})" if code else ""
        return GraphResult(False, data=body, error=f"HTTP {resp.status_code}: {message}{suffix}"[:500], code=code)
    return GraphResult(True, data=body)


def send_text(phone_number_id: str, token: str, to: str, body: str) -> GraphResult:
    """Send one text message from the business number to *to* (the user's wa_id)."""
    return _call(
        "POST",
        f"{phone_number_id}/messages",
        token,
        json={
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "text",
            "text": {"preview_url": False, "body": body},
        },
    )


CHECK_FIELDS = (
    "display_phone_number,verified_name,name_status,new_name_status,status,quality_rating,code_verification_status"
)


def check_number(phone_number_id: str, token: str) -> GraphResult:
    """
    Read the number's display number, verified name and display-name review status:
    proves the token works for it. Meta leaves out fields it has no value for.
    """
    return _call("GET", phone_number_id, token, params={"fields": CHECK_FIELDS})


TEMPLATE_FIELDS = "name,status,category,language,components"


def list_templates(waba_id: str, token: str) -> GraphResult:
    """The message templates of a WhatsApp Business Account (first 200)."""
    return _call("GET", f"{waba_id}/message_templates", token, params={"fields": TEMPLATE_FIELDS, "limit": 200})


def send_template(
    phone_number_id: str, token: str, to: str, name: str, language: str, components: list[dict]
) -> GraphResult:
    """Send an approved template. *components* carry the header and body parameters."""
    template: dict = {"name": name, "language": {"code": language}}
    if components:
        template["components"] = components
    return _call(
        "POST",
        f"{phone_number_id}/messages",
        token,
        json={
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "template",
            "template": template,
        },
    )


def discover_waba(phone_number_id: str, token: str) -> str | None:
    """
    Find the WhatsApp Business Account that owns *phone_number_id*, from the token alone.

    GET /debug_token?input_token=<token> lists, under granular_scopes, the ids of the accounts the token may use for
    the whatsapp_business_management permission. When there are several candidates, the one whose phone numbers
    include this number is chosen. None when Meta does not say (a token without that permission, or a system-user
    token with full asset control, which carries no target_ids): the user then enters the id by hand.
    """
    result = _call("GET", "debug_token", token, params={"input_token": token})
    if not result.ok:
        return None
    scopes = ((result.data or {}).get("data") or {}).get("granular_scopes") or []
    candidates: list[str] = []
    for scope in scopes:
        if scope.get("scope") == "whatsapp_business_management":
            candidates += [str(t) for t in scope.get("target_ids") or []]
    if len(candidates) == 1:
        return candidates[0]
    for waba_id in candidates[:5]:
        owned = _call("GET", f"{waba_id}/phone_numbers", token, params={"fields": "id", "limit": 100})
        if owned.ok and any(str(p.get("id")) == phone_number_id for p in (owned.data or {}).get("data") or []):
            return waba_id
    return None
