"""Chat endpoints: POST /chat, GET /history, and the leads endpoints the dashboard uses (/chat-info)."""

import logging
import time
from http import HTTPStatus

from flask import Blueprint, jsonify, request
from werkzeug.exceptions import HTTPException

from api.models import APIResponse
from api.validators import chat_api_validate, validate_contact_data, validate_history_data, validate_update_data
from chat.engine import get_bot_response
from chat.history import get_history
from chat.outage import BUSY_REPLY, LLMUnavailable
from inbox import handoff
from inbox import web as inbox_web
from leads.repository import get_all_chat_info, update_chat_info, update_contact_info
from tenancy import service as tenancy

logger = logging.getLogger(__name__)

chat_bp = Blueprint("chat", __name__)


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

        started = time.monotonic()
        blocked = tenancy.block_reply(domain, session_id)
        if blocked is not None:
            # The trial or the plan's monthly cap is used up: a normal reply, and no LLM call.
            inbox_web.record_exchange(session_id, domain, input.strip(), blocked, started)
            return APIResponse(None, {"response": blocked}).response(HTTPStatus.OK)

        text = input.strip()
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
        conversation_id = inbox_web.record_exchange(session_id, domain, text, bot_response, started)
        if wants_person:
            inbox_web.flag_person_request(conversation_id, text)
        body = {"response": bot_response, "degraded": True} if degraded else {"response": bot_response}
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
        return jsonify(history_data), status
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Error in history endpoint: {e}")
        return APIResponse().response(HTTPStatus.INTERNAL_SERVER_ERROR)
