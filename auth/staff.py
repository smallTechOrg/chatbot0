"""smallTech staff sign in with Zer0; customers keep email + password.

chatbot0 has two kinds of account. Customers (website owners, each in their own tenant) sign in with email +
password, as before. smallTech staff are the people in the Zer0 tenant `smalltech`; with Zer0 sign-in on, they
sign in only through Zer0 ("Sign in with Google (smallTech staff)") and become users of chatbot0's smallTech
tenant. Their chatbot0 role follows their Zer0 role for chatbot0, on every sign-in:

- admin  -> a chatbot0 admin (is_admin: every tenant, /admin/);
- editor -> a smallTech staff user (not admin): the dashboard of the smallTech tenant's own websites, with
  their leads (personal data), lead status and remarks;
- viewer -> no web sign-in. The dashboard is a list of leads, which is personal data, and the MCP side keeps
  personal data at editor+, so a viewer uses chatbot0's counts and activity through Zer0 only.
"""

from __future__ import annotations

from typing import Any

from auth import repository, zer0
from auth.service import AuthError, normalize_email
from core import config
from core.schema import SMALLTECH_TENANT
from tenancy import repository as tenants


class StaffSignInError(AuthError):
    """A refused Zer0 sign-in. `code` names the reason for the login page (?zer0_error=<code>)."""

    def __init__(self, code: str, message: str):
        super().__init__(message, 403)
        self.code = code


def smalltech_tenant_id() -> int | None:
    tenant = tenants.find_tenant_by_name(SMALLTECH_TENANT)
    return tenant["id"] if tenant else None


def password_login_blocked(user: dict[str, Any]) -> bool:
    """While Zer0 sign-in is on, smallTech staff sign in only with Zer0 (unless CHATBOT0_LEGACY_LOGIN)."""
    if not zer0.web_sign_in_enabled() or config.CHATBOT0_LEGACY_LOGIN:
        return False
    return user["tenant_id"] == smalltech_tenant_id()


def sign_in(claims: dict[str, Any]) -> dict[str, Any]:
    """The chatbot0 user for verified Zer0 ID token claims: found by Zer0 `sub`, else by email (smallTech
    tenant only), else created. Its admin flag is set from the Zer0 role."""
    role = zer0.best_role(claims.get("roles"))
    if role is None:
        raise StaffSignInError("no_access", "You don't have access to chatbot0 in Zer0. Ask a Zer0 admin.")
    if role == "viewer":
        raise StaffSignInError(
            "viewer",
            "Your Zer0 role for chatbot0 is viewer. The chatbot0 dashboard shows leads (personal data) and needs "
            "editor; ask a Zer0 admin, or ask Zer0 for counts and activity.",
        )
    tenant_id = smalltech_tenant_id()
    if tenant_id is None:
        raise StaffSignInError("unavailable", "The smallTech tenant is missing on this chatbot0.")
    try:
        email = normalize_email(claims.get("email"))
    except AuthError:
        raise StaffSignInError("email", "Zer0 did not send a usable email address.") from None
    sub = claims["sub"]

    user = repository.find_user_by_zer0_sub(sub)
    if user is None:
        user = repository.find_user_by_email(email)
        if user is None:
            user = repository.create_user(tenant_id, email, None, role == "admin")
            if user is None:  # created at the same moment by another sign-in
                user = repository.find_user_by_email(email)
        elif user["zer0_sub"] and user["zer0_sub"] != sub:
            raise StaffSignInError("conflict", "This email is linked to another Zer0 account. Ask a chatbot0 admin.")
    if user is None:
        raise StaffSignInError("conflict", "The account could not be created. Try again.")
    if user["tenant_id"] != tenant_id:
        # A customer account with the same email: Zer0 staff sign-in must never take it over or make it admin.
        raise StaffSignInError(
            "customer_account",
            "This email belongs to a customer account. Sign in with email and password, or ask a chatbot0 admin.",
        )
    updated = repository.set_zer0_staff(user["id"], sub, role == "admin")
    if updated is None:
        raise StaffSignInError("conflict", "This Zer0 account is linked to another user. Ask a chatbot0 admin.")
    return updated
