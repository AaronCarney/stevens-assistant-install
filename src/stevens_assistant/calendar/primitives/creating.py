"""The calendar's primitives that create events and Teams meetings, and work with series: C8, C9,
C19, C20 and C21 (Stevens project, `docs/areas/assistant/areas/calendar/areas/events/design/events.md`,
"Pieces" and "Data").

Each has a function that builds its `Call` and, where the answer names what the call made, one that
reads it; the primitive joins them around `submit`. Each takes IDs, never display names.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from stevens_assistant.calendar.primitives.changing import Standing, read_standing
from stevens_assistant.calendar.primitives.reads import EventList, event_call, events_in
from stevens_assistant.calendar.primitives.shared import (
    Submit,
    answer_of,
    check_time_zone,
    not_a_time_zone,
)
from stevens_assistant.calls import (
    Asker,
    Call,
    Command,
    EventAfter,
    EventKind,
    ItemVersion,
    Route,
)
from stevens_assistant.gate import Waiting
from stevens_assistant.m365.errors import (
    NoPermission,
    NotFoundOrInvalid,
    OutcomeUnknown,
    ProgramFailed,
)
from stevens_assistant.records import Work
from stevens_assistant.writes import AlreadyDone, Done, Result
from stevens_assistant.writes.effects import is_graph_id


def transaction_id(asked_by: Asker, command: Command) -> str:
    """The `transactionId` of an event's creation: SHA-256 over canonical JSON of who asked (the
    request, or for unasked work the setting's ID) and the call's route, command and arguments,
    given without the transactionId itself, as a UUID-shaped string, the form mgraphctl draws its own
    in (`mgraphctl.G38`). Never drawn at random, so the same creation asked twice under one request
    or setting gives one value, and the check against doing work twice sees one write (events design,
    "Data"). The session and the setting's run are left out, because one request may pass through two
    sessions and a setting runs again, and either's ID would make the event again.

    Raises `ValueError` for an `Asker` that names neither a request nor a setting, such as a run
    with no setting. `writes` allows such a run to write, keyed by its run, with only him to approve
    it (the lead's ruling 4 on the merge of main); this function still refuses it, because it has
    no ID that stays the same when the work runs again. No caller creates an event for such a
    run."""
    if asked_by.request is not None:
        asker = {"request": asked_by.request}
    elif asked_by.setting is not None:
        asker = {"setting": asked_by.setting}
    else:
        raise ValueError("a transactionId is derived from a request or a setting's ID")
    canonical = json.dumps(
        {
            "asker": asker,
            "route": str(command.route),
            "command": command.name,
            "arguments": list(command.arguments),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).digest()
    return str(uuid.UUID(bytes=digest[:16]))


def _with_transaction_id(command: Command, asked_by: Asker) -> Command:
    """`command`, whose last argument is `--json`, with its derived `--transaction-id` before it,
    mgraphctl's hidden option (`mgraphctl.G38`)."""
    *arguments, last = command.arguments
    derived = transaction_id(
        asked_by, Command(command.route, command.name, tuple(arguments))
    )
    return Command(
        command.route, command.name, (*arguments, "--transaction-id", derived, last)
    )


# C8, an event in his calendar; C9, an event in one of his other calendars


@dataclass(frozen=True)
class NewEvent:
    """An event as he asks for it. `start` and `end` carry their zone; `attendees` are required and
    `optional` optional, by address; `reminder` is minutes before the start, None for Graph's own;
    `teams` adds a Teams meeting link (C20)."""

    subject: str
    """The event's title."""
    start: datetime
    """When it starts, a date-time with its offset."""
    end: datetime
    """When it ends, after `start`, a date-time with its offset."""
    attendees: tuple[str, ...] = ()
    """Email addresses of required attendees, each sent an invitation; left out, none."""
    optional: tuple[str, ...] = ()
    """Email addresses of optional attendees, each sent an invitation; left out, none."""
    body: str | None = None
    """The event's text, plain; left out, none."""
    location: str | None = None
    """The place's name; left out, none."""
    reminder: int | None = None
    """Minutes before the start, 0 or more; left out, Outlook's default reminder."""
    categories: tuple[str, ...] = ()
    """Category names; left out, none."""
    teams: bool = False
    """True adds a Teams meeting link; left out, no link is asked for."""


def create_event(
    submit: Submit, new: NewEvent, time_zone: str, asked_by: Asker
) -> Result:
    """Creates `new` in his main calendar; each attendee is sent an invitation (`actions.C8`).
    `time_zone` is the zone his mailbox settings give. `event_made` gives the new event's ID."""
    return submit(create_event_call(new, time_zone, asked_by))


def create_event_call(new: NewEvent, time_zone: str, asked_by: Asker) -> Call:
    """mgraphctl's own `calendar create`, not softeria's tool, because CH-42's order puts a
    program's own command first (`mgraphctl.G38`)."""
    return _create_call(new, time_zone, asked_by, calendar=None)


def create_event_in(
    submit: Submit,
    calendar: str,
    new: NewEvent,
    time_zone: str,
    asked_by: Asker,
    *,
    calendar_version: str | None = None,
) -> Result:
    """Creates `new` in his calendar with the ID `calendar`, from C28 or C29 (`actions.C9`).
    `event_made`, given `calendar`, gives the new event's ID."""
    return submit(
        create_event_in_call(
            calendar, new, time_zone, asked_by, calendar_version=calendar_version
        )
    )


def create_event_in_call(
    calendar: str,
    new: NewEvent,
    time_zone: str,
    asked_by: Asker,
    *,
    calendar_version: str | None = None,
) -> Call:
    """`calendar create --calendar ID` (`mgraphctl.G38`); the call acts on the calendar."""
    _check_id(calendar, "calendar")
    call = _create_call(new, time_zone, asked_by, calendar=calendar)
    return Call(
        call.command,
        asked_by,
        items=(ItemVersion(calendar, calendar_version),),
        event=call.event,
    )


def _create_call(
    new: NewEvent, time_zone: str, asked_by: Asker, *, calendar: str | None
) -> Call:
    zone = _zone(time_zone)
    _check_new(new)
    arguments = (
        *("--tz", time_zone, "--subject", new.subject),
        *("--start", _local(new.start, zone), "--end", _local(new.end, zone)),
        *_each("--attendees", new.attendees),
        *_each("--optional", new.optional),
        *(("--body", new.body) if new.body is not None else ()),
        *(("--location", new.location) if new.location is not None else ()),
        *(("--teams",) if new.teams else ()),
        *(("--reminder", str(new.reminder)) if new.reminder is not None else ()),
        *_each("--category", new.categories),
        # `id:` makes mgraphctl take the value as an ID: one shorter than an opaque ID it would look
        # up as a calendar's name (mgraphctl 0.6.0 `resolve_calendar`).
        *(("--calendar", f"id:{calendar}") if calendar is not None else ()),
        "--json",
    )
    command = _with_transaction_id(
        Command(Route.MGRAPHCTL, "calendar create", arguments), asked_by
    )
    return Call(command, asked_by, event=_new_event_after(new))


def _new_event_after(new: NewEvent) -> EventAfter:
    """A new event with anyone on it is a meeting he organises, and each is sent an invitation."""
    people = (*new.attendees, *new.optional)
    return EventAfter(
        kind=EventKind.OWN_MEETING if people else EventKind.ALONE,
        sends_update=bool(people),
        also_to=people,
    )


def _check_new(new: NewEvent) -> None:
    _check_addresses((*new.attendees, *new.optional))
    if _aware(new.end) <= _aware(new.start):
        raise NotFoundOrInvalid("an event ends after it starts")
    if new.reminder is not None and new.reminder < 0:
        raise NotFoundOrInvalid("a reminder comes before the start, never after it")
    for category in new.categories:
        if not category:
            raise NotFoundOrInvalid("a category has a name")


def event_made(result: Result, *, calendar: str | None = None) -> ItemVersion | None:
    """The new event, or the one the same request made before; None while the creation waits for
    his approval. `calendar` is C9's calendar, which is the call's own item and never the event.
    Raises `OutcomeUnknown` where the answer named no event, because one may have been made."""
    match result:
        case Done(answer=answer):
            items = _named(answer)
        case AlreadyDone(work=Work(items=items)):
            pass
        case AlreadyDone():
            items = ()
        case Waiting():
            return None
    made = [item for item in items if item.item != calendar]
    if not made:
        raise OutcomeUnknown("the answer did not say which event was made")
    return made[0]


# C19, a series: its creation, a change of how it repeats or ends, and its occurrences

_DAYS = frozenset(
    {"sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday"}
)


@dataclass(frozen=True)
class Recurrence:
    """How a series repeats and ends, in the terms of Graph's `patternedRecurrence`. It ends on
    `last` where given, after `occurrences` where given, and never where neither is. `days` are
    Graph's lower-case day names; `index` is first, second, third, fourth or last."""

    kind: Literal[
        "daily",
        "weekly",
        "absoluteMonthly",
        "relativeMonthly",
        "absoluteYearly",
        "relativeYearly",
    ]
    """`absolute...` repeats on a day of the month, `relative...` on e.g. the second Tuesday."""
    first: date
    """The series' start date, `YYYY-MM-DD`; a new series' first event must fall on it."""
    interval: int = 1
    """Every how many days, weeks, months or years, by `kind`; left out, 1."""
    days: tuple[str, ...] = ()
    """Lower-case English day names; needed for `weekly` and `relative...`, else leave out."""
    day_of_month: int | None = None
    """1 to 31; needed for `absolute...` kinds, else leave out."""
    month: int | None = None
    """1 to 12; needed for `...Yearly` kinds, else leave out."""
    index: Literal["first", "second", "third", "fourth", "last"] | None = None
    """Which of `days` in the month, `relative...` kinds only; left out, `first`."""
    first_day_of_week: str | None = None
    """Lower-case day name, `weekly` only; left out, `sunday`."""
    last: date | None = None
    """Last date it may occur, not with `occurrences`; both left out, it never ends."""
    occurrences: int | None = None
    """How many times it happens, 1 or more, not with `last`."""


_NEEDS: dict[str, frozenset[str]] = {
    "daily": frozenset(),
    "weekly": frozenset({"days"}),
    "absoluteMonthly": frozenset({"day_of_month"}),
    "relativeMonthly": frozenset({"days"}),
    "absoluteYearly": frozenset({"day_of_month", "month"}),
    "relativeYearly": frozenset({"days", "month"}),
}
"""What each kind of pattern needs given; `index` and `first_day_of_week` have Graph's defaults."""

_TAKES: dict[str, frozenset[str]] = {
    "daily": frozenset(),
    "weekly": frozenset({"days", "first_day_of_week"}),
    "absoluteMonthly": frozenset({"day_of_month"}),
    "relativeMonthly": frozenset({"days", "index"}),
    "absoluteYearly": frozenset({"day_of_month", "month"}),
    "relativeYearly": frozenset({"days", "index", "month"}),
}


def recurrence_in_graph(recurrence: Recurrence) -> dict[str, dict[str, object]]:
    """The recurrence whole, in Graph's form, every field its kind needs, because softeria checks
    none of them (`softeria.F44`; events design, "Data"). Raises `NotFoundOrInvalid` for one Graph
    would refuse, or read otherwise than he asked, such as days given to a daily pattern."""
    r = recurrence
    given = {
        name
        for name, value in (
            ("days", r.days),
            ("day_of_month", r.day_of_month),
            ("month", r.month),
            ("index", r.index),
            ("first_day_of_week", r.first_day_of_week),
        )
        if value
    }
    if missing := _NEEDS[r.kind] - given:
        raise NotFoundOrInvalid(f"a {r.kind} series needs {', '.join(sorted(missing))}")
    if extra := given - _TAKES[r.kind]:
        raise NotFoundOrInvalid(
            f"a {r.kind} series takes no {', '.join(sorted(extra))}"
        )
    if r.interval < 1:
        raise NotFoundOrInvalid("a series repeats at least every once")
    for day in (*r.days, *((r.first_day_of_week,) if r.first_day_of_week else ())):
        if day not in _DAYS:
            raise NotFoundOrInvalid(f"{day!r} is not one of Graph's day names")
    if r.day_of_month is not None and not 1 <= r.day_of_month <= 31:
        raise NotFoundOrInvalid("a day of the month is from 1 to 31")
    if r.month is not None and not 1 <= r.month <= 12:
        raise NotFoundOrInvalid("a month is from 1 to 12")
    pattern: dict[str, object] = {"type": r.kind, "interval": r.interval}
    if "days" in _TAKES[r.kind]:
        pattern["daysOfWeek"] = list(r.days)
    if r.day_of_month is not None:
        pattern["dayOfMonth"] = r.day_of_month
    if r.month is not None:
        pattern["month"] = r.month
    if "index" in _TAKES[r.kind]:
        pattern["index"] = r.index or "first"
    if r.kind == "weekly":
        pattern["firstDayOfWeek"] = r.first_day_of_week or "sunday"
    return {"pattern": pattern, "range": _range(r)}


def _range(r: Recurrence) -> dict[str, object]:
    if r.last is not None and r.occurrences is not None:
        raise NotFoundOrInvalid(
            "a series ends on a day or after a number of times, not both"
        )
    if r.last is not None:
        if r.last < r.first:
            raise NotFoundOrInvalid("a series ends after it starts")
        return {
            "type": "endDate",
            "startDate": r.first.isoformat(),
            "endDate": r.last.isoformat(),
        }
    if r.occurrences is not None:
        if r.occurrences < 1:
            raise NotFoundOrInvalid("a series happens at least once")
        return {
            "type": "numbered",
            "startDate": r.first.isoformat(),
            "numberOfOccurrences": r.occurrences,
        }
    return {"type": "noEnd", "startDate": r.first.isoformat()}


def create_series(
    submit: Submit,
    new: NewEvent,
    recurrence: Recurrence,
    time_zone: str,
    asked_by: Asker,
) -> Result:
    """Creates `new` in his main calendar, repeating as `recurrence` says from its first
    occurrence; each attendee is sent an invitation (`actions.C19`). `event_made` gives the
    series' ID."""
    return submit(create_series_call(new, recurrence, time_zone, asked_by))


def create_series_call(
    new: NewEvent, recurrence: Recurrence, time_zone: str, asked_by: Asker
) -> Call:
    """softeria's `create-calendar-event`, not mgraphctl, which has no recurrence option
    (`softeria.F44`). The transactionId goes in the body, derived from the rest of it."""
    zone = _zone(time_zone)
    _check_new(new)
    if _aware(new.start).astimezone(zone).date() != recurrence.first:
        raise NotFoundOrInvalid("a series starts on the day of its first event")
    body = _event_body(new, zone, time_zone)
    body["recurrence"] = recurrence_in_graph(recurrence)
    tool = "create-calendar-event"
    derived = transaction_id(
        asked_by, Command.of_inputs(Route.SOFTERIA, tool, {"body": body})
    )
    command = Command.of_inputs(
        Route.SOFTERIA, tool, {"body": {**body, "transactionId": derived}}
    )
    return Call(command, asked_by, event=_new_event_after(new))


def change_series(
    submit: Submit,
    series: str,
    recurrence: Recurrence,
    time_zone: str,
    asked_by: Asker,
    *,
    version: str | None = None,
) -> Result:
    """Reads the series with the ID `series` (C2), then makes it repeat and end as `recurrence`
    says, whole; its attendees are sent the update (`actions.C19`). `version` is the series'
    `changeKey` as last read; `time_zone`, the zone his mailbox settings give, is the read's.
    Raises `NoPermission`, with no change made, where he was invited to it (R-427)."""
    standing = read_standing(submit, series, time_zone, asked_by)
    return submit(
        change_series_call(series, recurrence, time_zone, standing, asked_by, version=version)
    )


def change_series_call(
    series: str,
    recurrence: Recurrence,
    time_zone: str,
    standing: Standing,
    asked_by: Asker,
    *,
    version: str | None = None,
) -> Call:
    """softeria's `update-calendar-event` with the recurrence alone (`softeria.F44`). `standing` is
    the series as read before the change. The series' people stay as they were; Graph sends them
    the change, and where none are on it the gate finds no one to send it to."""
    _check_id(series, "series")
    _check_organises(standing)
    inputs = {
        "eventId": series,
        "body": {"recurrence": recurrence_in_graph(recurrence)},
    }
    return Call(
        Command.of_inputs(Route.SOFTERIA, "update-calendar-event", inputs),
        asked_by,
        items=(ItemVersion(series, version),),
        event=EventAfter(sends_update=True),
        before=(event_call(series, time_zone, asked_by).command,),
    )


def _check_organises(standing: Standing) -> None:
    """On an invitation only its reminder and categories change (R-427, `action-facts.A31`), so a
    series' pattern or a Teams link is changed by its organiser alone."""
    if not standing.organises:
        raise NoPermission(
            "On an invitation only its reminder and categories can be changed. To change the"
            " meeting, propose a new time or ask its organiser."
        )


def list_occurrences(
    submit: Submit,
    calendar: str,
    series: str,
    start: datetime,
    end: datetime,
    asked_by: Asker,
) -> EventList:
    """Each occurrence between `start` and `end` of the series with the ID `series`, in the
    calendar with the ID `calendar`, which softeria's tool needs as well (`softeria.F45`)."""
    return events_in(
        answer_of(submit, occurrences_call(calendar, series, start, end, asked_by))
    )


def occurrences_call(
    calendar: str, series: str, start: datetime, end: datetime, asked_by: Asker
) -> Call:
    """softeria's `list-calendar-event-instances`, every page, because mgraphctl has no
    occurrences call (`softeria.F45`)."""
    _check_id(calendar, "calendar")
    _check_id(series, "series")
    if _aware(end) <= _aware(start):
        raise NotFoundOrInvalid("a range ends after it starts")
    inputs = {
        "calendarId": calendar,
        "eventId": series,
        "startDateTime": _utc(start),
        "endDateTime": _utc(end),
        "fetchAllPages": True,
    }
    return Call(
        Command.of_inputs(Route.SOFTERIA, "list-calendar-event-instances", inputs),
        asked_by,
    )


def _utc(time: datetime) -> str:
    return time.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _event_body(new: NewEvent, zone: ZoneInfo, time_zone: str) -> dict[str, object]:
    """Graph's event, each field `new` gives; its times in his zone, named beside them."""
    body: dict[str, object] = {
        "subject": new.subject,
        "start": _graph_time(new.start, zone, time_zone),
        "end": _graph_time(new.end, zone, time_zone),
    }
    attendees = [
        {"emailAddress": {"address": address}, "type": kind}
        for addresses, kind in ((new.attendees, "required"), (new.optional, "optional"))
        for address in addresses
    ]
    if attendees:
        body["attendees"] = attendees
    if new.body is not None:
        body["body"] = {"contentType": "text", "content": new.body}
    if new.location is not None:
        body["location"] = {"displayName": new.location}
    if new.teams:
        body["isOnlineMeeting"] = True
        body["onlineMeetingProvider"] = "teamsForBusiness"
    if new.reminder is not None:
        body["isReminderOn"] = True
        body["reminderMinutesBeforeStart"] = new.reminder
    if new.categories:
        body["categories"] = list(new.categories)
    return body


def _graph_time(time: datetime, zone: ZoneInfo, time_zone: str) -> dict[str, str]:
    """Graph's `dateTimeTimeZone`: the time in his zone without an offset, the zone beside it."""
    local = _aware(time).astimezone(zone).replace(tzinfo=None)
    return {"dateTime": local.isoformat(timespec="seconds"), "timeZone": time_zone}


# C20, a Teams meeting link on an event he has; on a new event it is `NewEvent.teams`


def add_teams_link(
    submit: Submit,
    event: str,
    time_zone: str,
    asked_by: Asker,
    *,
    version: str | None = None,
) -> Result:
    """Reads the event with the ID `event` (C2), then adds a Teams meeting link to it
    (`actions.C20`); its attendees are sent the update. `time_zone`, the zone his mailbox settings
    give, is the read's. Raises `NoPermission`, with no change made, where he was invited to it
    (R-427). A new event takes a link through `create_event` with `NewEvent.teams`, whose call
    carries the transactionId."""
    standing = read_standing(submit, event, time_zone, asked_by)
    return submit(add_teams_link_call(event, time_zone, standing, asked_by, version=version))


def add_teams_link_call(
    event: str, time_zone: str, standing: Standing, asked_by: Asker, *, version: str | None = None
) -> Call:
    """mgraphctl's own `calendar update --teams` (`mgraphctl.G39`), gated as C10 is (events
    design, "Order of steps"), and so read first as C10 is. The event's people stay as they
    were."""
    _check_id(event, "event")
    _check_organises(standing)
    return Call(
        Command(Route.MGRAPHCTL, "calendar update", (event, "--teams", "--json")),
        asked_by,
        items=(ItemVersion(event, version),),
        event=EventAfter(sends_update=True),
        before=(event_call(event, time_zone, asked_by).command,),
    )


# C21, a Teams meeting that is not a calendar event


@dataclass(frozen=True)
class TeamsMeeting:
    item: str
    join_url: str


def create_teams_meeting(
    submit: Submit, subject: str, start: datetime, end: datetime, asked_by: Asker
) -> Result:
    """Creates a Teams meeting from `start` to `end` that is not in his calendar
    (`actions.C21`). `teams_meeting_made` gives its join link."""
    return submit(teams_meeting_call(subject, start, end, asked_by))


def teams_meeting_call(
    subject: str, start: datetime, end: datetime, asked_by: Asker
) -> Call:
    """mgraphctl's `api`, not softeria's `create-online-meeting`, which is offered only with
    `--org-mode` and lacks the meeting's times (`softeria.F54`; `mgraphctl.G28`). It is no event,
    so it tells the gate none."""
    if _aware(end) <= _aware(start):
        raise NotFoundOrInvalid("a meeting ends after it starts")
    body = json.dumps(
        {"subject": subject, "startDateTime": _utc(start), "endDateTime": _utc(end)},
        ensure_ascii=False,
        sort_keys=True,
    )
    arguments = ("POST", "/me/onlineMeetings", "--body", body, "--json")
    return Call(Command(Route.MGRAPHCTL, "api", arguments), asked_by)


def teams_meeting_in(answer: str) -> TeamsMeeting:
    """Graph's new `onlineMeeting`. Raises `ProgramFailed` where the answer is none, or has no join
    link."""
    try:
        meeting: object = json.loads(answer)
    except (ValueError, RecursionError) as error:
        raise ProgramFailed("mgraphctl's answer is not a Teams meeting") from error
    match meeting:
        case {"id": str(item), "joinWebUrl": str(join_url)} if join_url:
            return TeamsMeeting(item, join_url)
        case _:
            raise ProgramFailed(
                "mgraphctl's answer is not a Teams meeting with its join link"
            )


def teams_meeting_made(result: Result) -> TeamsMeeting | None:
    """The new meeting; None where its answer is not here: while he has not approved it, or where
    the same request made it before, because the records keep no join link."""
    match result:
        case Done(answer=answer):
            return teams_meeting_in(answer)
        case AlreadyDone() | Waiting():
            return None


def _named(answer: str) -> tuple[ItemVersion, ...]:
    """The event mgraphctl's or softeria's answer gives, by its ID and `changeKey`."""
    try:
        named: object = json.loads(answer)
    except (ValueError, RecursionError):
        return ()
    match named:
        case {"id": str(item), "changeKey": str(version)}:
            return (ItemVersion(item, version),)
        case {"id": str(item)}:
            return (ItemVersion(item),)
        case _:
            return ()


def _check_id(item: str, kind: str) -> None:
    """An ID goes into a Graph path, where `..`, for one, would reach another item, and into
    mgraphctl's command line, where one that starts with `-` would be read as an option."""
    if not is_graph_id(item) or item.startswith("-"):
        raise NotFoundOrInvalid(f"this is not the ID of a {kind}")


def _check_addresses(people: tuple[str, ...]) -> None:
    """Each address is one argument mgraphctl reads as an address, not an option."""
    for address in people:
        if (
            "@" not in address
            or address.startswith("-")
            or "," in address
            or any(character.isspace() for character in address)
        ):
            raise NotFoundOrInvalid(f"{address!r} is not one address")


def _zone(time_zone: str) -> ZoneInfo:
    """The zone his mailbox settings give, by its IANA name, which mgraphctl's `--tz` takes."""
    check_time_zone(time_zone)
    try:
        return ZoneInfo(time_zone)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise not_a_time_zone(time_zone) from error


def _aware(time: datetime) -> datetime:
    if time.tzinfo is None or time.utcoffset() is None:
        raise ValueError("a time is given with its zone")
    return time


def _local(time: datetime, zone: ZoneInfo) -> str:
    """`time` in his zone, with its offset, so mgraphctl reads the same moment whatever its own
    zone."""
    return _aware(time).astimezone(zone).isoformat(timespec="seconds")


def _each(option: str, values: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(part for value in values for part in (option, value))
