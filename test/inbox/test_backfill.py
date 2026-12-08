"""
inbox/backfill.py against the real local Postgres: legacy WhatsApp chats (chat_info) and their bot history
(chat_table) become inbox conversations and messages, once, bounded by the live_since cut-off and the high-water
marks. The legacy rows are inserted directly, as the old code wrote them, and removed afterwards.
"""

import json
import logging
import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from core import db_pool
from core.config import table_name
from inbox import backfill
from whatsapp.service import session_id_for

BASE = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)


def run_backfill() -> None:
    with db_pool.get_connection() as conn:
        backfill.import_legacy_whatsapp(conn)


def history_row(session_id: str, kind: str, content: str, at: datetime, sender: str | None = None) -> int:
    """One chat_table row, shaped like langchain_postgres writes it. Returns its id."""
    kwargs = {"chatbot0_sender": sender} if sender else {}
    message = {"type": kind, "data": {"content": content, "additional_kwargs": kwargs, "type": kind}}
    with db_pool.get_connection() as conn:
        row = conn.execute(
            f'INSERT INTO "{table_name}" (session_id, message, created_at) VALUES (%s::uuid, %s::jsonb, %s) '
            "RETURNING id",
            (session_id, json.dumps(message), at),
        ).fetchone()
    return row[0]


def legacy_chat(session_id: str, mobile: str | None, name: str | None, domain: str) -> int:
    with db_pool.get_connection() as conn:
        row = conn.execute(
            "INSERT INTO chat_info (session_id, request_type, domain, channel, mobile, contact_name, created_at) "
            "VALUES (%s, 'sales', %s, 'whatsapp', %s, %s, %s) RETURNING id",
            (session_id, domain, mobile, name, BASE),
        ).fetchone()
    return row[0]


def conversation_of(session_id: str) -> dict | None:
    with db_pool.get_connection() as conn, conn.cursor(row_factory=_dict_row()) as cur:
        cur.execute("SELECT * FROM wa_conversations WHERE session_id = %s", (session_id,))
        return cur.fetchone()


def _dict_row():
    from psycopg.rows import dict_row

    return dict_row


def thread_of(session_id: str) -> list[dict]:
    with db_pool.get_connection() as conn, conn.cursor(row_factory=_dict_row()) as cur:
        cur.execute(
            "SELECT m.* FROM wa_messages m JOIN wa_conversations c ON c.id = m.conversation_id "
            "WHERE c.session_id = %s ORDER BY m.id",
            (session_id,),
        )
        return cur.fetchall()


def marks() -> tuple[int, int]:
    with db_pool.get_connection() as conn:
        return conn.execute(
            "SELECT last_chat_info_id, last_history_id FROM inbox_backfill_state WHERE id = 1"
        ).fetchone()


@pytest.fixture
def legacy(inbox_world):
    """
    A site with a connection and the legacy data: chats A and B whose mobile matches the connection, chat C whose
    mobile was overwritten by lead capture; 7 history rows (A 3, B 2, C 2). The high-water marks start just before
    these rows, so other data in the shared test database is not imported. Everything is removed afterwards.
    """
    tenant = inbox_world.tenant("legacy")
    connection = inbox_world.connection(tenant["key"])
    pnid = connection["phone_number_id"]
    with db_pool.get_connection() as conn:
        saved = conn.execute(
            "SELECT last_chat_info_id, last_history_id FROM inbox_backfill_state WHERE id = 1"
        ).fetchone()
        top_chat = conn.execute("SELECT COALESCE(max(id), 0) FROM chat_info").fetchone()[0]
        top_history = conn.execute(f'SELECT COALESCE(max(id), 0) FROM "{table_name}"').fetchone()[0]
        conn.execute(
            "UPDATE inbox_backfill_state SET last_chat_info_id = %s, last_history_id = %s WHERE id = 1",
            (top_chat, top_history),
        )

    wa_a, wa_b = "919800000001", "919800000002"
    sessions = {
        "a": session_id_for(pnid, wa_a),
        "b": session_id_for(pnid, wa_b),
        "c": session_id_for(pnid, "919800000003"),
    }
    legacy_chat(sessions["a"], f"+{wa_a}", "Asha K", tenant["key"])
    legacy_chat(sessions["b"], "+91 98000 00002", None, tenant["key"])
    legacy_chat(sessions["c"], "+14155550100", "Overwritten", tenant["key"])
    ids = {
        "a": [
            history_row(sessions["a"], "human", "Hi, what do you sell?", BASE + timedelta(minutes=1)),
            history_row(sessions["a"], "ai", "We build chatbots.", BASE + timedelta(minutes=2)),
            history_row(sessions["a"], "human", "Price?", BASE + timedelta(minutes=3)),
        ],
        "b": [
            history_row(sessions["b"], "human", "yo", BASE + timedelta(minutes=4)),
            history_row(sessions["b"], "ai", "Hey there!", BASE + timedelta(minutes=5)),
        ],
        "c": [
            history_row(sessions["c"], "human", "who is this", BASE + timedelta(minutes=6)),
            history_row(sessions["c"], "ai", "A chatbot.", BASE + timedelta(minutes=7)),
        ],
    }
    world = {"tenant": tenant, "connection": connection, "sessions": sessions, "ids": ids, "wa": (wa_a, wa_b)}
    yield world
    with db_pool.get_connection() as conn:
        everything = list(sessions.values()) + world.get("extra_sessions", [])
        conn.execute("DELETE FROM wa_conversations WHERE session_id = ANY(%s)", (everything,))
        conn.execute("DELETE FROM chat_info WHERE session_id = ANY(%s)", (everything,))
        conn.execute(f'DELETE FROM "{table_name}" WHERE session_id = ANY(%s::uuid[])', (everything,))
        conn.execute("UPDATE inbox_backfill_state SET last_chat_info_id = %s, last_history_id = %s WHERE id = 1", saved)


def test_first_run_creates_matched_conversations_and_imports_their_history_in_order(legacy, caplog):
    sessions, ids = legacy["sessions"], legacy["ids"]
    with caplog.at_level(logging.INFO, logger="inbox.backfill"):
        run_backfill()

    assert conversation_of(sessions["c"]) is None  # the overwritten mobile cannot be matched
    a = conversation_of(sessions["a"])
    assert a is not None and conversation_of(sessions["b"]) is not None
    assert a["wa_id"] == legacy["wa"][0] and a["connection_id"] == legacy["connection"]["id"]
    assert a["phone_number_id"] == legacy["connection"]["phone_number_id"]
    assert a["mode"] == "bot" and a["mode_version"] == 0 and a["needs_reply"] is False
    assert a["contact_name"] == "Asha K"
    assert a["domain_key"] == legacy["tenant"]["key"] and a["tenant_id"] == legacy["tenant"]["id"]
    assert a["live_since"] is None
    assert conversation_of(sessions["b"])["wa_id"] == legacy["wa"][1]  # "+91 98000 00002" -> digits
    assert conversation_of(sessions["b"])["contact_name"] is None

    thread = thread_of(sessions["a"])
    assert [(m["direction"], m["sender"], m["body"], m["status"]) for m in thread] == [
        ("in", "customer", "Hi, what do you sell?", "received"),
        ("out", "bot", "We build chatbots.", None),
        ("in", "customer", "Price?", "received"),
    ]
    assert [m["legacy_history_id"] for m in thread] == ids["a"]
    assert all(m["kind"] == "text" for m in thread)
    assert [m["created_at"] for m in thread] == [BASE + timedelta(minutes=n) for n in (1, 2, 3)]
    assert [m["body"] for m in thread_of(sessions["b"])] == ["yo", "Hey there!"]
    assert thread_of(sessions["c"]) == []

    # preview, last message and the 24 h window anchor follow the imported history
    assert a["last_message_preview"] == "Price?" and a["last_message_sender"] == "customer"
    assert a["last_message_at"] == BASE + timedelta(minutes=3)
    assert a["last_inbound_at"] == BASE + timedelta(minutes=3)
    b = conversation_of(sessions["b"])
    assert b["last_message_preview"] == "Hey there!" and b["last_message_sender"] == "bot"
    assert b["last_message_at"] == BASE + timedelta(minutes=5)
    assert b["last_inbound_at"] == BASE + timedelta(minutes=4)
    assert b["last_message_sender_name"] is None

    line = next(r.getMessage() for r in caplog.records if "[INBOX] backfill" in r.getMessage())
    assert "conversations_created=2" in line and "unmatched=1" in line and "messages_imported=5" in line
    assert "duration_ms=" in line
    assert "Hi, what do you sell" not in caplog.text and "9198000" not in caplog.text

    top_chat, top_history = marks()
    assert top_history >= ids["c"][-1] and top_chat >= 1


def test_second_run_imports_nothing_new(legacy, caplog):
    run_backfill()
    before = {k: thread_of(s) for k, s in legacy["sessions"].items()}
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="inbox.backfill"):
        run_backfill()

    assert {k: thread_of(s) for k, s in legacy["sessions"].items()} == before
    line = next(r.getMessage() for r in caplog.records if "[INBOX] backfill" in r.getMessage())
    assert "conversations_created=0" in line and "unmatched=0" in line and "messages_imported=0" in line


def test_idempotent_even_when_the_marks_are_reset(legacy):
    """legacy_history_id is the second guard: rescanning the same history inserts no duplicate."""
    run_backfill()
    with db_pool.get_connection() as conn:
        conn.execute("UPDATE inbox_backfill_state SET last_history_id = %s WHERE id = 1", (legacy["ids"]["a"][0] - 1,))
    run_backfill()
    assert len(thread_of(legacy["sessions"]["a"])) == 3
    assert len(thread_of(legacy["sessions"]["b"])) == 2


def test_later_history_of_an_imported_chat_is_picked_up_at_the_next_start(legacy):
    run_backfill()
    sa = legacy["sessions"]["a"]
    history_row(sa, "ai", "Old revision still answering.", BASE + timedelta(minutes=9))
    run_backfill()

    thread = thread_of(sa)
    assert [m["body"] for m in thread][-1] == "Old revision still answering."
    assert len(thread) == 4
    a = conversation_of(sa)
    assert a["last_message_preview"] == "Old revision still answering." and a["last_message_sender"] == "bot"
    assert a["last_inbound_at"] == BASE + timedelta(minutes=3)


def test_history_after_live_since_is_never_imported(legacy):
    """A chat the inbox already writes to: older history comes in, what the inbox wrote itself does not."""
    connection = legacy["connection"]
    wa_id = "919800000044"
    sid = session_id_for(connection["phone_number_id"], wa_id)
    legacy["extra_sessions"] = [sid]
    from inbox import repository

    inbound = repository.record_inbound(
        connection, wa_id, "Live Lena", f"wamid.{uuid.uuid4().hex}", "text", "live hello"
    )
    conv = repository.get_conversation(inbound.conversation_id)
    live_since = conv["live_since"]
    assert live_since is not None
    legacy_chat(sid, f"+{wa_id}", "Live Lena", legacy["tenant"]["key"])  # a chat_info row exists too: not recreated
    before = history_row(sid, "human", "from before the inbox", live_since - timedelta(hours=2))
    history_row(sid, "human", "live hello", live_since + timedelta(seconds=1))  # the bot memory copy of the live one
    history_row(sid, "ai", "live answer", live_since + timedelta(minutes=1))
    run_backfill()

    thread = sorted(thread_of(sid), key=lambda m: m["created_at"])
    assert [(m["body"], m["legacy_history_id"]) for m in thread] == [
        ("from before the inbox", before),
        ("live hello", None),
    ]
    refreshed = repository.get_conversation(conv["id"])
    assert refreshed["live_since"] == live_since
    assert refreshed["last_message_preview"] == "live hello"  # the newest message is still the live one
    assert refreshed["last_message_sender"] == "customer"
    assert refreshed["contact_name"] == "Live Lena"
    run_backfill()
    assert len(thread_of(sid)) == 2


def test_rows_the_inbox_wrote_itself_are_skipped(legacy):
    sa = legacy["sessions"]["a"]
    history_row(sa, "ai", "Asha from the team here", BASE + timedelta(minutes=8), sender="human")
    history_row(sa, "ai", "Template: hello!", BASE + timedelta(minutes=8, seconds=30), sender="template")
    history_row(sa, "system", "a system prompt", BASE + timedelta(minutes=8, seconds=40))
    run_backfill()

    bodies = [m["body"] for m in thread_of(sa)]
    assert bodies == ["Hi, what do you sell?", "We build chatbots.", "Price?"]
    assert conversation_of(sa)["last_message_preview"] == "Price?"


def test_a_chat_without_a_usable_mobile_is_counted_not_created(legacy, caplog):
    sid = str(uuid.uuid4())
    legacy["extra_sessions"] = [sid]
    legacy_chat(sid, None, "No Number", legacy["tenant"]["key"])
    history_row(sid, "human", "hello?", BASE)
    with caplog.at_level(logging.INFO, logger="inbox.backfill"):
        run_backfill()

    assert conversation_of(sid) is None
    line = next(r.getMessage() for r in caplog.records if "[INBOX] backfill" in r.getMessage())
    assert "unmatched=2" in line and "conversations_created=2" in line


def test_web_chats_are_not_imported(legacy):
    sid = str(uuid.uuid4())
    legacy["extra_sessions"] = [sid]
    with db_pool.get_connection() as conn:
        conn.execute(
            "INSERT INTO chat_info (session_id, request_type, domain, channel, mobile) "
            "VALUES (%s, 'sales', %s, 'web', %s)",
            (sid, legacy["tenant"]["key"], f"+{legacy['wa'][0]}"),
        )
    history_row(sid, "human", "web hello", BASE)
    run_backfill()
    assert conversation_of(sid) is None


def test_two_concurrent_runs_import_once(legacy):
    errors = []
    barrier = threading.Barrier(2)

    def worker():
        try:
            barrier.wait(timeout=10)
            run_backfill()
        except Exception as exc:  # pragma: no cover - the assertion below reports it
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert errors == []
    assert [m["body"] for m in thread_of(legacy["sessions"]["a"])] == [
        "Hi, what do you sell?",
        "We build chatbots.",
        "Price?",
    ]
    assert len(thread_of(legacy["sessions"]["b"])) == 2
    with db_pool.get_connection() as conn:
        count = conn.execute(
            "SELECT count(*) FROM wa_conversations WHERE session_id = ANY(%s)", (list(legacy["sessions"].values()),)
        ).fetchone()[0]
    assert count == 2


def test_a_sql_failure_rolls_the_step_back_and_does_not_raise(legacy, monkeypatch, caplog):
    before = marks()
    monkeypatch.setattr(backfill, "table_name", "no_such_history_table")
    with caplog.at_level(logging.ERROR, logger="inbox.backfill"):
        run_backfill()  # must not raise

    assert "[INBOX] backfill failed" in caplog.text
    assert marks() == before
    assert conversation_of(legacy["sessions"]["a"]) is None  # the conversations of this run were rolled back too
    monkeypatch.undo()
    run_backfill()  # the next start succeeds
    assert len(thread_of(legacy["sessions"]["a"])) == 3


# -- lead-overwritten mobiles ----------------------------------------------------------------------------------


def test_a_lead_overwritten_ten_digit_mobile_matches_with_the_country_code(legacy):
    """Lead capture stored "98000 00055" (no 91); the connection's display number tells the country code."""
    connection = legacy["connection"]  # display number "+91 99999 00000"
    sid = session_id_for(connection["phone_number_id"], "919800000055")
    legacy["extra_sessions"] = [sid]
    legacy_chat(sid, "98000 00055", "Lead Lata", legacy["tenant"]["key"])
    history_row(sid, "human", "hello from a lead", BASE + timedelta(minutes=10))
    run_backfill()

    conv = conversation_of(sid)
    assert conv is not None
    assert conv["wa_id"] == "919800000055" and conv["connection_id"] == connection["id"]
    assert conv["contact_name"] == "Lead Lata"
    assert [m["body"] for m in thread_of(sid)] == ["hello from a lead"]


def test_a_ten_digit_mobile_of_another_country_stays_unmatched(legacy):
    connection = legacy["connection"]
    sid = session_id_for(connection["phone_number_id"], "14155550123")  # a US sender of this connection
    legacy["extra_sessions"] = [sid]
    legacy_chat(sid, "4155550123", "US Lead", legacy["tenant"]["key"])  # 91 + 4155550123 is another session
    history_row(sid, "human", "hi", BASE + timedelta(minutes=10))
    run_backfill()

    assert conversation_of(sid) is None


def test_the_country_code_rule_never_guesses_between_connections():
    """Two connections that would both claim the session are ambiguous: no owner. (Unit level: the database keeps
    phone_number_id unique, so this cannot be built through the tables.)"""
    pnid = "123456789012345"
    sid = session_id_for(pnid, "919800000066")
    twin_a = ("a", pnid, "site-a", "+91 91878 78068")
    twin_b = ("b", pnid, "site-b", "+91 99999 00000")
    other = ("c", "999", "site-c", "+44 7700 900123")
    assert backfill._owner_of([twin_a, twin_b], sid, "9800000066") == (None, "9800000066")
    assert backfill._owner_of([other, twin_a], sid, "9800000066") == (twin_a, "919800000066")
    assert backfill._owner_of([twin_a], sid, "919800000066") == (twin_a, "919800000066")  # exact digits first
    assert backfill._owner_of([twin_a], sid, "98000066") == (None, "98000066")  # not 10 digits


# -- a sender that was unmatched at backfill time --------------------------------------------------------------


def test_an_unmatched_chat_that_writes_later_gets_its_history_before_the_new_message(legacy):
    from inbox import repository

    connection, sc = legacy["connection"], legacy["sessions"]["c"]
    run_backfill()
    assert conversation_of(sc) is None  # chat C: mobile overwritten, unmatched

    inbound = repository.record_inbound(
        connection, "919800000003", "Cee", f"wamid.{uuid.uuid4().hex}", "text", "I'm back"
    )
    thread = thread_of(sc)
    assert [(m["body"], m["direction"], m["sender"]) for m in thread] == [
        ("who is this", "in", "customer"),
        ("A chatbot.", "out", "bot"),
        ("I'm back", "in", "customer"),
    ]
    assert thread[0]["legacy_history_id"] == legacy["ids"]["c"][0] and thread[2]["legacy_history_id"] is None
    assert thread[0]["id"] < thread[1]["id"] < thread[2]["id"]
    conv = conversation_of(sc)
    assert conv["last_message_preview"] == "I'm back" and conv["last_message_sender"] == "customer"
    assert conv["last_message_sender_name"] is None
    assert conv["last_message_at"] >= thread[2]["created_at"] > thread[1]["created_at"]
    assert conv["last_inbound_at"] >= thread[2]["created_at"]
    assert conv["live_since"] is not None and conv["live_since"] > thread[1]["created_at"]

    # a second inbound imports nothing again, and neither does the next start (the bot memory copy of the live
    # messages is newer than live_since)
    repository.record_inbound(connection, "919800000003", None, f"wamid.{uuid.uuid4().hex}", "text", "anyone?")
    history_row(sc, "human", "I'm back", conv["live_since"] + timedelta(seconds=1))
    run_backfill()
    assert [m["body"] for m in thread_of(sc)] == ["who is this", "A chatbot.", "I'm back", "anyone?"]
    assert inbound.created


def test_the_two_import_paths_never_duplicate_a_row(legacy):
    """History imported at record time is skipped by the backfill even with its marks rewound."""
    from inbox import repository

    sc = legacy["sessions"]["c"]
    repository.record_inbound(legacy["connection"], "919800000003", None, f"wamid.{uuid.uuid4().hex}", "text", "yo")
    with db_pool.get_connection() as conn:
        conn.execute("UPDATE inbox_backfill_state SET last_history_id = %s WHERE id = 1", (legacy["ids"]["a"][0] - 1,))
    run_backfill()
    run_backfill()
    assert [m["body"] for m in thread_of(sc)] == ["who is this", "A chatbot.", "yo"]


# -- the recompute only moves forward --------------------------------------------------------------------------


def test_imported_older_history_does_not_replace_a_live_preview(legacy):
    from inbox import repository

    connection = legacy["connection"]
    wa_id = "919800000077"
    sid = session_id_for(connection["phone_number_id"], wa_id)
    legacy["extra_sessions"] = [sid]
    repository.record_inbound(connection, wa_id, "Live", f"wamid.{uuid.uuid4().hex}", "text", "live one")
    conv = conversation_of(sid)
    # a row the old revision wrote before the inbox took over this chat, found by a later start
    history_row(sid, "human", "very old", conv["live_since"] - timedelta(days=1))
    history_row(sid, "ai", "very old answer", conv["live_since"] - timedelta(days=1, minutes=-1))
    run_backfill()

    after = conversation_of(sid)
    by_time = [m["body"] for m in sorted(thread_of(sid), key=lambda m: m["created_at"])]
    assert by_time == ["very old", "very old answer", "live one"]
    for column in ("last_message_at", "last_message_preview", "last_message_sender", "last_inbound_at", "needs_reply"):
        assert after[column] == conv[column], column


def test_imported_history_keeps_the_name_of_a_human_last_message(legacy, inbox_world):
    from inbox import repository

    connection = legacy["connection"]
    wa_id = "919800000088"
    sid = session_id_for(connection["phone_number_id"], wa_id)
    legacy["extra_sessions"] = [sid]
    inbound = repository.record_inbound(connection, wa_id, None, f"wamid.{uuid.uuid4().hex}", "text", "question")
    user = inbox_world.user(legacy["tenant"]["id"], display_name="Asha K")
    repository.set_mode(inbound.conversation_id, "human", user, "button")
    repository.claim_human_message(inbound.conversation_id, user, "text", "Answer from Asha")
    conv = conversation_of(sid)
    assert conv["last_message_sender"] == "human" and conv["last_message_sender_name"] == "Asha K"
    history_row(sid, "human", "from long ago", conv["live_since"] - timedelta(hours=1))
    run_backfill()

    after = conversation_of(sid)
    assert after["last_message_sender"] == "human" and after["last_message_sender_name"] == "Asha K"
    assert after["last_message_preview"] == "Answer from Asha"
    assert after["last_message_at"] == conv["last_message_at"] and after["last_inbound_at"] == conv["last_inbound_at"]
    assert after["needs_reply"] is False
    assert "from long ago" in [m["body"] for m in thread_of(sid)]
