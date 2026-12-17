"""
Periodic summary of chat activity: find chats that need a summary, summarise
each with the LLM, save it on chat_info (summary, summary_generated_at,
summary_notified_at), and post to Slack, resending until Slack has it.
"""

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from langchain_core.messages import HumanMessage
from psycopg import sql
from psycopg.rows import dict_row

from chat.handover import TEAM_SENDERS
from core import config
from core.db_pool import with_connection
from core.llm import get_chat_model
from core.paths import PROMPTS_DIR
from enquiries import repository as enquiry_repository
from enquiries.rules import Classification, clean_action
from enquiries.trivial import TRIVIAL_MESSAGE_PATTERN
from summary.slack import send_summaries_to_slack
from summary.tenant_slack import send_tenant_summaries

logger = logging.getLogger(__name__)

# How far back find_chats_needing_summary() looks (SUMMARY_WINDOW_DAYS in .env).
SUMMARY_WINDOW = timedelta(days=config.SUMMARY_WINDOW_DAYS)

# Prompt template for the summary; {conversation} is replaced with the transcript.
SUMMARY_PROMPT_FILE = PROMPTS_DIR / "summary_prompt.txt"

# Prompt for a chat that already has a summary: one call returns the refreshed summary and a one-line update.
SUMMARY_UPDATE_PROMPT_FILE = PROMPTS_DIR / "summary_update_prompt.txt"

# How many messages before the new ones the update prompt sees, for context only.
UPDATE_CONTEXT_MESSAGES = 6
# Longest update line kept, in characters.
UPDATE_LIMIT = 200

# How many chats from before enquiries one run classifies (newest first). They cost one LLM call each and post
# nothing to Slack.
CLASSIFY_BATCH = config.SUMMARY_CLASSIFY_BATCH

# An enquiry with no activity for this many days and nothing to do is archived.
ARCHIVE_AFTER_DAYS = 30

# Saved as the summary of a session where the visitor wrote nothing. Shown on
# the dashboard, not sent to Slack.
SILENT_SUMMARY = "Opened the chat but did not write anything."

# Longest transcript sent to the LLM, in characters. Keeps a very long chat
# inside the model's context; the summary then covers the most recent part.
MAX_TRANSCRIPT_CHARS = 20_000


def periodic_summary() -> dict[str, Any]:
    """
    Summarise chats that need it and save each summary, add saved summaries
    that never reached Slack, post all to Slack, and mark the sent ones as
    notified. One failing session or a Slack failure does not stop the run.
    """
    # When this run happened, in the timezone the Slack message is read in.
    run_at = datetime.now(ZoneInfo(config.PERIODIC_SUMMARY_TIMEZONE))

    candidates = find_summary_candidates()
    sessions = [c for c in candidates if c["triggered"]]
    # Chats with only bot messages or greetings since their summary: nothing to say, so move their cursor.
    skipped = {c["session_id"]: c["last_message"] for c in candidates if not c["triggered"]}
    if skipped:
        try:
            mark_summary_checked(skipped)
        except Exception as exc:
            logger.exception(f"[PERIODIC_SUMMARY] could not move the cursor of skipped chats: {exc}")
    logger.info(f"[PERIODIC_SUMMARY] {len(sessions)} session(s) waiting for a summary, {len(skipped)} skipped")

    # One database call at a time, so pooled connections are never nested.
    for session in sessions:
        session_id = session["session_id"]
        try:
            session["conversation"] = fetch_full_conversation_history(session_id)
            logger.info(
                f"[PERIODIC_SUMMARY] session {session_id}: "
                f"{len(session['conversation'])} message(s) in full conversation"
            )

            update, classification = None, None
            if is_silent(session["conversation"]):
                session["silent"] = True
                summary = SILENT_SUMMARY
            else:
                try:
                    analysis = analyse_conversation(
                        session["conversation"], session.get("previous_summary"), session.get("previous_generated_at")
                    )
                except Exception as exc:
                    session["llm_error"] = extract_llm_error_reason(exc)
                    raise
                summary, update, classification = analysis.summary, analysis.update, analysis.classification
            save_summary(session_id, summary, update, classification)
            session["summary"] = summary
            if update:
                session["update"] = update
        except Exception as exc:
            logger.exception(f"[PERIODIC_SUMMARY] session {session_id} failed: {exc}")
            session["error"] = str(exc)

    # Pass two: summaries saved earlier that never reached Slack. A session
    # pass one touched this run is skipped: it either has a fresher summary
    # already in the list, or it failed and keeps its old row for next time.
    resent: list[dict[str, Any]] = []
    try:
        handled = {s["session_id"] for s in sessions}
        for row in find_unnotified_summaries():
            if row["session_id"] in handled:
                continue
            entry: dict[str, Any] = {
                "session_id": row["session_id"],
                "summary": row["summary"],
                "first_message": row["first_message"],
                "domain": row["domain"],
                "channel": row.get("channel", "web"),
                "name": row["name"],
                "resent": True,
            }
            if row["summary_update"]:
                entry["update"] = row["summary_update"]
            if row["summary"] == SILENT_SUMMARY:
                # A silent session whose stamp failed. Still not for Slack.
                entry["silent"] = True
            resent.append(entry)
    except Exception as exc:
        logger.exception(f"[PERIODIC_SUMMARY] could not look up unsent summaries: {exc}")
    logger.info(f"[PERIODIC_SUMMARY] {len(resent)} saved summary(ies) waiting to be resent")

    all_sessions = sessions + resent
    result = {
        "run_at": run_at,
        "session_count": len(sessions),
        "summarised_count": sum(1 for s in sessions if "summary" in s),
        "llm_failed_count": sum(1 for s in sessions if "llm_error" in s),
        "silent_count": sum(1 for s in sessions if s.get("silent")),
        "resent_count": len(resent),
        "sessions": all_sessions,
    }

    try:
        result["slack"] = send_summaries_to_slack(result)
    except Exception as exc:
        logger.exception(f"[PERIODIC_SUMMARY] Slack delivery failed: {exc}")
        result["slack"] = {"sent": 0, "error": str(exc)}

    # Each tenant's own channel gets its own leads' new summaries. Best effort: it never changes what is stamped.
    result["tenant_slack"] = send_tenant_summaries(result)

    # Silent sessions are always stamped; others only once Slack accepted them.
    # Failed sessions have no summary, so they are retried next run.
    to_stamp = [s["session_id"] for s in all_sessions if "summary" in s and s.get("silent")]
    if result["slack"].get("sent", 0) > 0:
        to_stamp += [s["session_id"] for s in all_sessions if "summary" in s and not s.get("silent")]
    result["notified_count"] = 0
    if to_stamp:
        try:
            result["notified_count"] = mark_summaries_notified(to_stamp)
        except Exception as exc:
            logger.exception(f"[PERIODIC_SUMMARY] could not mark sessions as notified: {exc}")

    # Enquiries: classify older chats (no Slack), then archive the ones that went quiet. Neither stops the run.
    result["classified_count"] = classify_existing(exclude=[s["session_id"] for s in all_sessions])
    try:
        result["archived_count"] = enquiry_repository.archive_quiet(ARCHIVE_AFTER_DAYS)
    except Exception as exc:
        logger.exception(f"[PERIODIC_SUMMARY] could not archive quiet enquiries: {exc}")
        result["archived_count"] = 0

    return result


def find_chats_needing_summary(window: timedelta = SUMMARY_WINDOW) -> list[dict[str, Any]]:
    """
    Chats that need a (new) summary: no summary yet, or a new non-trivial customer message or a new team message
    since the last one. See find_summary_candidates() for the rows.
    """
    return [row for row in find_summary_candidates(window) if row["triggered"]]


@with_connection
def find_summary_candidates(conn, window: timedelta = SUMMARY_WINDOW) -> list[dict[str, Any]]:
    """
    Return one row per chat with a message in *window* that has no summary yet or got messages after the later of
    its summary (summary_generated_at) and its last skip (summary_checked_at), joined with its chat_info details
    (domain, name, email, status, ...). Newest first.

    `triggered` says whether the chat needs a summary: it has none yet, or a message after that point is a
    non-trivial customer message or a team message (an AI message tagged chatbot0_sender human or template). Bot
    messages and greetings or thanks do not trigger. The rows that are not triggered are only there so the caller can
    move their cursor with mark_summary_checked(). `previous_summary` and `previous_generated_at` come from
    chat_info.

    Only chats that already have a chat_info row, which the chat API creates when the visitor writes. A session
    holding only the greeting saved by /history has no row and is not a lead, so it is skipped.
    """
    query = sql.SQL(
        """
        SELECT
            h.session_id::text                  AS session_id,
            ci.domain                           AS domain,
            COALESCE(ci.channel, 'web')         AS channel,
            COALESCE(ci.contact_name, '')       AS name,
            COALESCE(ci.email, '')              AS email,
            ci.request_type                     AS request_type,
            COALESCE(ci.status, 'OPEN')         AS status,
            ci.created_at                       AS created_at,
            ci.summary                          AS previous_summary,
            ci.summary_generated_at             AS previous_generated_at,
            COUNT(*)                            AS message_count,
            MIN(h.created_at)                   AS first_message,
            MAX(h.created_at)                   AS last_message,
            (ci.summary IS NULL OR COALESCE(BOOL_OR(
                h.created_at > GREATEST(ci.summary_generated_at, ci.summary_checked_at)
                AND (
                    (h.message->>'type' = 'human'
                     AND COALESCE(h.message->'data'->>'content', '') !~* %(trivial)s)
                    OR (h.message->>'type' = 'ai'
                        AND COALESCE(h.message->'data'->'additional_kwargs'->>'chatbot0_sender', '')
                            IN ('human', 'template'))
                )
            ), FALSE))                          AS triggered
        FROM {table} h
        JOIN chat_info ci ON ci.session_id = h.session_id::text
        WHERE h.created_at >= NOW() - %(window)s::interval AND ci.deleted_at IS NULL
        GROUP BY
            h.session_id, ci.domain, ci.channel, ci.contact_name, ci.email, ci.request_type,
            ci.status, ci.created_at, ci.summary, ci.summary_generated_at, ci.summary_checked_at
        HAVING ci.summary IS NULL
            OR MAX(h.created_at) > GREATEST(ci.summary_generated_at, ci.summary_checked_at)
        ORDER BY last_message DESC;
        """
    ).format(table=sql.Identifier(config.table_name))
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(query, {"window": window, "trivial": TRIVIAL_MESSAGE_PATTERN})
        return cur.fetchall()


@with_connection
def mark_summary_checked(conn, checked: dict[str, datetime]) -> int:
    """
    Move the cursor of chats that were looked at and skipped: summary_checked_at = the time of their last message
    seen, so the next run only looks at newer ones. Returns the number of rows updated.
    """
    if not checked:
        return 0
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE chat_info ci
            SET summary_checked_at = v.checked_at
            FROM unnest(%s::text[], %s::timestamptz[]) AS v(session_id, checked_at)
            WHERE ci.session_id = v.session_id;
            """,
            (list(checked), list(checked.values())),
        )
        return cur.rowcount


@with_connection
def fetch_full_conversation_history(conn, session_id: str) -> list[dict[str, str]]:
    """
    Return every message of one session (not just the window), oldest first,
    as {"type": "human" | "ai", "content": "...", "created_at": ..., "sender": "human" | "template" | ""}.
    `sender` is the chatbot0_sender tag: set on AI messages a person wrote. Unknown session gives [].
    """
    query = sql.SQL(
        """
        SELECT
            message->>'type'                               AS type,
            COALESCE(message->'data'->>'content', '')      AS content,
            created_at                                     AS created_at,
            COALESCE(message->'data'->'additional_kwargs'->>'chatbot0_sender', '') AS sender
        FROM {table}
        WHERE session_id = %(session_id)s::uuid
        ORDER BY created_at, id;
        """
    ).format(table=sql.Identifier(config.table_name))
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(query, {"session_id": session_id})
        return cur.fetchall()


def _format_conversation_transcript(conversation: list[dict[str, str]]) -> str:
    """Render the messages as 'Visitor: ...' / 'Agent: ...' / 'Team member: ...' lines."""
    lines = [f"{_label(m)}: {m['content']}" for m in conversation]
    transcript = "\n".join(lines)
    if len(transcript) > MAX_TRANSCRIPT_CHARS:
        transcript = "[earlier messages cut]\n" + transcript[-MAX_TRANSCRIPT_CHARS:]
    return transcript


def _label(message: dict[str, Any]) -> str:
    if message["type"] == "human":
        return "Visitor"
    if message["type"] == "ai":
        return "Team member" if message.get("sender") in TEAM_SENDERS else "Agent"
    return message["type"]


def _fill(template: str, **values: str) -> str:
    """Put each {name} of *template* in one pass, so a value that contains '{other}' is left as it is."""
    return re.sub(r"\{(\w+)\}", lambda m: values.get(m.group(1), m.group(0)), template)


def _get_summary_prompt_template() -> str:
    return SUMMARY_PROMPT_FILE.read_text(encoding="utf-8")


def extract_llm_error_reason(exc: BaseException) -> str:
    """
    Short name of an LLM failure for Slack: the error code from the OpenAI-compatible
    ``exc.body`` router0 sends (e.g. rate_limit_exceeded), else the exception text or class name.
    """
    body = getattr(exc, "body", None)
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        code = error.get("code") or error.get("type") or error.get("message")
        if code:
            return str(code)
    return str(exc).strip() or type(exc).__name__


def is_silent(conversation: list[dict[str, str]]) -> bool:
    """True when the visitor never wrote: only agent messages, or none."""
    return not any(m["type"] == "human" for m in conversation)


@dataclass(frozen=True)
class Analysis:
    """What one LLM call says about a chat: the summary, the update line (later summaries only) and the enquiry
    classification (None when the reply was plain text or had none)."""

    summary: str
    update: str | None = None
    classification: Classification | None = None


def parse_analysis(text: str) -> Analysis | None:
    """
    Read the model's JSON reply: {"summary", "update", "is_enquiry", "state", "action"} (a code fence or words around
    it are tolerated). The update is clipped; classification fields that are not usable are left out. Returns None
    when it is not that JSON or the summary is empty.
    """
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    summary, update = data.get("summary"), data.get("update")
    if not isinstance(summary, str) or not summary.strip():
        return None
    update = " ".join(update.split()) if isinstance(update, str) else ""
    if len(update) > UPDATE_LIMIT:
        update = update[: UPDATE_LIMIT - 1] + "…"
    state = data.get("state")
    state = state.strip().lower() if isinstance(state, str) else None
    classification = Classification(
        is_enquiry=data["is_enquiry"] if isinstance(data.get("is_enquiry"), bool) else None,
        state=state if state in ("open", "closed") else None,
        action=clean_action(data.get("action")),
    )
    return Analysis(" ".join(summary.split()), update or None, None if classification.empty else classification)


def parse_summary_update(text: str) -> tuple[str, str] | None:
    """parse_analysis() as (summary, update); the update is "" when there is none."""
    analysis = parse_analysis(text)
    return None if analysis is None else (analysis.summary, analysis.update or "")


class UnreadableReply(ValueError):
    """The model's reply looks like JSON but is not the expected object, so it is not saved as a summary."""


def _plain_or_fail(text: str) -> Analysis:
    """A reply that is not the JSON: plain text is the summary itself; broken JSON must not be saved as one."""
    text = text.strip()
    if text.startswith(("{", "`")):
        raise UnreadableReply("the summary reply was not readable JSON")
    return Analysis(text)


def _full_analysis(conversation: list[dict[str, Any]]) -> Analysis:
    prompt = _fill(_get_summary_prompt_template(), conversation=_format_conversation_transcript(conversation))
    response = get_chat_model().invoke([HumanMessage(content=prompt)])
    parsed = parse_analysis(response.content)
    if parsed is None:
        return _plain_or_fail(response.content)
    return Analysis(parsed.summary, None, parsed.classification)


def analyse_conversation(
    conversation: list[dict[str, Any]], previous_summary: str | None = None, since: datetime | None = None
) -> Analysis:
    """
    One LLM call per chat. A chat with no summary yet gets a full one; a chat that has one gets the previous summary,
    the messages after *since* and a few before them, and returns the refreshed summary and a one-line update. Both
    also classify the chat (enquiry or not, open or closed, next action). When the update reply is not the expected
    JSON this falls back to a full summary (a second call). Raises if the LLM call fails.
    """
    if is_silent(conversation):
        # Only the intro message was shown. No need to spend an LLM call.
        return Analysis(SILENT_SUMMARY)
    if previous_summary and previous_summary != SILENT_SUMMARY and since:
        first_new = next(
            (i for i, m in enumerate(conversation) if m.get("created_at") and m["created_at"] > since), None
        )
        if first_new is not None:
            context = conversation[max(0, first_new - UPDATE_CONTEXT_MESSAGES) : first_new]
            prompt = _fill(
                SUMMARY_UPDATE_PROMPT_FILE.read_text(encoding="utf-8"),
                previous_summary=previous_summary,
                context=_format_conversation_transcript(context) or "(none)",
                new_messages=_format_conversation_transcript(conversation[first_new:]),
            )
            response = get_chat_model().invoke([HumanMessage(content=prompt)])
            parsed = parse_analysis(response.content)
            if parsed is not None:
                return parsed
            logger.warning("[PERIODIC_SUMMARY] update reply was not the expected JSON, making a plain summary")
    return _full_analysis(conversation)


def summarise_conversation(conversation: list[dict[str, str]]) -> str:
    """The summary text of one conversation (see analyse_conversation). Raises if the LLM call fails."""
    return analyse_conversation(conversation).summary


def summarise_update(
    conversation: list[dict[str, Any]], previous_summary: str, since: datetime
) -> tuple[str, str | None]:
    """The refreshed summary and the update line of a chat that has a summary (see analyse_conversation)."""
    analysis = analyse_conversation(conversation, previous_summary, since)
    return analysis.summary, analysis.update


@with_connection
def save_summary(
    conn, session_id: str, summary: str, update: str | None = None, classification: Classification | None = None
) -> None:
    """
    Set summary and summary_generated_at on the session's chat_info row, and the update line (cleared when there
    is none). The new summary has not been sent to Slack yet, so summary_notified_at is cleared. The classification,
    when there is one, is applied by the enquiry rules in the same transaction.
    Never creates the row: a chat_info row is a lead on the dashboard, and only the chat API makes one.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE chat_info
            SET summary = %s, summary_generated_at = NOW(), summary_notified_at = NULL,
                summary_update = %s,
                summary_update_at = CASE WHEN %s::text IS NULL THEN NULL ELSE NOW() END
            WHERE session_id = %s;
            """,
            (summary, update, update, session_id),
        )
        if classification is not None and not classification.empty:
            enquiry_repository.apply_classification(cur, session_id, classification)
    logger.info(f"[PERIODIC_SUMMARY] summary saved for session {session_id}")


@with_connection
def save_classified_summary(conn, session_id: str, summary: str, classification: Classification) -> None:
    """
    The classification pass: refresh the summary and classify, without queueing a Slack post. The update line stays;
    a chat that had no summary is stamped as sent (nobody is told about an old chat), one that had one keeps its stamp.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE chat_info
            SET summary_notified_at = CASE WHEN summary IS NULL THEN NOW() ELSE summary_notified_at END,
                summary = %s, summary_generated_at = NOW()
            WHERE session_id = %s;
            """,
            (summary, session_id),
        )
        enquiry_repository.apply_classification(cur, session_id, classification)


def classify_existing(exclude: list[str], batch: int | None = None) -> int:
    """
    Classify chats from before enquiries (classified_at NULL, a visitor wrote), newest first, at most *batch* a run
    (CLASSIFY_BATCH), with the same call that writes summaries. Posts nothing to Slack. A failing chat is logged and
    left for the next run; a reply that is not the JSON is marked as looked at, so it is not asked again. Returns how
    many were classified.
    """
    batch = CLASSIFY_BATCH if batch is None else batch
    if batch <= 0:
        return 0
    try:
        rows = enquiry_repository.find_unclassified(batch, exclude)
    except Exception as exc:
        logger.exception(f"[PERIODIC_SUMMARY] could not look up chats to classify: {exc}")
        return 0
    done, unreadable = 0, []
    for row in rows:
        session_id = row["session_id"]
        try:
            analysis = analyse_conversation(fetch_full_conversation_history(session_id))
            if analysis.classification is None:
                unreadable.append(session_id)
                continue
            save_classified_summary(session_id, analysis.summary, analysis.classification)
            done += 1
        except UnreadableReply:
            unreadable.append(session_id)
        except Exception as exc:
            logger.exception(f"[PERIODIC_SUMMARY] classifying session {session_id} failed: {exc}")
    if unreadable:
        try:
            enquiry_repository.mark_classified(unreadable)
        except Exception as exc:
            logger.exception(f"[PERIODIC_SUMMARY] could not mark chats as looked at: {exc}")
    logger.info(f"[PERIODIC_SUMMARY] classified {done} older chat(s), {len(unreadable)} unreadable")
    return done


@with_connection
def mark_summaries_notified(conn, session_ids: list[str]) -> int:
    """
    Set summary_notified_at = NOW() on the given sessions. Called after Slack
    accepted the message that carried their summaries. Returns the number of
    rows updated.
    """
    if not session_ids:
        return 0
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE chat_info
            SET summary_notified_at = NOW()
            WHERE session_id = ANY(%s::text[]);
            """,
            (list(session_ids),),
        )
        updated = cur.rowcount
    logger.info(f"[PERIODIC_SUMMARY] {updated} session(s) marked as notified")
    return updated


@with_connection
def find_unnotified_summaries(conn) -> list[dict[str, Any]]:
    """
    Return chats with a saved summary that was never sent to Slack
    (summary_notified_at IS NULL), newest first, with no time limit.
    """
    query = sql.SQL(
        """
        SELECT
            ci.session_id,
            COALESCE(ci.contact_name, '') AS name,
            ci.domain,
            COALESCE(ci.channel, 'web') AS channel,
            ci.summary,
            ci.summary_update,
            (SELECT MIN(h.created_at) FROM {table} h
             WHERE h.session_id::text = ci.session_id) AS first_message
        FROM chat_info ci
        WHERE ci.summary_notified_at IS NULL
          AND ci.summary IS NOT NULL
        ORDER BY ci.summary_generated_at DESC NULLS LAST;
        """
    ).format(table=sql.Identifier(config.table_name))
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(query)
        return cur.fetchall()


if __name__ == "__main__":
    import json

    logger.info(json.dumps(periodic_summary(), indent=2, default=str))
