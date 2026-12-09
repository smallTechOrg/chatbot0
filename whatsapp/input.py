"""Cleaning and checking what people paste into the WhatsApp connection forms."""

from __future__ import annotations

import re
import unicodedata

from whatsapp.client import OUTSIDE_SERVICE_WINDOW

PHONE_NUMBER_ID = re.compile(r"^\d{5,20}$")
WABA_ID = re.compile(r"^\d{5,20}$")
RECIPIENT = re.compile(r"^\+?\d{7,15}$")

# Graph API codes with a known fix, shown next to a failed test message.
SEND_HINTS = {
    OUTSIDE_SERVICE_WINDOW: "The 24-hour window is closed: the customer has not written to this number in the last "
    "24 hours, so only an approved template can be sent. Send a template, or ask them to message you first.",
    131030: "On a Meta test number, only recipients added under API Setup > 'To' can receive messages.",
    190: "The access token is invalid or expired. Replace it below.",
    131026: "This number cannot receive the message: it is probably not on WhatsApp, or the person has not accepted "
    "WhatsApp's terms / uses an old app version.",
    131049: "Meta did not deliver this marketing message: it limits how many marketing messages a person gets. "
    "It usually works once the customer has written to you in the last 24 hours, or with a Utility template.",
    131051: "WhatsApp does not support this type of message. Send plain text or an approved template instead.",
    132000: "The number of values does not match the template. Fill in exactly the values the template asks for.",
    132001: "This template does not exist in that language on your WhatsApp account. "
    "Pick a template that is approved in the language you chose.",
    132005: "The template text became too long once your values were filled in. Use shorter values.",
    132007: "WhatsApp blocked this template because it breaks its content policy. "
    "Edit the template in Meta Business Manager or use another one.",
    132012: "A value does not have the format the template expects (for example text where a number or date is "
    "needed). Check each value and try again.",
    132015: "This template is paused by Meta because of low quality. Use another template, or wait until it is active "
    "again in Meta Business Manager.",
    132016: "This template has been disabled by Meta. Use another template.",
}


def clean(value: str) -> str:
    """
    A pasted value without the invisible characters web pages copy along:
    any Unicode space (non-breaking, thin, ...) and format characters such as
    left-to-right marks and zero-width spaces, which the Meta dashboard adds.
    """
    return "".join(ch for ch in value if not (ch.isspace() or unicodedata.category(ch) in ("Cf", "Zs")))


def clean_id(value: str) -> str:
    """A pasted numeric ID: invisible characters dropped, a leading "ID:" label too."""
    value = clean(value)
    value = re.sub(r"^(phone ?number ?)?id:?", "", value, flags=re.I)
    # Unicode digits (e.g. full-width) to ASCII.
    return "".join(str(unicodedata.digit(ch)) if ch.isdigit() else ch for ch in value)
