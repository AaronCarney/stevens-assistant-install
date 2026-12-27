"""Each named value's name and value in words he reads on the settings view (Stevens project,
`docs/areas/dashboard/design/dashboard-settings.md`, "Data"; dashboard R-228). Without these words
the view showed IDs as names, times in seconds and shares as bare numbers.

The page and the gate's prompts show them; no route takes them, and a change still names the value
by its ID.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from types import MappingProxyType

from stevens_assistant.settings.records import NamedValueType


class Unit(Enum):
    """How a whole number is held, where it is not a plain count."""

    SECONDS = "seconds"
    PERCENT = "percent"


NAMES: Mapping[str, tuple[str, Unit | None]] = MappingProxyType(
    {
        "approval-stays-good-seconds": ("How long an approval you give stays good", Unit.SECONDS),
        "changed-prompt-wait-seconds": (
            "After a prompt changes, how long before your word can approve it",
            Unit.SECONDS,
        ),
        "check-wait-seconds": (
            "How long the assistant waits for a check before it stops the work",
            Unit.SECONDS,
        ),
        "set-word": ("Your word to approve", None),
        "refusing-word": ("Your word to refuse", None),
        "stop-word": ("Your word to stop work", None),
        "set-word-approves-delete-warning": (
            "Your word to approve also approves the warning before deleting for good",
            None,
        ),
        "heads-up-deleting-a-meeting": ("Heads-up before a meeting is deleted", None),
        "heads-up-cancelling-a-meeting": ("Heads-up before a meeting is cancelled", None),
        "confirm-once-above-count": (
            "You confirm once for all when a request changes more items than",
            None,
        ),
        "prompt-items-shown": ("Items a prompt lists before the rest are one tap away", None),
        "sender-messages-per-hour": (
            "Messages from one sender in an hour before the assistant stops reading more of them"
            " on its own",
            None,
        ),
        "alert-senders": ("Senders you are alerted about", None),
        "alert-on-sender-flood": ("Alert when one sender floods your mail", None),
        "alert-on-account-held-or-limit": (
            "Alert when your Claude account is held or its usage limit is reached",
            None,
        ),
        "setting-alerts": (
            "Alert when a setting's work leaves an item, or does not finish or reach one",
            None,
        ),
        "follow-up-after-seconds": ("Follow up mail you sent that is not answered after", Unit.SECONDS),
        "most-follow-ups": ("Most follow-ups for one message you sent", None),
        "habit-teaching-cases": (
            "Times you do something the same way before it is learned as a habit",
            None,
        ),
        "habit-recent-cases": ("Your recent times a habit is checked against", None),
        "habit-drop-below-percent": (
            "A habit is dropped when fewer of your recent times show it than",
            Unit.PERCENT,
        ),
        "habit-distinct-cases": ("Times a habit must show before it is offered to you", None),
        "habit-distinct-span-seconds": (
            "Time from the first to the last of those before a habit is offered",
            Unit.SECONDS,
        ),
        "habit-offers-waiting": ("Most habit offers waiting for you at once", None),
        "sends-per-address-per-day": ("Most messages a setting sends to one address in a day", None),
        "sends-per-thread": ("Most messages a setting sends in one conversation", None),
        "remote-content-only-on-tap": (
            "Pictures and other outside content in your mail load only when you tap",
            None,
        ),
        "light-or-dark": ("Light or dark", None),
        "background-sessions-at-once": (
            "How many tasks the assistant works on at once in the background",
            None,
        ),
        "delta-query-interval-seconds": (
            "How often the assistant looks for new mail and changed events",
            Unit.SECONDS,
        ),
        "session-max-turns": ("Most steps one background task takes", None),
    }
)
"""Each named value of the appendix "First defaults" by ID: its name in his words, and how its
number is held. A test holds every first default to a name here."""

_SPANS = ((86_400, "day"), (3_600, "hour"), (60, "minute"), (1, "second"))


def _span(seconds: int) -> str:
    """A time in the largest unit that holds it whole, such as "15 minutes" or "3 days"; none
    reads as "0 seconds", since 0 divides by every unit."""
    if seconds == 0:
        return "0 seconds"
    for size, unit in _SPANS:
        if seconds % size == 0:
            count = seconds // size
            return f"{count} {unit}{'' if count == 1 else 's'}"
    return f"{seconds} seconds"


def name_of(value_id: str) -> str:
    """The name he reads; for a value with none here, its ID with hyphens as spaces and a capital."""
    known = NAMES.get(value_id)
    if known is not None:
        return known[0]
    words = value_id.replace("-", " ")
    return words[:1].upper() + words[1:]


def shown_of(value_id: str, value: NamedValueType | None) -> str:
    """The value in words: On or Off, a time in its unit, a share as a percent, a list joined or
    None, light or dark with a capital."""
    unit = NAMES.get(value_id, ("", None))[1]
    if value is None:
        return "Not set"
    if isinstance(value, bool):
        return "On" if value else "Off"
    if isinstance(value, int) and unit is Unit.SECONDS:
        return _span(value)
    if isinstance(value, int) and unit is Unit.PERCENT:
        return f"{value}%"
    if isinstance(value, tuple | list):
        return ", ".join(str(each) for each in value) or "None"
    if value_id == "light-or-dark" and isinstance(value, str):
        return value[:1].upper() + value[1:]
    return str(value)
