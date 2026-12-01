"""
Encryption for credentials stored in the database (WhatsApp access tokens and
app secrets, tenant Slack webhooks, the AI provider key), and the key that
signs the admin login cookie.

Both keys come from CHATBOT0_SECRET_KEY, each derived for its own purpose, so
the cookie key can never decrypt a token.

Rotation: while CHATBOT0_SECRET_KEY_PREVIOUS holds the old key, decrypt also
accepts values encrypted with it; encrypt always uses the current key, and
core/key_rotation.py rewrites the stored values with it. The session cookie is
signed with the current key only (people sign in again after a rotation).
"""

from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from core import config


class SecretKeyMissing(RuntimeError):
    """CHATBOT0_SECRET_KEY is not set."""


def _derive(purpose: str, secret: str | None = None) -> bytes:
    secret = config.CHATBOT0_SECRET_KEY if secret is None else secret
    if not secret:
        raise SecretKeyMissing("CHATBOT0_SECRET_KEY is not set (see .env.example)")
    return hashlib.sha256(f"chatbot0:{purpose}:{secret}".encode()).digest()


def _fernet_for(secret: str | None = None) -> Fernet:
    return Fernet(base64.urlsafe_b64encode(_derive("credential-encryption", secret)))


def _fernet() -> Fernet:
    return _fernet_for()


def _previous_fernet() -> Fernet | None:
    """The old key's Fernet while a rotation is under way, else None."""
    previous = config.CHATBOT0_SECRET_KEY_PREVIOUS
    if not previous or previous == config.CHATBOT0_SECRET_KEY:
        return None
    return _fernet_for(previous)


def rotation_in_progress() -> bool:
    """True when CHATBOT0_SECRET_KEY_PREVIOUS is set (and differs from the current key)."""
    return bool(config.CHATBOT0_SECRET_KEY) and _previous_fernet() is not None


def encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt(token: str) -> str:
    """The plain value, with the current key or else the previous one. Raises InvalidToken when neither fits."""
    previous = _previous_fernet()
    fernet = _fernet() if previous is None else MultiFernet([_fernet(), previous])
    return fernet.decrypt(token.encode()).decode()


def reencrypt(token: str) -> str | None:
    """
    The value encrypted with the current key when it is still on the previous key; None when it is already on
    the current key. Raises InvalidToken when neither key fits.
    """
    current = _fernet()
    try:
        current.decrypt(token.encode())
        return None
    except InvalidToken:
        pass
    previous = _previous_fernet()
    if previous is None:
        raise InvalidToken
    return current.encrypt(previous.decrypt(token.encode())).decode()


def session_signing_key() -> bytes:
    return _derive("admin-session")


__all__ = [
    "InvalidToken",
    "SecretKeyMissing",
    "decrypt",
    "encrypt",
    "reencrypt",
    "rotation_in_progress",
    "session_signing_key",
]
