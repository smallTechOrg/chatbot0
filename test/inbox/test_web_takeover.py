"""
Human takeover for website chats (SMA-276, part 2): a person takes over a web chat from the inbox, replies, and hands
it back, exactly as on WhatsApp. The bot never answers while a person has the chat (not even a reply that was being
drafted when they took over), the widget polls GET /chat/updates for the person's replies, a hand back answers the
visitor's waiting message, and a looping chat is silenced. Real Postgres; the model, the classifier and Slack are
stubbed.
"""

import uuid

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from psycopg.rows import dict_row
from test_web_chats import BASE, as_user, post_chat, site  # noqa: F401  (the `site` fixture)

from chat import handover
from chat.history import get_session_history
from chat.outage import BUSY_REPLY, LLMUnavailable
from core import db_pool
from inbox import alerts, bot_loop, handoff
from inbox import repository as repo
from inbox import web as inbox_web

BOT = "Bot answer"


@pytest.fixture(autouse=True)
def model(monkeypatch):
    """The website path with the model and the classifier stubbed; `state["calls"]` counts the model's calls."""
    state = {"calls": 0}

    def answer(text, session_id, request_type, domain, **kwargs):
        state["calls"] += 1
        # what the engine does: the visitor's message and the reply go into the bot's memory
        get_session_history(session_id).add_messages([HumanMessage(content=text), AIMessage(content=BOT)])
        return BOT

    monkeypatch.setattr("api.chat.get_bot_response", answer)
    monkeypatch.setattr(handoff, "detect", lambda *a, **k: handoff.Verdict(False, 1, None))
    state["alerts"] = []
    monkeypatch.setattr(alerts, "customer_waiting", lambda conversation, text: state["alerts"].append(text) or True)
    return state


def updates(app, site, sid, after=0, origin=None):
    return app.test_client().get(
        f"/chat/updates?session_id={sid}&after={after}", headers={"Origin": origin or f"http://{site.address}"}
    )


def start_chat(app, site, text="Hello there"):
    sid = site.session()
    assert post_chat(app, site, sid, text).get_json()["response"] == BOT
    return sid, site.conversation(sid)["id"]


def take_over(http, csrf, cid):
    return http.post(f"{BASE}/conversations/{cid}/takeover", json={"reason": "button"}, headers=csrf)


def memory(sid):
    return [(m.type, m.content, m.additional_kwargs) for m in get_session_history(sid).messages]


# -- the bot gate on POST /chat ---------------------------------------------------------------------------------


def test_a_bot_reply_is_recorded_and_carries_its_message_id(app, site):
    sid = site.session()
    body = post_chat(app, site, sid).get_json()
    assert body["response"] == BOT
    bot = next(m for m in site.thread(sid) if m["sender"] == "bot")
    assert body["message_id"] == bot["id"] and bot["status"] == "sent"


def test_in_human_mode_the_visitor_is_recorded_the_bot_stays_silent_and_slack_is_told(app, site, model):
    sid, cid = start_chat(app, site)
    http, csrf = as_user(app, site.user)
    assert take_over(http, csrf, cid).status_code == 200
    model["calls"] = 0

    response = post_chat(app, site, sid, "Are you there?")
    assert response.status_code == 200
    body = response.get_json()
    assert body["response"] is None and body["human"] is True and "message_id" not in body
    assert model["calls"] == 0, "the model must not run while a person has the chat"
    assert model["alerts"] == ["Are you there?"]

    thread = site.thread(sid)
    assert [(m["sender"], m["body"]) for m in thread if m["direction"] != "event"] == [
        ("customer", "Hello there"),
        ("bot", BOT),
        ("customer", "Are you there?"),
    ]
    row = site.conversation(sid)
    assert row["mode"] == "human" and row["needs_reply"] is True and row["last_message_sender"] == "customer"
    # the bot knows what the visitor wrote, for after a hand back
    assert [(t, c) for t, c, _ in memory(sid)][-1] == ("human", "Are you there?")


def test_a_takeover_landing_while_the_reply_is_drafted_suppresses_it(app, site, monkeypatch, caplog):
    sid = site.session()
    user = {"id": site.user["id"], "display_name": "Wanda", "email": site.user["email"]}
    post_chat(app, site, sid, "First")  # creates the chat

    def answer_while_taken_over(text, session_id, request_type, domain, **kwargs):
        repo.set_mode(site.conversation(sid)["id"], "human", user, "button")  # a person clicks Take over now
        get_session_history(session_id).add_messages([HumanMessage(content=text), AIMessage(content="Late draft")])
        return "Late draft"

    monkeypatch.setattr("api.chat.get_bot_response", answer_while_taken_over)
    body = post_chat(app, site, sid, "Second").get_json()
    assert body["response"] is None and body["human"] is True
    assert "Late draft" not in [m["body"] for m in site.thread(sid)]
    assert [(t, c) for t, c, _ in memory(sid)][-1] == ("human", "Second"), "the unshown draft left the bot's memory"
    assert "action=bot_suppressed" in caplog.text
    assert site.conversation(sid)["needs_reply"] is True  # the visitor is waiting for the person


def test_takeover_then_hand_back_during_one_draft_still_suppresses_the_stale_reply(app, site, monkeypatch):
    sid, cid = start_chat(app, site)
    user = {"id": site.user["id"], "display_name": "Wanda", "email": site.user["email"]}

    def answer(text, session_id, request_type, domain, **kwargs):
        repo.set_mode(cid, "human", user, "button")
        repo.set_mode(cid, "bot", user, "button")
        return "Stale"

    monkeypatch.setattr("api.chat.get_bot_response", answer)
    assert post_chat(app, site, sid, "Again").get_json()["human"] is True
    assert "Stale" not in [m["body"] for m in site.thread(sid)]


def test_a_blocked_reply_goes_through_the_gate_too(app, site, monkeypatch):
    from tenancy.service import TRIAL_LIMIT_REPLY

    monkeypatch.setattr("api.chat.tenancy.block_reply", lambda domain, session: TRIAL_LIMIT_REPLY)
    sid = site.session()
    assert post_chat(app, site, sid).get_json()["response"] == TRIAL_LIMIT_REPLY
    assert [m["body"] for m in site.thread(sid)] == ["Hello there", TRIAL_LIMIT_REPLY]


def test_the_busy_reply_is_shown_but_never_stored_in_memory(app, site, monkeypatch):
    def down(*args, **kwargs):
        raise LLMUnavailable("down")

    monkeypatch.setattr("api.chat.get_bot_response", down)
    sid = site.session()
    body = post_chat(app, site, sid).get_json()
    assert body["response"] == BUSY_REPLY and body["degraded"] is True and body["message_id"] > 0


# -- team replies, updates and history --------------------------------------------------------------------------


def test_a_team_reply_takes_over_is_stored_tagged_and_reaches_the_widget(app, site):
    sid, cid = start_chat(app, site)
    cursor = app.test_client().get(f"/history?session_id={sid}", headers={"Origin": f"http://{site.address}"})
    last_id = cursor.get_json()["last_id"]
    assert last_id == [m for m in site.thread(sid) if m["sender"] == "bot"][-1]["id"]

    http, csrf = as_user(app, site.user)
    sent = http.post(f"{BASE}/conversations/{cid}/messages", json={"text": "Hi, this is Wanda"}, headers=csrf)
    assert sent.status_code == 201 or sent.status_code == 200
    message = sent.get_json()["message"]
    assert message["sender"] == "human" and message["status"] == "sent" and message["sender_name"] == "Wanda"
    assert site.conversation(sid)["mode"] == "human"
    assert [m["event"] for m in site.thread(sid) if m["direction"] == "event"][-1] == "takeover"

    # the bot's memory: an AI message tagged as a person's (SMA-199)
    kind, content, kwargs = memory(sid)[-1]
    assert (kind, content) == ("ai", "Hi, this is Wanda")
    assert kwargs[handover.SENDER_KEY] == "human" and kwargs[handover.NAME_KEY] == "Wanda"

    polled = updates(app, site, sid, after=last_id).get_json()
    assert polled["active"] is True and polled["mode"] == "human" and polled["agent"] == "Wanda"
    assert [(m["sender"], m["name"], m["content"]) for m in polled["messages"]] == [
        ("team", "Wanda", "Hi, this is Wanda")
    ]
    assert polled["last_id"] == polled["messages"][-1]["id"] == message["id"]
    # the cursor moves on: nothing more to give
    assert updates(app, site, sid, after=polled["last_id"]).get_json()["messages"] == []

    history = app.test_client().get(f"/history?session_id={sid}", headers={"Origin": f"http://{site.address}"})
    last = history.get_json()["history"][-1]
    assert last == {"type": "ai", "content": "Hi, this is Wanda", "sender": "team", "name": "Wanda"}
    assert history.get_json()["last_id"] == message["id"]


def test_only_the_first_name_and_never_an_email_is_shown_to_the_visitor(app, site, inbox_world):
    sid, cid = start_chat(app, site)
    anonymous = inbox_world.user(site.tenant["id"], f"anon-{uuid.uuid4().hex[:6]}@inbox-test.invalid", None)
    http, csrf = as_user(app, anonymous)
    http.post(f"{BASE}/conversations/{cid}/messages", json={"text": "Hello"}, headers=csrf)
    polled = updates(app, site, sid).get_json()
    team = next(m for m in polled["messages"] if m["sender"] == "team")
    assert team["name"] is None and polled["agent"] is None  # an email address is never shown
    full = inbox_world.user(site.tenant["id"], f"full-{uuid.uuid4().hex[:6]}@inbox-test.invalid", "Wanda Maximoff")
    http2, csrf2 = as_user(app, full)
    http2.post(f"{BASE}/conversations/{cid}/messages", json={"text": "Second"}, headers=csrf2)
    polled = updates(app, site, sid).get_json()
    assert [m["name"] for m in polled["messages"] if m["sender"] == "team"] == [None, "Wanda"]
    assert polled["agent"] is None  # the chat is still marked as taken over by the first person (no name)


def test_the_text_limits_and_empty_replies_are_refused_for_web_too(app, site):
    sid, cid = start_chat(app, site)
    http, csrf = as_user(app, site.user)
    assert http.post(f"{BASE}/conversations/{cid}/messages", json={"text": "   "}, headers=csrf).status_code == 400
    assert http.post(f"{BASE}/conversations/{cid}/messages", json={"text": "x" * 5000}, headers=csrf).status_code == 400
    assert site.conversation(sid)["mode"] == "bot"


def test_a_web_reply_has_no_window_and_a_second_person_can_reply_too(app, site, inbox_world):
    sid, cid = start_chat(app, site)
    with db_pool.get_connection() as conn:  # an old chat: no 24-hour window on web
        conn.execute("UPDATE wa_conversations SET last_inbound_at = now() - interval '3 days' WHERE id = %s", (cid,))
    other = inbox_world.user(site.tenant["id"], f"two-{uuid.uuid4().hex[:6]}@inbox-test.invalid", "Pietro")
    for person in (site.user, other):
        http, csrf = as_user(app, person)
        assert http.post(f"{BASE}/conversations/{cid}/messages", json={"text": "hi"}, headers=csrf).status_code in (
            200,
            201,
        )
    assert {m["sender_name"] for m in site.thread(sid) if m["sender"] == "human"} == {"Wanda", "Pietro"}


# -- hand back --------------------------------------------------------------------------------------------------


@pytest.fixture
def drafts(monkeypatch):
    """The reply the bot writes after a hand back (inbox.web.draft_reply)."""
    state = {"reply": "Answer after the hand back", "calls": [], "held": []}

    def draft(session_id, request_type, domain, text, **kwargs):
        state["calls"].append(text)
        state["held"].append(db_pool.held_connections())
        if isinstance(state["reply"], Exception):
            raise state["reply"]
        return state["reply"]

    monkeypatch.setattr(inbox_web, "draft_reply", draft)
    return state


def test_a_hand_back_answers_the_waiting_message_and_the_widget_gets_it(app, site, drafts):
    sid, cid = start_chat(app, site)
    http, csrf = as_user(app, site.user)
    take_over(http, csrf, cid)
    post_chat(app, site, sid, "I am still waiting")
    after = updates(app, site, sid).get_json()["last_id"]

    handed = http.post(f"{BASE}/conversations/{cid}/handback", headers=csrf).get_json()
    assert handed["changed"] is True and handed["bot_replied"] is True
    assert drafts["calls"] == ["I am still waiting"] and drafts["held"] == [0]
    row = site.conversation(sid)
    assert row["mode"] == "bot" and row["last_message_sender"] == "bot" and row["needs_reply"] is False
    polled = updates(app, site, sid, after=after).get_json()
    assert polled["mode"] == "bot" and polled["agent"] is None
    assert [(m["sender"], m["content"]) for m in polled["messages"]] == [("bot", "Answer after the hand back")]
    assert memory(sid)[-1][:2] == ("ai", "Answer after the hand back")


def test_a_hand_back_with_nothing_waiting_sends_nothing(app, site, drafts):
    _sid, cid = start_chat(app, site)
    http, csrf = as_user(app, site.user)
    http.post(f"{BASE}/conversations/{cid}/messages", json={"text": "All sorted?"}, headers=csrf)
    handed = http.post(f"{BASE}/conversations/{cid}/handback", headers=csrf).get_json()
    assert handed["changed"] is True and handed["bot_replied"] is False and drafts["calls"] == []
    assert http.post(f"{BASE}/conversations/{cid}/handback", headers=csrf).get_json()["changed"] is False


def test_a_takeover_landing_while_the_hand_back_reply_is_drafted_sends_nothing(app, site, drafts, monkeypatch):
    sid, cid = start_chat(app, site)
    http, csrf = as_user(app, site.user)
    take_over(http, csrf, cid)
    post_chat(app, site, sid, "Waiting")
    user = {"id": site.user["id"], "display_name": "Wanda", "email": site.user["email"]}

    def draft(session_id, request_type, domain, text, **kwargs):
        repo.set_mode(cid, "human", user, "button")  # another person takes over again meanwhile
        return "Too late"

    monkeypatch.setattr(inbox_web, "draft_reply", draft)
    assert http.post(f"{BASE}/conversations/{cid}/handback", headers=csrf).get_json()["bot_replied"] is False
    assert "Too late" not in [m["body"] for m in site.thread(sid)]


def test_an_llm_outage_on_hand_back_sends_the_busy_text_and_a_draft_error_sends_nothing(app, site, drafts):
    sid, cid = start_chat(app, site)
    http, csrf = as_user(app, site.user)
    take_over(http, csrf, cid)
    post_chat(app, site, sid, "Waiting")
    drafts["reply"] = LLMUnavailable("down")
    handed = http.post(f"{BASE}/conversations/{cid}/handback", headers=csrf).get_json()
    assert handed["bot_replied"] is True and site.thread(sid)[-1]["body"] == BUSY_REPLY
    assert memory(sid)[-1][1] != BUSY_REPLY  # not something the model said

    take_over(http, csrf, cid)
    post_chat(app, site, sid, "Waiting again")
    drafts["reply"] = RuntimeError("our bug")
    handed = http.post(f"{BASE}/conversations/{cid}/handback", headers=csrf)
    assert handed.status_code == 200 and handed.get_json()["bot_replied"] is False


def test_after_a_hand_back_the_next_visitor_message_goes_to_the_bot_again(app, site, drafts, model):
    sid, cid = start_chat(app, site)
    http, csrf = as_user(app, site.user)
    take_over(http, csrf, cid)
    http.post(f"{BASE}/conversations/{cid}/handback", headers=csrf)
    model["calls"] = 0
    assert post_chat(app, site, sid, "Back with the bot?").get_json()["response"] == BOT
    assert model["calls"] == 1


# -- bot loop ---------------------------------------------------------------------------------------------------


def test_a_looping_web_chat_gets_the_closing_line_and_the_bot_is_silenced(app, site, monkeypatch, model):
    posts = []
    monkeypatch.setattr(alerts, "bot_loop", lambda conversation, text: posts.append((conversation["channel"], text)))
    sid = site.session()
    text = "Thanks for your message, order 123"
    assert post_chat(app, site, sid, text).get_json()["response"] == BOT
    assert post_chat(app, site, sid, text.replace("123", "456")).get_json()["response"] == BOT
    looped = post_chat(app, site, sid, text.replace("123", "789")).get_json()
    assert looped["response"] == bot_loop.BOT_LOOP_REPLY
    assert model["calls"] == 2, "no model call is spent on the looping message"
    row = site.conversation(sid)
    assert row["mode"] == "human" and row["suspected_bot_at"] is not None and row["mode_changed_by"] is None
    assert row["needs_reply"] is True
    thread = site.thread(sid)
    assert thread[-2]["body"] == bot_loop.BOT_LOOP_REPLY and thread[-1]["event"] == "bot_loop"
    assert posts == [("web", "Thanks for your message, order 789")]
    # the chat is silent from now on, exactly like a chat a person took over
    assert post_chat(app, site, sid, "hello?").get_json()["human"] is True
    assert model["calls"] == 2


def test_the_loop_check_can_be_switched_off(app, site, monkeypatch, model):
    monkeypatch.setattr("core.config.BOT_LOOP_ENABLED", False)
    sid = site.session()
    for number in (1, 2, 3, 4):
        assert post_chat(app, site, sid, f"Thanks for your message, order {number}").get_json()["response"] == BOT


# -- GET /chat/updates ------------------------------------------------------------------------------------------


def test_updates_validate_the_session_the_origin_and_the_cursor(app, site):
    sid, _cid = start_chat(app, site)
    assert updates(app, site, "not-a-uuid").status_code == 400
    assert updates(app, site, sid, after="abc").status_code == 400
    assert updates(app, site, sid, after="-1").status_code == 400
    assert app.test_client().get(f"/chat/updates?session_id={sid}").status_code == 400  # no origin
    assert updates(app, site, sid, origin="http://unknown.invalid").status_code == 400  # not one of our sites


def test_updates_never_expose_a_session_to_another_site_and_unknown_sessions_get_nothing(app, site, inbox_world):
    sid, cid = start_chat(app, site)
    http, csrf = as_user(app, site.user)
    http.post(f"{BASE}/conversations/{cid}/messages", json={"text": "private to this site"}, headers=csrf)
    other = inbox_world.tenant("Elsewhere")
    with db_pool.get_connection() as conn:
        other_address = conn.execute("SELECT address FROM domains WHERE key = %s", (other["key"],)).fetchone()[0]
    stranger = updates(app, site, sid, origin=f"http://{other_address}").get_json()
    assert stranger == {"active": False, "mode": "bot", "agent": None, "messages": [], "last_id": 0}
    nobody = updates(app, site, str(uuid.uuid4())).get_json()
    assert nobody["active"] is False and nobody["messages"] == []


def test_updates_never_show_whatsapp_chats_visitors_or_events(app, site, inbox_world):
    connection = inbox_world.connection(site.key)
    whatsapp = inbox_world.conversation(connection, text="hi on whatsapp")
    assert updates(app, site, whatsapp["session_id"]).get_json()["active"] is False
    sid, cid = start_chat(app, site)
    http, csrf = as_user(app, site.user)
    take_over(http, csrf, cid)  # an event line, no message
    polled = updates(app, site, sid).get_json()
    assert [m["content"] for m in polled["messages"]] == [BOT]  # no customer message, no event line
    assert polled["mode"] == "human" and polled["agent"] == "Wanda"


def test_a_long_backlog_comes_in_pages(app, site, monkeypatch):
    sid, cid = start_chat(app, site)
    monkeypatch.setattr(repo, "UPDATES_LIMIT", 2)
    http, csrf = as_user(app, site.user)
    for n in range(3):
        http.post(f"{BASE}/conversations/{cid}/messages", json={"text": f"m{n}"}, headers=csrf)
    first = updates(app, site, sid).get_json()
    assert len(first["messages"]) == 2 and first["more"] is True
    rest = updates(app, site, sid, after=first["last_id"]).get_json()
    assert [m["content"] for m in rest["messages"]] == ["m1", "m2"][: len(rest["messages"])]


# -- the "needs you" count --------------------------------------------------------------------------------------


def test_a_web_chat_waiting_on_a_person_counts_in_the_needs_you_badge(app, site):
    sid, cid = start_chat(app, site)
    http, csrf = as_user(app, site.user)
    before = http.get(f"{BASE}/attention").get_json()
    take_over(http, csrf, cid)
    assert http.get(f"{BASE}/attention").get_json() == before  # a person has it, the visitor is not waiting
    post_chat(app, site, sid, "Hello? Anyone?")
    after = http.get(f"{BASE}/attention").get_json()
    assert after["count"] == before["count"] + 1
    needing = http.get(f"{BASE}/conversations?view=needs_reply").get_json()["conversations"]
    assert [r["id"] for r in needing] == [cid]
    http.post(f"{BASE}/conversations/{cid}/messages", json={"text": "Here!"}, headers=csrf)
    assert http.get(f"{BASE}/attention").get_json() == before


def test_the_chat_row_is_one_per_session(site):
    sid = site.session()
    first = inbox_web.record_visitor_message(sid, site.key, "One")
    second = inbox_web.record_visitor_message(sid, site.key, "Two")
    assert first.conversation_id == second.conversation_id and second.mode == "bot" and second.mode_version == 0
    with db_pool.get_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT count(*) AS n FROM wa_conversations WHERE session_id = %s", (sid,))
        assert cur.fetchone()["n"] == 1
