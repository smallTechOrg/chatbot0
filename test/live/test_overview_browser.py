"""
The Overview page in a real browser (Playwright, headless Chromium) at a desktop and a phone size, against the real
Flask app serving the built frontend (frontend/out). Enquiries are seeded straight into the database (no model call);
one WhatsApp chat comes through the signed webhook with the fake Graph. Needs `pip install -r requirements-e2e.txt`,
`python -m playwright install chromium` and `npm run build` in frontend/.

Set OVERVIEW_SHOTS_DIR to a folder to also save the review screenshots (dark and light, 1280 and 390 wide).
"""

import os
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from core import config, db_pool
from inbox import repository as inbox_repository

SIZES = [
    pytest.param({"width": 1280, "height": 900}, id="desktop-1280"),
    pytest.param({"width": 390, "height": 844}, id="phone-390"),
]
WAIT_MS = 15_000

LONG_SUMMARY = (
    "Runs a small bakery with three outlets and wants the chatbot on its ordering page and on WhatsApp. Asked how "
    "many conversations the Basic plan covers, whether the bot can take cake orders with a pickup time, and if it "
    "can hand over to the shop manager when a customer is unhappy. Said they would decide by the end of the week "
    "and would like a short demo before that. Also asked whether invoices can be raised in rupees with GST, and "
    "whether the chat history can be exported for the accountant at the end of each month."
)


@pytest.fixture(scope="module")
def browser():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        if os.getenv("REQUIRE_LIVE") == "1":
            pytest.fail("REQUIRE_LIVE=1 but playwright is not installed (pip install -r requirements-e2e.txt)")
        pytest.skip("playwright is not installed (pip install -r requirements-e2e.txt)")
    assert (config.FRONTEND_DIR / "dashboard" / "index.html").is_file(), (
        f"the built Overview page is missing under {config.FRONTEND_DIR}: run `npm run build` in frontend/"
    )
    with sync_playwright() as playwright:
        launched = playwright.chromium.launch(headless=True)
        yield launched
        launched.close()


@pytest.fixture
def make_page(browser, live_world):
    contexts = []

    def make(viewport, theme="dark"):
        context = browser.new_context(viewport=viewport, reduced_motion="reduce")
        value, _ = live_world.session_cookie()
        context.add_cookies([{"name": "session", "value": value, "url": live_world.server.url}])
        context.add_init_script(f"try{{localStorage.setItem('chatbot0-theme','{theme}')}}catch(e){{}}")
        contexts.append(context)
        page = context.new_page()
        page.set_default_timeout(WAIT_MS)
        return page

    yield make
    for context in contexts:
        context.close()


@pytest.fixture
def page(make_page, request):
    return make_page(request.param)


class Seed:
    """Enquiries of the live tenant, written the way the product writes them (a chat_info row, then a web exchange)."""

    def __init__(self, live):
        self.live = live
        self.key = live.tenant["key"]
        self.ids: dict[str, str] = {}

    def enquiry(self, label, name, text, minutes_ago=5, conversation=None, **columns):
        live = self.live
        sid = live.world.lead(self.key, name)
        inbox_repository.record_web_exchange(sid, self.key, text, "Thanks, someone will get back to you.", 1.0)
        values = {"is_enquiry": True, "enquiry_source": "ai", "classified_at": datetime.now().astimezone(), **columns}
        sets = ", ".join(f"{c} = %({c})s" for c in values)
        with db_pool.get_connection() as conn:
            conn.execute(f"UPDATE chat_info SET {sets} WHERE session_id = %(sid)s", {**values, "sid": sid})
            when = datetime.now().astimezone() - timedelta(minutes=minutes_ago)
            conn.execute("UPDATE wa_conversations SET last_message_at = %s WHERE session_id = %s", (when, sid))
            if conversation:
                conn.execute(f"UPDATE wa_conversations SET {conversation} WHERE session_id = %s", (sid,))
        self.ids[label] = sid
        return sid

    def all(self):
        """The five action kinds, a long summary, an update, notes, contact chips, and one of each other state."""
        now_sql = datetime.now().astimezone()
        self.enquiry(
            "ai",
            "Priya Shah",
            "How much is the pro plan for 5 users?",
            minutes_ago=12,
            email="priya@acme-bakery.example",
            mobile="+91 98765 43210",
            summary="Asked the price of the Pro plan for 5 users and wants a demo on Friday.",
            summary_update="Now wants the quote sent to her accountant as well.",
            summary_update_at=now_sql - timedelta(minutes=40),
            action_needed="Send the quote for 5 users",
            action_at=now_sql - timedelta(minutes=30),
            remarks="Called, will visit Friday",
        )
        self.enquiry(
            "bot",
            "Rahul Verma",
            "buy cheap followers now",
            minutes_ago=3,
            summary="Pasted the same promotional message three times; looks automated.",
            conversation="suspected_bot_at = NOW(), needs_reply = TRUE",
        )
        self.enquiry(
            "person",
            "Meera Iyer",
            "I want to speak to someone about my order",
            minutes_ago=25,
            mobile="+91 90000 11111",
            summary="Her cake order was delivered a day late and she wants the money back for the delivery.",
            conversation="handoff_requested_at = NOW(), needs_reply = TRUE",
        )
        self.enquiry(
            "waiting",
            "Arjun Das",
            "Is the shop open on Sunday?",
            minutes_ago=50,
            summary="Asking whether the Koramangala outlet is open on Sunday morning for a pickup.",
            conversation="mode = 'human', last_message_sender = 'customer', needs_reply = TRUE",
        )
        self.enquiry("none", "Neha Kapoor", "Do you ship to Pune?", minutes_ago=180, summary=LONG_SUMMARY)
        self.enquiry("undecided", "Sam Lee", "hello?", minutes_ago=600, is_enquiry=None, classified_at=None, summary="")
        self.enquiry(
            "closed",
            "Closed Carla",
            "Thanks, all sorted",
            minutes_ago=3000,
            enquiry_state="closed",
            summary="Order sorted.",
        )
        self.enquiry(
            "archived", "Archived Abe", "ok", minutes_ago=60000, enquiry_state="archived", summary="Went quiet."
        )
        self.enquiry("not", "Spam Sid", "win a prize", minutes_ago=90, is_enquiry=False, summary="Spam.")
        return self


@pytest.fixture
def seeded(live_world):
    seed = Seed(live_world).all()
    yield seed
    with db_pool.get_connection() as conn:
        conn.execute("DELETE FROM wa_conversations WHERE session_id = ANY(%s)", (live_world.world.sessions,))
        conn.execute("DELETE FROM enquiry_events WHERE session_id = ANY(%s)", (live_world.world.sessions,))


def card(page, name):
    return page.get_by_role("article", name=re.compile(re.escape(name)))


def open_overview(page, live):
    page.goto(f"{live.server.url}/dashboard/")
    page.get_by_role("tab", name=re.compile("^Open")).wait_for()
    page.get_by_role("article").first.wait_for()


def no_sideways_scroll(page):
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")


@pytest.mark.parametrize("page", SIZES, indirect=True)
def test_cards_say_what_the_chat_was_about_and_what_to_do(page, live_world, seeded):
    from playwright.sync_api import expect

    open_overview(page, live_world)
    expect(page.get_by_role("heading", name="Overview")).to_be_visible()

    ai = card(page, "Priya Shah")
    expect(ai).to_contain_text("Send the quote for 5 users")
    expect(ai).to_contain_text("Asked the price of the Pro plan for 5 users")
    expect(ai).to_contain_text("Now wants the quote sent to her accountant as well.")
    expect(ai.get_by_role("button", name=re.compile("Copy phone number"))).to_be_visible()
    expect(ai.get_by_role("button", name=re.compile("Copy email"))).to_be_visible()
    expect(ai.get_by_text("Contact left")).to_be_visible()
    expect(card(page, "Rahul Verma")).to_contain_text("Possible bot")
    expect(card(page, "Meera Iyer")).to_contain_text("Customer asked for a person")
    expect(card(page, "Arjun Das")).to_contain_text(re.compile("Reply waiting (since|for)"))
    expect(card(page, "Neha Kapoor")).to_contain_text("No action needed")
    expect(card(page, "Sam Lee")).to_contain_text("Summary coming soon")
    expect(card(page, "Sam Lee").get_by_text("Unclassified")).to_be_visible()
    # a long summary is clamped, with a way to read it all
    long_card = card(page, "Neha Kapoor")
    long_card.get_by_role("button", name="Show more").click()
    expect(long_card).to_contain_text("end of each month")
    # closed, archived and not-an-enquiry chats are not in the Open tab
    expect(page.get_by_role("article", name=re.compile("Closed Carla"))).to_have_count(0)
    expect(page.get_by_role("tab", name=re.compile("^Closed"))).to_contain_text("1")
    assert no_sideways_scroll(page)

    stats = page.get_by_label("At a glance")
    expect(stats.get_by_role("button", name=re.compile("Need action"))).to_contain_text("4")


@pytest.mark.parametrize("page", SIZES, indirect=True)
def test_open_chat_goes_to_the_inbox_thread(page, live_world, seeded):
    open_overview(page, live_world)
    link = card(page, "Priya Shah").get_by_role("link", name="Open chat")
    with db_pool.get_connection() as conn:
        cid = conn.execute("SELECT id FROM wa_conversations WHERE session_id = %s", (seeded.ids["ai"],)).fetchone()[0]
    assert link.get_attribute("href") == f"/dashboard/inbox/?c={cid}"
    link.click()
    page.wait_for_url(re.compile(rf"/dashboard/inbox/\?c={cid}"))


@pytest.mark.parametrize("page", SIZES, indirect=True)
def test_a_state_change_leaves_the_tab_and_undo_brings_it_back(page, live_world, seeded):
    from playwright.sync_api import expect

    open_overview(page, live_world)
    target = card(page, "Neha Kapoor")
    target.get_by_role("button", name=re.compile("Change state of Neha Kapoor")).click()
    page.get_by_role("menuitem", name="Closed").click()
    expect(page.get_by_role("article", name=re.compile("Neha Kapoor"))).to_have_count(0)
    toast = page.get_by_role("status").filter(has_text="Enquiry closed")
    expect(toast).to_be_visible()
    expect(page.get_by_role("tab", name=re.compile("^Closed"))).to_contain_text("2")
    with db_pool.get_connection() as conn:
        state = conn.execute(
            "SELECT enquiry_state FROM chat_info WHERE session_id = %s", (seeded.ids["none"],)
        ).fetchone()[0]
    assert state == "closed"

    toast.get_by_role("button", name="Undo").click()
    expect(card(page, "Neha Kapoor")).to_be_visible()
    with db_pool.get_connection() as conn:
        state = conn.execute(
            "SELECT enquiry_state FROM chat_info WHERE session_id = %s", (seeded.ids["none"],)
        ).fetchone()[0]
    assert state == "open"


@pytest.mark.parametrize("page", SIZES, indirect=True)
def test_bulk_archive_and_notes_and_history(page, live_world, seeded):
    from playwright.sync_api import expect

    open_overview(page, live_world)
    for name in ("Neha Kapoor", "Sam Lee", "Arjun Das"):
        card(page, name).get_by_role("checkbox").check()
    bar = page.get_by_role("region", name="Bulk actions")
    expect(bar).to_contain_text("3 selected")
    bar.get_by_role("button", name="Archive").click()
    for name in ("Neha Kapoor", "Sam Lee", "Arjun Das"):
        expect(page.get_by_role("article", name=re.compile(name))).to_have_count(0)
    expect(bar).to_have_count(0)
    expect(page.get_by_role("tab", name=re.compile("^Archived"))).to_contain_text("4")

    # delete asks first and names the count
    card(page, "Meera Iyer").get_by_role("checkbox").check()
    card(page, "Rahul Verma").get_by_role("checkbox").check()
    page.get_by_role("region", name="Bulk actions").get_by_role("button", name="Delete…").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("Delete 2 enquiries?")
    dialog.get_by_role("button", name="Cancel").click()
    expect(card(page, "Meera Iyer")).to_be_visible()
    page.get_by_role("region", name="Bulk actions").get_by_role("button", name="Clear selection").click()

    # notes save on blur; history lists the changes
    priya = card(page, "Priya Shah")
    priya.get_by_role("button", name="Notes").click()
    box = priya.get_by_label("Notes", exact=True)
    box.fill("Quote sent by email on Friday")
    box.blur()
    expect(priya.get_by_text("Saved")).to_be_visible()
    with db_pool.get_connection() as conn:
        notes = conn.execute("SELECT remarks FROM chat_info WHERE session_id = %s", (seeded.ids["ai"],)).fetchone()[0]
    assert notes == "Quote sent by email on Friday"
    priya.get_by_role("button", name="History").click()
    expect(priya.get_by_role("heading", name="History")).to_be_visible()
    expect(priya.get_by_text(re.compile("No changes yet|by"))).to_be_visible()


@pytest.mark.parametrize("page", SIZES, indirect=True)
def test_filters_narrow_the_list(page, live_world, seeded):
    from playwright.sync_api import expect

    open_overview(page, live_world)
    # needs action
    page.get_by_role("button", name="Needs action", exact=True).click()
    expect(page.get_by_role("article")).to_have_count(4)
    expect(page.get_by_role("article", name=re.compile("Neha Kapoor"))).to_have_count(0)
    chip = page.get_by_role("button", name="Remove filter: Needs action")
    chip.click()
    expect(page.get_by_role("article")).to_have_count(6)
    # search
    page.get_by_label("Search enquiries").fill("Meera")
    expect(page.get_by_role("article")).to_have_count(1)
    page.get_by_label("Search enquiries").fill("")
    expect(page.get_by_role("article")).to_have_count(6)
    # the Filters popover: channel Web keeps these (all web), WhatsApp has none
    page.get_by_role("button", name=re.compile("^Filters")).click()
    filters = page.get_by_role("dialog", name="Filters")
    filters.get_by_role("button", name="WhatsApp", exact=True).click()
    page.get_by_role("button", name="Done").click()
    expect(page.get_by_text("No enquiries match these filters")).to_be_visible()
    page.get_by_role("button", name="Clear filters").click()
    expect(page.get_by_role("article")).to_have_count(6)
    # the tabs
    page.get_by_role("tab", name=re.compile("^Not enquiries")).click()
    expect(page.get_by_role("article")).to_have_count(1)
    expect(card(page, "Spam Sid")).to_contain_text("Not an enquiry")
    # a stat tile applies its filter
    page.get_by_label("At a glance").get_by_role("button", name=re.compile("Need action")).click()
    expect(page.get_by_role("article")).to_have_count(4)


def test_the_phone_has_no_sideways_scroll_and_the_menu_reaches_admin(make_page, live_world, seeded):
    from playwright.sync_api import expect

    page = make_page({"width": 390, "height": 844})
    open_overview(page, live_world)
    assert no_sideways_scroll(page)
    nav = page.get_by_role("navigation", name="Dashboard")
    admin = nav.get_by_role("link", name="Admin")
    admin.scroll_into_view_if_needed()
    expect(admin).to_be_in_viewport()
    page.get_by_role("button", name="Filters").click()
    sheet = page.get_by_role("dialog", name="Filters")
    box = sheet.bounding_box()
    assert box["y"] > 150 and box["width"] >= 388  # a bottom sheet
    assert no_sideways_scroll(page)


def test_a_whatsapp_chat_shows_with_the_whatsapp_channel(make_page, live_world, seeded):
    from playwright.sync_api import expect

    wa_id = live_world.new_customer()
    live_world.customer_says(wa_id, "Hi, do you do weddings cakes?", name="Wedding Wanda")
    page = make_page({"width": 1280, "height": 900})
    open_overview(page, live_world)
    wanda = card(page, "Wedding Wanda")
    expect(wanda).to_be_visible()
    expect(wanda.get_by_text("WhatsApp", exact=False).first).to_be_attached()
    page.get_by_role("button", name=re.compile("^Filters")).click()
    page.get_by_role("dialog", name="Filters").get_by_role("button", name="WhatsApp", exact=True).click()
    page.get_by_role("button", name="Done").click()
    expect(page.get_by_role("article")).to_have_count(1)


def test_empty_loading_and_error_states(make_page, live_world):
    from playwright.sync_api import expect

    page = make_page({"width": 1280, "height": 900})

    # slow answer: the skeleton shows first
    def slow(route):
        time.sleep(0.7)
        route.continue_()

    page.route("**/api/overview/enquiries*", slow)
    page.goto(f"{live_world.server.url}/dashboard/")
    expect(page.get_by_label("Loading enquiries")).to_be_visible()
    expect(page.get_by_text("No open enquiries")).to_be_visible()
    page.get_by_role("button", name="Needs action", exact=True).click()
    expect(page.get_by_text("Nothing needs you. Nice.")).to_be_visible()
    # an error shows a banner with Retry
    page.unroute("**/api/overview/enquiries*")
    page.route(
        "**/api/overview/enquiries*", lambda route: route.fulfill(status=500, json={"success": False, "error": "Boom"})
    )
    page.get_by_role("tab", name=re.compile("^Closed")).click()
    banner = page.get_by_role("alert").filter(has_text="Boom")
    expect(banner).to_be_visible()
    page.unroute("**/api/overview/enquiries*")
    banner.get_by_role("button", name="Retry").click()
    expect(page.get_by_text("No closed enquiries")).to_be_visible()


def test_keyboard_moves_between_cards_and_selects(make_page, live_world, seeded):
    from playwright.sync_api import expect

    page = make_page({"width": 1280, "height": 900})
    open_overview(page, live_world)
    page.get_by_role("article").first.focus()
    page.keyboard.press("j")
    expect(page.get_by_role("article").nth(1)).to_be_focused()
    page.keyboard.press("x")
    expect(page.get_by_role("region", name="Bulk actions")).to_contain_text("1 selected")
    page.keyboard.press("k")
    expect(page.get_by_role("article").first).to_be_focused()
    page.keyboard.press("Escape")
    expect(page.get_by_role("region", name="Bulk actions")).to_have_count(0)
    page.keyboard.press("?")
    expect(page.get_by_role("dialog", name="Keyboard shortcuts")).to_be_visible()


# ---------------------------------------------------------------------------------------------------- screenshots


@pytest.mark.skipif(not os.getenv("OVERVIEW_SHOTS_DIR"), reason="set OVERVIEW_SHOTS_DIR to save the review screenshots")
@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("width,height,label", [(1280, 900, "1280"), (390, 844, "390")])
def test_screenshots(make_page, live_world, seeded, theme, width, height, label):
    out = Path(os.environ["OVERVIEW_SHOTS_DIR"])
    out.mkdir(parents=True, exist_ok=True)
    wa_id = live_world.new_customer()
    live_world.customer_says(wa_id, "Hi, do you do wedding cakes?", name="Wedding Wanda")
    page = make_page({"width": width, "height": height}, theme)

    def shot(name, full=False):
        page.wait_for_timeout(250)
        page.screenshot(path=str(out / f"{name}-{label}-{theme}.png"), full_page=full)

    open_overview(page, live_world)
    page.wait_for_timeout(600)
    shot("1-open", full=True)
    shot("1-open-fold")

    ai = card(page, "Priya Shah")
    ai.get_by_role("button", name="Notes").click()
    ai.get_by_label("Notes", exact=True).fill("Called, will visit on Friday. Send the quote before.")
    ai.get_by_label("Notes", exact=True).blur()
    ai.get_by_role("button", name="History").click()
    page.wait_for_timeout(500)
    ai.scroll_into_view_if_needed()
    page.evaluate("window.scrollBy(0, -110)")
    shot("2-expanded-card")

    for name in ("Neha Kapoor", "Sam Lee", "Arjun Das"):
        card(page, name).get_by_role("checkbox").check()
    page.wait_for_timeout(300)
    shot("3-bulk")
    page.get_by_role("button", name="Clear selection").click()

    page.get_by_role("button", name=re.compile("^Filters")).click()
    page.wait_for_timeout(300)
    shot("4-filters")
    page.keyboard.press("Escape")

    page.get_by_role("tab", name=re.compile("^Archived")).click()
    page.wait_for_timeout(500)
    shot("5-archived")
    page.get_by_role("button", name="Needs action", exact=True).click()
    page.get_by_role("tab", name=re.compile("^Closed")).click()
    page.get_by_label("Search enquiries").fill("zzz nothing")
    page.wait_for_timeout(900)
    shot("6-empty")

    fresh = make_page({"width": width, "height": height}, theme)
    fresh.route("**/api/overview/enquiries*", lambda route: None)
    fresh.goto(f"{live_world.server.url}/dashboard/")
    fresh.get_by_label("Loading enquiries").wait_for()
    fresh.wait_for_timeout(300)
    fresh.screenshot(path=str(out / f"7-loading-{label}-{theme}.png"))
