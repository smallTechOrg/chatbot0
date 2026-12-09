"""
The inbox page in a real browser (Playwright, headless Chromium) at a desktop and a phone size, against the real
Flask app serving the built frontend (frontend/out) and the real router0. The Graph API and Slack are fakes, so
nothing is sent to WhatsApp. Needs `pip install -r requirements-e2e.txt && python -m playwright install chromium`
and `npm run build` in frontend/.
"""

import os

import pytest

from core import config

SIZES = [
    pytest.param({"width": 1280, "height": 800}, id="desktop-1280x800"),
    pytest.param({"width": 390, "height": 844}, id="phone-390x844"),
]
WAIT_MS = 15_000
POLL_MS = 8_000  # a new customer message must show within this long (the thread polls every few seconds)


@pytest.fixture(scope="module")
def browser():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        if os.getenv("REQUIRE_LIVE") == "1":
            pytest.fail("REQUIRE_LIVE=1 but playwright is not installed (pip install -r requirements-e2e.txt)")
        pytest.skip("playwright is not installed (pip install -r requirements-e2e.txt)")
    assert (config.FRONTEND_DIR / "dashboard" / "inbox" / "index.html").is_file(), (
        f"the built inbox page is missing under {config.FRONTEND_DIR}: run `npm run build` in frontend/"
    )
    with sync_playwright() as playwright:
        launched = playwright.chromium.launch(headless=True)
        yield launched
        launched.close()


@pytest.fixture
def page(browser, live_world, request):
    context = browser.new_context(viewport=request.param)
    value, _ = live_world.session_cookie()
    context.add_cookies([{"name": "session", "value": value, "url": live_world.server.url}])
    opened = context.new_page()
    opened.set_default_timeout(WAIT_MS)
    yield opened
    context.close()


@pytest.mark.parametrize("page", SIZES, indirect=True)
def test_inbox_in_the_browser(page, live_world, inbox_world):
    from playwright.sync_api import expect

    live = live_world
    phone = page.viewport_size["width"] < 768
    wa_id = live.new_customer()
    live.customer_says(wa_id, "Hi, what do you do?", name="Browser Customer")
    cid = live.conversation_id(wa_id)

    # the chat from the webhook is in the list; open it
    page.goto(f"{live.server.url}/dashboard/inbox/")
    chat_list = page.get_by_label("Chat list")
    row = chat_list.get_by_role("button", name="Browser Customer")
    expect(row).to_be_visible()
    row.click()
    chat = page.get_by_label("Chat", exact=True)
    expect(chat.get_by_text("Hi, what do you do?")).to_be_visible()
    expect(chat.get_by_text("Bot", exact=True)).to_be_visible()
    expect(chat.get_by_text("Accepted by WhatsApp, not delivered yet")).to_be_visible()
    expect(chat.get_by_text("The bot is replying")).to_be_visible()

    # a new customer message shows up by itself, within the poll time
    live.customer_says(wa_id, "Do you have a price list?", name="Browser Customer")
    expect(chat.get_by_text("Do you have a price list?")).to_be_visible(timeout=POLL_MS)

    # typing one character takes the chat over at once
    box = chat.get_by_label("Write a reply")
    box.press_sequentially("H")
    expect(chat.get_by_text("A person is replying")).to_be_visible()
    box.press_sequentially("ello from the team")
    chat.get_by_role("button", name="Send", exact=True).click()
    sent = chat.get_by_text("Hello from the team", exact=True)
    expect(sent).to_be_visible()
    bubble = chat.locator('[data-sender="human"]')
    expect(bubble.get_by_text("You", exact=True)).to_be_visible()
    expect(bubble.get_by_text("Accepted by WhatsApp, not delivered yet")).to_be_visible()
    assert live.graph.texts()[-1] == "Hello from the team"
    assert live.graph.sent[-1]["to"] == wa_id

    # hand back to the bot: an event line appears and the bar changes
    chat.get_by_role("button", name="Hand back to bot").click()
    expect(chat.get_by_text("handed the chat back to the bot")).to_be_visible()
    expect(chat.get_by_text("The bot is replying")).to_be_visible()

    # the paper clip is still a labelled stub (media arrives in phase 3); New chat is real now
    new_chat = page.get_by_role("button", name="New chat", exact=True)
    paper_clip = chat.get_by_role("button", name="Images and files - coming soon")
    if phone:
        expect(new_chat).to_be_hidden()  # the list is behind the thread on a phone
    else:
        expect(new_chat).to_be_visible()
        expect(new_chat).to_be_enabled()
    expect(paper_clip).to_be_disabled()
    back = chat.get_by_role("button", name="Chats")
    if phone:
        # the back arrow returns to the list
        back.click()
        expect(chat_list).to_be_visible()
        expect(page.get_by_label("Chat", exact=True)).to_be_hidden()
        expect(new_chat).to_be_visible()
        expect(new_chat).to_be_enabled()
        expect(chat_list.get_by_role("button", name="Browser Customer")).to_be_visible()
    else:
        expect(back).to_be_hidden()

    # a chat whose window closed shows the panel with the template picker
    old_id = live.new_customer()
    live.customer_says(old_id, "Hello from long ago", name="Old Customer")
    inbox_world.backdate_inbound(live.conversation_id(old_id), 30)
    page.goto(f"{live.server.url}/dashboard/inbox/?c={live.conversation_id(old_id)}")
    chat = page.get_by_label("Chat", exact=True)
    expect(chat.get_by_text("The 24-hour reply window is closed")).to_be_visible()
    chat.get_by_role("button", name="Choose a template").click()
    chat.get_by_role("button", name="order_update").click()
    chat.get_by_label("Body value 1").fill("Old Customer")
    expect(chat.get_by_test_id("template-preview")).to_have_text("Hi Old Customer, your order is ready.")
    chat.get_by_role("button", name="Send template").click()
    bubble = chat.locator('[data-sender="human"]')
    expect(bubble.get_by_text("Hi Old Customer, your order is ready.")).to_be_visible()
    expect(bubble.get_by_text("Template: order_update")).to_be_visible()
    assert live.graph.templates_sent[-1]["to"] == old_id
    assert cid != live.conversation_id(old_id)


@pytest.mark.parametrize("page", SIZES, indirect=True)
def test_new_chat_in_the_browser(page, live_world):
    from playwright.sync_api import expect

    live = live_world
    number = live.new_customer()
    page.goto(f"{live.server.url}/dashboard/inbox/")
    page.get_by_role("button", name="New chat", exact=True).click()
    dialog = page.get_by_role("dialog", name="New chat")
    expect(dialog).to_be_visible()
    dialog.get_by_label("From").select_option(index=1)
    dialog.get_by_label("To").fill(f"+{number}")
    dialog.get_by_role("button", name="order_update").click()
    dialog.get_by_label("Body value 1").fill("Maya")
    expect(dialog.get_by_test_id("template-preview")).to_have_text("Hi Maya, your order is ready.")
    dialog.get_by_role("button", name="Send template").click()

    # the dialog closes and the new chat opens in human mode with the rendered text
    expect(dialog).to_be_hidden()
    chat = page.get_by_label("Chat", exact=True)
    expect(chat.get_by_text("Hi Maya, your order is ready.")).to_be_visible()
    expect(chat.get_by_text("Accepted by WhatsApp, not delivered yet")).to_be_visible()
    expect(chat.get_by_text("A person is replying")).to_be_visible()
    expect(chat.get_by_text("Live Admin started this chat")).to_be_visible()
    assert live.graph.templates_sent[-1]["to"] == number

    # no customer message yet: the window is closed, so the composer offers templates. A refusal from Meta is
    # explained in plain words next to the failed message.
    live.graph.answer_error(
        131049, "(#131049) This message was not delivered to maintain healthy ecosystem engagement."
    )
    chat.get_by_role("button", name="Choose a template").click()
    chat.get_by_role("button", name="order_update").click()
    chat.get_by_label("Body value 1").fill("Maya")
    chat.get_by_role("button", name="Send template").click()
    expect(chat.get_by_text("limits how many marketing messages a person gets").first).to_be_visible()
    expect(chat.get_by_text("Utility template").first).to_be_visible()
    live.graph.answer_ok()
