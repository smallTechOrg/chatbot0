"""Auth rules: email normalisation, the user a session cookie names, signing out everywhere.

There is no password login: users sign in only through Zer0 (auth/staff.py, api/zer0_login.py).
"""

from __future__ import annotations

import re
from typing import Any

from auth import repository
from core.errors import ServiceError

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class AuthError(ServiceError):
    """An auth request the API answers with `status` and a message that is safe to show."""


def normalize_email(email: Any) -> str:
    value = email.strip().lower() if isinstance(email, str) else ""
    if len(value) > 254 or not _EMAIL.match(value):
        raise AuthError("Enter a valid email address.", 400)
    return value


def public_user(user: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": user["id"],
        "email": user["email"],
        "is_admin": user["is_admin"],
        "tenant_id": user["tenant_id"],
        "display_name": user.get("display_name"),
    }


def load_session_user(user_id: Any, session_version: Any) -> dict[str, Any] | None:
    """The user a session cookie names, if the cookie is still valid: the session version has not moved on, and
    the user is linked to Zer0 (a session left over from the old password sign-in is not)."""
    if not isinstance(user_id, int) or not isinstance(session_version, int):
        return None
    user = repository.find_user(user_id)
    if user is None or not user["zer0_sub"] or user["session_version"] != session_version:
        return None
    return user


def sign_out_everywhere(user_id: int) -> None:
    repository.bump_session_version(user_id)
