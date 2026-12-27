"""The calendar's part of `take_in_account`: the reads of his main calendar and the happenings
they give (Stevens project, `docs/areas/records/design/take-in.md`, "Data", "How far the calendar
is read" and "Order of steps")."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from stevens_assistant.arrivals import visible_name
from stevens_assistant.calendar.primitives.reads import (
    ChangesExpired,
    Event,
    Removed,
    When,
)
from stevens_assistant.records import IMMUTABLE_ID
from stevens_assistant.chains.take_in_account.types import (
    ChangeFound,
    ItemKind,
    Marks,
    Reads,
    Source,
    SourceRead,
    Span,
    WholeRange,
)
from stevens_assistant.m365.errors import ProgramFailed
from stevens_assistant.records.happenings import (
    AddressKind,
    Happened,
    Happening,
    Part,
    PersonOnItem,
)

_LOCATION = "calendar"
"""Where an event is: his main calendar, the only one the take-in reads."""

_LINK = "delta:calendar"
"""The reader of the calendar's delta link."""

_RANGE = "delta:calendar:range"
"""The reader that keeps what the link covers: the range's start and end, and the time before which
setup read nothing, which a restarted read must not move."""

_RESTART_WITHIN = timedelta(days=90)
"""The delta is started again once its range ends this near (the same section)."""

_EVER = datetime.min.replace(tzinfo=UTC)
_ALWAYS = datetime.max.replace(tzinfo=UTC)
"""The open ends of the two spans no read reaches: a `Span` needs a time at each end, and nothing
else fits one with no end."""

_BEHIND = timedelta(days=3 * 365)
_AHEAD = timedelta(days=2 * 365)
"""The delta's range, three years back to two ahead, 1,825 days: one unofficial source gives that
as calendar view's limit (R1 item 71; the take-in design, "How far the calendar is read")."""

_EARLIEST = timedelta(days=10 * 365)
"""How far back setup reads, by C3 before the delta's start (the same section)."""

_SPAN = timedelta(days=1825)
"""The longest range one C3 read is asked for, the same limit (R1 item 71)."""


def read_whole(reads: Reads, found: datetime) -> SourceRead:
    """At setup, every event his main calendar holds within reach (records R-69): the delta's range
    by C34, then the years before it by C3, with no mark. Nothing is given in `whole`, because a
    restarted delta read would make the events outside its range look removed (core-start step 4).
    """
    not_read_before = since = found - _EARLIEST
    read = _first_read(reads, not_read_before, found)
    own = _own(reads)
    start = found - _BEHIND
    older: list[Event] = []
    while since < start:
        until = min(since + _SPAN, start)
        older.extend(reads.see_range(since, until))
        since = until
    return replace(
        read,
        happenings=read.happenings
        + tuple(_happening(event, Happened.CREATED, found, own) for event in older),
    )


def _standing(not_read_before: datetime, end: datetime) -> tuple[Span, ...]:
    """What no read reaches, so that a count over it says so (lookups R-75)."""
    return (
        Span(ItemKind.EVENT, _EVER, not_read_before, "could not be taken in"),
        Span(ItemKind.EVENT, end, _ALWAYS, "not yet taken in"),
    )


def _range_mark(not_read_before: datetime, start: datetime, end: datetime) -> str:
    times = {"not_read_before": not_read_before, "start": start, "end": end}
    return json.dumps(
        {name: at.astimezone(UTC).isoformat() for name, at in times.items()}
    )


def read_since(reads: Reads, marks: Marks, found: datetime) -> SourceRead:
    """At the core's start, what changed since the kept delta link (records R-70). The read starts
    again where no link is kept, Graph no longer takes it, or its range ends within 90 days.

    What was lost is dated by the link's mark, not the range's: `find_changes` keeps the link at
    each pass and only the take-in keeps the range.

    Each changed event is given as `changed`: neither the read nor the marks say whether the record
    already holds it."""
    link, covered = marks.mark(_LINK), marks.mark(_RANGE)
    if link is None or covered is None:
        return restart(reads, marks, found)
    times = _range_in(covered)
    if times["end"] - found <= _RESTART_WITHIN:
        return restart(reads, marks, found)
    try:
        changes = reads.event_changes(link, None, None)
    except ChangesExpired:
        return restart(reads, marks, found)
    own = _own(reads)
    return SourceRead(
        happenings=(
            *(_happening(event, Happened.CHANGED, found, own) for event in changes.changed),
            *(_removed(removed, found) for removed in changes.removed),
        ),
        marks={_LINK: changes.state, _RANGE: covered},
        standing=_standing(times["not_read_before"], times["end"]),
    )


def restart(reads: Reads, marks: Marks, found: datetime) -> SourceRead:
    """The delta read started again from no state over a range moved on to `found`. The years
    setup read by C3 are not read again, and the gap before them stays where it was. The read is
    whole for its range, so an event held there that it does not give has been removed."""
    over = WholeRange(_LOCATION, found - _BEHIND, found + _AHEAD)
    covered = marks.mark(_RANGE)
    if covered is not None:
        read = _first_read(reads, _range_in(covered)["not_read_before"], found)
        return replace(read, whole_range=over, lost=True, dated_by=(_LINK,))
    # No range was kept, so setup's read of the older years cannot be counted on.
    not_read_before = found - _EARLIEST
    read = _first_read(reads, not_read_before, found)
    before, after = read.standing
    unread = Span(ItemKind.EVENT, not_read_before, found - _BEHIND, "not yet taken in")
    return replace(
        read,
        standing=(before, unread, after),
        whole_range=over,
        lost=True,
        dated_by=(_LINK,),
    )


def _first_read(reads: Reads, not_read_before: datetime, found: datetime) -> SourceRead:
    """A C34 read from no state, with the marks it gives and the gaps it leaves."""
    start, end = found - _BEHIND, found + _AHEAD
    changes = reads.event_changes(None, start, end)
    own = _own(reads)
    return SourceRead(
        happenings=tuple(
            _happening(event, Happened.CREATED, found, own) for event in changes.changed
        ),
        marks={_LINK: changes.state, _RANGE: _range_mark(not_read_before, start, end)},
        standing=_standing(not_read_before, end),
    )


def _range_in(mark: str) -> dict[str, datetime]:
    return {name: datetime.fromisoformat(at) for name, at in json.loads(mark).items()}


def from_change(
    reads: Reads, found_change: ChangeFound, found: datetime
) -> tuple[Happening, ...]:
    """The happenings for one entry the delta query gave. An `Event` is given as `changed`, new or
    not: the entry does not say which, and `record_happening` and the chain settle it."""
    change = found_change.change
    if isinstance(change, Removed):
        return (_removed(change, found),)
    assert isinstance(change, Event)
    return (_happening(change, Happened.CHANGED, found, _own(reads)),)


def _own(reads: Reads) -> frozenset[str]:
    """His own addresses, whatever the case of their letters."""
    return frozenset(address.casefold() for address in reads.own_addresses())


def _happening(
    event: Event, happened: Happened, found: datetime, own: frozenset[str]
) -> Happening:
    """An event as a read gives it. No read gives when it was created or changed, so it carries no
    time. Its body is never read into it (records CH-14).

    Arrivals R-91 verifies an invitation's organiser only where it is the From address whose
    authentication result passed, and no calendar read carries the invitation, so an event is
    verified only where he organises it himself (`own`, his addresses). Any other is unverified and
    marked (R-120): R-120's exception for mail from inside his organisation rests on a header that
    an event does not carry (reviewer's note of 2026-12-23 18:18)."""
    unverified = event.organizer is None or event.organizer.casefold() not in own
    start = _instant(event.start, event.all_day)
    organiser = ()
    if event.organizer is not None:
        organiser = (
            PersonOnItem(
                event.organizer,
                AddressKind.EMAIL,
                Part.ORGANISER,
                visible_name(event.organizer_name),
            ),
        )
    return Happening(
        kind=ItemKind.EVENT,
        identity_type=IMMUTABLE_ID,
        identity=event.item.item,
        happened=happened,
        time=None,
        found=found,
        source=Source.CALENDAR,
        location=_LOCATION,
        fields={
            "subject": event.subject,
            "start": start,
            "end": _instant(event.end, event.all_day),
            "all_day": event.all_day,
            "type": event.kind,
            "is_cancelled": event.cancelled,
            "show_as": event.show_as,
            "place": event.place,
        },
        people=organiser + _attendees(event),
        unverified=unverified,
        marked=unverified,
        series=event.series,
        # The delta gives no `originalStart` (T76), so this is the start the occurrence has now,
        # as the store design's "Occurrences" allows.
        occurrence_start=None if event.series is None else start,
    )


def _attendees(event: Event) -> tuple[PersonOnItem, ...]:
    """The meeting's attendees, each with the name the event gives, so that someone met only as an
    attendee has the meeting held. A resource, such as a room, is no person, and the organiser,
    whom Graph also lists as an attendee, is kept once, as organiser. Each name has the character
    pass (`visible_name`)."""
    organiser = (event.organizer or "").casefold()
    return tuple(
        PersonOnItem(
            attendee.address, AddressKind.EMAIL, Part.ATTENDEE, visible_name(attendee.name or None)
        )
        for attendee in event.attendees
        if attendee.kind.casefold() != "resource" and attendee.address.casefold() != organiser
    )


def _instant(when: When, all_day: bool) -> datetime:
    """The time as an instant, which the record's lookups compare. An all-day event is its dates,
    whatever zone its midnights name, so they are kept as midnight UTC."""
    if all_day:
        return datetime.combine(when.at.date(), time(), UTC)
    try:
        zone = ZoneInfo(when.time_zone)
    except (KeyError, ValueError) as error:
        raise ProgramFailed(
            f"an event's time is in a zone that cannot be read: {when.time_zone}"
        ) from error
    return when.at.replace(tzinfo=zone).astimezone(UTC)


def _removed(removed: Removed, found: datetime) -> Happening:
    """A removal, whose time Graph does not give."""
    return Happening(
        kind=ItemKind.EVENT,
        identity_type=IMMUTABLE_ID,
        identity=removed.item,
        happened=Happened.REMOVED,
        time=None,
        found=found,
        source=Source.CALENDAR,
    )
