"""Removing a WhatsApp number (DELETE /api/whatsapp/connections/<id>) and the Inbox attention count (PR A)."""

import hashlib
import hmac
import json

import pytest
from conftest import sign_in

from core import config, db_pool
from inbox import repository
from whatsapp import repository as wa_repository
from whatsapp import service

BASE = "/api/inbox"
CONNECTIONS = "/api/whatsapp/connections"


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setattr(config, "CHATBOT0_SECRET_KEY", "unit-test-secret-key")


@pytest.fixture
def setup(inbox_world, world):
    a, b = inbox_world.tenant("A"), inbox_world.tenant("B")
    off = inbox_world.tenant("Off", enabled=False)
    return {
        "a": a,
        "b": b,
        "conn_a": inbox_world.connection(a["key"], "+91 91878 78068"),
        "conn_b": inbox_world.connection(b["key"]),
        "conn_off": inbox_world.connection(off["key"]),
        "asha": inbox_world.user(a["id"], "asha@rm-test.invalid", display_name="Asha K"),
        "bela": inbox_world.user(b["id"], "bela@rm-test.invalid", display_name="Bela"),
        "olga": inbox_world.user(off["id"], "olga@rm-test.invalid", display_name="Olga"),
        "root": inbox_world.user(a["id"], "root@rm-test.invalid", display_name="Root", admin=True),
    }


def as_user(app, user):
    http = app.test_client()
    return http, {"X-CSRF-Token": sign_in(http, user["email"])}


def chat(inbox_world, world, connection, **kwargs):
    conversation = inbox_world.conversation(connection, **kwargs)
    world.sessions.append(conversation["session_id"])
    return conversation


def row(connection_id: str) -> dict:
    with db_pool.get_connection() as conn:
        cur = conn.execute(
            "SELECT removed_at, access_token_enc, app_secret_enc FROM whatsapp_connections WHERE id = %s",
            (connection_id,),
        )
        removed_at, token, secret = cur.fetchone()
    return {"removed_at": removed_at, "token": token, "secret": secret}


def test_removing_deletes_the_credentials_and_hides_the_number(app, setup):
    http, csrf = as_user(app, setup["asha"])
    cid = setup["conn_a"]["id"]
    assert cid in [c["id"] for c in http.get(CONNECTIONS).get_json()["connections"]]
    res = http.delete(f"{CONNECTIONS}/{cid}", headers=csrf)
    assert res.status_code == 200 and res.get_json() == {"success": True}
    stored = row(cid)
    # The token goes; the app secret stays to verify deliveries for the app's other numbers on this URL.
    assert stored["removed_at"] is not None and stored["token"] == "" and stored["secret"] != ""
    assert cid not in [c["id"] for c in http.get(CONNECTIONS).get_json()["connections"]]
    assert http.get(f"{CONNECTIONS}/{cid}").status_code == 404
    assert http.delete(f"{CONNECTIONS}/{cid}", headers=csrf).status_code == 404  # already gone
    assert wa_repository.get_connection_with_credentials(cid) is None


def test_the_tenant_rules_are_the_same_as_for_managing_numbers(app, setup):
    cid = setup["conn_a"]["id"]
    other, other_csrf = as_user(app, setup["bela"])
    assert other.delete(f"{CONNECTIONS}/{cid}", headers=other_csrf).status_code == 403
    anon = app.test_client()
    assert anon.delete(f"{CONNECTIONS}/{cid}").status_code == 401
    mine, _ = as_user(app, setup["asha"])
    assert mine.delete(f"{CONNECTIONS}/{cid}").status_code == 403  # no CSRF token
    off, off_csrf = as_user(app, setup["olga"])
    assert off.delete(f"{CONNECTIONS}/{setup['conn_off']['id']}", headers=off_csrf).status_code == 403
    assert row(cid)["removed_at"] is None
    admin, admin_csrf = as_user(app, setup["root"])
    assert admin.delete(f"{CONNECTIONS}/{setup['conn_b']['id']}", headers=admin_csrf).status_code == 200


def _real_credentials(connection_id: str, secret: str) -> None:
    """Give a fixture connection credentials that decrypt (the fixture stores placeholders)."""
    from core import crypto

    with db_pool.get_connection() as conn:
        conn.execute(
            "UPDATE whatsapp_connections SET access_token_enc = %s, app_secret_enc = %s WHERE id = %s",
            (crypto.encrypt("token-" + secret), crypto.encrypt(secret), connection_id),
        )


def _signed_post(client, connection_id: str, secret: str, payload: dict):
    body = json.dumps(payload).encode()
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post(
        f"/whatsapp/webhook/{connection_id}",
        data=body,
        headers={"X-Hub-Signature-256": signature, "Content-Type": "application/json"},
    )


def _text_payload(phone_number_id: str, wamid: str) -> dict:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "metadata": {"phone_number_id": phone_number_id},
                            "contacts": [{"wa_id": "919000000002", "profile": {"name": "Y"}}],
                            "messages": [
                                {"from": "919000000002", "id": wamid, "type": "text", "text": {"body": "hello there"}}
                            ],
                        },
                    }
                ]
            }
        ],
    }


def test_webhooks_for_a_removed_number_are_ignored(app, setup, monkeypatch):
    cid = setup["conn_a"]["id"]
    _real_credentials(cid, "secret-a")
    http, csrf = as_user(app, setup["asha"])
    assert http.delete(f"{CONNECTIONS}/{cid}", headers=csrf).status_code == 200
    handled = []
    monkeypatch.setattr(service, "handle_text", lambda *a, **k: handled.append(a))
    anon = app.test_client()
    # Its own message: answered 200 (so Meta does not retry) and ignored.
    res = _signed_post(anon, cid, "secret-a", _text_payload(setup["conn_a"]["phone_number_id"], "wamid.rm-own"))
    assert res.status_code == 200 and handled == []
    # A bad signature is still refused.
    assert _signed_post(anon, cid, "wrong", _text_payload("1", "wamid.rm-bad")).status_code == 403
    with db_pool.get_connection() as conn:
        verify = conn.execute("SELECT verify_token FROM whatsapp_connections WHERE id = %s", (cid,)).fetchone()[0]
    handshake = anon.get(f"/whatsapp/webhook/{cid}?hub.mode=subscribe&hub.verify_token={verify}&hub.challenge=1")
    assert handshake.status_code == 403


def test_a_removed_numbers_url_still_delivers_its_sibling_numbers_events(app, setup, inbox_world, monkeypatch):
    """One Meta app, two numbers, Meta sending both to the removed number's URL: the live number keeps working."""
    gone = setup["conn_a"]
    sibling = inbox_world.connection(setup["a"]["key"], "+91 90000 11111")
    _real_credentials(gone["id"], "same-app")
    _real_credentials(sibling["id"], "same-app")
    wa_repository.remove_connection(gone["id"])
    handled = []
    monkeypatch.setattr(service, "handle_text", lambda conn, *a, **k: handled.append(conn["id"]))
    res = _signed_post(
        app.test_client(), gone["id"], "same-app", _text_payload(sibling["phone_number_id"], "wamid.sib")
    )
    assert res.status_code == 200 and handled == [sibling["id"]]


def test_an_event_for_a_removed_number_on_another_numbers_webhook_is_ignored(setup, monkeypatch):
    live = setup["conn_a"]
    gone = setup["conn_b"]
    wa_repository.remove_connection(gone["id"])
    handled = []
    monkeypatch.setattr(service, "handle_text", lambda *a, **k: handled.append(a))
    monkeypatch.setattr(service, "handle_media", lambda *a, **k: handled.append(a))
    payload = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "metadata": {"phone_number_id": gone["phone_number_id"]},
                            "contacts": [{"wa_id": "919000000001", "profile": {"name": "X"}}],
                            "messages": [
                                {"from": "919000000001", "id": "wamid.x", "type": "text", "text": {"body": "hi"}}
                            ],
                        }
                    }
                ]
            }
        ]
    }
    service.handle_payload({**live, "app_secret": "s", "phone_number_id": live["phone_number_id"]}, payload)
    assert handled == []


def test_chats_of_a_removed_number_stay_and_say_so(app, setup, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    live = chat(inbox_world, world, setup["conn_b"])
    http, csrf = as_user(app, setup["asha"])
    assert http.get(f"{BASE}/conversations/{conv['id']}").get_json()["conversation"]["connection_removed"] is False
    http.delete(f"{CONNECTIONS}/{setup['conn_a']['id']}", headers=csrf)
    shown = http.get(f"{BASE}/conversations/{conv['id']}").get_json()["conversation"]
    assert shown["connection_removed"] is True and shown["display_name"]
    listed = {c["id"]: c for c in http.get(f"{BASE}/conversations").get_json()["conversations"]}
    assert listed[conv["id"]]["connection_removed"] is True
    assert live["id"] not in listed  # another tenant's chat
    sent = http.post(f"{BASE}/conversations/{conv['id']}/messages", json={"text": "hi"}, headers=csrf)
    assert sent.status_code == 409 and sent.get_json()["code"] == "no_connection"
    assert repository.get_conversation(conv["id"])["mode"] == "bot"


def test_a_removed_number_can_be_connected_again_and_keeps_its_chats(app, setup, inbox_world, world, monkeypatch):
    from whatsapp import management
    from whatsapp.client import GraphResult

    monkeypatch.setattr(management, "check_number", lambda pnid, token: GraphResult(True, {}))
    monkeypatch.setattr(management, "discover_waba", lambda pnid, token: None)
    cid, number = setup["conn_a"]["id"], setup["conn_a"]["phone_number_id"]
    conv = chat(inbox_world, world, setup["conn_a"])
    http, csrf = as_user(app, setup["asha"])
    http.delete(f"{CONNECTIONS}/{cid}", headers=csrf)
    res = http.post(
        CONNECTIONS,
        json={"phone_number_id": number, "domain_key": setup["a"]["key"], "access_token": "EAAnew", "app_secret": "s2"},
        headers=csrf,
    )
    assert res.status_code == 201
    assert res.get_json()["connection"]["id"] == cid  # the same row: its chats stay attached
    assert row(cid)["removed_at"] is None
    shown = http.get(f"{BASE}/conversations/{conv['id']}").get_json()["conversation"]
    assert shown["connection_removed"] is False
    again = http.post(
        CONNECTIONS,
        json={"phone_number_id": number, "domain_key": setup["a"]["key"], "access_token": "EAAnew", "app_secret": "s2"},
        headers=csrf,
    )
    assert again.status_code == 409


def test_the_inbox_filter_options_leave_out_removed_numbers(app, setup):
    http, csrf = as_user(app, setup["asha"])
    before = http.get(f"{BASE}/filters").get_json()["connections"]
    assert setup["conn_a"]["id"] in [c["id"] for c in before]
    http.delete(f"{CONNECTIONS}/{setup['conn_a']['id']}", headers=csrf)
    after = http.get(f"{BASE}/filters").get_json()["connections"]
    assert setup["conn_a"]["id"] not in [c["id"] for c in after]


def test_attention_counts_chats_that_need_a_person_in_my_account_only(app, setup, inbox_world, world):
    http, csrf = as_user(app, setup["asha"])
    assert http.get(f"{BASE}/attention").get_json() == {"count": 0}
    waiting = chat(inbox_world, world, setup["conn_a"])
    quiet = chat(inbox_world, world, setup["conn_a"])
    theirs = chat(inbox_world, world, setup["conn_b"])
    with db_pool.get_connection() as conn:
        conn.execute(
            "UPDATE wa_conversations SET needs_reply = TRUE WHERE id = ANY(%s)", ([waiting["id"], theirs["id"]],)
        )
        conn.execute("UPDATE wa_conversations SET needs_reply = FALSE WHERE id = %s", (quiet["id"],))
    assert http.get(f"{BASE}/attention").get_json() == {"count": 1}
    admin, _ = as_user(app, setup["root"])
    assert admin.get(f"{BASE}/attention").get_json()["count"] >= 2
    http.post(f"{BASE}/conversations/{waiting['id']}/archive", headers=csrf)
    assert http.get(f"{BASE}/attention").get_json() == {"count": 0}


def test_attention_needs_a_session(app):
    assert app.test_client().get(f"{BASE}/attention").status_code == 401
