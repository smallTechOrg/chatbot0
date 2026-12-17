"""
Organising the inbox (SMA-174 phase 1b): archive, restore, soft delete, bulk, the Archived view, the date range and
the Leads page join. Real Postgres; Graph is never called.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from conftest import sign_in

from core import db_pool
from inbox import repository

BASE = "/api/inbox"


@pytest.fixture
def setup(inbox_world, world):
    a, b = inbox_world.tenant("OrgA"), inbox_world.tenant("OrgB")
    return {
        "a": a,
        "conn_a": inbox_world.connection(a["key"]),
        "conn_b": inbox_world.connection(b["key"]),
        "asha": inbox_world.user(a["id"], f"asha-{uuid.uuid4().hex[:6]}@inbox-test.invalid", display_name="Asha K"),
        "bela": inbox_world.user(b["id"], f"bela-{uuid.uuid4().hex[:6]}@inbox-test.invalid", display_name="Bela"),
        "root": inbox_world.user(a["id"], f"root-{uuid.uuid4().hex[:6]}@inbox-test.invalid", "Root", admin=True),
    }


def chat(inbox_world, world, connection, **kwargs):
    conversation = inbox_world.conversation(connection, **kwargs)
    world.sessions.append(conversation["session_id"])
    return conversation


def as_user(app, user):
    http = app.test_client()
    return http, {"X-CSRF-Token": sign_in(http, user["email"])}


def ids(http, query=""):
    return [c["id"] for c in http.get(f"{BASE}/conversations{query}").get_json()["conversations"]]


def events(conversation_id):
    return [
        (m["event"], m["body"])
        for m in reversed(repository.thread(conversation_id, None, 50))
        if m["direction"] == "event"
    ]


def test_archive_hides_from_the_default_list_and_shows_in_the_archived_view(app, setup, inbox_world, world):
    keep = chat(inbox_world, world, setup["conn_a"])
    gone = chat(inbox_world, world, setup["conn_a"])
    http, csrf = as_user(app, setup["asha"])
    reply = http.post(f"{BASE}/conversations/{gone['id']}/archive", headers=csrf)
    assert reply.status_code == 200 and reply.get_json()["changed"] is True
    assert reply.get_json()["conversation"]["archived_at"]
    assert ids(http) == [keep["id"]]
    assert ids(http, "?view=needs_reply") == [] and ids(http, "?view=mine") == []
    assert ids(http, "?view=archived") == [gone["id"]]
    assert events(gone["id"]) == [("archived", "Asha K archived this chat")]
    again = http.post(f"{BASE}/conversations/{gone['id']}/archive", headers=csrf).get_json()
    assert again["changed"] is False and len(events(gone["id"])) == 1
    restored = http.post(f"{BASE}/conversations/{gone['id']}/unarchive", headers=csrf).get_json()
    assert restored["changed"] is True and restored["conversation"]["archived_at"] is None
    assert set(ids(http)) == {keep["id"], gone["id"]} and ids(http, "?view=archived") == []
    assert events(gone["id"])[-1] == ("restored", "Asha K restored this chat")


def test_changes_tell_the_client_to_drop_an_archived_row(app, setup, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    http, csrf = as_user(app, setup["asha"])
    since = http.get(f"{BASE}/conversations").get_json()["since"]
    http.post(f"{BASE}/conversations/{conv['id']}/archive", headers=csrf)
    rows = http.get(f"{BASE}/conversations/changes?since={since}").get_json()["conversations"]
    assert [(r["id"], r["matches"]) for r in rows] == [(conv["id"], False)]
    archived = http.get(f"{BASE}/conversations/changes?since={since}&view=archived").get_json()["conversations"]
    assert [(r["id"], r["matches"]) for r in archived] == [(conv["id"], True)]


def test_a_new_whatsapp_message_unarchives_with_an_event_line(app, setup, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    http, csrf = as_user(app, setup["asha"])
    http.post(f"{BASE}/conversations/{conv['id']}/archive", headers=csrf)
    inbox_world.inbound(conv, "I am back")
    after = repository.get_conversation(conv["id"])
    assert after["archived_at"] is None and after["archived_by"] is None
    assert ids(http) == [conv["id"]]
    assert events(conv["id"])[-1] == ("unarchived", "Un-archived: new message")
    inbox_world.inbound(conv, "again")
    assert len(events(conv["id"])) == 2  # no second un-archive line


def test_soft_delete_hides_everywhere_but_keeps_the_rows(app, setup, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    other = chat(inbox_world, world, setup["conn_a"])
    http, csrf = as_user(app, setup["asha"])
    since = http.get(f"{BASE}/conversations").get_json()["since"]
    reply = http.post(f"{BASE}/conversations/{conv['id']}/delete", headers=csrf)
    assert reply.status_code == 200 and reply.get_json() == {"changed": True}
    assert ids(http) == [other["id"]] and ids(http, "?view=archived") == []
    assert http.get(f"{BASE}/conversations/{conv['id']}").status_code == 404
    assert http.get(f"{BASE}/conversations/{conv['id']}/changes?since={since}").status_code == 404
    assert http.post(f"{BASE}/conversations/{conv['id']}/delete", headers=csrf).status_code == 404
    rows = http.get(f"{BASE}/conversations/changes?since={since}").get_json()["conversations"]
    assert {r["id"]: r["matches"] for r in rows}[conv["id"]] is False
    row = repository.get_conversation(conv["id"])
    assert row["deleted_at"] is not None and row["deleted_by"] == setup["asha"]["id"]
    assert events(conv["id"]) == [("deleted", "Asha K deleted this chat")]


def test_a_deleted_chat_stays_deleted_when_the_customer_writes_again(app, setup, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    http, csrf = as_user(app, setup["asha"])
    http.post(f"{BASE}/conversations/{conv['id']}/archive", headers=csrf)
    http.post(f"{BASE}/conversations/{conv['id']}/delete", headers=csrf)
    inbound = inbox_world.inbound(conv, "hello?")
    assert inbound.created is True and inbound.conversation_id == conv["id"]
    row = repository.get_conversation(conv["id"])
    assert row["deleted_at"] is not None and row["archived_at"] is not None
    assert ids(http) == [] and ids(http, "?view=archived") == []
    assert next(m["body"] for m in repository.thread(conv["id"], None, 10) if m["direction"] == "in") == "hello?"


def test_tenants_are_isolated_and_admins_reach_all(app, setup, inbox_world, world):
    mine = chat(inbox_world, world, setup["conn_a"])
    theirs = chat(inbox_world, world, setup["conn_b"])
    bela, csrf = as_user(app, setup["bela"])
    assert bela.post(f"{BASE}/conversations/{mine['id']}/archive", headers=csrf).status_code == 404
    assert bela.post(f"{BASE}/conversations/{mine['id']}/delete", headers=csrf).status_code == 404
    result = bela.post(
        f"{BASE}/conversations/bulk", json={"ids": [mine["id"], theirs["id"]], "action": "archive"}, headers=csrf
    ).get_json()["results"]
    assert result == {str(mine["id"]): "not_found", str(theirs["id"]): "changed"}
    assert repository.get_conversation(mine["id"])["archived_at"] is None
    root, csrf = as_user(app, setup["root"])
    assert root.post(f"{BASE}/conversations/{mine['id']}/archive", headers=csrf).status_code == 200


def test_bulk_results_per_id_and_validation(app, setup, inbox_world, world):
    one, two = chat(inbox_world, world, setup["conn_a"]), chat(inbox_world, world, setup["conn_a"])
    http, csrf = as_user(app, setup["asha"])
    post = lambda body: http.post(f"{BASE}/conversations/bulk", json=body, headers=csrf)  # noqa: E731
    first = post({"ids": [one["id"]], "action": "archive"}).get_json()["results"]
    assert first == {str(one["id"]): "changed"}
    mixed = post({"ids": [one["id"], two["id"], 999999999], "action": "archive"}).get_json()["results"]
    assert mixed == {str(one["id"]): "unchanged", str(two["id"]): "changed", "999999999": "not_found"}
    assert set(ids(http, "?view=archived")) == {one["id"], two["id"]}
    back = post({"ids": [one["id"], two["id"]], "action": "unarchive"}).get_json()["results"]
    assert set(back.values()) == {"changed"} and set(ids(http)) == {one["id"], two["id"]}
    assert len(events(one["id"])) == 2
    assert post({"ids": [], "action": "archive"}).status_code == 400
    assert post({"ids": [one["id"]], "action": "explode"}).status_code == 400
    assert post({"ids": list(range(1, 102)), "action": "archive"}).status_code == 400
    assert post({"ids": ["x"], "action": "archive"}).status_code == 400
    assert post({"ids": [True], "action": "archive"}).status_code == 400
    assert http.post(f"{BASE}/conversations/bulk", json={"ids": [one["id"]], "action": "delete"}).status_code == 403
    gone = post({"ids": [one["id"], two["id"]], "action": "delete"}).get_json()["results"]
    assert set(gone.values()) == {"changed"} and ids(http) == []
    assert set(post({"ids": [one["id"]], "action": "delete"}).get_json()["results"].values()) == {"not_found"}


def test_web_chats_can_be_archived_and_a_visitor_message_unarchives_them(app, setup, inbox_world, world):
    key = setup["a"]["key"]
    sid = str(uuid.uuid4())
    world.sessions.append(sid)
    conversation_id = repository.record_web_exchange(sid, key, "Hi", "Hello", 0.5)
    http, csrf = as_user(app, setup["asha"])
    assert http.post(f"{BASE}/conversations/{conversation_id}/archive", headers=csrf).status_code == 200
    assert ids(http, "?channel=web") == []
    repository.record_web_exchange(sid, key, "Price?", "From 10.", 0.5)
    assert ids(http, "?channel=web") == [conversation_id]
    thread = [(m["direction"], m["body"]) for m in reversed(repository.thread(conversation_id, None, 20))]
    assert thread[-3:] == [("event", "Un-archived: new message"), ("in", "Price?"), ("out", "From 10.")]
    with db_pool.get_connection() as conn:
        conn.execute("DELETE FROM wa_conversations WHERE id = %s", (conversation_id,))


def test_date_range_filters_on_the_last_message(app, setup, inbox_world, world):
    old, new = chat(inbox_world, world, setup["conn_a"]), chat(inbox_world, world, setup["conn_a"])
    long_ago = datetime.now(UTC) - timedelta(days=10)
    with db_pool.get_connection() as conn:
        conn.execute("UPDATE wa_conversations SET last_message_at = %s WHERE id = %s", (long_ago, old["id"]))
    http, _ = as_user(app, setup["asha"])
    week = (datetime.now(UTC) - timedelta(days=7)).isoformat()
    assert ids(http, f"?from={week.replace('+', '%2B')}") == [new["id"]]
    assert ids(http, f"?to={week.replace('+', '%2B')}") == [old["id"]]
    assert http.get(f"{BASE}/conversations?from=nonsense").status_code == 400
    since = http.get(f"{BASE}/conversations").get_json()["since"]
    changed = http.get(f"{BASE}/conversations/changes?since={since}&from={week.replace('+', '%2B')}")
    assert changed.status_code == 200


def test_a_deleted_chat_blocks_start_chat_for_its_number(app, setup, inbox_world, world, monkeypatch):
    from core import config, crypto
    from inbox import service

    monkeypatch.setattr(config, "CHATBOT0_SECRET_KEY", "unit-test-secret-key")
    with db_pool.get_connection() as conn:
        conn.execute(
            "UPDATE whatsapp_connections SET access_token_enc = %s, app_secret_enc = %s WHERE id = %s",
            (crypto.encrypt("EAAtoken"), crypto.encrypt("secret"), setup["conn_a"]["id"]),
        )
    conv = chat(inbox_world, world, setup["conn_a"])
    repository.organise(setup["a"]["id"], [conv["id"]], "delete", setup["asha"])
    with pytest.raises(service.InboxError) as raised:
        service.start_chat(
            setup["asha"],
            {
                "connection_id": setup["conn_a"]["id"],
                "to": conv["wa_id"],
                "template": "t",
                "language": "en",
                "body_params": [],
                "header_params": [],
            },
        )
    assert raised.value.status == 409 and raised.value.code == "deleted"


def test_leads_join_the_conversation_and_sort_by_the_last_message(app, setup, inbox_world, world):
    key = setup["a"]["key"]
    first, second, third = (world.lead(key, name) for name in ("First", "Second", "Third"))
    plain = world.lead(key, "NoChat")  # a lead without a conversation row sorts by its creation
    now = datetime.now(UTC)
    for sid in (first, second, third):
        repository.record_web_exchange(sid, key, "hi", "hello", 0.1)
    with db_pool.get_connection() as conn:
        for sid, minutes in ((first, 5), (second, 1), (third, 3)):
            conn.execute(
                "UPDATE wa_conversations SET last_message_at = %s, needs_reply = %s WHERE session_id = %s",
                (now - timedelta(minutes=minutes), sid == second, sid),
            )
        conn.execute("UPDATE chat_info SET created_at = %s WHERE session_id = %s", (now - timedelta(days=3), plain))
    http, csrf = as_user(app, setup["asha"])
    leads = http.get("/api/leads").get_json()["leads"]
    assert [lead["name"] for lead in leads] == ["Second", "Third", "First", "NoChat"]
    second_row = leads[0]
    assert second_row["conversation_id"] and second_row["needs_reply"] is True and second_row["archived"] is False
    assert leads[3]["conversation_id"] is None and leads[3]["needs_reply"] is False
    # an archived chat is still a lead (flagged); a deleted chat is hidden
    http.post(f"{BASE}/conversations/{second_row['conversation_id']}/archive", headers=csrf)
    http.post(f"{BASE}/conversations/{leads[1]['conversation_id']}/delete", headers=csrf)
    after = http.get("/api/leads").get_json()["leads"]
    assert [(lead["name"], lead["archived"]) for lead in after] == [
        ("Second", True),
        ("First", False),
        ("NoChat", False),
    ]
    with db_pool.get_connection() as conn:
        conn.execute("DELETE FROM wa_conversations WHERE session_id = ANY(%s)", ([first, second, third],))
