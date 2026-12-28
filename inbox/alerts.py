"""
Slack alerts for the inbox: a customer asked for a person (and, 2 minutes on, is still waiting), wrote while a human
has the chat, or the chat looks like a bot loop. The person request, its reminder and the bot loop tag @channel.
Each alert goes to the tenant's own webhook (when set and on) and to the global SLACK_WEBHOOK_URL, with a link
to the chat. Throttled per conversation. Never raises: a Slack problem must not fail the webhook flow.
"""

import logging
from typing import Any

from core import config, throttle
from mcp_server import links
from summary import slack
from tenancy import repository as tenancy_repository
from tenancy import slack_settings

logger = logging.getLogger(__name__)

PERSON_INTERVAL = 1800
WAITING_INTERVAL = 900
BOT_LOOP_INTERVAL = 1800
_TAG_CHANNEL = ("person", "person_reminder", "bot_loop")
TEXT_LIMIT = 200


def conversation_url(conversation_id: int) -> str | None:
    """The inbox page opened on this conversation; None when no public base URL is configured."""
    base = links.base_url()
    return f"{base}/dashboard/inbox/?c={conversation_id}" if base else None


def person_requested(conversation: dict[str, Any], customer_text: str) -> bool:
    """Alert that the customer asked for a person. At most once per 30 minutes per conversation."""
    return _alert("person", f"inbox-person:{conversation.get('id')}", PERSON_INTERVAL, conversation, customer_text)


def person_reminder(conversation: dict[str, Any], customer_text: str) -> bool:
    """
    The one "still waiting for a person" reminder of a request. Once per request is decided by the caller (the
    reminder is claimed in the database before this runs), so there is no throttle here.
    """
    return _alert("person_reminder", None, 0, conversation, customer_text)


def customer_waiting(conversation: dict[str, Any], customer_text: str) -> bool:
    """Alert that a customer wrote while a human has the chat. At most once per 15 minutes per conversation."""
    return _alert("waiting", f"inbox-waiting:{conversation.get('id')}", WAITING_INTERVAL, conversation, customer_text)


def bot_loop(conversation: dict[str, Any], customer_text: str) -> bool:
    """Alert, tagging the channel, that the bot stopped in a chat that looks automated. Once per 30 minutes per chat."""
    return _alert(
        "bot_loop", f"inbox-bot-loop:{conversation.get('id')}", BOT_LOOP_INTERVAL, conversation, customer_text
    )


def _alert(kind: str, key: str | None, interval: int, conversation: dict[str, Any], customer_text: str) -> bool:
    try:
        urls = _destinations(conversation)
        if not urls:
            logger.warning("[INBOX] action=alert_skipped type=%s reason=no_webhook", kind)
            return False
        if key is not None and not throttle.claim(key, interval):
            return False
        payload = {"username": slack.SENDER, "text": _text(kind, conversation, customer_text)}
        posted = False
        for url in urls:
            try:
                slack.post_to_slack(payload, url)
                posted = True
            except Exception as exc:
                logger.error("[INBOX] action=alert_failed type=%s error=%s", kind, type(exc).__name__)
        return posted
    except Exception as exc:
        logger.error("[INBOX] action=alert_failed type=%s error=%s", kind, type(exc).__name__)
        return False


def _destinations(conversation: dict[str, Any]) -> list[str]:
    """The tenant's webhook first (when set and on), then the global one; one entry per distinct URL."""
    urls: list[str] = []
    domain_key = conversation.get("domain_key")
    if domain_key:
        try:
            route = tenancy_repository.slack_routes([domain_key]).get(domain_key)
            tenant_url = slack_settings.webhook_for(route[0]) if route else None
        except Exception as exc:
            logger.error("[INBOX] action=alert_route_failed error=%s", type(exc).__name__)
            tenant_url = None
        if tenant_url:
            urls.append(tenant_url)
    if config.SLACK_WEBHOOK_URL and config.SLACK_WEBHOOK_URL not in urls:
        urls.append(config.SLACK_WEBHOOK_URL)
    return urls


def _text(kind: str, conversation: dict[str, Any], customer_text: str) -> str:
    headline = {
        "person": "Customer asked for a person",
        "person_reminder": f"Still waiting for a person ({_minutes(config.PERSON_REMINDER_SECONDS)})",
        "bot_loop": "Possible bot: the bot stopped replying",
    }.get(kind, "Customer is waiting for a reply")
    domain = slack._escape(str(conversation.get("domain_key") or "unknown").upper())
    name = slack._escape((conversation.get("contact_name") or "").strip() or "Unknown")
    digits = "".join(ch for ch in str(conversation.get("wa_id") or "") if ch.isdigit())
    channel = "Website" if conversation.get("channel") == "web" else "WhatsApp"
    who = f"{channel}, {name}, ...{digits[-4:]}" if digits else f"{channel}, {name}"
    quote = slack._escape(slack._clip((customer_text or "").strip(), TEXT_LIMIT))
    text = f'*{headline}* - {domain} ({who}): "{quote}"'
    url = conversation_url(conversation["id"]) if conversation.get("id") is not None else None
    if url:
        text += f" - <{url}|Open the chat>"
    label = config.environment_label()
    text = f"*[{label}]* {text}" if label else text
    return f"<!channel> {text}" if kind in _TAG_CHANNEL else text  # Slack's @channel


def _minutes(seconds: int) -> str:
    """ "2 min" for 120 seconds; "90 s" when it is not a whole number of minutes."""
    return f"{seconds // 60} min" if seconds >= 60 and seconds % 60 == 0 else f"{seconds} s"
