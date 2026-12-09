"""
Template sends recorded in the inbox (whatsapp.outreach.send_template + inbox.repository), on the real local
Postgres. Graph is faked at the client boundary; nothing here touches the network.
"""

import uuid

import pytest

from chat.history import get_session_history
from core import db_pool
from inbox import repository as repo
from whatsapp import outreach
from whatsapp.client import GraphResult
from whatsapp.service import session_id_for

TO = "919812345678"
TEMPLATES = [
    {
        "name": "order_update",
        "language": "en",
        "status": "APPROVED",
        "components": [{"type": "BODY", "text": "Hi {{1}}, your order is ready."}],
    }
]


def messages_of(conversation_id: int) -> list[dict]:
    return list(reversed(repo.thread(conversation_id, None, 1000)))


@pytest.fixture
def graph(monkeypatch):
    outreach.clear_cache()
    state = {"send": None, "sent": 0}

    def fake_send(*args):
        state["sent"] += 1
        return state["send"] or GraphResult(True, {"messages": [{"id": f"wamid.{uuid.uuid4().hex}"}]})

    monkeypatch.setattr(outreach.client, "list_templates", lambda waba, token: GraphResult(True, {"data": TEMPLATES}))
    monkeypatch.setattr(outreach.client, "send_template", fake_send)
    yield state
    outreach.clear_cache()


@pytest.fixture
def site(inbox_world):
    tenant = inbox_world.tenant("rec")
    connection = {
        **inbox_world.connection(tenant["key"]),
        "access_token": "EAA-fake-token",
        "waba_id": "1234567",
    }
    user = inbox_world.user(tenant["id"], display_name="Asha K")
    yield {"tenant": tenant, "connection": connection, "user": user}
    with db_pool.get_connection() as conn:
        conn.execute("DELETE FROM whatsapp_outbound WHERE connection_id = %s", (connection["id"],))
        sid = session_id_for(connection["phone_number_id"], TO)
        conn.execute("DELETE FROM chat_info WHERE session_id = %s", (sid,))
    get_session_history(session_id_for(connection["phone_number_id"], TO)).clear()


def send(site, **kw):
    return outreach.send_template(site["connection"], TO, "order_update", "en", ["Asha"], **kw)


def test_system_send_creates_a_bot_chat_with_a_system_template_message(site, graph):
    result = send(site)
    assert result["ok"] and result["message_id"] and result["conversation_id"]
    conv = repo.get_conversation(result["conversation_id"])
    assert conv["mode"] == "bot" and conv["wa_id"] == TO and conv["domain_key"] == site["tenant"]["key"]
    assert conv["last_message_sender"] == "system" and conv["last_message_preview"] == "Hi Asha, your order is ready."
    assert conv["last_outbound_failed"] is False and conv["last_inbound_at"] is None
    (message,) = messages_of(conv["id"])
    assert message["id"] == result["message_id"]
    assert (message["direction"], message["sender"], message["kind"]) == ("out", "system", "template")
    assert message["body"] == "Hi Asha, your order is ready." and message["status"] == "accepted"
    assert message["template_name"] == "order_update" and message["template_language"] == "en"
    assert message["wa_message_id"] == result["wa_message_id"]


def test_system_send_leaves_the_mode_of_an_existing_chat_alone(inbox_world, site, graph):
    conv = inbox_world.conversation(site["connection"], TO, text="hi")
    repo.set_mode(conv["id"], "human", site["user"], "button")
    before = repo.get_conversation(conv["id"])
    result = send(site)
    assert result["conversation_id"] == conv["id"]
    after = repo.get_conversation(conv["id"])
    assert after["mode"] == "human" and after["mode_version"] == before["mode_version"]
    assert after["last_inbound_at"] == before["last_inbound_at"]  # a template does not reopen the window
    assert after["last_message_sender"] == "system" and after["needs_reply"] is False


def test_human_send_records_the_person_and_makes_them_a_participant(inbox_world, site, graph):
    conv = inbox_world.conversation(site["connection"], TO, text="hi")
    repo.set_mode(conv["id"], "human", site["user"], "template")
    result = send(site, sender=site["user"], conversation_id=conv["id"])
    (_, _, message) = messages_of(conv["id"])
    assert message["id"] == result["message_id"] and message["sender"] == "human"
    assert message["sender_user_id"] == site["user"]["id"] and message["sender_name"] == "Asha K"
    after = repo.get_conversation(conv["id"])
    assert after["last_message_sender"] == "human" and after["last_message_sender_name"] == "Asha K"
    assert after["needs_reply"] is False


def test_a_human_send_clears_a_handoff_request_but_a_system_send_does_not(inbox_world, site, graph):
    conv = inbox_world.conversation(site["connection"], TO, text="a person please")
    assert repo.flag_handoff(conv["id"])
    send(site)
    assert repo.get_conversation(conv["id"])["handoff_requested_at"] is not None
    send(site, sender=site["user"], conversation_id=conv["id"])
    cleared = repo.get_conversation(conv["id"])
    assert cleared["handoff_requested_at"] is None and cleared["needs_reply"] is False


def test_a_refused_send_is_recorded_failed_with_code_and_flags_the_chat(site, graph):
    graph["send"] = GraphResult(False, None, "HTTP 400: Template does not exist (code 132001)", 132001)
    result = send(site)
    assert result["ok"] is False and result["code"] == 132001
    (message,) = messages_of(result["conversation_id"])
    assert message["status"] == "failed" and message["error_code"] == 132001 and "132001" in message["error"]
    assert message["wa_message_id"] is None
    assert repo.get_conversation(result["conversation_id"])["last_outbound_failed"] is True


def test_a_later_status_webhook_updates_the_recorded_message(site, graph):
    result = send(site)
    assert repo.apply_status(result["wa_message_id"], "delivered", None, None) is True
    assert messages_of(result["conversation_id"])[0]["status"] == "delivered"


def test_an_inbox_write_failure_is_logged_and_the_send_result_still_returned(site, graph, monkeypatch, caplog):
    def boom(*args, **kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(outreach.inbox_repo, "record_template", boom)
    result = send(site)
    assert result["ok"] is True and result["wa_message_id"] and result["message_id"] is None
    assert "inbox write failed" in caplog.text
    # lead and bot memory are still done
    assert get_session_history(session_id_for(site["connection"]["phone_number_id"], TO)).messages


def test_a_request_that_cannot_be_sent_records_nothing(site, graph):
    with pytest.raises(outreach.OutreachError):
        outreach.send_template(site["connection"], TO, "order_update", "en", [])  # wrong number of values
    with pytest.raises(outreach.OutreachError):
        outreach.send_template(site["connection"], "12", "order_update", "en", ["x"])
    assert graph["sent"] == 0
    with db_pool.get_connection() as conn:
        count = conn.execute(
            "SELECT count(*) FROM wa_conversations WHERE connection_id = %s", (site["connection"]["id"],)
        ).fetchone()[0]
    assert count == 0


def test_get_or_create_never_makes_a_second_chat_for_the_same_number(inbox_world, site):
    connection, user = site["connection"], site["user"]
    first, created = repo.get_or_create_conversation(connection, TO, "human", user)
    inbox_world.conversation_ids.append(first["id"])
    again, created_again = repo.get_or_create_conversation(connection, TO, "bot", None)
    assert (created, created_again) == (True, False) and again["id"] == first["id"]
    assert again["mode"] == "human"  # an existing chat is returned untouched


def test_a_chat_a_person_starts_is_human_mode_with_an_event_and_a_participant(inbox_world, site):
    conv, created = repo.get_or_create_conversation(site["connection"], TO, "human", site["user"])
    inbox_world.conversation_ids.append(conv["id"])
    assert created and conv["mode"] == "human" and conv["mode_version"] == 1
    assert conv["mode_changed_by"] == site["user"]["id"] and conv["tenant_id"] == site["tenant"]["id"]
    (event,) = messages_of(conv["id"])
    assert (event["direction"], event["event"], event["body"]) == ("event", "chat_started", "Asha K started this chat")
    assert (
        repo.list_conversations(None, repo.Filters(view="mine", user_id=site["user"]["id"]), None, 10)[0]["id"]
        == (conv["id"])
    )


def test_a_chat_created_without_a_person_has_no_event_line(inbox_world, site):
    conv, created = repo.get_or_create_conversation(site["connection"], TO, "bot", None)
    inbox_world.conversation_ids.append(conv["id"])
    assert created and conv["mode"] == "bot" and conv["mode_version"] == 0 and messages_of(conv["id"]) == []


def test_get_or_create_rejects_an_unknown_mode(site):
    with pytest.raises(ValueError):
        repo.get_or_create_conversation(site["connection"], TO, "robot", None)


def test_record_template_on_a_missing_conversation_raises(site):
    with pytest.raises(repo.ConversationNotFound):
        repo.record_template(987654321, None, "x", "t", "en", True, None, None, None)


def test_a_status_that_arrives_before_the_row_is_applied_on_the_retry(site, graph, monkeypatch):
    import time

    from whatsapp import service

    monkeypatch.setattr(service, "STATUS_RETRY_SECONDS", 0.2)
    event = {"message_id": "wamid.early-1", "status": "delivered", "error": None, "code": None}
    conn = {"id": site["connection"]["id"]}
    service._handle_status(conn, event)  # nothing to update yet: a retry is scheduled
    graph["send"] = GraphResult(True, {"messages": [{"id": "wamid.early-1"}]})
    result = send(site)
    assert result["ok"] is True
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if repo.get_message(result["message_id"])["status"] == "delivered":
            break
        time.sleep(0.1)
    assert repo.get_message(result["message_id"])["status"] == "delivered"
