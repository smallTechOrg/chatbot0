"""
The inbox end to end over HTTP with the real router0: a customer chat through the signed webhook, a person request,
takeover, a human reply, delivery statuses, hand back. The Graph API and Slack are fakes (live/harness.py), so no
WhatsApp message is ever sent for real.
"""

import logging

import pytest

from chat.outage import BUSY_REPLY
from inbox import handoff
from live.harness import wait_for
from whatsapp import service
from whatsapp.service import FALLBACK_REPLY


def messages_of(live, conversation_id: int) -> list[dict]:
    return live.api().thread(conversation_id)["messages"]


def bodies(live, conversation_id: int, sender: str) -> list[str]:
    return [m["body"] for m in messages_of(live, conversation_id) if m["sender"] == sender and m["body"]]


@pytest.fixture
def calls(monkeypatch):
    """Spies (calling through) on the two LLM entry points of a WhatsApp message."""
    counts = {"draft": 0, "detect": 0}
    real_draft, real_detect = service.draft_reply, handoff.detect

    def draft(*args, **kwargs):
        counts["draft"] += 1
        return real_draft(*args, **kwargs)

    def detect(*args, **kwargs):
        counts["detect"] += 1
        return real_detect(*args, **kwargs)

    monkeypatch.setattr(service, "draft_reply", draft)
    monkeypatch.setattr(handoff, "detect", detect)
    return counts


def test_inbox_journey(live_world, calls, caplog):
    caplog.set_level(logging.INFO)
    live = live_world
    graph, slack = live.graph, live.slack
    wa_id = live.new_customer()
    api = live.api()
    assert api.get("/conversations").status_code == 200  # the signed-in session works

    # (1) a normal question: the bot answers through the (fake) Graph, the thread shows both, bot status accepted
    live.customer_says(wa_id, "Hi, what do you do?")
    assert len(graph.sent) == 1
    first = graph.sent[0]
    assert first["to"] == wa_id and first["phone_number_id"] == live.connection["phone_number_id"]
    assert first["token"] == "EAAlive-test-token"
    assert first["body"].strip() and first["body"] not in (FALLBACK_REPLY, BUSY_REPLY)
    cid = live.conversation_id(wa_id)
    thread = messages_of(live, cid)
    customer = [m for m in thread if m["sender"] == "customer"]
    bot = [m for m in thread if m["sender"] == "bot"]
    assert [m["body"] for m in customer] == ["Hi, what do you do?"]
    assert [m["body"] for m in bot] == [first["body"]]
    assert bot[0]["status"] == "accepted" and bot[0]["direction"] == "out"
    conversation = api.thread(cid)["conversation"]
    assert conversation["mode"] == "bot" and conversation["needs_reply"] is False
    assert conversation["handoff_requested_at"] is None
    assert slack.texts() == [] or all("/dashboard/inbox/?c=" not in t for t in slack.texts())

    # (2) a request for a person: the bot's own helpful reply saying a team member was asked (the fixed text only
    # as a fallback), one Slack alert linking to the chat, needs_reply, and the bot still in control
    live.customer_says(wa_id, "Can I talk to a real person please?")
    assert graph.sent[-1]["body"].strip() and graph.sent[-1]["body"] not in (FALLBACK_REPLY, BUSY_REPLY)
    assert "team" in graph.sent[-1]["body"].lower()
    alerts = [t for t in slack.texts() if "/dashboard/inbox/?c=" in t]
    assert len(alerts) == 1 and f"/dashboard/inbox/?c={cid}" in alerts[0]
    conversation = api.thread(cid)["conversation"]
    assert conversation["handoff_requested_at"] is not None and conversation["needs_reply"] is True
    assert conversation["mode"] == "bot"
    assert "person_requested" in [m["event"] for m in messages_of(live, cid)]

    # (3) takeover through the API; the customer writes: no Graph send and no LLM call at all
    resp = api.post(f"/conversations/{cid}/takeover", {"reason": "button"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["conversation"]["mode"] == "human"
    sent_before, draft_before, detect_before = len(graph.sent), calls["draft"], calls["detect"]
    live.customer_says(wa_id, "Hello? Is anyone there?")
    assert len(graph.sent) == sent_before
    assert (calls["draft"], calls["detect"]) == (draft_before, detect_before)
    assert "Hello? Is anyone there?" in bodies(live, cid, "customer")
    assert api.thread(cid)["conversation"]["needs_reply"] is True

    # (4) the person replies through the API: it goes out through the fake Graph and shows as theirs
    resp = api.post(f"/conversations/{cid}/messages", {"text": "Hi, this is Live Admin from the team."})
    assert resp.status_code == 201, resp.text
    assert graph.sent[-1]["body"] == "Hi, this is Live Admin from the team."
    assert graph.sent[-1]["to"] == wa_id
    human = [m for m in messages_of(live, cid) if m["sender"] == "human"]
    assert [m["body"] for m in human] == ["Hi, this is Live Admin from the team."]
    assert human[0]["sender_name"] == "Live Admin" and human[0]["status"] == "accepted"
    assert api.thread(cid)["conversation"]["needs_reply"] is False

    # (5) a delivered status from Meta moves that message to delivered
    live.status(graph.sent[-1]["wamid"], "delivered")
    human = [m for m in messages_of(live, cid) if m["sender"] == "human"]
    assert human[0]["status"] == "delivered"

    # (6) hand back; the customer writes; the bot answers again through the fake Graph
    resp = api.post(f"/conversations/{cid}/handback")
    assert resp.status_code == 200, resp.text
    assert api.thread(cid)["conversation"]["mode"] == "bot"
    sent_before = len(graph.sent)
    live.customer_says(wa_id, "Thanks. What are your opening hours?")
    assert len(graph.sent) == sent_before + 1
    reply = graph.sent[-1]["body"]
    assert reply.strip() and reply not in (FALLBACK_REPLY, BUSY_REPLY, handoff.HANDOFF_REPLY)
    assert reply in bodies(live, cid, "bot")
    events = [m["event"] for m in messages_of(live, cid) if m["event"]]
    assert events == ["person_requested", "takeover", "handback"]

    # (7) the logs name the actions and the classifier, and never the customer's words or number
    text = caplog.text
    assert "[INBOX] action=takeover" in text and "[HANDOFF]" in text
    assert "[INBOX] action=handback" in text
    assert "real person please" not in text and wa_id not in text


def test_graph_error_is_shown_on_the_message(live_world):
    """A person's reply that Meta refuses is kept in the thread as not delivered, with the error code."""
    live = live_world
    wa_id = live.new_customer()
    live.customer_says(wa_id, "Hi, what do you do?")
    cid = live.conversation_id(wa_id)
    api = live.api()
    assert api.post(f"/conversations/{cid}/takeover", {"reason": "button"}).status_code == 200
    live.graph.answer_error(131047, "Re-engagement message")
    sent = len(live.graph.sent)
    api.post(f"/conversations/{cid}/messages", {"text": "Are you there?"})
    assert len(live.graph.sent) == sent  # the fake refused it
    failed = [m for m in messages_of(live, cid) if m["sender"] == "human"]
    assert failed and failed[0]["status"] == "failed" and failed[0]["error_code"] == 131047
    assert failed[0]["body"] == "Are you there?"
    wait_for(lambda: api.thread(cid)["conversation"]["last_outbound_failed"], timeout=5)


def test_unsigned_webhook_is_refused(live_world):
    """A webhook without a valid signature changes nothing and sends nothing."""
    import requests

    live = live_world
    resp = requests.post(
        f"{live.server.url}/whatsapp/webhook/{live.connection['id']}",
        data=b'{"object": "whatsapp_business_account"}',
        headers={"X-Hub-Signature-256": "sha256=" + "0" * 64, "Content-Type": "application/json"},
        timeout=30,
    )
    assert resp.status_code == 403
    assert live.graph.sent == []
