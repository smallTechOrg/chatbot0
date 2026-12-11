"""Live check of the handover prompt: the bot keeps to a team member's price (real model, no WhatsApp send)."""

import uuid

from langchain_core.messages import AIMessage

from chat import handover
from chat.engine import draft_reply
from chat.history import get_session_history


def test_the_bot_repeats_the_team_members_price_not_its_own_earlier_words():
    session_id = str(uuid.uuid4())
    history = get_session_history(session_id)
    try:
        history.add_user_message("Hi, how much is the premium plan?")
        history.add_ai_message("The premium plan is 999 rupees a month.")
        history.add_user_message("That is a bit high. Can you do better?")
        history.add_messages(
            [
                AIMessage(
                    content="Hi, this is Asha. I can offer the premium plan for 750 rupees a month, this week only.",
                    additional_kwargs=handover.tag("human", {"id": 1, "display_name": "Asha"}),
                )
            ]
        )
        question = "So what was the price again?"
        history.add_user_message(question)
        reply = draft_reply(session_id, "sales", "LIVE_HANDOVER_TEST", question)
    finally:
        history.clear()
    assert "750" in reply, reply
    assert not reply.lstrip().startswith("[Team member"), reply
