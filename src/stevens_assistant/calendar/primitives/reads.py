"""The calendar's read primitives C1 to C7 and C34 (Stevens project,
`docs/areas/assistant/areas/calendar/design/calendar.md`, "Pieces"): one function per action.

Each has a function that builds its `Call` and one that reads its answer; the primitive joins them
around `submit`, which makes a read at once. Each takes IDs, never display names.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

from stevens_assistant.calendar.primitives.shared import (
    Submit,
    answer_of,
    check_time_zone,
)
from stevens_assistant.calls import Asker, Call, Command, ItemVersion, Route
from stevens_assistant.m365.errors import NotFoundOrInvalid, ProgramFailed
from stevens_assistant.writes.effects import is_graph_id

_NOT_AN_ANSWER = (ValueError, LookupError, TypeError, AttributeError, RecursionError)
"""What reading an answer of the wrong shape raises."""


@dataclass(frozen=True)
class When:
    """Graph's `dateTimeTimeZone`: a time without an offset, in the zone named beside it."""

    at: datetime
    time_zone: str


@dataclass(frozen=True)
class Event:
    """An event as a list or a calendar view gives it, without its text."""

    item: ItemVersion
    subject: str
    start: When
    end: When
    all_day: bool
    kind: str
    """Graph's `type`: singleInstance, occurrence, exception or seriesMaster."""
    series: str | None
    """The ID of its series, for an occurrence or an exception."""
    place: str
    organizer: str | None
    """The organiser's address."""
    organizer_name: str | None
    show_as: str
    cancelled: bool
    attendees: tuple[Attendee, ...] = ()
    """Its attendees with an address, which only the delta read gives (`event_changes_page_in`),
    for the take-in's records; every other read leaves it empty, so what a session reads of an
    event is unchanged."""


@dataclass(frozen=True)
class EventList:
    """The events of a calendar, each series once. `whole` is False where softeria's cap stopped the
    paging, and he is told the list is not whole (the design's "Order of steps", C1, C4 and C31)."""

    events: tuple[Event, ...]
    whole: bool = True


@dataclass(frozen=True)
class Attendee:
    address: str
    name: str
    kind: str
    """required, optional or resource."""
    response: str
    """none, organizer, tentativelyAccepted, accepted, declined or notResponded."""


@dataclass(frozen=True)
class Repeat:
    """Graph's `patternedRecurrence`, as much of it as says when an event repeats."""

    kind: str
    """daily, weekly, absoluteMonthly, relativeMonthly, absoluteYearly or relativeYearly."""
    interval: int
    days: tuple[str, ...]
    ends: str
    """endDate, noEnd or numbered."""
    first: date
    last: date | None
    occurrences: int | None
    day_of_month: int | None = None
    """Graph's `dayOfMonth`, of an absoluteMonthly or absoluteYearly pattern."""
    month: int | None = None
    """1 to 12, of an absoluteYearly or relativeYearly pattern."""
    index: str | None = None
    """first, second, third, fourth or last: which of `days` in the month, of a relativeMonthly or
    relativeYearly pattern."""
    first_day_of_week: str | None = None
    """Graph's `firstDayOfWeek`, of a weekly pattern."""


@dataclass(frozen=True)
class EventDetail:
    """One event as a read of it gives it, its times in the zone the read was asked for."""

    event: Event
    body: str
    attendees: tuple[Attendee, ...]
    reminder: int | None
    """Minutes before its start; None where no reminder is on."""
    categories: tuple[str, ...]
    join_url: str | None
    repeat: Repeat | None
    organises: bool | None
    """Graph's `isOrganizer`: False for an invitation; None where the answer does not say."""
    response: str
    """His own answer, Graph's `responseStatus` (R-365): the values an attendee's answer takes, or
    "" where the answer does not say."""


# C1, the events of his calendar, each series once


def list_events(submit: Submit, asked_by: Asker) -> EventList:
    """Every event of his main calendar, each repeating event once as its series."""
    return events_in(answer_of(submit, events_call(asked_by)))


def events_call(asked_by: Asker) -> Call:
    """softeria's events list, not mgraphctl's `calendar list`, which expands repeats
    (`mgraphctl.G33`); every page, because softeria gives the first only otherwise (`softeria.F80`)."""
    inputs = {"fetchAllPages": True}
    return Call(
        Command.of_inputs(Route.SOFTERIA, "list-calendar-events", inputs), asked_by
    )


def events_in(answer: str) -> EventList:
    """softeria's answer for an events list. Raises `ProgramFailed` where it is no list of events, or
    stopped before its last page without saying a cap stopped it."""
    try:
        listing: Any = json.loads(answer)
        capped = listing.get("_meta", {}).get("result_has_more") is True
        if "@odata.nextLink" in listing and not capped:
            raise ProgramFailed("softeria's list of the calendar's events is not whole")
        events = [_event(event) for event in listing["value"]]
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed("softeria's answer is not a list of events") from error
    return EventList(_once_each(events), whole=not capped)


# C4, the events of one of his other calendars, or one shared with him, each series once


def list_calendar_events(submit: Submit, calendar: str, asked_by: Asker) -> EventList:
    """Every event of the calendar with the ID `calendar`, each repeating event once. A calendar
    shared with him is reached by the ID of its copy among his calendars (`actions.C4`)."""
    return events_in(answer_of(submit, calendar_events_call(calendar, asked_by)))


def list_calendar_events_by_immutable_id(
    submit: Submit, calendar: str, asked_by: Asker
) -> EventList:
    """As `list_calendar_events`, each event named by its immutable ID, by `api` a page at a time,
    every page followed, so the list is whole (records R-66)."""
    call = calendar_events_by_immutable_id_call(calendar, asked_by)
    events: list[Event] = []
    followed: set[str] = set()
    while True:
        page, link = _view_page_in(answer_of(submit, call))
        events.extend(page)
        if link is None:
            return EventList(_once_each(events))
        if link in followed:
            raise ProgramFailed("Graph's pages of the calendar lead back to one given before")
        followed.add(link)
        call = calendar_events_by_immutable_id_call(calendar, asked_by, link=link)


def calendar_events_by_immutable_id_call(
    calendar: str, asked_by: Asker, *, link: str | None = None
) -> Call:
    """The first request, or the next page's `link` as Graph gave it. Raises `NotFoundOrInvalid`
    for a link that leads anywhere but to this calendar's events on Graph's v1.0 interface,
    because the call carries his token."""
    _check_id(calendar, "calendar")
    if link is None:
        query = (f"$select={_RANGE_FIELDS}", f"$top={_TAKE_IN_PAGE}")
        path = f"/me/calendars/{calendar}/events"
        arguments = ("GET", path, *(p for q in query for p in ("--query", q)))
    else:
        named = re.escape(calendar)
        pattern = rf"https://graph\.microsoft\.com/v1\.0/me/calendars/{named}/events\?[^\s#]+"
        if not re.fullmatch(pattern, link, re.IGNORECASE):
            raise NotFoundOrInvalid("this is not a link to the calendar's events")
        arguments = ("GET", link)
    header = ("--header", f"Prefer: {TAKE_IN_IMMUTABLE_IDS}")
    return Call(Command(Route.MGRAPHCTL, "api", (*arguments, *header, "--json")), asked_by)


def calendar_events_call(calendar: str, asked_by: Asker) -> Call:
    _check_id(calendar, "calendar")
    inputs = {"calendarId": calendar, "fetchAllPages": True}
    return Call(
        Command.of_inputs(Route.SOFTERIA, "list-specific-calendar-events", inputs),
        asked_by,
    )


def _check_id(item: str, kind: str) -> None:
    """An ID goes into a Graph path, where `..`, for one, would reach another item, and into
    mgraphctl's command line, where one that starts with `-` would be read as an option."""
    if not is_graph_id(item) or item.startswith("-"):
        raise NotFoundOrInvalid(f"this is not the ID of a {kind}")


def _once_each(events: list[Event]) -> tuple[Event, ...]:
    """An event two pages hold is kept once, as listed first."""
    kept: dict[str, Event] = {}
    for event in events:
        kept.setdefault(event.item.item, event)
    return tuple(kept.values())


def _event(event: dict[str, Any]) -> Event:
    """Graph's event: any field but its ID, start and end may be missing."""
    return Event(
        item=ItemVersion(_text(event["id"]), event.get("changeKey")),
        subject=event.get("subject") or "",
        start=_when(event["start"]),
        end=_when(event["end"]),
        all_day=bool(event.get("isAllDay")),
        kind=event.get("type") or "",
        series=event.get("seriesMasterId"),
        place=_inner(event.get("location"), "displayName") or "",
        organizer=_address(event.get("organizer")),
        organizer_name=_name(event.get("organizer")),
        show_as=event.get("showAs") or "",
        cancelled=bool(event.get("isCancelled")),
    )


def _attendees_of(event: dict[str, Any]) -> tuple[Attendee, ...]:
    return tuple(
        attendee
        for entry in event.get("attendees") or ()
        if (attendee := _listed_attendee(entry)) is not None
    )


def _listed_attendee(entry: Any) -> Attendee | None:
    """An attendee of a list or delta entry, or None where it gives no address, so that one such
    attendee does not fail the whole read."""
    address = _address(entry)
    if not address:
        return None
    return Attendee(
        address=address,
        name=_name(entry) or "",
        kind=_inner(entry, "type") or "",
        response=_inner(entry.get("status"), "response") or "",
    )


def _when(when: dict[str, Any]) -> When:
    at = datetime.fromisoformat(_text(when["dateTime"]))
    if at.tzinfo is not None:
        raise ValueError("Graph's dateTimeTimeZone carries no offset")
    return When(at, _text(when["timeZone"]))


def _inner(outer: Any, key: str) -> str | None:
    """The text at `key` of `outer`, which Graph may leave out or set to null."""
    match outer:
        case {**fields} if isinstance(found := fields.get(key), str):
            return found
        case _:
            return None


def _text(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{value!r} is not a text")
    return value


def _address(person: Any) -> str | None:
    match person:
        case {"emailAddress": {"address": str(address)}}:
            return address
        case _:
            return None


def _name(person: Any) -> str | None:
    match person:
        case {"emailAddress": {"name": str(name)}}:
            return name or None
        case _:
            return None


# C2, one event


def read_event(
    submit: Submit, event: str, time_zone: str, asked_by: Asker, *, html: bool = False
) -> EventDetail:
    """The event with the ID `event`, its times in `time_zone`, the zone his mailbox settings give.
    `html` reads its body as HTML (`event_call`)."""
    return event_in(answer_of(submit, event_call(event, time_zone, asked_by, html=html)))


def event_call(event: str, time_zone: str, asked_by: Asker, *, html: bool = False) -> Call:
    """`--tz` always, because mgraphctl's own default is the laptop's zone, not his mailbox's
    (`mgraphctl.G31`; R-365); first, because it is mgraphctl's root option, which `writes` moves
    before the subcommand (`writes.effects.without_his_zone`). `html` asks for the body as HTML,
    the only form in which its hidden text can be found (arrivals R-114); mgraphctl gives it as
    text otherwise."""
    _check_id(event, "event")
    check_time_zone(time_zone)
    arguments = ("--tz", time_zone, event, *(("--html",) if html else ()), "--json")
    return Call(Command(Route.MGRAPHCTL, "calendar get", arguments), asked_by)


def event_in(answer: str) -> EventDetail:
    """mgraphctl's answer for one event. Raises `ProgramFailed` where it is no event."""
    try:
        event: Any = json.loads(answer)
        return EventDetail(
            event=_event(event),
            body=_inner(event.get("body"), "content") or "",
            attendees=tuple(
                _attendee(attendee) for attendee in event.get("attendees") or ()
            ),
            reminder=(
                int(event["reminderMinutesBeforeStart"])
                if event.get("isReminderOn")
                else None
            ),
            categories=tuple(
                _text(category) for category in event.get("categories") or ()
            ),
            join_url=_inner(event.get("onlineMeeting"), "joinUrl"),
            repeat=_repeat(event["recurrence"]) if event.get("recurrence") else None,
            organises=(
                event["isOrganizer"] if isinstance(event.get("isOrganizer"), bool) else None
            ),
            response=_inner(event.get("responseStatus"), "response") or "",
        )
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed("mgraphctl's answer is not an event") from error


def _attendee(attendee: dict[str, Any]) -> Attendee:
    person = attendee["emailAddress"]
    return Attendee(
        address=_text(person["address"]),
        name=person.get("name") or "",
        kind=attendee.get("type") or "",
        response=_inner(attendee.get("status"), "response") or "",
    )


def _repeat(recurrence: dict[str, Any]) -> Repeat:
    pattern, span = recurrence["pattern"], recurrence["range"]
    kind = _text(pattern["type"])
    ends = _text(span["type"])
    # Graph fills the fields a type does not use with 0 or "first", so each is read by its type.
    return Repeat(
        kind=kind,
        interval=int(pattern["interval"]),
        days=tuple(_text(day) for day in pattern.get("daysOfWeek") or ()),
        ends=ends,
        first=date.fromisoformat(span["startDate"]),
        last=date.fromisoformat(span["endDate"]) if ends == "endDate" else None,
        occurrences=int(span["numberOfOccurrences"]) if ends == "numbered" else None,
        day_of_month=(
            int(pattern["dayOfMonth"])
            if kind in ("absoluteMonthly", "absoluteYearly")
            else None
        ),
        month=(
            int(pattern["month"]) if kind in ("absoluteYearly", "relativeYearly") else None
        ),
        index=(
            # Graph's default where a relative pattern names none.
            (pattern.get("index") or "first")
            if kind in ("relativeMonthly", "relativeYearly")
            else None
        ),
        first_day_of_week=(
            _inner(pattern, "firstDayOfWeek") if kind == "weekly" else None
        ),
    )


# C3, one calendar between two times, each occurrence on its own

_ONE_DAY = timedelta(days=1)


@dataclass(frozen=True)
class RangeRun:
    """What one `calendar list` run gives: its events, and whether it stopped at mgraphctl's cap of
    200 (`mgraphctl.G32`)."""

    events: tuple[Event, ...]
    truncated: bool


def see_range(
    submit: Submit,
    start: datetime,
    end: datetime,
    asked_by: Asker,
    *,
    calendar: str | None = None,
) -> tuple[Event, ...]:
    """Each event of his main calendar, or of the calendar with the ID `calendar`, that overlaps
    `start` to `end`, each occurrence of a repeating event on its own. A calendar shared with him is
    reached by the ID of its copy among his calendars (`actions.C3`).

    A run marked truncated is split in two and each half run again (the design's "Order of steps");
    one still truncated over a range of one day raises `ProgramFailed` naming the day."""
    run = range_in(
        answer_of(submit, range_call(start, end, asked_by, calendar=calendar))
    )
    if not run.truncated:
        return run.events
    if end - start <= _ONE_DAY:
        raise ProgramFailed(
            f"{start.date().isoformat()} holds more events than mgraphctl lists in one run"
        )
    halfway = (start + (end - start) / 2).replace(microsecond=0)
    halves = (
        see_range(submit, start, halfway, asked_by, calendar=calendar),
        see_range(submit, halfway, end, asked_by, calendar=calendar),
    )
    return _once_each([event for half in halves for event in half])


_RANGE_FIELDS = (
    "id,changeKey,subject,start,end,isAllDay,type,seriesMasterId,location,organizer,showAs,"
    "isCancelled"
)
"""Every field `_event` reads. mgraphctl's own `$select` for `calendar list` leaves out `type` and
`changeKey` (mgraphctl 0.6.0 `LIST_SELECT`)."""


def range_call(
    start: datetime, end: datetime, asked_by: Asker, *, calendar: str | None = None
) -> Call:
    """A calendar by its ID only: mgraphctl resolves a name by reading his calendars, which a dry
    run would then do (the design's "Data")."""
    _check_range(start, end)
    if calendar is not None:
        _check_id(calendar, "calendar")
    arguments = (
        *("--start", start.isoformat(), "--end", end.isoformat()),
        # `id:` makes mgraphctl take the value as an ID: one shorter than an opaque ID it would look
        # up as a calendar's name (mgraphctl 0.6.0 `resolve_calendar`).
        *(("--calendar", f"id:{calendar}") if calendar is not None else ()),
        *("--select", _RANGE_FIELDS),
        *("--all", "--json"),
    )
    return Call(Command(Route.MGRAPHCTL, "calendar list", arguments), asked_by)


# C3 and C2 as the take-in reads them, by immutable ID (records R-66)

TAKE_IN_IMMUTABLE_IDS = 'IdType="ImmutableId"'
"""The preference by which Graph names each event by the ID a move leaves unchanged. mgraphctl's
`calendar list` and `calendar get` cannot send it, so the take-in's reads go by `api`."""

_TAKE_IN_PAGE = 100
"""Events a page of the take-in's range read asks for; each next link is followed to the last."""

_VIEW_LINK = re.compile(
    r"https://graph\.microsoft\.com/v1\.0/me/calendarView\?[^\s#]+", re.IGNORECASE
)
"""A next link of his main calendar's view, called whole, as Graph gave it."""


def see_range_by_immutable_id(
    submit: Submit, start: datetime, end: datetime, asked_by: Asker
) -> tuple[Event, ...]:
    """As `see_range` for his main calendar, each event named by its immutable ID and its times in
    UTC, as C34 gives them, every page followed, so that no run is truncated."""
    call = range_by_immutable_id_call(start, end, asked_by)
    events: list[Event] = []
    followed: set[str] = set()
    while True:
        page, link = _view_page_in(answer_of(submit, call))
        events.extend(page)
        if link is None:
            return _once_each(events)
        if link in followed:
            raise ProgramFailed("Graph's pages of his calendar lead back to one given before")
        followed.add(link)
        call = range_by_immutable_id_call(start, end, asked_by, link=link)


def range_by_immutable_id_call(
    start: datetime, end: datetime, asked_by: Asker, *, link: str | None = None
) -> Call:
    """The first request of the range, or the next page's `link` as Graph gave it. Raises
    `NotFoundOrInvalid` for a link that leads anywhere but to his calendar's view on Graph's v1.0
    interface, because the call carries his token."""
    _check_range(start, end)
    if link is None:
        query = (
            f"startDateTime={_utc_text(start)}",
            f"endDateTime={_utc_text(end)}",
            f"$select={_RANGE_FIELDS}",
            f"$top={_TAKE_IN_PAGE}",
        )
        arguments = ("GET", "/me/calendarView", *(p for q in query for p in ("--query", q)))
    else:
        if not _VIEW_LINK.fullmatch(link):
            raise NotFoundOrInvalid("this is not a link to his calendar's view")
        arguments = ("GET", link)
    header = ("--header", f"Prefer: {TAKE_IN_IMMUTABLE_IDS}")
    return Call(Command(Route.MGRAPHCTL, "api", (*arguments, *header, "--json")), asked_by)


def _view_page_in(answer: str) -> tuple[list[Event], str | None]:
    try:
        page: Any = json.loads(answer)
        link = page.get("@odata.nextLink")
        if link is not None and not isinstance(link, str):
            raise TypeError("a next link is a text")
        return [_event(event) for event in page["value"]], link
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed("Graph's answer is not a page of events") from error


def read_event_by_immutable_id(
    submit: Submit, event: str, time_zone: str, asked_by: Asker
) -> EventDetail:
    """As `read_event`, the event named in the answer by its immutable ID."""
    return event_in(answer_of(submit, event_by_immutable_id_call(event, time_zone, asked_by)))


def event_by_immutable_id_call(event: str, time_zone: str, asked_by: Asker) -> Call:
    """`calendar get`'s read by `api`: the whole event, its times in `time_zone` and its body as
    text, as mgraphctl asks, in one `Prefer` header, since mgraphctl keeps only the last of two."""
    _check_id(event, "event")
    check_time_zone(time_zone)
    prefer = (
        f'Prefer: outlook.timezone="{time_zone}", outlook.body-content-type="text", '
        + TAKE_IN_IMMUTABLE_IDS
    )
    arguments = ("GET", f"/me/events/{event}", "--header", prefer, "--json")
    return Call(Command(Route.MGRAPHCTL, "api", arguments), asked_by)


def _check_range(start: datetime, end: datetime) -> None:
    if start.tzinfo is None or end.tzinfo is None:
        raise NotFoundOrInvalid("a range's times need their offset")
    if not start < end:
        raise NotFoundOrInvalid("a range ends after it starts")


def range_in(answer: str) -> RangeRun:
    """mgraphctl's answer for one `calendar list` run. Raises `ProgramFailed` where it is no list
    of events."""
    try:
        listing: Any = json.loads(answer)
        truncated = listing.get("truncated", False)
        if not isinstance(truncated, bool):
            raise TypeError("truncated is true or false")
        return RangeRun(tuple(_event(event) for event in listing["items"]), truncated)
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed("mgraphctl's answer is not a list of events") from error


# C5, a search of his events


@dataclass(frozen=True)
class FoundEvent:
    """An event as Microsoft Search gives it: `summary` holds the words matched, each marked."""

    item: str
    subject: str
    summary: str
    start: When
    end: When


def search_events(
    submit: Submit, query: str, asked_by: Asker
) -> tuple[FoundEvent, ...]:
    """The events of his main calendar that `query` finds; Microsoft Search reaches no other
    (`actions.C5`). Raises `ProgramFailed` where mgraphctl's cap of 200 cut the hits short."""
    return search_in(answer_of(submit, search_call(query, asked_by)))


def search_call(query: str, asked_by: Asker) -> Call:
    """mgraphctl's own search, not softeria's, which needs `--org-mode` (`softeria.F7`)."""
    if not query.strip():
        raise NotFoundOrInvalid("a search needs a word to find")
    if query.startswith("-"):  # mgraphctl would read it as an option.
        raise NotFoundOrInvalid(f"{query!r} cannot be searched for")
    arguments = (query, "--type", "event", "--all", "--json")
    return Call(Command(Route.MGRAPHCTL, "search", arguments), asked_by)


def search_in(answer: str) -> tuple[FoundEvent, ...]:
    """mgraphctl's answer for a search of events. Raises `ProgramFailed` where it is no list of hits,
    or not the whole of one."""
    try:
        listing: Any = json.loads(answer)
        if listing.get("truncated", False) is not False:
            raise ProgramFailed("mgraphctl's list of the events found is not whole")
        hits = [_found(hit) for hit in listing["items"]]
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed(
            "mgraphctl's answer is not a list of events found"
        ) from error
    kept: dict[str, FoundEvent] = {}
    for hit in hits:
        kept.setdefault(hit.item, hit)
    return tuple(kept.values())


def _found(hit: dict[str, Any]) -> FoundEvent:
    event = hit["resource"]
    return FoundEvent(
        item=_path_id(_text(hit["hitId"])),
        subject=event.get("subject") or "",
        summary=hit.get("summary") or "",
        start=_searched_when(event["start"]),
        end=_searched_when(event["end"]),
    )


def _path_id(hit_id: str) -> str:
    """Microsoft Search writes an event's ID in base64's `/` and `+`; Graph's event paths take it
    with `-` and `_` in their places."""
    return hit_id.translate(str.maketrans("/+", "-_"))


def _searched_when(when: dict[str, Any]) -> When:
    """Microsoft Search, unlike Graph's calendar, marks its UTC times as UTC (`Z`), and `_when`
    takes a time without the mark. A mark beside another zone, or any other offset, stays on."""
    time = _text(when["dateTime"])
    if when["timeZone"] == "UTC":
        time = re.sub(r"(Z|\+00:00)\Z", "", time)
    return _when({**when, "dateTime": time})


# C6, the free and busy times of people or rooms

_STATUSES = frozenset(
    {"free", "tentative", "busy", "oof", "workingElsewhere", "unknown"}
)
"""Graph's `freeBusyStatus`."""


@dataclass(frozen=True)
class Busy:
    """One schedule item: `status` is one of Graph's six, working elsewhere among them."""

    status: str
    start: When
    end: When


@dataclass(frozen=True)
class Schedule:
    """One person's or room's schedule items; `error` is Graph's word where it could not read it."""

    person: str
    items: tuple[Busy, ...]
    error: str | None = None


def free_busy(
    submit: Submit,
    people: tuple[str, ...],
    start: datetime,
    end: datetime,
    asked_by: Asker,
) -> tuple[Schedule, ...]:
    """The schedule of each person or room in `people`, by address, from `start` to `end`."""
    return free_busy_in(
        answer_of(submit, free_busy_call(people, start, end, asked_by)), people
    )


def free_busy_call(
    people: tuple[str, ...], start: datetime, end: datetime, asked_by: Asker
) -> Call:
    """mgraphctl's own command, not softeria's, which needs `--org-mode` (`softeria.F52`); its JSON
    output, because its text shows working elsewhere as free (`mgraphctl.G36`; R-369). `--users`
    takes one address and is repeated for each; mgraphctl refuses a second value after one."""
    _check_addresses(people)
    _check_range(start, end)
    arguments = (
        *_each("--users", people),
        *("--start", start.isoformat(), "--end", end.isoformat()),
        "--json",
    )
    return Call(Command(Route.MGRAPHCTL, "calendar availability", arguments), asked_by)


def free_busy_in(answer: str, people: tuple[str, ...]) -> tuple[Schedule, ...]:
    """mgraphctl's answer for the schedules of `people`. Raises `ProgramFailed` where it is no list
    of schedules, or lacks one of theirs. Each status is read from the schedule items, never from
    `availabilityView`, which gives working elsewhere as free (`actions.C6`)."""
    try:
        listing: Any = json.loads(answer)
        found = tuple(_schedule(information) for information in listing["items"])
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed("mgraphctl's answer is not a list of schedules") from error
    read = {schedule.person.casefold() for schedule in found}
    if any(person.casefold() not in read for person in people):
        raise ProgramFailed("mgraphctl's list of schedules is not whole")
    return found


def _schedule(information: dict[str, Any]) -> Schedule:
    person = _text(information["scheduleId"])
    if (error := information.get("error")) is not None:
        return Schedule(person, (), _text(error["message"]))
    return Schedule(person, tuple(_busy(item) for item in information["scheduleItems"]))


def _busy(item: dict[str, Any]) -> Busy:
    status = item["status"]
    if status not in _STATUSES:
        raise ValueError(f"{status!r} is not one of Graph's statuses")
    return Busy(status, _when(item["start"]), _when(item["end"]))


def _each(option: str, values: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(part for value in values for part in (option, value))


def _check_addresses(people: tuple[str, ...]) -> None:
    """Each address is one argument mgraphctl reads as an address, not an option."""
    if not people:
        raise NotFoundOrInvalid("free times are read for at least one person")
    for address in people:
        if (
            "@" not in address
            or address.startswith("-")
            or "," in address
            or any(character.isspace() for character in address)
        ):
            raise NotFoundOrInvalid(f"{address!r} is not one address")


# C7, meeting times at which the people named and he are free


@dataclass(frozen=True)
class Availability:
    address: str
    availability: str


@dataclass(frozen=True)
class Suggestion:
    """A time Graph suggests, with how free he and each attendee are then."""

    start: When
    end: When
    confidence: float
    his_availability: str
    attendees: tuple[Availability, ...]


@dataclass(frozen=True)
class MeetingTimes:
    """The times found; where there are none, `empty_reason` is Graph's reason."""

    suggestions: tuple[Suggestion, ...]
    empty_reason: str = ""


def find_meeting_times(
    submit: Submit,
    attendees: tuple[str, ...],
    minutes: int,
    start: datetime,
    end: datetime,
    asked_by: Asker,
) -> MeetingTimes:
    """Times between `start` and `end` for a meeting of `minutes`, at which each of `attendees`, by
    address and each required, and he are free."""
    return meeting_times_in(
        answer_of(submit, meeting_times_call(attendees, minutes, start, end, asked_by))
    )


def meeting_times_call(
    attendees: tuple[str, ...],
    minutes: int,
    start: datetime,
    end: datetime,
    asked_by: Asker,
) -> Call:
    """mgraphctl's own command, not softeria's, which needs `--org-mode` (`softeria.F53`).
    `--attendees` is repeated for each address, and the duration carries its unit, which mgraphctl
    requires."""
    _check_addresses(attendees)
    if minutes <= 0:
        raise NotFoundOrInvalid("a meeting lasts at least a minute")
    _check_range(start, end)
    arguments = (
        *_each("--attendees", attendees),
        *("--duration", f"{minutes}m"),
        *("--start", start.isoformat(), "--end", end.isoformat()),
        "--json",
    )
    return Call(Command(Route.MGRAPHCTL, "calendar find-times", arguments), asked_by)


def meeting_times_in(answer: str) -> MeetingTimes:
    """mgraphctl's answer for the times found. Raises `ProgramFailed` where it is none."""
    try:
        result: Any = json.loads(answer)
        return MeetingTimes(
            tuple(_suggestion(found) for found in result["meetingTimeSuggestions"]),
            result.get("emptySuggestionsReason") or "",
        )
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed(
            "mgraphctl's answer is not a list of meeting times"
        ) from error


def _suggestion(found: dict[str, Any]) -> Suggestion:
    slot = found["meetingTimeSlot"]
    return Suggestion(
        start=_when(slot["start"]),
        end=_when(slot["end"]),
        confidence=float(found["confidence"]),
        his_availability=found.get("organizerAvailability") or "",
        attendees=tuple(
            Availability(
                _text(each["attendee"]["emailAddress"]["address"]), each["availability"]
            )
            for each in found.get("attendeeAvailability") or ()
        ),
    )


# C34, the events of his calendar changed since the previous read


@dataclass(frozen=True)
class EventChanges:
    """The events changed and removed since the read whose state was given; `state` is the delta
    link the next read is given."""

    changed: tuple[Event, ...]
    removed: tuple[Removed, ...]
    state: str


def event_changes(
    submit: Submit,
    asked_by: Asker,
    state: str | None = None,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    immutable_ids: bool = False,
) -> EventChanges:
    """The events of his main calendar changed since the read that gave `state`, its delta link,
    each occurrence of a repeating event on its own. With no state, a first read of the range
    `start` to `end`, which gives every event in it. Follows each next link to the last page.

    An event two pages give is kept once, as the later gives it, since each page is later than the
    one before. Graph resends a whole series when one occurrence changes, and an occurrence the
    organiser cancelled is missing from what it resends (R1 item 61, section 5); each event is
    given as Graph holds it. `immutable_ids`, as the take-in reads, names each event by its
    immutable ID on every page (records R-66); a delta link serves either form."""
    call = event_changes_call(asked_by, state, start=start, end=end, immutable_ids=immutable_ids)
    latest: dict[str, Event | Removed] = {}
    followed: set[str] = set()
    while True:
        page = event_changes_page_in(_answer_or_restart(submit, call))
        for found in (*page.changed, *page.removed):
            key = found.item.item if isinstance(found, Event) else found.item
            latest.pop(key, None)
            latest[key] = found
        if page.delta_link is not None:
            return EventChanges(
                tuple(found for found in latest.values() if isinstance(found, Event)),
                tuple(found for found in latest.values() if isinstance(found, Removed)),
                page.delta_link,
            )
        assert (
            page.next_link is not None
        )  # The page reader gives one link or the other.
        if page.next_link in followed:
            raise ProgramFailed(
                "mgraphctl's pages of changes lead back to one given before"
            )
        followed.add(page.next_link)
        call = event_changes_call(asked_by, page.next_link, immutable_ids=immutable_ids)


class ChangesExpired(NotFoundOrInvalid):
    """Graph no longer takes the delta link, or cannot read its token: the caller starts again with
    a first read, given no state (`actions.C34`)."""


_RESTART = re.compile(
    r"^error\[(?:(?i:syncStateNotFound)\]|BadRequest\]: Badly formed token\.)",
    re.MULTILINE,
)
"""mgraphctl's texts for a link to start again from: a 40X such as `syncStateNotFound` (R1 item 61,
section 3), and 400 `BadRequest` "Badly formed token." (section 5). Not every 400 is one. A 410
Gone is one whatever its text, told by the status the route keeps (`M365Error.status`)."""


def _answer_or_restart(submit: Submit, call: Call) -> str:
    try:
        return answer_of(submit, call)
    except NotFoundOrInvalid as error:
        if error.status == 410 or _RESTART.search(str(error)):
            raise ChangesExpired(str(error)) from error
        raise


_DELTA_LINK = re.compile(
    r"https://graph\.microsoft\.com/v1\.0/me/calendarView/delta\?[^\s#]+", re.IGNORECASE
)
"""A next or delta link of his main calendar's view, the only calendar v1.0 documents a delta query
on (`actions.C34`). Its token is opaque; it is called whole, as Graph gave it."""


def event_changes_call(
    asked_by: Asker,
    state: str | None = None,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    immutable_ids: bool = False,
) -> Call:
    """The call for `state`: the next or delta link a previous answer gave, or, where there is none,
    the first request, which alone takes the range `start` to `end` (`actions.C34`). mgraphctl's
    `api` without `--all`, because with it mgraphctl drops both links (R1 item 61, section 4)."""
    if state is None:
        if start is None or end is None:
            raise NotFoundOrInvalid("a first read of changes needs its range")
        _check_range(start, end)
        path = (
            "/me/calendarView/delta"
            f"?startDateTime={_utc_text(start)}&endDateTime={_utc_text(end)}"
        )
    else:
        if start is not None or end is not None:
            raise NotFoundOrInvalid(
                "a delta link carries its range; none is given with it"
            )
        if not _DELTA_LINK.fullmatch(state):
            raise NotFoundOrInvalid("this is not a delta link of his calendar")
        path = state
    header = ("--header", f"Prefer: {TAKE_IN_IMMUTABLE_IDS}") if immutable_ids else ()
    return Call(Command(Route.MGRAPHCTL, "api", ("GET", path, *header, "--json")), asked_by)


def _utc_text(at: datetime) -> str:
    """In UTC with a Z, so that no `+` of an offset is read in the query as a space."""
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class Removed:
    """An event Graph gives as its ID with `@removed`: deleted, or a meeting its organiser
    cancelled, which Graph gives the same way in the organiser's own feed (R1 item 61, section 5)."""

    item: str
    reason: str


@dataclass(frozen=True)
class ChangesPage:
    """One page of a delta answer: every page but the last has a next link, the last a delta link."""

    changed: tuple[Event, ...]
    removed: tuple[Removed, ...]
    next_link: str | None
    delta_link: str | None


def event_changes_page_in(answer: str) -> ChangesPage:
    """mgraphctl's answer for one page of changes. Raises `ProgramFailed` where it is no page, or
    holds neither link, or both. Each item is given as Graph holds it: how a cancelled meeting or a
    changed or cancelled occurrence shows is still Open in the design (`actions.C34`)."""
    try:
        page: Any = json.loads(answer)
        next_link = _link(page.get("@odata.nextLink"))
        delta_link = _link(page.get("@odata.deltaLink"))
        if (next_link is None) == (delta_link is None):
            raise ValueError("a page has a next link or a delta link, and not both")
        items: list[dict[str, Any]] = page["value"]
        changed = tuple(
            replace(_event(item), attendees=_attendees_of(item))
            for item in items
            if "@removed" not in item
        )
        removed = tuple(_removed(item) for item in items if "@removed" in item)
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed("mgraphctl's answer is not a page of changes") from error
    return ChangesPage(changed, removed, next_link, delta_link)


def _link(link: object) -> str | None:
    if link is None:
        return None
    if not isinstance(link, str) or not _DELTA_LINK.fullmatch(link):
        raise ValueError("a link of a delta answer leads to his calendar's view")
    return link


def _removed(item: dict[str, Any]) -> Removed:
    return Removed(_text(item["id"]), _inner(item["@removed"], "reason") or "")
