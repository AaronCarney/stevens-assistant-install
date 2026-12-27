"""The calendar slice's kinds of request for its reads and for changes to a whole calendar and to
whom it is shared with, and what carries out each (Stevens project, `docs/design/requests.md`;
`docs/areas/assistant/areas/calendar/design/calendar.md`)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from stevens_assistant.calendar.primitives.calendars import (
    SavedBefore,
    calendar_call,
    calendar_in,
    consent_missing,
    event_attachments,
    event_attachments_call,
    event_attachments_in,
    item_kind_call,
    list_calendar_groups,
    places_in,
    room_lists_call,
    rooms_call,
    save_attachment,
    sharing_call,
    sharing_in,
    upcoming_reminders,
)
from stevens_assistant.calendar.operations.reading import (
    marked,
    read_event_shown,
    shown_attachments,
    shown_calendar,
    shown_events,
    shown_found,
    shown_groups,
    shown_meeting_times,
    shown_range,
    shown_reminders,
    shown_sharing,
)
from stevens_assistant.calendar.primitives.reads import (
    EventList,
    FoundEvent,
    MeetingTimes,
    calendar_events_by_immutable_id_call,
    calendar_events_call,
    event_by_immutable_id_call,
    event_call,
    event_changes_call,
    events_call,
    events_in,
    free_busy,
    meeting_times_call,
    meeting_times_in,
    range_by_immutable_id_call,
    search_call,
    search_in,
    see_range,
)
from stevens_assistant.calendar.primitives.responding import checked_attachment
from stevens_assistant.calendar.primitives.sharing import (
    Role,
    calendar_made_in,
    change_access,
    create_calendar_call,
    delete_calendar,
    permission_made_in,
    remove_access,
    rename_calendar,
    share_calendar,
)
from stevens_assistant.calendar.requests.reading import answer_alone
from stevens_assistant.calendar.requests.zone import FILLED_BY_REQUESTS
from stevens_assistant.calls import Asker, Call
from stevens_assistant.chains.carry_out_request import (
    GivenBefore,
    OneCall,
    ReadWhole,
    Submit,
)
from stevens_assistant.gate import Waiting
from stevens_assistant.m365.errors import M365Error, NotFoundOrInvalid, ProgramFailed
from stevens_assistant.workfolder import WorkFolder
from stevens_assistant.writes import Done, Result

if TYPE_CHECKING:
    from stevens_assistant.requests.answers import NotDone

NOT_A_REQUEST: frozenset[Callable[..., Call]] = frozenset(
    {
        item_kind_call,  # C22's save: a read before `save_call`.
        event_changes_call,  # C34: one call per page, and every page makes the result.
        # The take-in's reads with immutable IDs (records R-66), each run by its caller:
        range_by_immutable_id_call,  # one call per page of the take-in's range.
        event_by_immutable_id_call,  # the take-in's read of one event.
        calendar_events_by_immutable_id_call,  # one call per page, for existing events.
    }
)
"""The `*_call` functions of this half's primitives that no kind of request here carries out."""


@dataclass(frozen=True)
class ListEvents:
    """The events of his main calendar, each series once (C1). Its result is an `EventList`. Text
    others wrote comes marked as from others, with text he would not see left out; where that
    cannot be checked, the text is left out and its field says so."""


@dataclass(frozen=True)
class ReadEvent:
    """One event (C2). Its result is an `EventDetail`. Text others wrote comes marked as from
    others, with text he would not see left out; where that cannot be checked, the text is left out
    and its field says so."""

    event: str
    """The event's Graph ID."""
    time_zone: str = field(default="", kw_only=True, metadata=FILLED_BY_REQUESTS)
    """His mailbox's IANA zone, filled in by `Requests` from his mailbox settings (M1); a value given
    here is replaced."""


@dataclass(frozen=True)
class ListCalendarEvents:
    """The events of another of his calendars, or one shared with him, each series once (C4). Its
    result is an `EventList`. Text others wrote comes marked as from others, with text he would not
    see left out; where that cannot be checked, the text is left out and its field says so."""

    calendar: str
    """The calendar's Graph ID."""


@dataclass(frozen=True)
class SearchEvents:
    """The events of his main calendar that a word finds (C5). Its result is a tuple of
    `FoundEvent`. Text others wrote comes marked as from others, with text he would not see left
    out; where that cannot be checked, the text is left out and its field says so."""

    query: str
    """The word or words to find; it cannot start with `-`."""


@dataclass(frozen=True)
class FindMeetingTimes:
    """Times at which the people named and he are free (C7). Its result is a `MeetingTimes`."""

    attendees: tuple[str, ...]
    """Each one's address."""
    minutes: int
    """How long the meeting lasts, in minutes."""
    start: datetime
    """The earliest it may start, a date-time with its offset."""
    end: datetime
    """The end of the time searched, after `start`, a date-time with its offset."""


@dataclass(frozen=True)
class ListEventAttachments:
    """The attachments of one event, without their content (C22). Its result is a tuple of
    `EventAttachment`. Text others wrote comes marked as from others, with text he would not see
    left out; where that cannot be checked, the text is left out and its field says so."""

    event: str
    """The event's Graph ID."""


@dataclass(frozen=True)
class SaveAttachment:
    """A file or an Outlook item attached to an event, saved into the working folder (C22). Its
    result is the saved file's path as the working folder's own tools take it: relative to the
    folder, with forward slashes."""

    event: str
    """The event's Graph ID."""
    attachment: str
    """The attachment's ID, as the list of the event's attachments gives it."""


@dataclass(frozen=True)
class AttachFile:
    """He attaches a file from the working folder to an event (C23), never to an invitation
    (R-427). On a meeting nothing is sent to the attendees, so they are not sent the file. A file
    of 3 MB or more cannot be attached yet. It has no result."""

    event: str
    """The event's Graph ID."""
    file: str
    """The file's path in the working folder, as the file tools take it."""
    time_zone: str = field(default="", kw_only=True, metadata=FILLED_BY_REQUESTS)
    """His mailbox's IANA zone, filled in by `Requests` from his mailbox settings (M1); a value given
    here is replaced."""
    version: str | None = None
    """The event's `changeKey` as last read; only recorded, never checked, so it may be left out."""


@dataclass(frozen=True)
class ReadCalendar:
    """One of his calendars (C29). Its result is a `Calendar`. Text others wrote comes marked as
    from others, with text he would not see left out; where that cannot be checked, the text is
    left out and its field says so."""

    calendar: str
    """The calendar's Graph ID."""


@dataclass(frozen=True)
class ListSharing:
    """Who holds access to his main calendar (C31). Its result is a `Sharing`. Text others wrote
    comes marked as from others, with text he would not see left out; where that cannot be checked,
    the text is left out and its field says so."""


@dataclass(frozen=True)
class FindRooms:
    """The rooms of his organisation, or of one room list (C33). Its result is a tuple of
    `Place`."""

    room_list: str | None = None
    """The room list's ID; None for every room."""


@dataclass(frozen=True)
class FindRoomLists:
    """The room lists of his organisation (C33). Its result is a tuple of `Place`."""


@dataclass(frozen=True)
class SeeRange:
    """What is on his calendar, or on another calendar of his or one shared with him, between two
    times: each event that overlaps them, each occurrence of a repeating event on its own (C3).
    Its result is a list of `Event`. Text others wrote comes marked as from others, with text he
    would not see left out; where that cannot be checked, the text is left out and its field says
    so."""

    start: datetime
    """Where the range starts, a date-time with its offset."""
    end: datetime
    """Where the range ends, after `start`, a date-time with its offset."""
    calendar: str | None = None
    """The Graph ID of another calendar; left out, his main calendar."""


@dataclass(frozen=True)
class FreeBusy:
    """When each person or room named is free, busy, tentative, out of office or working
    elsewhere between two times, as their calendars share it with him (C6). Its result is a list
    of `Schedule`, one for each."""

    people: tuple[str, ...]
    """Each person's or room's email address, at least one."""
    start: datetime
    """Where the range starts, a date-time with its offset."""
    end: datetime
    """Where the range ends, after `start`, a date-time with its offset."""


@dataclass(frozen=True)
class UpcomingReminders:
    """The reminders of his events that fire between two times, the soonest first (C25). Its
    result is a list of `Reminder`. Text others wrote comes marked as from others, with text he
    would not see left out; where that cannot be checked, the text is left out and its field says
    so."""

    start: datetime
    """The earliest a reminder listed fires, a date-time with its offset."""
    end: datetime
    """Reminders that fire before this are listed, a date-time with its offset after `start`."""


@dataclass(frozen=True)
class ListCalendarGroups:
    """His calendar groups, with the calendars in each, those shared with him included (C28). Its
    result is a list of `CalendarGroup`. Text others wrote comes marked as from others, with text he
    would not see left out; where that cannot be checked, the text is left out and its field says
    so."""


@dataclass(frozen=True)
class CreateCalendar:
    """A new calendar of his (C30). Its result is the calendar made, an `ItemVersion`."""

    name: str
    """The new calendar's name."""


@dataclass(frozen=True)
class RenameCalendar:
    """A new name for one of his calendars (C30). It has no result."""

    calendar: str
    """The Graph ID of the calendar, which cannot be his main one."""
    name: str
    """The calendar's new name."""
    version: str | None = None
    """The calendar's `changeKey` as last read; recorded only, never checked; may be left out."""


@dataclass(frozen=True)
class DeleteCalendar:
    """The delete of one of his calendars, with its events (C30). It has no result."""

    calendar: str
    """The Graph ID of the calendar, which cannot be his main one."""
    version: str | None = None
    """The calendar's `changeKey` as last read; recorded only, never checked; may be left out."""


@dataclass(frozen=True)
class ShareCalendar:
    """A share of his main calendar with a person not yet listed (C32, X5). Its result is the share
    made, an `ItemVersion`."""

    address: str
    """The email address of a person who has no access yet."""
    role: Role
    """What they may do: `freeBusyRead`, `limitedRead`, `read` or `write`."""


@dataclass(frozen=True)
class ChangeAccess:
    """Another access for a person, a delegate or his organisation (C32, X5). It has no result."""

    permission: str
    """The share's ID."""
    role: Role
    """The new access; a delegate role only for a delegate, `none` to end his organisation's."""


@dataclass(frozen=True)
class RemoveAccess:
    """The end of a person's or a delegate's access to his calendar (C32, X5). It has no
    result."""

    permission: str
    """The share's ID."""


def _see_range(submit: Submit, request: SeeRange, asked_by: Asker) -> object:
    try:
        return shown_range(
            see_range(submit, request.start, request.end, asked_by, calendar=request.calendar)
        )
    except NotFoundOrInvalid as error:
        # A read run whole has no `refused`, so the answer of `calendar_not_found` goes in the
        # error, which `Requests` gives him as it stands.
        own = None if request.calendar is None else calendar_not_found(error)
        if own is None:
            raise
        raise NotFoundOrInvalid(own.text) from error


def _free_busy(submit: Submit, request: FreeBusy, asked_by: Asker) -> object:
    return free_busy(submit, request.people, request.start, request.end, asked_by)


def _reminders(submit: Submit, request: UpcomingReminders, asked_by: Asker) -> object:
    return shown_reminders(upcoming_reminders(submit, request.start, request.end, asked_by))


def _groups(submit: Submit, _: ListCalendarGroups, asked_by: Asker) -> object:
    return shown_groups(list_calendar_groups(submit, asked_by))


def _write_of(
    primitive: Callable[[Submit], Result], submit: Submit, *, read: Callable[[], Call]
) -> Call:
    """The call `primitive` ends in, held back and not made. The primitive runs whole, so the read
    and the checks are its own; only `read` reaches `submit`, so that nothing else can be made
    here."""
    held: list[Call] = []

    def hold(call: Call) -> Result:
        if call == read():
            return submit(call)
        held.append(call)
        return Done("", call.items)

    primitive(hold)
    if len(held) != 1:
        raise ProgramFailed("the primitive held back other than one write")
    return held[0]


def _events(_: Submit, request: ListEvents, asked_by: Asker) -> Call:
    return events_call(asked_by)


def _event(_: Submit, request: ReadEvent, asked_by: Asker) -> Call:
    return event_call(request.event, request.time_zone, asked_by, html=True)


def _calendar_events(_: Submit, request: ListCalendarEvents, asked_by: Asker) -> Call:
    return calendar_events_call(request.calendar, asked_by)


def _search(_: Submit, request: SearchEvents, asked_by: Asker) -> Call:
    return search_call(request.query, asked_by)


def _meeting_times(_: Submit, request: FindMeetingTimes, asked_by: Asker) -> Call:
    return meeting_times_call(
        request.attendees, request.minutes, request.start, request.end, asked_by
    )


def _attachments(_: Submit, request: ListEventAttachments, asked_by: Asker) -> Call:
    return event_attachments_call(request.event, asked_by)


def _calendar(_: Submit, request: ReadCalendar, asked_by: Asker) -> Call:
    return calendar_call(request.calendar, asked_by)


def _sharing(_: Submit, request: ListSharing, asked_by: Asker) -> Call:
    return sharing_call(asked_by)


def _rooms(_: Submit, request: FindRooms, asked_by: Asker) -> Call:
    return rooms_call(asked_by, room_list=request.room_list)


def _room_lists(_: Submit, request: FindRoomLists, asked_by: Asker) -> Call:
    return room_lists_call(asked_by)


def _create(_: Submit, request: CreateCalendar, asked_by: Asker) -> Call:
    return create_calendar_call(request.name, asked_by)


def _rename(submit: Submit, request: RenameCalendar, asked_by: Asker) -> Call:
    return _write_of(
        lambda hold: rename_calendar(
            hold, request.calendar, request.name, asked_by, version=request.version
        ),
        submit,
        read=lambda: calendar_call(request.calendar, asked_by),
    )


def _delete(submit: Submit, request: DeleteCalendar, asked_by: Asker) -> Call:
    return _write_of(
        lambda hold: delete_calendar(
            hold, request.calendar, asked_by, version=request.version
        ),
        submit,
        read=lambda: calendar_call(request.calendar, asked_by),
    )


def _share(submit: Submit, request: ShareCalendar, asked_by: Asker) -> Call:
    return _write_of(
        lambda hold: share_calendar(hold, request.address, request.role, asked_by),
        submit,
        read=lambda: sharing_call(asked_by),
    )


def _change_access(submit: Submit, request: ChangeAccess, asked_by: Asker) -> Call:
    return _write_of(
        lambda hold: change_access(hold, request.permission, request.role, asked_by),
        submit,
        read=lambda: sharing_call(asked_by),
    )


def _remove_access(submit: Submit, request: RemoveAccess, asked_by: Asker) -> Call:
    return _write_of(
        lambda hold: remove_access(hold, request.permission, asked_by),
        submit,
        read=lambda: sharing_call(asked_by),
    )


def _save(
    folder: WorkFolder, submit: Submit, request: SaveAttachment, asked_by: Asker
) -> str | Waiting | GivenBefore:
    """Reads the event's attachments for the one he names, then saves it with the primitive."""
    attached = event_attachments(submit, request.event, asked_by)
    named = next((each for each in attached if each.id == request.attachment), None)
    if named is None:
        raise NotFoundOrInvalid("the event has no attachment with that ID")
    # The primitive's refusal of a link does not say its address, which the design gives him.
    if named.kind == "link" and named.link is not None:
        raise NotFoundOrInvalid(f"a link is not saved; its address is {marked('link', named.link)}")
    saved = save_attachment(submit, request.event, named, folder, asked_by)
    if isinstance(saved, SavedBefore):
        work = saved.done.work
        return GivenBefore(folder.named(saved.path), None if work is None else work.finished)
    if isinstance(saved, Path):
        return folder.named(saved)
    return saved


def _saved_to(folder: WorkFolder, call: Call, _: str) -> str:
    """Where a save held for his approval wrote the file: the path its call gave mgraphctl."""
    arguments = call.command.arguments
    return folder.named(Path(arguments[arguments.index("--output") + 1]))


def _attach(
    folder: WorkFolder, submit: Submit, request: AttachFile, asked_by: Asker
) -> Call:
    return checked_attachment(
        submit,
        request.event,
        Path(request.file),
        folder.resolve("."),
        request.time_zone,
        asked_by,
        version=request.version,
    )


def carried_out_in(
    folder: WorkFolder,
) -> Mapping[type, OneCall[Any, Any] | ReadWhole[Any]]:
    """The entries of this half that need the working folder, for `Requests` to add to its table."""
    return {
        SaveAttachment: ReadWhole(partial(_save, folder), held=partial(_saved_to, folder)),
        AttachFile: OneCall(partial(_attach, folder), answer_alone(_no_result)),
    }


def events_shown(answer: str) -> EventList:
    """`events_in`'s events as a model may read them (`reading.shown_events`)."""
    return shown_events(events_in(answer))


def found_shown(answer: str) -> tuple[FoundEvent, ...]:
    """`search_in`'s events as a model may read them (`reading.shown_found`)."""
    return shown_found(search_in(answer))


def meeting_times_shown(answer: str) -> MeetingTimes:
    """`meeting_times_in`'s times as a model may read them (`reading.shown_meeting_times`)."""
    return shown_meeting_times(meeting_times_in(answer))


def attachments_shown(answer: str) -> object:
    """`event_attachments_in`'s attachments as a model may read them."""
    return shown_attachments(event_attachments_in(answer))


def calendar_shown(answer: str) -> object:
    """`calendar_in`'s calendar as a model may read it."""
    return shown_calendar(calendar_in(answer))


def sharing_shown(answer: str) -> object:
    """`sharing_in`'s shares as a model may read them."""
    return shown_sharing(sharing_in(answer))


def _no_result(_: str) -> None:
    return None


def calendar_not_found(error: M365Error) -> NotDone | None:
    """R-425: the answer where the calendar a read names is not among his, as a share he has not
    accepted is not (the design's Q-21). mgraphctl says NOT_FOUND for a name, and Graph 404 for an
    ID."""
    # Imported here: `requests` imports this module, so a top-level import is a cycle.
    from stevens_assistant.requests.answers import NotDone, Reason

    if not isinstance(error, NotFoundOrInvalid):
        return None
    if error.status != 404 and not str(error).startswith("error[NOT_FOUND]"):
        return None
    return NotDone(
        Reason.NOT_FOUND_OR_INVALID,
        "no calendar of his has that name; if someone shared it with him, he accepts the share in"
        " Outlook first",
    )


def _rooms_refused(error: M365Error) -> NotDone | None:
    """R-378: the answer where his consent is missing."""
    # Imported here: `requests` imports this module, so a top-level import is a cycle.
    from stevens_assistant.requests.answers import NotDone, Reason

    if not consent_missing(error):
        return None
    return NotDone(
        Reason.NO_PERMISSION,
        "finding rooms needs an administrator's consent to Place.Read.All, which has not been given",
    )


CARRIED_OUT_BY: Mapping[type, OneCall[Any, Any] | ReadWhole[Any]] = {
    ListEvents: OneCall(_events, answer_alone(events_shown)),
    ReadEvent: OneCall(_event, answer_alone(read_event_shown)),
    ListCalendarEvents: OneCall(
        _calendar_events, answer_alone(events_shown), calendar_not_found
    ),
    SearchEvents: OneCall(_search, answer_alone(found_shown)),
    FindMeetingTimes: OneCall(_meeting_times, answer_alone(meeting_times_shown)),
    ListEventAttachments: OneCall(_attachments, answer_alone(attachments_shown)),
    ReadCalendar: OneCall(_calendar, answer_alone(calendar_shown), calendar_not_found),
    ListSharing: OneCall(_sharing, answer_alone(sharing_shown)),
    FindRooms: OneCall(_rooms, answer_alone(places_in), _rooms_refused),
    FindRoomLists: OneCall(_room_lists, answer_alone(places_in), _rooms_refused),
    CreateCalendar: OneCall(_create, answer_alone(calendar_made_in)),
    RenameCalendar: OneCall(_rename, answer_alone(_no_result)),
    DeleteCalendar: OneCall(_delete, answer_alone(_no_result)),
    ShareCalendar: OneCall(_share, answer_alone(permission_made_in)),
    ChangeAccess: OneCall(_change_access, answer_alone(_no_result)),
    RemoveAccess: OneCall(_remove_access, answer_alone(_no_result)),
    SeeRange: ReadWhole(_see_range),
    FreeBusy: ReadWhole(_free_busy),
    UpcomingReminders: ReadWhole(_reminders),
    ListCalendarGroups: ReadWhole(_groups),
}
