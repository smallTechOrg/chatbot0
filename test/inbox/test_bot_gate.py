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
from inbox import bot_loop, handoff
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
        self.draft_kwargs: list[dict] = []  # what each draft was asked with (note, capture_lead)
        self.detects: list[str] = []
        self.posts: list[dict] = []
        self.draft = lambda text: "Bot answer"  # replaced per test
        self.redraft = None  # when set, answers the draft made with the person-requested note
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

    def fake_draft(session_id, request_type, domain, text, **kwargs):
        e.drafts.append(text)
        e.draft_kwargs.append(kwargs)
        if kwargs.get("note") == handoff.PERSON_REQUESTED_NOTE and e.redraft is not None:
            return e.redraft(text)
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
    # fixed notices are never bot memory; the customer's file is
    assert read_history(env.session_id()) == [{"type": "human", "content": "[Customer sent an audio message]"}]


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


def test_a_request_for_a_person_gets_the_bots_own_helpful_reply_flags_the_chat_and_alerts_once(env):
    env.redraft = lambda text: "Sure, I've asked a team member to join. Meanwhile, what are you looking for?"
    env.verdict = handoff.Verdict(True, 5, None)
    env.text("Can I talk to someone?")
    conv = env.conversation()
    assert env.sent == ["Sure, I've asked a team member to join. Meanwhile, what are you looking for?"]
    # the first draft was made without a note; the second carries the person-requested note and skips lead capture
    assert env.draft_kwargs == [{}, {"note": handoff.PERSON_REQUESTED_NOTE, "capture_lead": False}]
    assert conv["handoff_requested_at"] is not None and conv["needs_reply"] is True and conv["mode"] == "bot"
    events = [r for r in env.rows(conv["id"]) if r["direction"] == "event"]
    assert [(e["event"], e["body"]) for e in events] == [("person_requested", "Customer asked for a person")]
    assert len(env.posts) == 1
    assert f"/dashboard/inbox/?c={conv['id']}" in env.posts[0]["text"] and "asked for a person" in env.posts[0]["text"]
    assert env.posts[0]["text"].startswith("<!channel> ")
    assert read_history(env.session_id())[-1] == {"type": "ai", "content": env.sent[0]}


def test_the_replies_after_a_request_carry_the_pending_note_and_do_not_repeat_the_fixed_text(env):
    env.redraft = lambda text: "I've asked a team member to join."
    env.verdict = handoff.Verdict(True, 5, None)
    env.text("Can I talk to someone?")
    env.draft_kwargs.clear()
    env.text("hello? anyone?")  # asks again while the chat is flagged and nobody has joined
    assert env.sent == ["I've asked a team member to join.", "Bot answer"]
    assert env.draft_kwargs == [{"note": handoff.PERSON_PENDING_NOTE}]  # one draft only: no second call
    assert len(env.posts) == 1  # throttled
    conv = env.conversation()
    assert len([r for r in env.rows(conv["id"]) if r["direction"] == "event"]) == 1
    env.verdict = handoff.Verdict(False, 5, None)
    env.draft_kwargs.clear()
    env.text("what do you charge?")
    assert env.draft_kwargs == [{"note": handoff.PERSON_PENDING_NOTE}]  # still waiting for a person: never denied


def test_a_chat_without_a_request_gets_no_note(env):
    env.text("what do you do?")
    assert env.draft_kwargs == [{}]


def test_a_failing_second_draft_falls_back_to_the_fixed_reply(env):
    def broken(text):
        raise RuntimeError("model hiccup")

    env.redraft = broken
    env.verdict = handoff.Verdict(True, 5, None)
    env.text("a person please")
    assert env.sent == [handoff.HANDOFF_REPLY]
    assert env.conversation()["handoff_requested_at"] is not None and len(env.posts) == 1
    assert read_history(env.session_id())[-1] == {"type": "ai", "content": handoff.HANDOFF_REPLY}


def test_a_slow_second_draft_falls_back_to_the_fixed_reply_after_the_timeout(env, monkeypatch):
    release = threading.Event()

    def slow(text):
        release.wait(30)
        return "too late"

    env.redraft = slow
    monkeypatch.setattr(config, "PERSON_REDRAFT_TIMEOUT_SECONDS", 0.4)
    env.verdict = handoff.Verdict(True, 5, None)
    started = time.monotonic()
    try:
        env.text("a person please")
        elapsed = time.monotonic() - started
    finally:
        release.set()
    assert 0.4 <= elapsed < 5 and env.sent == [handoff.HANDOFF_REPLY]


def test_the_second_draft_runs_without_a_pooled_connection(env):
    held = []

    def redraft(text):
        held.append(db_pool.held_connections())
        return "I've asked a team member."

    env.redraft = redraft
    env.verdict = handoff.Verdict(True, 5, None)
    env.text("a person please")
    assert held == [0]


def test_a_request_never_hands_the_chat_over(env):
    env.redraft = lambda text: "I've asked a team member to join."
    env.verdict = handoff.Verdict(True, 5, None)
    env.text("a person please")
    env.verdict = handoff.Verdict(False, 5, None)
    env.text("anyone yet?")
    assert env.conversation()["mode"] == "bot" and len(env.sent) == 2  # the bot kept answering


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


# -- the customer's files are in the bot's memory -----------------------------


def _media_event(env, kind: str, **fields) -> None:
    env._deliver({"messages": [{"from": WA_ID, "id": f"wamid.{uuid.uuid4().hex}", "type": kind, kind: fields}]})


def test_a_photo_with_a_caption_is_noted_in_the_bot_history_in_bot_mode(env, monkeypatch):
    monkeypatch.setattr("inbox.media.fetch_and_store", lambda *a, **k: None)
    _media_event(env, "image", id="m1", mime_type="image/jpeg", caption="my receipt")
    assert read_history(env.session_id()) == [{"type": "human", "content": "[Customer sent a photo] my receipt"}]


def test_a_document_is_noted_in_the_bot_history_in_human_mode_too(env, monkeypatch):
    monkeypatch.setattr("inbox.media.fetch_and_store", lambda *a, **k: None)
    env.text("first")
    conv = env.conversation()
    inbox_repo.set_mode(conv["id"], "human", _staff(env), "button")
    _media_event(env, "document", id="m2", mime_type="application/pdf", filename="quote.pdf")
    history = read_history(env.session_id())
    assert history[-1] == {"type": "human", "content": "[Customer sent a document: quote.pdf]"}


def test_a_history_failure_never_stops_the_media_flow(env, monkeypatch):
    def broken(session_id):
        raise RuntimeError("history down")

    monkeypatch.setattr(service, "get_session_history", broken)
    env.media("image")
    assert env.sent == [service.TEXT_ONLY_REPLY]


# -- a hand back answers the message that is waiting --------------------------


@pytest.fixture
def back(env, monkeypatch):
    """A staff user and a chat in human mode where the customer wrote last; `hand_back()` hands it back."""
    from core import crypto
    from inbox import service as inbox_service

    monkeypatch.setattr(config, "CHATBOT0_SECRET_KEY", "unit-test-secret-key")
    with db_pool.get_connection() as c:
        c.execute(
            "UPDATE whatsapp_connections SET access_token_enc = %s, app_secret_enc = %s WHERE id = %s",
            (crypto.encrypt("EAAtoken"), crypto.encrypt("secret"), env.conn["id"]),
        )
    env.text("hello")
    conv = env.conversation()
    staff = _staff(env)
    inbox_repo.set_mode(conv["id"], "human", staff, "button")
    env.sent.clear()
    env.drafts.clear()
    env.detects.clear()

    class Back:
        conversation_id = conv["id"]
        user = staff

        @staticmethod
        def hand_back() -> dict:
            return inbox_service.hand_back(staff, conv["id"])

    return Back


def test_a_hand_back_answers_the_waiting_customer_message_once(env, back):
    env.text("Is anyone there?")
    assert env.sent == [] and env.conversation()["needs_reply"] is True
    env.draft = lambda text: "Yes, I am here."
    result = back.hand_back()
    assert result["changed"] is True and result["bot_replied"] is True
    assert env.sent == ["Yes, I am here."] and env.drafts == ["Is anyone there?"]
    assert env.detects == []  # no person-request check on this path
    assert result["conversation"]["last_message_sender"] == "bot"
    assert result["conversation"]["needs_reply"] is False
    assert read_history(env.session_id())[-1] == {"type": "ai", "content": "Yes, I am here."}
    assert [r["body"] for r in env.bot_rows(back.conversation_id)].count("Yes, I am here.") == 1


def test_a_hand_back_with_a_person_message_last_sends_nothing(env, back):
    env.text("Is anyone there?")
    inbox_repo.claim_human_message(back.conversation_id, back.user, "text", "Yes, I am here.")
    result = back.hand_back()
    assert result["changed"] is True and result["bot_replied"] is False
    assert env.sent == [] and env.drafts == []


def test_a_hand_back_with_the_bots_reply_last_sends_nothing(env, back):
    inbox_repo.set_mode(back.conversation_id, "bot", back.user, "button")
    env.text("one more")  # the bot answers this one
    inbox_repo.set_mode(back.conversation_id, "human", back.user, "button")
    env.sent.clear()
    env.drafts.clear()
    result = back.hand_back()
    assert result["bot_replied"] is False and env.sent == [] and env.drafts == []


def test_a_hand_back_that_changes_nothing_sends_nothing(env, back):
    env.text("waiting")
    assert back.hand_back()["bot_replied"] is True
    env.sent.clear()
    again = back.hand_back()
    assert again["changed"] is False and again["bot_replied"] is False and env.sent == []


def test_a_hand_back_after_the_window_closed_sends_nothing(env, back):
    env.text("waiting")
    with db_pool.get_connection() as c:
        c.execute(
            "UPDATE wa_conversations SET last_inbound_at = now() - interval '25 hours' WHERE id = %s",
            (back.conversation_id,),
        )
    result = back.hand_back()
    assert result["changed"] is True and result["bot_replied"] is False
    assert env.sent == [] and env.drafts == []


def test_a_takeover_landing_during_the_hand_back_draft_sends_nothing(env, back, caplog):
    caplog.set_level(logging.INFO)
    env.text("waiting")

    def draft(text):
        inbox_repo.set_mode(back.conversation_id, "human", back.user, "button")
        return "too late"

    env.draft = draft
    result = back.hand_back()
    assert result["changed"] is True and result["bot_replied"] is False
    assert env.sent == []
    assert "action=bot_suppressed" in caplog.text
    assert env.conversation()["mode"] == "human"


def test_an_llm_outage_during_the_hand_back_sends_the_busy_text_unsaved(env, back):
    env.text("waiting")

    def busy(text):
        raise LLMUnavailable("down")

    env.draft = busy
    result = back.hand_back()
    assert result["bot_replied"] is True and env.sent == [BUSY_REPLY]
    assert [m["type"] for m in read_history(env.session_id())][-1] == "human"


def test_a_failing_draft_after_a_hand_back_sends_nothing_and_keeps_the_hand_back(env, back):
    env.text("waiting")

    def broken(text):
        raise RuntimeError("boom")

    env.draft = broken
    result = back.hand_back()
    assert result["changed"] is True and result["bot_replied"] is False and env.sent == []
    assert env.conversation()["mode"] == "bot"


def test_a_waiting_file_is_answered_from_the_history_note(env, back, monkeypatch):
    monkeypatch.setattr("inbox.media.fetch_and_store", lambda *a, **k: None)
    _media_event(env, "image", id="m9", mime_type="image/jpeg", caption="the damage")
    result = back.hand_back()
    assert result["bot_replied"] is True and env.sent == ["Bot answer"]
    assert env.drafts == ["[Customer sent a photo] the damage"]


def test_the_hand_back_draft_runs_without_a_pooled_connection(env, back):
    env.text("waiting")
    held = []

    def draft(text):
        held.append(db_pool.held_connections())
        return "ok"

    env.draft = draft
    with db_pool.connection_scope():  # as the API's request scope does
        back.hand_back()
    assert held == [0]


# -- bot-loop protection ---------------------------------------------------------


def _age(env: Env, conversation_id: int, seconds: int) -> None:
    """Make everything recorded so far `seconds` older (the tests run in milliseconds, people do not)."""
    with db_pool.get_connection() as c:
        c.execute(
            "UPDATE wa_messages SET created_at = created_at - make_interval(secs => %s) WHERE conversation_id = %s",
            (seconds, conversation_id),
        )


AUTO = "Thanks for your message, we will get back to you soon."  # an auto-reply
AUTO_2 = "This is an automated message. Our office is closed."


def _loop_texts(env: Env) -> list[str]:
    return [r["body"] for r in env.rows(env.conversation()["id"]) if r["sender"] == "bot"]


def test_the_same_text_three_times_stops_the_bot_pauses_the_chat_and_alerts_once(env):
    env.text("Your verification code is 4821")
    env.text("your verification code is 77")
    assert env.sent == ["Bot answer", "Bot answer"]
    env.text("YOUR VERIFICATION CODE IS 9")
    conv = env.conversation()
    assert env.sent[-1] == bot_loop.BOT_LOOP_REPLY and len(env.sent) == 3
    # no LLM call was spent on the third
    assert env.drafts == ["Your verification code is 4821", "your verification code is 77"]
    assert conv["mode"] == "human" and conv["mode_changed_by"] is None and conv["suspected_bot_at"] is not None
    assert conv["needs_reply"] is True and conv["handoff_requested_at"] is None
    events = [r for r in env.rows(conv["id"]) if r["direction"] == "event"]
    assert [(e["event"], e["body"], e["sender_user_id"]) for e in events] == [("bot_loop", bot_loop.EVENT_LINE, None)]
    with db_pool.get_connection() as c:
        assert (
            c.execute("SELECT count(*) FROM wa_participants WHERE conversation_id = %s", (conv["id"],)).fetchone()[0]
            == 0
        )
    assert len(env.posts) == 1
    text = env.posts[0]["text"]
    assert text.startswith("<!channel> ") and "Possible bot" in text and f"/dashboard/inbox/?c={conv['id']}" in text
    assert read_history(env.session_id())[-1] == {"type": "ai", "content": bot_loop.BOT_LOOP_REPLY}


def test_after_the_pause_the_bot_stays_silent_and_the_waiting_alert_applies(env):
    for text in (AUTO, AUTO, AUTO):
        env.text(text)
    sent, drafts, posts = list(env.sent), list(env.drafts), len(env.posts)
    env.text("anyone there?")
    assert env.sent == sent and env.drafts == drafts
    assert len(env.posts) == posts + 1 and "waiting" in env.posts[-1]["text"]


def test_a_redelivered_message_does_not_count(env):
    env.text("hello", wamid="wamid.same")
    env.text("hello", wamid="wamid.same")
    env.text("hello", wamid="wamid.same")
    conv = env.conversation()
    assert conv["mode"] == "bot" and env.sent == ["Bot answer"]


def test_a_quick_human_chat_is_not_paused(env):
    texts = ["hi", "what do you sell?", "price for 2?", "ok", "thanks"]
    for text in texts:
        env.text(text)
        _age(env, env.conversation()["id"], 12)
    conv = env.conversation()
    assert conv["mode"] == "bot" and conv["suspected_bot_at"] is None and len(env.sent) == 5


def test_a_run_of_fast_answers_stops_the_bot(env):
    for i in range(4):
        env.text(f"line {chr(97 + i)}")  # each answered by the bot at once
    assert env.conversation()["mode"] == "bot"
    env.text("line e")  # the fifth: four bot replies in a row were each answered within 3 seconds
    conv = env.conversation()
    assert conv["mode"] == "human" and env.sent[-1] == bot_loop.BOT_LOOP_REPLY
    assert len(env.drafts) == 4


def test_more_than_ten_messages_in_two_minutes_stops_the_bot(env, monkeypatch):
    monkeypatch.setattr(config, "BOT_LOOP_FAST_REPLIES", 99)  # only the burst signal
    for i in range(10):
        env.text(f"msg {chr(97 + i)}")
    assert env.conversation()["mode"] == "bot"
    env.text("msg k")
    assert env.conversation()["mode"] == "human" and len(env.drafts) == 10


def test_the_closing_line_goes_through_the_gate_when_a_person_took_over_first(env):
    env.text(AUTO)
    env.text(AUTO)
    conv = env.conversation()
    inbox_repo.set_mode(conv["id"], "human", _staff(env), "button")
    env.text(AUTO)  # human mode: not even the loop check runs
    assert env.sent == ["Bot answer", "Bot answer"] and len(env.rows(conv["id"])) > 0
    assert env.conversation()["suspected_bot_at"] is None


def test_a_takeover_landing_before_the_pause_leaves_the_person_in_charge(env):
    env.text(AUTO)
    env.text(AUTO)
    conv = env.conversation()
    staff = _staff(env)
    env.on_send = lambda: inbox_repo.set_mode(conv["id"], "human", staff, "button")
    env.text(AUTO)
    after = env.conversation()
    assert after["mode"] == "human" and after["suspected_bot_at"] is None and after["mode_changed_by"] == staff["id"]
    assert env.posts == []  # the pause did not happen, so no alert


def test_hand_back_clears_the_possible_bot_flag(env):
    for _ in range(3):
        env.text(AUTO)
    conv = env.conversation()
    assert conv["suspected_bot_at"] is not None
    inbox_repo.set_mode(conv["id"], "bot", _staff(env), "button")
    after = env.conversation()
    assert after["mode"] == "bot" and after["suspected_bot_at"] is None and after["needs_reply"] is False


def test_a_person_reply_clears_the_flag_and_needs_reply(env):
    for _ in range(3):
        env.text(AUTO)
    conv = env.conversation()
    inbox_repo.claim_human_message(conv["id"], _staff(env), "text", "Hello, a person here")
    after = env.conversation()
    assert after["suspected_bot_at"] is None and after["needs_reply"] is False


def test_the_alert_is_throttled_per_chat(env):
    for _ in range(3):
        env.text(AUTO)
    assert len(env.posts) == 1
    conv = env.conversation()
    inbox_repo.set_mode(conv["id"], "bot", _staff(env), "button")
    for _ in range(3):
        env.text(AUTO_2)  # a second loop in the same chat within 30 minutes: no second @channel post
    assert env.conversation()["mode"] == "human"
    assert [p["text"] for p in env.posts if p["text"].startswith("<!channel>")].__len__() == 1


def test_a_failure_of_the_loop_check_never_blocks_the_reply(env, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(inbox_repo, "recent_for_loop", boom)
    for _ in range(4):
        env.text(AUTO)
    assert env.sent == ["Bot answer"] * 4 and env.conversation()["mode"] == "bot"
