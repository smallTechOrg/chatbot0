"""POST /api/inbox/conversations/<id>/template and POST /api/inbox/conversations (start a chat): takeover,
window, authorization, Meta refusals with plain-words hints (fake Graph, real Postgres)."""

import uuid

import pytest
from conftest import sign_in

from core import config, crypto, db_pool
from inbox import repository
from whatsapp import client, outreach
from whatsapp.client import GraphResult
from whatsapp.input import SEND_HINTS

BASE = "/api/inbox"
TEMPLATES = [
    {
        "name": "order_update",
        "language": "en",
        "status": "APPROVED",
        "category": "UTILITY",
        "components": [{"type": "BODY", "text": "Hi {{1}}, your order is ready."}],
    },
    {"name": "pending_one", "language": "en", "status": "PENDING", "components": [{"type": "BODY", "text": "Hi"}]},
]


@pytest.fixture(autouse=True)
def graph(monkeypatch):
    monkeypatch.setattr(config, "CHATBOT0_SECRET_KEY", "unit-test-secret-key")
    outreach.clear_cache()
    state = {"sent": [], "result": None, "texts": []}

    def fake_list(waba_id, token):
        return GraphResult(True, {"data": TEMPLATES})

    def fake_send(pnid, token, to, name, language, components):
        state["sent"].append({"pnid": pnid, "to": to, "name": name, "language": language, "components": components})
        return state["result"] or GraphResult(True, {"messages": [{"id": f"wamid.{uuid.uuid4().hex}"}]})

    monkeypatch.setattr(client, "list_templates", fake_list)
    monkeypatch.setattr(client, "send_template", fake_send)
    monkeypatch.setattr(client, "send_text", lambda *a, **k: state["texts"].append(a))
    return state


def credentials(connection: dict) -> dict:
    with db_pool.get_connection() as conn:
        conn.execute(
            "UPDATE whatsapp_connections SET access_token_enc = %s, app_secret_enc = %s, waba_id = '1100' "
            "WHERE id = %s",
            (crypto.encrypt("EAAtoken"), crypto.encrypt("secret"), connection["id"]),
        )
    return connection


@pytest.fixture
def setup(inbox_world, world):
    a, b = inbox_world.tenant("A"), inbox_world.tenant("B")
    off = inbox_world.tenant("Off", enabled=False)
    return {
        "a": a,
        "b": b,
        "conn_a": credentials(inbox_world.connection(a["key"], "+91 91878 78068")),
        "conn_b": credentials(inbox_world.connection(b["key"])),
        "asha": inbox_world.user(a["id"], "asha@tpl-test.invalid", display_name="Asha K"),
        "bela": inbox_world.user(b["id"], "bela@tpl-test.invalid", display_name="Bela"),
        "off": inbox_world.user(off["id"], "off@tpl-test.invalid"),
        "root": inbox_world.user(a["id"], "root@tpl-test.invalid", display_name="Root", admin=True),
    }


def as_user(app, user):
    http = app.test_client()
    return http, {"X-CSRF-Token": sign_in(http, user["email"])}


def chat(inbox_world, world, connection, **kwargs):
    conversation = inbox_world.conversation(connection, **kwargs)
    world.sessions.append(conversation["session_id"])
    return conversation


PAYLOAD = {"template": "order_update", "language": "en", "body_params": ["Asha"], "header_params": []}


def test_template_outside_window_takes_over_and_records(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"], wa_id="919876543210")
    inbox_world.backdate_inbound(conv["id"], 30)
    http, csrf = as_user(app, setup["asha"])
    resp = http.post(f"{BASE}/conversations/{conv['id']}/template", json=PAYLOAD, headers=csrf)
    assert resp.status_code == 201
    data = resp.get_json()
    assert data["conversation"]["mode"] == "human"
    assert data["message"]["kind"] == "template" and data["message"]["template_name"] == "order_update"
    assert data["message"]["body"] == "Hi Asha, your order is ready."
    assert data["message"]["status"] == "accepted" and data["message"]["sender_name"] == "Asha K"
    assert graph["sent"][0]["to"] == "919876543210" and graph["sent"][0]["pnid"] == setup["conn_a"]["phone_number_id"]
    # a later delivered webhook updates it
    wamid = repository.get_message(data["message"]["id"])["wa_message_id"]
    assert wamid
    # the window stays closed
    again = http.post(f"{BASE}/conversations/{conv['id']}/messages", json={"text": "hi"}, headers=csrf)
    assert again.status_code == 409 and again.get_json()["code"] == "window_closed"


def test_template_inside_window_also_allowed(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    http, csrf = as_user(app, setup["asha"])
    assert http.post(f"{BASE}/conversations/{conv['id']}/template", json=PAYLOAD, headers=csrf).status_code == 201


@pytest.mark.parametrize(
    "change,error",
    [
        ({"template": "nope"}, "No template"),
        ({"template": "pending_one"}, "not APPROVED"),
        ({"body_params": []}, "needs 1 body value"),
        ({"template": ""}, "Choose a template."),
        ({"body_params": "x"}, "must be a list"),
    ],
)
def test_bad_template_requests_send_nothing_and_do_not_take_over(app, setup, graph, inbox_world, world, change, error):
    conv = chat(inbox_world, world, setup["conn_a"])
    http, csrf = as_user(app, setup["asha"])
    resp = http.post(f"{BASE}/conversations/{conv['id']}/template", json={**PAYLOAD, **change}, headers=csrf)
    assert resp.status_code in (400, 404) and error in resp.get_json()["error"]
    assert graph["sent"] == []
    assert repository.get_conversation(conv["id"])["mode"] == "bot"
    assert len(repository.thread(conv["id"], None, 10)) == 1


def test_meta_refusal_is_201_failed_with_hint(app, setup, graph, inbox_world, world):
    graph["result"] = GraphResult(False, None, "(#131049) not delivered", 131049)
    conv = chat(inbox_world, world, setup["conn_a"])
    http, csrf = as_user(app, setup["asha"])
    resp = http.post(f"{BASE}/conversations/{conv['id']}/template", json=PAYLOAD, headers=csrf)
    assert resp.status_code == 201
    message = resp.get_json()["message"]
    assert message["status"] == "failed" and message["error_code"] == 131049
    assert message["hint"] == SEND_HINTS[131049] and "marketing" in message["hint"]
    assert resp.get_json()["conversation"]["last_outbound_failed"] is True


def test_authorization(app, setup, graph, inbox_world, world):
    theirs = chat(inbox_world, world, setup["conn_b"])
    http, csrf = as_user(app, setup["asha"])
    resp = http.post(f"{BASE}/conversations/{theirs['id']}/template", json=PAYLOAD, headers=csrf)
    assert resp.status_code == 404 and resp.get_json()["error"] == "No such chat."
    resp = http.post(
        f"{BASE}/conversations",
        json={**PAYLOAD, "connection_id": setup["conn_b"]["id"], "to": "919000000009"},
        headers=csrf,
    )
    assert resp.status_code == 403
    assert graph["sent"] == []
    assert repository.get_conversation(theirs["id"])["mode"] == "bot"
    # anonymous / no csrf
    anon = app.test_client()
    assert anon.post(f"{BASE}/conversations", json={}).status_code == 401
    assert http.post(f"{BASE}/conversations", json={}).status_code == 403
    # an inactive tenant is read-only
    off, off_csrf = as_user(app, setup["off"])
    assert off.post(f"{BASE}/conversations", json={}, headers=off_csrf).status_code == 403
    # an admin may send from any number
    root, root_csrf = as_user(app, setup["root"])
    assert (
        root.post(f"{BASE}/conversations/{theirs['id']}/template", json=PAYLOAD, headers=root_csrf).status_code == 201
    )


def test_start_chat_creates_human_chat_once(app, setup, graph):
    http, csrf = as_user(app, setup["asha"])
    body = {**PAYLOAD, "connection_id": setup["conn_a"]["id"], "to": "+91 98765-43211"}
    resp = http.post(f"{BASE}/conversations", json=body, headers=csrf)
    assert resp.status_code == 201
    data = resp.get_json()
    cid = data["conversation"]["id"]
    assert data["conversation"]["mode"] == "human" and data["conversation"]["wa_id"] == "919876543211"
    assert data["message"]["body"] == "Hi Asha, your order is ready."
    thread = http.get(f"{BASE}/conversations/{cid}").get_json()["messages"]
    assert any(m["direction"] == "event" and m["body"] == "Asha K started this chat" for m in thread)
    again = http.post(f"{BASE}/conversations", json=body, headers=csrf)
    assert again.status_code == 200 and again.get_json()["conversation"]["id"] == cid
    assert len(graph["sent"]) == 2
    with db_pool.get_connection() as conn:
        conn.execute("DELETE FROM wa_conversations WHERE id = %s", (cid,))


def test_start_chat_validation_leaves_no_chat(app, setup, graph):
    http, csrf = as_user(app, setup["asha"])
    base = {**PAYLOAD, "connection_id": setup["conn_a"]["id"], "to": "919876543212"}
    for change, status in (
        ({"to": "12"}, 400),
        ({"connection_id": "nope"}, 400),
        ({"connection_id": str(uuid.uuid4())}, 404),
        ({"template": "nope"}, 404),
        ({"body_params": []}, 400),
    ):
        assert http.post(f"{BASE}/conversations", json={**base, **change}, headers=csrf).status_code == status, change
    assert graph["sent"] == []
    assert repository.find_conversation(setup["conn_a"]["phone_number_id"], "919876543212") is None


def test_start_chat_refused_by_meta_is_recorded_failed(app, setup, graph):
    graph["result"] = GraphResult(False, None, "(#132001) template missing", 132001)
    http, csrf = as_user(app, setup["asha"])
    resp = http.post(
        f"{BASE}/conversations",
        json={**PAYLOAD, "connection_id": setup["conn_a"]["id"], "to": "919876543213"},
        headers=csrf,
    )
    assert resp.status_code == 201
    assert resp.get_json()["message"]["status"] == "failed" and resp.get_json()["message"]["error_code"] == 132001
    with db_pool.get_connection() as conn:
        conn.execute("DELETE FROM wa_conversations WHERE id = %s", (resp.get_json()["conversation"]["id"],))


# -- SMA-244: the customer's real WhatsApp ID (Meta's `contacts[0].wa_id`) is the chat's key ---------------------


def meta_answer(wa_id: str, typed: str) -> GraphResult:
    return GraphResult(
        True, {"messages": [{"id": f"wamid.{uuid.uuid4().hex}"}], "contacts": [{"input": typed, "wa_id": wa_id}]}
    )


def reply_from(connection: dict, wa_id: str, text: str = "yes please"):
    """The customer's reply as the webhook delivers it: `from` is the full WhatsApp ID."""
    return repository.record_inbound(connection, wa_id, None, f"wamid.{uuid.uuid4().hex}", "text", text)


def test_start_chat_uses_metas_wa_id_so_the_reply_lands_in_the_same_chat(app, setup, graph):
    from whatsapp.service import session_id_for

    conn = setup["conn_a"]
    graph["result"] = meta_answer("919876543299", "9876543299")
    http, csrf = as_user(app, setup["asha"])
    resp = http.post(
        f"{BASE}/conversations", json={**PAYLOAD, "connection_id": conn["id"], "to": "9876543299"}, headers=csrf
    )
    assert resp.status_code == 201
    data = resp.get_json()
    cid = data["conversation"]["id"]
    try:
        assert data["conversation"]["wa_id"] == "919876543299"
        assert repository.find_conversation(conn["phone_number_id"], "9876543299") is None
        assert repository.get_conversation(cid)["session_id"] == session_id_for(conn["phone_number_id"], "919876543299")
        inbound = reply_from(conn, "919876543299")
        assert inbound.conversation_id == cid
        thread = http.get(f"{BASE}/conversations/{cid}").get_json()["messages"]
        assert [m["kind"] for m in thread if m["direction"] != "event"] == ["template", "text"]
        # the history, the lead and the outbound log use the real ID too
        with db_pool.get_connection() as c:
            outbound = c.execute('SELECT "to" FROM whatsapp_outbound WHERE connection_id = %s', (conn["id"],))
            assert ("919876543299",) in outbound.fetchall()
    finally:
        with db_pool.get_connection() as c:
            c.execute("DELETE FROM wa_conversations WHERE id = %s", (cid,))


def test_start_chat_with_metas_wa_id_of_an_existing_chat_merges_into_it(app, setup, graph, inbox_world, world):
    conn = setup["conn_a"]
    existing = chat(inbox_world, world, conn, wa_id="919876543288")
    graph["result"] = meta_answer("919876543288", "9876543288")
    http, csrf = as_user(app, setup["asha"])
    resp = http.post(
        f"{BASE}/conversations", json={**PAYLOAD, "connection_id": conn["id"], "to": "9876543288"}, headers=csrf
    )
    assert resp.status_code == 200  # it was an existing chat, not a new one
    data = resp.get_json()
    assert data["conversation"]["id"] == existing["id"] and data["conversation"]["mode"] == "human"
    assert data["message"]["kind"] == "template"
    assert repository.find_conversation(conn["phone_number_id"], "9876543288") is None
    with db_pool.get_connection() as c:
        count = c.execute(
            "SELECT count(*) FROM wa_conversations "
            "WHERE phone_number_id = %s AND wa_id IN ('9876543288', '919876543288')",
            (conn["phone_number_id"],),
        ).fetchone()[0]
    assert count == 1


def test_template_into_a_chat_follows_metas_wa_id(app, setup, graph, inbox_world, world):
    conn = setup["conn_a"]
    conv = chat(inbox_world, world, conn, wa_id="9876543277")
    graph["result"] = meta_answer("919876543277", "9876543277")
    http, csrf = as_user(app, setup["asha"])
    resp = http.post(f"{BASE}/conversations/{conv['id']}/template", json=PAYLOAD, headers=csrf)
    assert resp.status_code == 201
    assert resp.get_json()["conversation"]["id"] == conv["id"]
    assert repository.get_conversation(conv["id"])["wa_id"] == "919876543277"
    assert reply_from(conn, "919876543277").conversation_id == conv["id"]
    world.sessions.append(repository.get_conversation(conv["id"])["session_id"])


def test_start_chat_is_unchanged_when_metas_wa_id_equals_the_typed_number(app, setup, graph):
    conn = setup["conn_a"]
    graph["result"] = meta_answer("919876543266", "919876543266")
    http, csrf = as_user(app, setup["asha"])
    resp = http.post(
        f"{BASE}/conversations", json={**PAYLOAD, "connection_id": conn["id"], "to": "+91 98765 43266"}, headers=csrf
    )
    assert resp.status_code == 201
    cid = resp.get_json()["conversation"]["id"]
    try:
        assert resp.get_json()["conversation"]["wa_id"] == "919876543266"
        assert reply_from(conn, "919876543266").conversation_id == cid
    finally:
        with db_pool.get_connection() as c:
            c.execute("DELETE FROM wa_conversations WHERE id = %s", (cid,))
