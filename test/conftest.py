import os
import sys

import pytest

# Add the project's root directory (the parent of 'test') to Python's search path
# This allows pytest to find and import the 'app' module.
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

# Tests always run as a local deployment on chatdb, whatever .env says, so they
# never touch the staging or production database. Set before config is loaded:
# load_dotenv() does not override these.
os.environ["CHATBOT0_APP_ENV"] = "local"
os.environ["CHATBOT0_DB_NAME"] = "chatdb"
os.environ["CHATBOT0_DASHBOARD_URL"] = "http://localhost:3001/dashboard"
# No in-process scheduler in tests: its jobs (the 30-second person-reminder check) would run in the middle of tests,
# skew the DB budget counts and could post to a real Slack webhook. test_scheduler.py starts one explicitly.
os.environ["CHATBOT0_SCHEDULER_ENABLED"] = "false"

# Now that the path is set, we can import the app
from app import app as flask_app

# Shared inbox builders (`inbox_world`): a plain module, not a conftest.py in test/inbox, which would shadow this file.
pytest_plugins = ["inbox_fixtures"]


@pytest.fixture
def app():
    """Create and configure a new app instance for each test."""
    yield flask_app


@pytest.fixture
def client(app):
    """A test client for the app."""
    return app.test_client()


# ---------------------------------------------------------------- tenants, users and leads (real local database)

import uuid  # noqa: E402


class TenantWorld:
    """Builds tenants, domains, users and leads in the local test database, and removes them afterwards."""

    def __init__(self):
        self.tenants: list[int] = []
        self.sessions: list[str] = []
        self.domain_keys: list[str] = []

    def tenant(self, name: str, enabled: bool = True, limit: int = 20, plan: str = "free") -> dict:
        from core import db_pool

        with db_pool.get_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO tenants (name, enabled, trial_conversation_limit, plan) VALUES (%s, %s, %s, %s) "
                "RETURNING id",
                (f"{name}-{uuid.uuid4().hex[:6]}", enabled, limit, plan),
            )
            tenant_id = cur.fetchone()[0]
        self.tenants.append(tenant_id)
        key = f"T{tenant_id}_{uuid.uuid4().hex[:6]}".upper()
        self.domain(tenant_id, key, f"{key.lower()}.invalid")
        return {"id": tenant_id, "key": key}

    def domain(self, tenant_id: int, key: str, address: str | None = None) -> None:
        """A domains row. The address defaults to <key>.invalid, or gets a suffix when that exists (a www-style row)."""
        from core import db_pool

        with db_pool.get_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO domains (key, address, tenant_id) VALUES (%s, %s, %s)",
                (key, address or f"{key.lower()}-{uuid.uuid4().hex[:4]}.invalid", tenant_id),
            )
        self.domain_keys.append(key)

    def user(self, tenant_id: int, email: str, is_admin: bool = False) -> dict:
        return make_user(tenant_id, email, is_admin)

    def lead(self, domain_key: str, name: str = "Lead", created_at=None) -> str:
        """A chat_info row with one visitor message, so it shows in the lead list. Returns the session id."""
        from chat.history import get_session_history
        from core import db_pool

        session_id = str(uuid.uuid4())
        with db_pool.get_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO chat_info (session_id, contact_name, domain, request_type, created_at) "
                "VALUES (%s, %s, %s, 'sales', COALESCE(%s, NOW()))",
                (session_id, name, domain_key, created_at),
            )
        get_session_history(session_id).add_user_message(f"hello from {name}")
        self.sessions.append(session_id)
        return session_id

    def cleanup(self) -> None:
        from core import db_pool

        with db_pool.get_connection() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM chat_info WHERE session_id = ANY(%s)", (self.sessions,))
            cur.execute("DELETE FROM chat_table WHERE session_id = ANY(%s::uuid[])", (self.sessions,))
            cur.execute("DELETE FROM users WHERE tenant_id = ANY(%s)", (self.tenants,))
            cur.execute("DELETE FROM domains WHERE key = ANY(%s)", (self.domain_keys,))
            cur.execute("DELETE FROM tenants WHERE id = ANY(%s)", (self.tenants,))


@pytest.fixture
def world(app, monkeypatch):
    """A TenantWorld, with sessions switched on (a test secret key) for sign-in."""
    monkeypatch.setattr(app, "secret_key", "test-secret")
    built = TenantWorld()
    yield built
    built.cleanup()


def make_user(tenant_id: int, email: str, is_admin: bool = False) -> dict:
    """A user linked to a (made-up) Zer0 account, as a Zer0 sign-in leaves it."""
    from auth import repository

    user = repository.create_user(tenant_id, email, is_admin)
    assert user is not None
    return repository.set_zer0_staff(user["id"], f"test-{uuid.uuid4().hex}", is_admin)


def sign_in(client, email: str) -> str:
    """Give a test client the session a Zer0 sign-in would start for this user; returns its CSRF token.

    The Zer0 sign-in itself is tested end to end in test/auth/test_zer0_login.py; here only the session matters.
    """
    from auth import repository

    user = repository.find_user_by_email(email.strip().lower())
    assert user is not None and user["zer0_sub"], f"no Zer0-linked user {email}"
    csrf = uuid.uuid4().hex
    with client.session_transaction() as session:
        session.clear()
        session["uid"] = user["id"]
        session["sv"] = user["session_version"]
        session["csrf"] = csrf
    return csrf


# ---------------------------------------------------------------- a fake Zer0 issuer (identity contract v1)

import base64  # noqa: E402
import hashlib  # noqa: E402
import json  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402
from urllib.parse import parse_qs  # noqa: E402

FAKE_CLIENT_SECRET = "test-client-secret"


def _rsa_key():
    from cryptography.hazmat.primitives.asymmetric import rsa

    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FakeZer0:
    """Zer0 on 127.0.0.1: discovery, JWKS and a token endpoint (client_secret_basic, PKCE S256, one-time codes).

    Keys: "k1" is published; "k2" is published only after publish("k2"); signing with rogue=True uses a key Zer0
    never published, under kid k1 (a bad signature). The test plays Zer0's /authorize step itself: it reads the
    redirect chatbot0 sent and registers a code with add_code().
    """

    def __init__(self):
        self.keys = {"k1": _rsa_key(), "k2": _rsa_key()}
        self.rogue = _rsa_key()
        self.published = {"k1"}
        self.jwks_fetches = 0
        self.codes: dict[str, dict] = {}
        self.token_requests: list[dict] = []
        self.token_status: int | None = None  # force an error answer from the token endpoint
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path == "/.well-known/openid-configuration":
                    self._send(200, fake.discovery())
                elif self.path == "/.well-known/jwks.json":
                    fake.jwks_fetches += 1
                    self._send(200, fake.jwks())
                else:
                    self._send(404, {})

            def do_POST(self):
                if self.path != "/token":
                    return self._send(404, {})
                length = int(self.headers.get("Content-Length", "0"))
                form = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode()).items()}
                fake.token_requests.append({"form": form, "authorization": self.headers.get("Authorization", "")})
                status, body = fake.exchange(form, self.headers.get("Authorization", ""))
                self._send(status, body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def discovery(self):
        return {
            "issuer": self.url,
            "authorization_endpoint": f"{self.url}/authorize",
            "token_endpoint": f"{self.url}/token",
            "jwks_uri": f"{self.url}/.well-known/jwks.json",
        }

    def jwks(self):
        from jwt.algorithms import RSAAlgorithm

        keys = []
        for kid in sorted(self.published):
            jwk = json.loads(RSAAlgorithm.to_jwk(self.keys[kid].public_key()))
            keys.append({**jwk, "kid": kid, "use": "sig", "alg": "RS256"})
        return {"keys": keys}

    def publish(self, kid):
        self.published.add(kid)

    def mint(self, kid="k1", rogue=False, lifetime=120, iat=None, drop=(), **claims):
        """A signed token. Defaults: an MCP identity for chatbot0 in smalltech with the viewer role."""
        import jwt

        now = int(time.time()) if iat is None else iat
        body = {
            "iss": self.url,
            "aud": "chatbot0",
            "sub": "u_test",
            "email": "ann@zer0-test.invalid",
            "name": "Ann",
            "tenant": "smalltech",
            "roles": ["viewer"],
            "typ": "zer0-identity",
            "iat": now,
            "exp": now + lifetime,
            "jti": uuid.uuid4().hex,
            **claims,
        }
        for name in drop:
            body.pop(name, None)
        key = self.rogue if rogue else self.keys[kid]
        return jwt.encode(body, key, algorithm="RS256", headers={"kid": kid})

    def id_token(self, nonce, **claims):
        """An ID token as the token endpoint returns it (no typ, aud = client id, nonce, verified email)."""
        fields = {"nonce": nonce, "email_verified": True, "roles": ["admin"], "lifetime": 600, **claims}
        return self.mint(drop=() if "typ" in claims else ("typ",), **fields)

    def add_code(self, authorize_params, **claims):
        """Zer0's /authorize: a one-time code bound to the client's challenge and redirect URI."""
        code = uuid.uuid4().hex
        self.codes[code] = {
            "challenge": authorize_params["code_challenge"],
            "redirect_uri": authorize_params["redirect_uri"],
            "id_token": self.id_token(authorize_params["nonce"], **claims),
        }
        return code

    def exchange(self, form, authorization):
        if self.token_status:
            return self.token_status, {"error": "server_error"}
        expected = "Basic " + base64.b64encode(f"chatbot0:{FAKE_CLIENT_SECRET}".encode()).decode()
        if authorization != expected:
            return 401, {"error": "invalid_client"}
        grant = self.codes.pop(form.get("code", ""), None)
        if form.get("grant_type") != "authorization_code" or grant is None:
            return 400, {"error": "invalid_grant"}
        verifier = form.get("code_verifier", "")
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        if challenge != grant["challenge"] or form.get("redirect_uri") != grant["redirect_uri"]:
            return 400, {"error": "invalid_grant"}
        return 200, {"id_token": grant["id_token"], "token_type": "Bearer"}


@pytest.fixture(scope="session")
def _fake_zer0_server():
    server = FakeZer0()
    yield server
    server.close()


@pytest.fixture
def fake_zer0(_fake_zer0_server, monkeypatch):
    """The fake Zer0, configured as chatbot0's issuer (tenant smalltech, client chatbot0), with fresh caches."""
    from auth import zer0
    from core import config

    server = _fake_zer0_server
    server.published = {"k1"}
    server.jwks_fetches = 0
    server.codes.clear()
    server.token_requests.clear()
    server.token_status = None
    monkeypatch.setattr(config, "CHATBOT0_ZER0_ISSUER", server.url)
    monkeypatch.setattr(config, "CHATBOT0_ZER0_TENANT", "smalltech")
    monkeypatch.setattr(config, "CHATBOT0_ZER0_CLIENT_ID", "chatbot0")
    monkeypatch.setattr(config, "CHATBOT0_ZER0_CLIENT_SECRET", FAKE_CLIENT_SECRET)
    zer0.reset_cache()
    yield server
    zer0.reset_cache()


@pytest.fixture(autouse=True)
def _no_graph_api_calls(monkeypatch):
    """No test may reach the real WhatsApp Graph API: a test that sends or checks stubs its own client call."""
    from whatsapp import client as wa_client

    def refuse(method, url, **kwargs):
        raise AssertionError(f"test tried a real HTTP call: {method} {url.split('?')[0]}")

    monkeypatch.setattr(wa_client.requests, "request", refuse)


@pytest.fixture(autouse=True)
def _no_llm_calls_from_the_bot(request, monkeypatch):
    """
    No test outside test/live may call the real LLM from the WhatsApp bot (a hand back now makes the bot answer a
    waiting message) or the person-request classifier. A test that needs a specific reply stubs
    `whatsapp.service.draft_reply` (or `inbox.handoff.get_classifier_model`) itself.
    """
    if "live" in request.path.parts:
        return
    from langchain_core.messages import AIMessage
    from langchain_core.runnables import RunnableLambda

    from inbox import handoff
    from whatsapp import service as wa_service

    monkeypatch.setattr(wa_service, "draft_reply", lambda *args, **kwargs: "Stub bot reply")
    # The person-request classifier (website chats call it on every message): "no" unless a test stubs it itself.
    no = RunnableLambda(lambda _messages: AIMessage(content='{"wants_human": false}'))
    monkeypatch.setattr(handoff, "get_classifier_model", lambda: no)
