"""
Tests for the periodic summary chain against the real schema.
The LLM call is stubbed, so no router0 token is needed.
"""

import uuid
from datetime import timedelta

import pytest
from psycopg import sql
from psycopg.rows import dict_row

from core import config, db_pool
from summary import periodic


def _insert_message(session_id, age, msg_type="human", content="hi"):
    """Write one chat_table row whose created_at is *age* ago."""
    query = sql.SQL(
        "INSERT INTO {table} (session_id, message, created_at) VALUES (%s, %s::jsonb, NOW() - %s::interval);"
    ).format(table=sql.Identifier(config.table_name))
    message = '{"type": "%s", "data": {"content": "%s", "type": "%s"}}' % (msg_type, content, msg_type)
    with db_pool.get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(query, (session_id, message, age))


def _insert_chat_info(session_id):
    """The chat_info row the chat API makes when the visitor writes."""
    with db_pool.get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO chat_info (session_id) VALUES (%s);", (session_id,))


def _chat_info_row(session_id):
    with db_pool.get_connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT contact_name, summary, summary_generated_at, summary_notified_at "
                "FROM chat_info WHERE session_id = %s;",
                (session_id,),
            )
            return cur.fetchone()


def _mark_summarised(session_id, generated_age, notified=True):
    """
    Give a session a chat_info row that looks like an earlier run summarised
    it *generated_age* ago and, unless notified=False, sent it to Slack.
    """
    with db_pool.get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO chat_info (session_id, summary, summary_generated_at, summary_notified_at)
                VALUES (%s, 'old summary', NOW() - %s::interval,
                        CASE WHEN %s THEN NOW() - %s::interval ELSE NULL END);
                """,
                (session_id, generated_age, notified, generated_age),
            )


def _cleanup(session_ids):
    query = sql.SQL("DELETE FROM {table} WHERE session_id = ANY(%s::uuid[]);").format(
        table=sql.Identifier(config.table_name)
    )
    with db_pool.get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(query, (session_ids,))
            cur.execute("DELETE FROM chat_info WHERE session_id = ANY(%s::text[]);", (session_ids,))


@pytest.fixture
def sessions():
    """
    recent  fresh messages, chat_info row without a summary: needs a summary
    stale   one message 10 days old, outside the window: skipped
    """
    recent = str(uuid.uuid4())
    stale = str(uuid.uuid4())
    _insert_message(recent, timedelta(minutes=5))
    _insert_message(recent, timedelta(minutes=1), msg_type="ai", content="hello")
    _insert_message(stale, timedelta(days=10))
    _insert_chat_info(recent)
    _insert_chat_info(stale)
    yield recent, stale
    _cleanup([recent, stale])


@pytest.fixture
def summarised_sessions():
    """
    done       summarised and sent to Slack after its last message: skipped
    continued  summarised and sent, then the visitor wrote again: resummarise
    unsent     summarised, but Slack never got it: needs to go out again
    """
    done = str(uuid.uuid4())
    continued = str(uuid.uuid4())
    unsent = str(uuid.uuid4())
    _insert_message(done, timedelta(minutes=30))
    _mark_summarised(done, timedelta(minutes=10))
    _insert_message(continued, timedelta(minutes=30))
    _mark_summarised(continued, timedelta(minutes=10))
    _insert_message(continued, timedelta(minutes=2), content="one more thing")
    _insert_message(unsent, timedelta(minutes=30))
    _mark_summarised(unsent, timedelta(minutes=10), notified=False)
    yield done, continued, unsent
    _cleanup([done, continued, unsent])


@pytest.fixture(autouse=True)
def no_classification_pass(monkeypatch):
    """The pass over older chats would touch every unclassified chat of the test database: off unless asked."""
    monkeypatch.setattr(periodic, "CLASSIFY_BATCH", 0)


@pytest.fixture(autouse=True)
def fake_slack(monkeypatch):
    """Never reach Slack from the tests. Records what would have been sent."""

    sent = []

    def fake_send(result):
        sent.append(result)
        return {"sent": 1}

    monkeypatch.setattr(periodic, "send_summaries_to_slack", fake_send)
    return sent


@pytest.fixture
def fake_llm(monkeypatch):
    """Replace the LLM call. Records the prompt it was given."""

    calls = []

    class _Response:
        content = "  Visitor asked about pricing.  "

    class _FakeModel:
        def invoke(self, messages):
            calls.append(messages[0].content)
            return _Response()

    monkeypatch.setattr(periodic, "get_chat_model", _FakeModel)
    return calls


class TestFindChatsNeedingSummary:
    def test_returns_recent_and_skips_stale(self, sessions):
        from summary.periodic import find_chats_needing_summary

        recent, stale = sessions
        rows = find_chats_needing_summary()
        by_id = {row["session_id"]: row for row in rows}

        assert recent in by_id
        assert stale not in by_id
        assert by_id[recent]["message_count"] == 2
        assert by_id[recent]["first_message"] <= by_id[recent]["last_message"]

    def test_window_is_configurable(self, sessions):
        from summary.periodic import find_chats_needing_summary

        recent, stale = sessions
        ids = {row["session_id"] for row in find_chats_needing_summary(window=timedelta(days=30))}
        assert recent in ids
        assert stale in ids

    def test_skips_sent_and_unsent_and_keeps_continued(self, summarised_sessions):
        from summary.periodic import find_chats_needing_summary

        done, continued, unsent = summarised_sessions
        by_id = {row["session_id"]: row for row in find_chats_needing_summary()}

        assert done not in by_id
        assert continued in by_id
        # Its summary is saved; the resend pass handles it, not the LLM.
        assert unsent not in by_id
        # Both messages of the continued session are inside the window.
        assert by_id[continued]["message_count"] == 2

    def test_returns_chat_details(self, sessions):
        from summary.periodic import find_chats_needing_summary

        recent, _ = sessions
        with db_pool.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE chat_info SET contact_name = %s, email = %s, domain = %s WHERE session_id = %s;",
                    ("Ada", "ada@example.com", config.DEFAULT_DOMAIN, recent),
                )

        row = {r["session_id"]: r for r in find_chats_needing_summary()}[recent]
        assert row["name"] == "Ada"
        assert row["email"] == "ada@example.com"
        assert row["domain"] == config.DEFAULT_DOMAIN
        assert row["status"] == "OPEN"
        assert row["created_at"] is not None

    def test_skips_session_without_chat_info_row(self):
        from summary.periodic import find_chats_needing_summary

        # Only the greeting /history saves when the widget opens.
        greeting_only = str(uuid.uuid4())
        _insert_message(greeting_only, timedelta(minutes=5), msg_type="ai", content="Welcome!")
        try:
            assert greeting_only not in {r["session_id"] for r in find_chats_needing_summary()}
        finally:
            _cleanup([greeting_only])


class TestFindUnnotifiedSummaries:
    def test_returns_only_saved_but_unsent(self, summarised_sessions):
        from summary.periodic import find_unnotified_summaries

        done, continued, unsent = summarised_sessions
        by_id = {row["session_id"]: row for row in find_unnotified_summaries()}

        assert unsent in by_id
        assert done not in by_id
        assert continued not in by_id
        row = by_id[unsent]
        assert row["summary"] == "old summary"
        assert row["first_message"] is not None
        assert row["name"] == ""

    def test_row_without_summary_is_not_returned(self, sessions):
        from summary.periodic import find_unnotified_summaries

        recent, _ = sessions
        assert recent not in {r["session_id"] for r in find_unnotified_summaries()}


class TestFetchFullConversationHistory:
    def test_returns_every_message_oldest_first(self, sessions):
        from summary.periodic import fetch_full_conversation_history

        recent, stale = sessions
        conversation = fetch_full_conversation_history(recent)
        assert [m["type"] for m in conversation] == ["human", "ai"]
        assert conversation[0]["content"] == "hi"
        assert conversation[1]["content"] == "hello"

        # A stale session still has its full history; it is only excluded
        # from find_chats_needing_summary().
        assert len(fetch_full_conversation_history(stale)) == 1

    def test_unknown_session_is_empty(self):
        from summary.periodic import fetch_full_conversation_history

        assert fetch_full_conversation_history(str(uuid.uuid4())) == []


class TestSummariseConversation:
    def test_calls_llm_with_transcript_and_strips_reply(self, fake_llm):
        from summary.periodic import summarise_conversation

        conversation = [
            {"type": "ai", "content": "Welcome!"},
            {"type": "human", "content": "How much is the pro plan?"},
        ]
        summary = summarise_conversation(conversation)

        assert summary == "Visitor asked about pricing."
        assert len(fake_llm) == 1
        prompt = fake_llm[0]
        assert "Agent: Welcome!" in prompt
        assert "Visitor: How much is the pro plan?" in prompt
        assert "{conversation}" not in prompt

    def test_skips_llm_when_visitor_wrote_nothing(self, fake_llm):
        from summary.periodic import summarise_conversation

        summary = summarise_conversation([{"type": "ai", "content": "Welcome!"}])
        assert summary == "Opened the chat but did not write anything."
        assert fake_llm == []

    def test_long_transcript_is_cut_from_the_front(self, fake_llm):
        from summary import periodic

        old = {"type": "human", "content": "OLD " * 50}
        new = {"type": "human", "content": "NEW " * 50}
        conversation = [old] * 200 + [new]
        periodic.summarise_conversation(conversation)

        prompt = fake_llm[0]
        assert "[earlier messages cut]" in prompt
        assert "NEW" in prompt
        assert len(prompt) < periodic.MAX_TRANSCRIPT_CHARS + 2000


class TestSaveSummary:
    def test_updates_existing_row_and_keeps_contact(self, sessions):
        from summary.periodic import save_summary

        recent, _ = sessions
        with db_pool.get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE chat_info SET contact_name = %s, email = %s WHERE session_id = %s;",
                    ("Ada", "ada@example.com", recent),
                )

        save_summary(recent, "first")
        row = _chat_info_row(recent)
        assert row["contact_name"] == "Ada"
        assert row["summary"] == "first"
        assert row["summary_generated_at"] is not None
        assert row["summary_notified_at"] is None  # Slack has not been told yet

        # Running the job again overwrites the summary and keeps the contact.
        save_summary(recent, "second")
        row = _chat_info_row(recent)
        assert row["summary"] == "second"
        assert row["contact_name"] == "Ada"

    def test_does_not_create_row_when_lead_is_missing(self):
        from summary.periodic import save_summary

        no_lead = str(uuid.uuid4())
        save_summary(no_lead, "no lead yet")
        assert _chat_info_row(no_lead) is None


class TestMarkSummariesNotified:
    def test_stamps_only_the_given_sessions(self, sessions):
        from summary.periodic import mark_summaries_notified, save_summary

        recent, stale = sessions
        save_summary(recent, "a")
        save_summary(stale, "b")

        assert mark_summaries_notified([recent]) == 1
        assert _chat_info_row(recent)["summary_notified_at"] is not None
        assert _chat_info_row(stale)["summary_notified_at"] is None

    def test_empty_list_is_a_no_op(self):
        from summary.periodic import mark_summaries_notified

        assert mark_summaries_notified([]) == 0


class TestPeriodicSummary:
    def test_runs_the_chain_and_saves(self, sessions, fake_llm, fake_slack):
        from summary.periodic import periodic_summary

        recent, _ = sessions
        result = periodic_summary()

        assert result["slack"] == {"sent": 1}
        assert len(fake_slack) == 1
        assert fake_slack[0]["sessions"] is result["sessions"]

        assert result["run_at"] is not None
        assert result["session_count"] + result["resent_count"] == len(result["sessions"])
        assert result["summarised_count"] >= 1

        by_id = {s["session_id"]: s for s in result["sessions"]}
        session = by_id[recent]
        assert len(session["conversation"]) == 2
        assert session["summary"] == "Visitor asked about pricing."
        row = _chat_info_row(recent)
        assert row["summary"] == "Visitor asked about pricing."
        # Slack accepted the message, so the session is stamped as notified.
        assert row["summary_generated_at"] is not None
        assert row["summary_notified_at"] is not None
        assert result["notified_count"] >= 1

    def test_second_run_leaves_a_sent_session_alone(self, sessions, fake_llm, fake_slack):
        from summary.periodic import periodic_summary

        recent, _ = sessions
        periodic_summary()
        calls_after_first = len(fake_llm)

        result = periodic_summary()

        ids = {s["session_id"] for s in result["sessions"]}
        assert recent not in ids
        # No new LLM call was spent on the session already in Slack.
        assert len(fake_llm) == calls_after_first

    def test_failed_session_is_found_again_next_run(self, sessions, fake_llm, fake_slack, monkeypatch):
        from summary import periodic

        recent, _ = sessions
        real_analyse = periodic.analyse_conversation

        def boom(*args, **kwargs):
            raise RuntimeError("llm down")

        monkeypatch.setattr(periodic, "analyse_conversation", boom)
        first = periodic.periodic_summary()
        assert "error" in {s["session_id"]: s for s in first["sessions"]}[recent]
        # Nothing was saved, so nothing was stamped.
        assert _chat_info_row(recent)["summary"] is None

        monkeypatch.setattr(periodic, "analyse_conversation", real_analyse)
        second = periodic.periodic_summary()

        by_id = {s["session_id"]: s for s in second["sessions"]}
        assert by_id[recent]["summary"] == "Visitor asked about pricing."
        assert _chat_info_row(recent)["summary_notified_at"] is not None

    def test_one_failure_does_not_stop_the_job(self, sessions, monkeypatch):
        from summary import periodic

        recent, _ = sessions

        def boom(*args, **kwargs):
            raise RuntimeError("llm down")

        monkeypatch.setattr(periodic, "analyse_conversation", boom)
        result = periodic.periodic_summary()

        by_id = {s["session_id"]: s for s in result["sessions"]}
        assert by_id[recent]["error"] == "llm down"
        assert by_id[recent]["llm_error"] == "llm down"
        assert "summary" not in by_id[recent]
        assert result["summarised_count"] == 0
        assert result["llm_failed_count"] >= 1
        assert _chat_info_row(recent)["summary"] is None

    def test_greeting_only_session_creates_no_lead(self, fake_llm, fake_slack):
        from summary import periodic

        # The visitor opened the widget and never wrote: no chat_info row.
        greeting_only = str(uuid.uuid4())
        _insert_message(greeting_only, timedelta(minutes=5), msg_type="ai", content="Welcome!")
        try:
            result = periodic.periodic_summary()

            assert greeting_only not in {s["session_id"] for s in result["sessions"]}
            assert _chat_info_row(greeting_only) is None
            assert fake_llm == []
        finally:
            _cleanup([greeting_only])

    def test_silent_session_is_saved_stamped_and_not_sent(self, fake_llm, monkeypatch):
        from summary import periodic

        silent = str(uuid.uuid4())
        _insert_message(silent, timedelta(minutes=5), msg_type="ai", content="Welcome!")
        _insert_chat_info(silent)
        # Slack has nothing to send for this run, so it reports a skip.
        monkeypatch.setattr(
            periodic, "send_summaries_to_slack", lambda result: {"sent": 0, "skipped": "nothing to report"}
        )
        try:
            result = periodic.periodic_summary()

            session = {s["session_id"]: s for s in result["sessions"]}[silent]
            assert session["silent"] is True
            assert session["summary"] == periodic.SILENT_SUMMARY
            assert fake_llm == []
            assert result["silent_count"] == 1
            # Stamped even though nothing reached Slack.
            row = _chat_info_row(silent)
            assert row["summary"] == periodic.SILENT_SUMMARY
            assert row["summary_notified_at"] is not None
            assert result["notified_count"] == 1

            # Not selected again.
            assert silent not in {r["session_id"] for r in periodic.find_chats_needing_summary()}

            # The visitor comes back and writes: the session is selected
            # again and gets a real summary this time.
            _insert_message(silent, timedelta(seconds=0), content="hello, pricing?")
            monkeypatch.setattr(periodic, "send_summaries_to_slack", lambda result: {"sent": 1})
            second = periodic.periodic_summary()
            session = {s["session_id"]: s for s in second["sessions"]}[silent]
            assert "silent" not in session
            assert session["summary"] == "Visitor asked about pricing."
            assert len(fake_llm) == 1
        finally:
            _cleanup([silent])

    def test_save_failure_is_not_an_llm_error(self, sessions, fake_llm, monkeypatch):
        from summary import periodic

        recent, _ = sessions

        def boom(session_id, summary, update=None, classification=None):
            raise RuntimeError("db down")

        monkeypatch.setattr(periodic, "save_summary", boom)
        result = periodic.periodic_summary()

        session = {s["session_id"]: s for s in result["sessions"]}[recent]
        assert session["error"] == "db down"
        assert "llm_error" not in session
        assert result["llm_failed_count"] == 0


class TestExtractLlmErrorReason:
    def test_openai_style_body_gives_the_code(self):
        from summary.periodic import extract_llm_error_reason

        exc = RuntimeError("Error code: 429 - {...}")
        exc.body = {"error": {"code": "rate_limit_exceeded", "message": "Rate limit reached"}}
        assert extract_llm_error_reason(exc) == "rate_limit_exceeded"

    def test_body_without_code_falls_back_to_type_then_message(self):
        from summary.periodic import extract_llm_error_reason

        exc = RuntimeError("x")
        exc.body = {"error": {"message": "Service unavailable"}}
        assert extract_llm_error_reason(exc) == "Service unavailable"

    def test_plain_exception_gives_its_text(self):
        from summary.periodic import extract_llm_error_reason

        assert extract_llm_error_reason(RuntimeError("llm down")) == "llm down"

    def test_empty_message_gives_the_class_name(self):
        from summary.periodic import extract_llm_error_reason

        assert extract_llm_error_reason(TimeoutError()) == "TimeoutError"

    def test_slack_failure_is_recorded_not_raised(self, sessions, fake_llm, monkeypatch):
        from summary import periodic

        def boom(result):
            raise RuntimeError("webhook 500")

        monkeypatch.setattr(periodic, "send_summaries_to_slack", boom)
        result = periodic.periodic_summary()

        assert result["slack"] == {"sent": 0, "error": "webhook 500"}
        assert result["notified_count"] == 0
        # The summaries were saved before Slack was tried, but nothing was
        # notified, so the sessions are not stamped.
        row = _chat_info_row(sessions[0])
        assert row["summary"] == "Visitor asked about pricing."
        assert row["summary_notified_at"] is None

    def test_unsent_summary_is_resent_without_llm(self, sessions, fake_llm, fake_slack, monkeypatch):
        from summary import periodic

        recent, _ = sessions

        def boom(result):
            raise RuntimeError("webhook 500")

        monkeypatch.setattr(periodic, "send_summaries_to_slack", boom)
        first = periodic.periodic_summary()
        assert first["resent_count"] == 0
        assert _chat_info_row(recent)["summary_notified_at"] is None
        llm_calls = len(fake_llm)

        # Slack is back. The saved summary goes out; the LLM is not asked again.
        monkeypatch.setattr(
            periodic, "send_summaries_to_slack", lambda result: fake_slack.append(result) or {"sent": 1}
        )
        second = periodic.periodic_summary()

        assert len(fake_llm) == llm_calls
        # Not re-summarised by pass one: only present as a resend entry.
        pass_one_ids = {s["session_id"] for s in second["sessions"][: second["session_count"]]}
        assert recent not in pass_one_ids
        assert second["resent_count"] >= 1
        entry = {s["session_id"]: s for s in second["sessions"]}[recent]
        assert entry["resent"] is True
        assert entry["summary"] == "Visitor asked about pricing."
        assert entry["first_message"] is not None
        # Slack saw it and it is stamped, so a third run leaves it alone.
        assert fake_slack[-1]["sessions"] is second["sessions"]
        assert _chat_info_row(recent)["summary_notified_at"] is not None
        third = periodic.periodic_summary()
        assert recent not in {s["session_id"] for s in third["sessions"]}

    def test_nothing_to_send_marks_nothing(self, sessions, fake_llm, monkeypatch):
        from summary import periodic

        monkeypatch.setattr(
            periodic,
            "send_summaries_to_slack",
            lambda result: {"sent": 0, "skipped": "SLACK_WEBHOOK_URL not set"},
        )
        result = periodic.periodic_summary()

        assert result["notified_count"] == 0
        assert _chat_info_row(sessions[0])["summary_notified_at"] is None


def _insert_tagged(session_id, age, content, sender=None, msg_type="ai"):
    """An AI message, optionally tagged as written by a person (sender 'human' or 'template')."""
    import json

    kwargs = {"chatbot0_sender": sender} if sender else {}
    message = {"type": msg_type, "data": {"content": content, "type": msg_type, "additional_kwargs": kwargs}}
    query = sql.SQL(
        "INSERT INTO {table} (session_id, message, created_at) VALUES (%s, %s::jsonb, NOW() - %s::interval);"
    ).format(table=sql.Identifier(config.table_name))
    with db_pool.get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(query, (session_id, json.dumps(message), age))


def _checked_at(session_id):
    with db_pool.get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT summary_checked_at, summary_update FROM chat_info WHERE session_id = %s;", (session_id,)
            )
            return cur.fetchone()


@pytest.fixture
def summarised_chat():
    """A chat summarised 10 minutes ago and sent to Slack, with its earlier messages before that."""
    session = str(uuid.uuid4())
    _insert_message(session, timedelta(minutes=30), content="How much is the pro plan?")
    _insert_message(session, timedelta(minutes=29), msg_type="ai", content="It is 20 a month.")
    _mark_summarised(session, timedelta(minutes=10))
    yield session
    _cleanup([session])


@pytest.fixture
def json_llm(monkeypatch):
    """An LLM that answers with the update JSON. Records every prompt; `reply` can be changed per test."""
    state = {"reply": '{"summary": "Asked about pricing, then wants a demo.", "update": "Now wants a demo on Friday."}'}
    calls = []

    class _FakeModel:
        def invoke(self, messages):
            calls.append(messages[0].content)

            class _Response:
                content = state["reply"]

            return _Response()

    monkeypatch.setattr(periodic, "get_chat_model", _FakeModel)
    state["calls"] = calls
    return state


class TestSummaryTrigger:
    def test_bot_only_messages_do_not_trigger_and_cursor_moves(self, summarised_chat, json_llm, fake_slack):
        _insert_message(summarised_chat, timedelta(minutes=5), msg_type="ai", content="Anything else?")
        result = periodic.periodic_summary()

        assert summarised_chat not in {s["session_id"] for s in result["sessions"]}
        assert json_llm["calls"] == []
        checked = _checked_at(summarised_chat)[0]
        assert checked is not None
        # Next run does not pick it up again.
        assert summarised_chat not in {c["session_id"] for c in periodic.find_summary_candidates()}

    @pytest.mark.parametrize("text", ["hi", "Hello!", "ok", "Thanks", "thank you!!", "👍", "ok thanks", "Yes", "no"])
    def test_trivial_customer_messages_do_not_trigger(self, summarised_chat, json_llm, text):
        _insert_message(summarised_chat, timedelta(minutes=5), content=text)
        result = periodic.periodic_summary()

        assert summarised_chat not in {s["session_id"] for s in result["sessions"]}
        assert json_llm["calls"] == []
        assert _checked_at(summarised_chat)[0] is not None

    @pytest.mark.parametrize("text", ["Can I get a demo?", "ok but what about price", "My number is 98765"])
    def test_real_customer_message_triggers(self, summarised_chat, json_llm, text):
        _insert_message(summarised_chat, timedelta(minutes=5), content=text)
        assert summarised_chat in {r["session_id"] for r in periodic.find_chats_needing_summary()}

    @pytest.mark.parametrize("sender", ["human", "template"])
    def test_team_message_triggers(self, summarised_chat, sender):
        _insert_tagged(summarised_chat, timedelta(minutes=5), "I will call you.", sender=sender)
        assert summarised_chat in {r["session_id"] for r in periodic.find_chats_needing_summary()}

    def test_skipped_then_real_message_triggers_after_cursor(self, summarised_chat, json_llm):
        _insert_message(summarised_chat, timedelta(minutes=5), content="thanks")
        periodic.periodic_summary()
        assert json_llm["calls"] == []
        _insert_message(summarised_chat, timedelta(minutes=1), content="Actually, what are your hours?")
        result = periodic.periodic_summary()
        assert summarised_chat in {s["session_id"] for s in result["sessions"]}
        assert len(json_llm["calls"]) == 1

    def test_trivial_message_older_than_cursor_does_not_hide_new_real_one(self, summarised_chat):
        # Skipped earlier (cursor set), then a real message arrives: only the new one counts.
        _insert_message(summarised_chat, timedelta(minutes=5), content="ok")
        periodic.periodic_summary()
        _insert_message(summarised_chat, timedelta(seconds=5), content="One more question about delivery")
        assert summarised_chat in {r["session_id"] for r in periodic.find_chats_needing_summary()}


class TestSummaryUpdate:
    def test_new_message_makes_one_call_and_saves_summary_and_update(self, summarised_chat, json_llm, fake_slack):
        _insert_message(summarised_chat, timedelta(minutes=5), content="Can I book a demo for Friday?")
        _insert_tagged(summarised_chat, timedelta(minutes=4), "Booking you in.", sender="human")
        _insert_message(summarised_chat, timedelta(minutes=3), msg_type="ai", content="Great, noted.")
        result = periodic.periodic_summary()

        assert len(json_llm["calls"]) == 1
        prompt = json_llm["calls"][0]
        assert "old summary" in prompt
        assert "Visitor: Can I book a demo for Friday?" in prompt
        assert "Team member: Booking you in." in prompt
        assert "Agent: Great, noted." in prompt
        # Earlier lines come as context.
        assert "How much is the pro plan?" in prompt

        entry = {s["session_id"]: s for s in result["sessions"]}[summarised_chat]
        assert entry["summary"] == "Asked about pricing, then wants a demo."
        assert entry["update"] == "Now wants a demo on Friday."
        row = _chat_info_row(summarised_chat)
        assert row["summary"] == "Asked about pricing, then wants a demo."
        assert _checked_at(summarised_chat)[1] == "Now wants a demo on Friday."

    def test_slack_line_shows_update_for_later_summary_and_summary_for_first(self):
        from summary import slack

        later = {"session_id": "a", "summary": "Full.", "update": "Wants a demo.", "domain": "ACME", "name": "Ada"}
        first = {"session_id": "b", "summary": "Asked about pricing.", "domain": "ACME", "name": "Bo"}
        assert slack._conversation_line(later).endswith("ACME - Ada - Update: Wants a demo.")
        assert slack._conversation_line(first).endswith("ACME - Bo - Asked about pricing.")

    def test_bad_json_falls_back_to_plain_summary_without_update(self, summarised_chat, json_llm):
        json_llm["reply"] = "Visitor wants a demo."
        _insert_message(summarised_chat, timedelta(minutes=5), content="Can I book a demo?")
        result = periodic.periodic_summary()

        assert len(json_llm["calls"]) == 2  # the update attempt, then the plain summary
        entry = {s["session_id"]: s for s in result["sessions"]}[summarised_chat]
        assert entry["summary"] == "Visitor wants a demo."
        assert "update" not in entry
        assert _checked_at(summarised_chat)[1] is None

    def test_first_summary_is_unchanged(self, sessions, fake_llm):
        recent, _ = sessions
        result = periodic.periodic_summary()
        entry = {s["session_id"]: s for s in result["sessions"]}[recent]
        assert entry["summary"] == "Visitor asked about pricing."
        assert "update" not in entry
        assert "Previous summary" not in fake_llm[0]

    def test_unsent_update_is_resent_as_an_update(self, summarised_chat, json_llm, monkeypatch):
        def boom(result):
            raise RuntimeError("webhook 500")

        monkeypatch.setattr(periodic, "send_summaries_to_slack", boom)
        _insert_message(summarised_chat, timedelta(minutes=5), content="Can I book a demo?")
        periodic.periodic_summary()
        monkeypatch.setattr(periodic, "send_summaries_to_slack", lambda result: {"sent": 1})
        second = periodic.periodic_summary()
        entry = {s["session_id"]: s for s in second["sessions"]}[summarised_chat]
        assert entry["resent"] is True
        assert entry["update"] == "Now wants a demo on Friday."


class TestParseSummaryUpdate:
    def test_reads_json_inside_a_code_fence(self):
        text = '```json\n{"summary": "A  b.", "update": "New  thing."}\n```'
        assert periodic.parse_summary_update(text) == ("A b.", "New thing.")

    @pytest.mark.parametrize("text", ["plain words", "{bad json}", '{"update": "x"}', '{"summary": ""}', "[1]"])
    def test_rejects_other_replies(self, text):
        assert periodic.parse_summary_update(text) is None

    def test_missing_update_is_empty_and_long_update_is_clipped(self):
        assert periodic.parse_summary_update('{"summary": "S."}') == ("S.", "")
        _, update = periodic.parse_summary_update('{"summary": "S.", "update": "%s"}' % ("w" * 500))
        assert len(update) == periodic.UPDATE_LIMIT


def _classification_of(session_id):
    with db_pool.get_connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT is_enquiry, enquiry_source, enquiry_state, state_source, action_needed, classified_at, "
                "summary, summary_notified_at FROM chat_info WHERE session_id = %s;",
                (session_id,),
            )
            return cur.fetchone()


def _events(session_id):
    with db_pool.get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT kind, from_value, to_value FROM enquiry_events WHERE session_id = %s ORDER BY id", (session_id,)
        )
        return cur.fetchall()


FIRST_JSON = (
    '{"summary": "Asked the price of the pro plan.", "is_enquiry": true, "state": "open", '
    '"action": "Send the quote for 5 users"}'
)


class TestClassificationInTheSummaryCall:
    def test_first_summary_is_one_call_and_saves_the_classification(self, sessions, json_llm, fake_slack):
        json_llm["reply"] = FIRST_JSON
        recent, _ = sessions
        result = periodic.periodic_summary()

        assert len(json_llm["calls"]) == 1
        entry = {s["session_id"]: s for s in result["sessions"]}[recent]
        assert entry["summary"] == "Asked the price of the pro plan." and "update" not in entry
        row = _classification_of(recent)
        assert (row["is_enquiry"], row["enquiry_source"], row["enquiry_state"]) == (True, "ai", "open")
        assert row["action_needed"] == "Send the quote for 5 users" and row["classified_at"] is not None
        # Slack gets what it always got: the summary
        assert fake_slack[0]["sessions"][0]["summary"] == "Asked the price of the pro plan."

    def test_an_update_classifies_too_and_the_ai_may_close_but_not_a_manual_state(self, summarised_chat, json_llm):
        json_llm["reply"] = (
            '{"summary": "Asked the price.", "update": "Said thanks.", "is_enquiry": true, '
            '"state": "closed", "action": ""}'
        )
        _insert_message(summarised_chat, timedelta(minutes=5), content="Great, that answers it, I will buy online")
        periodic.periodic_summary()
        row = _classification_of(summarised_chat)
        assert (row["enquiry_state"], row["state_source"], row["is_enquiry"]) == ("closed", "ai", True)
        assert _events(summarised_chat) == [("enquiry", None, "true"), ("state", "open", "closed")]

        with db_pool.get_connection() as conn:
            conn.execute(
                "UPDATE chat_info SET enquiry_state = 'open', state_source = 'manual' WHERE session_id = %s",
                (summarised_chat,),
            )
        _insert_message(summarised_chat, timedelta(minutes=1), content="Actually one more question about warranty")
        periodic.periodic_summary()
        assert _classification_of(summarised_chat)["enquiry_state"] == "open"

    def test_plain_text_reply_keeps_todays_behaviour_and_classifies_nothing(self, sessions, fake_llm):
        recent, _ = sessions
        periodic.periodic_summary()
        row = _classification_of(recent)
        assert row["summary"] == "Visitor asked about pricing."
        assert row["is_enquiry"] is None and row["classified_at"] is None

    def test_a_broken_json_reply_is_not_saved_as_the_summary(self, sessions, json_llm):
        json_llm["reply"] = '{"summary": "Asked the pri'
        recent, _ = sessions
        result = periodic.periodic_summary()
        assert _classification_of(recent)["summary"] is None
        assert "error" in {s["session_id"]: s for s in result["sessions"]}[recent]

    def test_unusable_fields_are_dropped_not_guessed(self):
        analysis = periodic.parse_analysis('{"summary": "S.", "is_enquiry": "yes", "state": "maybe", "action": ["x"]}')
        assert analysis.summary == "S." and analysis.classification is None
        long_action = "w " * 100
        analysis = periodic.parse_analysis(
            '{"summary": "S.", "is_enquiry": false, "state": " Closed ", "action": "%s"}' % long_action
        )
        assert analysis.classification.is_enquiry is False and analysis.classification.state == "closed"
        assert len(analysis.classification.action) == 120


class TestClassifyingOlderChats:
    @pytest.fixture
    def old_chats(self, monkeypatch):
        """Chats from before enquiries: a summary already sent to Slack, never classified."""
        monkeypatch.setattr(periodic, "CLASSIFY_BATCH", 20)
        made = []
        for _ in range(3):
            sid = str(uuid.uuid4())
            _insert_message(sid, timedelta(days=60), content="What does it cost?")
            _mark_summarised(sid, timedelta(days=59))
            made.append(sid)
        yield made
        _cleanup(made)

    def test_old_chats_are_classified_with_one_call_each_and_nothing_goes_to_slack(
        self, old_chats, json_llm, fake_slack
    ):
        json_llm["reply"] = FIRST_JSON
        result = periodic.periodic_summary()

        assert result["classified_count"] >= 3
        assert sum(1 for c in json_llm["calls"] if "What does it cost?" in c) == 3
        for sid in old_chats:
            row = _classification_of(sid)
            assert row["is_enquiry"] is True and row["classified_at"] is not None
            assert row["summary"] == "Asked the price of the pro plan."
            assert row["summary_notified_at"] is not None  # still stamped as sent: no Slack post
        mine = set(old_chats)
        assert mine.isdisjoint({s["session_id"] for s in result["sessions"]})
        assert mine.isdisjoint({s["session_id"] for call in fake_slack for s in call["sessions"]})
        # the next run finds nothing more to classify
        json_llm["calls"].clear()
        periodic.periodic_summary()
        assert not [c for c in json_llm["calls"] if "What does it cost?" in c]

    def test_the_batch_limits_one_run(self, old_chats, json_llm, monkeypatch):
        json_llm["reply"] = FIRST_JSON
        monkeypatch.setattr(periodic, "CLASSIFY_BATCH", 2)
        assert periodic.classify_existing([]) == 2

    def test_an_unreadable_reply_is_marked_looked_at_and_a_failure_is_retried(self, old_chats, json_llm, monkeypatch):
        json_llm["reply"] = "not json at all"
        keep = old_chats[0]
        monkeypatch.setattr(periodic.enquiry_repository, "find_unclassified", lambda n, ex: [{"session_id": keep}])
        assert periodic.classify_existing([]) == 0
        row = _classification_of(keep)
        assert row["classified_at"] is not None and row["is_enquiry"] is None and row["summary"] == "old summary"

        again = old_chats[1]
        monkeypatch.setattr(periodic.enquiry_repository, "find_unclassified", lambda n, ex: [{"session_id": again}])

        def boom(*args, **kwargs):
            raise RuntimeError("router0 down")

        monkeypatch.setattr(periodic, "analyse_conversation", boom)
        assert periodic.classify_existing([]) == 0
        assert _classification_of(again)["classified_at"] is None

    def test_chats_summarised_in_this_run_are_left_out(self, old_chats, json_llm):
        json_llm["reply"] = FIRST_JSON
        periodic.classify_existing(old_chats)
        assert all(_classification_of(sid)["classified_at"] is None for sid in old_chats)
