"""inbox.alerts: both Slack destinations, throttling, masking, escaping, the chat link, and never raising."""

import pytest

from core import config, throttle
from inbox import alerts
from mcp_server import links
from summary import slack
from tenancy import repository as tenancy_repository
from tenancy import slack_settings

TENANT_URL = "https://hooks.slack.com/services/T/tenant"
GLOBAL_URL = "https://hooks.slack.com/services/T/global"


@pytest.fixture
def env(monkeypatch):
    """HTTP post and the throttle store stubbed; a tenant webhook and the global one set."""
    state = {"posts": [], "tenant_url": TENANT_URL, "claims": {}, "fail": False}

    def post(payload, webhook_url=None):
        if state["fail"]:
            raise RuntimeError("Slack webhook returned 500: boom")
        state["posts"].append((webhook_url, payload))

    def claim(key, interval=3600):
        state["claims"].setdefault(key, []).append(interval)
        return len(state["claims"][key]) == 1

    def routes(keys):
        return {k: (7, "enc", None) for k in keys} if state["tenant_url"] else {}

    monkeypatch.setattr(slack, "post_to_slack", post)
    monkeypatch.setattr(throttle, "claim", claim)
    monkeypatch.setattr(tenancy_repository, "slack_routes", routes)
    monkeypatch.setattr(slack_settings, "webhook_for", lambda tenant_id: state["tenant_url"])
    monkeypatch.setattr(config, "SLACK_WEBHOOK_URL", GLOBAL_URL)
    monkeypatch.setattr(config, "APP_ENV", "staging")
    monkeypatch.setattr(links, "base_url", lambda: "https://chat.example.com")
    return state


CONV = {"id": 42, "domain_key": "smalltech", "contact_name": "Asha", "wa_id": "919812347890", "tenant_id": 7}


def test_person_requested_posts_to_tenant_and_global_with_exact_text(env):
    assert alerts.person_requested(CONV, "can I talk to someone?") is True
    assert [u for u, _ in env["posts"]] == [TENANT_URL, GLOBAL_URL]
    text = env["posts"][0][1]["text"]
    assert text == (
        "<!channel> *[Staging]* *Customer asked for a person* - SMALLTECH (WhatsApp, Asha, ...7890): "
        '"can I talk to someone?" - <https://chat.example.com/dashboard/inbox/?c=42|Open the chat>'
    )
    assert env["posts"][0][1]["username"] == slack.SENDER
    assert env["claims"] == {"inbox-person:42": [1800]}


def test_customer_waiting_uses_its_own_key_and_window(env):
    assert alerts.customer_waiting(CONV, "hello?") is True
    assert env["claims"] == {"inbox-waiting:42": [900]}
    assert "*Customer is waiting for a reply*" in env["posts"][0][1]["text"]


def test_no_tenant_webhook_posts_to_global_only(env):
    env["tenant_url"] = None
    assert alerts.person_requested(CONV, "hi") is True
    assert [u for u, _ in env["posts"]] == [GLOBAL_URL]


def test_equal_urls_are_posted_once(env):
    env["tenant_url"] = GLOBAL_URL
    assert alerts.person_requested(CONV, "hi") is True
    assert [u for u, _ in env["posts"]] == [GLOBAL_URL]


def test_tenant_off_or_unset_means_global_only(env, monkeypatch):
    # slack_routes leaves out tenants whose Slack is off.
    monkeypatch.setattr(tenancy_repository, "slack_routes", lambda keys: {})
    assert alerts.customer_waiting(CONV, "hi") is True
    assert [u for u, _ in env["posts"]] == [GLOBAL_URL]


def test_tenant_only_when_global_unset(env, monkeypatch):
    monkeypatch.setattr(config, "SLACK_WEBHOOK_URL", "")
    assert alerts.person_requested(CONV, "hi") is True
    assert [u for u, _ in env["posts"]] == [TENANT_URL]


def test_no_destination_posts_nothing_and_does_not_burn_the_window(env, monkeypatch):
    env["tenant_url"] = None
    monkeypatch.setattr(config, "SLACK_WEBHOOK_URL", "")
    assert alerts.person_requested(CONV, "hi") is False
    assert env["posts"] == [] and env["claims"] == {}


def test_second_call_within_the_window_posts_nothing(env):
    assert alerts.person_requested(CONV, "one") is True
    n = len(env["posts"])
    assert alerts.person_requested(CONV, "two") is False
    assert len(env["posts"]) == n


def test_throttle_is_per_conversation_and_per_kind(env):
    assert alerts.person_requested(CONV, "a") is True
    assert alerts.person_requested({**CONV, "id": 43}, "a") is True
    assert alerts.customer_waiting(CONV, "a") is True


def test_number_is_masked_to_the_last_four_digits(env):
    alerts.person_requested({**CONV, "wa_id": "+91 98123 47890"}, "hi")
    text = env["posts"][0][1]["text"]
    assert "...7890" in text and "9812347890" not in text and "919812" not in text


def test_markup_in_name_and_text_is_escaped(env):
    alerts.person_requested({**CONV, "contact_name": "A<b>&Co"}, "<!channel> a & b > c")
    text = env["posts"][0][1]["text"]
    assert "A&lt;b&gt;&amp;Co" in text
    assert '"&lt;!channel&gt; a &amp; b &gt; c"' in text
    assert text.count("<!channel>") == 1 and text.startswith("<!channel> ")  # only our own tag


def test_customer_text_is_clipped_to_200_characters(env):
    alerts.person_requested(CONV, "x" * 500)
    text = env["posts"][0][1]["text"]
    assert "x" * 199 + "…" in text and "x" * 200 not in text


def test_link_omitted_without_a_base_url(env, monkeypatch):
    monkeypatch.setattr(links, "base_url", lambda: None)
    assert alerts.conversation_url(42) is None
    alerts.person_requested(CONV, "hi")
    text = env["posts"][0][1]["text"]
    assert "Open the chat" not in text and "<https" not in text


def test_conversation_url(env):
    assert alerts.conversation_url(42) == "https://chat.example.com/dashboard/inbox/?c=42"


def test_production_has_no_environment_label(env, monkeypatch):
    monkeypatch.setattr(config, "APP_ENV", "production")
    alerts.person_requested(CONV, "hi")
    assert env["posts"][0][1]["text"].startswith("<!channel> *Customer asked for a person*")


def test_http_error_does_not_raise_and_does_not_log_the_url(env, caplog):
    env["fail"] = True
    with caplog.at_level("DEBUG"):
        assert alerts.person_requested(CONV, "hi") is False
    assert "hooks.slack.com" not in caplog.text and "boom" not in caplog.text


def test_one_failing_destination_does_not_stop_the_other(env, monkeypatch):
    calls = []

    def post(payload, webhook_url=None):
        calls.append(webhook_url)
        if webhook_url == TENANT_URL:
            raise RuntimeError("down")

    monkeypatch.setattr(slack, "post_to_slack", post)
    assert alerts.person_requested(CONV, "hi") is True
    assert calls == [TENANT_URL, GLOBAL_URL]


def test_lookup_errors_never_raise(env, monkeypatch):
    def broken(keys):
        raise RuntimeError("db down")

    monkeypatch.setattr(tenancy_repository, "slack_routes", broken)
    assert alerts.person_requested(CONV, "hi") is True  # global still receives it
    assert [u for u, _ in env["posts"]] == [GLOBAL_URL]


WEB = {"id": 43, "domain_key": "smalltech", "contact_name": "Asha", "channel": "web", "wa_id": None}


def test_alert_names_the_real_channel(env):
    alerts.person_requested(WEB, "hi")
    alerts.person_requested({**CONV, "id": 44, "channel": "whatsapp"}, "hi")
    web_text, wa_text = env["posts"][0][1]["text"], env["posts"][2][1]["text"]
    assert "(Website, Asha)" in web_text and "WhatsApp" not in web_text and "..." not in web_text
    assert "(WhatsApp, Asha, ...7890)" in wa_text


def test_website_chat_with_a_known_number_shows_the_last_digits(env):
    alerts.person_requested({**WEB, "wa_id": "919812347890"}, "hi")
    assert "(Website, Asha, ...7890)" in env["posts"][0][1]["text"]


def test_reminder_tags_the_channel_has_its_own_headline_and_is_not_throttled_here(env):
    assert alerts.person_reminder(CONV, "still there?") is True
    assert alerts.person_reminder(CONV, "still there?") is True  # once per request is the database's claim
    text = env["posts"][0][1]["text"]
    assert text.startswith("<!channel> *[Staging]* *Still waiting for a person (2 min)*")
    assert "SMALLTECH (WhatsApp, Asha, ...7890)" in text and "/dashboard/inbox/?c=42" in text
    assert env["claims"] == {}


def test_reminder_headline_follows_the_configured_delay(env, monkeypatch):
    monkeypatch.setattr(config, "PERSON_REMINDER_SECONDS", 90)
    alerts.person_reminder(CONV, "x")
    assert "Still waiting for a person (90 s)" in env["posts"][0][1]["text"]


def test_waiting_alert_does_not_tag_the_channel(env):
    alerts.customer_waiting(CONV, "hi")
    assert "<!channel>" not in env["posts"][0][1]["text"]
