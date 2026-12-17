"""The inbox JSON API: /api/inbox (chat list, thread, incremental changes, take over, hand back, send a text)."""

from flask import Blueprint, Response, jsonify, request
from werkzeug.exceptions import RequestEntityTooLarge

from api.guard import guarded
from auth.session import current_user, login_required
from core import config, db_pool
from inbox import service

inbox_bp = Blueprint("inbox", __name__, url_prefix="/api/inbox")

# The JSON endpoints run on one pooled connection each (the sign-in check included) instead of taking and checking
# one per query: the database is a small shared instance, so every round trip counts. A Graph call in between hands
# the connection back first (whatsapp.client). Not the media endpoints: they stream to and from storage.
_one_connection = db_pool.connection_scope


def _body() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


@inbox_bp.get("/conversations")
@_one_connection()
@guarded
@login_required
def list_conversations():
    return jsonify(service.list_conversations(current_user(), request.args))


@inbox_bp.get("/attention")
@_one_connection()
@guarded
@login_required
def attention():
    return jsonify(service.attention_count(current_user()))


@inbox_bp.get("/conversations/changes")
@_one_connection()
@guarded
@login_required
def conversation_changes():
    return jsonify(service.conversation_changes(current_user(), request.args))


@inbox_bp.get("/conversations/<int:conversation_id>")
@_one_connection()
@guarded
@login_required
def open_conversation(conversation_id: int):
    return jsonify(service.open_conversation(current_user(), conversation_id))


@inbox_bp.get("/conversations/<int:conversation_id>/messages")
@_one_connection()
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
@_one_connection()
@guarded
@login_required
def thread_changes(conversation_id: int):
    return jsonify(service.thread_changes(current_user(), conversation_id, request.args.get("since")))


@inbox_bp.post("/conversations/<int:conversation_id>/takeover")
@_one_connection()
@guarded
@login_required
def take_over(conversation_id: int):
    reason = _body().get("reason", "button")
    return jsonify(service.take_over(current_user(), conversation_id, reason if isinstance(reason, str) else ""))


@inbox_bp.post("/conversations/<int:conversation_id>/handback")
@_one_connection()
@guarded
@login_required
def hand_back(conversation_id: int):
    return jsonify(service.hand_back(current_user(), conversation_id))


@inbox_bp.post("/conversations/bulk")
@_one_connection()
@guarded
@login_required
def organise_many():
    return jsonify(service.organise_many(current_user(), _body()))


@inbox_bp.post("/conversations/<int:conversation_id>/archive")
@_one_connection()
@guarded
@login_required
def archive(conversation_id: int):
    return jsonify(service.organise(current_user(), conversation_id, "archive"))


@inbox_bp.post("/conversations/<int:conversation_id>/unarchive")
@_one_connection()
@guarded
@login_required
def unarchive(conversation_id: int):
    return jsonify(service.organise(current_user(), conversation_id, "unarchive"))


@inbox_bp.post("/conversations/<int:conversation_id>/delete")
@_one_connection()
@guarded
@login_required
def delete(conversation_id: int):
    return jsonify(service.organise(current_user(), conversation_id, "delete"))


@inbox_bp.post("/conversations/<int:conversation_id>/messages")
@_one_connection()
@guarded
@login_required
def send_message(conversation_id: int):
    return jsonify(service.send_text(current_user(), conversation_id, _body().get("text"))), 201


@inbox_bp.post("/conversations/<int:conversation_id>/template")
@_one_connection()
@guarded
@login_required
def send_template(conversation_id: int):
    return jsonify(service.send_template(current_user(), conversation_id, _body())), 201


# The multipart envelope around the file (boundaries, the caption field): the file itself is limited exactly later.
_UPLOAD_OVERHEAD = 256 * 1024


@inbox_bp.post("/conversations/<int:conversation_id>/media")
@guarded
@login_required
def send_media(conversation_id: int):
    # Per request: the body is refused as soon as it is known to be too big, before any of it is parsed or kept.
    request.max_content_length = config.MEDIA_UPLOAD_MAX_BYTES + _UPLOAD_OVERHEAD
    too_big = service.InboxError(
        f"That file is too large. The limit is {config.MEDIA_UPLOAD_MAX_BYTES // (1024 * 1024)} MB.", 413
    )
    if (request.content_length or 0) > request.max_content_length:
        raise too_big
    try:
        upload = request.files.get("file")
        caption = request.form.get("caption")
    except RequestEntityTooLarge:
        raise too_big from None
    if upload is None:
        raise service.InboxError("Choose a file to send.", 400)
    try:
        return jsonify(
            service.send_media(current_user(), conversation_id, upload.filename, upload.stream, caption)
        ), 201
    finally:
        upload.close()


@inbox_bp.get("/media/<int:message_id>")
@guarded
@login_required
def get_media(message_id: int):
    served = service.serve_media(current_user(), message_id, request.headers.get("Range"))
    return Response(served.chunks, status=served.status, headers=served.headers, direct_passthrough=True)


@inbox_bp.post("/conversations")
@_one_connection()
@guarded
@login_required
def start_chat():
    payload, created = service.start_chat(current_user(), _body())
    return jsonify(payload), 201 if created else 200


@inbox_bp.get("/filters")
@_one_connection()
@guarded
@login_required
def filters():
    return jsonify(service.filters(current_user()))
