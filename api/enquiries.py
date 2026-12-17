"""
Enquiries for the Overview page, for signed-in users:
GET /api/overview/enquiries, GET /api/overview/stats, PATCH /api/enquiries/<session_id>,
POST /api/enquiries/bulk, GET /api/enquiries/<session_id>/events.
"""

from flask import Blueprint, jsonify, request

from api.guard import guarded
from auth.session import current_user, login_required
from core import db_pool
from enquiries import service

enquiries_bp = Blueprint("enquiries", __name__, url_prefix="/api")

# One pooled connection per request (the sign-in check included): the database is a small shared instance.
_one_connection = db_pool.connection_scope


def _body() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


@enquiries_bp.get("/overview/enquiries")
@_one_connection()
@guarded
@login_required
def list_enquiries():
    return jsonify(service.list_enquiries(current_user(), request.args))


@enquiries_bp.get("/overview/stats")
@_one_connection()
@guarded
@login_required
def overview_stats():
    return jsonify(service.stats(current_user(), request.args))


@enquiries_bp.post("/enquiries/bulk")
@_one_connection()
@guarded
@login_required
def bulk():
    return jsonify(service.bulk(current_user(), _body()))


@enquiries_bp.patch("/enquiries/<session_id>")
@_one_connection()
@guarded
@login_required
def patch_enquiry(session_id: str):
    return jsonify(service.patch(current_user(), session_id, _body()))


@enquiries_bp.get("/enquiries/<session_id>/events")
@_one_connection()
@guarded
@login_required
def enquiry_events(session_id: str):
    return jsonify(service.events(current_user(), session_id))
