"""
Shared pieces of the live inbox tests: a fake Graph API (records every send), a fake Slack, the real Flask app on
a real socket, a signed-webhook helper and a signed-in session cookie. Only the LLM is real (router0); nothing
here can reach the real Graph API or Slack, because the fakes are wired in before anything is sent.
"""

import hashlib
import hmac
import json
import threading
import time
import uuid

import requests
from flask import Flask, jsonify, request
from werkzeug.serving import make_server

from core import config, db_pool

APP_SECRET = "live-test-app-secret"
ACCESS_TOKEN = "EAAlive-test-token"
SECRET_KEY = "live-test-secret-key"


class _Server:
    """A Flask app served on 127.0.0.1:<free port> in a daemon thread."""

    def __init__(self, flask_app: Flask):
        self._server = make_server("127.0.0.1", 0, flask_app, threaded=True)
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._server.shutdown()
        self._thread.join(timeout=5)


WABA_ID = "1100220033"
# The one approved template the fake Graph lists (GET /{waba_id}/message_templates).
FAKE_TEMPLATES = [
    {
        "name": "order_update",
        "language": "en",
        "status": "APPROVED",
        "category": "UTILITY",
        "components": [{"type": "BODY", "text": "Hi {{1}}, your order is ready."}],
    }
]


class FakeGraph:
    """Meta's Graph API for sending: records each message, answers wamid.fake-<n>, or an error when told to."""

    def __init__(self):
        self.sent: list[dict] = []  # {"phone_number_id", "to", "body", "token"}: text messages
        self.templates_sent: list[dict] = []  # {"phone_number_id", "to", "name", "language", "components", "wamid"}
        self.template_list_calls = 0
        self.error: dict | None = None  # {"status": 400, "code": 131047, "message": "..."}: answered to every send
        self._count = 0
        self._lock = threading.Lock()
        app = Flask("fake_graph")

        @app.post("/<version>/<phone_number_id>/messages")
        def messages(version, phone_number_id):
            payload = request.get_json(silent=True) or {}
            with self._lock:
                if self.error:
                    err = self.error
                    return jsonify({"error": {"message": err["message"], "code": err["code"]}}), err["status"]
                self._count += 1
                wamid = f"wamid.fake-{self._count}"
                if payload.get("type") == "template":
                    template = payload.get("template") or {}
                    self.templates_sent.append(
                        {
                            "phone_number_id": phone_number_id,
                            "to": payload.get("to"),
                            "name": template.get("name"),
                            "language": (template.get("language") or {}).get("code"),
                            "components": template.get("components") or [],
                            "token": request.headers.get("Authorization", "").removeprefix("Bearer "),
                            "wamid": wamid,
                        }
                    )
                    return jsonify({"messaging_product": "whatsapp", "messages": [{"id": wamid}]})
                self.sent.append(
                    {
                        "phone_number_id": phone_number_id,
                        "to": payload.get("to"),
                        "body": (payload.get("text") or {}).get("body"),
                        "token": request.headers.get("Authorization", "").removeprefix("Bearer "),
                        "wamid": wamid,
                    }
                )
            return jsonify({"messaging_product": "whatsapp", "messages": [{"id": wamid}]})

        @app.get("/<version>/<waba_id>/message_templates")
        def message_templates(version, waba_id):
            with self._lock:
                self.template_list_calls += 1
            return jsonify({"data": [dict(t) for t in FAKE_TEMPLATES]})

        self.server = _Server(app)

    def answer_error(self, code: int, message: str = "Fake Graph error", status: int = 400) -> None:
        self.error = {"status": status, "code": code, "message": message}

    def answer_ok(self) -> None:
        self.error = None

    def texts(self) -> list[str]:
        return [s["body"] for s in self.sent]


class FakeSlack:
    """A Slack incoming webhook that records every post."""

    def __init__(self):
        self.posts: list[dict] = []
        app = Flask("fake_slack")

        @app.post("/hook")
        def hook():
            self.posts.append(request.get_json(silent=True) or {})
            return "ok"

        self.server = _Server(app)

    @property
    def url(self) -> str:
        return f"{self.server.url}/hook"

    def texts(self) -> list[str]:
        return [str(p.get("text", "")) for p in self.posts]


def wait_for(condition, timeout: float = 20.0, interval: float = 0.2):
    """Poll until condition() is truthy; returns its value, or fails with a timeout."""
    deadline = time.monotonic() + timeout
    while True:
        value = condition()
        if value:
            return value
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out after {timeout}s waiting for {condition}")
        time.sleep(interval)


class LiveWorld:
    """
    One tenant with a domain, a WhatsApp connection (app secret set), an admin user, the fakes, and the real app
    served on a socket. Build with `LiveWorld.start(...)` (the `live_world` fixture does), `close()` removes
    everything it made.
    """

    def __init__(self, flask_app: Flask, world, inbox_world, monkeypatch):
        self.app = flask_app
        self.world = world
        self.inbox_world = inbox_world
        self.graph = FakeGraph()
        self.slack = FakeSlack()
        self.server = _Server(flask_app)
        self.monkeypatch = monkeypatch
        self.wa_numbers: list[str] = []
        self.wamids: list[str] = []
        self.connection: dict = {}
        self.admin: dict = {}
        self.tenant: dict = {}

    # -- lifecycle
    def start(self) -> "LiveWorld":
        self.graph.server.start()
        self.slack.server.start()
        # Point the app at the fakes BEFORE anything can send: a test must never reach the real Graph or Slack.
        self.monkeypatch.setattr(config, "WHATSAPP_GRAPH_BASE_URL", self.graph.server.url)
        self.monkeypatch.setattr(config, "SLACK_WEBHOOK_URL", self.slack.url)
        self.monkeypatch.setattr(config, "CHATBOT0_SECRET_KEY", SECRET_KEY)
        assert config.WHATSAPP_GRAPH_BASE_URL.startswith("http://127.0.0.1:")
        self._allow_only_the_fake_graph()
        assert config.SLACK_WEBHOOK_URL.startswith("http://127.0.0.1:")
        self.server.start()

        from auth import repository as auth_repository
        from whatsapp import repository

        self.tenant = self.inbox_world.tenant("live")
        self.connection = repository.create_connection(
            str(int(uuid.uuid4().int % 10**15)), self.tenant["key"], ACCESS_TOKEN, APP_SECRET
        )
        self.inbox_world.connection_ids.append(self.connection["id"])
        with db_pool.get_connection() as conn:
            conn.execute(
                "UPDATE whatsapp_connections SET display_number = %s, waba_id = %s WHERE id = %s",
                ("+91 91878 78068", WABA_ID, self.connection["id"]),
            )
        email = f"live-{uuid.uuid4().hex[:8]}@inbox-test.invalid"
        user = auth_repository.create_user(self.tenant["id"], email, True)
        self.admin = auth_repository.set_zer0_staff(user["id"], f"test-{uuid.uuid4().hex}", True)
        with db_pool.get_connection() as conn:
            conn.execute("UPDATE users SET display_name = 'Live Admin' WHERE id = %s", (self.admin["id"],))
        self.admin["display_name"] = "Live Admin"
        return self

    def _allow_only_the_fake_graph(self) -> None:
        """The root conftest blocks every Graph call; open it for the fake Graph's address and nothing else."""
        graph_url = self.graph.server.url
        real_request = requests.sessions.Session.request

        def guarded(method, url, **kwargs):
            if not str(url).startswith(graph_url + "/"):
                raise AssertionError(f"live test tried to call outside the fake Graph: {method} {str(url)[:60]}")
            with requests.Session() as session:
                return real_request(session, method, url, **kwargs)

        self.monkeypatch.setattr(requests, "request", guarded)

    def close(self) -> None:
        self.server.stop()
        self.graph.server.stop()
        self.slack.server.stop()
        with db_pool.get_connection() as conn:
            ids = [
                r[0]
                for r in conn.execute(
                    "SELECT id FROM wa_conversations WHERE connection_id = %s", (self.connection["id"],)
                ).fetchall()
            ]
            for wa_id in self.wa_numbers:
                self.world.sessions.append(self._session_id(wa_id))
            conn.execute(
                "DELETE FROM alert_throttle WHERE key = ANY(%s)",
                ([f"{kind}:{i}" for i in ids for kind in ("inbox-person", "inbox-waiting")],),
            )
            conn.execute("DELETE FROM whatsapp_messages WHERE message_id = ANY(%s)", (self.wamids,))
            conn.execute("DELETE FROM whatsapp_outbound WHERE connection_id = %s", (self.connection["id"],))
        self.inbox_world.conversation_ids.extend(ids)

    def _session_id(self, wa_id: str) -> str:
        from whatsapp.service import session_id_for

        return session_id_for(self.connection["phone_number_id"], wa_id)

    # -- the customer's side: signed webhooks
    def new_customer(self) -> str:
        wa_id = f"91{uuid.uuid4().int % 10**10:010d}"
        self.wa_numbers.append(wa_id)
        return wa_id

    def post_webhook(self, payload: dict) -> requests.Response:
        raw = json.dumps(payload).encode()
        signature = "sha256=" + hmac.new(APP_SECRET.encode(), raw, hashlib.sha256).hexdigest()
        resp = requests.post(
            f"{self.server.url}/whatsapp/webhook/{self.connection['id']}",
            data=raw,
            headers={"X-Hub-Signature-256": signature, "Content-Type": "application/json"},
            timeout=120,
        )
        assert resp.status_code == 200, resp.text
        return resp

    def customer_says(self, wa_id: str, text: str, name: str = "Live Customer") -> str:
        """A signed webhook delivery of one customer text; returns its wamid. The reply is sent before this returns."""
        wamid = f"wamid.cust-{uuid.uuid4().hex}"
        self.wamids.append(wamid)
        self.post_webhook(
            {
                "object": "whatsapp_business_account",
                "entry": [
                    {
                        "changes": [
                            {
                                "field": "messages",
                                "value": {
                                    "metadata": {"phone_number_id": self.connection["phone_number_id"]},
                                    "contacts": [{"wa_id": wa_id, "profile": {"name": name}}],
                                    "messages": [{"from": wa_id, "id": wamid, "type": "text", "text": {"body": text}}],
                                },
                            }
                        ]
                    }
                ],
            }
        )
        return wamid

    def status(self, wamid: str, status: str) -> None:
        """A signed delivery-status webhook (sent, delivered, read) for one of our messages."""
        self.post_webhook(
            {
                "object": "whatsapp_business_account",
                "entry": [
                    {
                        "changes": [
                            {
                                "field": "messages",
                                "value": {
                                    "metadata": {"phone_number_id": self.connection["phone_number_id"]},
                                    "statuses": [{"id": wamid, "status": status, "recipient_id": "x"}],
                                },
                            }
                        ]
                    }
                ],
            }
        )

    # -- the staff side: a signed-in session
    def conversation_id(self, wa_id: str) -> int:
        with db_pool.get_connection() as conn:
            row = conn.execute(
                "SELECT id FROM wa_conversations WHERE connection_id = %s AND wa_id = %s",
                (self.connection["id"], wa_id),
            ).fetchone()
        assert row, "the webhook did not create the conversation"
        return row[0]

    def session_cookie(self) -> tuple[str, str]:
        """(cookie value, csrf token) of a signed-in session for the admin, minted like Flask's own login cookie."""
        csrf = uuid.uuid4().hex
        serializer = self.app.session_interface.get_signing_serializer(self.app)
        value = serializer.dumps({"uid": self.admin["id"], "sv": self.admin["session_version"], "csrf": csrf})
        return value, csrf

    def api(self) -> "StaffApi":
        return StaffApi(self)


class StaffApi:
    """HTTP calls to /api/inbox as the signed-in admin, against the live server."""

    def __init__(self, live: LiveWorld):
        value, self.csrf = live.session_cookie()
        self.base = live.server.url
        self.http = requests.Session()
        self.http.cookies.set("session", value, domain="127.0.0.1")
        self.http.headers["X-CSRF-Token"] = self.csrf

    def get(self, path: str, **kwargs) -> requests.Response:
        return self.http.get(f"{self.base}/api/inbox{path}", timeout=30, **kwargs)

    def post(self, path: str, body: dict | None = None) -> requests.Response:
        return self.http.post(f"{self.base}/api/inbox{path}", json=body or {}, timeout=60)

    def thread(self, conversation_id: int) -> dict:
        resp = self.get(f"/conversations/{conversation_id}")
        assert resp.status_code == 200, resp.text
        return resp.json()
