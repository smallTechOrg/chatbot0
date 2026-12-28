"""
A person takes over a website chat, end to end in a real browser (SMA-276, part 2): the visitor writes in the chat
widget, a staff member takes the chat over in the Inbox and replies, the visitor sees the reply by itself (the widget
polls), the bot stays silent while the person has the chat, and a hand back makes the bot answer the waiting message.

The model and the classifier are stubbed: this journey is about who answers, not what is said, so it needs no real
router0 answer (the live conftest still wants ROUTER0_API_KEY to be set, any value). Set CHATBOT0_SHOTS_DIR to save
screenshots. Needs the same setup as test_inbox_browser.py.
"""

import os
from pathlib import Path

import pytest

from core import db_pool
from inbox import handoff
from inbox import web as inbox_web
from live.test_inbox_browser import SIZES, WAIT_MS, browser, page  # noqa: F401  (fixtures)

POLL_MS = 10_000  # the widget and the inbox poll every 3 s


def shot(page, name: str) -> None:
    folder = os.getenv("CHATBOT0_SHOTS_DIR")
    if folder:
        Path(folder).mkdir(parents=True, exist_ok=True)
        page.wait_for_timeout(700)  # let the message animation finish
        page.screenshot(path=str(Path(folder) / f"{name}-{page.viewport_size['width']}px.png"))


@pytest.mark.parametrize("page", SIZES, indirect=True)
def test_a_person_takes_over_a_website_chat_and_hands_it_back(page, browser, live_world, monkeypatch):
    from playwright.sync_api import expect

    live = live_world
    key = live.tenant["key"]
    calls = {"bot": 0}

    def bot(text, session_id, request_type, domain, **kwargs):
        calls["bot"] += 1
        from langchain_core.messages import AIMessage, HumanMessage

        from chat.history import get_session_history

        get_session_history(session_id).add_messages(
            [HumanMessage(content=text), AIMessage(content="I can help with that.")]
        )
        return "I can help with that."

    monkeypatch.setattr("api.chat.get_bot_response", bot)
    monkeypatch.setattr(handoff, "detect", lambda *a, **k: handoff.Verdict(False, 1, None))
    monkeypatch.setattr(
        inbox_web, "draft_reply", lambda *a, **k: "Thanks for waiting. The price list is attached to our site."
    )
    with db_pool.get_connection() as conn:
        address = conn.execute("SELECT address FROM domains WHERE key = %s", (key,)).fetchone()[0]

    # the visitor, in their own browser context (no staff cookie), in the widget
    visitor_context = browser.new_context(viewport=page.viewport_size)
    visitor = visitor_context.new_page()
    visitor.set_default_timeout(WAIT_MS)
    try:
        visitor.goto(f"{live.server.url}/embed/?host=http://{address}")
        visitor.get_by_label("Message input").fill("Do you have a price list?")
        visitor.get_by_role("button", name="Send message").click()
        expect(visitor.get_by_text("I can help with that.")).to_be_visible()
        with db_pool.get_connection() as conn:
            row = conn.execute(
                "SELECT id, session_id FROM wa_conversations WHERE domain_key = %s AND channel = 'web' "
                "ORDER BY id DESC LIMIT 1",
                (key,),
            ).fetchone()
        conversation_id = row[0]
        live.world.sessions.append(row[1])

        # staff: open the web chat, take over by typing, reply
        page.goto(f"{live.server.url}/dashboard/inbox/?c={conversation_id}")
        chat = page.get_by_label("Chat", exact=True)
        expect(chat.get_by_text("Do you have a price list?")).to_be_visible()
        expect(chat.get_by_text("The bot is replying")).to_be_visible()
        expect(chat.get_by_role("button", name="Take over")).to_be_visible()
        expect(chat.get_by_label("Attach an image or file")).to_have_count(0)
        expect(chat.get_by_text("Reply window")).to_have_count(0)
        box = chat.get_by_placeholder("Write a reply")
        box.fill("Hi, this is Live from the team.")
        expect(chat.get_by_text("A person is replying", exact=False)).to_be_visible()
        shot(page, "inbox-web-taken-over-reply-typed-dark")
        page.evaluate("document.documentElement.dataset.theme = 'light'")
        shot(page, "inbox-web-taken-over-reply-typed-light")
        page.evaluate("document.documentElement.dataset.theme = 'dark'")
        chat.get_by_role("button", name="Send", exact=True).click()
        expect(chat.get_by_text("Hi, this is Live from the team.")).to_be_visible()

        # the visitor sees it by itself, with the first name, apart from the bot's
        expect(visitor.get_by_text("Hi, this is Live from the team.")).to_be_visible(timeout=POLL_MS)
        expect(visitor.get_by_test_id("team-label")).to_have_text("Live · Team")
        expect(visitor.get_by_role("status")).to_contain_text("You're chatting with Live")
        shot(visitor, "widget-team-reply")
        chat.get_by_text("Hi, this is Live from the team.").scroll_into_view_if_needed()

        # while a person has the chat the bot says nothing, and the staff member sees the visitor waiting
        before = calls["bot"]
        visitor.get_by_label("Message input").fill("What about delivery?")
        visitor.get_by_role("button", name="Send message").click()
        expect(chat.get_by_text("What about delivery?")).to_be_visible(timeout=POLL_MS)
        assert calls["bot"] == before, "the bot answered a chat a person has"
        expect(visitor.get_by_text("What about delivery?")).to_be_visible()
        assert visitor.get_by_text("I can help with that.").count() == 1

        # hand back: the bot answers the waiting message, and the visitor gets it by polling
        chat.get_by_role("button", name="Hand back to bot").click()
        expect(chat.get_by_text("The bot is replying")).to_be_visible()
        expect(visitor.get_by_text("Thanks for waiting. The price list is attached to our site.")).to_be_visible(
            timeout=POLL_MS
        )
        expect(chat.get_by_text("Thanks for waiting. The price list is attached to our site.")).to_be_visible(
            timeout=POLL_MS
        )

        # a reload keeps the whole conversation, the team message with its name
        visitor.reload()
        expect(visitor.get_by_text("Hi, this is Live from the team.")).to_be_visible()
        expect(visitor.get_by_test_id("team-label")).to_have_text("Live · Team")
    finally:
        visitor_context.close()
        with db_pool.get_connection() as conn:
            conn.execute("DELETE FROM wa_conversations WHERE domain_key = %s AND channel = 'web'", (key,))
