"""The calendar's reads of calendars, reminders, attachments, sharing and rooms (Stevens project,
`docs/areas/assistant/areas/calendar/design/calendar.md`): C22, C25, C28, C29, C31 and C33.

Each action has a function that builds its `Call` and one that reads its answer; the primitive joins
them around `submit`, which is `writes.submit` or a chain that ends in it.
"""

from __future__ import annotations

import json
import ntpath
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PureWindowsPath
from typing import Any, Literal, cast
from urllib.parse import unquote, unquote_plus

from stevens_assistant.calendar.primitives.shared import Submit, answer_of
from stevens_assistant.calls import Asker, Call, Command, ItemVersion, Route
from stevens_assistant.gate import Waiting
from stevens_assistant.m365.errors import (
    M365Error,
    NoPermission,
    NotFoundOrInvalid,
    ProgramFailed,
)
from stevens_assistant.workfolder import Refused, WorkFolder, safe_characters
from stevens_assistant.writes import AlreadyDone, Done, Result
from stevens_assistant.writes.effects import SAVED_ENDINGS, is_graph_id

_NOT_AN_ANSWER = (ValueError, LookupError, TypeError, AttributeError, RecursionError)
"""What reading an answer that is not the one asked for raises."""


def _api_get(path: str, asked_by: Asker) -> Call:
    return Call(Command(Route.MGRAPHCTL, "api", ("GET", path, "--json")), asked_by)


_V1 = "https://graph.microsoft.com/v1.0"
_OPTION_NAME = re.compile(r"\$?[A-Za-z]+")
_OPTION_VALUE = re.compile(r"[^\r\n]*")
_USER = re.compile(r"\A/users\('[^'/]+'\)(?=/)", re.IGNORECASE)
_KEYED_SEGMENT = re.compile(r"/([^/()']+)\('([^'/]+)'\)(?=/|\Z)")


def _compared(path: str) -> str:
    """`path` in the one form two writings of it share: Graph writes `/x/y` as `/x('y')` and may
    write `/users('…')` for `/me`, and in another case."""
    return _KEYED_SEGMENT.sub(r"/\1/\2", _USER.sub("/me", path)).lower()


def _same_list(address: str, path: str) -> bool:
    """Whether `address`, a link's path under v1.0, is a writing of `path`. Only an ASCII one is,
    since `lower` turns some other letters into ASCII ones."""
    written = unquote(address)
    return written.isascii() and _compared(written) == _compared(path)


def _next_page_call(link: str, path: str, asked_by: Asker) -> Call:
    """The call for the page `link` names, asked by whoever asked for the first. Raises
    `ProgramFailed` for a link that leads anywhere but to another page of `path` on Graph's v1.0
    interface, because the call carries his token. The call goes to `path` as we wrote it, and the
    link's query as `--query` options, each decoded since mgraphctl encodes it again: the write
    module takes these paths as reads only without a query in them."""
    address, _, query = link.partition("?")
    options: dict[str, str] = {}
    for part in query.split("&"):
        name, separator, value = part.partition("=")
        name, value = unquote_plus(name), unquote_plus(value)
        if (
            not separator
            or name in options
            or not _OPTION_NAME.fullmatch(name)
            or not _OPTION_VALUE.fullmatch(value)
        ):
            break
        options[name] = value
    else:
        if address.startswith(_V1) and _same_list(address.removeprefix(_V1), path):
            queries = (part for name in options for part in ("--query", f"{name}={options[name]}"))
            arguments = ("GET", path, *queries, "--json")
            return Call(Command(Route.MGRAPHCTL, "api", arguments), asked_by)
    raise ProgramFailed("Graph's link to the next page of the list is not one to follow")


_MOST_PAGES = 1000
"""The most pages `_every_page` reads of one list, so that an answer whose every page links to
another fails instead of looping for ever. A calendar's lists, of reminders, files, rooms and
calendars, run to a few pages at Graph's page sizes."""


def _every_page(submit: Submit, call: Call) -> str:
    """The list `call` reads, with the items of every page, as `{"value": [...]}`. It follows the
    links itself, because `api --all` takes a redirect, or an object with no `value`, for an empty
    list."""
    path = call.command.arguments[1]
    listed: list[Any] = []
    page_call = call
    for _ in range(_MOST_PAGES):
        try:
            page: Any = json.loads(answer_of(submit, page_call))
            items: Any = page["value"]
            link: Any = page.get("@odata.nextLink")
            if not isinstance(items, list):
                raise TypeError("`value` is not a list")
        except _NOT_AN_ANSWER as error:
            raise ProgramFailed("mgraphctl's page is not a list") from error
        listed += cast("list[Any]", items)
        if link is None:
            return json.dumps({"value": listed})
        if not isinstance(link, str):
            raise ProgramFailed("Graph's link to the next page of the list is not one to follow")
        page_call = _next_page_call(link, path, call.asked_by)
    raise ProgramFailed(f"Graph's list ran to more than {_MOST_PAGES} pages")


def _listed(answer: str, key: str = "id") -> list[dict[str, Any]]:
    """The items of a Graph list, each once by its `key`. Raises `ProgramFailed` where the answer is
    no list, or not the whole of one."""
    items, whole = _listing(answer, key)
    if not whole:
        raise ProgramFailed("mgraphctl's list is not whole")
    return items


def _listing(answer: str, key: str = "id") -> tuple[list[dict[str, Any]], bool]:
    """The items of a list, each once by its `key`, and whether the list is whole: Graph, and
    softeria where a cap stops its paging, leave the link in where a list has another page."""
    listing: Any = json.loads(answer)
    items: list[dict[str, Any]] = listing["value"]
    whole = "@odata.nextLink" not in listing
    return list({item[key]: item for item in items}.values()), whole


def _checked(item: str, what: str) -> str:
    """`item`, where it can stand as one part of a Graph path; `..`, for one, would read another."""
    if not is_graph_id(item):
        raise NotFoundOrInvalid(f"this is not the ID of {what}")
    return item


@dataclass(frozen=True)
class Calendar:
    """One of his calendars, those others share with him included (actions.C29)."""

    item: ItemVersion
    name: str
    color: str | None
    hex_color: str | None
    owner: str | None
    owner_name: str | None
    can_edit: bool
    is_default: bool
    is_removable: bool


# C29, one calendar


def read_calendar(submit: Submit, calendar: str, asked_by: Asker) -> Calendar:
    """The calendar with the ID `calendar`, among his own calendars, those shared with him included."""
    return calendar_in(answer_of(submit, calendar_call(calendar, asked_by)))


def calendar_call(calendar: str, asked_by: Asker) -> Call:
    return _api_get(f"/me/calendars/{_checked(calendar, 'a calendar')}", asked_by)


def calendar_in(answer: str) -> Calendar:
    """Raises `ProgramFailed` where the answer is no calendar."""
    try:
        return _calendar(json.loads(answer))
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed("mgraphctl's answer is not a calendar") from error


def _calendar(calendar: dict[str, Any]) -> Calendar:
    owner: dict[str, Any] = calendar.get("owner") or {}
    return Calendar(
        item=ItemVersion(calendar["id"], calendar["changeKey"]),
        name=calendar["name"],
        color=calendar.get("color") or None,
        hex_color=calendar.get("hexColor") or None,
        owner=owner.get("address") or None,
        owner_name=owner.get("name") or None,
        can_edit=bool(calendar.get("canEdit")),
        is_default=bool(calendar.get("isDefaultCalendar")),
        is_removable=bool(calendar.get("isRemovable")),
    )


@dataclass(frozen=True)
class CalendarGroup:
    """One of his calendar groups, with the calendars in it (actions.C28)."""

    item: ItemVersion
    name: str
    calendars: tuple[Calendar, ...]


# C28, his calendar groups and the calendars in each


def list_calendar_groups(submit: Submit, asked_by: Asker) -> tuple[CalendarGroup, ...]:
    """Each of his calendar groups, with its calendars; a calendar shared with him is listed in the
    group it is in. One call for each page of the groups, then one for each page of the calendars
    of each."""
    groups = calendar_groups_in(_every_page(submit, calendar_groups_call(asked_by)))
    return tuple(
        CalendarGroup(
            group,
            name,
            calendars_in(_every_page(submit, group_calendars_call(group.item, asked_by))),
        )
        for group, name in groups
    )


def calendar_groups_call(asked_by: Asker) -> Call:
    return _api_get("/me/calendarGroups", asked_by)


def group_calendars_call(group: str, asked_by: Asker) -> Call:
    return _api_get(
        f"/me/calendarGroups/{_checked(group, 'a calendar group')}/calendars", asked_by
    )


def calendar_groups_in(answer: str) -> tuple[tuple[ItemVersion, str], ...]:
    """Each group's ID and name. Raises `ProgramFailed` where the answer is no list of groups, or
    not the whole of one."""
    try:
        return tuple(
            (ItemVersion(group["id"], group["changeKey"]), group["name"])
            for group in _listed(answer)
        )
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed(
            "mgraphctl's answer is not a list of calendar groups"
        ) from error


def calendars_in(answer: str) -> tuple[Calendar, ...]:
    """Raises `ProgramFailed` where the answer is no list of calendars, or not the whole of one."""
    try:
        return tuple(_calendar(calendar) for calendar in _listed(answer))
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed("mgraphctl's answer is not a list of calendars") from error


@dataclass(frozen=True)
class Reminder:
    """A reminder of one of his events, with when it fires (actions.C25). Times are in UTC."""

    event: ItemVersion
    subject: str
    location: str | None
    starts: datetime
    ends: datetime
    fires: datetime


# C25, upcoming reminders


def upcoming_reminders(
    submit: Submit, start: datetime, end: datetime, asked_by: Asker
) -> tuple[Reminder, ...]:
    """Each reminder that fires from `start` up to `end`, the soonest first."""
    return reminders_in(
        _every_page(submit, reminders_call(start, end, asked_by)), start, end
    )


def reminders_call(start: datetime, end: datetime, asked_by: Asker) -> Call:
    """The first page's call, for the range as given, which Graph takes in UTC."""
    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError("a range of reminders needs its time zone")
    if end <= start:
        raise NotFoundOrInvalid("the range of reminders ends before it starts")
    range_ = f"startDateTime='{_utc(start)}',endDateTime='{_utc(end)}'"
    return _api_get(f"/me/reminderView({range_})", asked_by)


def _utc(time: datetime) -> str:
    return time.astimezone(UTC).replace(tzinfo=None).isoformat(timespec="seconds")


def reminders_in(answer: str, start: datetime, end: datetime) -> tuple[Reminder, ...]:
    """Keeps each reminder whose firing time falls from `start` up to `end`, because reminderView
    also returns an event whose span from its reminder's firing to its end overlaps the range
    (action-facts.A21). Raises `ProgramFailed` where the answer is no list of reminders, or not the
    whole of one."""
    try:
        reminders = [_reminder(reminder) for reminder in _listed(answer, key="eventId")]
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed("mgraphctl's answer is not a list of reminders") from error
    kept = (reminder for reminder in reminders if start <= reminder.fires < end)
    return tuple(sorted(kept, key=lambda reminder: reminder.fires))


def _reminder(reminder: dict[str, Any]) -> Reminder:
    location: dict[str, Any] = reminder.get("eventLocation") or {}
    return Reminder(
        event=ItemVersion(reminder["eventId"], reminder["changeKey"]),
        subject=reminder.get("eventSubject") or "",
        location=location.get("displayName") or None,
        starts=_time(reminder["eventStartTime"]),
        ends=_time(reminder["eventEndTime"]),
        fires=_time(reminder["reminderFireTime"]),
    )


def _time(time: dict[str, Any]) -> datetime:
    """Graph's dateTimeTimeZone, in UTC because no call here asks for another zone."""
    if time["timeZone"] != "UTC":
        raise ValueError(f"a time in {time['timeZone']!r}, not UTC")
    return datetime.fromisoformat(time["dateTime"]).replace(tzinfo=UTC)


type AttachmentKind = Literal["file", "item", "link"]

_KINDS: dict[str, AttachmentKind] = {
    "#microsoft.graph.fileAttachment": "file",
    "#microsoft.graph.itemAttachment": "item",
    "#microsoft.graph.referenceAttachment": "link",
}


@dataclass(frozen=True)
class EventAttachment:
    """One attachment of an event, without its content (actions.C22): a file, an item (a message,
    an event or a contact) or a link."""

    id: str
    name: str
    kind: AttachmentKind
    content_type: str | None
    size: int
    inline: bool
    link: str | None = None
    """A link's address, Graph's `sourceUrl`; None for a file or an item."""


# C22, an event's attachments


def event_attachments(
    submit: Submit, event: str, asked_by: Asker
) -> tuple[EventAttachment, ...]:
    """The attachments of the event with the ID `event`."""
    return event_attachments_in(
        _every_page(submit, event_attachments_call(event, asked_by))
    )


def event_attachments_call(event: str, asked_by: Asker) -> Call:
    return _api_get(f"/me/events/{_checked(event, 'an event')}/attachments", asked_by)


def event_attachments_in(answer: str) -> tuple[EventAttachment, ...]:
    """Raises `ProgramFailed` where the answer is no list of attachments, or not the whole of one."""
    try:
        return tuple(_attachment(attachment) for attachment in _listed(answer))
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed(
            "mgraphctl's answer is not a list of attachments"
        ) from error


def _attachment(attachment: dict[str, Any]) -> EventAttachment:
    return EventAttachment(
        id=attachment["id"],
        name=attachment["name"],
        kind=_KINDS[attachment["@odata.type"]],
        content_type=attachment.get("contentType") or None,
        size=int(attachment["size"]),
        inline=bool(attachment.get("isInline")),
        link=attachment.get("sourceUrl") or None,
    )


# C22, an attachment saved into the working folder (R-371; calendar design, Data and Order of steps)

ITEM_FILES = {
    "#microsoft.graph.message": ".eml",
    "#microsoft.graph.event": ".ics",
    "#microsoft.graph.contact": ".vcf",
}
"""The file `$value` gives for each kind of attached item: MIME, iCal and vCard (`actions.C22`)."""


_CAN_CARRY_MACROS = frozenset({".doc", ".xls", ".ppt", ".odt", ".ods", ".odp"})
"""Saved only once he approves (calendar design, the C22 bullet)."""


@dataclass(frozen=True)
class SavedBefore:
    """A save of the attachment made before under the same request: the file it wrote, and the write
    module's answer, whose entry says when."""

    path: Path
    done: AlreadyDone


def save_attachment(
    submit: Submit,
    event: str,
    attachment: EventAttachment,
    folder: WorkFolder,
    asked_by: Asker,
) -> Path | Waiting | SavedBefore:
    """Saves a file or an item attached to the event with the ID `event` into the working folder
    (assistant CH-17), and gives the file's path. A file keeps the last part of its name; an item,
    whose name is its subject, keeps the whole of it and takes the ending its kind gives. Either is
    saved under `_file_name` of that. A name already in the folder is numbered, as `agenda (2).pdf`,
    so that none of his files is overwritten. A file that can carry macros is saved only once he
    approves, so where the save is not made, what `submit` gave is returned in place of the path;
    asked again under the same request once it was made, it gives `SavedBefore` with the first
    path, and nothing is saved or asked (meta's review of E9.2 F3, 1). A file of any other ending
    outside `effects.SAVED_ENDINGS` is not saved, nor is a link: its address is
    `attachment.link`."""
    if attachment.kind == "link":
        raise NotFoundOrInvalid("a link is not saved; give him its address")
    if attachment.kind == "item":
        name = _file_name(attachment.name)
        name += _item_file(answer_of(submit, item_kind_call(event, attachment.id, asked_by)))
    else:
        name = _file_name(re.split(r"[/\\]", attachment.name)[-1])
        if PureWindowsPath(name).suffix.casefold() not in SAVED_ENDINGS | _CAN_CARRY_MACROS:
            raise NotFoundOrInvalid("this attachment is not saved: it is not a kind of file C22 saves")
    if PureWindowsPath(name).suffix.casefold() in _CAN_CARRY_MACROS:
        before = _saved_before(submit, event, attachment.id, folder, name, asked_by)
        if before is not None:
            return before
    target = _free(folder, name)
    return _given(target, submit(save_call(event, attachment.id, target, asked_by)))


def _given(target: Path, result: Result) -> Path | Waiting | SavedBefore:
    match result:
        case Done():
            return target
        case AlreadyDone():  # The same key covers the same target, though the file may have gone.
            return SavedBefore(target, result)
        case Waiting():
            return result


def _saved_before(
    submit: Submit, event: str, attachment: str, folder: WorkFolder, name: str, asked_by: Asker
) -> Path | Waiting | SavedBefore | None:
    """The save made before under the same request, found by submitting the save to each file of the
    folder named like `name`, in order: `submit` answers `AlreadyDone` for the one that save wrote,
    and refuses any other, whose target is taken, before anything reaches Microsoft. Only a save he
    approved has an entry to be found, so it is asked for a file that can carry macros alone. A file
    gone between the look and the submit is saved or held there, and that is given."""
    root = folder.resolve(".")
    for candidate in _named_like(name):
        if not os.path.lexists(root / candidate):
            continue
        try:
            target = folder.resolve(candidate)
            if target != root / candidate:  # A link, whose save would go to another name.
                continue
            result = submit(save_call(event, attachment, target, asked_by))
        except (Refused, NotFoundOrInvalid):
            continue
        return _given(target, result)
    return None


def _named_like(name: str) -> Iterator[str]:
    """`name`, then `name (2)` and on to `name (999)`."""
    stem, suffix = PureWindowsPath(name).stem, PureWindowsPath(name).suffix
    yield name
    for number in range(2, 1000):
        yield f"{stem} ({number}){suffix}"


def _file_name(name: str) -> str:
    """`name` with each character Windows refuses, and each control or format character, replaced
    by `_`, as Mail 10 names a file (`workfolder.safe_characters`), and its trailing dots and spaces
    dropped, or `item` where that leaves it empty; a name Windows reserves, or one that starts with a
    dot, then gets `_` in front."""
    name = safe_characters(name).rstrip(". ") or "item"
    return f"_{name}" if name.startswith(".") or ntpath.isreserved(name) else name


def item_kind_call(event: str, attachment: str, asked_by: Asker) -> Call:
    """The attachment with its item expanded, whose `@odata.type` says what kind of item it is."""
    path = f"/me/events/{_checked(event, 'an event')}/attachments/" + _checked(
        attachment, "an attachment"
    )
    arguments = ("GET", path, "--query", "$expand=microsoft.graph.itemattachment/item", "--json")
    return Call(Command(Route.MGRAPHCTL, "api", arguments), asked_by)


def save_call(event: str, attachment: str, target: Path, asked_by: Asker) -> Call:
    """mgraphctl's `api GET .../$value --raw --output`, which writes the bytes as they come
    (`mgraphctl.G28`). The write module takes it as a read only where `target` lies in the working
    folder."""
    path = f"/me/events/{_checked(event, 'an event')}/attachments/" + _checked(
        attachment, "an attachment"
    )
    arguments = ("GET", f"{path}/$value", "--raw", "--output", str(target), "--json")
    return Call(Command(Route.MGRAPHCTL, "api", arguments), asked_by)


def _item_file(answer: str) -> str:
    try:
        kind = json.loads(answer)["item"]["@odata.type"]
        return ITEM_FILES[kind]
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed("mgraphctl's answer is not an item C22 saves") from error


def _free(folder: WorkFolder, name: str) -> Path:
    """The path in the working folder for `name`, or for the first of `name (2)`, `name (3)` and on
    that nothing holds. A link holds its name, whether or not it leads anywhere. Raises
    `NotFoundOrInvalid` where the folder refuses the name."""
    root = folder.resolve(".")
    for candidate in _named_like(name):
        # Asked before `resolve`, which follows a link and would give the target of the save another name.
        if os.path.lexists(root / candidate):
            continue
        try:
            return folder.resolve(candidate)
        except Refused as error:
            raise NotFoundOrInvalid("the attachment's name is not one the working folder takes") from error
    raise NotFoundOrInvalid("the working folder holds too many files of the attachment's name")


@dataclass(frozen=True)
class CalendarPermission:
    """Someone his main calendar is shared with or delegated to, or his organisation as a whole,
    with the access they hold (actions.C31)."""

    id: str
    name: str | None
    address: str | None
    role: str
    allowed_roles: tuple[str, ...]
    inside_organization: bool
    removable: bool


@dataclass(frozen=True)
class Sharing:
    """Who holds access to his main calendar. Not `whole` where softeria's cap stopped its paging,
    and then he is told the list is not whole."""

    permissions: tuple[CalendarPermission, ...]
    whole: bool


# C31, who his calendar is shared with


def list_sharing(submit: Submit, asked_by: Asker) -> Sharing:
    return sharing_in(answer_of(submit, sharing_call(asked_by)))


def sharing_call(asked_by: Asker) -> Call:
    """Every page, because without `fetchAllPages` softeria returns the first only (softeria.F80)."""
    inputs = {"fetchAllPages": True}
    return Call(
        Command.of_inputs(Route.SOFTERIA, "list-my-calendar-permissions", inputs),
        asked_by,
    )


def sharing_in(answer: str) -> Sharing:
    """Raises `ProgramFailed` where the answer is no list of permissions."""
    try:
        permissions, whole = _listing(answer)
        return Sharing(
            tuple(_permission(permission) for permission in permissions), whole
        )
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed(
            "softeria's answer is not a list of calendar permissions"
        ) from error


def _permission(permission: dict[str, Any]) -> CalendarPermission:
    person: dict[str, Any] = permission.get("emailAddress") or {}
    return CalendarPermission(
        id=permission["id"],
        name=person.get("name") or None,
        address=person.get("address") or None,
        role=permission["role"],
        allowed_roles=tuple(permission.get("allowedRoles") or ()),
        inside_organization=bool(permission.get("isInsideOrganization")),
        removable=bool(permission.get("isRemovable")),
    )


@dataclass(frozen=True)
class Place:
    """A room or a room list, with its name and address (actions.C33)."""

    id: str
    name: str
    address: str | None


# C33, rooms and room lists. Each list is empty until his tenant's Places setup is done
# (action-facts.A35); until Place.Read.All is consented the route raises `NoPermission`, passed up,
# which the request answers as the missing consent (`consent_missing`).


def consent_missing(error: M365Error) -> bool:
    """Whether `error` is Graph's refusal of a rooms read for lack of Place.Read.All (R-378)."""
    return isinstance(error, NoPermission) and error.status == 403


def find_rooms(
    submit: Submit, asked_by: Asker, room_list: str | None = None
) -> tuple[Place, ...]:
    """The rooms of his organisation, or those of the room list with the ID `room_list`."""
    return places_in(_every_page(submit, rooms_call(asked_by, room_list=room_list)))


def find_room_lists(submit: Submit, asked_by: Asker) -> tuple[Place, ...]:
    return places_in(_every_page(submit, room_lists_call(asked_by)))


def rooms_call(asked_by: Asker, room_list: str | None = None) -> Call:
    if room_list is None:
        return _api_get("/places/microsoft.graph.room", asked_by)
    checked = _checked(room_list, "a room list")
    return _api_get(f"/places/{checked}/microsoft.graph.roomList/rooms", asked_by)


def room_lists_call(asked_by: Asker) -> Call:
    return _api_get("/places/microsoft.graph.roomlist", asked_by)


def places_in(answer: str) -> tuple[Place, ...]:
    """Raises `ProgramFailed` where the answer is no list of rooms or room lists, or not the whole
    of one."""
    try:
        return tuple(
            Place(place["id"], place["displayName"], place.get("emailAddress") or None)
            for place in _listed(answer)
        )
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed("mgraphctl's answer is not a list of places") from error
