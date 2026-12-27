"""When work on a schedule runs, read from a setting's `Start.times` (Stevens project,
`docs/areas/assistant/areas/unasked-work/design/triggers.md`). The timers (`edge_triggers`) run by
it, and `changes.check_change` refuses times it does not read, so no schedule carries a last date
(settings R-162).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import time, timedelta

_NUMBER_WORDS: tuple[str, ...] = (
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
)
_WEEKDAYS: tuple[str, ...] = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)
_EVERY_DAYS = re.compile(r"every ([0-9]+|[a-z]+) days")
_AT = re.compile(rf"every (day|{'|'.join(_WEEKDAYS)}) at ([01][0-9]|2[0-3]):([0-5][0-9])")


class ScheduleRefused(ValueError):
    """A setting's times that no form of `Schedule.parse` reads. The setting's timer never runs, and
    the core logs it."""


@dataclass(frozen=True)
class Schedule:
    """When a timer falls due, in his own time zone.

    `at_setup`: once at the first start of the product, where no run is kept yet.
    `every`: again each time this much has passed since the last run. `at`: each day at this time
    of day; with `weekday` (0 is Monday), only on that day.
    A schedule with only `at_setup` runs once."""

    at_setup: bool = False
    every: timedelta | None = None
    at: time | None = None
    weekday: int | None = None

    @classmethod
    def parse(cls, times: Sequence[str]) -> Schedule:
        """Reads a setting's `Start.times`. Each entry is one of: "once at setup"; "every <n> days",
        <n> in figures or a word from one to fourteen; "every day at HH:MM"; "every <weekday> at
        HH:MM", the weekday's English name. Case is ignored. Raises `ScheduleRefused` for any other
        entry, for two entries that set the same field, and for no entries at all."""
        if not times:
            raise ScheduleRefused("no times")
        at_setup = False
        every: timedelta | None = None
        at: time | None = None
        weekday: int | None = None
        for entry in times:
            text = entry.lower()
            if text == "once at setup" and not at_setup:
                at_setup = True
            elif (days := _EVERY_DAYS.fullmatch(text)) and every is None:
                every = _days(days[1])
            elif (daily := _AT.fullmatch(text)) and at is None:
                at = time(int(daily[2]), int(daily[3]))
                weekday = None if daily[1] == "day" else _WEEKDAYS.index(daily[1])
            else:
                raise ScheduleRefused(f"{entry!r} is of no form, or sets what another entry set")
        return cls(at_setup, every, at, weekday)


def _days(number: str) -> timedelta:
    """The <n> of "every <n> days"; no fewer than one, or the timer would be due at every look."""
    try:
        count = _NUMBER_WORDS.index(number) + 1 if number in _NUMBER_WORDS else int(number)
        if count < 1:
            raise ScheduleRefused(f"every {number} days is no interval")
        return timedelta(days=count)
    except (ValueError, OverflowError) as error:
        raise ScheduleRefused(f"every {number} days is no interval") from error
