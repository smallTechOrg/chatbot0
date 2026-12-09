"""
Templates in the inbox end to end over HTTP (phase 2): a template into a closed-window chat, a new chat started
from the inbox, a Meta refusal in plain words, and the PR #119 test panel's send showing up as a system message.
The Graph API is a fake (live/harness.py: template list + recorded sends), so no WhatsApp message is sent for real.
"""

from live.harness import wait_for
from whatsapp.input import SEND_HINTS

BODY = {"template": "order_update", "language": "en", "body_params": ["Asha"], "header_params": []}
RENDERED = "Hi Asha, your order is ready."


def test_template_journey(live_world, inbox_world):
    live = live_world
    graph = live.graph
    api = live.api()

    # (1) a customer writes, the window then closes: free text is refused, a template goes out
    wa_id = live.new_customer()
    live.customer_says(wa_id, "Hi, what do you do?")
    cid = live.conversation_id(wa_id)
    inbox_world.backdate_inbound(cid, 30)
    assert api.post(f"/conversations/{cid}/messages", {"text": "hello"}).json()["code"] == "window_closed"

    resp = api.post(f"/conversations/{cid}/template", BODY)
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["message"]["kind"] == "template" and data["message"]["body"] == RENDERED
    assert data["message"]["template_name"] == "order_update" and data["message"]["status"] == "accepted"
    assert data["conversation"]["mode"] == "human"
    sent = graph.templates_sent[-1]
    assert sent["to"] == wa_id and sent["name"] == "order_update" and sent["language"] == "en"
    assert sent["components"] == [{"type": "body", "parameters": [{"type": "text", "text": "Asha"}]}]
    assert sent["phone_number_id"] == live.connection["phone_number_id"] and sent["token"] == "EAAlive-test-token"
    assert graph.template_list_calls >= 1

    live.status(sent["wamid"], "delivered")  # the later delivered webhook updates it
    shown = wait_for(
        lambda: next(
            (m for m in api.thread(cid)["messages"] if m["kind"] == "template" and m["status"] == "delivered"), None
        )
    )
    assert shown["body"] == RENDERED
    # the window did not reopen
    assert api.post(f"/conversations/{cid}/messages", {"text": "hello"}).json()["code"] == "window_closed"

    # (2) start a new chat with a number that never wrote: human mode, the event line, the rendered text
    new_number = live.new_customer()
    resp = api.post("/conversations", {**BODY, "connection_id": live.connection["id"], "to": f"+{new_number}"})
    assert resp.status_code == 201, resp.text
    started = resp.json()
    new_id = started["conversation"]["id"]
    assert started["conversation"]["mode"] == "human" and started["message"]["body"] == RENDERED
    assert graph.templates_sent[-1]["to"] == new_number
    thread = api.thread(new_id)["messages"]
    assert [m["body"] for m in thread if m["direction"] == "event"] == ["Live Admin started this chat"]
    again = api.post("/conversations", {**BODY, "connection_id": live.connection["id"], "to": new_number})
    assert again.status_code == 200 and again.json()["conversation"]["id"] == new_id
    assert len(graph.templates_sent) == 3

    # (3) Meta refuses a marketing message (131049): stored failed, 201, and the reason in plain words
    graph.answer_error(131049, "(#131049) This message was not delivered to maintain healthy ecosystem engagement.")
    resp = api.post(f"/conversations/{new_id}/template", BODY)
    assert resp.status_code == 201
    failed = resp.json()["message"]
    assert failed["status"] == "failed" and failed["error_code"] == 131049
    assert failed["hint"] == SEND_HINTS[131049]
    assert "limits how many marketing messages" in failed["hint"] and "Utility template" in failed["hint"]
    assert api.thread(new_id)["conversation"]["last_outbound_failed"] is True
    graph.answer_ok()

    # (4) the PR #119 test panel: a system message in the inbox, the chat's mode untouched
    panel_number = live.new_customer()
    panel = api.http.post(
        f"{live.server.url}/api/whatsapp/connections/{live.connection['id']}/send-template",
        json={**BODY, "to": panel_number},
        timeout=60,
    )
    assert panel.status_code == 200 and panel.json()["result"]["ok"] is True, panel.text
    panel_id = live.conversation_id(panel_number)
    panel_thread = api.thread(panel_id)
    assert panel_thread["conversation"]["mode"] == "bot"
    templates = [m for m in panel_thread["messages"] if m["kind"] == "template"]
    assert len(templates) == 1 and templates[0]["sender"] == "system" and templates[0]["body"] == RENDERED
