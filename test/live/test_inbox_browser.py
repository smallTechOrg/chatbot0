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
PICKER_SIZES = [
    pytest.param({"width": 1280, "height": 720}, id="laptop-1280x720"),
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

    # the paper clip is a real button now (phase 3; see test_media_in_the_browser); New chat is real too
    new_chat = page.get_by_role("button", name="New chat", exact=True)
    paper_clip = chat.get_by_role("button", name="Attach an image or file")
    if phone:
        expect(new_chat).to_be_hidden()  # the list is behind the thread on a phone
    else:
        expect(new_chat).to_be_visible()
        expect(new_chat).to_be_enabled()
    expect(paper_clip).to_be_enabled()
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
    box = chat.get_by_role("button", name="Send template").bounding_box()
    assert box is not None and box["y"] >= 0 and box["y"] + box["height"] <= page.viewport_size["height"]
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
    # the dialog never outgrows the screen: the send button and the Close button stay inside the viewport
    height = page.viewport_size["height"]
    for button in (dialog.get_by_role("button", name="Send template"), dialog.get_by_role("button", name="Close")):
        box = button.bounding_box()
        assert box is not None and box["y"] >= 0 and box["y"] + box["height"] <= height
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


@pytest.mark.parametrize("page", SIZES, indirect=True)
def test_a_web_chat_shows_read_only_in_the_browser(page, live_world):
    """A visitor chats through the real POST /chat (real router0); the chat is in the Inbox with the Web badge."""
    import uuid

    import requests
    from playwright.sync_api import expect

    from core import db_pool

    live = live_world
    key = live.tenant["key"]
    with db_pool.get_connection() as conn:
        address = conn.execute("SELECT address FROM domains WHERE key = %s", (key,)).fetchone()[0]
    session_id = str(uuid.uuid4())
    live.world.sessions.append(session_id)
    response = requests.post(
        f"{live.server.url}/chat",
        json={"input": "Hello from the website, what do you sell?", "session_id": session_id, "request_type": "sales"},
        headers={"Origin": f"http://{address}"},
        timeout=60,
    )
    assert response.status_code == 200, response.text
    try:
        page.goto(f"{live.server.url}/dashboard/inbox/")
        chat_list = page.get_by_label("Chat list")
        row = chat_list.get_by_role("button", name=f"Web visitor {session_id[-4:]}")
        expect(row).to_be_visible()
        expect(row.get_by_text("Web", exact=True)).to_be_visible()
        expect(row.get_by_text(key)).to_be_visible()

        # the channel filter keeps web chats and hides the others
        chat_list.get_by_role("button", name="Filters").click()
        chat_list.get_by_role("button", name="WhatsApp", exact=True).click()
        expect(row).to_be_hidden()
        chat_list.get_by_role("button", name="Web", exact=True).click()
        expect(row).to_be_visible()

        row.click()
        chat = page.get_by_label("Chat", exact=True)
        expect(chat.get_by_text("Hello from the website, what do you sell?")).to_be_visible()
        expect(chat.get_by_text("Bot", exact=True)).to_be_visible()
        expect(chat.get_by_text("Replying to website chats is coming soon.")).to_be_visible()
        expect(chat.get_by_role("button", name="Take over")).to_have_count(0)
        expect(chat.get_by_label("Write a reply")).to_have_count(0)
        expect(chat.get_by_text("Reply window")).to_have_count(0)
    finally:
        with db_pool.get_connection() as conn:
            conn.execute("DELETE FROM wa_conversations WHERE session_id = %s", (session_id,))


@pytest.mark.parametrize("page", SIZES, indirect=True)
def test_media_in_the_browser(page, live_world, tmp_path, monkeypatch):
    from playwright.sync_api import expect

    from live.harness import FAKE_JPEG, FAKE_PDF

    monkeypatch.setattr(config, "MEDIA_BUCKET", "")
    monkeypatch.setattr(config, "MEDIA_LOCAL_DIR", str(tmp_path / "media"))
    live = live_world
    wa_id = live.new_customer()
    live.customer_sends_media(wa_id, "image", "browser-img", "image/jpeg", FAKE_JPEG, caption="Look at this")
    media_responses = []
    page.on("response", lambda r: media_responses.append((r.url, r.status)) if "/api/inbox/media/" in r.url else None)
    page.goto(f"{live.server.url}/dashboard/inbox/?c={live.conversation_id(wa_id)}")
    chat = page.get_by_label("Chat", exact=True)

    # the customer's photo is an <img> whose request returned 200, with its caption
    image = chat.locator("img[src^='/api/inbox/media/']")
    expect(image).to_be_visible()
    expect(chat.get_by_text("Look at this")).to_be_visible()
    decoded = (
        "() => { const i = document.querySelector(\"img[src^='/api/inbox/media/']\"); "
        "return !!i && i.complete && i.naturalWidth > 0; }"
    )
    page.wait_for_function(decoded)
    assert any(status == 200 for _, status in media_responses), media_responses

    # attach a PDF with a caption and send it: shows the document chip and the plain-words status
    chat.get_by_test_id("attach-input").set_input_files(
        files=[{"name": "Quote.pdf", "mimeType": "application/pdf", "buffer": FAKE_PDF}]
    )
    expect(chat.get_by_test_id("attachment-preview")).to_be_visible()
    chat.get_by_label("Caption (optional)").fill("The quote")
    chat.get_by_role("button", name="Send file").click()
    bubble = chat.locator('[data-sender="human"]')
    expect(bubble.get_by_text("The quote")).to_be_visible()
    expect(bubble.get_by_text("Quote.pdf").first).to_be_visible()
    expect(bubble.get_by_text("Accepted by WhatsApp, not delivered yet")).to_be_visible()
    assert live.graph.media_sent[-1]["type"] == "document" and live.graph.media_sent[-1]["filename"] == "Quote.pdf"
    assert live.graph.uploads[-1]["bytes"] == FAKE_PDF

    # a .zip is refused in the browser before anything is sent
    sent_before = len(live.graph.uploads)
    chat.get_by_test_id("attach-input").set_input_files(
        files=[{"name": "archive.zip", "mimeType": "application/zip", "buffer": b"PK\x03\x04" + b"0" * 50}]
    )
    expect(chat.get_by_text("This file type can't be sent on WhatsApp.")).to_be_visible()
    assert len(live.graph.uploads) == sent_before


def _inside_viewport(page, locator):
    box = locator.bounding_box()
    size = page.viewport_size
    assert box is not None, "the button is not on the page"
    assert box["y"] >= 0 and box["y"] + box["height"] <= size["height"], (box, size)
    assert box["x"] >= 0 and box["x"] + box["width"] <= size["width"], (box, size)
    assert page.evaluate("document.documentElement.scrollHeight") <= size["height"], "the page itself scrolls"


@pytest.mark.parametrize("page", PICKER_SIZES, indirect=True)
def test_template_picker_stays_in_the_viewport(page, live_world, inbox_world):
    from playwright.sync_api import expect

    live = live_world
    # window open: the composer and its Send button are on screen
    open_id = live.new_customer()
    live.customer_says(open_id, "Hi there", name="Open Customer")
    page.goto(f"{live.server.url}/dashboard/inbox/?c={live.conversation_id(open_id)}")
    chat = page.get_by_label("Chat", exact=True)
    expect(chat.get_by_label("Write a reply")).to_be_visible()
    _inside_viewport(page, chat.get_by_role("button", name="Send", exact=True))

    # window closed: selecting a template (no values, then one with a value) keeps Send template on screen
    old_id = live.new_customer()
    live.customer_says(old_id, "Hello from long ago", name="Old Customer")
    inbox_world.backdate_inbound(live.conversation_id(old_id), 30)
    page.goto(f"{live.server.url}/dashboard/inbox/?c={live.conversation_id(old_id)}")
    chat = page.get_by_label("Chat", exact=True)
    chat.get_by_role("button", name="Choose a template").click()
    send = chat.get_by_role("button", name="Send template")
    _inside_viewport(page, send)
    chat.get_by_role("button", name="greetingsfromsmalltech").click()
    expect(chat.get_by_test_id("template-preview")).to_contain_text("Greetings from smallTech!")
    expect(send).to_be_enabled()
    _inside_viewport(page, send)
    chat.get_by_role("button", name="order_update").click()
    chat.get_by_label("Body value 1").fill("Maya")
    _inside_viewport(page, send)
    _inside_viewport(page, chat.get_by_role("button", name="Cancel"))
    # a named template: one input per name, the preview fills them, and Graph gets parameter_name
    chat.get_by_role("button", name="enquiry_followup").click()
    chat.get_by_label("name", exact=True).fill("Maya")
    chat.get_by_label("enquiry", exact=True).fill("pricing")
    expect(chat.get_by_test_id("template-preview")).to_have_text("Hi Maya, thanks for asking about pricing.")
    _inside_viewport(page, send)
    send.click()
    expect(
        chat.locator('[data-sender="human"]').get_by_text("Hi Maya, thanks for asking about pricing.")
    ).to_be_visible()
    sent = live.graph.templates_sent[-1]
    assert sent["to"] == old_id and sent["name"] == "enquiry_followup"
    assert sent["components"] == [
        {
            "type": "body",
            "parameters": [
                {"type": "text", "parameter_name": "name", "text": "Maya"},
                {"type": "text", "parameter_name": "enquiry", "text": "pricing"},
            ],
        }
    ]


def _in_viewport(page, locator) -> None:
    box = locator.bounding_box()
    width = page.viewport_size["width"]
    assert box is not None and box["x"] >= 0 and box["x"] + box["width"] <= width, (box, width)


@pytest.mark.parametrize("page", SIZES, indirect=True)
def test_bulk_archive_restore_and_delete_in_the_browser(page, live_world):
    """Choose chats, archive them after a confirm, find them under Archived, restore one, let a customer message
    bring another back, and delete one from the thread menu."""
    from playwright.sync_api import expect

    live = live_world
    people = {}
    for name in ("Zed One", "Zed Two", "Zed Three"):
        people[name] = live.new_customer()
        live.customer_says(people[name], f"Hello, this is {name}", name=name)
    page.goto(f"{live.server.url}/dashboard/inbox/")
    chat_list = page.get_by_label("Chat list")
    rows = {name: chat_list.get_by_role("button", name=name) for name in people}
    for row in rows.values():
        expect(row).to_be_visible()

    # choose two and archive them
    chat_list.get_by_role("button", name="Select", exact=True).click()
    chat_list.get_by_label("Select Zed One").check()
    chat_list.get_by_label("Select Zed Two").check()
    expect(chat_list.get_by_text("2 selected")).to_be_visible()
    toolbar = chat_list.get_by_role("toolbar", name="Chat actions")
    toolbar.get_by_role("button", name="Archive").click()
    dialog = page.get_by_role("dialog", name="Archive 2 chats?")
    expect(dialog).to_be_visible()
    _in_viewport(page, dialog)
    dialog.get_by_role("button", name="Archive").click()
    expect(page.get_by_text("2 chats archived.")).to_be_visible()
    expect(rows["Zed One"]).to_be_hidden()
    expect(rows["Zed Two"]).to_be_hidden()
    expect(rows["Zed Three"]).to_be_visible()

    # they are under Archived, where the toolbar offers Restore
    chat_list.get_by_role("tab", name="Archived").click()
    expect(rows["Zed One"]).to_be_visible()
    expect(rows["Zed Two"]).to_be_visible()
    expect(rows["Zed Three"]).to_be_hidden()
    chat_list.get_by_label("Select Zed One").check()
    expect(toolbar.get_by_role("button", name="Archive")).to_have_count(0)
    toolbar.get_by_role("button", name="Restore").click()
    page.get_by_role("dialog", name="Restore 1 chat?").get_by_role("button", name="Restore").click()
    expect(rows["Zed One"]).to_be_hidden()

    # a new customer message brings an archived chat back by itself
    live.customer_says(people["Zed Two"], "I am back", name="Zed Two")
    expect(rows["Zed Two"]).to_be_hidden(timeout=POLL_MS)
    chat_list.get_by_role("tab", name="All", exact=True).click()
    for name in people:
        expect(rows[name]).to_be_visible()
    toolbar.get_by_role("button", name="Cancel").click()

    # delete from the thread menu: gone from the list and from the Archived view
    rows["Zed Three"].click()
    chat = page.get_by_label("Chat", exact=True)
    expect(chat.get_by_text("Hello, this is Zed Three")).to_be_visible()
    chat.get_by_role("button", name="Actions").click()
    chat.get_by_role("menuitem", name="Delete").click()
    confirm = page.get_by_role("dialog", name="Delete this chat?")
    expect(confirm.get_by_text("hides the chat for everyone")).to_be_visible()
    confirm.get_by_role("button", name="Delete").click()
    expect(chat_list).to_be_visible()
    expect(rows["Zed Three"]).to_be_hidden()
    assert live.api().get(f"/api/inbox/conversations/{live.conversation_id(people['Zed Three'])}").status_code == 404


@pytest.mark.parametrize("page", SIZES, indirect=True)
def test_the_filter_bar_fits_and_filters_in_the_browser(page, live_world):
    """The compact filter bar works at a phone width: nothing overflows, channel and date narrow the list."""
    import uuid

    from playwright.sync_api import expect

    from core import db_pool
    from inbox import repository

    live = live_world
    wa_id = live.new_customer()
    live.customer_says(wa_id, "Hello on WhatsApp", name="Filter WhatsApp")
    session_id = str(uuid.uuid4())
    live.world.sessions.append(session_id)
    repository.record_web_exchange(session_id, live.tenant["key"], "Hello on the web", "Hi!", 0.2)
    try:
        page.goto(f"{live.server.url}/dashboard/inbox/")
        chat_list = page.get_by_label("Chat list")
        whatsapp_row = chat_list.get_by_role("button", name="Filter WhatsApp")
        web_row = chat_list.get_by_role("button", name=f"Web visitor {session_id[-4:]}")
        expect(whatsapp_row).to_be_visible()
        expect(web_row).to_be_visible()

        chat_list.get_by_role("button", name="Filters").click()
        for control in (
            chat_list.get_by_role("group", name="Channel"),
            chat_list.get_by_label("WhatsApp number"),
            chat_list.get_by_label("Site"),
            chat_list.get_by_label("Date"),
            chat_list.get_by_role("tablist"),
            chat_list.get_by_role("button", name="Filters"),
        ):
            expect(control).to_be_visible()
            _in_viewport(page, control)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

        chat_list.get_by_role("button", name="Web", exact=True).click()
        expect(whatsapp_row).to_be_hidden()
        expect(web_row).to_be_visible()
        chat_list.get_by_role("button", name="All channels").click()
        expect(whatsapp_row).to_be_visible()

        chat_list.get_by_label("Date").select_option("today")
        expect(chat_list.get_by_role("button", name="Filters (1)")).to_be_visible()
        expect(whatsapp_row).to_be_visible()
        with db_pool.get_connection() as conn:
            conn.execute(
                "UPDATE wa_conversations SET last_message_at = now() - interval '10 days' WHERE session_id = %s",
                (session_id,),
            )
        chat_list.get_by_label("Date").select_option("any")
        chat_list.get_by_label("Date").select_option("7d")
        expect(web_row).to_be_hidden()
        expect(whatsapp_row).to_be_visible()
        chat_list.get_by_label("Date").select_option("30d")
        expect(web_row).to_be_visible()
        chat_list.get_by_label("Date").select_option("custom")
        _in_viewport(page, chat_list.get_by_label("From"))
        _in_viewport(page, chat_list.get_by_label("To"))
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    finally:
        with db_pool.get_connection() as conn:
            conn.execute("DELETE FROM wa_conversations WHERE session_id = %s", (session_id,))


@pytest.mark.parametrize("page", SIZES, indirect=True)
def test_the_leads_page_sorts_by_last_message_and_opens_the_inbox(page, live_world):
    import re
    import uuid

    from playwright.sync_api import expect

    from core import db_pool
    from inbox import repository

    live = live_world
    key = live.tenant["key"]
    token = uuid.uuid4().hex[:6]
    older, newer = f"Lead Older {token}", f"Lead Newer {token}"
    sessions = {older: live.world.lead(key, older), newer: live.world.lead(key, newer)}
    for sid in sessions.values():
        repository.record_web_exchange(sid, key, "Do you have a price list?", "Yes.", 0.2)
    try:
        with db_pool.get_connection() as conn:
            # the older lead was created last, but its chat is two days old
            conn.execute(
                "UPDATE wa_conversations SET last_message_at = now() - interval '2 days' WHERE session_id = %s",
                (sessions[older],),
            )
            conn.execute("UPDATE chat_info SET created_at = now() WHERE session_id = %s", (sessions[older],))
            conn.execute(
                "UPDATE chat_info SET created_at = now() - interval '5 days' WHERE session_id = %s", (sessions[newer],)
            )
            conversation_id = conn.execute(
                "SELECT id FROM wa_conversations WHERE session_id = %s", (sessions[newer],)
            ).fetchone()[0]
        page.goto(f"{live.server.url}/dashboard/")
        names = page.get_by_role("button", name=re.compile(f"Lead (Older|Newer) {token}"))
        expect(names).to_have_count(2)
        assert [t.strip() for t in names.all_text_contents()] == [newer, older]

        page.get_by_role("button", name="WhatsApp", exact=True).click()
        expect(names).to_have_count(0)
        page.get_by_role("button", name="Web", exact=True).click()
        expect(names).to_have_count(2)

        row = page.get_by_role("row").filter(has_text=newer)
        row.get_by_role("link", name="Open in Inbox").click()
        page.wait_for_url(re.compile(rf"/dashboard/inbox/\?c={conversation_id}$"))
        expect(page.get_by_label("Chat", exact=True).get_by_text("Do you have a price list?")).to_be_visible()
    finally:
        with db_pool.get_connection() as conn:
            conn.execute("DELETE FROM wa_conversations WHERE session_id = ANY(%s)", (list(sessions.values()),))
