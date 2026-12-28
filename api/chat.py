"""Chat endpoints: POST /chat, GET /history, and the leads endpoints the dashboard uses (/chat-info)."""

import logging
from http import HTTPStatus

from flask import Blueprint, jsonify, request
from werkzeug.exceptions import HTTPException

from api.models import APIResponse
from api.validators import (
    chat_api_validate,
    validate_contact_data,
    validate_history_data,
    validate_update_data,
    validate_updates_data,
)
from chat.engine import get_bot_response
from chat.history import first_name, get_history
from chat.outage import BUSY_REPLY, LLMUnavailable
from inbox import handoff
from inbox import repository as inbox_repository
from inbox import web as inbox_web
from leads.repository import get_all_chat_info, update_chat_info, update_contact_info
from tenancy import service as tenancy

logger = logging.getLogger(__name__)

chat_bp = Blueprint("chat", __name__)

#: The answer to a visitor message while a person has the chat (or took it over while the reply was drafted): no bot
#: reply. The widget shows a note and polls GET /chat/updates for the person's answer.
HUMAN_BODY = {"response": None, "human": True}


def _shown(text: str) -> dict:
    """The body for a reply that was already sent through the gate ("" means a person got there first)."""
    return {"response": text} if text else dict(HUMAN_BODY)


def _deliver(inbound, session_id: str, reply: str, not_in_memory: bool) -> dict:
    """
    The response body for *reply* after the bot gate. With a recorded message the gate decides: a takeover that
    landed while the reply was drafted suppresses it (and the draft the engine put in the bot's memory goes).
    `message_id` lets the widget skip the reply when its poll already got it. *not_in_memory*: the text is not in the
    bot's memory (the busy and the blocked lines), so there is nothing to remove.
    """
    if inbound is None:
        return {"response": reply}
    message_id = inbox_web.deliver(inbound, reply)
    if message_id is None:
        if not not_in_memory:
            inbox_web.discard_unshown_reply(session_id, reply)
        return dict(HUMAN_BODY)
    return {"response": reply, "message_id": message_id}


# POST /chat: the endpoint the widget calls. Validates the JSON body (input, session, origin),
# sends the message through the chat engine and returns the bot's reply as JSON.
@chat_bp.route("/chat", methods=["POST"])
def chat_api():
    # Validation uses the database. Keep it in the try block.
    try:
        chat_validation_response = chat_api_validate(request)
        if not chat_validation_response.is_valid:
            return APIResponse(chat_validation_response).response(HTTPStatus.BAD_REQUEST)

        # Get response from LLM
        data = request.get_json()
        input = data.get("input", "")
        session_id = data.get("session_id")
        request_type = chat_validation_response.data["request_type"]
        domain = chat_validation_response.data["domain"]

        text = input.strip()
        # Record the visitor's message first (one short transaction): it returns the chat's mode and version, which the
        # bot gate checks again before the reply is shown. None when recording failed: the visitor is still answered.
        inbound = inbox_web.record_visitor_message(session_id, domain, text)
        if inbound is not None and inbound.mode == "human":
            # A person has the chat: the bot says nothing. The message is in the inbox, the bot's memory and Slack.
            inbox_web.visitor_waits(inbound, text)
            return APIResponse(None, HUMAN_BODY).response(HTTPStatus.OK)
        if inbound is not None:
            closing = inbox_web.stopped_for_bot_loop(inbound, text)
            if closing is not None:
                return APIResponse(None, _shown(closing)).response(HTTPStatus.OK)

        blocked = tenancy.block_reply(domain, session_id)
        if blocked is not None:
            # The trial or the plan's monthly cap is used up: a normal reply, and no LLM call.
            return APIResponse(None, _deliver(inbound, session_id, blocked, not_in_memory=True)).response(HTTPStatus.OK)

        # Does the visitor ask for a person? Asked beside the reply (the same rules as WhatsApp): the bot stays in
        # control and tells them a team member was asked to join. A chat that already asked gets a note instead.
        pending = inbox_web.person_request_pending(session_id)
        check = inbox_web.PersonCheck(session_id, text)
        degraded = False
        try:
            extra = {"note": handoff.PERSON_PENDING_NOTE} if pending else {}
            bot_response = get_bot_response(text, session_id, request_type, domain, **extra)
        except LLMUnavailable:
            # Logged and alerted by the engine. The widget shows this as a normal reply; "degraded" lets
            # a client tell it apart.
            bot_response, degraded = BUSY_REPLY, True
        wants_person = check.wants_person()
        if wants_person and not pending:
            bot_response = inbox_web.person_requested_reply(session_id, request_type, domain, text, not degraded)
            degraded = False
        # After the answer, so no connection is held while the model works. Never raises.
        body = _deliver(inbound, session_id, bot_response, not_in_memory=degraded)
        if body.get("human"):
            return APIResponse(None, body).response(HTTPStatus.OK)  # a person took over meanwhile: no bot reply
        if wants_person and inbound is not None:
            inbox_web.flag_person_request(inbound.conversation_id, text)
        if degraded:
            body["degraded"] = True
        return APIResponse(None, body).response(HTTPStatus.OK)
    except HTTPException:
        # A bad request already has the correct status code. Do not change it.
        raise
    except Exception as e:
        logger.exception(f"Error during LLM call: {e}")
        return APIResponse().response(HTTPStatus.INTERNAL_SERVER_ERROR)


@chat_bp.route("/chat-info", methods=["PATCH"])
def patch_updates():
    try:
        chat_info_validation_response = validate_update_data(request)
        if not chat_info_validation_response.is_valid:
            return APIResponse(chat_info_validation_response).response(HTTPStatus.BAD_REQUEST)
        data = request.get_json()
        session_id = data.get("session_id")
        status = data.get("status")
        remarks = data.get("remarks")
        is_active = data.get("is_active")
        update_chat_info(session_id, status, remarks, is_active)
        return APIResponse(None, {"message": "chat-info updated"}).response(HTTPStatus.OK)
    except HTTPException:
        raise
    except Exception:
        logger.exception("Unhandled error")
        return APIResponse().response(HTTPStatus.INTERNAL_SERVER_ERROR)


@chat_bp.route("/chat-info/contact", methods=["PATCH"])
def patch_contact_info():
    try:
        contact_validation_response = validate_contact_data(request)
        if not contact_validation_response.is_valid:
            return APIResponse(contact_validation_response).response(HTTPStatus.BAD_REQUEST)
        data = request.get_json()
        session_id = data.get("session_id")
        name = data.get("name")
        email = data.get("email")
        mobile = data.get("mobile")
        country = data.get("country")
        update_contact_info(session_id, name, email, mobile, country)
        return APIResponse(None, {"message": "contact info updated"}).response(HTTPStatus.OK)
    except HTTPException:
        raise
    except Exception:
        logger.exception("Unhandled error")
        return APIResponse().response(HTTPStatus.INTERNAL_SERVER_ERROR)


@chat_bp.route("/chat-info", methods=["GET"])
def get_chat_info():
    try:
        leads_data, _status = get_all_chat_info()
        return APIResponse(None, {"leads": leads_data}).response(HTTPStatus.OK)
    except Exception as e:
        logger.exception(f"Error in get_leads endpoint: {e}")
        return APIResponse().response(HTTPStatus.INTERNAL_SERVER_ERROR)


# History API to load previous messages while loading the page
@chat_bp.route("/history", methods=["GET"])
def history_endpoint():
    # validate_history_data uses the database. Keep it in the try block.
    try:
        history_validation_response = validate_history_data(request)
        if not history_validation_response.is_valid:
            return APIResponse(history_validation_response).response(HTTPStatus.BAD_REQUEST)
        session_id = request.args.get("session_id")
        history_data, status = get_history(session_id, history_validation_response.data["domain"])
        # Where the widget's polling for a person's replies starts (GET /chat/updates?after=).
        history_data["last_id"] = inbox_repository.web_last_out_id(session_id)
        return jsonify(history_data), status
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Error in history endpoint: {e}")
        return APIResponse().response(HTTPStatus.INTERNAL_SERVER_ERROR)


# GET /chat/updates: what the widget polls every few seconds while it is open: a person's replies and the bot's
# replies after a hand back, plus who has the chat. One short read; the session id and the site's origin are the key.
@chat_bp.route("/chat/updates", methods=["GET"])
def updates_endpoint():
    try:
        validation = validate_updates_data(request)
        if not validation.is_valid:
            return APIResponse(validation).response(HTTPStatus.BAD_REQUEST)
        found = inbox_repository.web_updates(
            request.args["session_id"], validation.data["domain"], validation.data["after"]
        )
        if found is None:
            # No conversation for this session on this site (yet): nothing to poll for until the visitor writes.
            return jsonify(
                {"active": False, "mode": "bot", "agent": None, "messages": [], "last_id": validation.data["after"]}
            )
        messages = [
            {
                "id": m["id"],
                "sender": "team" if m["sender"] == "human" else "bot",
                "name": first_name(m["sender_name"]) if m["sender"] == "human" else None,
                "content": m["body"],
                "created_at": m["created_at"].isoformat(),
            }
            for m in found["messages"]
        ]
        last_id = messages[-1]["id"] if messages else validation.data["after"]
        return jsonify(
            {
                "active": True,
                "mode": found["mode"],
                "agent": first_name(found["agent"]) if found["mode"] == "human" else None,
                "messages": messages,
                "more": found["full"],
                "last_id": last_id,
            }
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Error in chat updates endpoint: {e}")
        return APIResponse().response(HTTPStatus.INTERNAL_SERVER_ERROR)
