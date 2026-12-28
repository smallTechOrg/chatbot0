"""
The "still waiting for a person" reminder: a customer asked for a person, nobody took the chat over within
config.PERSON_REMINDER_SECONDS, so Slack gets ONE more alert (@channel). Run every few seconds by the in-process
scheduler, or by Cloud Scheduler through POST /jobs/person-reminders (Cloud Run only has CPU during a request).

The reminder is claimed in the database first (inbox_repo.claim_person_reminders marks it sent in the same statement),
then posted: at most one per request, even with several instances, and a Slack failure is not retried. A takeover
clears the request, so a chat taken over before the deadline never matches.
"""

import logging

from core import config
from inbox import alerts
from inbox import repository as inbox_repo

logger = logging.getLogger(__name__)


def send_due_reminders() -> int:
    """Post the reminders that are due; returns how many chats were handled. Never raises."""
    try:
        due = inbox_repo.claim_person_reminders(config.PERSON_REMINDER_SECONDS)
    except Exception as exc:
        logger.error(f"[INBOX] action=person_reminder_failed error={type(exc).__name__}")
        return 0
    for conversation in due:
        alerts.person_reminder(conversation, conversation.get("customer_text") or "")
        logger.info(
            f"[INBOX] action=person_reminder conversation={conversation['id']} channel={conversation['channel']}"
        )
    return len(due)
