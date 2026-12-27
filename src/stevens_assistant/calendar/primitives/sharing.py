"""The calendar's changes to his calendars and to who may see his calendar (Stevens project,
`docs/areas/assistant/areas/calendar/design/calendar.md`): C30, and C32 with X5.

Each action has a function that builds its `Call`; the primitive hands it to `submit`, which is
`writes.submit` or a chain that ends in it, and returns the `Result`. Each acts on a calendar, not an
event, so none sets `Call.event`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, get_args

from stevens_assistant.calendar.primitives.calendars import (
    Calendar,
    CalendarPermission,
    Sharing,
    list_sharing,
    read_calendar,
    sharing_call,
)
from stevens_assistant.calendar.primitives.reads import (
    calendar_events_call,
    list_calendar_events,
)
from stevens_assistant.calendar.primitives.shared import Submit
from stevens_assistant.calls import Asker, Call, Command, ItemVersion, Route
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


def _named(name: str) -> str:
    if not name.strip():
        raise NotFoundOrInvalid("a calendar needs a name")
    return name


def _checked(item: str, what: str) -> str:
    """`item`, where it can stand as one part of a Graph path; `..`, for one, would reach another."""
    if not is_graph_id(item):
        raise NotFoundOrInvalid(f"this is not the ID of {what}")
    return item


def _other_calendar(
    submit: Submit, calendar: str, asked_by: Asker, doing: str
) -> Calendar:
    """The calendar with the ID `calendar`, read (C29) before it is changed. Raises
    `NotFoundOrInvalid`, with no change made, where it is his main calendar (R-375)."""
    read = read_calendar(submit, _checked(calendar, "a calendar"), asked_by)
    if read.is_default:
        raise NotFoundOrInvalid(f"his main calendar cannot be {doing}")
    return read


def _made_in(answer: str, what: str) -> ItemVersion:
    """The item a creation's answer names, by its ID and `changeKey`. Raises `OutcomeUnknown` where
    it names none, because one may have been made."""
    try:
        named: object = json.loads(answer)
    except (ValueError, RecursionError):
        named = None
    match named:
        case {"id": str(item), "changeKey": str(version)}:
            return ItemVersion(item, version)
        case {"id": str(item)}:
            return ItemVersion(item)
        case _:
            raise OutcomeUnknown(f"softeria did not say which {what} it made")


def _made(result: Result, what: str, read: Callable[[str], ItemVersion]) -> ItemVersion:
    """The item a creation made, or the one the same request made before. Raises `OutcomeUnknown`
    where the answer named none, because it may have been made."""
    match result:
        case Done(answer=answer):
            return read(answer)
        case AlreadyDone(work=Work(items=items)):
            pass
        case AlreadyDone():
            items = ()
        case Waiting():
            raise TypeError(f"the {what} is held for his approval, and is not made yet")
    if not items:
        raise OutcomeUnknown(f"softeria did not say which {what} it made")
    return items[0]


# C30, a new calendar


def create_calendar(submit: Submit, name: str, asked_by: Asker) -> Result:
    """Makes a calendar of his named `name`. `calendar_made` gives its ID from the result."""
    return submit(create_calendar_call(name, asked_by))


def create_calendar_call(name: str, asked_by: Asker) -> Call:
    """Raises `NotFoundOrInvalid` for a calendar without a name."""
    inputs = {"body": {"name": _named(name)}}
    return Call(Command.of_inputs(Route.SOFTERIA, "create-calendar", inputs), asked_by)


def calendar_made_in(answer: str) -> ItemVersion:
    """The new calendar, as Graph's answer names it. Raises `OutcomeUnknown` where it names
    none."""
    return _made_in(answer, "calendar")


def calendar_made(result: Result) -> ItemVersion:
    """The new calendar, as Graph's answer names it, or the one the same request made before."""
    return _made(result, "calendar", calendar_made_in)


# C30, a new name for one of his calendars


def rename_calendar(
    submit: Submit,
    calendar: str,
    name: str,
    asked_by: Asker,
    *,
    version: str | None = None,
) -> Result:
    """Names the calendar with the ID `calendar` `name`. Reads it first (C29), and refuses his main
    calendar before any change, from its `isDefaultCalendar`, because Graph refuses to rename it
    (`action-facts.A22`). `version` is the version marker the caller last saw on it."""
    _other_calendar(submit, calendar, asked_by, "renamed")
    return submit(rename_calendar_call(calendar, name, asked_by, version=version))


def rename_calendar_call(
    calendar: str, name: str, asked_by: Asker, *, version: str | None = None
) -> Call:
    """Raises `NotFoundOrInvalid` for what cannot be a calendar's ID, or a name that is empty."""
    inputs = {
        "calendarId": _checked(calendar, "a calendar"),
        "body": {"name": _named(name)},
    }
    return Call(
        Command.of_inputs(Route.SOFTERIA, "update-calendar", inputs),
        asked_by,
        items=(ItemVersion(calendar, version),),
    )


# C30, deleting one of his calendars


@dataclass(frozen=True)
class CalendarContents:
    """What a calendar holds, for the approval of its delete (R-375): its events, each series once.
    Not `whole` where softeria's cap stopped the paging, and he is told the count is not whole."""

    events: int
    whole: bool


def calendar_contents(
    submit: Submit, calendar: str, asked_by: Asker
) -> CalendarContents:
    """Reads the calendar with the ID `calendar` (C29) and counts its events (C4). Raises
    `NotFoundOrInvalid`, with nothing listed, where it is his main calendar (R-375)."""
    _other_calendar(submit, calendar, asked_by, "deleted")
    listed = list_calendar_events(submit, calendar, asked_by)
    return CalendarContents(len(listed.events), listed.whole)


def delete_calendar(
    submit: Submit, calendar: str, asked_by: Asker, *, version: str | None = None
) -> Result:
    """Deletes the calendar with the ID `calendar`, which puts it in Deleted Items with its events
    and sends no cancellation (`action-facts.A23`). Reads it first (C29), and refuses his main
    calendar before any change; `submit` then lists its events, for the approval's count. `version`
    is the version marker the caller last saw on it."""
    _other_calendar(submit, calendar, asked_by, "deleted")
    return submit(delete_calendar_call(calendar, asked_by, version=version))


def delete_calendar_call(
    calendar: str, asked_by: Asker, *, version: str | None = None
) -> Call:
    """Raises `NotFoundOrInvalid` for what cannot be a calendar's ID. Its `before` lists the
    calendar's events (C4), which the approval counts and searches for meetings he organises with
    attendees (R-375)."""
    inputs = {"calendarId": _checked(calendar, "a calendar")}
    return Call(
        Command.of_inputs(Route.SOFTERIA, "delete-calendar", inputs),
        asked_by,
        items=(ItemVersion(calendar, version),),
        before=(calendar_events_call(calendar, asked_by).command,),
    )


# C32 and X5, who may see his calendar

type Role = Literal[
    "none",
    "freeBusyRead",
    "limitedRead",
    "read",
    "write",
    "delegateWithoutPrivateEventAccess",
    "delegateWithPrivateEventAccess",
]
"""The roles Graph shares his calendar with (actions.C32); "none" only as a change, which sets his
organisation's access to none (R-377)."""

_ROLES: frozenset[str] = frozenset(get_args(Role.__value__))

_ADDRESS = r"[^@\s,;<>\"]+@[^@\s,;<>\"]+"
"""One address, not a name and not two addresses."""


def _role(role: str) -> str:
    if role not in _ROLES:
        raise NotFoundOrInvalid(f"{role!r} is not a role his calendar is shared with")
    return role


def _is_delegate(role: str) -> bool:
    return role.startswith("delegate")


def _not_in(sharing: Sharing) -> None:
    """To be called where `sharing` does not hold what was looked for. Raises `ProgramFailed` where
    the list was cut short, because it may be on a page softeria did not reach."""
    if not sharing.whole:
        raise ProgramFailed("the list of who has access to his calendar came back cut short")


def _kept_from_new_delegates(
    role: str, address: str | None, listed: tuple[CalendarPermission, ...]
) -> None:
    """Raises `NoPermission`, with no change made, where `role` makes delegate the person at
    `address`, who is not listed as a delegate: a new delegate is added in Outlook first
    (actions.C32, R-377; Open Q-55 defers the Exchange route to 0.6)."""
    if not _is_delegate(role):
        return
    wanted = (address or "").casefold()
    if not any(
        _is_delegate(permission.role)
        and (permission.address or "").casefold() == wanted
        for permission in listed
    ):
        raise NoPermission(
            "a new delegate is added in Outlook first, then given access here"
        )


def share_calendar(submit: Submit, address: str, role: Role, asked_by: Asker) -> Result:
    """Shares his main calendar with the person at `address`, with `role`. Reads who has access
    first (C31), and refuses delegate access for someone not listed as a delegate, with no call
    made. Refuses a share for someone who already holds one, whose access is changed instead, which
    shows what they hold now. Where the list was cut short and does not hold the person, raises
    `ProgramFailed`, with no call made. `permission_made` gives the new share's ID from the result."""
    call = share_calendar_call(address, role, asked_by)
    sharing = list_sharing(submit, asked_by)
    listed = sharing.permissions
    held = any((one.address or "").casefold() == address.casefold() for one in listed)
    if not held:
        _not_in(sharing)
    _kept_from_new_delegates(role, address, listed)
    if held:
        raise NotFoundOrInvalid(f"{address} already has access to his calendar; change it instead")
    return submit(call)


def share_calendar_call(address: str, role: Role, asked_by: Asker) -> Call:
    """Raises `NotFoundOrInvalid` for a name or anything else that is not one address, and for a
    role Graph does not share with."""
    if re.fullmatch(_ADDRESS, address) is None:
        raise NotFoundOrInvalid(f"{address!r} is not one address")
    if role == "none":
        raise NotFoundOrInvalid("a calendar is not shared at no access")
    inputs = {"body": {"emailAddress": {"address": address}, "role": _role(role)}}
    return Call(
        Command.of_inputs(Route.SOFTERIA, "create-my-calendar-permission", inputs),
        asked_by,
    )


def permission_made_in(answer: str) -> ItemVersion:
    """The new share, as Graph's answer names it. Raises `OutcomeUnknown` where it names none."""
    return _made_in(answer, "share")


def permission_made(result: Result) -> ItemVersion:
    """The new share, as Graph's answer names it, or the one the same request made before."""
    return _made(result, "share", permission_made_in)


def _listed(permission: str, sharing: Sharing) -> CalendarPermission:
    for found in sharing.permissions:
        if found.id == permission:
            return found
    _not_in(sharing)
    raise NotFoundOrInvalid("no one holds access to his calendar by this share")


def change_access(
    submit: Submit, permission: str, role: Role, asked_by: Asker
) -> Result:
    """Gives the share with the ID `permission`, a person's, a delegate's or his organisation's,
    `role`. Reads who has access first (C31), and refuses a share not listed, and delegate access
    for someone not listed as a delegate, with no call made."""
    call = change_access_call(permission, role, asked_by)
    held = _listed(permission, list_sharing(submit, asked_by))
    if not _is_delegate(held.role):
        _kept_from_new_delegates(role, held.address, ())
    return submit(call)


def change_access_call(permission: str, role: Role, asked_by: Asker) -> Call:
    """Raises `NotFoundOrInvalid` for what cannot be a share's ID, and for a role Graph does not
    share with."""
    inputs = {
        "calendarPermissionId": _checked(permission, "a share of his calendar"),
        "body": {"role": _role(role)},
    }
    return Call(
        Command.of_inputs(Route.SOFTERIA, "update-my-calendar-permission", inputs),
        asked_by,
        items=(ItemVersion(permission),),
        before=(sharing_call(asked_by).command,),
    )


def remove_access(submit: Submit, permission: str, asked_by: Asker) -> Result:
    """Takes away the share with the ID `permission`. Reads who has access first (C31), and refuses
    a share not listed, with no call made."""
    call = remove_access_call(permission, asked_by)
    _listed(permission, list_sharing(submit, asked_by))
    return submit(call)


def remove_access_call(permission: str, asked_by: Asker) -> Call:
    """Raises `NotFoundOrInvalid` for what cannot be a share's ID."""
    inputs = {"calendarPermissionId": _checked(permission, "a share of his calendar")}
    return Call(
        Command.of_inputs(Route.SOFTERIA, "delete-my-calendar-permission", inputs),
        asked_by,
        items=(ItemVersion(permission),),
        before=(sharing_call(asked_by).command,),
    )
