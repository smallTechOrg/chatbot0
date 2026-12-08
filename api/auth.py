"""Auth endpoints under /api/auth: status, logout, me.

Signing in happens only through Zer0 (api/zer0_login.py); there is no password login.
"""

import functools
import logging
from typing import Any

from flask import Blueprint, current_app, jsonify, request

from api.guard import guarded
from auth import service, zer0
from auth.session import csrf_token, current_user, end_session, login_required
from tenancy import plans
from tenancy import repository as tenants

logger = logging.getLogger(__name__)

auth_bp = Blueprint("auth", __name__, url_prefix="/api/auth")


def _body() -> dict[str, Any]:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _sessions_available() -> bool:
    """Sessions are signed with a key derived from CHATBOT0_SECRET_KEY; without it nobody can sign in."""
    return bool(current_app.secret_key)


def _handle(view):
    """Sessions must be available (else 503), then the shared error boundary."""
    inner = guarded(view)

    @functools.wraps(view)
    def wrapper(*args: Any, **kwargs: Any):
        if not _sessions_available():
            return jsonify({"success": False, "error": "Accounts are not enabled on this server."}), 503
        return inner(*args, **kwargs)

    return wrapper


@auth_bp.get("/status")
@_handle
def status():
    zer0_on = zer0.web_sign_in_enabled()
    return jsonify({"zer0_login": zer0_on, "zer0_login_url": "/auth/zer0/login" if zer0_on else None})


@auth_bp.post("/logout")
@_handle
@login_required
def logout():
    user = current_user()
    if _body().get("everywhere") and user:
        service.sign_out_everywhere(user["id"])
    end_session()
    return jsonify({"success": True})


@auth_bp.get("/me")
@_handle
@login_required
def me():
    user = current_user()
    tenant = tenants.find_tenant(user["tenant_id"])
    return jsonify(
        {
            "user": service.public_user(user),
            "tenant": {
                "id": tenant["id"],
                "name": tenant["name"],
                "enabled": tenant["enabled"],
                "trial_conversation_limit": tenant["trial_conversation_limit"],
                "trial_conversations_used": tenants.count_conversations(tenant["id"]),
                "plan": tenant["plan"],
                "plan_name": plans.PLAN_NAMES.get(tenant["plan"], tenant["plan"]),
                "monthly_limit": plans.monthly_limit(tenant["plan"]),
                "monthly_conversations_used": tenants.count_month_conversations(tenant["id"], plans.month_start()),
            },
            "domains": tenants.list_domains(tenant["id"]),
            "csrf": csrf_token(),
        }
    )
