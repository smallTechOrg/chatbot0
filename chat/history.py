"""Chat memory: per-session message history stored in Postgres, and the /history payload."""

from http import HTTPStatus

from langchain_core.messages import BaseMessage
from langchain_postgres import PostgresChatMessageHistory

from chat import handover
from chat.prompts import get_prompt
from core.config import table_name
from core.db_pool import run_with_retry

# PostgresChatMessageHistory.__init__ only checks that a connection is given.
# Each method below puts a pooled connection in place of this one.
_UNBOUND = object()


class PooledChatMessageHistory(PostgresChatMessageHistory):
    """
    Chat history that takes a connection from the pool for each operation. The
    parent class keeps one connection for the life of the object, which a pool
    cannot do.
    """

    def __init__(self, table: str, session_id: str) -> None:
        super().__init__(table, session_id, sync_connection=_UNBOUND)

    def _run(self, operation, label, autocommit=False):
        """
        Run one parent operation on a pooled connection, with retry. A retry
        can write a message two times, which is better than a failed request.
        `autocommit` for a read (no BEGIN / COMMIT round trips).
        """

        def with_connection(conn):
            self._connection = conn
            try:
                return operation()
            finally:
                self._connection = _UNBOUND

        return run_with_retry(with_connection, label=label, autocommit=autocommit)

    def get_messages(self) -> list[BaseMessage]:
        return self._run(super().get_messages, "chat history read", autocommit=True)

    def add_messages(self, messages) -> None:
        self._run(lambda: super(PooledChatMessageHistory, self).add_messages(messages), "chat history write")

    def clear(self) -> None:
        self._run(super().clear, "chat history clear")


def get_session_history(session_id):
    return PooledChatMessageHistory(table_name, session_id)


def first_name(name: object) -> str | None:
    """The first word of a person's name, for the visitor to see. An email address (no name set) gives None."""
    text = str(name or "").strip()
    if not text or "@" in text:
        return None
    return text.split()[0][:40]


def _message_mapping(messages, show_team: bool = False):
    """
    `type` ("human" / "ai") and `content` for every message. With *show_team* (the widget's /history), a message a
    person from the business wrote (tagged by chat/handover.py) also has `sender: "team"` and, when known, `name`
    (first name only): the widget shows it apart from the bot's.
    """
    mapped = []
    for msg in messages:
        item = {
            "type": msg.type,  # "human" or "ai"
            "content": msg.content,
        }
        if show_team and handover.is_team_message(msg):
            item["sender"] = "team"
            name = first_name(msg.additional_kwargs.get(handover.NAME_KEY))
            if name:
                item["name"] = name
        mapped.append(item)
    return mapped


def get_history(session_id: str, domain):
    """
    Get the chat history for a session_id as a list of dicts.

    Errors go to the caller. The endpoint makes the error response.
    """
    history = get_session_history(session_id)
    status = HTTPStatus.OK
    # Read one time. Each use of .messages goes to the database.
    messages = history.messages
    if not messages:
        # session exists
        first_message = get_prompt(domain, "sales", "intro-message")
        history.add_ai_message(first_message)
        messages = history.messages
        status = HTTPStatus.CREATED

    return {"session_id": session_id, "history": _message_mapping(messages, show_team=True)}, status


def read_history(session_id: str) -> list[dict[str, str]]:
    """The messages of a session, read-only. Unlike get_history it never adds the intro message."""
    return _message_mapping(get_session_history(session_id).get_messages())


def replace_last_ai_message(session_id: str, text: str) -> bool:
    """
    Change the text of the session's newest message when it is a bot reply (the website path stores the first draft,
    and a person request swaps it for the reply the visitor was actually shown). One short statement. False when the
    newest message is not a bot reply.
    """

    def update(conn) -> bool:
        cur = conn.execute(
            f"UPDATE {table_name} SET message = jsonb_set(message, '{{data,content}}', to_jsonb(%s::text)) "
            f"WHERE id = (SELECT id FROM {table_name} WHERE session_id = %s::uuid ORDER BY id DESC LIMIT 1) "
            "AND message->>'type' = 'ai'",
            (text, session_id),
        )
        return cur.rowcount == 1

    return run_with_retry(update, label="chat history replace last reply")


def remove_last_ai_message(session_id: str, text: str) -> bool:
    """
    Delete the session's newest bot reply when its text is *text*: the website path stores the reply while it is
    drafted, and a person who took over meanwhile means the visitor was never shown it. One short statement; False
    when the newest message is not that reply (nothing is deleted).
    """

    def delete(conn) -> bool:
        cur = conn.execute(
            f"DELETE FROM {table_name} WHERE id = (SELECT id FROM {table_name} WHERE session_id = %s::uuid "
            "ORDER BY id DESC LIMIT 1) AND message->>'type' = 'ai' AND message->'data'->>'content' = %s",
            (session_id, text),
        )
        return cur.rowcount == 1

    return run_with_retry(delete, label="chat history remove last reply")
