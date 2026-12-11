"""
How the bot reads the words of a person from the business (a "team member") in a chat it shares with them.

A person's reply is stored in the bot's memory as an AI message tagged `chatbot0_sender` ("human" for a typed reply,
"template" for a template). The stored history is never changed. Only the copy given to the model is: those messages
get a label in front, and a fixed handover note is added to the system prompt, so the model knows they are not its
own words and that they take priority.
"""

import re
from pathlib import Path

from langchain_core.messages import AIMessage, BaseMessage

SENDER_KEY = "chatbot0_sender"
NAME_KEY = "sender_name"
TEAM_SENDERS = ("human", "template")

LABEL = "Team member"
NAME_LIMIT = 60

HANDOVER_NOTE = (
    (Path(__file__).resolve().parent.parent / "prompts" / "handover_note.txt").read_text(encoding="utf-8").strip()
)

_LEADING_LABEL = re.compile(rf"^\s*\[{LABEL}[^\]\n]*\]:?[ \t]*")


def tag(sender: str, user: dict | None = None) -> dict:
    """The `additional_kwargs` that mark an AI message as written by a person (or sent as a template by one)."""
    kwargs: dict = {SENDER_KEY: sender}
    if user:
        kwargs["user_id"] = user.get("id")
        if user.get("display_name"):  # the email is not given to the model
            kwargs[NAME_KEY] = user["display_name"]
    return kwargs


def is_team_message(message: BaseMessage) -> bool:
    return isinstance(message, AIMessage) and message.additional_kwargs.get(SENDER_KEY) in TEAM_SENDERS


def label_for(message: BaseMessage) -> str:
    """`[Team member Asha]: `, or `[Team member]: ` when the name is not known (older rows, system sends)."""
    name = re.sub(r"[\[\]\s]+", " ", str(message.additional_kwargs.get(NAME_KEY) or "")).strip()[:NAME_LIMIT].strip()
    return f"[{LABEL} {name}]: " if name else f"[{LABEL}]: "


def label_team_messages(history: list[BaseMessage]) -> list[BaseMessage]:
    """A copy of *history* where each person's message starts with its label. Other messages are the same objects."""
    labelled = []
    for message in history:
        if is_team_message(message) and isinstance(message.content, str):
            message = AIMessage(content=label_for(message) + message.content)
        labelled.append(message)
    return labelled


def has_team_message(history: list[BaseMessage]) -> bool:
    return any(is_team_message(m) for m in history)


def system_with_note(system: str, history: list[BaseMessage]) -> str:
    """The system prompt, with the handover note after it when the history holds a person's message."""
    return f"{system}\n\n{HANDOVER_NOTE}" if has_team_message(history) else system


def strip_label(reply: str) -> str:
    """Remove a label the model copied to the start of its reply."""
    while True:
        shorter = _LEADING_LABEL.sub("", reply, count=1)
        if shorter == reply:
            return reply
        reply = shorter
