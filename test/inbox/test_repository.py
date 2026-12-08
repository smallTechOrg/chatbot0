"""
inbox/repository.py against the real local Postgres: recording, the bot gate, takeover, delivery statuses, paging,
incremental reads, search and tenant isolation. Nothing here talks to Graph, Slack or an LLM.
"""

import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from core import db_pool
from inbox import repository as repo
from inbox.repository import Filters
from whatsapp.service import session_id_for


def wamid() -> str:
    return f"wamid.{uuid.uuid4().hex}"


def messages_of(conversation_id: int) -> list[dict]:
    """The whole thread, oldest first."""
    return list(reversed(repo.thread(conversation_id, None, 1000)))


@pytest.fixture
def site(inbox_world):
    """A tenant, its site key and one WhatsApp connection."""
    tenant = inbox_world.tenant("site")
    return {"tenant": tenant, "connection": inbox_world.connection(tenant["key"]), "key": tenant["key"]}


@pytest.fixture
def staff(inbox_world, site):
    """Two people of the tenant."""
    return (
        inbox_world.user(site["tenant"]["id"], display_name="Asha K"),
        inbox_world.user(site["tenant"]["id"], display_name="Ravi S"),
    )


# ---------------------------------------------------------------- recording


def test_record_inbound_creates_conversation_and_message(inbox_world, site):
    connection = site["connection"]
    inbound = repo.record_inbound(connection, "919876543210", "Asha K", wamid(), "text", "Hi, what do you do?")
    inbox_world.conversation_ids.append(inbound.conversation_id)

    assert inbound.created is True
    assert inbound.mode == "bot" and inbound.mode_version == 0
    assert inbound.handoff_requested_at is None
    assert inbound.tenant_id == site["tenant"]["id"] and inbound.domain_key == site["key"]
    assert inbound.session_id == session_id_for(connection["phone_number_id"], "919876543210")

    conv = repo.get_conversation(inbound.conversation_id)
    assert conv["contact_name"] == "Asha K" and conv["wa_id"] == "919876543210"
    assert conv["last_message_preview"] == "Hi, what do you do?" and conv["last_message_sender"] == "customer"
    assert conv["last_inbound_at"] is not None and conv["live_since"] is not None
    assert conv["needs_reply"] is False
    assert conv["tenant_name"] and conv["display_number"] == connection["display_number"]
    (message,) = messages_of(conv["id"])
    assert (message["direction"], message["sender"], message["status"], message["body"]) == (
        "in",
        "customer",
        "received",
        "Hi, what do you do?",
    )
    assert message["id"] == inbound.message_id


def test_second_message_reuses_conversation_and_keeps_name(inbox_world, site):
    first = inbox_world.conversation(site["connection"], name="Asha K")
    second = inbox_world.inbound(first, "second")
    assert second.conversation_id == first["id"] and second.created
    again = repo.get_conversation(first["id"])
    assert again["contact_name"] == "Asha K"  # a message without a profile name does not erase it
    assert again["last_message_preview"] == "second"
    assert len(messages_of(first["id"])) == 2


def test_redelivered_message_is_recorded_once(inbox_world, site):
    connection = site["connection"]
    same = wamid()
    one = repo.record_inbound(connection, "911111111111", None, same, "text", "hi")
    inbox_world.conversation_ids.append(one.conversation_id)
    before = repo.get_conversation(one.conversation_id)
    two = repo.record_inbound(connection, "911111111111", None, same, "text", "hi")
    assert one.created and not two.created and two.message_id == one.message_id
    assert len(messages_of(one.conversation_id)) == 1
    assert repo.get_conversation(one.conversation_id)["updated_at"] == before["updated_at"]


def test_unknown_domain_key_gives_no_tenant(inbox_world):
    connection = inbox_world.connection(f"NOBODY_{uuid.uuid4().hex[:6]}".upper())
    inbound = repo.record_inbound(connection, "912222222222", None, wamid(), "text", "hi")
    inbox_world.conversation_ids.append(inbound.conversation_id)
    assert inbound.tenant_id is None


def test_preview_is_clipped_and_media_gets_a_label(inbox_world, site):
    long_text = "x" * 300
    conv = inbox_world.conversation(site["connection"], text=long_text)
    assert conv["last_message_preview"] == "x" * 120
    inbox_world.inbound(conv, None, kind="image")
    assert repo.get_conversation(conv["id"])["last_message_preview"] == "[Photo]"
    inbox_world.inbound(conv, "the invoice", kind="document")
    assert repo.get_conversation(conv["id"])["last_message_preview"] == "[Document] the invoice"


def test_recent_context_is_the_messages_before_oldest_first(inbox_world, site):
    conv = inbox_world.conversation(site["connection"], text="one")
    inbox_world.send_bot(conv, "two")
    inbox_world.inbound(conv, "three")
    inbox_world.send_bot(conv, "four")
    last = inbox_world.inbound(conv, "five")
    context = repo.recent_context(conv["id"], last.message_id, 3)
    assert [(m["sender"], m["body"]) for m in context] == [("bot", "two"), ("customer", "three"), ("bot", "four")]
    assert repo.recent_context(conv["id"], 0, 4) == []


# ---------------------------------------------------------------- needs_reply


def test_needs_reply_rule(inbox_world, site, staff):
    asha, _ = staff
    conv = inbox_world.conversation(site["connection"], text="hi")
    assert conv["needs_reply"] is False  # bot mode, no handoff request
    assert repo.set_mode(conv["id"], "human", asha, "button")
    assert repo.get_conversation(conv["id"])["needs_reply"] is True  # human mode, the customer spoke last
    inbox_world.inbound(conv, "anyone?")
    assert repo.get_conversation(conv["id"])["needs_reply"] is True
    message_id, _ = repo.claim_human_message(conv["id"], asha, "text", "Hello!")
    assert repo.get_conversation(conv["id"])["needs_reply"] is False  # a person answered
    inbox_world.inbound(conv, "thanks")
    assert repo.get_conversation(conv["id"])["needs_reply"] is True
    assert repo.set_mode(conv["id"], "bot", asha, "button")
    assert repo.get_conversation(conv["id"])["needs_reply"] is False  # back to the bot
    assert message_id


def test_handoff_request_sets_needs_reply_until_a_person_acts(inbox_world, site, staff):
    asha, _ = staff
    conv = inbox_world.conversation(site["connection"], text="can I talk to someone?")
    assert repo.flag_handoff(conv["id"]) is True
    assert repo.flag_handoff(conv["id"]) is False  # already flagged
    flagged = repo.get_conversation(conv["id"])
    assert flagged["handoff_requested_at"] is not None and flagged["needs_reply"] is True
    inbox_world.send_bot(conv, "Someone will reply soon")
    still = repo.get_conversation(conv["id"])
    assert still["needs_reply"] is True and still["handoff_requested_at"] is not None  # the bot's reply keeps it
    events = [m for m in messages_of(conv["id"]) if m["direction"] == "event"]
    assert [(e["event"], e["body"]) for e in events] == [("person_requested", "Customer asked for a person")]
    assert repo.set_mode(conv["id"], "human", asha, "button")
    assert repo.get_conversation(conv["id"])["handoff_requested_at"] is None


def test_flag_handoff_is_ignored_when_a_person_has_the_chat(inbox_world, site, staff):
    conv = inbox_world.conversation(site["connection"])
    repo.set_mode(conv["id"], "human", staff[0], "button")
    assert repo.flag_handoff(conv["id"]) is False
    assert repo.get_conversation(conv["id"])["handoff_requested_at"] is None


# ---------------------------------------------------------------- takeover and the bot gate


def test_takeover_is_idempotent_and_hand_back_works(inbox_world, site, staff):
    asha, ravi = staff
    conv = inbox_world.conversation(site["connection"])
    assert repo.set_mode(conv["id"], "human", asha, "button") is True
    assert repo.set_mode(conv["id"], "human", ravi, "typing") is False  # already human: nothing added
    taken = repo.get_conversation(conv["id"])
    assert taken["mode"] == "human" and taken["mode_version"] == 1
    assert taken["mode_changed_by"] == asha["id"] and taken["mode_changed_by_name"] == "Asha K"
    events = [m for m in messages_of(conv["id"]) if m["direction"] == "event"]
    assert [(e["event"], e["body"], e["sender"], e["sender_user_id"]) for e in events] == [
        ("takeover", "Asha K took over", "system", asha["id"])
    ]

    assert repo.set_mode(conv["id"], "bot", ravi, "button") is True
    assert repo.set_mode(conv["id"], "bot", ravi, "button") is False
    back = repo.get_conversation(conv["id"])
    assert back["mode"] == "bot" and back["mode_version"] == 2
    events = [m for m in messages_of(conv["id"]) if m["direction"] == "event"]
    assert [e["event"] for e in events] == ["takeover", "handback"]
    assert events[1]["body"] == "Ravi S handed the chat back to the bot"
    with pytest.raises(ValueError):
        repo.set_mode(conv["id"], "robot", asha, "button")
    with pytest.raises(repo.ConversationNotFound):
        repo.set_mode(-1, "human", asha, "button")


def test_events_do_not_reorder_the_list(inbox_world, site, staff):
    conv = inbox_world.conversation(site["connection"])
    before = repo.get_conversation(conv["id"])["last_message_at"]
    repo.set_mode(conv["id"], "human", staff[0], "button")
    after = repo.get_conversation(conv["id"])
    assert after["last_message_at"] == before and after["last_message_preview"] == "hello"


def test_bot_gate_claims_in_bot_mode_and_updates_the_conversation(inbox_world, site):
    conv = inbox_world.conversation(site["connection"])
    message_id = repo.claim_bot_message(conv["id"], conv["mode_version"], "Hello from the bot")
    assert message_id is not None
    row = repo.get_message(message_id)
    assert (row["direction"], row["sender"], row["status"]) == ("out", "bot", "pending")
    assert row["body"] == "Hello from the bot"
    after = repo.get_conversation(conv["id"])
    assert after["last_message_sender"] == "bot" and after["last_message_preview"] == "Hello from the bot"
    assert repo.claim_bot_message(-1, 0, "x") is None  # unknown chat: nothing to send into


def test_bot_gate_suppresses_after_takeover(inbox_world, site, staff):
    conv = inbox_world.conversation(site["connection"])
    version = conv["mode_version"]
    repo.set_mode(conv["id"], "human", staff[0], "button")  # the takeover commits while the LLM "runs"
    assert repo.claim_bot_message(conv["id"], version, "late reply") is None
    assert [m["body"] for m in messages_of(conv["id"]) if m["sender"] == "bot"] == []


def test_split_reply_stops_after_takeover(inbox_world, site, staff):
    conv = inbox_world.conversation(site["connection"])
    version = conv["mode_version"]
    first = repo.claim_bot_message(conv["id"], version, "part 1")
    repo.set_mode(conv["id"], "human", staff[0], "button")
    assert first is not None
    assert repo.claim_bot_message(conv["id"], version, "part 2") is None
    assert repo.claim_bot_message(conv["id"], version, "part 3") is None
    thread = messages_of(conv["id"])
    assert [m["id"] for m in thread if m["sender"] == "bot"] == [first]
    takeover = next(m for m in thread if m["event"] == "takeover")
    assert first < takeover["id"]  # the claimed part is above the takeover line


def test_takeover_then_hand_back_still_suppresses_the_stale_reply(inbox_world, site, staff):
    conv = inbox_world.conversation(site["connection"])
    stale_version = conv["mode_version"]
    repo.set_mode(conv["id"], "human", staff[0], "button")
    repo.set_mode(conv["id"], "bot", staff[0], "button")
    assert repo.get_conversation(conv["id"])["mode"] == "bot"
    assert repo.claim_bot_message(conv["id"], stale_version, "stale") is None
    fresh = repo.get_conversation(conv["id"])["mode_version"]
    assert repo.claim_bot_message(conv["id"], fresh, "fresh") is not None


def test_gate_waits_for_a_takeover_holding_the_row_lock(inbox_world, site, staff):
    """The takeover's lock is taken first: the bot's claim blocks, then sees human mode and is refused."""
    conv = inbox_world.conversation(site["connection"])
    result: dict = {}
    with db_pool.get_connection() as holder:
        holder.execute("SELECT id FROM wa_conversations WHERE id = %s FOR UPDATE", (conv["id"],))

        def bot():
            result["claim"] = repo.claim_bot_message(conv["id"], conv["mode_version"], "late")

        worker = threading.Thread(target=bot)
        worker.start()
        worker.join(timeout=0.5)
        assert worker.is_alive(), "the claim must wait for the lock"
        holder.execute(
            "UPDATE wa_conversations SET mode = 'human', mode_version = mode_version + 1 WHERE id = %s", (conv["id"],)
        )
    worker.join(timeout=10)
    assert result["claim"] is None


def test_takeover_waits_for_a_claim_holding_the_row_lock(inbox_world, site, staff):
    """A bot part claimed first stays and sits above the takeover line."""
    conv = inbox_world.conversation(site["connection"])
    result: dict = {}
    with db_pool.get_connection() as holder:
        holder.execute("SELECT id FROM wa_conversations WHERE id = %s FOR UPDATE", (conv["id"],))

        def takeover():
            result["changed"] = repo.set_mode(conv["id"], "human", staff[0], "typing")

        worker = threading.Thread(target=takeover)
        worker.start()
        worker.join(timeout=0.5)
        assert worker.is_alive(), "the takeover must wait for the lock"
        holder.execute(
            "INSERT INTO wa_messages (conversation_id, direction, sender, kind, body, status) "
            "VALUES (%s, 'out', 'bot', 'text', 'claimed first', 'pending')",
            (conv["id"],),
        )
    worker.join(timeout=10)
    assert result["changed"] is True
    thread = messages_of(conv["id"])
    bot_id = next(m["id"] for m in thread if m["sender"] == "bot")
    assert bot_id < next(m["id"] for m in thread if m["event"] == "takeover")


def test_bot_and_takeover_racing_never_put_a_bot_message_below_the_takeover(inbox_world, site, staff):
    outcomes = {"claimed": 0, "suppressed": 0}
    for _ in range(12):
        conv = inbox_world.conversation(site["connection"])
        start = threading.Barrier(2)
        claimed: list = []

        def bot(conv=conv, claimed=claimed, start=start):
            start.wait()
            claimed.append(repo.claim_bot_message(conv["id"], conv["mode_version"], "racing"))

        def human(conv=conv, start=start):
            start.wait()
            repo.set_mode(conv["id"], "human", staff[0], "typing")

        workers = [threading.Thread(target=bot), threading.Thread(target=human)]
        for w in workers:
            w.start()
        for w in workers:
            w.join(timeout=20)
        thread = messages_of(conv["id"])
        takeover_id = next(m["id"] for m in thread if m["event"] == "takeover")
        bot_ids = [m["id"] for m in thread if m["sender"] == "bot"]
        assert all(i < takeover_id for i in bot_ids), "a bot message landed after the takeover"
        assert bool(bot_ids) == (claimed[0] is not None)
        outcomes["claimed" if bot_ids else "suppressed"] += 1
    assert sum(outcomes.values()) == 12


def test_human_send_takes_over_first(inbox_world, site, staff):
    asha, ravi = staff
    conv = inbox_world.conversation(site["connection"])
    inbox_world.send_bot(conv, "bot answer")
    flagged = repo.flag_handoff(conv["id"])
    assert flagged
    message_id, took_over = repo.claim_human_message(conv["id"], asha, "text", "Hello, Asha here")
    assert took_over is True
    after = repo.get_conversation(conv["id"])
    assert after["mode"] == "human" and after["mode_version"] == 1 and after["handoff_requested_at"] is None
    assert after["last_message_sender"] == "human" and after["last_message_sender_name"] == "Asha K"
    assert after["needs_reply"] is False
    thread = messages_of(conv["id"])
    takeover = next(m for m in thread if m["event"] == "takeover")
    message = next(m for m in thread if m["id"] == message_id)
    assert takeover["id"] < message["id"]
    assert (message["sender"], message["sender_name"], message["sender_user_id"], message["status"]) == (
        "human",
        "Asha K",
        asha["id"],
        "pending",
    )

    second_id, second_took_over = repo.claim_human_message(conv["id"], ravi, "text", "Ravi here")
    assert second_took_over is False
    assert repo.get_message(second_id)["sender_name"] == "Ravi S"
    assert len([m for m in messages_of(conv["id"]) if m["event"] == "takeover"]) == 1  # no second takeover line
    with pytest.raises(repo.ConversationNotFound):
        repo.claim_human_message(-1, asha, "text", "x")


def test_sender_name_falls_back_to_email(inbox_world, site):
    nameless = inbox_world.user(site["tenant"]["id"], email="plain@inbox-test.invalid", display_name=None)
    conv = inbox_world.conversation(site["connection"])
    message_id, _ = repo.claim_human_message(conv["id"], nameless, "text", "hi")
    assert repo.get_message(message_id)["sender_name"] == "plain@inbox-test.invalid"


def test_mine_lists_chats_a_person_took_over_handed_back_or_sent_in(inbox_world, site, staff):
    asha, ravi = staff
    scope = Filters(domain_key=site["key"])
    took, handed, sent, untouched = (inbox_world.conversation(site["connection"]) for _ in range(4))
    repo.set_mode(took["id"], "human", asha, "button")
    repo.set_mode(handed["id"], "human", ravi, "button")
    repo.set_mode(handed["id"], "bot", asha, "button")
    repo.claim_human_message(sent["id"], asha, "text", "hi")
    mine = repo.list_conversations(None, Filters(view="mine", user_id=asha["id"], domain_key=site["key"]), None, 50)
    assert {c["id"] for c in mine} == {took["id"], handed["id"], sent["id"]}
    both = repo.list_conversations(None, Filters(view="mine", user_id=ravi["id"], domain_key=site["key"]), None, 50)
    assert {c["id"] for c in both} == {handed["id"]}
    assert untouched["id"] in {c["id"] for c in repo.list_conversations(None, scope, None, 50)}
    with pytest.raises(ValueError):
        repo.list_conversations(None, Filters(view="mine"), None, 10)


# ---------------------------------------------------------------- delivery status


def test_status_only_moves_forward(inbox_world, site):
    conv = inbox_world.conversation(site["connection"])
    mid = inbox_world.send_bot(conv, wamid="wamid.fwd")
    assert repo.get_message(mid)["status"] == "accepted"
    assert repo.apply_status("wamid.fwd", "delivered", None, None) is True
    assert repo.apply_status("wamid.fwd", "sent", None, None) is False  # late "sent" after "delivered"
    assert repo.get_message(mid)["status"] == "delivered"
    assert repo.apply_status("wamid.fwd", "delivered", None, None) is False  # same rank
    assert repo.apply_status("wamid.fwd", "read", None, None) is True
    assert repo.apply_status("wamid.fwd", "delivered", None, None) is False
    assert repo.get_message(mid)["status"] == "read"
    assert repo.apply_status("wamid.unknown-id", "read", None, None) is False
    assert repo.apply_status("wamid.fwd", "deleted", None, None) is False  # not a status we keep


def test_failed_after_read_wins_and_flags_the_conversation(inbox_world, site):
    conv = inbox_world.conversation(site["connection"])
    mid = inbox_world.send_bot(conv, wamid="wamid.fail")
    repo.apply_status("wamid.fail", "read", None, None)
    assert repo.get_conversation(conv["id"])["last_outbound_failed"] is False
    assert repo.apply_status("wamid.fail", "failed", "Re-engagement message " + "x" * 600, 131047) is True
    row = repo.get_message(mid)
    assert row["status"] == "failed" and row["error_code"] == 131047 and len(row["error"]) == 500
    assert repo.get_conversation(conv["id"])["last_outbound_failed"] is True
    assert repo.apply_status("wamid.fail", "delivered", None, None) is False  # failure is final
    assert repo.get_message(mid)["status"] == "failed"


def test_a_status_for_an_older_message_does_not_flag_the_conversation(inbox_world, site):
    conv = inbox_world.conversation(site["connection"])
    inbox_world.send_bot(conv, "first", wamid="wamid.old")
    inbox_world.send_bot(conv, "second", wamid="wamid.new")
    repo.apply_status("wamid.old", "failed", "boom", 131000)
    assert repo.get_conversation(conv["id"])["last_outbound_failed"] is False
    repo.apply_status("wamid.new", "failed", "boom", 131000)
    assert repo.get_conversation(conv["id"])["last_outbound_failed"] is True
    inbox_world.send_bot(conv, "third")  # a newer message that is not failed clears the red flag
    assert repo.get_conversation(conv["id"])["last_outbound_failed"] is False


def test_imported_history_without_status_takes_any_status(inbox_world, site):
    conv = inbox_world.conversation(site["connection"])
    with db_pool.get_connection() as c:
        row = c.execute(
            "INSERT INTO wa_messages (conversation_id, direction, sender, kind, body, wa_message_id, status) "
            "VALUES (%s, 'out', 'bot', 'text', 'old', 'wamid.legacy', NULL) RETURNING id",
            (conv["id"],),
        ).fetchone()
    assert repo.apply_status("wamid.legacy", "sent", None, None) is True
    assert repo.get_message(row[0])["status"] == "sent"


def test_status_never_touches_a_customer_message(inbox_world, site):
    conv = inbox_world.conversation(site["connection"])
    with db_pool.get_connection() as c:
        c.execute("UPDATE wa_messages SET wa_message_id = 'wamid.inbound' WHERE conversation_id = %s", (conv["id"],))
    assert repo.apply_status("wamid.inbound", "read", None, None) is False


def test_mark_sent_failure_stores_meta_error(inbox_world, site, staff):
    conv = inbox_world.conversation(site["connection"])
    mid, _ = repo.claim_human_message(conv["id"], staff[0], "text", "hi")
    repo.mark_sent(mid, False, None, "Message failed to send because more than 24 hours have passed", 131047)
    row = repo.get_message(mid)
    assert row["status"] == "failed" and row["error_code"] == 131047 and "24 hours" in row["error"]
    assert repo.get_conversation(conv["id"])["last_outbound_failed"] is True


def test_mark_sent_does_not_undo_a_status_that_arrived_first(inbox_world, site, staff):
    conv = inbox_world.conversation(site["connection"])
    mid, _ = repo.claim_human_message(conv["id"], staff[0], "text", "hi")
    with db_pool.get_connection() as c:
        c.execute("UPDATE wa_messages SET status = 'delivered' WHERE id = %s", (mid,))
    repo.mark_sent(mid, True, "wamid.late", None, None)
    row = repo.get_message(mid)
    assert row["status"] == "delivered" and row["wa_message_id"] == "wamid.late"


# ---------------------------------------------------------------- paging


def test_paging_120_chats_in_pages_of_50(inbox_world, site):
    ids = inbox_world.bulk_conversations(site["connection"], 120)
    scope = Filters(domain_key=site["key"])
    pages, after = [], None
    while True:
        page = repo.list_conversations(site["tenant"]["id"], scope, after, 50)
        pages.append(page)
        if len(page) < 50:
            break
        after = (page[-1]["last_message_at"], page[-1]["id"])
    assert [len(p) for p in pages] == [50, 50, 20]
    seen = [c["id"] for p in pages for c in p]
    assert len(seen) == len(set(seen)) == 120 and set(seen) == set(ids)
    keys = [(c["last_message_at"], c["id"]) for p in pages for c in p]
    assert keys == sorted(keys, reverse=True)
    assert repo.list_conversations(site["tenant"]["id"], scope, after, 50)[-1]["id"] == seen[-1]


def test_a_new_message_moves_the_chat_first(inbox_world, site):
    ids = inbox_world.bulk_conversations(site["connection"], 5)
    scope = Filters(domain_key=site["key"])
    assert repo.list_conversations(None, scope, None, 10)[0]["id"] == ids[-1]
    oldest = repo.get_conversation(ids[0])
    inbox_world.inbound(oldest, "bump")
    first = repo.list_conversations(None, scope, None, 10)[0]
    assert first["id"] == ids[0] and first["last_message_preview"] == "bump"


def test_needs_reply_view_and_filters(inbox_world, site, staff):
    other_conn = inbox_world.connection(site["key"], display_number="+91 88888 00000")
    a = inbox_world.conversation(site["connection"])
    b = inbox_world.conversation(other_conn)
    repo.set_mode(a["id"], "human", staff[0], "button")  # customer spoke last -> needs a reply
    scope = {"domain_key": site["key"]}
    waiting = repo.list_conversations(None, Filters(view="needs_reply", **scope), None, 50)
    assert [c["id"] for c in waiting] == [a["id"]]
    by_number = repo.list_conversations(None, Filters(connection_id=other_conn["id"]), None, 50)
    assert [c["id"] for c in by_number] == [b["id"]]
    assert by_number[0]["display_number"] == "+91 88888 00000"
    assert repo.list_conversations(None, Filters(domain_key="NO_SUCH_KEY"), None, 50) == []


# ---------------------------------------------------------------- tenant isolation


def test_tenant_a_never_sees_tenant_b(inbox_world):
    a = inbox_world.tenant("a")
    b = inbox_world.tenant("b")
    conv_a = inbox_world.conversation(inbox_world.connection(a["key"]))
    conv_b = inbox_world.conversation(inbox_world.connection(b["key"]))
    assert [c["id"] for c in repo.list_conversations(a["id"], Filters(), None, 50)] == [conv_a["id"]]
    assert [c["id"] for c in repo.list_conversations(b["id"], Filters(), None, 50)] == [conv_b["id"]]
    admin = {c["id"] for c in repo.list_conversations(None, Filters(), None, 500)}
    assert {conv_a["id"], conv_b["id"]} <= admin
    since = repo.db_now() - timedelta(minutes=5)
    assert [c["id"] for c in repo.changed_conversations(a["id"], Filters(), since, 50)] == [conv_a["id"]]
    # the tenant filter, not the site filter, is what keeps B out: asking A for B's site finds nothing
    assert repo.list_conversations(a["id"], Filters(domain_key=b["key"]), None, 50) == []


def test_filter_options_are_scoped_to_the_tenant(inbox_world):
    a = inbox_world.tenant("a")
    b = inbox_world.tenant("b")
    conn_a = inbox_world.connection(a["key"], display_number="+91 11111 11111")
    conn_b = inbox_world.connection(b["key"])
    options = repo.filter_options(a["id"])
    assert [c["id"] for c in options["connections"]] == [conn_a["id"]]
    assert options["connections"][0]["display_number"] == "+91 11111 11111"
    assert options["domain_keys"] == [a["key"]]
    everything = repo.filter_options(None)
    assert {conn_a["id"], conn_b["id"]} <= {c["id"] for c in everything["connections"]}
    assert {a["key"], b["key"]} <= set(everything["domain_keys"])


def test_moving_a_domain_moves_its_chats(inbox_world):
    from tenancy import repository as tenancy_repo

    a = inbox_world.tenant("a")
    b = inbox_world.tenant("b")
    conv = inbox_world.conversation(inbox_world.connection(a["key"]))
    assert conv["tenant_id"] == a["id"]
    before = conv["updated_at"]
    assert tenancy_repo.move_domain(a["key"], b["id"]) >= 1
    moved = repo.get_conversation(conv["id"])
    assert moved["tenant_id"] == b["id"] and moved["updated_at"] > before
    assert repo.list_conversations(a["id"], Filters(), None, 50) == []
    assert [c["id"] for c in repo.list_conversations(b["id"], Filters(), None, 50)] == [conv["id"]]
    # the next message keeps the owner right as well
    inbox_world.inbound(moved, "after the move")
    assert repo.get_conversation(conv["id"])["tenant_id"] == b["id"]


# ---------------------------------------------------------------- search


def test_search_by_name_and_by_number(inbox_world, site):
    asha = inbox_world.conversation(site["connection"], "919876543210", name="Asha K")
    ravi = inbox_world.conversation(site["connection"], "914441112222", name="Ravi")
    nameless = inbox_world.conversation(site["connection"], "915553210999", name=None)

    def find(q):
        found = repo.list_conversations(None, Filters(q=q, domain_key=site["key"]), None, 50)
        return {c["id"] for c in found}

    assert find("asha") == {asha["id"]}  # case-insensitive contains
    assert find("ASH") == {asha["id"]}
    assert find("3210") == {asha["id"], nameless["id"]}  # wa_id contains the digits
    assert find("+91 98765") == {asha["id"]}  # + and spaces are dropped from a number
    assert find("91-4441") == {ravi["id"]}
    assert find("12") == set()  # two digits: a name search, no name has them
    assert find("nobody") == set()
    assert find("   ") == find("")


def test_search_escapes_like_wildcards(inbox_world, site):
    pct = inbox_world.conversation(site["connection"], name="100% Real")
    plain = inbox_world.conversation(site["connection"], name="1000 Real")
    under = inbox_world.conversation(site["connection"], name="a_b")
    other = inbox_world.conversation(site["connection"], name="axb")
    backslash = inbox_world.conversation(site["connection"], name="path\\name")

    def find(q):
        return {c["id"] for c in repo.list_conversations(None, Filters(q=q, domain_key=site["key"]), None, 50)}

    assert find("100%") == {pct["id"]}  # % is not a wildcard, and does not error
    assert find("%") == {pct["id"]}
    assert find("a_b") == {under["id"]}  # _ is not a single-character wildcard
    assert find("_") == {under["id"]}
    assert find("path\\") == {backslash["id"]}
    assert plain["id"] not in find("100%") and other["id"] not in find("a_b")
    assert find("x" * 500) == set()  # a long search is clipped, not an error


# ---------------------------------------------------------------- incremental reads


def test_changes_return_status_updates_and_flag_rows_that_no_longer_match(inbox_world, site, staff):
    asha, _ = staff
    scope = {"domain_key": site["key"]}
    conv = inbox_world.conversation(site["connection"])
    repo.set_mode(conv["id"], "human", asha, "button")
    quiet = inbox_world.conversation(site["connection"])
    needs_reply = Filters(view="needs_reply", **scope)
    assert [c["id"] for c in repo.list_conversations(None, needs_reply, None, 50)] == [conv["id"]]

    cursor = repo.db_now()
    # a row nothing happened to is returned only inside the overlap; push the cursor beyond it
    later = cursor + repo.CHANGES_OVERLAP + timedelta(seconds=1)
    assert repo.changed_conversations(None, Filters(**scope), later, 50) == []

    repo.claim_human_message(conv["id"], asha, "text", "On it")  # answered: needs_reply false now
    changed = repo.changed_conversations(None, needs_reply, cursor, 50)
    row = next(c for c in changed if c["id"] == conv["id"])
    assert row["matches"] is False and row["needs_reply"] is False
    assert quiet["id"] in {c["id"] for c in changed}  # inside the 15 s overlap
    everything = repo.changed_conversations(None, Filters(**scope), cursor, 50)
    assert next(c for c in everything if c["id"] == conv["id"])["matches"] is True


def test_changes_carry_a_status_change_and_matches_follows_search(inbox_world, site):
    scope = {"domain_key": site["key"]}
    conv = inbox_world.conversation(site["connection"], name="Asha K")
    mid = inbox_world.send_bot(conv, wamid="wamid.chg")
    cursor = repo.db_now() + repo.CHANGES_OVERLAP + timedelta(seconds=1)  # beyond the overlap: only new changes
    assert repo.changed_conversations(None, Filters(**scope), cursor, 50) == []
    repo.apply_status("wamid.chg", "delivered", None, None)
    future_cursor = repo.db_now() - timedelta(seconds=1) - repo.CHANGES_OVERLAP + timedelta(milliseconds=500)
    rows = repo.changed_conversations(None, Filters(q="asha", **scope), future_cursor, 50)
    (row,) = [r for r in rows if r["id"] == conv["id"]]
    assert row["matches"] is True
    miss = repo.changed_conversations(None, Filters(q="zzz", **scope), future_cursor, 50)
    assert [r["matches"] for r in miss if r["id"] == conv["id"]] == [False]
    assert mid


def test_changes_respect_the_limit_and_order(inbox_world, site):
    ids = inbox_world.bulk_conversations(site["connection"], 6)
    with db_pool.get_connection() as c:
        for cid in ids:
            c.execute("UPDATE wa_conversations SET updated_at = clock_timestamp() WHERE id = %s", (cid,))
    since = repo.db_now() - timedelta(hours=1)
    rows = repo.changed_conversations(None, Filters(domain_key=site["key"]), since, 4)
    assert [r["id"] for r in rows] == ids[:4]  # oldest change first


def test_thread_pages_back_and_changed_messages_follow_updates(inbox_world, site):
    conv = inbox_world.conversation(site["connection"], text="m0")
    for i in range(1, 8):
        inbox_world.inbound(conv, f"m{i}")
    newest = repo.thread(conv["id"], None, 3)
    assert [m["body"] for m in newest] == ["m7", "m6", "m5"]  # newest first
    older = repo.thread(conv["id"], newest[-1]["id"], 3)
    assert [m["body"] for m in older] == ["m4", "m3", "m2"]
    oldest = repo.thread(conv["id"], older[-1]["id"], 50)
    assert [m["body"] for m in oldest] == ["m1", "m0"]
    assert repo.thread(conv["id"], oldest[-1]["id"], 50) == []

    mid = inbox_world.send_bot(conv, "reply", wamid="wamid.thr")
    cursor = repo.db_now() + repo.CHANGES_OVERLAP + timedelta(seconds=1)
    assert repo.changed_messages(conv["id"], cursor) == []
    repo.apply_status("wamid.thr", "read", None, None)
    changed = repo.changed_messages(conv["id"], repo.db_now() - repo.CHANGES_OVERLAP)
    assert mid in [m["id"] for m in changed] and [m["id"] for m in changed] == sorted(m["id"] for m in changed)
    assert repo.get_message(mid)["status"] == "read"
    assert len(repo.changed_messages(conv["id"], datetime(2000, 1, 1, tzinfo=UTC), limit=3)) == 3


def test_updated_at_uses_the_statement_clock_not_the_transaction_start(inbox_world, site):
    """Two writes in one transaction get different updated_at (NOW() would give the same instant)."""
    conv = inbox_world.conversation(site["connection"])
    sql = "UPDATE wa_conversations SET updated_at = clock_timestamp() WHERE id = %s RETURNING updated_at"
    with db_pool.get_connection() as c:
        first = c.execute(sql, (conv["id"],)).fetchone()[0]
        second = c.execute(sql, (conv["id"],)).fetchone()[0]
        assert second > first


def test_db_now_is_timezone_aware_and_close_to_the_python_clock(inbox_world):
    now = repo.db_now()
    assert now.tzinfo is not None
    assert abs((datetime.now(UTC) - now).total_seconds()) < 5


def test_record_inbound_imports_legacy_history_only_for_a_new_conversation(site, inbox_world):
    """Older bot memory of the session comes in before the first live message; later messages import nothing."""
    import json

    from core.config import table_name

    connection = site["connection"]
    wa_id = "919811100001"
    sid = session_id_for(connection["phone_number_id"], wa_id)
    old = datetime.now(UTC) - timedelta(days=3)
    with db_pool.get_connection() as conn:
        for i, (kind, text) in enumerate([("human", "old question"), ("ai", "old answer"), ("system", "prompt")]):
            message = {"type": kind, "data": {"content": text, "additional_kwargs": {}, "type": kind}}
            conn.execute(
                f'INSERT INTO "{table_name}" (session_id, message, created_at) VALUES (%s::uuid, %s::jsonb, %s)',
                (sid, json.dumps(message), old + timedelta(minutes=i)),
            )
    try:
        first = repo.record_inbound(connection, wa_id, None, wamid(), "text", "new question")
        inbox_world.conversation_ids.append(first.conversation_id)
        assert [(m["body"], m["sender"]) for m in messages_of(first.conversation_id)] == [
            ("old question", "customer"),
            ("old answer", "bot"),
            ("new question", "customer"),
        ]
        conv = repo.get_conversation(first.conversation_id)
        assert conv["last_message_preview"] == "new question" and conv["last_message_sender"] == "customer"
        repo.record_inbound(connection, wa_id, None, wamid(), "text", "second")
        assert len(messages_of(first.conversation_id)) == 4
    finally:
        with db_pool.get_connection() as conn:
            conn.execute(f'DELETE FROM "{table_name}" WHERE session_id = %s::uuid', (sid,))
