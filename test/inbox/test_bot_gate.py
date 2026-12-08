"""
The WhatsApp webhook flow with the inbox: every customer message is recorded, the bot gate never talks over a
person, a request for a person is flagged and alerted once, and statuses move the thread. The LLM, the classifier,
the Graph API and Slack are stubbed; the database is real Postgres.
"""

import logging
import threading
import time
import uuid

import pytest

from chat.history import read_history
from chat.outage import BUSY_REPLY, LLMUnavailable
from core import config, db_pool, throttle
from inbox import handoff
from inbox import repository as inbox_repo
from mcp_server import links
from summary import slack
from tenancy import repository as tenancy_repository
from whatsapp import repository as wa_repository
from whatsapp import service
from whatsapp.client import GraphResult

WA_ID = "917000000777"
GLOBAL_URL = "https://hooks.slack.com/services/T/global"


class Env:
    """The stubbed outside world of one test, plus helpers to deliver webhook events."""

    def __init__(self, conn: dict):
        self.conn = conn
        self.sent: list[str] = []
        self.drafts: list[str] = []
        self.detects: list[str] = []
        self.posts: list[dict] = []
        self.draft = lambda text: "Bot answer"  # replaced per test
        self.verdict = handoff.Verdict(False, 0, None)
        self.send_result = None  # None: ok with a fresh wamid
        self.on_send = None  # called after each send
        self.wamids: list[str] = []

    def text(self, text: str = "Hi there", wamid: str | None = None, wa_id: str = WA_ID) -> str:
        wamid = wamid or f"wamid.{uuid.uuid4().hex}"
        msg = {"from": wa_id, "id": wamid, "type": "text", "text": {"body": text}}
        self._deliver({"messages": [msg], "contacts": [{"wa_id": wa_id, "profile": {"name": "Asha"}}]})
        return wamid

    def media(self, kind: str = "image") -> str:
        wamid = f"wamid.{uuid.uuid4().hex}"
        self._deliver({"messages": [{"from": WA_ID, "id": wamid, "type": kind}]})
        return wamid

    def status(self, wamid: str, status: str) -> None:
        self._deliver({"statuses": [{"id": wamid, "status": status}]})

    def _deliver(self, value: dict) -> None:
        value["metadata"] = {"phone_number_id": self.conn["phone_number_id"]}
        service.handle_payload(
            self.conn,
            {"object": "whatsapp_business_account", "entry": [{"changes": [{"field": "messages", "value": value}]}]},
        )

    def conversation(self) -> dict:
        with db_pool.get_connection() as c:
            row = c.execute(
                "SELECT id FROM wa_conversations WHERE phone_number_id = %s AND wa_id = %s",
                (self.conn["phone_number_id"], WA_ID),
            ).fetchone()
        return inbox_repo.get_conversation(row[0])

    def rows(self, conversation_id: int) -> list[dict]:
        return list(reversed(inbox_repo.thread(conversation_id, None, 100)))

    def bot_rows(self, conversation_id: int) -> list[dict]:
        return [r for r in self.rows(conversation_id) if r["sender"] == "bot"]

    def session_id(self) -> str:
        return service.session_id_for(self.conn["phone_number_id"], WA_ID)


@pytest.fixture
def env(monkeypatch, inbox_world):
    tenant = inbox_world.tenant("gate")
    row = inbox_world.connection(tenant["key"])
    conn = {**row, "access_token": "tok", "app_secret": "sec"}
    e = Env(conn)
    e.tenant = tenant
    e.world = inbox_world

    def fake_draft(session_id, request_type, domain, text):
        e.drafts.append(text)
        return e.draft(text)

    def fake_detect(text, context=None, conversation_id=None):
        e.detects.append(text)
        return e.verdict

    def fake_send(pnid, token, to, body):
        e.sent.append(body)
        if e.on_send:
            e.on_send()
        if e.send_result is not None:
            return e.send_result
        wamid = f"wamid.out.{uuid.uuid4().hex}"
        e.wamids.append(wamid)
        return GraphResult(True, {"messages": [{"id": wamid}]})

    claims: dict[str, int] = {}

    def claim(key, interval=3600):
        claims[key] = claims.get(key, 0) + 1
        return claims[key] == 1

    monkeypatch.setattr(service, "draft_reply", fake_draft)
    monkeypatch.setattr(handoff, "detect", fake_detect)
    monkeypatch.setattr(service, "send_text", fake_send)
    monkeypatch.setattr(service, "notify_whatsapp_problem", lambda c, err: None)
    monkeypatch.setattr(slack, "post_to_slack", lambda payload, url=None: e.posts.append(payload))
    monkeypatch.setattr(throttle, "claim", claim)
    monkeypatch.setattr(tenancy_repository, "slack_routes", lambda keys: {})
    monkeypatch.setattr(config, "SLACK_WEBHOOK_URL", GLOBAL_URL)
    monkeypatch.setattr(links, "base_url", lambda: "https://chat.example.com")
    yield e
    session_id = e.session_id()
    with db_pool.get_connection() as c:
        c.execute("DELETE FROM chat_info WHERE session_id = %s", (session_id,))
        c.execute("DELETE FROM chat_table WHERE session_id = %s::uuid", (session_id,))


def _staff(env: Env) -> dict:
    return env.world.user(env.tenant["id"], display_name="Asha K")


# -- recording ----------------------------------------------------------------


def test_customer_and_bot_messages_are_recorded_with_their_statuses(env):
    env.text("What do you sell?")
    conv = env.conversation()
    rows = [r for r in env.rows(conv["id"]) if r["direction"] != "event"]
    assert [(r["direction"], r["sender"], r["body"], r["status"]) for r in rows] == [
        ("in", "customer", "What do you sell?", "received"),
        ("out", "bot", "Bot answer", "accepted"),
    ]
    assert rows[1]["wa_message_id"] == env.wamids[0]
    assert conv["needs_reply"] is False and conv["mode"] == "bot"
    assert conv["last_message_sender"] == "bot" and conv["contact_name"] == "Asha"
    assert env.drafts == ["What do you sell?"] and env.detects == ["What do you sell?"]


def test_the_bot_history_gets_the_customer_message_and_the_reply(env):
    env.text("What do you sell?")
    history = read_history(env.session_id())
    assert [(m["type"], m["content"]) for m in history] == [("human", "What do you sell?"), ("ai", "Bot answer")]


def test_a_redelivered_message_is_recorded_and_answered_once(env):
    wamid = env.text("Hello", wamid="wamid.redelivered.1" + uuid.uuid4().hex)
    env.text("Hello", wamid=wamid)
    conv = env.conversation()
    assert [r["body"] for r in env.rows(conv["id"]) if r["direction"] == "in"] == ["Hello"]
    assert len(env.sent) == 1 and len(env.bot_rows(conv["id"])) == 1


def test_a_status_webhook_moves_the_bot_message_to_delivered(env):
    env.text("Hello")
    conv = env.conversation()
    env.status(env.wamids[0], "delivered")
    assert env.bot_rows(conv["id"])[0]["status"] == "delivered"
    env.status(env.wamids[0], "sent")  # never backwards
    assert env.bot_rows(conv["id"])[0]["status"] == "delivered"
    env.status(env.wamids[0], "failed")
    assert env.bot_rows(conv["id"])[0]["status"] == "failed"


def test_a_send_refused_by_meta_is_stored_failed_and_flags_the_connection(env):
    env.send_result = GraphResult(False, error="HTTP 401: Error validating access token (code 190)", code=190)
    env.text("Hello")
    conv = env.conversation()
    row = env.bot_rows(conv["id"])[0]
    assert (row["status"], row["error_code"]) == ("failed", 190) and "401" in row["error"]
    assert conv["last_outbound_failed"] is True
    assert wa_repository.get_connection(env.conn["id"])["status"] == "needs_attention"
    assert len(env.sent) == 1


def test_the_log_lines_carry_ids_and_outcomes_but_never_text_or_numbers(env, caplog):
    caplog.set_level(logging.INFO)
    env.text("my secret question")
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("[INBOX]")]
    actions = [line.split()[1] for line in lines]
    assert actions == ["action=record_inbound", "action=bot_sent"]
    for line in lines:
        assert "conversation=" in line and "latency_ms=" in line and "user=-" in line
        assert "secret" not in line and WA_ID not in line and "Asha" not in line and "Bot answer" not in line


# -- human mode ----------------------------------------------------------------


def test_in_human_mode_nothing_is_drafted_classified_or_sent(env):
    env.text("first")
    conv = env.conversation()
    inbox_repo.set_mode(conv["id"], "human", _staff(env), "button")
    env.sent.clear()
    env.drafts.clear()
    env.detects.clear()
    env.posts.clear()
    env.text("Are you there?")
    env.text("Hello??")
    assert env.drafts == [] and env.detects == [] and env.sent == []
    current = env.conversation()
    assert current["needs_reply"] is True and current["last_message_sender"] == "customer"
    assert len(env.posts) == 1 and "/dashboard/inbox/?c=%d" % conv["id"] in env.posts[0]["text"]
    assert "waiting" in env.posts[0]["text"]
    assert [m["content"] for m in read_history(env.session_id()) if m["type"] == "human"][-2:] == [
        "Are you there?",
        "Hello??",
    ]
    assert [r["body"] for r in env.rows(conv["id"]) if r["direction"] == "in"] == [
        "first",
        "Are you there?",
        "Hello??",
    ]


def test_media_in_human_mode_is_recorded_and_alerts_without_a_reply(env):
    env.text("first")
    conv = env.conversation()
    inbox_repo.set_mode(conv["id"], "human", _staff(env), "button")
    env.sent.clear()
    env.posts.clear()
    env.media("image")
    assert env.sent == [] and len(env.posts) == 1
    last = env.rows(conv["id"])[-1]
    assert (last["direction"], last["kind"], last["status"]) == ("in", "image", "received")
    assert env.conversation()["needs_reply"] is True


def test_media_in_bot_mode_gets_the_text_only_notice_through_the_gate(env):
    env.media("audio")
    conv = env.conversation()
    rows = env.rows(conv["id"])
    assert [(r["direction"], r["kind"]) for r in rows] == [("in", "audio"), ("out", "text")]
    assert env.sent == [service.TEXT_ONLY_REPLY] and env.drafts == []
    assert read_history(env.session_id()) == []  # fixed notices are never bot memory


# -- the bot gate races -------------------------------------------------------


def test_a_takeover_committed_while_the_reply_is_drafted_sends_nothing(env, caplog):
    caplog.set_level(logging.INFO)
    env.text("hi")  # creates the chat
    conv = env.conversation()
    staff = _staff(env)
    env.sent.clear()
    caplog.clear()

    def draft(text):
        inbox_repo.set_mode(conv["id"], "human", staff, "button")
        return "too late"

    env.draft = draft
    env.text("second question")
    assert env.sent == []
    assert [r["body"] for r in env.bot_rows(conv["id"])] == ["Bot answer"]  # only the first, earlier reply
    suppressed = [r.getMessage() for r in caplog.records if "action=bot_suppressed" in r.getMessage()]
    assert len(suppressed) == 1 and f"conversation={conv['id']}" in suppressed[0]
    assert "too late" not in [m["content"] for m in read_history(env.session_id())]


def test_a_three_part_reply_is_cut_after_the_part_claimed_before_the_takeover(env, monkeypatch):
    env.text("hi")
    conv = env.conversation()
    staff = _staff(env)
    env.sent.clear()
    monkeypatch.setattr(service, "split_message", lambda text: ["part one", "part two", "part three"])
    env.on_send = lambda: inbox_repo.set_mode(conv["id"], "human", staff, "typing")
    env.text("tell me everything")
    assert env.sent == ["part one"]
    assert [r["body"] for r in env.bot_rows(conv["id"])][-1] == "part one"
    assert len(env.bot_rows(conv["id"])) == 2  # the first reply and part one
    assert read_history(env.session_id())[-1] == {"type": "ai", "content": "part one"}


def test_a_takeover_then_hand_back_during_one_reply_still_drops_the_stale_reply(env):
    env.text("hi")
    conv = env.conversation()
    staff = _staff(env)
    env.sent.clear()

    def draft(text):
        inbox_repo.set_mode(conv["id"], "human", staff, "button")
        inbox_repo.set_mode(conv["id"], "bot", staff, "button")
        return "stale"

    env.draft = draft
    env.text("question")
    assert env.sent == []
    env.draft = lambda text: "fresh"
    env.text("question again")  # the next message is answered normally
    assert env.sent == ["fresh"]


def test_the_blocked_fixed_reply_goes_through_the_gate_and_is_not_bot_memory(env, monkeypatch):
    monkeypatch.setattr(service.tenancy, "block_reply", lambda domain, session_id: "Your trial is over.")
    env.text("hello")
    conv = env.conversation()
    assert env.sent == ["Your trial is over."] and env.drafts == [] and env.detects == []
    assert [r["body"] for r in env.bot_rows(conv["id"])] == ["Your trial is over."]
    assert [m["type"] for m in read_history(env.session_id())] == ["human"]


def test_the_busy_and_fallback_texts_are_sent_but_not_remembered(env):
    def busy(text):
        raise LLMUnavailable("down")

    env.draft = busy
    env.text("one")

    def broken(text):
        raise RuntimeError("boom")

    env.draft = broken
    env.text("two")
    assert env.sent == [BUSY_REPLY, service.FALLBACK_REPLY]
    assert [m["type"] for m in read_history(env.session_id())] == ["human", "human"]
    assert len(env.bot_rows(env.conversation()["id"])) == 2


# -- person request ------------------------------------------------------------


def test_a_request_for_a_person_sends_only_the_fixed_reply_flags_the_chat_and_alerts_once(env):
    env.verdict = handoff.Verdict(True, 5, None)
    env.text("Can I talk to someone?")
    conv = env.conversation()
    assert env.sent == [handoff.HANDOFF_REPLY]
    assert conv["handoff_requested_at"] is not None and conv["needs_reply"] is True and conv["mode"] == "bot"
    events = [r for r in env.rows(conv["id"]) if r["direction"] == "event"]
    assert [(e["event"], e["body"]) for e in events] == [("person_requested", "Customer asked for a person")]
    assert len(env.posts) == 1
    assert f"/dashboard/inbox/?c={conv['id']}" in env.posts[0]["text"] and "asked for a person" in env.posts[0]["text"]
    assert read_history(env.session_id())[-1] == {"type": "ai", "content": handoff.HANDOFF_REPLY}

    env.text("hello? anyone?")  # a second request: the reply again, no second post and no second event line
    assert env.sent == [handoff.HANDOFF_REPLY, handoff.HANDOFF_REPLY]
    assert len(env.posts) == 1
    assert len([r for r in env.rows(conv["id"]) if r["direction"] == "event"]) == 1


def test_a_classifier_failure_gives_the_normal_reply_and_no_flag(env):
    env.verdict = handoff.Verdict(False, 15000, "Timeout")
    env.text("Can I talk to someone?")
    conv = env.conversation()
    assert env.sent == ["Bot answer"]
    assert conv["handoff_requested_at"] is None and conv["needs_reply"] is False
    assert env.posts == [] and [r for r in env.rows(conv["id"]) if r["direction"] == "event"] == []


def test_a_request_while_the_assistant_is_down_still_gets_the_fixed_reply(env):
    def busy(text):
        raise LLMUnavailable("down")

    env.draft = busy
    env.verdict = handoff.Verdict(True, 5, None)
    env.text("a person please")
    assert env.sent == [handoff.HANDOFF_REPLY]


def test_a_request_when_a_person_took_over_during_the_call_is_not_flagged_or_sent(env):
    env.text("hi")
    conv = env.conversation()
    staff = _staff(env)
    env.sent.clear()
    env.posts.clear()

    def draft(text):
        inbox_repo.set_mode(conv["id"], "human", staff, "button")
        return "x"

    env.draft = draft
    env.verdict = handoff.Verdict(True, 5, None)
    env.text("a person please")
    assert env.sent == []
    current = env.conversation()
    assert current["handoff_requested_at"] is None and current["mode"] == "human"


def test_a_takeover_between_detection_and_flagging_posts_no_alert_and_sends_nothing(env, monkeypatch):
    env.text("hi")
    conv = env.conversation()
    staff = _staff(env)
    env.sent.clear()
    env.posts.clear()

    def detect(text, context=None, conversation_id=None):
        inbox_repo.set_mode(conv["id"], "human", staff, "button")  # committed after detection, before flagging
        return handoff.Verdict(True, 5, None)

    monkeypatch.setattr(handoff, "detect", detect)
    env.text("a person please")
    assert env.sent == []
    assert env.posts == []
    current = env.conversation()
    assert current["handoff_requested_at"] is None and current["mode"] == "human"


def test_a_stuck_classifier_delays_the_reply_by_about_the_timeout_only(env, monkeypatch):
    release = threading.Event()

    def stuck(text, context=None, conversation_id=None):
        release.wait(30)
        return handoff.Verdict(True, 0, None)

    monkeypatch.setattr(handoff, "detect", stuck)
    monkeypatch.setattr(config, "HANDOFF_TIMEOUT_SECONDS", 0.4)
    started = time.monotonic()
    try:
        env.text("Can I talk to someone?")
        elapsed = time.monotonic() - started
    finally:
        release.set()
    assert 0.4 <= elapsed < 5
    conv = env.conversation()
    assert env.sent == ["Bot answer"]
    assert conv["handoff_requested_at"] is None and conv["needs_reply"] is False
    assert env.posts == []


def test_a_failing_mark_sent_does_not_stop_the_other_parts_of_a_reply(env, monkeypatch, caplog):
    env.text("hi")
    env.sent.clear()
    monkeypatch.setattr(service, "split_message", lambda text: ["part one", "part two", "part three"])
    real = inbox_repo.mark_sent
    calls = []

    def flaky(*args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            raise RuntimeError("db down: secret-detail")
        return real(*args, **kwargs)

    monkeypatch.setattr(inbox_repo, "mark_sent", flaky)
    with caplog.at_level(logging.INFO):
        env.text("tell me everything")
    assert env.sent == ["part one", "part two", "part three"]
    assert "secret-detail" not in caplog.text and "RuntimeError" in caplog.text


# -- the connection's site changes -----------------------------------------------


def test_moving_a_connection_to_another_site_moves_its_chats_to_that_tenant(env, monkeypatch):
    monkeypatch.setattr(config, "CHATBOT0_SECRET_KEY", "unit-test-secret-key")
    env.text("hi")
    conv = env.conversation()
    other = env.world.tenant("gate-other")
    assert conv["tenant_id"] == env.tenant["id"]
    assert wa_repository.update_credentials(env.conn["id"], domain_key=other["key"]) is True
    moved = inbox_repo.get_conversation(conv["id"])
    assert (moved["domain_key"], moved["tenant_id"]) == (other["key"], other["id"])
    # the token alone changes nothing about the chat
    assert wa_repository.update_credentials(env.conn["id"], access_token="new-token") is True
    assert inbox_repo.get_conversation(conv["id"])["domain_key"] == other["key"]
