"""
Outreach: send an approved WhatsApp message template to someone who has not written first.

`send_template` is the one entry point. The manual test send in the dashboard calls it today; business rules or
the AI agent can call it later. It sends the template, records the message in `whatsapp_outbound` (Meta's delivery
statuses update that row from the webhook), makes the lead row and adds the rendered text to the chat history so the
bot has the context when the person replies (the inbound flow takes over from there).

Templates are read from Meta (never stored) and cached in memory for a minute.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any

from langchain_core.messages import AIMessage

from chat import handover
from chat.history import get_session_history
from core.errors import ServiceError
from inbox import repository as inbox_repo
from whatsapp import client, repository
from whatsapp.service import REQUEST_TYPE, session_id_for

logger = logging.getLogger(__name__)

CACHE_SECONDS = 60
MAX_PARAM_LENGTH = 1024
RECIPIENT_DIGITS = re.compile(r"^\d{7,15}$")
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PLACEHOLDER = re.compile(r"\{\{\s*([^{}\s]+)\s*\}\}")

_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_cache_lock = threading.Lock()


class OutreachError(ServiceError):
    """A send that cannot go ahead; `status` is the HTTP status the API answers with."""


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def _placeholders(text: str) -> list[str]:
    seen: list[str] = []
    for name in _PLACEHOLDER.findall(text or ""):
        if name not in seen:
            seen.append(name)
    return seen


def _numbered(names: list[str]) -> bool:
    """True when the placeholders are exactly {{1}} .. {{n}}."""
    return sorted(names, key=lambda n: int(n) if n.isdigit() else 0) == [str(i) for i in range(1, len(names) + 1)]


def normalize_template(raw: dict[str, Any]) -> dict[str, Any]:
    """One Meta template as the UI and the sender use it, with the reason it cannot be sent (if any)."""
    header, body, footer = "", "", ""
    problem = None
    for comp in raw.get("components") or []:
        kind = (comp.get("type") or "").upper()
        if kind == "HEADER":
            if (comp.get("format") or "TEXT").upper() == "TEXT":
                header = comp.get("text") or ""
            else:
                problem = "Its header is an image, video or document, which is not supported yet."
        elif kind == "BODY":
            body = comp.get("text") or ""
        elif kind == "FOOTER":
            footer = comp.get("text") or ""
        elif kind == "BUTTONS":
            for button in comp.get("buttons") or []:
                if "{{" in (button.get("url") or ""):
                    problem = problem or "It has a button with a variable link, which is not supported yet."
    header_names, body_names = _placeholders(header), _placeholders(body)
    every = header_names + body_names
    named = any(not n.isdigit() for n in every)
    if named:
        # Meta's named format: every placeholder is a name, none is a position.
        if any(n.isdigit() for n in every) or not all(_NAME.match(n) for n in every):
            problem = problem or "It mixes numbered and named placeholders, which is not supported."
    elif not (_numbered(header_names) and _numbered(body_names)):
        problem = problem or "Its numbered placeholders are not in order ({{1}}, {{2}}, ...), which is not supported."
    status = raw.get("status") or "UNKNOWN"
    return {
        "name": raw.get("name") or "",
        "language": raw.get("language") or "",
        "status": status,
        "category": raw.get("category") or "",
        "header": header,
        "body": body,
        "footer": footer,
        "named": named,
        "header_names": header_names,
        "body_names": body_names,
        "header_params": len(header_names),
        "body_params": len(body_names),
        "sendable": status == "APPROVED" and problem is None,
        "problem": problem,
    }


def list_templates(connection: dict[str, Any], force: bool = False) -> list[dict[str, Any]]:
    """The connection's templates from Meta (cached for CACHE_SECONDS). Raises OutreachError."""
    waba_id = connection.get("waba_id")
    if not waba_id:
        raise OutreachError("This number has no WhatsApp Business Account ID yet. Enter it on the connection.", 409)
    key = f"{connection['id']}:{waba_id}"
    with _cache_lock:
        hit = _cache.get(key)
        if hit and not force and time.monotonic() - hit[0] < CACHE_SECONDS:
            return hit[1]
    token = connection["access_token"]
    result = client.list_templates(waba_id, token)
    if not result.ok:
        message = (result.error or "unknown error").replace(token, "[token]")
        logger.warning(f"[WHATSAPP] connection {connection['id']} template list failed: code={result.code} {message}")
        raise OutreachError(f"Meta did not return the templates: {message}", 502)
    templates = [normalize_template(t) for t in (result.data or {}).get("data") or []]
    templates.sort(key=lambda t: (not t["sendable"], t["name"], t["language"]))
    with _cache_lock:
        _cache[key] = (time.monotonic(), templates)
    return templates


def render(template: dict[str, Any], header_params: list[str], body_params: list[str]) -> str:
    """The text the person sees: header, body (placeholders filled in) and footer."""

    def fill(text: str, params: list[str], names: list[str]) -> str:
        def one(match: re.Match) -> str:
            key = match.group(1)
            index = int(key) - 1 if key.isdigit() else names.index(key) if key in names else -1
            return params[index] if 0 <= index < len(params) else match.group(0)

        return _PLACEHOLDER.sub(one, text)

    parts = [
        fill(template["header"], header_params, template.get("header_names") or []),
        fill(template["body"], body_params, template.get("body_names") or []),
        template["footer"],
    ]
    return "\n\n".join(p for p in parts if p)


def _clean_params(values: Any, expected: int, what: str) -> list[str]:
    values = [] if values is None else values
    if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
        raise OutreachError(f"The {what} values must be a list of text.", 400)
    values = [v.strip() for v in values]
    if len(values) != expected:
        raise OutreachError(f"This template needs {expected} {what} value(s); {len(values)} given.", 400)
    for value in values:
        if not value:
            raise OutreachError(f"Every {what} value must be filled in.", 400)
        if len(value) > MAX_PARAM_LENGTH or re.search(r"[\n\r\t]| {4}", value):
            raise OutreachError(
                f"A {what} value cannot contain line breaks, tabs or four spaces in a row, "
                f"or be longer than {MAX_PARAM_LENGTH} characters.",
                400,
            )
    return values


def _component(kind: str, values: list[str], names: list[str], named: bool) -> dict[str, Any]:
    """One Graph template component. A named template (parameter_format NAMED) carries each parameter's name."""
    parameters: list[dict[str, Any]] = []
    for value, name in zip(values, names, strict=True):
        if named:
            parameters.append({"type": "text", "parameter_name": name, "text": value})
        else:
            parameters.append({"type": "text", "text": value})
    return {"type": kind, "parameters": parameters}


def _record_in_inbox(
    connection: dict[str, Any],
    to: str,
    sender: dict[str, Any] | None,
    conversation_id: int | None,
    text: str,
    template_name: str,
    language: str,
    ok: bool,
    wa_message_id: str | None,
    error: str | None,
    error_code: int | None,
) -> tuple[int | None, int | None]:
    """Record the send in the inbox thread. Never raises: the template is already with Meta (or refused)."""
    try:
        if conversation_id is None:
            conversation, _ = inbox_repo.get_or_create_conversation(
                connection, to, "human" if sender else "bot", sender
            )
            conversation_id = conversation["id"]
        message_id = inbox_repo.record_template(
            conversation_id, sender, text, template_name, language, ok, wa_message_id, error, error_code
        )
        return message_id, conversation_id
    except Exception:
        logger.exception(f"[WHATSAPP] connection {connection['id']}: template send done but the inbox write failed")
        return None, conversation_id


def _meta_wa_id(data: Any) -> str | None:
    """The WhatsApp ID Meta resolved the recipient to (`contacts[0].wa_id`), or None when it is missing or odd."""
    contacts = data.get("contacts") if isinstance(data, dict) else None
    first = contacts[0] if isinstance(contacts, list) and contacts else None
    wa_id = first.get("wa_id") if isinstance(first, dict) else None
    return wa_id if isinstance(wa_id, str) and RECIPIENT_DIGITS.match(wa_id) else None


def _rekey(connection: dict[str, Any], conversation_id: int, wa_id: str) -> int:
    """Move the chat to Meta's wa_id (see inbox_repo.rekey_conversation). Never raises: the template is sent."""
    try:
        return inbox_repo.rekey_conversation(conversation_id, wa_id)
    except Exception:
        logger.exception(f"[WHATSAPP] connection {connection['id']}: could not move the chat to Meta's wa_id")
        return conversation_id


def normalize_recipient(to_wa_id: str) -> str:
    """The recipient as digits with country code; OutreachError (400) when it is not 7-15 digits."""
    to = (to_wa_id or "").strip().replace(" ", "").replace("-", "").lstrip("+")
    if not RECIPIENT_DIGITS.match(to):
        raise OutreachError("Enter the recipient with country code, digits only, e.g. 919876543210.", 400)
    return to


def _checked_request(
    connection: dict[str, Any],
    to_wa_id: str,
    template_name: str,
    language: str,
    body_params: list[str] | None,
    header_params: list[str] | None,
) -> tuple[str, dict[str, Any], list[str], list[str]]:
    """Everything that can be refused before Meta is called. Returns (to, template, body values, header values)."""
    to = normalize_recipient(to_wa_id)
    template = next(
        (t for t in list_templates(connection) if t["name"] == template_name and t["language"] == language), None
    )
    if template is None:
        raise OutreachError(f"No template {template_name!r} in language {language!r} on this account.", 404)
    if template["status"] != "APPROVED":
        raise OutreachError(f"Template {template_name!r} is {template['status']}, not APPROVED.", 400)
    if not template["sendable"]:
        raise OutreachError(f"Template {template_name!r} cannot be sent from here. {template['problem']}", 400)
    body_values = _clean_params(body_params, template["body_params"], "body")
    header_values = _clean_params(header_params, template["header_params"], "header")
    return to, template, body_values, header_values


def check_template_request(
    connection: dict[str, Any],
    to_wa_id: str,
    template_name: str,
    language: str,
    body_params: list[str] | None,
    header_params: list[str] | None = None,
) -> None:
    """Raise OutreachError when the send would be refused before Meta is called; sends and records nothing."""
    _checked_request(connection, to_wa_id, template_name, language, body_params, header_params)


def send_template(
    connection: dict[str, Any],
    to_wa_id: str,
    template_name: str,
    language: str,
    body_params: list[str],
    header_params: list[str] | None = None,
    sender: dict[str, Any] | None = None,
    conversation_id: int | None = None,
) -> dict[str, Any]:
    """
    Send an approved template from *connection* (with credentials) to *to_wa_id*.

    Raises OutreachError for a request that cannot be sent (bad number, unknown or unapproved template, wrong number
    of values). Returns {"ok": True, "id", "to", "wa_message_id", "status", "text", "message_id",
    "conversation_id"} once Meta accepted it, or {"ok": False, "error", "code", "id", "message_id",
    "conversation_id"} when Meta refused it (the refusal is recorded too). `id` is the whatsapp_outbound row;
    `message_id` / `conversation_id` are the inbox rows (None when the inbox write failed: logged, never raised).

    The send is recorded in the inbox thread: with `sender` (a users row) as a human message, without as `system`
    (the dashboard test panel). Sending never changes the chat's mode. When Meta's answer carries a `wa_id` that
    differs from the number given, that ID is the recipient from then on (`to`, the outbound row, the chat, its
    history): the customer's reply comes from it. The returned `conversation_id` may then be another chat.
    `conversation_id` names the chat; without it the chat of (connection, recipient) is found or created (human
    mode with a sender, bot mode without).
    """
    to, template, body_values, header_values = _checked_request(
        connection, to_wa_id, template_name, language, body_params, header_params
    )

    components = []
    if header_values:
        components.append(_component("header", header_values, template["header_names"], template["named"]))
    if body_values:
        components.append(_component("body", body_values, template["body_names"], template["named"]))
    text = render(template, header_values, body_values)
    token = connection["access_token"]
    result = client.send_template(connection["phone_number_id"], token, to, template_name, language, components)
    if not result.ok:
        error = (result.error or "send failed").replace(token, "[token]")
        logger.warning(f"[WHATSAPP] connection {connection['id']} template send failed: code={result.code} {error}")
        row_id = repository.record_outbound(
            connection["id"], to, "template", template_name, text, "failed", error=error, error_code=result.code
        )
        message_id, conv_id = _record_in_inbox(
            connection, to, sender, conversation_id, text, template_name, language, False, None, error, result.code
        )
        return {
            "ok": False,
            "id": row_id,
            "error": error,
            "code": result.code,
            "message_id": message_id,
            "conversation_id": conv_id,
        }

    messages = (result.data or {}).get("messages") or [{}]
    wa_message_id = messages[0].get("id")
    real = _meta_wa_id(result.data)
    if real and real != to:
        # Meta fixed the number (e.g. added the country code). Their reply will come from this ID, so use it.
        logger.info(f"[WHATSAPP] connection {connection['id']}: Meta's wa_id differs from the number typed; using it")
        to = real
        if conversation_id is not None:
            conversation_id = _rekey(connection, conversation_id, real)
    row_id = repository.record_outbound(
        connection["id"], to, "template", template_name, text, "accepted", wa_message_id=wa_message_id
    )
    message_id, conv_id = _record_in_inbox(
        connection, to, sender, conversation_id, text, template_name, language, True, wa_message_id, None, None
    )
    try:
        session_id = session_id_for(connection["phone_number_id"], to)
        repository.ensure_chat_info(session_id, connection["domain_key"], REQUEST_TYPE, f"+{to}", None)
        # Tagged, so the bot reads it as the business's words (not its own) and the backfill skips it.
        get_session_history(session_id).add_messages(
            [AIMessage(content=text, additional_kwargs=handover.tag("template", sender))]
        )
    except Exception:
        # The message is already on its way: report it as sent, and leave a trace of the missing context.
        logger.exception(f"[WHATSAPP] connection {connection['id']}: template sent but the lead or history failed")
    return {
        "ok": True,
        "id": row_id,
        "to": f"+{to}",
        "wa_message_id": wa_message_id,
        "status": "accepted",
        "text": text,
        "message_id": message_id,
        "conversation_id": conv_id,
    }
