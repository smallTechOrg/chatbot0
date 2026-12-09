"""Plain-words hints for Meta's send errors (the single source: whatsapp.input.SEND_HINTS)."""

import pytest

from whatsapp.input import SEND_HINTS

NEW_CODES = [131026, 131047, 131049, 131051, 132000, 132001, 132005, 132007, 132012, 132015, 132016]


@pytest.mark.parametrize("code", NEW_CODES)
def test_every_code_has_a_plain_sentence_without_jargon(code):
    hint = SEND_HINTS[code]
    assert hint.endswith(".") and len(hint) > 40
    assert str(code) not in hint


def test_marketing_limit_hint_text():
    assert SEND_HINTS[131049] == (
        "Meta did not deliver this marketing message: it limits how many marketing messages a person gets. "
        "It usually works once the customer has written to you in the last 24 hours, or with a Utility template."
    )


def test_not_on_whatsapp_hint_text():
    assert SEND_HINTS[131026] == (
        "This number cannot receive the message: it is probably not on WhatsApp, or the person has not accepted "
        "WhatsApp's terms / uses an old app version."
    )


def test_window_closed_hint_says_only_a_template_can_be_sent():
    assert "24-hour window is closed" in SEND_HINTS[131047] and "template" in SEND_HINTS[131047]


def test_existing_hints_are_kept():
    assert 131030 in SEND_HINTS and 190 in SEND_HINTS


def test_the_hint_is_read_at_read_time_from_a_stored_code(inbox_world):
    """A webhook `failed` status stores the code; the thread shows the hint derived from it."""
    import uuid

    from inbox import repository as repo
    from inbox.service import SEND_HINTS as used

    assert used is SEND_HINTS
    tenant = inbox_world.tenant("hint")
    conn = inbox_world.connection(tenant["key"])
    conv = inbox_world.conversation(conn)
    wamid = f"wamid.{uuid.uuid4().hex}"
    repo.record_template(conv["id"], None, "x", "t", "en", True, wamid, None, None)
    assert repo.apply_status(wamid, "failed", "Marketing limit (code 131049)", 131049)
    stored = next(m for m in repo.thread(conv["id"], None, 10) if m["wa_message_id"] == wamid)
    assert stored["error_code"] == 131049 and SEND_HINTS[stored["error_code"]]
