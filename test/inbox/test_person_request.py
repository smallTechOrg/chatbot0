"""
A customer asks for a person (SMA-276), on the website and in the reminder: the bot stays in control and says a team
member was asked to join, Slack is told (@channel) and told again once if nobody takes the chat over in time. The
WhatsApp side of the request is in test_bot_gate.py. Real Postgres; the model, the classifier and Slack are stubbed.
"""

import pytest
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from psycopg.rows import dict_row
from test_web_chats import post_chat, site  # noqa: F401  (the `site` fixture)

from chat.history import get_session_history, read_history, replace_last_ai_message
from chat.outage import LLMUnavailable
from core import config, db_pool, throttle
from inbox import handoff, reminders
from inbox import repository as inbox_repo
from inbox import web as inbox_web
from mcp_server import links
from summary import slack
from tenancy import repository as tenancy_repository

REDRAFT = "Sure, I've asked a team member to join this chat. Meanwhile, what are you looking for?"


@pytest.fixture
def slack_posts(monkeypatch):
    posts = []
    monkeypatch.setattr(slack, "post_to_slack", lambda payload, url=None: posts.append(payload["text"]))
    claimed_keys = set()  # the real throttle: one claim per key inside its window

    def claim(key, interval=3600):
        if key in claimed_keys:
            return False
        claimed_keys.add(key)
        return True

    monkeypatch.setattr(throttle, "claim", claim)
    monkeypatch.setattr(tenancy_repository, "slack_routes", lambda keys: {})
    monkeypatch.setattr(config, "SLACK_WEBHOOK_URL", "https://hooks.slack.com/services/T/global")
    monkeypatch.setattr(links, "base_url", lambda: "https://chat.example.com")
    return posts


@pytest.fixture
def web(monkeypatch, slack_posts):
    """The website path with the model stubbed: `state` holds the verdict and records every call."""
    state = {"verdict": True, "redraft": lambda: REDRAFT, "answers": [], "redrafts": []}

    def answer(text, session_id, request_type, domain, **kwargs):
        state["answers"].append(kwargs)
        return "First draft"

    def redraft(session_id, request_type, domain, text, **kwargs):
        state["redrafts"].append((kwargs, db_pool.held_connections()))
        return state["redraft"]()

    monkeypatch.setattr("api.chat.get_bot_response", answer)
    monkeypatch.setattr(inbox_web, "draft_reply", redraft)
    monkeypatch.setattr(handoff, "detect", lambda *a, **k: handoff.Verdict(state["verdict"], 1, None))
    return state


def flagged(site, sid):  # noqa: F811
    conv = site.conversation(sid)
    return conv["handoff_requested_at"] is not None and conv["needs_reply"] is True


# -- website: a request for a person -------------------------------------------------------------------------------


def test_a_website_request_gets_the_bots_helpful_reply_a_flag_and_an_alert(app, site, web, slack_posts):  # noqa: F811
    sid = site.session()
    response = post_chat(app, site, sid, "Can I talk to someone?")
    assert response.get_json()["response"] == REDRAFT
    ((kwargs, held),) = web["redrafts"]
    assert kwargs["note"] == handoff.PERSON_REQUESTED_NOTE and kwargs["capture_lead"] is False
    assert kwargs["without_last_reply"] is True and held == 0
    assert [(m["sender"], m["body"]) for m in site.thread(sid) if m["direction"] != "event"] == [
        ("customer", "Can I talk to someone?"),
        ("bot", REDRAFT),
    ]
    conv = site.conversation(sid)
    assert flagged(site, sid) and conv["mode"] == "bot" and conv["channel"] == "web"
    assert [m["event"] for m in site.thread(sid) if m["direction"] == "event"] == ["person_requested"]
    (post,) = slack_posts
    assert post.startswith("<!channel> ") and "Customer asked for a person" in post
    assert "(Website," in post and "WhatsApp" not in post and f"/dashboard/inbox/?c={conv['id']}" in post


def test_a_website_request_falls_back_to_the_fixed_reply_when_the_second_draft_fails(app, site, web):  # noqa: F811
    def broken():
        raise RuntimeError("model hiccup")

    web["redraft"] = broken
    sid = site.session()
    response = post_chat(app, site, sid, "a person please")
    assert response.get_json()["response"] == handoff.HANDOFF_REPLY
    assert flagged(site, sid)
    assert site.thread(sid)[1]["body"] == handoff.HANDOFF_REPLY


def test_a_website_request_while_the_bot_is_down_gets_the_fixed_reply_not_the_busy_one(app, site, web, monkeypatch):  # noqa: F811
    def down(*args, **kwargs):
        raise LLMUnavailable("down")

    monkeypatch.setattr("api.chat.get_bot_response", down)
    sid = site.session()
    response = post_chat(app, site, sid, "a person please")
    assert response.get_json()["response"] == handoff.HANDOFF_REPLY
    assert web["redrafts"] == [] and flagged(site, sid)


def test_a_website_message_without_a_request_is_untouched(app, site, web, slack_posts):  # noqa: F811
    web["verdict"] = False
    sid = site.session()
    response = post_chat(app, site, sid, "What do you do?")
    assert response.get_json()["response"] == "First draft"
    assert web["answers"] == [{}] and web["redrafts"] == []
    assert not flagged(site, sid) and slack_posts == []


def test_a_website_chat_with_an_open_request_gets_the_pending_note_and_no_second_call(app, site, web, slack_posts):  # noqa: F811
    sid = site.session()
    post_chat(app, site, sid, "a person please")
    web["redrafts"].clear()
    response = post_chat(app, site, sid, "hello? anyone?")  # asks again: the verdict is still yes
    assert response.get_json()["response"] == "First draft"
    assert web["answers"][-1] == {"note": handoff.PERSON_PENDING_NOTE} and web["redrafts"] == []
    assert len([m for m in site.thread(sid) if m["direction"] == "event"]) == 1
    assert len(slack_posts) == 1  # the repeat is inside the 30-minute window


def test_a_failing_flag_does_not_cost_the_visitor_their_answer(app, site, web, monkeypatch):  # noqa: F811
    def broken(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(inbox_repo, "flag_handoff", broken)
    sid = site.session()
    response = post_chat(app, site, sid, "a person please")
    assert response.status_code == 200 and response.get_json()["response"] == REDRAFT


def test_a_stuck_classifier_costs_the_visitor_about_the_timeout_only(app, site, web, monkeypatch):  # noqa: F811
    import threading
    import time

    release = threading.Event()

    def stuck(*args, **kwargs):
        release.wait(30)
        return handoff.Verdict(True, 0, None)

    monkeypatch.setattr(handoff, "detect", stuck)
    monkeypatch.setattr(config, "HANDOFF_TIMEOUT_SECONDS", 0.4)
    sid = site.session()
    started = time.monotonic()
    try:
        response = post_chat(app, site, sid, "a person please")
        elapsed = time.monotonic() - started
    finally:
        release.set()
    assert response.get_json()["response"] == "First draft" and 0.3 <= elapsed < 5
    assert not flagged(site, sid)


def test_the_stored_memory_holds_what_the_visitor_was_shown(site):  # noqa: F811
    sid = site.session()
    history = get_session_history(sid)
    history.add_user_message("a person please")
    history.add_ai_message("First draft")
    assert replace_last_ai_message(sid, REDRAFT) is True
    assert read_history(sid) == [{"type": "human", "content": "a person please"}, {"type": "ai", "content": REDRAFT}]
    history.add_user_message("thanks")
    assert replace_last_ai_message(sid, "x") is False  # the newest message is the visitor's: nothing replaced


def test_a_draft_without_the_last_reply_leaves_the_first_draft_out(site, monkeypatch):  # noqa: F811
    from chat import engine

    sid = site.session()
    history = get_session_history(sid)
    history.add_user_message("a person please")
    history.add_ai_message("First draft")
    seen = {}

    def model(value):
        seen["messages"] = value.to_messages()
        return AIMessage(content="ok")

    monkeypatch.setattr(engine, "get_chat_model", lambda: RunnableLambda(model))
    monkeypatch.setattr(engine, "get_prompt", lambda *a: "SYSTEM")
    assert (
        engine.draft_reply(
            sid, "sales", "X", "a person please", note="NOTE", capture_lead=False, without_last_reply=True
        )
        == "ok"
    )
    texts = [(m.type, m.content) for m in seen["messages"]]
    assert texts == [("system", "SYSTEM\n\nNOTE"), ("human", "a person please")]


# -- the reminder ----------------------------------------------------------------------------------------------------


@pytest.fixture
def chat(inbox_world):
    tenant = inbox_world.tenant("reminder")
    connection = inbox_world.connection(tenant["key"])
    conversation = inbox_world.conversation(connection, text="Can I talk to someone?")
    return {"id": conversation["id"], "tenant": tenant, "world": inbox_world}


def claimed(conversation_id: int, seconds: float = 0) -> list[dict]:
    return [r for r in inbox_repo.claim_person_reminders(seconds, 500) if r["id"] == conversation_id]


def staff(chat):
    return chat["world"].user(chat["tenant"]["id"], display_name="Asha K")


def test_a_reminder_is_due_after_the_delay_once_only(chat):
    assert inbox_repo.flag_handoff(chat["id"]) is True
    assert claimed(chat["id"], 3600) == []  # not yet: it was asked just now
    (row,) = claimed(chat["id"], 0)
    assert row["channel"] == "whatsapp" and row["customer_text"] == "Can I talk to someone?"
    assert claimed(chat["id"], 0) == []  # never twice for the same request


def test_no_reminder_without_a_request_or_after_a_takeover(chat):
    assert claimed(chat["id"]) == []  # never asked
    inbox_repo.flag_handoff(chat["id"])
    inbox_repo.set_mode(chat["id"], "human", staff(chat), "button")  # taken over before the deadline
    assert claimed(chat["id"]) == []


def test_a_fresh_request_after_a_hand_back_arms_a_new_reminder(chat):
    user = staff(chat)
    inbox_repo.flag_handoff(chat["id"])
    assert len(claimed(chat["id"])) == 1
    inbox_repo.set_mode(chat["id"], "human", user, "button")
    inbox_repo.set_mode(chat["id"], "bot", user, "button")
    assert claimed(chat["id"]) == []  # the old request is gone
    assert inbox_repo.flag_handoff(chat["id"]) is True
    assert len(claimed(chat["id"])) == 1


def test_a_repeated_request_does_not_arm_a_second_reminder(chat):
    inbox_repo.flag_handoff(chat["id"])
    assert len(claimed(chat["id"])) == 1
    assert inbox_repo.flag_handoff(chat["id"]) is False  # already flagged: nothing changes
    assert claimed(chat["id"]) == []


def test_an_old_request_never_gets_a_reminder(chat):
    """Requests older than the max age (e.g. from before reminders existed) must not all fire on deploy."""
    inbox_repo.flag_handoff(chat["id"])
    with db_pool.get_connection() as conn:
        conn.execute(
            "UPDATE wa_conversations SET handoff_requested_at = now() - interval '2 hours' WHERE id = %s", (chat["id"],)
        )
    assert claimed(chat["id"]) == []
    assert [r for r in inbox_repo.claim_person_reminders(0, 500, max_age_seconds=3 * 3600) if r["id"] == chat["id"]]


def test_archived_chats_get_no_reminder(chat):
    inbox_repo.flag_handoff(chat["id"])
    with db_pool.get_connection() as conn:
        conn.execute("UPDATE wa_conversations SET archived_at = now() WHERE id = %s", (chat["id"],))
    assert claimed(chat["id"]) == []


def test_the_reminder_check_reads_through_the_partial_index(chat):
    with db_pool.get_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT indexdef FROM pg_indexes WHERE indexname = 'idx_wac_handoff_reminder'")
        assert "handoff_reminder_sent_at IS NULL" in cur.fetchone()["indexdef"]


def test_send_due_reminders_posts_one_channel_tagged_alert_per_request(chat, slack_posts, monkeypatch):
    monkeypatch.setattr(config, "PERSON_REMINDER_SECONDS", 0)
    inbox_repo.flag_handoff(chat["id"])
    reminders.send_due_reminders()
    mine = [p for p in slack_posts if f"?c={chat['id']}|" in p]
    assert len(mine) == 1
    assert mine[0].startswith("<!channel> ") and "Still waiting for a person" in mine[0]
    assert "Can I talk to someone?" in mine[0] and "(WhatsApp," in mine[0]
    reminders.send_due_reminders()
    assert len([p for p in slack_posts if f"?c={chat['id']}|" in p]) == 1


def test_a_website_chat_reminder_names_the_website(site, slack_posts, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "PERSON_REMINDER_SECONDS", 0)
    sid = site.session()
    conversation_id = inbox_repo.record_web_exchange(sid, site.key, "a person please", "ok", 1.0)
    inbox_repo.flag_handoff(conversation_id)
    reminders.send_due_reminders()
    mine = [p for p in slack_posts if f"?c={conversation_id}|" in p]
    assert len(mine) == 1 and "(Website," in mine[0] and "WhatsApp" not in mine[0]


def test_a_slack_failure_in_the_reminder_never_raises(chat, monkeypatch):
    monkeypatch.setattr(config, "PERSON_REMINDER_SECONDS", 0)
    monkeypatch.setattr(config, "SLACK_WEBHOOK_URL", "https://hooks.slack.com/services/T/global")
    monkeypatch.setattr(tenancy_repository, "slack_routes", lambda keys: {})

    def down(payload, url=None):
        raise RuntimeError("500")

    monkeypatch.setattr(slack, "post_to_slack", down)
    inbox_repo.flag_handoff(chat["id"])
    reminders.send_due_reminders()  # no exception


def test_the_database_failing_never_raises(monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(inbox_repo, "claim_person_reminders", broken)
    assert reminders.send_due_reminders() == 0


def test_a_web_chat_with_an_open_request_shows_in_the_needs_you_count(site):  # noqa: F811
    from inbox import service

    sid = site.session()
    conversation_id = inbox_repo.record_web_exchange(sid, site.key, "a person please", "ok", 1.0)
    before = service.attention_count(site.user)["count"]
    inbox_repo.flag_handoff(conversation_id)
    assert service.attention_count(site.user)["count"] == before + 1
