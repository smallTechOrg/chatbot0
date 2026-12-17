"""Who may connect and manage WhatsApp numbers, and how: the rules behind /api/whatsapp/connections.

A tenant user reaches the connections on their own tenant's domains and, when the tenant is enabled, can add and change
them. An admin reaches all. Credentials are never returned.
"""

from __future__ import annotations

import logging
from typing import Any

from core.errors import ServiceError
from tenancy import repository as tenants
from whatsapp import outreach, repository
from whatsapp.client import TOKEN_ERROR_CODES, check_number, discover_waba, send_text
from whatsapp.input import PHONE_NUMBER_ID, RECIPIENT, SEND_HINTS, WABA_ID, clean, clean_id

logger = logging.getLogger(__name__)

DEFAULT_TEST_BODY = "Test message from chatbot0. Reply to chat with the bot."


def _log_graph_error(connection_id: str, action: str, result: Any, token: str) -> None:
    """Leave a trace of a Graph API failure: only ids, Meta's code and message, never credentials."""
    message = (result.error or "").replace(token, "[token]") if token else (result.error or "")
    logger.warning(f"[WHATSAPP] connection {connection_id} {action} failed: code={result.code} error={message}")


class WhatsAppError(ServiceError):
    """A WhatsApp request the API answers with `status` and a message that is safe to show."""


def _owned_keys(user: dict[str, Any]) -> set[str] | None:
    """The domain keys the user may use; None means all (admin)."""
    return None if user["is_admin"] else set(tenants.domain_keys(user["tenant_id"]))


def _require_active(user: dict[str, Any]) -> None:
    tenant = tenants.find_tenant(user["tenant_id"])
    if not user["is_admin"] and not (tenant and tenant["enabled"]):
        raise WhatsAppError("Your account is not active yet, so WhatsApp is read-only.", 403)


def list_connections(user: dict[str, Any]) -> list[dict[str, Any]]:
    keys = _owned_keys(user)
    return [c for c in repository.list_connections() if keys is None or c["domain_key"] in keys]


def get_connection(user: dict[str, Any], connection_id: str) -> dict[str, Any]:
    connection = repository.get_connection(connection_id)
    if connection is None:
        raise WhatsAppError("No such connection.", 404)
    keys = _owned_keys(user)
    if keys is not None and connection["domain_key"] not in keys:
        raise WhatsAppError("This connection belongs to another account.", 403)
    return connection


def domain_keys(user: dict[str, Any]) -> list[str]:
    return tenants.domain_keys(None if user["is_admin"] else user["tenant_id"])


def _find_waba(connection_id: str, phone_number_id: str, token: str) -> str | None:
    """The saved WhatsApp Business Account id; looked up from the token when none is saved yet. Never fails a check."""
    current = repository.get_connection(connection_id)
    if current and current.get("waba_id"):
        return current["waba_id"]
    try:
        found = discover_waba(phone_number_id, token)
    except Exception:
        logger.warning(f"[WHATSAPP] connection {connection_id} account id lookup failed")
        return None
    if found:
        repository.set_waba_id(connection_id, found)
    return found


def _check(connection_id: str, phone_number_id: str, token: str) -> dict[str, Any]:
    """Ask the Graph API whether the token works for this number and record the answer."""
    result = check_number(phone_number_id, token)
    if result.ok:
        data = result.data or {}
        name_status = data.get("name_status")
        number_status = data.get("status")
        repository.mark_checked(
            connection_id, data.get("display_phone_number"), data.get("verified_name"), name_status, number_status
        )
        waba_id = _find_waba(connection_id, phone_number_id, token)
        return {
            "ok": True,
            "waba_id": waba_id,
            "display_number": data.get("display_phone_number"),
            "verified_name": data.get("verified_name"),
            "name_status": name_status,
            "number_status": number_status,
        }
    _log_graph_error(connection_id, "check", result, token)
    repository.mark_error(connection_id, result.error or "check failed", needs_attention=True)
    return {"ok": False, "error": result.error}


def create(user: dict[str, Any], data: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Connect a number. Returns (connection, token check result)."""
    _require_active(user)
    raw_id = data.get("phone_number_id") if isinstance(data.get("phone_number_id"), str) else ""
    fields = {
        k: clean(data[k]) if isinstance(data.get(k), str) else "" for k in ("domain_key", "access_token", "app_secret")
    }
    fields["phone_number_id"] = clean_id(raw_id)
    if not PHONE_NUMBER_ID.match(fields["phone_number_id"]):
        raise WhatsAppError(
            "Phone number ID must be the long numeric ID from WhatsApp > API Setup (not the phone number). "
            f"Received {len(raw_id)} characters: {raw_id.encode('unicode_escape').decode()[:80]}",
            400,
        )
    if not all(fields.values()):
        raise WhatsAppError("Phone number ID, domain, access token and app secret are all required.", 400)
    keys = _owned_keys(user)
    if keys is not None and fields["domain_key"] not in keys:
        raise WhatsAppError("That website does not belong to your account.", 403)
    try:
        created = repository.create_connection(**fields)
    except repository.DomainNotFound:
        raise WhatsAppError(f"No domain with key {fields['domain_key']}.", 404) from None
    except repository.NumberAlreadyConnected:
        raise WhatsAppError("That number is already connected.", 409) from None
    return created, _check(created["id"], fields["phone_number_id"], fields["access_token"])


def update_credentials(user: dict[str, Any], connection_id: str, data: dict[str, Any]) -> dict[str, Any] | None:
    """Replace the token, app secret and/or domain. Returns the token check result when a token was given."""
    _require_active(user)
    get_connection(user, connection_id)
    token = clean(data["access_token"]) if isinstance(data.get("access_token"), str) else ""
    secret = clean(data["app_secret"]) if isinstance(data.get("app_secret"), str) else ""
    domain_key = clean(data["domain_key"]) if isinstance(data.get("domain_key"), str) else ""
    waba_id = clean_id(data["waba_id"]) if isinstance(data.get("waba_id"), str) else ""
    if not (token or secret or domain_key or waba_id):
        raise WhatsAppError("Nothing to change.", 400)
    if waba_id and not WABA_ID.match(waba_id):
        raise WhatsAppError("The WhatsApp Business Account ID is the long number from WhatsApp Manager.", 400)
    keys = _owned_keys(user)
    if domain_key and keys is not None and domain_key not in keys:
        raise WhatsAppError("That website does not belong to your account.", 403)
    try:
        repository.update_credentials(connection_id, token or None, secret or None, domain_key or None)
    except repository.DomainNotFound:
        raise WhatsAppError(f"No domain with key {domain_key}.", 404) from None
    if waba_id:
        repository.set_waba_id(connection_id, waba_id)
        outreach.clear_cache()
    if not token:
        return None
    full = repository.get_connection_with_credentials(connection_id)
    return _check(connection_id, full["phone_number_id"], full["access_token"])


def remove(user: dict[str, Any], connection_id: str) -> None:
    """Remove a number from this account: credentials deleted, webhooks ignored, its chats kept (read-only)."""
    _require_active(user)
    get_connection(user, connection_id)
    repository.remove_connection(connection_id)
    outreach.clear_cache()
    logger.info(f"[WHATSAPP] connection {connection_id} removed by user {user['id']}")


def check(user: dict[str, Any], connection_id: str) -> dict[str, Any]:
    _require_active(user)
    get_connection(user, connection_id)
    full = repository.get_connection_with_credentials(connection_id)
    return _check(connection_id, full["phone_number_id"], full["access_token"])


def send_test(user: dict[str, Any], connection_id: str, data: dict[str, Any]) -> dict[str, Any]:
    _require_active(user)
    get_connection(user, connection_id)
    full = repository.get_connection_with_credentials(connection_id)
    to = str(data.get("to") or "").replace(" ", "").replace("-", "")
    body = (data.get("body") or "").strip() if isinstance(data.get("body"), str) else ""
    if not RECIPIENT.match(to):
        raise WhatsAppError("Enter the recipient with country code, digits only, e.g. 919876543210.", 400)
    result = send_text(full["phone_number_id"], full["access_token"], to.lstrip("+"), body or DEFAULT_TEST_BODY)
    if result.ok:
        return {"ok": True, "to": f"+{to.lstrip('+')}"}
    _log_graph_error(connection_id, "test", result, full["access_token"])
    if result.token_problem:
        repository.mark_error(connection_id, result.error or "send failed", needs_attention=True)
    return {"ok": False, "error": result.error, "hint": SEND_HINTS.get(result.code, "")}


def _outreach_connection(user: dict[str, Any], connection_id: str) -> dict[str, Any]:
    """The connection with credentials, for a user who may send from it: an admin, or an enabled tenant's own."""
    _require_active(user)
    get_connection(user, connection_id)
    return repository.get_connection_with_credentials(connection_id)


def credentials_for_send(user: dict[str, Any], connection_id: str) -> dict[str, Any]:
    """The connection with credentials for a user who may send from it (the inbox's New chat)."""
    connection = _outreach_connection(user, connection_id)
    if connection is None:
        raise WhatsAppError("This WhatsApp number is no longer connected.", 409)
    return connection


def templates(user: dict[str, Any], connection_id: str) -> list[dict[str, Any]]:
    return outreach.list_templates(_outreach_connection(user, connection_id))


def send_template(user: dict[str, Any], connection_id: str, data: dict[str, Any]) -> dict[str, Any]:
    connection = _outreach_connection(user, connection_id)
    name, language = data.get("template"), data.get("language")
    if not (isinstance(name, str) and name and isinstance(language, str) and language):
        raise WhatsAppError("Choose a template.", 400)
    result = outreach.send_template(
        connection,
        str(data.get("to") or ""),
        name,
        language,
        data.get("body_params"),
        data.get("header_params"),
    )
    if not result["ok"]:
        if result.get("code") in TOKEN_ERROR_CODES:
            repository.mark_error(connection_id, result["error"], needs_attention=True)
        return {
            "ok": False,
            "error": result["error"],
            "hint": SEND_HINTS.get(result.get("code"), ""),
            "message_id": result.get("message_id"),
            "conversation_id": result.get("conversation_id"),
        }
    return result


def outbound(user: dict[str, Any], connection_id: str) -> list[dict[str, Any]]:
    _require_active(user)
    get_connection(user, connection_id)
    return repository.list_outbound(connection_id, 20)
