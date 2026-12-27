"""What an update to a meeting does to a scheduling request (assistant spec R-63, last sentence;
`docs/design/chains/new-mail.md`, step 7 and extensions 7a and 7b)."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import StrEnum
from zoneinfo import ZoneInfo

from stevens_assistant.calendar.primitives.reads import EventDetail, Repeat, When
from stevens_assistant.m365.errors import ProgramFailed


@dataclass(frozen=True)
class MeetingShape:
    """What of a meeting an update can change. `start` and `end` carry their offsets."""

    start: datetime
    end: datetime
    recurrence: str | None
    """The series pattern as one canonical text; None for a single event."""
    location: str | None


class UpdateEffect(StrEnum):
    NEW_REQUEST = "new_request"
    """His answer is reset, and `check_scheduling_request` starts again."""
    NOTHING = "nothing"
    """His answer stands, and nothing is raised."""


def check_meeting_update(before: MeetingShape, after: MeetingShape) -> UpdateEffect:
    """A `NEW_REQUEST` where the time or the recurrence differs. Aware times compare as instants,
    so one time written in two offsets is no change. The place is not compared."""
    if (before.start, before.end, before.recurrence) != (
        after.start,
        after.end,
        after.recurrence,
    ):
        return UpdateEffect.NEW_REQUEST
    return UpdateEffect.NOTHING


def meeting_shape(event: EventDetail) -> MeetingShape:
    """The shape of the event a read gave."""
    return MeetingShape(
        start=_instant(event.event.start),
        end=_instant(event.event.end),
        recurrence=None if event.repeat is None else _pattern_text(event.repeat),
        location=event.event.place or None,
    )


def _instant(when: When) -> datetime:
    """`when` with its offset. Raises `ProgramFailed` where its zone is not one Python knows,
    so that no time is called unchanged without being placed."""
    try:
        zone = ZoneInfo(when.time_zone)
    except (KeyError, ValueError) as error:
        raise ProgramFailed(
            f"an event's time is in a zone that cannot be read: {when.time_zone}"
        ) from error
    return when.at.replace(tzinfo=zone)


def _pattern_text(repeat: Repeat) -> str:
    """One text for one pattern: its fields by name, and its weekdays, which are a set, sorted."""
    fields = asdict(repeat) | {"days": sorted(repeat.days)}
    return json.dumps(fields, sort_keys=True, default=str)
