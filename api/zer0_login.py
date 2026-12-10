"""Staff sign-in through Zer0 (contract B): OIDC authorization code + PKCE (S256), state and nonce.

GET /auth/zer0/login     -> redirect to Zer0's authorization_endpoint
GET /auth/zer0/callback  -> exchange the code, verify the ID token, start chatbot0's own session

The state, nonce and PKCE verifier wait in the (signed) session cookie between the two. On success the user gets
chatbot0's normal session (auth/session.py: fresh CSRF token, session version); on any failure the browser goes
back to /login/?zer0_error=<code>, which the login page explains. Off (404) unless auth/zer0.web_sign_in_enabled().
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import time
from urllib.parse import urlencode

import requests
from flask import Blueprint, abort, current_app, redirect, request, session

from auth import staff, zer0
from auth.session import start_session
from core import config
from mcp_server import links

logger = logging.getLogger(__name__)

zer0_login_bp = Blueprint("zer0_login", __name__)

CALLBACK_PATH = "/auth/zer0/callback"
PENDING_KEY = "zer0_pending"
PENDING_LIFETIME = 600  # seconds from the redirect to Zer0 until the callback


def redirect_uri() -> str:
    """The exact redirect URI registered in Zer0: CHATBOT0_PUBLIC_URL (else the dashboard URL's host) + the callback."""
    base = links.base_url() or request.host_url.rstrip("/")
    return base + CALLBACK_PATH


def code_challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def _fail(code: str):
    return redirect(f"/login/?{urlencode({'zer0_error': code})}", 302)


@zer0_login_bp.get("/auth/zer0/login")
def zer0_login():
    if not zer0.web_sign_in_enabled():
        abort(404)
    if not current_app.secret_key:
        return _fail("unavailable")
    try:
        authorize = zer0.issuer().endpoint("authorization_endpoint")
    except zer0.IdentityError as e:
        logger.warning("[ZER0] sign-in could not start: %s", e)
        return _fail("unreachable")
    state, nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    session[PENDING_KEY] = {"state": state, "nonce": nonce, "verifier": verifier, "at": int(time.time())}
    params = {
        "response_type": "code",
        "client_id": config.CHATBOT0_ZER0_CLIENT_ID,
        "redirect_uri": redirect_uri(),
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
        "code_challenge": code_challenge(verifier),
        "code_challenge_method": "S256",
        "tenant": config.CHATBOT0_ZER0_TENANT,
    }
    separator = "&" if "?" in authorize else "?"
    return redirect(authorize + separator + urlencode(params), 302)


def _exchange(code: str, verifier: str) -> str | None:
    """The id_token for this code (client_secret_basic), or None when Zer0 refuses or cannot be reached."""
    try:
        token_url = zer0.issuer().endpoint("token_endpoint")
        res = requests.post(
            token_url,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri(),
                "code_verifier": verifier,
            },
            auth=(config.CHATBOT0_ZER0_CLIENT_ID, config.CHATBOT0_ZER0_CLIENT_SECRET),
            headers={"Accept": "application/json"},
            timeout=zer0.HTTP_TIMEOUT,
        )
    except (zer0.IdentityError, requests.RequestException) as e:
        logger.warning("[ZER0] code exchange failed: %s", type(e).__name__)
        return None
    if res.status_code != 200:
        logger.warning("[ZER0] code exchange refused: HTTP %s", res.status_code)
        return None
    try:
        id_token = res.json().get("id_token")
    except (ValueError, AttributeError):
        return None
    return id_token if isinstance(id_token, str) else None


@zer0_login_bp.get(CALLBACK_PATH)
def zer0_callback():
    if not zer0.web_sign_in_enabled():
        abort(404)
    if not current_app.secret_key:
        return _fail("unavailable")
    pending = session.pop(PENDING_KEY, None)  # single use, whatever happens next
    if not isinstance(pending, dict) or time.time() - pending.get("at", 0) > PENDING_LIFETIME:
        return _fail("expired")
    state = request.args.get("state", "")
    if not state or not hmac.compare_digest(state.encode(), str(pending.get("state", "")).encode()):
        logger.info("[ZER0] sign-in refused: state mismatch")
        return _fail("state")
    if request.args.get("error"):
        logger.info("[ZER0] sign-in refused by Zer0: %s", request.args.get("error")[:64])
        return _fail("denied")
    code = request.args.get("code", "")
    if not code:
        return _fail("denied")
    id_token = _exchange(code, pending["verifier"])
    if id_token is None:
        return _fail("exchange")
    try:
        claims = zer0.verify_id_token(id_token, pending["nonce"])
    except zer0.IdentityError as e:
        logger.info("[ZER0] sign-in refused: %s", e)
        return _fail("token")
    who = f"sub={claims['sub']} tenant={claims['tenant']}"
    try:
        user = staff.sign_in(claims)
    except staff.StaffSignInError as e:
        logger.info("[ZER0] sign-in %s roles=%s decision=refused (%s)", who, zer0.roles_text(claims["roles"]), e.code)
        return _fail(e.code)
    start_session(user)
    logger.info("[ZER0] sign-in %s user=%s admin=%s decision=allowed", who, user["id"], user["is_admin"])
    return redirect("/admin/" if user["is_admin"] else "/dashboard/", 302)
