"""
The WhatsApp Cloud API (Graph API): webhook signatures, sending a text, and
checking a number's token. Every call takes the connection's own credentials:
each tenant brings their own Meta app.

Nothing here logs or returns an access token or app secret.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import IO
from urllib.parse import urlsplit

import requests

from core import config, db_pool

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
        # A request inside db_pool.connection_scope gives its connection back while Meta answers.
        with db_pool.released():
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


# -- media (images, voice notes, videos, documents) -------------------------------------------------------------------

MEDIA_CHUNK = 1024 * 1024  # 1 MiB
# Hosts Meta serves media from. The access token is only ever sent to these (and to the configured Graph host).
_MEDIA_HOST_SUFFIXES = (".facebook.com", ".fbsbx.com", ".fbcdn.net", ".whatsapp.net")


def media_info(media_id: str, token: str) -> GraphResult:
    """Where a media id can be downloaded: `data` has url, mime_type, file_size, sha256, id."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", str(media_id)):
        return GraphResult(False, error="invalid media id")
    return _call("GET", str(media_id), token)


def _media_url_allowed(url: str) -> bool:
    """The download URL comes from Meta's answer; only a Meta host (or the configured Graph host) gets the token."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        graph = urlsplit(config.WHATSAPP_GRAPH_BASE_URL)
    except ValueError:
        return False
    if not host or parts.scheme not in ("http", "https"):
        return False
    if host == (graph.hostname or "").lower() and parts.scheme == graph.scheme:
        return True
    return parts.scheme == "https" and any(host.endswith(suffix) for suffix in _MEDIA_HOST_SUFFIXES)


def download_media(url: str, token: str) -> tuple[GraphResult, Iterator[bytes] | None]:
    """
    Start downloading a media file. Returns (result, chunks): chunks (1 MiB at a time) is None when the result is not
    ok. The file is never held whole in memory. A network failure while reading raises from the iterator; the
    iterator closes the connection when it ends or is closed.
    """
    if not _media_url_allowed(url):
        return GraphResult(False, error="download address is not a Meta address"), None
    try:
        resp = requests.get(
            url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=config.WHATSAPP_TIMEOUT,
            stream=True,
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        return GraphResult(False, error=f"network error: {type(exc).__name__}"), None
    if resp.status_code >= 300:  # redirects are not followed: the host check applies to the first address only
        resp.close()
        return GraphResult(False, error=f"HTTP {resp.status_code}: media download refused"), None

    def chunks() -> Iterator[bytes]:
        try:
            yield from resp.iter_content(chunk_size=MEDIA_CHUNK)
        finally:
            resp.close()

    return GraphResult(True, data={"content_type": resp.headers.get("Content-Type")}), chunks()


def upload_media(
    phone_number_id: str, token: str, filename: str, content_type: str, data: bytes | IO[bytes]
) -> GraphResult:
    """Upload a file to Meta (`data`: bytes or a file object). On success `data` has the new media `id`. Note: requests
    reads the file into memory to build the body (about two copies of at most 16 MiB)."""
    return _call(
        "POST",
        f"{phone_number_id}/media",
        token,
        data={"messaging_product": "whatsapp", "type": content_type},
        files={"file": (filename, data, content_type)},
    )


def send_media(
    phone_number_id: str,
    token: str,
    to: str,
    kind: str,
    media_id: str,
    caption: str | None = None,
    filename: str | None = None,
) -> GraphResult:
    """Send an uploaded file as `image`, `document`, `audio` or `video`. Captions: images, videos and documents."""
    media: dict = {"id": media_id}
    if caption and kind in ("image", "video", "document"):
        media["caption"] = caption
    if filename and kind == "document":
        media["filename"] = filename
    return _call(
        "POST",
        f"{phone_number_id}/messages",
        token,
        json={
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": kind,
            kind: media,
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
