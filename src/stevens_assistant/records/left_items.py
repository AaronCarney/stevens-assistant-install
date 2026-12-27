"""The items unasked work left until it takes them up (Stevens project,
`docs/areas/records/design/records-store.md`, "Data", the `left_items` bullet;
`docs/design/chains/take-up-left-items.md`, step 2)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class LeftReason(StrEnum):
    """Why unasked work left an item, in fixed words that hold no content."""

    WARNING = "Anthropic's warning"
    LIMIT = "a hold or usage limit"
    SIGN_IN = "a sign-in that needs him"
    CHECK = "a check that could not complete"


@dataclass(frozen=True)
class LeftItem:
    """An item still left: the row's number, the item's kind and identity, why it was left, what left
    it, a setting's ID or a chain's name, and when. No field holds item text (records CH-14)."""

    number: int
    kind: str
    identity: str
    reason: LeftReason
    left_by: str
    left: datetime


def time_refusal(time: datetime) -> str | None:
    """Why `time` cannot be recorded, or None where it can."""
    if time.utcoffset() is None:
        return "a left item's time needs an offset"
    return None


def refusal(left_by: str, time: datetime) -> str | None:
    """Why the item cannot be left, or None where it can."""
    if not left_by.strip():
        return "a left item names what left it, a setting's ID or a chain's name"
    return time_refusal(time)
