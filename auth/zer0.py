"""Zer0 identity (contract v1): verify the RS256 tokens Zer0 signs, for MCP calls and for staff web sign-in.

Zer0 is smallTech's identity hub. It publishes OIDC discovery at {issuer}/.well-known/openid-configuration,
which names the JWKS. Keys are cached for at most an hour and fetched again once when a token names an
unknown `kid`. Tokens are never logged.

Two kinds of token, both RS256, both with `iss`, `aud`, `sub`, `tenant`, `roles`, `iat` and `exp`:
- the MCP identity (header X-Zer0-Identity): `aud` = "chatbot0", `typ` = "zer0-identity", at most 300 s;
- the ID token of the web sign-in: `aud` = the client id, plus `nonce` and `email_verified`, at most 10 min.
`typ` keeps one from being used as the other.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterable
from typing import Any

import jwt
import requests

from core import config

logger = logging.getLogger(__name__)

AGENT = "chatbot0"  # this agent's name: the `aud` of an MCP identity token
IDENTITY_TYP = "zer0-identity"
ROLE_ORDER = ("viewer", "editor", "admin")
LEEWAY = 60  # seconds of clock skew allowed
MAX_IDENTITY_LIFETIME = 300
MAX_ID_TOKEN_LIFETIME = 600
JWKS_TTL = 3600
HTTP_TIMEOUT = 5
# Forced refetches (unknown kid) are at most this often, so a stream of bad tokens cannot hammer Zer0.
REFETCH_COOLDOWN = 10.0


class IdentityError(Exception):
    """A token that is not accepted. The message is safe to show and never contains the token."""


def best_role(roles: Any) -> str | None:
    """The highest known role in `roles`, or None."""
    if not isinstance(roles, list):
        return None
    known = [ROLE_ORDER.index(r) for r in roles if isinstance(r, str) and r in ROLE_ORDER]
    return ROLE_ORDER[max(known)] if known else None


def has_role(roles: Any, needed: str) -> bool:
    role = best_role(roles)
    return role is not None and ROLE_ORDER.index(role) >= ROLE_ORDER.index(needed)


class Zer0Issuer:
    """Discovery and keys of one issuer, cached. Thread-safe enough for gunicorn threads."""

    def __init__(self, issuer: str, http_get=None):
        self.issuer = issuer.rstrip("/")
        self._get = http_get or (lambda url: requests.get(url, timeout=HTTP_TIMEOUT))
        self._lock = threading.RLock()
        self._discovery: dict[str, Any] | None = None
        self._keys: dict[str, Any] = {}
        self._fetched_at = 0.0
        self._forced_at = float("-inf")

    def _json(self, url: str) -> dict[str, Any]:
        try:
            res = self._get(url)
            res.raise_for_status()
            data = res.json()
        except Exception as e:
            raise IdentityError("Zer0 could not be reached to check the sign-in. Try again shortly.") from e
        if not isinstance(data, dict):
            raise IdentityError("Zer0 answered with something unexpected.")
        return data

    def discovery(self) -> dict[str, Any]:
        with self._lock:
            if self._discovery is None:
                data = self._json(f"{self.issuer}/.well-known/openid-configuration")
                if data.get("issuer", self.issuer).rstrip("/") != self.issuer:
                    raise IdentityError("Zer0's discovery document names another issuer.")
                self._discovery = data
            return self._discovery

    def endpoint(self, name: str) -> str:
        value = self.discovery().get(name)
        if not isinstance(value, str) or not value.startswith(("https://", "http://")):
            raise IdentityError(f"Zer0's discovery document has no {name}.")
        return value

    def _load_keys(self) -> None:
        jwks = self._json(self.endpoint("jwks_uri"))
        keys: dict[str, Any] = {}
        for jwk in jwks.get("keys") or []:
            if not isinstance(jwk, dict) or jwk.get("kty") != "RSA" or not jwk.get("kid"):
                continue
            if jwk.get("use", "sig") != "sig" or jwk.get("alg", "RS256") != "RS256":
                continue
            try:
                keys[jwk["kid"]] = jwt.algorithms.RSAAlgorithm.from_jwk(jwk)
            except Exception:
                logger.warning("[ZER0] skipped an unreadable key %s", jwk.get("kid"))
        self._keys, self._fetched_at = keys, time.monotonic()

    def key(self, kid: str) -> Any:
        """The public key for `kid`: from the cache, else from a fresh JWKS (refetched once on an unknown kid)."""
        with self._lock:
            now = time.monotonic()
            if not self._fetched_at or now - self._fetched_at > JWKS_TTL:
                self._discovery = None  # discovery is refreshed with the keys
                self._load_keys()
            elif kid not in self._keys and now - self._forced_at >= REFETCH_COOLDOWN:
                self._forced_at = now
                self._load_keys()
            if kid not in self._keys:
                raise IdentityError("The token is signed with a key Zer0 does not publish.")
            return self._keys[kid]

    def verify(
        self,
        token: str,
        *,
        audience: str,
        tenant: str,
        typ: str | None,
        max_lifetime: int,
        nonce: str | None = None,
    ) -> dict[str, Any]:
        """The verified claims, or IdentityError with a short reason."""
        if not isinstance(token, str) or token.count(".") != 2 or len(token) > 16384:
            raise IdentityError("The identity token is malformed.")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise IdentityError("The identity token is malformed.") from None
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            raise IdentityError("The identity token is not signed with RS256 and a key id.")
        key = self.key(header["kid"])
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                audience=audience,
                issuer=self.issuer,
                leeway=LEEWAY,
                options={"require": ["iss", "aud", "sub", "exp", "iat"]},
            )
        except jwt.ExpiredSignatureError:
            raise IdentityError("The identity token has expired.") from None
        except jwt.InvalidAudienceError:
            raise IdentityError(f"The identity token is not meant for {audience}.") from None
        except jwt.InvalidIssuerError:
            raise IdentityError("The identity token comes from another issuer.") from None
        except jwt.InvalidSignatureError:
            raise IdentityError("The identity token's signature is not valid.") from None
        except jwt.ImmatureSignatureError:
            raise IdentityError("The identity token is not valid yet.") from None
        except jwt.PyJWTError:
            raise IdentityError("The identity token is not valid.") from None
        # An MCP identity must say so; an ID token must not pass for one (and the reverse).
        if (claims.get("typ") != typ) if typ else (claims.get("typ") == IDENTITY_TYP):
            raise IdentityError("The identity token is the wrong kind of token.")
        if not isinstance(claims["exp"], int | float) or not isinstance(claims["iat"], int | float):
            raise IdentityError("The identity token has no valid times.")
        if claims["exp"] - claims["iat"] > max_lifetime:
            raise IdentityError("The identity token lives longer than allowed.")
        if not isinstance(claims.get("sub"), str) or not claims["sub"]:
            raise IdentityError("The identity token names nobody.")
        if claims.get("tenant") != tenant:
            raise IdentityError(f"This chatbot0 serves the Zer0 tenant '{tenant}', not '{claims.get('tenant')}'.")
        if nonce is not None and (not isinstance(claims.get("nonce"), str) or claims["nonce"] != nonce):
            raise IdentityError("The sign-in answer does not belong to this sign-in (nonce).")
        roles = claims.get("roles")
        claims["roles"] = [r for r in roles if isinstance(r, str)] if isinstance(roles, list) else []
        return claims


_issuers: dict[str, Zer0Issuer] = {}
_issuers_lock = threading.Lock()


def issuer() -> Zer0Issuer | None:
    """The configured issuer (cached per URL), or None when CHATBOT0_ZER0_ISSUER is unset."""
    url = config.CHATBOT0_ZER0_ISSUER
    if not url:
        return None
    with _issuers_lock:
        if url not in _issuers:
            _issuers[url] = Zer0Issuer(url)
        return _issuers[url]


def reset_cache() -> None:
    with _issuers_lock:
        _issuers.clear()


def verify_identity(token: str) -> dict[str, Any]:
    """Claims of an X-Zer0-Identity token for this agent and tenant (contract section A)."""
    zer0 = issuer()
    if zer0 is None or not config.CHATBOT0_ZER0_TENANT:
        raise IdentityError("Zer0 identity is not configured on this chatbot0 (CHATBOT0_ZER0_ISSUER).")
    return zer0.verify(
        token,
        audience=AGENT,
        tenant=config.CHATBOT0_ZER0_TENANT,
        typ=IDENTITY_TYP,
        max_lifetime=MAX_IDENTITY_LIFETIME,
    )


def web_sign_in_enabled() -> bool:
    """Staff web sign-in via Zer0 is on when the issuer, client id, client secret and tenant are all set."""
    return all(
        (
            config.CHATBOT0_ZER0_ISSUER,
            config.CHATBOT0_ZER0_CLIENT_ID,
            config.CHATBOT0_ZER0_CLIENT_SECRET,
            config.CHATBOT0_ZER0_TENANT,
        )
    )


def verify_id_token(token: str, nonce: str) -> dict[str, Any]:
    """Claims of the ID token from the code exchange (contract section B)."""
    zer0 = issuer()
    if zer0 is None:
        raise IdentityError("Zer0 sign-in is not configured.")
    claims = zer0.verify(
        token,
        audience=config.CHATBOT0_ZER0_CLIENT_ID,
        tenant=config.CHATBOT0_ZER0_TENANT,
        typ=None,
        max_lifetime=MAX_ID_TOKEN_LIFETIME,
        nonce=nonce,
    )
    if claims.get("email_verified") is not True or not isinstance(claims.get("email"), str):
        raise IdentityError("Zer0 did not send a verified email address.")
    return claims


def roles_text(roles: Iterable[str]) -> str:
    return ", ".join(roles) or "none"
