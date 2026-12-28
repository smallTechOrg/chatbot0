"""
Database cost of the inbox endpoints (real Postgres, Meta faked at the HTTP layer so whatsapp.client runs for real).

On 2026-12-09 the shared database was slow (swapping) and every round trip cost hundreds of ms: a takeover took 14 s
and a template send 17 s, because one request made 23-50 round trips over 4-12 separate pool checkouts and queued
behind the inbox's own polls for the two pooled connections. These tests keep the fix in place:

- each inbox request takes one pooled connection (two when a Graph call sits in between), never two at once;
- no connection is held while Meta answers;
- the round trips per request stay within a budget (reads run in autocommit: no BEGIN / COMMIT).
"""

import uuid

import psycopg
import pytest
from conftest import sign_in
from psycopg import pq

from core import config, crypto, db_pool
from whatsapp import client, outreach
from whatsapp import service as whatsapp_service

BASE = "/api/inbox"

TEMPLATES = [
    {"name": "order_update", "language": "en", "status": "APPROVED", "category": "UTILITY",
     "components": [{"type": "BODY", "text": "Hi {{1}}, your order is ready."}]},
]  # fmt: skip


class FakeResponse:
    def __init__(self, body: dict):
        self.status_code = 200
        self._body = body
        self.text = ""

    def json(self):
        return self._body


@pytest.fixture
def meta(monkeypatch):
    """Meta's Graph API at the requests layer; records whether a pooled connection was held during each call."""
    monkeypatch.setattr(config, "CHATBOT0_SECRET_KEY", "unit-test-secret-key")
    outreach.clear_cache()
    calls = []

    def fake_request(method, url, **kwargs):
        calls.append({"url": url, "held": db_pool.held_connections()})
        if url.endswith("/message_templates"):
            return FakeResponse({"data": TEMPLATES})
        return FakeResponse({"messages": [{"id": f"wamid.{uuid.uuid4().hex}"}]})

    monkeypatch.setattr(client.requests, "request", fake_request)
    return calls


class RoundTrips:
    """Counts what each request sends to Postgres: statements, plus the BEGIN and COMMIT of each transaction."""

    def __init__(self, monkeypatch):
        self.count = 0
        counter = self
        original_execute, original_many = psycopg.Cursor.execute, psycopg.Cursor.executemany
        original_commit = psycopg.Connection.commit

        def begins(cur):
            conn = cur.connection
            return 0 if conn.autocommit or conn.info.transaction_status != pq.TransactionStatus.IDLE else 1

        def execute(cur, *args, **kwargs):
            counter.count += 1 + begins(cur)
            return original_execute(cur, *args, **kwargs)

        def executemany(cur, *args, **kwargs):
            counter.count += 1 + begins(cur)
            return original_many(cur, *args, **kwargs)

        def commit(conn):
            if conn.info.transaction_status != pq.TransactionStatus.IDLE:
                counter.count += 1
            return original_commit(conn)

        monkeypatch.setattr(psycopg.Cursor, "execute", execute)
        monkeypatch.setattr(psycopg.Cursor, "executemany", executemany)
        monkeypatch.setattr(psycopg.Connection, "commit", commit)


@pytest.fixture
def world_(inbox_world, world, monkeypatch):
    tenant = inbox_world.tenant("Budget")
    connection = inbox_world.connection(tenant["key"])
    with db_pool.get_connection() as conn:
        conn.execute(
            "UPDATE whatsapp_connections SET access_token_enc = %s, app_secret_enc = %s, waba_id = '1100' "
            "WHERE id = %s",
            (crypto.encrypt("EAAtoken"), crypto.encrypt("secret"), connection["id"]),
        )
    user = inbox_world.user(tenant["id"], f"budget-{uuid.uuid4().hex[:6]}@inbox-test.invalid", display_name="B")
    conversation = inbox_world.conversation(connection, text="hello")
    world.sessions.append(conversation["session_id"])
    return {"user": user, "conversation": conversation}


def _acquisitions() -> int:
    return db_pool.get_pool().get_stats().get("requests_num", 0)


# endpoint -> (pool checkouts, round trips at most; a checkout again after each Graph call). Measured: list 4,
# changes 5, open 6, thread changes 5,
# takeover 12, send 22, template 23, handback 11 (before: 12, 13, 17, 18, 23, 41, 50, 24 round trips).
BUDGETS = {
    "list": (1, 5),
    "list_changes": (1, 6),
    "open": (1, 7),
    "thread_changes": (1, 6),
    "takeover": (1, 13),
    "send": (2, 24),
    "send_template": (3, 26),  # two Graph calls here: the template list (cache is cold) and the send
    "handback": (1, 12),
    "archive": (1, 9),  # measured 9: sign-in 3, tenant check, BEGIN + lock + update + event line + COMMIT, read back
    "bulk_unarchive": (1, 8),  # measured 8: the same without the read back, for any number of chats
    "bulk_delete": (1, 8),
}


# (pool checkouts, round trips at most) of a hand back that also drafts and sends one bot reply.
HANDBACK_REPLY_BUDGET = (3, 34)  # measured 3 and 32: the request, after the draft, after the Graph send


def test_inbox_requests_stay_within_their_database_budget(app, meta, world_, monkeypatch):
    http = app.test_client()
    headers = {"X-CSRF-Token": sign_in(http, world_["user"]["email"])}
    cid = world_["conversation"]["id"]
    since = http.get(f"{BASE}/conversations?limit=30").get_json()["since"]
    trips = RoundTrips(monkeypatch)
    requests = {
        "list": lambda: http.get(f"{BASE}/conversations?limit=30"),
        "list_changes": lambda: http.get(f"{BASE}/conversations/changes?since={since}"),
        "open": lambda: http.get(f"{BASE}/conversations/{cid}"),
        "thread_changes": lambda: http.get(f"{BASE}/conversations/{cid}/changes?since={since}"),
        "takeover": lambda: http.post(
            f"{BASE}/conversations/{cid}/takeover", json={"reason": "button"}, headers=headers
        ),
        "send": lambda: http.post(f"{BASE}/conversations/{cid}/messages", json={"text": "hi"}, headers=headers),
        "send_template": lambda: http.post(
            f"{BASE}/conversations/{cid}/template",
            json={"template": "order_update", "language": "en", "body_params": ["Asha"]},
            headers=headers,
        ),
        "handback": lambda: http.post(f"{BASE}/conversations/{cid}/handback", headers=headers),
        "archive": lambda: http.post(f"{BASE}/conversations/{cid}/archive", headers=headers),
        "bulk_unarchive": lambda: http.post(
            f"{BASE}/conversations/bulk", json={"ids": [cid], "action": "unarchive"}, headers=headers
        ),
        "bulk_delete": lambda: http.post(
            f"{BASE}/conversations/bulk", json={"ids": [cid], "action": "delete"}, headers=headers
        ),
    }
    db_pool.max_borrow_depth_seen = 0
    seen = {}
    for name, call in requests.items():
        before_checkouts, trips.count = _acquisitions(), 0
        response = call()
        assert response.status_code < 300, (name, response.get_json())
        seen[name] = (_acquisitions() - before_checkouts, trips.count)
    over = {n: (seen[n], BUDGETS[n]) for n in BUDGETS if seen[n][0] > BUDGETS[n][0] or seen[n][1] > BUDGETS[n][1]}
    assert not over, f"(checkouts, round trips) over budget: {over}"
    assert db_pool.max_borrow_depth_seen == 1, "a request held two pooled connections at once"
    assert meta and all(call["held"] == 0 for call in meta), f"a connection was held during a Graph call: {meta}"


def test_a_hand_back_that_answers_a_waiting_message_holds_no_connection_during_the_draft_or_the_send(
    app, meta, world_, monkeypatch
):
    """The customer wrote while a person had the chat: the hand back drafts a reply (LLM) and sends it (Graph)."""
    http = app.test_client()
    headers = {"X-CSRF-Token": sign_in(http, world_["user"]["email"])}
    cid = world_["conversation"]["id"]  # the customer's "hello" is the latest message
    assert (
        http.post(f"{BASE}/conversations/{cid}/takeover", json={"reason": "button"}, headers=headers).status_code == 200
    )
    held_during_draft = []

    def draft(session_id, request_type, domain, text):
        held_during_draft.append(db_pool.held_connections())
        return "Budget reply"

    monkeypatch.setattr(whatsapp_service, "draft_reply", draft)
    trips = RoundTrips(monkeypatch)
    before_checkouts, trips.count = _acquisitions(), 0
    response = http.post(f"{BASE}/conversations/{cid}/handback", headers=headers)
    checkouts, round_trips = _acquisitions() - before_checkouts, trips.count
    assert response.status_code == 200 and response.get_json()["bot_replied"] is True
    assert held_during_draft == [0], "a connection was held while the bot's reply was drafted"
    assert meta and meta[-1]["url"].endswith("/messages") and all(call["held"] == 0 for call in meta)
    assert (checkouts, round_trips) <= HANDBACK_REPLY_BUDGET, (checkouts, round_trips)


# (pool checkouts, round trips at most) of the website chat's database steps. Each is one transaction (or one
# autocommit read) on one connection. record: BEGIN, upsert, history import (new chat), the message, the conversation
# update, the enquiry reopen check, COMMIT; deliver: BEGIN, lock, insert, update, COMMIT; updates: one statement.
# updates: the site lookup and the read, one connection each, no transaction (every pooled checkout costs a liveness
# round trip, measured 2 per read); history cursor: the one read added to GET /history.
WEB_BUDGETS = {"record": (1, 9), "deliver": (1, 6), "updates": (2, 4), "history cursor": (1, 2)}


def test_the_website_chat_steps_are_short_and_hold_nothing_during_the_answer(app, meta, world_, world, monkeypatch):
    from inbox import repository as inbox_repository
    from inbox import web as inbox_web

    key = world_["conversation"]["domain_key"]
    with db_pool.get_connection() as conn:
        address = conn.execute("SELECT address FROM domains WHERE key = %s", (key,)).fetchone()[0]
    held_during_answer = []

    def answer(text, session_id, request_type, domain):
        held_during_answer.append(db_pool.held_connections())
        return "Budget answer"

    monkeypatch.setattr("api.chat.get_bot_response", answer)
    session_id = str(uuid.uuid4())
    world.sessions.append(session_id)
    try:
        response = app.test_client().post(
            "/chat",
            json={"input": "Hello", "session_id": session_id, "request_type": "sales"},
            headers={"Origin": f"http://{address}"},
        )
        assert response.status_code == 200 and held_during_answer == [0]

        trips = RoundTrips(monkeypatch)
        db_pool.max_borrow_depth_seen = 0
        seen = {}
        for label, session in (("record", str(uuid.uuid4())), ("record", session_id)):
            world.sessions.append(session)
            before, trips.count = _acquisitions(), 0
            inbound = inbox_web.record_visitor_message(session, key, "Hello again")
            seen[label] = (_acquisitions() - before, trips.count)
            assert seen[label] <= WEB_BUDGETS[label], (label, seen[label])
        before, trips.count = _acquisitions(), 0
        assert inbox_web.deliver(inbound, "Budget answer") is not None
        seen["deliver"] = (_acquisitions() - before, trips.count)
        before, trips.count = _acquisitions(), 0
        poll = app.test_client().get(
            f"/chat/updates?session_id={session_id}&after=0", headers={"Origin": f"http://{address}"}
        )
        seen["updates"] = (_acquisitions() - before, trips.count)
        assert poll.status_code == 200 and poll.get_json()["active"] is True
        before, trips.count = _acquisitions(), 0
        inbox_repository.web_last_out_id(session_id)
        seen["history cursor"] = (_acquisitions() - before, trips.count)
        over = {n: v for n, v in seen.items() if v > WEB_BUDGETS[n]}
        assert not over, f"(checkouts, round trips) over budget {WEB_BUDGETS}: {over}; all: {seen}"
        assert db_pool.max_borrow_depth_seen == 1
    finally:
        with db_pool.get_connection() as conn:
            conn.execute("DELETE FROM wa_conversations WHERE session_id = ANY(%s)", (world.sessions,))


# (pool checkouts, round trips at most) of the Overview endpoints. Measured: see the assertion message.
ENQUIRY_BUDGETS = {"list": 5, "stats": 5, "events": 6, "patch": 16, "bulk": 14}


def test_the_overview_requests_take_one_connection_and_few_round_trips(app, meta, world_, world, monkeypatch):
    from inbox import repository as inbox_repository

    key = world_["conversation"]["domain_key"]
    session_id = world.lead(key, "Budget Lead")
    inbox_repository.record_web_exchange(session_id, key, "What is the price?", "It is 20.", 1.0)
    http = app.test_client()
    headers = {"X-CSRF-Token": sign_in(http, world_["user"]["email"])}
    trips = RoundTrips(monkeypatch)
    requests = {
        "list": lambda: http.get("/api/overview/enquiries?limit=30"),
        "stats": lambda: http.get("/api/overview/stats"),
        "events": lambda: http.get(f"/api/enquiries/{session_id}/events"),
        "patch": lambda: http.patch(
            f"/api/enquiries/{session_id}", json={"state": "archived", "notes": "n"}, headers=headers
        ),
        "bulk": lambda: http.post("/api/enquiries/bulk", json={"ids": [session_id], "action": "open"}, headers=headers),
    }
    seen = {}
    for name, call in requests.items():
        before, trips.count = _acquisitions(), 0
        response = call()
        assert response.status_code == 200, (name, response.get_json())
        seen[name] = (_acquisitions() - before, trips.count)
    try:
        over = {n: seen[n] for n in ENQUIRY_BUDGETS if seen[n][0] > 1 or seen[n][1] > ENQUIRY_BUDGETS[n]}
        assert not over, f"(checkouts, round trips) over budget {ENQUIRY_BUDGETS}: {over}; all: {seen}"
    finally:
        with db_pool.get_connection() as conn:
            conn.execute("DELETE FROM wa_conversations WHERE session_id = %s", (session_id,))
            conn.execute("DELETE FROM enquiry_events WHERE session_id = %s", (session_id,))
