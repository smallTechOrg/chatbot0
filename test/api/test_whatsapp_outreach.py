"""Template outreach: /api/whatsapp/connections/<id>/templates, /send-template, /outbound, and the status webhook."""

import hashlib
import hmac
import json
import logging
import uuid

import pytest
from conftest import sign_in

from chat.history import get_session_history, read_history
from core import config, db_pool
from whatsapp import outreach, repository
from whatsapp.client import GraphResult
from whatsapp.service import session_id_for

TOKEN, SECRET = "EAAsecret-token-9876", "outreach-app-secret"
TO = "919876543210"

META_TEMPLATES = [
    {
        "name": "order_update",
        "language": "en",
        "status": "APPROVED",
        "category": "UTILITY",
        "components": [
            {"type": "HEADER", "format": "TEXT", "text": "Hi {{1}}"},
            {"type": "BODY", "text": "Your order {{1}} ships on {{2}}."},
            {"type": "FOOTER", "text": "Thanks"},
        ],
    },
    {"name": "welcome", "language": "en", "status": "APPROVED", "components": [{"type": "BODY", "text": "Welcome!"}]},
    {"name": "pending_one", "language": "en", "status": "PENDING", "components": [{"type": "BODY", "text": "Hi"}]},
    {
        "name": "enquiry_followup",
        "language": "en",
        "status": "APPROVED",
        "category": "UTILITY",
        "parameter_format": "NAMED",
        "components": [
            {"type": "HEADER", "format": "TEXT", "text": "Hello {{name}}"},
            {"type": "BODY", "text": "About your {{enquiry}}: we will call {{name}} soon."},
        ],
    },
    {
        "name": "mixed_one",
        "language": "en",
        "status": "APPROVED",
        "components": [{"type": "BODY", "text": "{{1}} {{x}}"}],
    },
    {
        "name": "with_image",
        "language": "en",
        "status": "APPROVED",
        "components": [{"type": "HEADER", "format": "IMAGE"}, {"type": "BODY", "text": "Look"}],
    },
]


@pytest.fixture(autouse=True)
def graph(monkeypatch):
    monkeypatch.setattr(config, "CHATBOT0_SECRET_KEY", "unit-test-secret-key")
    outreach.clear_cache()
    state = {
        "templates": GraphResult(True, {"data": META_TEMPLATES}),
        "send": GraphResult(True, {"messages": [{"id": "wamid.TEST1"}]}),
        "sent": [],
        "list_calls": 0,
    }

    def fake_list(waba_id, token):
        state["list_calls"] += 1
        state["waba"] = waba_id
        return state["templates"]

    def fake_send(pnid, token, to, name, language, components):
        state["sent"].append((pnid, to, name, language, components))
        return state["send"]

    monkeypatch.setattr(outreach.client, "list_templates", fake_list)
    monkeypatch.setattr(outreach.client, "send_template", fake_send)
    return state


@pytest.fixture
def setup(world):
    a, b = world.tenant("OA"), world.tenant("OB")
    off = world.tenant("OOff", enabled=False)
    world.user(a["id"], "a@outreach-test.invalid")
    world.user(b["id"], "b@outreach-test.invalid")
    world.user(off["id"], "off@outreach-test.invalid")
    world.user(a["id"], "root@outreach-test.invalid", is_admin=True)
    made = []

    def connection(tenant, waba="1100"):
        c = repository.create_connection(str(uuid.uuid4().int)[:15], tenant["key"], TOKEN, SECRET)
        repository.set_waba_id(c["id"], waba)
        made.append(c)
        return c

    yield {"a": a, "b": b, "off": off, "connection": connection}
    with db_pool.get_connection() as conn, conn.cursor() as cur:
        for c in made:
            cur.execute("DELETE FROM whatsapp_outbound WHERE connection_id = %s", (c["id"],))
            cur.execute("DELETE FROM wa_conversations WHERE connection_id = %s", (c["id"],))  # the inbox record
            cur.execute("DELETE FROM whatsapp_connections WHERE id = %s", (c["id"],))
            sid = session_id_for(c["phone_number_id"], TO)
            cur.execute("DELETE FROM chat_info WHERE session_id = %s", (sid,))
            get_session_history(sid).clear()


def as_user(app, email):
    client = app.test_client()
    return client, {"X-CSRF-Token": sign_in(client, email)}


def send(client, csrf, cid, **body):
    payload = {"to": TO, "template": "order_update", "language": "en", "body_params": ["A1", "Friday"]}
    payload |= {"header_params": ["Asha"]} | body
    return client.post(f"/api/whatsapp/connections/{cid}/send-template", json=payload, headers=csrf)


# -- who may do what ------------------------------------------------------------------------------------------------


def test_authorization_matrix(app, setup):
    cid = setup["connection"](setup["a"])["id"]
    anon = app.test_client()
    for method, path in (("get", "templates"), ("post", "send-template"), ("get", "outbound")):
        assert getattr(anon, method)(f"/api/whatsapp/connections/{cid}/{path}").status_code == 401

    cases = {
        "root@outreach-test.invalid": 200,  # admin: any connection
        "a@outreach-test.invalid": 200,  # enabled tenant: its own
        "b@outreach-test.invalid": 403,  # enabled tenant: someone else's
        "off@outreach-test.invalid": 403,  # not enabled
    }
    for email, expected in cases.items():
        client, csrf = as_user(app, email)
        assert client.get(f"/api/whatsapp/connections/{cid}/templates").status_code == expected, email
        assert client.get(f"/api/whatsapp/connections/{cid}/outbound").status_code == expected, email
        assert send(client, csrf, cid).status_code == expected, email


def test_a_disabled_tenant_cannot_send_from_its_own_connection(app, setup):
    cid = setup["connection"](setup["off"])["id"]
    client, csrf = as_user(app, "off@outreach-test.invalid")
    assert send(client, csrf, cid).status_code == 403


def test_sending_needs_the_csrf_token(app, setup):
    cid = setup["connection"](setup["a"])["id"]
    client, _ = as_user(app, "a@outreach-test.invalid")
    assert send(client, {}, cid).status_code == 403


def test_unknown_connection_is_404(app, setup):
    client, _ = as_user(app, "root@outreach-test.invalid")
    assert client.get("/api/whatsapp/connections/nope/templates").status_code == 404


# -- templates ------------------------------------------------------------------------------------------------------


def test_templates_are_listed_with_what_can_be_sent_and_cached_for_a_minute(app, setup, graph):
    cid = setup["connection"](setup["a"], waba="5500")["id"]
    client, _ = as_user(app, "a@outreach-test.invalid")
    out = client.get(f"/api/whatsapp/connections/{cid}/templates").get_json()["templates"]
    by_name = {t["name"]: t for t in out}
    assert graph["waba"] == "5500"
    assert by_name["order_update"]["sendable"] and by_name["order_update"]["body_params"] == 2
    assert by_name["order_update"]["header_params"] == 1
    assert not by_name["pending_one"]["sendable"] and by_name["pending_one"]["status"] == "PENDING"
    assert not by_name["with_image"]["sendable"] and "image" in by_name["with_image"]["problem"]
    assert [t["sendable"] for t in out] == sorted((t["sendable"] for t in out), reverse=True)
    client.get(f"/api/whatsapp/connections/{cid}/templates")
    assert graph["list_calls"] == 1  # second call came from the cache


def test_templates_without_a_waba_id_ask_for_it(app, setup):
    c = setup["connection"](setup["a"], waba=None)
    client, _ = as_user(app, "a@outreach-test.invalid")
    res = client.get(f"/api/whatsapp/connections/{c['id']}/templates")
    assert res.status_code == 409 and "Business Account ID" in res.get_json()["error"]


def test_a_meta_error_on_the_template_list_is_a_502_without_the_token(app, setup, graph, caplog):
    graph["templates"] = GraphResult(False, None, f"HTTP 400: bad {TOKEN} thing (code 100)", 100)
    cid = setup["connection"](setup["a"])["id"]
    client, _ = as_user(app, "a@outreach-test.invalid")
    with caplog.at_level(logging.DEBUG):
        res = client.get(f"/api/whatsapp/connections/{cid}/templates")
    assert res.status_code == 502 and TOKEN not in res.get_data(as_text=True)
    assert TOKEN not in caplog.text


def test_the_waba_id_can_be_entered_and_validated(app, setup):
    c = setup["connection"](setup["a"], waba=None)
    client, csrf = as_user(app, "a@outreach-test.invalid")
    url = f"/api/whatsapp/connections/{c['id']}"
    assert client.patch(url, json={"waba_id": "abc"}, headers=csrf).status_code == 400
    assert client.patch(url, json={"waba_id": " 1234567890 "}, headers=csrf).status_code == 200
    assert client.get(url).get_json()["connection"]["waba_id"] == "1234567890"


# -- validation -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "overrides",
    [
        {"body_params": ["only one"]},
        {"body_params": ["a", "b", "c"]},
        {"body_params": []},
        {"body_params": ["a", " "]},
        {"body_params": ["a", "line\nbreak"]},
        {"header_params": []},
        {"to": "not a number"},
        {"to": "12"},
        {"template": "pending_one", "body_params": [], "header_params": []},
        {"template": "with_image", "body_params": [], "header_params": []},
        {"template": "no_such_template"},
        {"language": "fr"},
    ],
)
def test_a_send_that_does_not_fit_the_template_is_refused_before_meta(app, setup, graph, overrides):
    cid = setup["connection"](setup["a"])["id"]
    client, csrf = as_user(app, "a@outreach-test.invalid")
    res = send(client, csrf, cid, **overrides)
    assert res.status_code in (400, 404), res.get_json()
    assert graph["sent"] == []
    assert client.get(f"/api/whatsapp/connections/{cid}/outbound").get_json()["outbound"] == []


# -- sending --------------------------------------------------------------------------------------------------------


def test_a_send_goes_to_meta_is_recorded_and_gives_the_bot_context(app, setup, graph):
    c = setup["connection"](setup["a"])
    client, csrf = as_user(app, "a@outreach-test.invalid")
    res = send(client, csrf, c["id"], to="+91 98765-43210")
    out = res.get_json()["result"]
    assert res.status_code == 200 and out["ok"] and out["to"] == f"+{TO}" and out["status"] == "accepted"

    assert graph["sent"] == [
        (
            c["phone_number_id"],
            TO,
            "order_update",
            "en",
            [
                {"type": "header", "parameters": [{"type": "text", "text": "Asha"}]},
                {"type": "body", "parameters": [{"type": "text", "text": "A1"}, {"type": "text", "text": "Friday"}]},
            ],
        )
    ]

    rows = client.get(f"/api/whatsapp/connections/{c['id']}/outbound").get_json()["outbound"]
    assert len(rows) == 1 and rows[0]["to"] == TO and rows[0]["template"] == "order_update"
    assert rows[0]["status"] == "accepted" and rows[0]["wa_message_id"] == "wamid.TEST1"

    session_id = session_id_for(c["phone_number_id"], TO)
    history = read_history(session_id)
    assert history == [{"type": "ai", "content": "Hi Asha\n\nYour order A1 ships on Friday.\n\nThanks"}]
    # the bot reads a template as the business's words, and the backfill skips it
    stored = get_session_history(session_id).messages[0]
    assert stored.additional_kwargs["chatbot0_sender"] == "template"

    with db_pool.get_connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT channel, mobile, domain FROM chat_info WHERE session_id = %s", (session_id,))
        assert cur.fetchone() == ("whatsapp", f"+{TO}", setup["a"]["key"])


def test_a_test_panel_send_appears_in_the_inbox_as_a_system_message_and_keeps_the_bot(app, setup, graph):
    from inbox import repository as inbox_repo

    c = setup["connection"](setup["a"])
    client, csrf = as_user(app, "a@outreach-test.invalid")
    out = send(client, csrf, c["id"]).get_json()["result"]
    conversation = inbox_repo.get_conversation(out["conversation_id"])
    assert conversation["mode"] == "bot" and conversation["wa_id"] == TO and conversation["connection_id"] == c["id"]
    (message,) = inbox_repo.thread(conversation["id"], None, 10)
    assert message["id"] == out["message_id"] and message["sender"] == "system" and message["kind"] == "template"
    assert message["status"] == "accepted" and message["wa_message_id"] == "wamid.TEST1"
    assert message["body"] == "Hi Asha\n\nYour order A1 ships on Friday.\n\nThanks"
    # Meta's delivery status reaches both the outbound log and the thread
    webhook(app, c, status_payload(c["phone_number_id"], "wamid.TEST1", "delivered"))
    assert inbox_repo.thread(conversation["id"], None, 10)[0]["status"] == "delivered"


def test_a_send_to_a_number_without_country_code_uses_metas_wa_id_everywhere(app, setup, graph):
    from inbox import repository as inbox_repo

    c = setup["connection"](setup["a"])
    graph["send"] = GraphResult(
        True, {"messages": [{"id": "wamid.TEST2"}], "contacts": [{"input": "9876543210", "wa_id": TO}]}
    )
    client, csrf = as_user(app, "a@outreach-test.invalid")
    out = send(client, csrf, c["id"], to="9876543210").get_json()["result"]
    assert out["ok"] and out["to"] == f"+{TO}"
    rows = client.get(f"/api/whatsapp/connections/{c['id']}/outbound").get_json()["outbound"]
    assert rows[0]["to"] == TO
    assert inbox_repo.get_conversation(out["conversation_id"])["wa_id"] == TO
    assert read_history(session_id_for(c["phone_number_id"], TO))[0]["type"] == "ai"
    # the customer's reply (webhook `from` is the full ID) joins the same chat
    reply = inbox_repo.record_inbound(c, TO, None, "wamid.REPLY", "text", "yes")
    assert reply.conversation_id == out["conversation_id"]


def test_a_refused_test_panel_send_is_in_the_inbox_as_failed(app, setup, graph):
    from inbox import repository as inbox_repo

    c = setup["connection"](setup["a"])
    graph["send"] = GraphResult(False, None, "HTTP 400: Template does not exist (code 132001)", 132001)
    client, csrf = as_user(app, "a@outreach-test.invalid")
    out = send(client, csrf, c["id"]).get_json()["result"]
    (message,) = inbox_repo.thread(out["conversation_id"], None, 10)
    assert message["status"] == "failed" and message["error_code"] == 132001


def test_a_template_without_placeholders_sends_no_components(app, setup, graph):
    cid = setup["connection"](setup["a"])["id"]
    client, csrf = as_user(app, "a@outreach-test.invalid")
    res = send(client, csrf, cid, template="welcome", body_params=[], header_params=[])
    assert res.get_json()["result"]["ok"] and graph["sent"][0][4] == []


def test_meta_refusing_the_send_is_recorded_and_leaves_no_lead_or_history(app, setup, graph):
    c = setup["connection"](setup["a"])
    graph["send"] = GraphResult(False, None, "HTTP 400: Param invalid (code 132000)", 132000)
    client, csrf = as_user(app, "a@outreach-test.invalid")
    out = send(client, csrf, c["id"]).get_json()["result"]
    assert out["ok"] is False and "132000" in out["error"]
    rows = client.get(f"/api/whatsapp/connections/{c['id']}/outbound").get_json()["outbound"]
    assert [r["status"] for r in rows] == ["failed"] and "132000" in rows[0]["error"]
    assert read_history(session_id_for(c["phone_number_id"], TO)) == []


def test_the_token_never_reaches_the_logs_or_the_responses(app, setup, graph, caplog):
    c = setup["connection"](setup["a"])
    graph["send"] = GraphResult(False, None, f"HTTP 401: token {TOKEN} is bad (code 190)", 190)
    client, csrf = as_user(app, "a@outreach-test.invalid")
    with caplog.at_level(logging.DEBUG):
        res = send(client, csrf, c["id"])
        client.get(f"/api/whatsapp/connections/{c['id']}/templates")
        client.get(f"/api/whatsapp/connections/{c['id']}/outbound")
    assert TOKEN not in caplog.text and TOKEN not in res.get_data(as_text=True)
    assert "[token]" in client.get(f"/api/whatsapp/connections/{c['id']}/outbound").get_data(as_text=True)
    shown = client.get(f"/api/whatsapp/connections/{c['id']}").get_data(as_text=True)
    assert TOKEN not in shown
    # a bad token flags the connection like any other send
    assert client.get(f"/api/whatsapp/connections/{c['id']}").get_json()["connection"]["status"] == "needs_attention"


def test_a_successful_send_does_not_log_the_token(app, setup, caplog):
    cid = setup["connection"](setup["a"])["id"]
    client, csrf = as_user(app, "a@outreach-test.invalid")
    with caplog.at_level(logging.DEBUG):
        assert send(client, csrf, cid).status_code == 200
    assert TOKEN not in caplog.text


# -- delivery statuses ----------------------------------------------------------------------------------------------


def status_payload(pnid, wamid, status, error=None):
    st = {"id": wamid, "status": status, "recipient_id": TO}
    if error:
        st["errors"] = [{"code": 131047, "title": "Re-engagement message", "error_data": {"details": error}}]
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {"changes": [{"field": "messages", "value": {"metadata": {"phone_number_id": pnid}, "statuses": [st]}}]}
        ],
    }


def webhook(app, c, body):
    raw = json.dumps(body).encode()
    sig = "sha256=" + hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()
    return app.test_client().post(
        f"/whatsapp/webhook/{c['id']}",
        data=raw,
        headers={"X-Hub-Signature-256": sig, "Content-Type": "application/json"},
    )


def test_status_webhooks_update_the_outbound_row_and_never_go_backwards(app, setup):
    c = setup["connection"](setup["a"])
    client, csrf = as_user(app, "a@outreach-test.invalid")
    send(client, csrf, c["id"])
    pnid = c["phone_number_id"]

    def current():
        return client.get(f"/api/whatsapp/connections/{c['id']}/outbound").get_json()["outbound"][0]

    assert webhook(app, c, status_payload(pnid, "wamid.TEST1", "sent")).status_code == 200
    assert current()["status"] == "sent"
    webhook(app, c, status_payload(pnid, "wamid.TEST1", "read"))
    assert current()["status"] == "read"
    webhook(app, c, status_payload(pnid, "wamid.TEST1", "delivered"))  # arrives late
    assert current()["status"] == "read"
    webhook(app, c, status_payload(pnid, "wamid.OTHER", "failed", "nope"))  # not ours: no row changes
    assert current()["status"] == "read"


def test_a_failed_status_keeps_the_error_text_and_code(app, setup):
    c = setup["connection"](setup["a"])
    client, csrf = as_user(app, "a@outreach-test.invalid")
    send(client, csrf, c["id"])
    webhook(app, c, status_payload(c["phone_number_id"], "wamid.TEST1", "failed", "More than 24 hours passed"))
    row = client.get(f"/api/whatsapp/connections/{c['id']}/outbound").get_json()["outbound"][0]
    assert row["status"] == "failed" and row["error_code"] == 131047
    assert "More than 24 hours passed" in row["error"]


def test_another_connections_status_does_not_touch_this_row(app, setup):
    c1, c2 = setup["connection"](setup["a"]), setup["connection"](setup["a"])
    client, csrf = as_user(app, "a@outreach-test.invalid")
    send(client, csrf, c1["id"])
    assert repository.update_outbound_status(c2["id"], "wamid.TEST1", "delivered") is False
    assert repository.list_outbound(c1["id"])[0]["status"] == "accepted"


def test_outbound_lists_the_latest_twenty(app, setup):
    c = setup["connection"](setup["a"])
    for i in range(25):
        repository.record_outbound(c["id"], TO, "template", f"t{i}", "x", "sent")
    client, _ = as_user(app, "a@outreach-test.invalid")
    rows = client.get(f"/api/whatsapp/connections/{c['id']}/outbound").get_json()["outbound"]
    assert len(rows) == 20


# -- named placeholders (Meta's parameter_format NAMED) -------------------------------------------------------------


def test_named_templates_are_sendable_with_their_names_and_mixed_ones_are_not(app, setup):
    cid = setup["connection"](setup["a"])["id"]
    client, _ = as_user(app, "a@outreach-test.invalid")
    out = client.get(f"/api/whatsapp/connections/{cid}/templates").get_json()["templates"]
    by_name = {t["name"]: t for t in out}
    named = by_name["enquiry_followup"]
    assert named["sendable"] and named["named"] and named["problem"] is None
    assert named["header_names"] == ["name"] and named["body_names"] == ["enquiry", "name"]
    assert named["header_params"] == 1 and named["body_params"] == 2
    assert not by_name["order_update"]["named"] and by_name["order_update"]["body_names"] == ["1", "2"]
    assert not by_name["mixed_one"]["sendable"] and "mixes" in by_name["mixed_one"]["problem"]


def test_a_named_send_carries_parameter_name_and_renders_the_values(app, setup, graph):
    c = setup["connection"](setup["a"])
    client, csrf = as_user(app, "a@outreach-test.invalid")
    res = send(
        client, csrf, c["id"], template="enquiry_followup", header_params=["Asha"], body_params=["quote", "Asha"]
    )
    assert res.get_json()["result"]["ok"]
    assert graph["sent"] == [
        (
            c["phone_number_id"],
            TO,
            "enquiry_followup",
            "en",
            [
                {"type": "header", "parameters": [{"type": "text", "parameter_name": "name", "text": "Asha"}]},
                {
                    "type": "body",
                    "parameters": [
                        {"type": "text", "parameter_name": "enquiry", "text": "quote"},
                        {"type": "text", "parameter_name": "name", "text": "Asha"},
                    ],
                },
            ],
        )
    ]
    history = read_history(session_id_for(c["phone_number_id"], TO))
    assert history == [{"type": "ai", "content": "Hello Asha\n\nAbout your quote: we will call Asha soon."}]


def test_a_named_send_needs_a_value_per_name(app, setup, graph):
    cid = setup["connection"](setup["a"])["id"]
    client, csrf = as_user(app, "a@outreach-test.invalid")
    res = send(client, csrf, cid, template="enquiry_followup", header_params=["Asha"], body_params=["quote"])
    assert res.status_code == 400
    assert graph["sent"] == []
