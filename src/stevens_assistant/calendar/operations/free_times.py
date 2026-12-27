"""The two free-time operations (Stevens project,
`docs/areas/assistant/areas/calendar/design/calendar.md`, "Interface"): `find_free_times`
(`docs/design/chains/prepare-suggestions.md`, step 4) and `propose_free_time`
(`docs/design/chains/check-scheduling-request.md`, step 8). Both read and compute, and judge nothing.

His busy times come from C3 (`see_range`) alone, by each event's `show_as` (Q-20). For the other
people named, C6 (`free_busy`) is read, not C7 (`find_meeting_times`): C6 gives each person's busy
times over the whole window, so code cuts and orders the times by the same rules as for him alone.
C7 gives only the times Graph chooses to suggest, ranked by Graph, and reads his availability a
second way.

A time shown `free` or `workingElsewhere` is free: `busy`, `oof`, `tentative`, `unknown` and a status
not given all take the time (suggestions spec R-5). Working elsewhere is free because R-65 lists only
busy, out of office and tentative as clashes, so a time proposed is one at which his request would
show none; counting it busy would leave a day with an all-day marker of it no time at all. A
cancelled event takes none.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import cache
from zoneinfo import ZoneInfo

from stevens_assistant.calendar.primitives import Submit, free_busy, see_range
from stevens_assistant.calendar.primitives.reads import Event, When
from stevens_assistant.calendar.primitives.shared import (
    check_time_zone,
    not_a_time_zone,
)
from stevens_assistant.calls import Asker
from stevens_assistant.m365.errors import NotFoundOrInvalid, ProgramFailed

_STEP = timedelta(minutes=30)
"""A free time starts at its window's start, or on the hour or half hour after it."""

_DEFAULT_LENGTH = timedelta(minutes=30)
"""The length where neither the item nor a preference gives one."""

_ONE_DAY = timedelta(days=1)

_FREE = frozenset({"free", "workingElsewhere"})
"""The statuses that leave a time free, his events' and other people's alike."""

type Window = tuple[datetime, datetime]
"""A range within which a time is wanted, from its start to its end, each with its offset."""


@dataclass(frozen=True)
class Preferences:
    """His preferences that set a parameter, hard or soft by the argument it is given as. It stands
    in for E8.2's preferences, which are not built yet. A field left empty sets nothing."""

    earliest: time | None = None
    """No meeting starts before this, in his zone."""
    latest: time | None = None
    """No meeting ends after this, in his zone."""
    days: frozenset[int] | None = None
    """The weekdays he meets, Monday 0."""
    days_off: frozenset[date] = frozenset()
    """Days he is not free, such as public holidays."""
    length: timedelta | None = None
    """The length of a meeting. A hard one replaces the length the item asks for; a soft one is
    used where the item asks for none."""
    gap: timedelta | None = None
    """The time left between a meeting and each event that makes him busy."""
    notice: timedelta | None = None
    """How long before its start a time is still offered."""
    most_a_day: int | None = None
    """The most meetings in a day, the one offered included."""


_NONE_SET = Preferences()


@dataclass(frozen=True)
class WorkingHours:
    """His mailbox's working hours, in his zone. It stands in for E5.2's M1."""

    days: frozenset[int]
    """Monday 0."""
    start: time
    end: time


@dataclass(frozen=True)
class FreeTime:
    start: datetime
    """In his zone, as `end` is."""
    end: datetime
    against: int
    """How many of the soft preferences that set a parameter it goes against, his mailbox's working
    hours among them where they are weighed."""


@dataclass(frozen=True)
class FreeTimes:
    times: tuple[FreeTime, ...]
    """Each free time that keeps the hard preferences: fewest `against` first, then earliest."""
    words: tuple[str, ...]
    """The soft preferences held only in words, as given, for the session that drafts."""
    hard_words: tuple[str, ...]
    """The hard preferences held only in words, as given, for the session that drafts, which leaves
    out each time against one (preferences spec R-80); code keeps only those that set a
    parameter."""
    unread: tuple[str, ...]
    """The people named whose schedule could not be read; the times take no account of them."""
    his: tuple[FreeTime, ...]
    """As `times`, and also those at which a person named is busy: his own free times (R-2)."""
    schedule_read: bool
    """Whether any person's schedule was read; where none was, `times` are `his`."""


@dataclass(frozen=True)
class Proposal:
    proposed: FreeTime | None
    """The first of `free.times`; None where no time is left, and the request is then raised with
    only the answers that keep to his hard preferences (preferences spec R-80)."""
    free: FreeTimes
    """The free times, to show while he chooses (assistant R-2)."""


@dataclass(frozen=True)
class _Block:
    """A time taken. `his` marks one of his timed events, around which a gap is kept."""

    start: datetime
    end: datetime
    his: bool


def propose_free_time(
    submit: Submit,
    asked_by: Asker,
    *,
    within: Sequence[Window],
    time_zone: str,
    now: datetime,
    length: timedelta | None = None,
    hard: Preferences = _NONE_SET,
    soft: Preferences = _NONE_SET,
    soft_in_words: tuple[str, ...] = (),
    hard_in_words: tuple[str, ...] = (),
    working_hours: WorkingHours | None = None,
    people: tuple[str, ...] = (),
    apart_from: str | None = None,
) -> Proposal:
    """One time within what a request leaves open, with every free time there (assistant R-1, R-2).
    The arguments are `find_free_times`'s."""
    free = find_free_times(
        submit,
        asked_by,
        within=within,
        time_zone=time_zone,
        now=now,
        length=length,
        hard=hard,
        soft=soft,
        soft_in_words=soft_in_words,
        hard_in_words=hard_in_words,
        working_hours=working_hours,
        people=people,
        apart_from=apart_from,
    )
    return Proposal(free.times[0] if free.times else None, free)


def find_free_times(
    submit: Submit,
    asked_by: Asker,
    *,
    within: Sequence[Window],
    time_zone: str,
    now: datetime,
    length: timedelta | None = None,
    hard: Preferences = _NONE_SET,
    soft: Preferences = _NONE_SET,
    soft_in_words: tuple[str, ...] = (),
    hard_in_words: tuple[str, ...] = (),
    working_hours: WorkingHours | None = None,
    people: tuple[str, ...] = (),
    apart_from: str | None = None,
) -> FreeTimes:
    """The times within `within` that are free on his calendar and keep his hard preferences;
    `times` leaves out each at which a person named is busy.

    `time_zone` is his mailbox's, `length` the one the item asks for (None where it asks for none or
    offers a choice), `people` the other people's addresses, and `apart_from` the ID of the event, or
    of the series, that the item itself concerns. No time before `now` is given."""
    zone = _zone(time_zone)
    lasting = meeting_length(hard, length, soft)
    if lasting <= timedelta(0):
        raise NotFoundOrInvalid("a meeting has a length")
    for start, end in within:
        if start.tzinfo is None or end.tzinfo is None or not start < end:
            raise NotFoundOrInvalid("a window has offsets and ends after it starts")

    weighed = _weighed(hard, soft, working_hours)
    found: dict[datetime, FreeTime] = {}
    his: dict[datetime, FreeTime] = {}
    schedule_read = False
    unread: dict[str, None] = {}
    for start, end in within:
        # A day more each side: an all-day event, the day's other meetings and a gap reach past
        # the window.
        margin = _ONE_DAY + max(hard.gap or timedelta(0), soft.gap or timedelta(0))
        events = tuple(
            event
            for event in see_range(submit, start - margin, end + margin, asked_by)
            if _takes_time(event, apart_from)
        )
        blocks = [_block(event, zone) for event in events]
        others: list[_Block] = []
        if people:
            for schedule in free_busy(submit, people, start, end, asked_by):
                if schedule.error is not None:
                    unread[schedule.person] = None
                else:
                    schedule_read = True
                others.extend(
                    _Block(_instant(item.start), _instant(item.end), his=False)
                    for item in schedule.items
                    if item.status not in _FREE
                )
        meetings = tuple(
            _instant(event.start).astimezone(zone).date()
            for event in events
            if not event.all_day
        )
        for begins in _starts(start, end - lasting, zone):
            ends = begins + lasting
            if begins < now or _taken(begins, ends, blocks):
                continue
            slot = (begins.astimezone(zone), ends.astimezone(zone))
            if _against(hard, slot, blocks, meetings, now):
                continue
            against = sum(
                _against(rule, slot, blocks, meetings, now) for rule in weighed
            )
            his[begins] = FreeTime(*slot, against)
            if not _taken(begins, ends, others):
                found[begins] = his[begins]
    return FreeTimes(
        _ordered(found),
        soft_in_words,
        hard_in_words,
        tuple(unread),
        _ordered(his),
        schedule_read,
    )


def _taken(begins: datetime, ends: datetime, blocks: Iterable[_Block]) -> bool:
    return any(begins < block.end and ends > block.start for block in blocks)


def _ordered(found: dict[datetime, FreeTime]) -> tuple[FreeTime, ...]:
    """Fewest `against` first, then earliest."""
    ordered = sorted(found.items(), key=lambda each: (each[1].against, each[0]))
    return tuple(free for _, free in ordered)


def meeting_length(
    hard: Preferences, length: timedelta | None, soft: Preferences
) -> timedelta:
    """The length a meeting takes: a hard preference's, else the one the item asks for, else a soft
    preference's, else 30 minutes."""
    return next(
        (each for each in (hard.length, length, soft.length) if each is not None),
        _DEFAULT_LENGTH,
    )


def hard_kept_times(
    submit: Submit,
    asked_by: Asker,
    times: Sequence[Window],
    *,
    time_zone: str,
    now: datetime,
    hard: Preferences,
    apart_from: str | None = None,
) -> tuple[Window, ...]:
    """Each of `times` that no hard preference rules out, whether or not he is free at it, so that
    a time an item names is held to the same rules as one proposed (preferences spec R-80). An event
    over the time itself is a clash, which the chain shows, and not a gap too short. `apart_from` is
    `find_free_times`'s."""
    keeps = _hard_rule(submit, asked_by, _zone(time_zone), now, hard, apart_from)
    return tuple(window for window in times if keeps(*window, window))


def hard_kept_within(
    submit: Submit,
    asked_by: Asker,
    within: Sequence[Window],
    length: timedelta,
    *,
    time_zone: str,
    now: datetime,
    hard: Preferences,
    apart_from: str | None = None,
) -> bool:
    """Whether some time of `length` within `within`, at the starts `find_free_times` tries, is one
    no hard preference rules out, whether or not he is free at it."""
    zone = _zone(time_zone)
    keeps = _hard_rule(submit, asked_by, zone, now, hard, apart_from)
    return any(
        keeps(begins, begins + length, (start, end))
        for start, end in within
        for begins in _starts(start, end - length, zone)
    )


def _hard_rule(
    submit: Submit,
    asked_by: Asker,
    zone: ZoneInfo,
    now: datetime,
    hard: Preferences,
    apart_from: str | None,
) -> Callable[[datetime, datetime, Window], bool]:
    """Whether no hard preference rules out a time from its start to its end, his calendar read
    once for each window the time lies in, and only where a gap or a day's limit needs it."""

    @cache
    def events_about(window: Window) -> tuple[Event, ...]:
        if hard.gap is None and hard.most_a_day is None:
            return ()
        margin = _ONE_DAY + (hard.gap or timedelta(0))
        start, end = window
        return tuple(
            event
            for event in see_range(submit, start - margin, end + margin, asked_by)
            if _takes_time(event, apart_from)
        )

    def keeps(start: datetime, end: datetime, window: Window) -> bool:
        if hard.length is not None and end - start != hard.length:
            return False
        events = events_about(window)
        blocks = tuple(
            block
            for block in (_block(event, zone) for event in events)
            if block.end <= start or block.start >= end
        )
        meetings = tuple(
            _instant(event.start).astimezone(zone).date()
            for event in events
            if not event.all_day
        )
        slot = (start.astimezone(zone), end.astimezone(zone))
        return not _against(hard, slot, blocks, meetings, now)

    return keeps


def _zone(time_zone: str) -> ZoneInfo:
    check_time_zone(time_zone)
    try:
        return ZoneInfo(time_zone)
    except (KeyError, ValueError) as error:
        raise not_a_time_zone(time_zone) from error


def _takes_time(event: Event, apart_from: str | None) -> bool:
    own = apart_from is not None and apart_from in (event.item.item, event.series)
    return not (own or event.cancelled or event.show_as in _FREE)


def _instant(when: When) -> datetime:
    """The UTC time of `when`. Raises `ProgramFailed` where its zone is not one Python knows, so
    that no time is called free while an event cannot be placed."""
    try:
        zone = ZoneInfo(when.time_zone)
    except (KeyError, ValueError) as error:
        raise ProgramFailed(
            f"an event's time is in a zone that cannot be read: {when.time_zone}"
        ) from error
    return when.at.replace(tzinfo=zone).astimezone(UTC)


def _block(event: Event, zone: ZoneInfo) -> _Block:
    if not event.all_day:
        return _Block(_instant(event.start), _instant(event.end), his=True)
    # An all-day event is its dates, as mgraphctl shows it, whatever zone its midnights name.
    first = event.start.at.date()
    after = max(event.end.at.date(), first + _ONE_DAY)
    return _Block(
        datetime.combine(first, time(), zone).astimezone(UTC),
        datetime.combine(after, time(), zone).astimezone(UTC),
        his=False,
    )


def _starts(first: datetime, last: datetime, zone: ZoneInfo) -> Iterator[datetime]:
    """`first` and each hour and half hour of his clock after it, up to `last`, in UTC, so that a
    step is elapsed time across a clock change."""
    at = first.astimezone(UTC)
    local = first.astimezone(zone)
    past = timedelta(
        minutes=local.minute, seconds=local.second, microseconds=local.microsecond
    ) % _STEP
    following = at - past + _STEP
    while at <= last:
        yield at
        at, following = following, following + _STEP


def _weighed(
    hard: Preferences, soft: Preferences, working_hours: WorkingHours | None
) -> tuple[Preferences, ...]:
    """Each soft preference alone, so that each counts once. His mailbox's working hours stand in
    for the start, the end and the days he set no preference for (suggestions spec R-76)."""
    earliest, latest, days = soft.earliest, soft.latest, soft.days
    if working_hours is not None:
        if earliest is None and hard.earliest is None:
            earliest = working_hours.start
        if latest is None and hard.latest is None:
            latest = working_hours.end
        if days is None and hard.days is None:
            days = working_hours.days
    return (
        Preferences(earliest=earliest),
        Preferences(latest=latest),
        Preferences(days=days),
        Preferences(days_off=soft.days_off),
        Preferences(gap=soft.gap),
        Preferences(notice=soft.notice),
        Preferences(most_a_day=soft.most_a_day),
    )


def _against(
    rule: Preferences,
    slot: tuple[datetime, datetime],
    blocks: Iterable[_Block],
    meetings: tuple[date, ...],
    now: datetime,
) -> bool:
    """Whether `slot`, in his zone, goes against anything `rule` sets but its length."""
    start, end = slot
    first, last = start.date(), (end - timedelta(microseconds=1)).date()
    days = {first, last}
    gap = rule.gap
    return (
        (rule.earliest is not None and start.time() < rule.earliest)
        or (
            rule.latest is not None
            # An end on a later date is past any time of the start's day.
            and (end.date() != first or end.time() > rule.latest)
        )
        or (rule.days is not None and any(day.weekday() not in rule.days for day in days))
        or not days.isdisjoint(rule.days_off)
        or (rule.notice is not None and start < now + rule.notice)
        or (rule.most_a_day is not None and meetings.count(first) >= rule.most_a_day)
        or (
            gap is not None
            and any(
                block.his
                and start.astimezone(UTC) < block.end + gap
                and end.astimezone(UTC) > block.start - gap
                for block in blocks
            )
        )
    )
