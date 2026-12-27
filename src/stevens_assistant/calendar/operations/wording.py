"""`word_scheduling_request` (Stevens project, `docs/design/chains/check-scheduling-request.md`,
step 5): words the request and reads the times the item gives (assistant FR-55).

The model gives a time without its end where the item gives none, and code ends it, so that the
length is his preferences' and not one the model invented (preferences spec R-80).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import cast
from zoneinfo import ZoneInfo

from stevens_assistant.calendar.operations.free_times import Preferences, meeting_length
from stevens_assistant.calendar.operations.scheduling import (
    RequestItem,
    RequestWording,
    StepFailed,
)
from stevens_assistant.judgement import NO_ANSWER, REFUSED, WHY_REFUSED, FromOthers, Inputs, Judgement

WORD_STEP = "word_scheduling_request"

_FIELDS = ("wording", "named", "open_within", "length_minutes")

_QUESTION = """This email to Stevens asks for time on his calendar.
It came {received}, in {zone}, his zone.

wording: what is to be scheduled, with whom, and when or within what times, in as few words as say it.
named: each time it sets or offers. end is null unless the email gives the end, even where it gives
a length.
open_within: each range within which it leaves the time open. Morning is 09:00 to 12:00, afternoon
12:00 to 17:00, a day 00:00 to the next 00:00, a week Monday 00:00 to the next Monday 00:00.
length_minutes: null unless the email states a length in words.

A date that is not the meeting's, such as a deadline, goes in neither list. Read relative dates from
when it came. Write each time as ISO 8601 with its offset, in the zone the email names, else his."""


def _object(properties: Mapping[str, object]) -> dict[str, object]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def _times(*end: str) -> dict[str, object]:
    ended = {"type": list(end)}
    return {"type": "array", "items": _object({"start": {"type": "string"}, "end": ended})}


_SCHEMA = json.dumps(
    _object(
        {
            "wording": {"type": "string"},
            "named": _times("string", "null"),
            "open_within": _times("string"),
            "length_minutes": {"type": ["integer", "null"]},
        }
    )
)


@dataclass(frozen=True)
class AnswerRead:
    """The model's answer once each value in it is checked, before code ends any time."""

    wording: str
    named: tuple[tuple[datetime, datetime | None], ...]
    """Each time's start, and its end or None where the item gives none."""
    open_within: tuple[tuple[datetime, datetime], ...]
    length_minutes: int | None


def word_scheduling_request(
    item: RequestItem,
    judgement: Judgement,
    *,
    time_zone: str,
    hard: Preferences = Preferences(),
    soft: Preferences = Preferences(),
) -> RequestWording | StepFailed:
    """`time_zone` is his mailbox's, in which a time the item gives without a zone is read; `hard`
    and `soft` are his preferences, whose length ends a named time that has no end.

    `StepFailed` is the step failing (judgement design, "When a step fails"): with no answer, to be
    tried again; for him, with an answer code refuses because a value in it is not what its field
    holds. `ClaudeStopped` comes out as `judgement.read` raises it."""
    received = item.received.astimezone(ZoneInfo(time_zone))
    email = (
        f"From: {item.sender or 'not given'}\n"
        f"To: {', '.join(item.to)}\n"
        f"Cc: {', '.join(item.cc)}\n"
        f"Subject: {item.subject}\n\n{item.text}"
    )
    inputs = Inputs(
        question=_QUESTION.format(
            received=f"{received:%A} {received.isoformat()}", zone=time_zone
        ),
        given=(FromOthers(email),),
        answers=(),
        items=(item.item,),
    )
    answer = judgement.read(WORD_STEP, inputs, _SCHEMA)
    if answer == NO_ANSWER:
        return StepFailed("the model gave no answer")
    if answer == REFUSED:
        return StepFailed(WHY_REFUSED, for_him=True)
    if isinstance(answer, str):
        return StepFailed("the answer does not fill its schema", for_him=True)
    try:
        read = read_answer(answer)
        length = None if read.length_minutes is None else timedelta(minutes=read.length_minutes)
        lasting = meeting_length(hard, length, soft)
        named = tuple(
            (start, start + lasting if end is None else end) for start, end in read.named
        )
    except (ValueError, OverflowError) as refused:
        return StepFailed(f"code refused the answer: {refused}", for_him=True)
    return RequestWording(read.wording, named, read.open_within, length)


def read_answer(answer: Mapping[str, object]) -> AnswerRead:
    """Checks each value of the answer, those inside its arrays among them, which `judgement` does
    not. Raises `ValueError`, saying what is wrong, at the first that fails."""
    for field in _FIELDS:
        if field not in answer:
            raise ValueError(f"{field} is missing")
    wording = answer["wording"]
    if not isinstance(wording, str) or not wording.strip():
        raise ValueError("the wording is not text")
    length = answer["length_minutes"]
    if length is not None and (type(length) is not int or length <= 0):
        raise ValueError(f"length_minutes is not a whole number of minutes: {length!r}")
    named = tuple(_read_time_given(each) for each in _list(answer, "named"))
    open_within = tuple(_read_range(each) for each in _list(answer, "open_within"))
    return AnswerRead(wording, named, open_within, length)


def _list(answer: Mapping[str, object], field: str) -> list[object]:
    given = answer[field]
    if not isinstance(given, list):
        raise ValueError(f"{field} is not a list: {given!r}")
    return cast(list[object], given)


def _read_time(given: object) -> datetime:
    if not isinstance(given, str):
        raise ValueError(f"not a time: {given!r}")
    read = datetime.fromisoformat(given)
    if read.utcoffset() is None:
        raise ValueError(f"a time without its offset: {given!r}")
    return read


def _read_time_given(given: object) -> tuple[datetime, datetime | None]:
    """A start, and an end after it or null."""
    if not isinstance(given, dict):
        raise ValueError(f"not a start and an end: {given!r}")
    pair = cast(dict[str, object], given)
    if set(pair) != {"start", "end"}:
        raise ValueError(f"not a start and an end: {pair!r}")
    start = _read_time(pair["start"])
    if pair["end"] is None:
        return (start, None)
    end = _read_time(pair["end"])
    if end <= start:
        raise ValueError(f"a time that does not end after it starts: {pair!r}")
    return (start, end)


def _read_range(given: object) -> tuple[datetime, datetime]:
    start, end = _read_time_given(given)
    if end is None:
        raise ValueError(f"a range without its end: {given!r}")
    return (start, end)
