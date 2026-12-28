"""Emoji (multi-byte, and sequences like flags or skin tones) must pass /chat input validation."""

from types import SimpleNamespace

from api.validators import validate_chat_user_input
from core.config import max_input_length


def _request(text):
    return SimpleNamespace(get_json=lambda: {"input": text})


def test_emoji_only_message_is_valid():
    assert validate_chat_user_input(_request("👍")).is_valid


def test_emoji_in_text_is_valid():
    assert validate_chat_user_input(_request("Thanks 🙏 see you 📅 ❤️ 👋🏽")).is_valid


def test_length_counts_characters_not_bytes():
    # 4-byte emoji: the limit is in characters, so a message at the limit still passes.
    assert validate_chat_user_input(_request("😀" * max_input_length)).is_valid
    assert not validate_chat_user_input(_request("😀" * (max_input_length + 1))).is_valid


def test_too_long_message_names_the_limit():
    result = validate_chat_user_input(_request("x" * (max_input_length + 1)))
    assert f"limit to {max_input_length} characters" in str(vars(result))
