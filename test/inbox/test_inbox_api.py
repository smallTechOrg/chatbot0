"""/api/inbox over HTTP: tenant isolation, paging, incremental changes, search, take over, hand back and the human
send (Graph stubbed, real Postgres)."""

import logging
import uuid

import pytest
from conftest import sign_in

from core import config, crypto, db_pool
from inbox import repository
from whatsapp import client
from whatsapp.client import GraphResult
from whatsapp.input import SEND_HINTS

BASE = "/api/inbox"


@pytest.fixture(autouse=True)
def graph(monkeypatch):
    """A fake Graph: records every send; `state["result"]` is what Meta answers."""
    monkeypatch.setattr(config, "CHATBOT0_SECRET_KEY", "unit-test-secret-key")
    state = {"sent": [], "result": None}

    def fake_send(phone_number_id, token, to, body):
        state["sent"].append({"phone_number_id": phone_number_id, "token": token, "to": to, "body": body})
        return state["result"] or GraphResult(True, {"messages": [{"id": f"wamid.{uuid.uuid4().hex}"}]})

    monkeypatch.setattr(client, "send_text", fake_send)
    return state


def credentials(connection: dict) -> dict:
    """Give the fake connection real (encrypted) credentials so a send can decrypt them."""
    with db_pool.get_connection() as conn:
        conn.execute(
            "UPDATE whatsapp_connections SET access_token_enc = %s, app_secret_enc = %s WHERE id = %s",
            (crypto.encrypt("EAAtoken"), crypto.encrypt("secret"), connection["id"]),
        )
    return connection


@pytest.fixture
def setup(inbox_world, world):
    a, b = inbox_world.tenant("A"), inbox_world.tenant("B")
    conn_a = credentials(inbox_world.connection(a["key"], "+91 91878 78068"))
    conn_b = credentials(inbox_world.connection(b["key"]))
    asha = inbox_world.user(a["id"], "asha@inbox-test.invalid", display_name="Asha K")
    ravi = inbox_world.user(a["id"], "ravi@inbox-test.invalid", display_name="Ravi P")
    bela = inbox_world.user(b["id"], "bela@inbox-test.invalid", display_name="Bela")
    root = inbox_world.user(a["id"], "root@inbox-test.invalid", display_name="Root", admin=True)
    return {"a": a, "b": b, "conn_a": conn_a, "conn_b": conn_b, "asha": asha, "ravi": ravi, "bela": bela, "root": root}


def as_user(app, user):
    client_ = app.test_client()
    return client_, {"X-CSRF-Token": sign_in(client_, user["email"])}


def chat(inbox_world, world, connection, **kwargs):
    conversation = inbox_world.conversation(connection, **kwargs)
    world.sessions.append(conversation["session_id"])
    return conversation


def test_requires_sign_in_and_csrf(app, setup, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    anonymous = app.test_client()
    assert anonymous.get(f"{BASE}/conversations").status_code == 401
    assert anonymous.post(f"{BASE}/conversations/{conv['id']}/takeover", json={}).status_code == 401
    http, csrf = as_user(app, setup["asha"])
    assert http.post(f"{BASE}/conversations/{conv['id']}/takeover", json={"reason": "button"}).status_code == 403
    assert repository.get_conversation(conv["id"])["mode"] == "bot"
    assert (
        http.post(f"{BASE}/conversations/{conv['id']}/takeover", json={"reason": "button"}, headers=csrf).status_code
        == 200
    )


def test_list_shape_and_preview(app, setup, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"], wa_id="919876543210", name="Asha", text="Thanks!")
    http, _ = as_user(app, setup["asha"])
    data = http.get(f"{BASE}/conversations").get_json()
    first = data["conversations"][0]
    assert first["id"] == conv["id"]
    assert first["last_message_preview"] == "Thanks!"
    assert first["last_message_sender"] == "customer"
    assert first["display_name"] == "Asha"
    assert first["business_number"] == "+91 91878 78068"
    assert first["tenant_name"].startswith("A-")
    assert first["mode"] == "bot" and first["mode_changed_by_name"] is None
    assert first["window_closes_at"] > first["last_inbound_at"]
    assert data["next_cursor"] is None and isinstance(data["since"], str)
    thread = http.get(f"{BASE}/conversations/{conv['id']}").get_json()
    assert [m["body"] for m in thread["messages"]] == ["Thanks!"]
    assert thread["messages"][0]["status"] == "received" and thread["messages"][0]["direction"] == "in"
    assert thread["has_more"] is False


def test_display_name_falls_back_to_number(app, setup, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"], wa_id="919000000001", name=None)
    http, _ = as_user(app, setup["asha"])
    assert http.get(f"{BASE}/conversations/{conv['id']}").get_json()["conversation"]["display_name"] == "+919000000001"


def test_tenant_isolation_and_admin(app, setup, inbox_world, world):
    mine = chat(inbox_world, world, setup["conn_a"])
    theirs = chat(inbox_world, world, setup["conn_b"])
    http, csrf = as_user(app, setup["asha"])
    ids = [c["id"] for c in http.get(f"{BASE}/conversations").get_json()["conversations"]]
    assert mine["id"] in ids and theirs["id"] not in ids
    for method, path, kwargs in [
        ("get", f"/conversations/{theirs['id']}", {}),
        ("get", f"/conversations/{theirs['id']}/messages?before=999999999", {}),
        ("get", f"/conversations/{theirs['id']}/changes?since=x", {}),
        ("post", f"/conversations/{theirs['id']}/takeover", {"json": {"reason": "button"}, "headers": csrf}),
        ("post", f"/conversations/{theirs['id']}/handback", {"json": {}, "headers": csrf}),
        ("post", f"/conversations/{theirs['id']}/messages", {"json": {"text": "hi"}, "headers": csrf}),
    ]:
        resp = getattr(http, method)(BASE + path, **kwargs)
        assert resp.status_code == 404, path
        assert resp.get_json() == {"success": False, "error": "No such chat."}
    assert http.get(f"{BASE}/conversations/999999999").status_code == 404
    assert repository.get_conversation(theirs["id"])["mode"] == "bot"
    # a tenant user cannot widen the scope with tenant_id
    scoped = http.get(f"{BASE}/conversations?tenant_id={setup['b']['id']}").get_json()["conversations"]
    assert theirs["id"] not in [c["id"] for c in scoped]

    admin, _ = as_user(app, setup["root"])
    assert admin.get(f"{BASE}/conversations/{theirs['id']}").status_code == 200
    all_ids = [c["id"] for c in admin.get(f"{BASE}/conversations?limit=50").get_json()["conversations"]]
    assert theirs["id"] in all_ids
    only_b = admin.get(f"{BASE}/conversations?tenant_id={setup['b']['id']}").get_json()["conversations"]
    assert {c["tenant_id"] for c in only_b} == {setup["b"]["id"]}


def test_paging_120_chats_in_50_50_20(app, setup, inbox_world):
    ids = inbox_world.bulk_conversations(setup["conn_a"], 120)
    http, _ = as_user(app, setup["asha"])
    pages, cursor = [], None
    while True:
        url = f"{BASE}/conversations?limit=50" + (f"&cursor={cursor}" if cursor else "")
        data = http.get(url).get_json()
        pages.append(data["conversations"])
        cursor = data["next_cursor"]
        if cursor is None:
            break
    assert [len(p) for p in pages] == [50, 50, 20]
    seen = [c["id"] for p in pages for c in p]
    assert len(seen) == len(set(seen)) == 120 and set(seen) == set(ids)
    keys = [(c["last_message_at"], c["id"]) for p in pages for c in p]
    assert keys == sorted(keys, reverse=True)


def test_bad_parameters(app, setup):
    http, _ = as_user(app, setup["asha"])
    assert http.get(f"{BASE}/conversations?cursor=!!!").status_code == 400
    assert http.get(f"{BASE}/conversations?view=bogus").status_code == 400
    assert http.get(f"{BASE}/conversations?limit=abc").status_code == 400
    assert http.get(f"{BASE}/conversations/changes").status_code == 400
    assert http.get(f"{BASE}/conversations/changes?since=%25%25").status_code == 400
    assert len(http.get(f"{BASE}/conversations?limit=500").get_json()["conversations"]) <= 50


def test_changes_status_update_and_matches_false(app, setup, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"], name="Asha K")
    http, csrf = as_user(app, setup["asha"])
    since = http.get(f"{BASE}/conversations").get_json()["since"]
    http.post(f"{BASE}/conversations/{conv['id']}/takeover", json={"reason": "button"}, headers=csrf)
    inbox_world.inbound(conv, "need help")
    changed = http.get(f"{BASE}/conversations/changes?since={since}&view=needs_reply").get_json()
    row = next(c for c in changed["conversations"] if c["id"] == conv["id"])
    assert row["matches"] is True and row["needs_reply"] is True

    assert (
        http.post(f"{BASE}/conversations/{conv['id']}/messages", json={"text": "on it"}, headers=csrf).status_code
        == 201
    )
    changed = http.get(f"{BASE}/conversations/changes?since={changed['since']}&view=needs_reply").get_json()
    row = next(c for c in changed["conversations"] if c["id"] == conv["id"])
    assert row["matches"] is False and row["needs_reply"] is False

    # a status change after the cursor brings the chat back (and the thread's changes carry the message)
    thread_since = http.get(f"{BASE}/conversations/{conv['id']}").get_json()["since"]
    sent = next(
        m for m in http.get(f"{BASE}/conversations/{conv['id']}").get_json()["messages"] if m["sender"] == "human"
    )
    wa = repository.get_message(sent["id"])["wa_message_id"]
    assert repository.apply_status(wa, "delivered", None, None)
    thread = http.get(f"{BASE}/conversations/{conv['id']}/changes?since={thread_since}").get_json()
    assert [m["status"] for m in thread["messages"] if m["id"] == sent["id"]] == ["delivered"]
    assert thread["conversation"]["id"] == conv["id"] and isinstance(thread["since"], str)
    ids = [m["id"] for m in thread["messages"]]
    assert ids == sorted(ids)


def test_changes_respects_scope_filters(app, setup, inbox_world, world):
    mine = chat(inbox_world, world, setup["conn_a"])
    other = chat(inbox_world, world, setup["conn_b"])
    http, _ = as_user(app, setup["asha"])
    since = http.get(f"{BASE}/conversations").get_json()["since"]
    inbox_world.inbound(mine, "again")
    inbox_world.inbound(other, "again")
    ids = [c["id"] for c in http.get(f"{BASE}/conversations/changes?since={since}").get_json()["conversations"]]
    assert mine["id"] in ids and other["id"] not in ids
    wrong = http.get(f"{BASE}/conversations/changes?since={since}&connection_id=nope").get_json()["conversations"]
    assert wrong == []


def test_search(app, setup, inbox_world, world):
    asha = chat(inbox_world, world, setup["conn_a"], wa_id="919876543210", name="Asha K")
    chat(inbox_world, world, setup["conn_a"], wa_id="919111111111", name="Bhaskar")
    http, _ = as_user(app, setup["asha"])

    def found(q):
        resp = http.get(f"{BASE}/conversations", query_string={"q": q})
        assert resp.status_code == 200
        return [c["id"] for c in resp.get_json()["conversations"]]

    assert found("asha") == [asha["id"]]
    assert found("3210") == [asha["id"]]
    assert found("+91 98765") == [asha["id"]]
    assert found("100%") == []
    assert found("_") == []
    assert len(found("")) == 2
    assert found("x" * 300) == []


def test_filters_and_view_mine(app, setup, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    chat(inbox_world, world, setup["conn_a"])
    http, csrf = as_user(app, setup["asha"])
    http.post(f"{BASE}/conversations/{conv['id']}/takeover", json={"reason": "button"}, headers=csrf)
    mine = http.get(f"{BASE}/conversations?view=mine").get_json()["conversations"]
    assert [c["id"] for c in mine] == [conv["id"]]
    ravi, _ = as_user(app, setup["ravi"])
    assert ravi.get(f"{BASE}/conversations?view=mine").get_json()["conversations"] == []
    by_site = http.get(f"{BASE}/conversations?domain={setup['a']['key']}").get_json()["conversations"]
    assert len(by_site) == 2
    assert http.get(f"{BASE}/conversations?domain={setup['b']['key']}").get_json()["conversations"] == []
    by_number = http.get(f"{BASE}/conversations?connection_id={setup['conn_a']['id']}").get_json()["conversations"]
    assert len(by_number) == 2

    options = http.get(f"{BASE}/filters").get_json()
    assert options["domain_keys"] == [setup["a"]["key"]]
    assert [c["id"] for c in options["connections"]] == [setup["conn_a"]["id"]]
    assert options["connections"][0]["business_number"] == "+91 91878 78068"
    assert set(options["connections"][0]) == {"id", "business_number", "verified_name", "domain_key"}


def test_thread_paging_with_before(app, setup, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"], text="m0")
    for i in range(1, 60):
        inbox_world.inbound(conv, f"m{i}")
    http, _ = as_user(app, setup["asha"])
    opened = http.get(f"{BASE}/conversations/{conv['id']}").get_json()
    bodies = [m["body"] for m in opened["messages"]]
    assert bodies == [f"m{i}" for i in range(10, 60)] and opened["has_more"] is True
    older = http.get(f"{BASE}/conversations/{conv['id']}/messages?before={opened['messages'][0]['id']}").get_json()
    assert [m["body"] for m in older["messages"]] == [f"m{i}" for i in range(10)] and older["has_more"] is False
    small = http.get(
        f"{BASE}/conversations/{conv['id']}/messages?before={opened['messages'][0]['id']}&limit=4"
    ).get_json()
    assert [m["body"] for m in small["messages"]] == ["m6", "m7", "m8", "m9"] and small["has_more"] is True
    assert http.get(f"{BASE}/conversations/{conv['id']}/messages").status_code == 400


def test_takeover_is_idempotent_and_handback(app, setup, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    http, csrf = as_user(app, setup["asha"])
    url = f"{BASE}/conversations/{conv['id']}"
    first = http.post(f"{url}/takeover", json={"reason": "typing"}, headers=csrf).get_json()
    assert first["changed"] is True
    assert first["conversation"]["mode"] == "human" and first["conversation"]["mode_changed_by_name"] == "Asha K"
    again = http.post(f"{url}/takeover", json={"reason": "button"}, headers=csrf).get_json()
    assert again["changed"] is False
    events = [m for m in http.get(url).get_json()["messages"] if m["direction"] == "event"]
    assert [e["body"] for e in events] == ["Asha K took over"] and events[0]["event"] == "takeover"
    assert repository.get_conversation(conv["id"])["mode_version"] == 1
    assert http.post(f"{url}/takeover", json={"reason": "nope"}, headers=csrf).status_code == 400

    with db_pool.get_connection() as c:
        c.execute("UPDATE wa_conversations SET handoff_requested_at = now() WHERE id = %s", (conv["id"],))
    back = http.post(f"{url}/handback", json={}, headers=csrf).get_json()
    assert back["changed"] is True and back["conversation"]["mode"] == "bot"
    assert back["conversation"]["handoff_requested_at"] is None
    assert http.post(f"{url}/handback", json={}, headers=csrf).get_json()["changed"] is False
    lines = [m["body"] for m in http.get(url).get_json()["messages"] if m["direction"] == "event"]
    assert lines == ["Asha K took over", "Asha K handed the chat back to the bot"]


def test_send_in_bot_mode_takes_over_first_and_sends_exact_text(app, setup, graph, inbox_world, world, caplog):
    conv = chat(inbox_world, world, setup["conn_a"], wa_id="919876543210")
    inbox_world.send_bot(conv, "bot hello")
    http, csrf = as_user(app, setup["asha"])
    with caplog.at_level(logging.INFO):
        resp = http.post(f"{BASE}/conversations/{conv['id']}/messages", json={"text": "  Hello there \n"}, headers=csrf)
    assert resp.status_code == 201
    data = resp.get_json()
    assert data["conversation"]["mode"] == "human"
    assert data["message"]["sender"] == "human" and data["message"]["sender_name"] == "Asha K"
    assert data["message"]["status"] == "accepted" and data["message"]["body"] == "Hello there"
    assert data["conversation"]["last_message_sender_name"] == "Asha K"
    assert len(graph["sent"]) == 1
    sent = graph["sent"][0]
    assert (sent["to"], sent["body"], sent["token"]) == ("919876543210", "Hello there", "EAAtoken")
    assert sent["phone_number_id"] == setup["conn_a"]["phone_number_id"]
    thread = http.get(f"{BASE}/conversations/{conv['id']}").get_json()["messages"]
    kinds = [(m["direction"], m["sender"], m["body"]) for m in thread]
    assert kinds.index(("event", "system", "Asha K took over")) < kinds.index(("out", "human", "Hello there"))
    assert ("out", "bot", "bot hello") in kinds

    # the bot remembers what the person said
    from chat.history import get_session_history

    tagged = [m for m in get_session_history(conv["session_id"]).messages if m.additional_kwargs.get("chatbot0_sender")]
    assert [(m.type, m.content, m.additional_kwargs["user_id"]) for m in tagged] == [
        ("ai", "Hello there", setup["asha"]["id"])
    ]
    assert tagged[0].additional_kwargs["chatbot0_sender"] == "human"
    assert tagged[0].additional_kwargs["sender_name"] == "Asha K"  # the bot is told who wrote it

    lines = [r.getMessage() for r in caplog.records if "[INBOX] action=send" in r.getMessage()]
    assert len(lines) == 1 and "outcome=sent" in lines[0] and f"conversation={conv['id']}" in lines[0]
    assert "latency_ms=" in lines[0] and "Hello" not in lines[0] and "919876543210" not in lines[0]


def test_two_users_reply_and_both_see_mine(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    asha, ac = as_user(app, setup["asha"])
    ravi, rc = as_user(app, setup["ravi"])
    asha.post(f"{BASE}/conversations/{conv['id']}/messages", json={"text": "one"}, headers=ac)
    ravi.post(f"{BASE}/conversations/{conv['id']}/messages", json={"text": "two"}, headers=rc)
    thread = asha.get(f"{BASE}/conversations/{conv['id']}").get_json()["messages"]
    assert [(m["body"], m["sender_name"]) for m in thread if m["sender"] == "human"] == [
        ("one", "Asha K"),
        ("two", "Ravi P"),
    ]
    for http in (asha, ravi):
        assert [c["id"] for c in http.get(f"{BASE}/conversations?view=mine").get_json()["conversations"]] == [
            conv["id"]
        ]
    assert len(graph["sent"]) == 2


def test_window_closed_sends_nothing(app, setup, graph, inbox_world, world, caplog):
    conv = chat(inbox_world, world, setup["conn_a"])
    inbox_world.backdate_inbound(conv["id"], 25)
    http, csrf = as_user(app, setup["asha"])
    resp = http.post(f"{BASE}/conversations/{conv['id']}/messages", json={"text": "hi"}, headers=csrf)
    assert resp.status_code == 409
    assert resp.get_json() == {
        "success": False,
        "error": "The 24-hour window is closed. Only an approved template can be sent.",
        "code": "window_closed",
    }
    assert graph["sent"] == []
    current = repository.get_conversation(conv["id"])
    assert current["mode"] == "bot" and len(repository.thread(conv["id"], None, 10)) == 1

    inbox_world.backdate_inbound(conv["id"], 23.99)  # inside the 60 s margin: 24h - 60s = 23.983h
    assert (
        http.post(f"{BASE}/conversations/{conv['id']}/messages", json={"text": "hi"}, headers=csrf).status_code == 409
    )
    inbox_world.backdate_inbound(conv["id"], 23.9)
    assert (
        http.post(f"{BASE}/conversations/{conv['id']}/messages", json={"text": "hi"}, headers=csrf).status_code == 201
    )


def test_message_validation(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    http, csrf = as_user(app, setup["asha"])
    url = f"{BASE}/conversations/{conv['id']}/messages"
    for payload in ({}, {"text": "   "}, {"text": 5}):
        resp = http.post(url, json=payload, headers=csrf)
        assert resp.status_code == 400 and resp.get_json()["error"] == "Type a message."
    resp = http.post(url, json={"text": "x" * 4097}, headers=csrf)
    assert resp.status_code == 400 and resp.get_json()["error"] == "A message can be at most 4096 characters."
    assert http.post(url, json={"text": "x" * 4096}, headers=csrf).status_code == 201
    assert len(graph["sent"]) == 1


def test_no_connection(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_b"])
    other = chat(inbox_world, world, setup["conn_a"])
    with db_pool.get_connection() as c:
        c.execute(
            "UPDATE whatsapp_connections SET access_token_enc = 'garbage' WHERE id = %s", (setup["conn_b"]["id"],)
        )
        c.execute("UPDATE wa_conversations SET connection_id = 'gone' WHERE id = %s", (other["id"],))
    for chat_id, user in ((conv["id"], setup["bela"]), (other["id"], setup["asha"])):
        http, csrf = as_user(app, user)
        resp = http.post(f"{BASE}/conversations/{chat_id}/messages", json={"text": "hi"}, headers=csrf)
        assert resp.status_code == 409 and resp.get_json()["code"] == "no_connection"
        assert repository.get_conversation(chat_id)["mode"] == "bot"
    assert graph["sent"] == []


def test_meta_refusal_is_201_failed_with_hint(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    graph["result"] = GraphResult(False, error="HTTP 400: Re-engagement message (code 131047)", code=131047)
    http, csrf = as_user(app, setup["asha"])
    resp = http.post(f"{BASE}/conversations/{conv['id']}/messages", json={"text": "hello"}, headers=csrf)
    assert resp.status_code == 201
    message = resp.get_json()["message"]
    assert message["status"] == "failed" and message["error_code"] == 131047
    assert "131047" in message["error"] and message["hint"] == SEND_HINTS[131047]
    assert resp.get_json()["conversation"]["last_outbound_failed"] is True
    from chat.history import get_session_history

    assert not [
        m for m in get_session_history(conv["session_id"]).messages if m.additional_kwargs.get("chatbot0_sender")
    ]
    thread = http.get(f"{BASE}/conversations/{conv['id']}").get_json()["messages"]
    assert [m["hint"] for m in thread if m["sender"] == "human"] == [SEND_HINTS[131047]]


def test_token_error_flags_the_connection(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    graph["result"] = GraphResult(False, error="HTTP 401: bad EAAtoken (code 190)", code=190)
    http, csrf = as_user(app, setup["asha"])
    resp = http.post(f"{BASE}/conversations/{conv['id']}/messages", json={"text": "hello"}, headers=csrf)
    assert resp.status_code == 201 and resp.get_json()["message"]["status"] == "failed"
    assert "EAAtoken" not in resp.get_json()["message"]["error"]
    with db_pool.get_connection() as c:
        status = c.execute(
            "SELECT status FROM whatsapp_connections WHERE id = %s", (setup["conn_a"]["id"],)
        ).fetchone()[0]
    assert status == "needs_attention"


def test_disabled_tenant_reads_but_cannot_write(app, inbox_world, world):
    off = inbox_world.tenant("Off", enabled=False)
    connection = credentials(inbox_world.connection(off["key"]))
    user = inbox_world.user(off["id"], display_name="Off User")
    conv = chat(inbox_world, world, connection)
    http, csrf = as_user(app, user)
    assert http.get(f"{BASE}/conversations/{conv['id']}").status_code == 200
    for path, payload in (("takeover", {"reason": "button"}), ("handback", {}), ("messages", {"text": "hi"})):
        resp = http.post(f"{BASE}/conversations/{conv['id']}/{path}", json=payload, headers=csrf)
        assert resp.status_code == 403, path
    assert repository.get_conversation(conv["id"])["mode"] == "bot"


def test_error_json_carries_code_only_when_present(app, setup, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    http, csrf = as_user(app, setup["asha"])
    assert "code" not in http.get(f"{BASE}/conversations/0").get_json()
    inbox_world.backdate_inbound(conv["id"], 30)
    assert (
        http.post(f"{BASE}/conversations/{conv['id']}/messages", json={"text": "x"}, headers=csrf).get_json()["code"]
        == "window_closed"
    )


def _token(payload) -> str:
    """A since / cursor string as the API builds them, for any payload."""
    import base64
    import json

    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")


def test_out_of_range_parameters_are_a_400_not_a_500(app, setup, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    http, _ = as_user(app, setup["asha"])
    cid = conv["id"]
    year_1, year_9999 = _token("0001-01-01T00:00:00+00:00"), _token("9999-12-31T23:59:59+00:00")
    overflow = _token("0001-01-01T00:00:00+14:00")  # converting to UTC leaves the datetime range
    absurd = _token("1900-01-01T00:00:00+00:00")
    bad_cursors = [
        _token(["0001-01-01T00:00:00+00:00", 5]),
        _token(["9999-12-31T23:59:59+00:00", 5]),
        _token(["2026-01-01T00:00:00+00:00", 99999999999999999999]),
        _token(["2026-01-01T00:00:00+00:00", -1]),
        _token(["2026-01-01T00:00:00+00:00", True]),
        _token(["2026-01-01T00:00:00+00:00", 1.5]),
        _token(["2026-01-01T00:00:00+00:00"]),
        _token({"a": 1}),
    ]
    urls = [
        f"/conversations/{cid}/messages?before={b}" for b in ("99999999999999999999", "-1", "0", "9223372036854775808")
    ]
    urls += [f"/conversations/changes?since={t}" for t in (year_1, year_9999, overflow, absurd)]
    urls += [f"/conversations/{cid}/changes?since={t}" for t in (year_1, year_9999, overflow, absurd)]
    urls += [f"/conversations?cursor={t}" for t in (year_1, year_9999, overflow, *bad_cursors)]
    for path in urls:
        resp = http.get(BASE + path)
        assert resp.status_code == 400, path
        assert resp.get_json()["error"] in {"Invalid before.", "Invalid since.", "Invalid cursor."}, path

    # a conversation id beyond BIGINT cannot exist: 404, not a database error
    for path in ("/conversations/99999999999999999999", "/conversations/99999999999999999999/changes?since=x"):
        assert http.get(BASE + path).status_code == 404


def test_in_range_values_still_work(app, setup, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    http, _ = as_user(app, setup["asha"])
    listed = http.get(f"{BASE}/conversations").get_json()
    assert http.get(f"{BASE}/conversations/changes?since={listed['since']}").status_code == 200
    assert http.get(f"{BASE}/conversations/{conv['id']}/messages?before=9223372036854775807").status_code == 200
