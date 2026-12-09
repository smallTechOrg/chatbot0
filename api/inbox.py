"""The inbox JSON API: /api/inbox (chat list, thread, incremental changes, take over, hand back, send a text)."""

from flask import Blueprint, jsonify, request

from api.guard import guarded
from auth.session import current_user, login_required
from inbox import service

inbox_bp = Blueprint("inbox", __name__, url_prefix="/api/inbox")


def _body() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


@inbox_bp.get("/conversations")
@guarded
@login_required
def list_conversations():
    return jsonify(service.list_conversations(current_user(), request.args))


@inbox_bp.get("/conversations/changes")
@guarded
@login_required
def conversation_changes():
    return jsonify(service.conversation_changes(current_user(), request.args))


@inbox_bp.get("/conversations/<int:conversation_id>")
@guarded
@login_required
def open_conversation(conversation_id: int):
    return jsonify(service.open_conversation(current_user(), conversation_id))


@inbox_bp.get("/conversations/<int:conversation_id>/messages")
@guarded
@login_required
def older_messages(conversation_id: int):
    try:
        before = int(request.args.get("before", ""))
    except ValueError:
        raise service.InboxError("before (a message id) is required.", 400) from None
    try:
        limit = int(request.args.get("limit", service.THREAD_DEFAULT))
    except ValueError:
        raise service.InboxError("Invalid limit.", 400) from None
    return jsonify(service.older_messages(current_user(), conversation_id, before, limit))


@inbox_bp.get("/conversations/<int:conversation_id>/changes")
@guarded
@login_required
def thread_changes(conversation_id: int):
    return jsonify(service.thread_changes(current_user(), conversation_id, request.args.get("since")))


@inbox_bp.post("/conversations/<int:conversation_id>/takeover")
@guarded
@login_required
def take_over(conversation_id: int):
    reason = _body().get("reason", "button")
    return jsonify(service.take_over(current_user(), conversation_id, reason if isinstance(reason, str) else ""))


@inbox_bp.post("/conversations/<int:conversation_id>/handback")
@guarded
@login_required
def hand_back(conversation_id: int):
    return jsonify(service.hand_back(current_user(), conversation_id))


@inbox_bp.post("/conversations/<int:conversation_id>/messages")
@guarded
@login_required
def send_message(conversation_id: int):
    return jsonify(service.send_text(current_user(), conversation_id, _body().get("text"))), 201


@inbox_bp.post("/conversations/<int:conversation_id>/template")
@guarded
@login_required
def send_template(conversation_id: int):
    return jsonify(service.send_template(current_user(), conversation_id, _body())), 201


@inbox_bp.post("/conversations")
@guarded
@login_required
def start_chat():
    payload, created = service.start_chat(current_user(), _body())
    return jsonify(payload), 201 if created else 200


@inbox_bp.get("/filters")
@guarded
@login_required
def filters():
    return jsonify(service.filters(current_user()))
