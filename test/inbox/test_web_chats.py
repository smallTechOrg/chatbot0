"""
Website chats in the inbox (SMA-174 phase 1a): recording from POST /chat, the list / thread API for the web channel,
the read-only rule, the schema change and the resumable backfill of existing web chats. Real Postgres; the model and
Meta are faked.
"""

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from conftest import sign_in
from psycopg.rows import dict_row

from chat.outage import BUSY_REPLY, LLMUnavailable
from core import db_pool
from core.config import table_name
from inbox import backfill, repository
from inbox import schema as inbox_schema
from inbox import web as inbox_web
from tenancy.service import TRIAL_LIMIT_REPLY
from whatsapp.service import session_id_for

BASE = "/api/inbox"


class Site:
    """A tenant with one domain, a signed-in-able user, and removal of every web conversation made for it."""

    def __init__(self, inbox_world, world):
        self.world = world
        self.inbox_world = inbox_world
        self.tenant = inbox_world.tenant("Web")
        self.key = self.tenant["key"]
        self.user = inbox_world.user(self.tenant["id"], f"web-{uuid.uuid4().hex[:6]}@inbox-test.invalid", "Wanda")
        self.sessions: list[str] = []
        with db_pool.get_connection() as conn:
            self.address = conn.execute("SELECT address FROM domains WHERE key = %s", (self.key,)).fetchone()[0]

    def session(self) -> str:
        sid = str(uuid.uuid4())
        self.sessions.append(sid)
        self.world.sessions.append(sid)
        return sid

    def conversation(self, session_id: str) -> dict | None:
        with db_pool.get_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT * FROM wa_conversations WHERE session_id = %s", (session_id,))
            return cur.fetchone()

    def thread(self, session_id: str) -> list[dict]:
        with db_pool.get_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT m.* FROM wa_messages m JOIN wa_conversations c ON c.id = m.conversation_id "
                "WHERE c.session_id = %s ORDER BY m.id",
                (session_id,),
            )
            return cur.fetchall()


@pytest.fixture
def site(inbox_world, world):
    built = Site(inbox_world, world)
    yield built
    with db_pool.get_connection() as conn:
        conn.execute("DELETE FROM wa_conversations WHERE session_id = ANY(%s)", (built.sessions,))
        conn.execute(f'DELETE FROM "{table_name}" WHERE session_id = ANY(%s::uuid[])', (built.sessions,))
        conn.execute("DELETE FROM chat_info WHERE session_id = ANY(%s)", (built.sessions,))


def as_user(app, user):
    http = app.test_client()
    return http, {"X-CSRF-Token": sign_in(http, user["email"])}


def history_row(session_id: str, kind: str, content: str, at: datetime) -> int:
    message = {"type": kind, "data": {"content": content, "additional_kwargs": {}, "type": kind}}
    with db_pool.get_connection() as conn:
        return conn.execute(
            f'INSERT INTO "{table_name}" (session_id, message, created_at) VALUES (%s::uuid, %s::jsonb, %s) '
            "RETURNING id",
            (session_id, json.dumps(message), at),
        ).fetchone()[0]


def chat_info(session_id: str, domain: str, name: str | None = None, channel: str | None = "web") -> int:
    with db_pool.get_connection() as conn:
        return conn.execute(
            "INSERT INTO chat_info (session_id, request_type, domain, channel, contact_name, created_at) "
            "VALUES (%s, 'sales', %s, %s, %s, now()) RETURNING id",
            (session_id, domain, channel, name),
        ).fetchone()[0]


# -- recording --------------------------------------------------------------------------------------------------


def test_an_exchange_creates_a_web_conversation_with_both_messages(site):
    sid = site.session()
    conversation_id = repository.record_web_exchange(sid, site.key, "Do you ship abroad?", "Yes, worldwide.", 2.0)
    row = site.conversation(sid)
    assert row["id"] == conversation_id
    assert row["channel"] == "web" and row["mode"] == "bot" and row["mode_version"] == 0
    assert row["connection_id"] is None and row["phone_number_id"] is None and row["wa_id"] is None
    assert row["domain_key"] == site.key and row["tenant_id"] == site.tenant["id"]
    assert row["last_message_sender"] == "bot" and row["last_message_preview"] == "Yes, worldwide."
    assert row["needs_reply"] is False and row["handoff_requested_at"] is None
    thread = site.thread(sid)
    assert [(m["direction"], m["sender"], m["kind"], m["body"], m["status"]) for m in thread] == [
        ("in", "customer", "text", "Do you ship abroad?", "received"),
        ("out", "bot", "text", "Yes, worldwide.", "sent"),
    ]
    # the visitor's message is dated from the start of the request, before the answer
    assert thread[0]["created_at"] < thread[1]["created_at"]
    assert row["last_inbound_at"] == thread[0]["created_at"]
    assert row["last_inbound_at"] < row["last_message_at"] == thread[1]["created_at"]


def test_the_next_exchange_appends_to_the_same_conversation(site):
    sid = site.session()
    first = repository.record_web_exchange(sid, site.key, "Hi", "Hello!", 0.5)
    second = repository.record_web_exchange(sid, site.key, "Price?", "From 10 dollars.", 0.5)
    assert first == second
    assert [m["body"] for m in site.thread(sid)] == ["Hi", "Hello!", "Price?", "From 10 dollars."]
    assert site.conversation(sid)["last_message_preview"] == "From 10 dollars."


def test_older_history_is_brought_in_before_the_live_messages_and_never_doubles(site):
    """The greeting (and older history) is imported once; the exchange the engine just stored is not."""
    sid = site.session()
    now = datetime.now(UTC)
    greeting = history_row(sid, "ai", "Welcome! Ask me anything.", now - timedelta(minutes=5))
    # what the chat engine stores for this very exchange: after the request started (elapsed 3 s)
    history_row(sid, "human", "Hello", now + timedelta(seconds=1))
    history_row(sid, "ai", "Hi there", now + timedelta(seconds=2))
    repository.record_web_exchange(sid, site.key, "Hello", "Hi there", 3.0)
    thread = site.thread(sid)
    assert [(m["sender"], m["body"]) for m in thread] == [
        ("bot", "Welcome! Ask me anything."),
        ("customer", "Hello"),
        ("bot", "Hi there"),
    ]
    assert thread[0]["legacy_history_id"] == greeting and thread[1]["legacy_history_id"] is None
    repository.record_web_exchange(sid, site.key, "More", "Sure.", 1.0)
    assert len(site.thread(sid)) == 5


def test_the_contact_name_follows_lead_capture(site):
    sid = site.session()
    repository.record_web_exchange(sid, site.key, "Hi", "Hello", 0.1)
    assert site.conversation(sid)["contact_name"] is None
    chat_info(sid, site.key, name="Asha K")
    repository.record_web_exchange(sid, site.key, "I'm Asha", "Nice to meet you", 0.1)
    assert site.conversation(sid)["contact_name"] == "Asha K"


def test_a_visitor_cannot_write_into_a_whatsapp_chat_by_sending_its_session_id(site, inbox_world):
    connection = inbox_world.connection(site.key)
    whatsapp = inbox_world.conversation(connection, text="hello")
    assert repository.record_web_exchange(whatsapp["session_id"], site.key, "x", "y", 0.1) is None
    after = repository.get_conversation(whatsapp["id"])
    assert after["channel"] == "whatsapp" and after["last_message_preview"] == "hello"
    assert [m["body"] for m in repository.thread(whatsapp["id"], None, 10)] == ["hello"]


def test_recording_never_raises(site, monkeypatch, caplog):
    def broken(*args, **kwargs):
        raise RuntimeError("database down")

    monkeypatch.setattr(repository, "record_web_exchange", broken)
    inbox_web.record_exchange(site.session(), site.key, "Hi", "Hello", 0.0)
    assert "could not record the web exchange" in caplog.text


# -- POST /chat -------------------------------------------------------------------------------------------------


def post_chat(app, site, session_id, text="Hello there"):
    return app.test_client().post(
        "/chat",
        json={"input": text, "session_id": session_id, "request_type": "sales"},
        headers={"Origin": f"http://{site.address}"},
    )


def test_chat_records_the_exchange_and_holds_no_connection_during_the_answer(app, site, monkeypatch):
    held = []

    def answer(text, session_id, request_type, domain):
        held.append(db_pool.held_connections())
        return "Bot answer"

    monkeypatch.setattr("api.chat.get_bot_response", answer)
    sid = site.session()
    response = post_chat(app, site, sid)
    assert response.status_code == 200 and response.get_json()["response"] == "Bot answer"
    assert held == [0]
    assert [(m["sender"], m["body"]) for m in site.thread(sid)] == [("customer", "Hello there"), ("bot", "Bot answer")]
    assert site.conversation(sid)["domain_key"] == site.key


def test_chat_records_the_busy_reply_the_visitor_saw(app, site, monkeypatch):
    def down(*args):
        raise LLMUnavailable("all models down")

    monkeypatch.setattr("api.chat.get_bot_response", down)
    sid = site.session()
    response = post_chat(app, site, sid)
    assert response.get_json()["degraded"] is True
    assert [(m["sender"], m["body"]) for m in site.thread(sid)] == [("customer", "Hello there"), ("bot", BUSY_REPLY)]


def test_chat_records_the_blocked_reply(app, site, monkeypatch):
    monkeypatch.setattr("api.chat.tenancy.block_reply", lambda domain, session: TRIAL_LIMIT_REPLY)
    monkeypatch.setattr("api.chat.get_bot_response", lambda *a: pytest.fail("the model must not run"))
    sid = site.session()
    response = post_chat(app, site, sid)
    assert response.get_json()["response"] == TRIAL_LIMIT_REPLY
    assert [m["body"] for m in site.thread(sid)] == ["Hello there", TRIAL_LIMIT_REPLY]


def test_a_recording_failure_does_not_cost_the_visitor_their_answer(app, site, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr("api.chat.get_bot_response", lambda *a: "Still answered")
    monkeypatch.setattr(repository, "record_web_exchange", broken)
    sid = site.session()
    response = post_chat(app, site, sid)
    assert response.status_code == 200 and response.get_json()["response"] == "Still answered"
    assert site.conversation(sid) is None


# -- the API ----------------------------------------------------------------------------------------------------


def test_the_list_and_thread_show_web_chats(app, site, inbox_world):
    sid = site.session()
    repository.record_web_exchange(sid, site.key, "Do you ship?", "Yes.", 1.0)
    connection = inbox_world.connection(site.key)
    whatsapp = inbox_world.conversation(connection, name="Ravi", text="hi on whatsapp")
    http, _ = as_user(app, site.user)

    everything = http.get(f"{BASE}/conversations").get_json()["conversations"]
    rows = {r["channel"]: r for r in everything}
    web = rows["web"]
    assert web["connection_id"] is None and web["business_number"] is None and web["wa_id"] is None
    assert web["window_closes_at"] is None and web["mode"] == "bot" and web["needs_reply"] is False
    assert web["domain_key"] == site.key
    assert web["display_name"] == f"Web visitor {sid[-4:]}"
    assert rows["whatsapp"]["id"] == whatsapp["id"] and rows["whatsapp"]["window_closes_at"] is not None

    only_web = http.get(f"{BASE}/conversations?channel=web").get_json()["conversations"]
    assert [r["id"] for r in only_web] == [web["id"]]
    only_whatsapp = http.get(f"{BASE}/conversations?channel=whatsapp").get_json()["conversations"]
    assert [r["id"] for r in only_whatsapp] == [whatsapp["id"]]
    assert http.get(f"{BASE}/conversations?channel=sms").status_code == 400

    opened = http.get(f"{BASE}/conversations/{web['id']}").get_json()
    assert [(m["sender"], m["body"]) for m in opened["messages"]] == [("customer", "Do you ship?"), ("bot", "Yes.")]
    assert opened["conversation"]["channel"] == "web"


def test_the_other_filters_work_for_web_chats(app, site):
    first, second = site.session(), site.session()
    repository.record_web_exchange(first, site.key, "Hi", "Hello", 0.1)
    repository.record_web_exchange(second, site.key, "Hi", "Hello", 0.1)
    chat_info(second, site.key, name="Asha Kapoor")
    repository.record_web_exchange(second, site.key, "Asha here", "Hello Asha", 0.1)
    http, _ = as_user(app, site.user)
    found = http.get(f"{BASE}/conversations?q=kapoor").get_json()["conversations"]
    assert [r["session_id"] for r in found] == [second]
    by_site = http.get(f"{BASE}/conversations?domain={site.key}").get_json()["conversations"]
    assert {r["session_id"] for r in by_site} == {first, second}
    assert http.get(f"{BASE}/conversations?view=needs_reply").get_json()["conversations"] == []
    # newest message first
    assert [r["session_id"] for r in by_site] == [second, first]


def test_changes_report_new_web_messages_and_respect_the_channel(app, site):
    http, _ = as_user(app, site.user)
    since = http.get(f"{BASE}/conversations").get_json()["since"]
    sid = site.session()
    repository.record_web_exchange(sid, site.key, "Hi", "Hello", 0.1)
    changed = http.get(f"{BASE}/conversations/changes?since={since}").get_json()["conversations"]
    assert [(r["session_id"], r["channel"]) for r in changed] == [(sid, "web")]
    assert http.get(f"{BASE}/conversations/changes?since={since}&channel=whatsapp").get_json()["conversations"] == []
    cid = changed[0]["id"]
    thread = http.get(f"{BASE}/conversations/{cid}/changes?since={since}").get_json()
    assert [m["body"] for m in thread["messages"]] == ["Hi", "Hello"]


def test_web_chats_follow_the_tenant_rule(app, site, inbox_world):
    sid = site.session()
    repository.record_web_exchange(sid, site.key, "Hi", "Hello", 0.1)
    cid = site.conversation(sid)["id"]
    other = inbox_world.tenant("Other")
    stranger = inbox_world.user(other["id"], f"s-{uuid.uuid4().hex[:6]}@inbox-test.invalid", "Stranger")
    http, _ = as_user(app, stranger)
    assert http.get(f"{BASE}/conversations/{cid}").status_code == 404
    assert sid not in [r["session_id"] for r in http.get(f"{BASE}/conversations").get_json()["conversations"]]


def test_web_chats_are_read_only(app, site):
    sid = site.session()
    repository.record_web_exchange(sid, site.key, "Hi", "Hello", 0.1)
    cid = site.conversation(sid)["id"]
    http, csrf = as_user(app, site.user)
    attempts = {
        "takeover": http.post(f"{BASE}/conversations/{cid}/takeover", json={"reason": "button"}, headers=csrf),
        "handback": http.post(f"{BASE}/conversations/{cid}/handback", headers=csrf),
        "text": http.post(f"{BASE}/conversations/{cid}/messages", json={"text": "hi"}, headers=csrf),
        "template": http.post(
            f"{BASE}/conversations/{cid}/template",
            json={"template": "t", "language": "en", "body_params": []},
            headers=csrf,
        ),
        "media": http.post(
            f"{BASE}/conversations/{cid}/media",
            data={"file": (__import__("io").BytesIO(b"x"), "a.png")},
            content_type="multipart/form-data",
            headers=csrf,
        ),
    }
    for name, response in attempts.items():
        body = response.get_json()
        assert response.status_code == 409 and body["code"] == "web_read_only", (name, body)
        assert body["error"] == "Replying to website chats is coming soon." or body.get("message")
    row = site.conversation(sid)
    assert row["mode"] == "bot" and row["mode_version"] == 0
    assert [m["body"] for m in site.thread(sid)] == ["Hi", "Hello"]


def test_filters_list_the_sites_of_the_tenant(app, site):
    http, _ = as_user(app, site.user)
    assert site.key in http.get(f"{BASE}/filters").get_json()["domain_keys"]


# -- the schema -------------------------------------------------------------------------------------------------


def test_the_schema_step_is_idempotent_and_keeps_the_checks():
    with db_pool.get_connection() as conn:
        inbox_schema.ensure_inbox_tables(conn)
        inbox_schema.ensure_inbox_tables(conn)
        nullable = dict(
            conn.execute(
                "SELECT column_name, is_nullable FROM information_schema.columns "
                "WHERE table_name = 'wa_conversations' AND column_name IN ('connection_id','phone_number_id','wa_id')"
            ).fetchall()
        )
        assert set(nullable.values()) == {"YES"}
        names = {
            r[0] for r in conn.execute("SELECT conname FROM pg_constraint WHERE conname LIKE 'wa_conversations_%'")
        }
        assert {"wa_conversations_channel_check", "wa_conversations_whatsapp_keys_check"} <= names


def test_the_database_refuses_a_whatsapp_row_without_its_keys_and_an_unknown_channel():
    sid = str(uuid.uuid4())
    for channel in ("whatsapp", "sms"):
        with pytest.raises(Exception, match="check"), db_pool.get_connection() as conn:
            conn.execute(
                "INSERT INTO wa_conversations (channel, session_id, domain_key) VALUES (%s, %s, 'X')", (channel, sid)
            )
    with db_pool.get_connection() as conn:
        assert conn.execute("SELECT count(*) FROM wa_conversations WHERE session_id = %s", (sid,)).fetchone()[0] == 0


# -- the backfill -----------------------------------------------------------------------------------------------


def run_web_backfill() -> None:
    with db_pool.get_connection() as conn:
        backfill.import_legacy_web(conn)


def mark() -> int:
    with db_pool.get_connection() as conn:
        return conn.execute("SELECT last_web_chat_info_id FROM inbox_backfill_state WHERE id = 1").fetchone()[0]


@pytest.fixture
def legacy(site):
    """The mark starts just before the chats made here, so other data in the shared test database is not imported."""
    with db_pool.get_connection() as conn:
        saved = mark()
        top = conn.execute("SELECT COALESCE(max(id), 0) FROM chat_info").fetchone()[0]
        conn.execute("UPDATE inbox_backfill_state SET last_web_chat_info_id = %s WHERE id = 1", (top,))
    yield site
    with db_pool.get_connection() as conn:
        conn.execute("UPDATE inbox_backfill_state SET last_web_chat_info_id = %s WHERE id = 1", (saved,))


def test_existing_web_chats_become_conversations_with_their_history(legacy):
    now = datetime.now(UTC)
    sid, greeting_only = legacy.session(), legacy.session()
    chat_info(sid, legacy.key, name="Asha K")
    ids = [
        history_row(sid, "ai", "Welcome!", now - timedelta(hours=3)),
        history_row(sid, "human", "Price?", now - timedelta(hours=2)),
        history_row(sid, "ai", "From 10.", now - timedelta(hours=1)),
    ]
    chat_info(greeting_only, legacy.key)
    history_row(greeting_only, "ai", "Welcome!", now - timedelta(hours=1))
    run_web_backfill()

    row = legacy.conversation(sid)
    assert row["channel"] == "web" and row["contact_name"] == "Asha K" and row["wa_id"] is None
    assert row["domain_key"] == legacy.key and row["tenant_id"] == legacy.tenant["id"]
    assert row["mode"] == "bot" and row["needs_reply"] is False and row["live_since"] is None
    thread = legacy.thread(sid)
    assert [(m["direction"], m["sender"], m["body"]) for m in thread] == [
        ("out", "bot", "Welcome!"),
        ("in", "customer", "Price?"),
        ("out", "bot", "From 10."),
    ]
    assert [m["legacy_history_id"] for m in thread] == ids
    assert row["last_message_preview"] == "From 10." and row["last_message_sender"] == "bot"
    assert row["last_inbound_at"] == thread[1]["created_at"]
    assert legacy.conversation(greeting_only) is None  # nobody wrote: not a conversation


def test_old_chats_other_channels_and_broken_rows_are_skipped(legacy):
    now = datetime.now(UTC)
    old, whatsapp, no_site = legacy.session(), legacy.session(), legacy.session()
    chat_info(old, legacy.key)
    history_row(old, "human", "long ago", now - timedelta(days=30))
    chat_info(whatsapp, legacy.key, channel="whatsapp")
    history_row(whatsapp, "human", "on whatsapp", now)
    chat_info(no_site, None)
    history_row(no_site, "human", "from nowhere", now)
    with db_pool.get_connection() as conn:  # a session id that is not a uuid cannot have chat_table rows
        conn.execute(
            "INSERT INTO chat_info (session_id, domain, channel) VALUES ('not-a-uuid', %s, 'web')", (legacy.key,)
        )
    try:
        run_web_backfill()
    finally:
        with db_pool.get_connection() as conn:
            conn.execute("DELETE FROM chat_info WHERE session_id = 'not-a-uuid'")
    for sid in (old, whatsapp, no_site, "not-a-uuid"):
        assert legacy.conversation(sid) is None


def test_a_second_run_changes_nothing_and_a_reset_mark_never_doubles(legacy):
    sid = legacy.session()
    chat_info(sid, legacy.key)
    history_row(sid, "human", "Hello", datetime.now(UTC) - timedelta(minutes=5))
    run_web_backfill()
    before = legacy.thread(sid)
    run_web_backfill()
    with db_pool.get_connection() as conn:
        conn.execute("UPDATE inbox_backfill_state SET last_web_chat_info_id = 0 WHERE id = 1")
    run_web_backfill()
    assert legacy.thread(sid) == before and len(before) == 1


def test_a_chat_that_already_has_a_live_conversation_is_left_alone(legacy):
    sid = legacy.session()
    chat_info(sid, legacy.key)
    history_row(sid, "human", "Hello", datetime.now(UTC) - timedelta(seconds=30))
    repository.record_web_exchange(sid, legacy.key, "Hello", "Hi", 60.0)
    before = legacy.thread(sid)
    run_web_backfill()
    assert legacy.thread(sid) == before


def test_the_backfill_works_in_small_batches_and_resumes(legacy, monkeypatch):
    monkeypatch.setattr(backfill, "WEB_BATCH", 2)
    sessions = [legacy.session() for _ in range(5)]
    now = datetime.now(UTC)
    last = 0
    for sid in sessions:
        last = chat_info(sid, legacy.key)
        history_row(sid, "human", "Hi", now - timedelta(minutes=1))

    # out of time after the first batch: two chats are in, the mark stands just after them
    monkeypatch.setattr(backfill, "WEB_BUDGET_SECONDS", -1.0)
    run_web_backfill()
    assert [legacy.conversation(s) is not None for s in sessions] == [True, True, False, False, False]
    assert mark() == last - 3

    monkeypatch.setattr(backfill, "WEB_BUDGET_SECONDS", 60.0)
    run_web_backfill()
    assert all(legacy.conversation(s) is not None for s in sessions)
    assert mark() == last
    assert all(len(legacy.thread(s)) == 1 for s in sessions)


def test_a_failing_batch_is_rolled_back_and_logged(legacy, monkeypatch, caplog):
    sid = legacy.session()
    chat_info(sid, legacy.key)
    history_row(sid, "human", "Hello", datetime.now(UTC))
    before = mark()

    def broken(cur):
        cur.execute("INSERT INTO wa_conversations (channel, session_id, domain_key) VALUES ('web', %s, 'X')", (sid,))
        raise RuntimeError("boom")

    monkeypatch.setattr(backfill, "_web_batch", broken)
    run_web_backfill()
    assert "web backfill failed" in caplog.text
    assert legacy.conversation(sid) is None and mark() == before


def test_whatsapp_conversations_keep_working_next_to_web_ones(site, inbox_world):
    connection = inbox_world.connection(site.key)
    conversation = inbox_world.conversation(connection, "919800000042", name="Ravi", text="hi")
    assert conversation["channel"] == "whatsapp"
    assert conversation["session_id"] == session_id_for(connection["phone_number_id"], "919800000042")
    again = inbox_world.inbound(conversation, "second")
    assert again.created and again.conversation_id == conversation["id"]
