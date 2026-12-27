"""The calendar's primitives that change, delete, cancel or forward an event, or its reminder: C10
with M12 for events, C11 to C14, C26 and C27 (Stevens project,
`docs/areas/assistant/areas/calendar/areas/events/design/events.md`, "Pieces"): one function per
action.

Each has a function that builds its `Call`; the primitive hands it to `submit`, which runs the
gate, the dry run and the audit, and returns its `Result`. Each takes the event's ID, never its
subject, and tells the gate, through `Call.event`, what its own inputs say of the event the call
leaves.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from stevens_assistant.calendar.primitives.reads import (
    EventDetail,
    event_call,
    event_in,
)
from stevens_assistant.calendar.primitives.shared import (
    Submit,
    answer_of,
    check_time_zone,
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
from stevens_assistant.m365.errors import NoPermission, NotFoundOrInvalid, ProgramFailed
from stevens_assistant.writes import Result
from stevens_assistant.writes.effects import is_graph_id


@dataclass(frozen=True)
class Invitee:
    """A person on an event, by address, and how: required, optional or resource."""

    address: str
    """The person's or room's email address."""
    kind: Literal["required", "optional", "resource"] = "required"
    """`resource` is a room, not allowed when adding attendees; left out, `required`."""


@dataclass(frozen=True)
class Reminder:
    """An event's reminder: minutes before its start, or None for no reminder."""

    minutes: int | None
    """Minutes before the start, 0 or more; null turns the reminder off."""


@dataclass(frozen=True)
class EventChange:
    """What a change of an event sets; None leaves a field as it is. `start` and `end` are times in
    the zone his mailbox settings give, without an offset; `text` is the event's text, plain;
    `attendees` and `categories` are each the whole list after the change. On an invitation only
    `reminder` and `categories` may be set (R-427)."""

    subject: str | None = None
    """The new title; left out, unchanged."""
    start: datetime | None = None
    """New start, his mailbox zone's wall-clock time, no offset; left out, unchanged."""
    end: datetime | None = None
    """New end, after the start, in the same form as `start`; left out, unchanged."""
    place: str | None = None
    """The new place's name; left out, unchanged."""
    text: str | None = None
    """New plain text, replacing the event's whole text; left out, unchanged."""
    attendees: tuple[Invitee, ...] | None = None
    """The whole list after the change, anyone not in it removed; left out, unchanged."""
    reminder: Reminder | None = None
    """The new reminder; left out, unchanged."""
    categories: tuple[str, ...] | None = None
    """All category names after the change, `[]` for none; left out, unchanged."""

    def his_own_only(self) -> bool:
        """Whether it changes only the reminder or the categories, which are his alone on an
        invitation (R-427) and send no update on a meeting he organises (`action-facts.A32`)."""
        others = (
            self.subject,
            self.start,
            self.end,
            self.place,
            self.text,
            self.attendees,
        )
        return all(field is None for field in others)


@dataclass(frozen=True)
class Standing:
    """The event as the read before a change gives it (the design's "Order of steps", C10 and C13)."""

    detail: EventDetail
    organises: bool
    """Graph's `isOrganizer`: False for an invitation."""


def _check_id(item: str, kind: str) -> None:
    """An ID goes into a Graph path, where `..`, for one, would reach another item, and into
    mgraphctl's command line, where one that starts with `-` would be read as an option."""
    if not is_graph_id(item) or item.startswith("-"):
        raise NotFoundOrInvalid(f"this is not the ID of a {kind}")


# C11, the delete of an event


def delete_event(
    submit: Submit, event: str, time_zone: str, asked_by: Asker, *, version: str | None = None
) -> Result:
    """Deletes the event with the ID `event`; it goes to Deleted Items (`action-facts.A24`). Where it
    is a meeting he organises, its attendees are sent a cancellation (`actions.C11`). An invitation
    is declined instead, by `calendar.requests`, never deleted here (R-382)."""
    return submit(delete_event_call(event, time_zone, asked_by, version=version))


def delete_event_call(
    event: str, time_zone: str, asked_by: Asker, *, version: str | None = None
) -> Call:
    """mgraphctl's `calendar delete`, which sends DELETE, not cancel (`mgraphctl.G40`). Whether the
    event has attendees is not among the inputs, so the gate is told a cancellation is sent, the
    safer reading; `submit` reads who is on it, in `time_zone`, for the prompt."""
    _check_id(event, "event")
    return Call(
        Command(Route.MGRAPHCTL, "calendar delete", (event, "--json")),
        asked_by,
        items=(ItemVersion(event, version),),
        event=EventAfter(gone=True, sends_update=True),
        before=(event_call(event, time_zone, asked_by).command,),
    )


# C12, the cancel of a meeting he organises


def cancel_meeting(
    submit: Submit,
    event: str,
    comment: str,
    time_zone: str,
    asked_by: Asker,
    *,
    version: str | None = None,
) -> Result:
    """Cancels the meeting he organises with the ID `event`, sending each attendee a cancellation
    that carries `comment`; it goes to Deleted Items (`action-facts.A25`). A meeting he does not
    organise is declined instead, by `calendar.requests`, never cancelled here (R-383)."""
    return submit(cancel_meeting_call(event, comment, time_zone, asked_by, version=version))


def cancel_meeting_call(
    event: str, comment: str, time_zone: str, asked_by: Asker, *, version: str | None = None
) -> Call:
    """softeria's `cancel-calendar-event`, its body key `Comment` as softeria's schema writes it
    (`softeria.F42`); whether Graph takes that case is open until E5's run (`softeria.F79`)."""
    _check_id(event, "event")
    inputs = {"eventId": event, "body": {"Comment": comment}}
    return Call(
        Command.of_inputs(Route.SOFTERIA, "cancel-calendar-event", inputs),
        asked_by,
        items=(ItemVersion(event, version),),
        event=EventAfter(gone=True, sends_update=True),
        before=(event_call(event, time_zone, asked_by).command,),
    )


def _check_addresses(addresses: tuple[str, ...]) -> None:
    """Each is one address, which mgraphctl would not read as an option either."""
    for address in addresses:
        if (
            not address
            or address != address.strip()
            or "," in address
            or ";" in address
            or address.startswith("-")
        ):
            raise NotFoundOrInvalid(f"{address!r} is not one address")


# C14, the forward of an event


def forward_event(
    submit: Submit,
    event: str,
    to: tuple[str, ...],
    comment: str,
    time_zone: str,
    asked_by: Asker,
    *,
    version: str | None = None,
) -> Result:
    """Forwards the event with the ID `event` to each address of `to`, with `comment`."""
    return submit(
        forward_event_call(event, to, comment, time_zone, asked_by, version=version)
    )


def forward_event_call(
    event: str,
    to: tuple[str, ...],
    comment: str,
    time_zone: str,
    asked_by: Asker,
    *,
    version: str | None = None,
) -> Call:
    """softeria's `forward-calendar-event`, its body keys `ToRecipients` and `Comment` as softeria's
    schema writes them (`softeria.F43`). Graph takes those keys: test T89 showed the forward sent
    and delivered with `ToRecipients` and `Comment`. On an event with no attendees the comment is
    lost, as are the event's details (events design, When a step fails). Neither the design nor the
    rows say whether the organiser is told of a forward, so the gate is told an update is sent, the
    safer reading."""
    _check_id(event, "event")
    if not to:
        raise NotFoundOrInvalid("an event is forwarded to at least one person")
    _check_addresses(to)
    body = {
        "ToRecipients": [{"emailAddress": {"address": address}} for address in to],
        "Comment": comment,
    }
    return Call(
        Command.of_inputs(
            Route.SOFTERIA, "forward-calendar-event", {"eventId": event, "body": body}
        ),
        asked_by,
        items=(ItemVersion(event, version),),
        event=EventAfter(sends_update=True, also_to=to),
        before=(event_call(event, time_zone, asked_by).command,),
    )


# C27, the snooze or dismissal of an event's reminder


def snooze_reminder(
    submit: Submit,
    event: str,
    until: datetime | timedelta,
    asked_by: Asker,
    *,
    version: str | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Result:
    """Snoozes the reminder of the event with the ID `event` to `until`, a time with its offset, or
    to now plus `until` where it is a length (the design's "Data")."""
    at = snooze_time(until, now=now)
    return submit(snooze_reminder_call(event, at, asked_by, version=version))


def snooze_time(
    until: datetime | timedelta, *, now: Callable[[], datetime] = lambda: datetime.now(UTC)
) -> datetime:
    """The time a snooze to `until` ends: `until`, or now plus `until` where it is a length."""
    return now() + until if isinstance(until, timedelta) else until


def snooze_reminder_call(
    event: str, until: datetime, asked_by: Asker, *, version: str | None = None
) -> Call:
    """softeria's `snooze-calendar-event-reminder`, its body key `NewReminderTime` as softeria's
    schema writes it (`softeria.F48`); whether Graph takes that case is open until E5's run
    (`softeria.F79`). The time goes as the same moment in UTC, so no zone name is needed."""
    _check_id(event, "event")
    if until.tzinfo is None or until.utcoffset() is None:
        raise NotFoundOrInvalid("a snooze's time needs its offset")
    moment = until.astimezone(UTC).replace(tzinfo=None)
    body = {"NewReminderTime": {"dateTime": moment.isoformat(), "timeZone": "UTC"}}
    inputs = {"eventId": event, "body": body}
    return Call(
        Command.of_inputs(Route.SOFTERIA, "snooze-calendar-event-reminder", inputs),
        asked_by,
        items=(ItemVersion(event, version),),
        event=EventAfter(),
    )


def dismiss_reminder(
    submit: Submit, event: str, asked_by: Asker, *, version: str | None = None
) -> Result:
    """Dismisses the reminder of the event with the ID `event`."""
    return submit(dismiss_reminder_call(event, asked_by, version=version))


def dismiss_reminder_call(
    event: str, asked_by: Asker, *, version: str | None = None
) -> Call:
    """softeria's `dismiss-calendar-event-reminder`, with no body (`softeria.F48`)."""
    _check_id(event, "event")
    return Call(
        Command.of_inputs(
            Route.SOFTERIA, "dismiss-calendar-event-reminder", {"eventId": event}
        ),
        asked_by,
        items=(ItemVersion(event, version),),
        event=EventAfter(),
    )


# The read before a change (C2), for C10, M12 for events and C13


def read_standing(
    submit: Submit, event: str, time_zone: str, asked_by: Asker
) -> Standing:
    """The event with the ID `event` as it stands, through C2's call."""
    return standing_in(answer_of(submit, event_call(event, time_zone, asked_by)))


def standing_in(answer: str) -> Standing:
    """mgraphctl's answer for one event, which is the whole of Graph's event (`mgraphctl.G31`).
    Raises `ProgramFailed` where it is no event or does not say whether he organises it."""
    detail = event_in(answer)
    if detail.organises is None:
        raise ProgramFailed("mgraphctl's answer does not say who organises the event")
    return Standing(detail, detail.organises)


# C10 with M12 for events, the change of an event


def change_event(
    submit: Submit,
    event: str,
    change: EventChange,
    time_zone: str,
    asked_by: Asker,
    *,
    version: str | None = None,
) -> Result:
    """Reads the event with the ID `event`, then changes it as `change` sets, its times in
    `time_zone`, the zone his mailbox settings give. Raises `NoPermission`, with no change made,
    where it is an invitation and `change` reaches beyond its reminder and categories (R-427)."""
    standing = read_standing(submit, event, time_zone, asked_by)
    return submit(
        change_event_call(event, change, time_zone, standing, asked_by, version=version)
    )


def change_event_call(
    event: str,
    change: EventChange,
    time_zone: str,
    standing: Standing,
    asked_by: Asker,
    *,
    version: str | None = None,
) -> Call:
    """softeria's `update-calendar-event`, not mgraphctl's `calendar update`, which cannot turn a
    reminder off or take off the last category (`mgraphctl.G39`, `softeria.F44`). `standing` is the
    event as read before the change; the people the new attendee list adds are those not on it.
    A change of the start or the end alone sends both, the other as `standing` has it, because the
    prompt shows the two as one time. An all-day event's start and end are not changed: the design
    does not yet say how."""
    _check_id(event, "event")
    check_time_zone(time_zone)
    body = _event_body(change, time_zone)
    if not standing.organises and not change.his_own_only():
        raise NoPermission(
            "On an invitation only its reminder and categories can be changed. To change the"
            " meeting, propose a new time or ask its organiser."
        )
    if standing.detail.event.all_day and (change.start, change.end) != (None, None):
        raise NotFoundOrInvalid("an all-day event's time is not changed here")
    _add_other_time(body, change, time_zone, standing)
    return Call(
        Command.of_inputs(
            Route.SOFTERIA, "update-calendar-event", {"eventId": event, "body": body}
        ),
        asked_by,
        items=(ItemVersion(event, version),),
        event=_event_after(change, standing),
        before=() if change.his_own_only() else (event_call(event, time_zone, asked_by).command,),
    )


def _event_after(change: EventChange, standing: Standing) -> EventAfter:
    """Where the inputs leave the meeting's kind, time or text unclear, an update is told as sent,
    the safer reading: a change of an event with no one else on it sends none, which `submit`'s
    read shows."""
    if change.attendees is None:
        return EventAfter(sends_update=not change.his_own_only())
    before = {attendee.address.casefold() for attendee in standing.detail.attendees}
    added = tuple(
        invitee.address
        for invitee in change.attendees
        if invitee.address.casefold() not in before
    )
    return EventAfter(
        kind=EventKind.OWN_MEETING if change.attendees else EventKind.ALONE,
        sends_update=True,
        also_to=added,
    )


def _event_body(change: EventChange, time_zone: str) -> dict[str, object]:
    """The body in Graph's names, which softeria passes as given (`softeria.F44`). Raises
    `NotFoundOrInvalid` for a change of nothing or a field Graph would refuse or misread."""
    body: dict[str, object] = {}
    if change.subject is not None:
        body["subject"] = change.subject
    for key, at in (("start", change.start), ("end", change.end)):
        if at is not None:
            if at.tzinfo is not None:
                raise NotFoundOrInvalid(
                    "an event's times are given in his zone, without an offset"
                )
            body[key] = {"dateTime": at.isoformat(), "timeZone": time_zone}
    if (
        change.start is not None
        and change.end is not None
        and change.end <= change.start
    ):
        raise NotFoundOrInvalid("an event ends after it starts")
    if change.place is not None:
        body["location"] = {"displayName": change.place}
    if change.text is not None:
        body["body"] = {"contentType": "text", "content": change.text}
    if change.attendees is not None:
        body["attendees"] = _attendees(change.attendees)
    if change.reminder is not None:
        body.update(_reminder(change.reminder))
    if change.categories is not None:
        if not all(change.categories) or len(set(change.categories)) < len(
            change.categories
        ):
            raise NotFoundOrInvalid("each category is named once")
        body["categories"] = list(change.categories)
    if not body:
        raise NotFoundOrInvalid("a change sets at least one field")
    return body


def _add_other_time(
    body: dict[str, object], change: EventChange, time_zone: str, standing: Standing
) -> None:
    """Where `change` sets one of the start and end, adds the other to `body` as the event was read,
    in the zone the read names. Raises `NotFoundOrInvalid` where the event would not end after it
    starts, or where the two times are in zones that cannot be compared."""
    if (change.start is None) == (change.end is None):
        return
    read = standing.detail.event
    key, kept = ("start", read.start) if change.start is None else ("end", read.end)
    body[key] = {"dateTime": kept.at.isoformat(), "timeZone": kept.time_zone}
    start, end = change.start or read.start.at, change.end or read.end.at
    if kept.time_zone != time_zone:
        his, theirs = _zone(time_zone, kept.time_zone), _zone(kept.time_zone, time_zone)
        start_zone, end_zone = (his, theirs) if change.end is None else (theirs, his)
        start = start.replace(tzinfo=start_zone).astimezone(UTC)
        end = end.replace(tzinfo=end_zone).astimezone(UTC)
    if end <= start:
        raise NotFoundOrInvalid("an event ends after it starts")


def _zone(name: str, other: str) -> ZoneInfo:
    """The zone `name`, to compare a time in it with one in `other`."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise NotFoundOrInvalid(
            f"the two times cannot be compared: one is in {name} and the other in {other},"
            f" and {name} is not an IANA zone name"
        ) from error


def _attendees(invitees: tuple[Invitee, ...]) -> list[dict[str, object]]:
    _check_addresses(tuple(invitee.address for invitee in invitees))
    if len({invitee.address.casefold() for invitee in invitees}) < len(invitees):
        raise NotFoundOrInvalid("each person is on an event once")
    return [
        {"emailAddress": {"address": invitee.address}, "type": invitee.kind}
        for invitee in invitees
    ]


def _reminder(reminder: Reminder) -> dict[str, object]:
    if reminder.minutes is None:
        return {"isReminderOn": False}
    if isinstance(reminder.minutes, bool) or reminder.minutes < 0:
        raise NotFoundOrInvalid("a reminder is a number of minutes before the start")
    return {"isReminderOn": True, "reminderMinutesBeforeStart": reminder.minutes}


def add_event_category(
    submit: Submit,
    event: str,
    category: str,
    time_zone: str,
    asked_by: Asker,
    *,
    version: str | None = None,
) -> Result:
    """Adds `category` to the categories the event with the ID `event` has, sending nothing to
    anyone (M12 for events, through C10; `action-facts.A32`). Already on, the list goes as it is,
    and `submit` answers already done."""
    standing = read_standing(submit, event, time_zone, asked_by)
    return submit(
        add_event_category_call(
            event, category, time_zone, standing, asked_by, version=version
        )
    )


def add_event_category_call(
    event: str,
    category: str,
    time_zone: str,
    standing: Standing,
    asked_by: Asker,
    *,
    version: str | None = None,
) -> Call:
    """C10's call with the categories of the event as `standing` read it, and `category`."""
    categories = standing.detail.categories
    if category not in categories:
        categories = (*categories, category)
    change = EventChange(categories=categories)
    return change_event_call(
        event, change, time_zone, standing, asked_by, version=version
    )


# C26, the reminder of an event


def set_reminder(
    submit: Submit,
    event: str,
    minutes: int | None,
    asked_by: Asker,
    *,
    version: str | None = None,
) -> Result:
    """Sets the reminder of the event with the ID `event` to `minutes` before its start, or turns it
    off where `minutes` is None. Its reminder is his own on an invitation too (R-427), so it is
    changed without a read first."""
    return submit(set_reminder_call(event, minutes, asked_by, version=version))


def set_reminder_call(
    event: str, minutes: int | None, asked_by: Asker, *, version: str | None = None
) -> Call:
    """softeria's `update-calendar-event` with `isReminderOn` and `reminderMinutesBeforeStart`, not
    mgraphctl's `calendar update`, which cannot turn a reminder off (`mgraphctl.G39`). A change of
    the reminder alone sends no update (`action-facts.A32`)."""
    _check_id(event, "event")
    inputs = {"eventId": event, "body": _reminder(Reminder(minutes))}
    return Call(
        Command.of_inputs(Route.SOFTERIA, "update-calendar-event", inputs),
        asked_by,
        items=(ItemVersion(event, version),),
        event=EventAfter(),
    )


# C13, attendees added to an event


def add_attendees(
    submit: Submit,
    event: str,
    added: tuple[Invitee, ...],
    time_zone: str,
    asked_by: Asker,
    *,
    version: str | None = None,
) -> Result:
    """Reads the event with the ID `event`, then adds each of `added` to its attendees, each
    required or optional; each person added is sent an invitation (`actions.C13`). Raises
    `NoPermission`, with no change made, where it is an invitation (R-427)."""
    standing = read_standing(submit, event, time_zone, asked_by)
    return submit(
        add_attendees_call(event, added, time_zone, standing, asked_by, version=version)
    )


def add_attendees_call(
    event: str,
    added: tuple[Invitee, ...],
    time_zone: str,
    standing: Standing,
    asked_by: Asker,
    *,
    version: str | None = None,
) -> Call:
    """softeria's `update-calendar-event` with the whole attendee list, each with its type: those
    on the event as `standing` read it and those added, because the list sent is the event's whole
    list. A person added who is already on it keeps their place in the list and attends as `added`
    says; a room already on it stays a room. Not mgraphctl's `calendar update`, which has no option
    for a room (`mgraphctl.G39`; E5.1b task 6, gap 11)."""
    _check_id(event, "event")
    check_time_zone(time_zone)
    if not added:
        raise NotFoundOrInvalid("at least one person is added")
    if any(invitee.kind == "resource" for invitee in added):
        raise NotFoundOrInvalid("a person is added as required or optional")
    _attendees(added)
    if not standing.organises:
        raise NoPermission(
            "People are added to a meeting by its organiser. To change the meeting, propose a"
            " new time or ask its organiser."
        )
    given = {invitee.address.casefold(): invitee for invitee in added}
    whole: list[Invitee] = []
    for attendee in standing.detail.attendees:
        kind = attendee.kind if attendee.kind in ("optional", "resource") else "required"
        whole.append(given.pop(attendee.address.casefold(), Invitee(attendee.address, kind)))
    whole.extend(given.values())
    body = {"attendees": _attendees(tuple(whole))}
    return Call(
        Command.of_inputs(
            Route.SOFTERIA, "update-calendar-event", {"eventId": event, "body": body}
        ),
        asked_by,
        items=(ItemVersion(event, version),),
        event=EventAfter(
            kind=EventKind.OWN_MEETING,
            sends_update=True,
            also_to=tuple(invitee.address for invitee in given.values()),
        ),
        before=(event_call(event, time_zone, asked_by).command,),
    )
