"""A customer wrote again on a closed or archived enquiry: it reopens (even when a person closed it)."""

from enquiries.trivial import TRIVIAL_MESSAGE_PATTERN

REOPEN_SQL = """
    WITH old AS (
        SELECT session_id, enquiry_state FROM chat_info
        WHERE session_id = %(session)s AND enquiry_state IN ('closed', 'archived') AND deleted_at IS NULL
          AND COALESCE(%(text)s::text, '') !~* %(trivial)s
        FOR UPDATE
    ), upd AS (
        UPDATE chat_info ci SET enquiry_state = 'open', state_source = 'rule'
        FROM old WHERE ci.session_id = old.session_id
        RETURNING ci.session_id
    )
    INSERT INTO enquiry_events (session_id, kind, from_value, to_value)
    SELECT old.session_id, 'reopened', old.enquiry_state, 'open' FROM old JOIN upd USING (session_id)
"""


def reopen_on_message(cur, session_id: str, text: str | None) -> None:
    """Reopen the chat's enquiry when it is closed or archived and the customer's message says something (a
    greeting, thanks or an acknowledgement does not). One statement, on the caller's cursor and transaction; the
    chat itself comes back from the archive by the inbox's own rule. A message with no text (a photo) counts."""
    cur.execute(REOPEN_SQL, {"session": session_id, "text": text, "trivial": TRIVIAL_MESSAGE_PATTERN})
