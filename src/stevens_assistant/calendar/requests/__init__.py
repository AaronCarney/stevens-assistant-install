"""stevens_assistant.calendar.requests: see ARCHITECTURE.md, section 2. The calendar slice's kinds of
request, and what carries out each, in one table joined from `calendars` and `events` (Stevens
project, `docs/design/requests.md`)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from stevens_assistant.calendar.requests.calendars import (
    CARRIED_OUT_BY as _CALENDARS,
)
from stevens_assistant.calendar.requests.calendars import (
    AttachFile,
    ChangeAccess,
    CreateCalendar,
    DeleteCalendar,
    FindMeetingTimes,
    FindRoomLists,
    FindRooms,
    FreeBusy,
    ListCalendarEvents,
    ListCalendarGroups,
    ListEventAttachments,
    ListEvents,
    ListSharing,
    ReadCalendar,
    ReadEvent,
    RemoveAccess,
    RenameCalendar,
    SaveAttachment,
    SearchEvents,
    SeeRange,
    ShareCalendar,
    UpcomingReminders,
    carried_out_in,
)
from stevens_assistant.calendar.requests.events import (
    CARRIED_OUT_BY as _EVENTS,
)
from stevens_assistant.calendar.requests.events import (
    Accept,
    AcceptTentatively,
    AddAttendees,
    AddEventCategory,
    AddTeamsLink,
    CancelMeeting,
    ChangeEvent,
    ChangeSeries,
    CreateEvent,
    CreateEventIn,
    CreateSeries,
    CreateTeamsMeeting,
    Decline,
    DeleteEvent,
    DismissReminder,
    ForwardEvent,
    ListOccurrences,
    ProposeTime,
    RemoveAttachment,
    SetReminder,
    SnoozeReminder,
)
from stevens_assistant.chains.carry_out_request import OneCall, ReadWhole

__all__ = [
    "CARRIED_OUT_BY",
    "Accept",
    "AcceptTentatively",
    "AddAttendees",
    "AddEventCategory",
    "AddTeamsLink",
    "AttachFile",
    "CalendarRequest",
    "CancelMeeting",
    "ChangeAccess",
    "ChangeEvent",
    "ChangeSeries",
    "CreateCalendar",
    "CreateEvent",
    "CreateEventIn",
    "CreateSeries",
    "CreateTeamsMeeting",
    "Decline",
    "DeleteCalendar",
    "DeleteEvent",
    "DismissReminder",
    "FindMeetingTimes",
    "FindRoomLists",
    "FindRooms",
    "ForwardEvent",
    "FreeBusy",
    "ListCalendarEvents",
    "ListCalendarGroups",
    "ListEventAttachments",
    "ListEvents",
    "ListOccurrences",
    "ListSharing",
    "ProposeTime",
    "ReadCalendar",
    "ReadEvent",
    "RemoveAccess",
    "RemoveAttachment",
    "RenameCalendar",
    "SaveAttachment",
    "SearchEvents",
    "SeeRange",
    "SetReminder",
    "ShareCalendar",
    "SnoozeReminder",
    "UpcomingReminders",
    "carried_out_in",
]

type CalendarRequest = (
    Accept
    | AcceptTentatively
    | AddAttendees
    | AddEventCategory
    | AddTeamsLink
    | AttachFile
    | CancelMeeting
    | ChangeAccess
    | ChangeEvent
    | ChangeSeries
    | CreateCalendar
    | CreateEvent
    | CreateEventIn
    | CreateSeries
    | CreateTeamsMeeting
    | Decline
    | DeleteCalendar
    | DeleteEvent
    | DismissReminder
    | FindMeetingTimes
    | FindRoomLists
    | FindRooms
    | ForwardEvent
    | FreeBusy
    | ListCalendarEvents
    | ListCalendarGroups
    | ListEventAttachments
    | ListEvents
    | ListOccurrences
    | ListSharing
    | ProposeTime
    | ReadCalendar
    | ReadEvent
    | RemoveAccess
    | RemoveAttachment
    | RenameCalendar
    | SaveAttachment
    | SearchEvents
    | SeeRange
    | SetReminder
    | ShareCalendar
    | SnoozeReminder
    | UpcomingReminders
)

_IN_BOTH = sorted(kind.__name__ for kind in _CALENDARS.keys() & _EVENTS.keys())
if _IN_BOTH:
    raise RuntimeError(
        f"kinds of request in both halves of the calendar's table: {_IN_BOTH}"
    )

CARRIED_OUT_BY: Mapping[type, OneCall[Any, Any] | ReadWhole[Any]] = {
    **_CALENDARS,
    **_EVENTS,
}
