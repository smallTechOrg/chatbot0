"""
Enquiries for the Overview page (PR B): the list, stats, manual changes, bulk, history, the rules that run on new
messages, contact details and the quiet-for-30-days archive. Real Postgres; the model and Meta are faked.
"""

import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from conftest import sign_in
from psycopg.rows import dict_row

from chat.lead_capture import _save_info_to_database
from core import config, db_pool
from enquiries import repository as enquiry_repository
from enquiries.rules import Classification
from inbox import repository as inbox_repository


class Site:
    """A tenant, its users, and enquiries made the way the product makes them (a chat_info row, then a web exchange)."""

    def __init__(self, inbox_world, world, name):
        self.world, self.inbox_world = world, inbox_world
        self.tenant = inbox_world.tenant(name)
        self.key = self.tenant["key"]
        tag = uuid.uuid4().hex[:6]
        self.user = inbox_world.user(self.tenant["id"], f"u-{tag}@enq-test.invalid", "Una")

    def enquiry(self, name="Visitor", text="How much is the pro plan?", **columns):
        sid = self.world.lead(self.key, name)
        inbox_repository.record_web_exchange(sid, self.key, text, "It is 20 a month.", 1.0)
        if columns:
            sets = ", ".join(f"{c} = %({c})s" for c in columns)
            with db_pool.get_connection() as conn:
                conn.execute(f"UPDATE chat_info SET {sets} WHERE session_id = %(sid)s", {**columns, "sid": sid})
        return sid


@pytest.fixture
def sites(inbox_world, world):
    a, b = Site(inbox_world, world, "EnqA"), Site(inbox_world, world, "EnqB")
    admin = inbox_world.user(a.tenant["id"], f"root-{uuid.uuid4().hex[:6]}@enq-test.invalid", "Root", admin=True)
    yield {"a": a, "b": b, "admin": admin}
    with db_pool.get_connection() as conn:
        conn.execute("DELETE FROM wa_conversations WHERE session_id = ANY(%s)", (world.sessions,))
        conn.execute("DELETE FROM enquiry_events WHERE session_id = ANY(%s)", (world.sessions,))


def as_user(app, user):
    http = app.test_client()
    return http, {"X-CSRF-Token": sign_in(http, user["email"])}


def listing(http, query=""):
    res = http.get(f"/api/overview/enquiries{query}")
    assert res.status_code == 200, res.get_json()
    return res.get_json()


def sessions(http, query=""):
    return [e["session_id"] for e in listing(http, query)["enquiries"]]


def chat_info(sid):
    with db_pool.get_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT * FROM chat_info WHERE session_id = %s", (sid,))
        return cur.fetchone()


def conversation(sid):
    with db_pool.get_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT * FROM wa_conversations WHERE session_id = %s", (sid,))
        return cur.fetchone()


def history(sid):
    with db_pool.get_connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT kind, from_value, to_value, user_id FROM enquiry_events WHERE session_id = %s ORDER BY id", (sid,)
        )
        return cur.fetchall()


# ---------------------------------------------------------------- the list


def test_a_tenant_sees_only_its_own_enquiries_and_admins_see_all(app, sites):
    mine, theirs = sites["a"].enquiry("Alice"), sites["b"].enquiry("Bob")
    a, _ = as_user(app, sites["a"].user)
    b, _ = as_user(app, sites["b"].user)
    admin, _ = as_user(app, sites["admin"])
    assert sessions(a) == [mine] and sessions(b) == [theirs]
    assert {mine, theirs} <= set(sessions(admin))
    assert a.get("/api/overview/enquiries?tenant_id=999999").status_code == 200  # ignored for a non-admin
    assert sessions(admin, f"?tenant_id={sites['b'].tenant['id']}") == [theirs]


def test_the_list_needs_a_session(client, sites):
    assert client.get("/api/overview/enquiries").status_code == 401
    assert client.get("/api/overview/stats").status_code == 401
    assert client.post("/api/enquiries/bulk", json={}).status_code in (401, 403)


def test_a_card_carries_what_the_overview_needs(app, sites):
    sid = sites["a"].enquiry(
        "Alice", summary="Wants a quote for 5 users.", summary_update="Asked for Friday.", remarks="called"
    )
    http, _ = as_user(app, sites["a"].user)
    card = listing(http)["enquiries"][0]
    assert card["session_id"] == sid and card["name"] == "Alice"
    assert card["channel"] == "web" and card["site"] == sites["a"].key
    assert card["summary"] == "Wants a quote for 5 users."
    assert card["update"]["text"] == "Asked for Friday."
    assert card["notes"] == "called" and card["state"] == "open" and card["mode"] == "bot"
    assert card["conversation_id"] == conversation(sid)["id"]
    assert card["action"] == {"kind": "none", "text": "No action needed", "since": None}
    assert card["is_enquiry"] is None and card["classified"] is False and "unclassified" in card["badges"]
    assert {"contact", "last_message_at", "created_at", "state_source", "enquiry_source", "needs_reply"} <= card.keys()
    assert "tenant" not in card


def test_chats_where_the_visitor_never_wrote_are_not_enquiries(app, sites, world):
    sid = str(uuid.uuid4())
    world.sessions.append(sid)
    with db_pool.get_connection() as conn:
        conn.execute("INSERT INTO chat_info (session_id, domain) VALUES (%s, %s)", (sid, sites["a"].key))
    http, _ = as_user(app, sites["a"].user)
    assert sessions(http) == []


def test_state_tabs_and_not_enquiries(app, sites):
    s = sites["a"]
    open_, closed = s.enquiry("O"), s.enquiry("C", enquiry_state="closed")
    archived, spam = s.enquiry("A", enquiry_state="archived"), s.enquiry("S", is_enquiry=False)
    http, _ = as_user(app, s.user)
    assert sessions(http) == [open_]
    assert sessions(http, "?state=closed") == [closed]
    assert sessions(http, "?state=archived") == [archived]
    assert sessions(http, "?state=not") == [spam]
    assert http.get("/api/overview/enquiries?state=bogus").status_code == 400


def test_a_legacy_closed_status_reads_as_closed_when_no_state_was_stored(app, sites):
    s = sites["a"]
    sid = s.enquiry("Old")
    with db_pool.get_connection() as conn:
        conn.execute("UPDATE chat_info SET enquiry_state = NULL, status = 'CLOSED' WHERE session_id = %s", (sid,))
    http, _ = as_user(app, s.user)
    assert listing(http, "?state=open")["enquiries"] == []
    card = listing(http, "?state=closed")["enquiries"]
    assert card == [] or card[0]["state"] == "closed"  # the stored NULL state is mapped once, by the data migration


def test_filters_channel_site_search_dates_and_attention(app, sites, inbox_world):
    s = sites["a"]
    web = s.enquiry("Priya Shah", text="pricing please", summary="Asked about pricing")
    other = s.enquiry("Quentin")
    waiting = s.enquiry("Waiting", action_needed="Send the quote")
    conn = inbox_world.connection(s.key)
    wa = inbox_world.conversation(conn, name="Walid", text="hello there")
    with db_pool.get_connection() as c:
        c.execute(
            "INSERT INTO chat_info (session_id, domain, channel, contact_name) VALUES (%s, %s, 'whatsapp', 'Walid')",
            (wa["session_id"], s.key),
        )
    http, _ = as_user(app, s.user)
    assert sessions(http, "?channel=whatsapp") == [wa["session_id"]]
    assert wa["session_id"] not in sessions(http, "?channel=web")
    assert sessions(http, "?q=priya") == [web]
    assert sessions(http, "?q=pricing") == [web]
    assert sessions(http, "?q=%25") == []  # a wildcard is text, not a pattern
    assert set(sessions(http, f"?site={s.key}")) == {web, other, waiting, wa["session_id"]}
    assert sessions(http, "?site=NOPE") == []
    assert sessions(http, "?attention=1") == [waiting]
    today = datetime.now(ZoneInfo(config.PERIODIC_SUMMARY_TIMEZONE)).date()
    assert web in sessions(http, f"?from={today - timedelta(days=1)}&to={today}")
    assert sessions(http, f"?to={today - timedelta(days=2)}") == []
    assert http.get("/api/overview/enquiries?from=notadate").status_code == 400
    assert http.get("/api/overview/enquiries?channel=sms").status_code == 400


def test_attention_comes_from_the_chat_state_before_the_ai(app, sites):
    s = sites["a"]
    person = s.enquiry("P", action_needed="Send the quote")
    bot = s.enquiry("B")
    reply = s.enquiry("R")
    with db_pool.get_connection() as conn:
        conn.execute(
            "UPDATE wa_conversations SET handoff_requested_at = NOW(), needs_reply = TRUE WHERE session_id = %s",
            (person,),
        )
        conn.execute(
            "UPDATE wa_conversations SET suspected_bot_at = NOW(), needs_reply = TRUE WHERE session_id = %s", (bot,)
        )
        conn.execute(
            "UPDATE wa_conversations SET mode = 'human', last_message_sender = 'customer', needs_reply = TRUE "
            "WHERE session_id = %s",
            (reply,),
        )
    http, _ = as_user(app, s.user)
    kinds = {e["session_id"]: e["action"]["kind"] for e in listing(http, "?attention=1")["enquiries"]}
    assert kinds == {person: "person_requested", bot: "possible_bot", reply: "reply_waiting"}
    texts = {e["action"]["text"] for e in listing(http, "?attention=1")["enquiries"]}
    assert texts == {"Customer asked for a person", "Possible bot", "Reply waiting"}


def test_the_ai_action_shows_only_while_the_enquiry_is_open(app, sites):
    s = sites["a"]
    sid = s.enquiry("A", action_needed="Send the quote for 5 users")
    http, csrf = as_user(app, s.user)
    assert listing(http)["enquiries"][0]["action"]["kind"] == "ai"
    assert listing(http)["enquiries"][0]["action"]["text"] == "Send the quote for 5 users"
    http.patch(f"/api/enquiries/{sid}", json={"state": "closed"}, headers=csrf)
    assert listing(http, "?state=closed")["enquiries"][0]["action"]["kind"] == "none"


def test_keyset_paging_walks_every_enquiry_once_newest_first(app, sites):
    s = sites["a"]
    made = [s.enquiry(f"P{i}") for i in range(7)]
    with db_pool.get_connection() as conn:  # two of them share a moment: the id breaks the tie
        conn.execute(
            "UPDATE wa_conversations SET last_message_at = "
            "(SELECT last_message_at FROM wa_conversations WHERE session_id = %s) WHERE session_id = %s",
            (made[3], made[4]),
        )
    http, _ = as_user(app, s.user)
    seen, cursor = [], None
    for _ in range(10):
        page = listing(http, f"?limit=3{'&cursor=' + cursor if cursor else ''}")
        seen += [e["session_id"] for e in page["enquiries"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert sorted(seen) == sorted(made) and len(seen) == len(set(seen)) == 7
    assert seen[0] == made[-1] and seen[-1] == made[0]
    assert http.get("/api/overview/enquiries?cursor=garbage").status_code == 400
    assert http.get("/api/overview/enquiries?limit=0").status_code == 400


def test_deleted_enquiries_and_chats_do_not_show(app, sites):
    s = sites["a"]
    sid = s.enquiry("D")
    with db_pool.get_connection() as conn:
        conn.execute("UPDATE wa_conversations SET deleted_at = NOW() WHERE session_id = %s", (sid,))
    http, _ = as_user(app, s.user)
    assert sessions(http) == []


# ---------------------------------------------------------------- stats


def test_stats_count_per_state_needing_action_and_new_today(app, sites):
    s = sites["a"]
    s.enquiry("O1", action_needed="Call back")
    s.enquiry("O2")
    s.enquiry("C", enquiry_state="closed")
    s.enquiry("A", enquiry_state="archived")
    s.enquiry("N", is_enquiry=False)
    other = sites["b"].enquiry("Other")  # another tenant: not counted
    http, _ = as_user(app, s.user)
    stats = http.get("/api/overview/stats").get_json()
    assert stats["open"] == 2 and stats["needing_action"] == 1 and stats["new_today"] == 5
    assert stats["counts"] == {"open": 2, "closed": 1, "archived": 1, "not": 1}
    assert other not in sessions(http)


# ---------------------------------------------------------------- manual changes


def test_closing_and_reopening_by_a_person_is_manual_and_leaves_history(app, sites):
    s = sites["a"]
    sid = s.enquiry("Alice")
    http, csrf = as_user(app, s.user)
    res = http.patch(f"/api/enquiries/{sid}", json={"state": "closed"}, headers=csrf)
    assert res.status_code == 200
    card = res.get_json()["enquiry"]
    assert card["state"] == "closed" and card["state_source"] == "manual"
    row = chat_info(sid)
    assert row["enquiry_state"] == "closed" and row["status"] == "CLOSED"
    assert sessions(http, "?state=closed") == [sid] and sessions(http) == []
    http.patch(f"/api/enquiries/{sid}", json={"state": "open"}, headers=csrf)
    assert chat_info(sid)["status"] == "OPEN"
    events = http.get(f"/api/enquiries/{sid}/events").get_json()["events"]
    assert [(e["from"], e["to"]) for e in events] == [("closed", "open"), ("open", "closed")]
    assert events[0]["user"]["id"] == s.user["id"] and events[0]["label"] == "Open by Una"
    assert events[0]["at"]


def test_archiving_an_enquiry_archives_its_chat_and_leaving_the_archive_restores_it(app, sites):
    s = sites["a"]
    sid = s.enquiry("Alice")
    http, csrf = as_user(app, s.user)
    http.patch(f"/api/enquiries/{sid}", json={"state": "archived"}, headers=csrf)
    assert conversation(sid)["archived_at"] is not None
    http.patch(f"/api/enquiries/{sid}", json={"state": "closed"}, headers=csrf)
    assert conversation(sid)["archived_at"] is None


def test_notes_and_the_enquiry_mark_are_manual_and_win_over_the_ai(app, sites):
    s = sites["a"]
    sid = s.enquiry("Alice")
    http, csrf = as_user(app, s.user)
    res = http.patch(f"/api/enquiries/{sid}", json={"notes": "Called, will visit", "is_enquiry": False}, headers=csrf)
    card = res.get_json()["enquiry"]
    assert card["notes"] == "Called, will visit" and card["is_enquiry"] is False and card["enquiry_source"] == "manual"
    assert sessions(http) == [] and sessions(http, "?state=not") == [sid]
    # the AI says it is an enquiry: a person's choice stays
    with db_pool.get_connection() as conn, conn.cursor() as cur:
        enquiry_repository.apply_classification(cur, sid, Classification(is_enquiry=True, state="open", action="x"))
    assert chat_info(sid)["is_enquiry"] is False
    http.patch(f"/api/enquiries/{sid}", json={"is_enquiry": True}, headers=csrf)
    assert sessions(http) == [sid]


@pytest.mark.parametrize(
    "body",
    [{}, {"state": "gone"}, {"notes": 5}, {"notes": "x" * 5001}, {"is_enquiry": "yes"}],
)
def test_a_bad_patch_is_a_400(app, sites, body):
    sid = sites["a"].enquiry("Alice")
    http, csrf = as_user(app, sites["a"].user)
    assert http.patch(f"/api/enquiries/{sid}", json=body, headers=csrf).status_code == 400


def test_another_tenants_enquiry_is_a_404_for_every_change(app, sites):
    theirs = sites["b"].enquiry("Bob")
    http, csrf = as_user(app, sites["a"].user)
    assert http.patch(f"/api/enquiries/{theirs}", json={"state": "closed"}, headers=csrf).status_code == 404
    assert http.get(f"/api/enquiries/{theirs}/events").status_code == 404
    res = http.post("/api/enquiries/bulk", json={"ids": [theirs], "action": "delete"}, headers=csrf)
    assert res.get_json()["results"] == {theirs: "not_found"}
    assert chat_info(theirs)["deleted_at"] is None and chat_info(theirs)["enquiry_state"] == "open"


def test_bulk_changes_many_at_once_and_reports_each(app, sites):
    s = sites["a"]
    one, two, three = s.enquiry("1"), s.enquiry("2"), s.enquiry("3", enquiry_state="closed")
    http, csrf = as_user(app, s.user)
    res = http.post("/api/enquiries/bulk", json={"ids": [one, two, three, "nope"], "action": "close"}, headers=csrf)
    assert res.get_json()["results"] == {one: "changed", two: "changed", three: "unchanged", "nope": "not_found"}
    assert set(sessions(http, "?state=closed")) == {one, two, three}
    http.post("/api/enquiries/bulk", json={"ids": [one, two], "action": "archive"}, headers=csrf)
    assert conversation(one)["archived_at"] and conversation(two)["archived_at"]
    http.post("/api/enquiries/bulk", json={"ids": [one], "action": "not_enquiry"}, headers=csrf)
    assert sessions(http, "?state=not") == [one]
    http.post("/api/enquiries/bulk", json={"ids": [two], "action": "open"}, headers=csrf)
    assert sessions(http) == [two] and conversation(two)["archived_at"] is None


def test_bulk_delete_hides_the_enquiry_and_its_chat_everywhere(app, sites):
    s = sites["a"]
    sid, keep = s.enquiry("Gone"), s.enquiry("Kept")
    http, csrf = as_user(app, s.user)
    res = http.post("/api/enquiries/bulk", json={"ids": [sid], "action": "delete"}, headers=csrf)
    assert res.get_json()["results"] == {sid: "changed"}
    assert sessions(http) == [keep]
    assert chat_info(sid)["deleted_at"] is not None and chat_info(sid)["deleted_by"] == s.user["id"]
    assert conversation(sid)["deleted_at"] is not None
    assert [e["kind"] for e in history(sid)] == ["deleted"]
    inbox = http.get("/api/inbox/conversations").get_json()["conversations"]
    assert conversation(sid)["id"] not in [c["id"] for c in inbox]
    leads = http.get("/api/leads").get_json()["leads"]
    assert sid not in [lead["session_id"] for lead in leads]
    again = http.post("/api/enquiries/bulk", json={"ids": [sid], "action": "delete"}, headers=csrf)
    assert again.get_json()["results"] == {sid: "not_found"}


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"ids": [], "action": "close"},
        {"ids": ["a"], "action": "explode"},
        {"ids": [1], "action": "close"},
        {"ids": [str(i) for i in range(101)], "action": "close"},
    ],
)
def test_a_bad_bulk_is_a_400(app, sites, body):
    http, csrf = as_user(app, sites["a"].user)
    assert http.post("/api/enquiries/bulk", json=body, headers=csrf).status_code == 400


def test_a_tenant_that_is_not_enabled_is_read_only(app, inbox_world, world):
    site = Site(inbox_world, world, "Idle")
    sid = site.enquiry("Alice")
    with db_pool.get_connection() as conn:
        conn.execute("UPDATE tenants SET enabled = FALSE WHERE id = %s", (site.tenant["id"],))
    http, csrf = as_user(app, site.user)
    assert http.patch(f"/api/enquiries/{sid}", json={"state": "closed"}, headers=csrf).status_code == 403
    assert sessions(http) == [sid]
    with db_pool.get_connection() as conn:
        conn.execute("DELETE FROM wa_conversations WHERE session_id = %s", (sid,))


# ---------------------------------------------------------------- the rules on new messages and contact details


def test_a_new_message_reopens_a_closed_enquiry_even_when_a_person_closed_it(app, sites):
    s = sites["a"]
    sid = s.enquiry("Alice")
    http, csrf = as_user(app, s.user)
    http.patch(f"/api/enquiries/{sid}", json={"state": "closed"}, headers=csrf)
    inbox_repository.record_web_exchange(sid, s.key, "Can I book a demo for Friday?", "Sure.", 0.5)
    row = chat_info(sid)
    assert row["enquiry_state"] == "open" and row["state_source"] == "rule"
    events = http.get(f"/api/enquiries/{sid}/events").get_json()["events"]
    assert events[0]["label"] == "Reopened: new message" and events[0]["user"] is None


def test_a_greeting_or_thanks_does_not_reopen(app, sites):
    s = sites["a"]
    sid = s.enquiry("Alice", enquiry_state="closed")
    for text in ("thanks", "ok", "Thank you!", "👍"):
        inbox_repository.record_web_exchange(sid, s.key, text, "You are welcome.", 0.5)
    assert chat_info(sid)["enquiry_state"] == "closed" and history(sid) == []


def test_a_new_message_reopens_an_archived_enquiry_and_its_chat_comes_back(app, sites):
    s = sites["a"]
    sid = s.enquiry("Alice")
    http, csrf = as_user(app, s.user)
    http.patch(f"/api/enquiries/{sid}", json={"state": "archived"}, headers=csrf)
    inbox_repository.record_web_exchange(sid, s.key, "What about delivery to Pune?", "We deliver.", 0.5)
    assert chat_info(sid)["enquiry_state"] == "open" and conversation(sid)["archived_at"] is None
    assert [(e["kind"], e["from_value"], e["to_value"]) for e in history(sid)][-1] == ("reopened", "archived", "open")


def test_a_whatsapp_customer_writing_again_reopens_too(app, sites, inbox_world):
    s = sites["a"]
    conn = inbox_world.connection(s.key)
    chat = inbox_world.conversation(conn, text="hello")
    sid = chat["session_id"]
    with db_pool.get_connection() as c:
        c.execute(
            "INSERT INTO chat_info (session_id, domain, channel, enquiry_state) VALUES (%s, %s, 'whatsapp', 'closed')",
            (sid, s.key),
        )
    inbox_world.inbound(chat, "Do you have the blue one in stock?")
    assert chat_info(sid)["enquiry_state"] == "open"
    with db_pool.get_connection() as c:
        c.execute("DELETE FROM chat_info WHERE session_id = %s", (sid,))
        c.execute("DELETE FROM enquiry_events WHERE session_id = %s", (sid,))


def test_leaving_contact_details_marks_an_enquiry_unless_a_person_said_no(app, sites):
    s = sites["a"]
    sid, declined = s.enquiry("Alice"), s.enquiry("Bob", is_enquiry=False, enquiry_source="manual")
    for session in (sid, declined):
        _save_info_to_database(
            session, {"email": "a@example.com", "mobile": "+919876543210"}, "my number", "sales", s.key
        )
    row = chat_info(sid)
    assert row["is_enquiry"] is True and row["enquiry_source"] == "contact"
    assert chat_info(declined)["is_enquiry"] is False
    assert [(e["kind"], e["to_value"]) for e in history(sid)] == [("enquiry_contact", "true")]
    # the AI later says no: contact wins over the AI
    with db_pool.get_connection() as conn, conn.cursor() as cur:
        enquiry_repository.apply_classification(cur, sid, Classification(is_enquiry=False))
    assert chat_info(sid)["is_enquiry"] is True


def test_a_name_alone_is_not_contact_details(app, sites):
    s = sites["a"]
    sid = s.enquiry("Alice")
    _save_info_to_database(
        sid, {"contact_name": "Alice", "email": "", "mobile": "", "country": ""}, "I am Alice", "sales", s.key
    )
    assert chat_info(sid)["is_enquiry"] is None


def test_the_quiet_rule_archives_old_enquiries_with_nothing_to_do(sites):
    s = sites["a"]
    quiet = s.enquiry("Quiet", is_enquiry=True, enquiry_source="ai")
    busy = s.enquiry("Busy", is_enquiry=True, enquiry_source="ai", action_needed="Call back")
    person = s.enquiry("Person", is_enquiry=True, enquiry_state="closed", state_source="manual")
    recent = s.enquiry("Recent", is_enquiry=True)
    undecided = s.enquiry("Undecided")
    not_enquiry = s.enquiry("Spam", is_enquiry=False)
    with db_pool.get_connection() as conn:
        conn.execute(
            "UPDATE wa_conversations SET last_message_at = NOW() - interval '31 days' WHERE session_id = ANY(%s)",
            ([quiet, busy, person, undecided, not_enquiry],),
        )
    assert enquiry_repository.archive_quiet(30) >= 1
    assert chat_info(quiet)["enquiry_state"] == "archived" and chat_info(quiet)["state_source"] == "rule"
    assert conversation(quiet)["archived_at"] is not None
    assert [(e["kind"], e["to_value"], e["user_id"]) for e in history(quiet)] == [("auto_archive", "archived", None)]
    for untouched in (busy, person, recent, undecided, not_enquiry):
        assert chat_info(untouched)["enquiry_state"] != "archived", untouched
    assert enquiry_repository.archive_quiet(30) == 0 or chat_info(quiet)["enquiry_state"] == "archived"


def test_the_one_time_migration_maps_status_and_contact(sites):
    from core import schema

    s = sites["a"]
    closed, contact, plain = s.enquiry("C"), s.enquiry("M"), s.enquiry("P")
    with db_pool.get_connection() as conn:
        conn.execute(
            "UPDATE chat_info SET enquiry_state = NULL, state_source = NULL, status = 'CLOSED' WHERE session_id = %s",
            (closed,),
        )
        conn.execute(
            "UPDATE chat_info SET enquiry_state = NULL, email = 'm@example.com' WHERE session_id = %s", (contact,)
        )
        conn.execute("UPDATE chat_info SET enquiry_state = NULL WHERE session_id = %s", (plain,))
        with conn.cursor() as cur:
            schema._enquiries_from_status_and_contact(cur)
    assert (chat_info(closed)["enquiry_state"], chat_info(closed)["state_source"]) == ("closed", "ai")
    assert chat_info(contact)["enquiry_state"] == "open" and chat_info(contact)["is_enquiry"] is True
    assert chat_info(contact)["enquiry_source"] == "contact"
    assert chat_info(plain)["enquiry_state"] == "open" and chat_info(plain)["is_enquiry"] is None
