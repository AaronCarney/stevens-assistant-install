"""The kinds of request for the events actions, and what carries out each (Stevens project,
`docs/design/requests.md` and `docs/areas/assistant/areas/calendar/areas/events/design/events.md`).

Each build returns the call its action's primitive makes, after the reads that primitive makes.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from stevens_assistant.calendar.primitives.changing import (
    EventChange,
    Invitee,
    add_attendees_call,
    add_event_category_call,
    cancel_meeting_call,
    change_event_call,
    delete_event_call,
    dismiss_reminder_call,
    forward_event_call,
    read_standing,
    set_reminder_call,
    snooze_reminder_call,
    snooze_time,
)
from stevens_assistant.calendar.primitives.creating import (
    NewEvent,
    Recurrence,
    add_teams_link_call,
    change_series_call,
    create_event_call,
    create_event_in_call,
    create_series_call,
    event_made,
    occurrences_call,
    teams_meeting_call,
    teams_meeting_in,
)
from stevens_assistant.calendar.primitives.responding import (
    PROPOSALS_NOT_TAKEN,
    accept_call,
    accept_tentatively_call,
    checked_proposal,
    checked_removal,
    decline_call,
    proposal_refused,
)
from stevens_assistant.calendar.requests.calendars import events_shown
from stevens_assistant.calendar.requests.reading import answer_alone
from stevens_assistant.calendar.requests.zone import FILLED_BY_REQUESTS
from stevens_assistant.calls import Asker, Call, ItemVersion
from stevens_assistant.chains.carry_out_request import OneCall, Submit
from stevens_assistant.m365.errors import M365Error, NotFoundOrInvalid
from stevens_assistant.writes import Done

if TYPE_CHECKING:
    from stevens_assistant.requests.answers import NotDone


def _no_result(_: str) -> None:
    return None


# C15 to C17, an answer to an invitation


@dataclass(frozen=True)
class Accept:
    """He accepts an invitation (C15). It has no result."""

    event: str
    """The event's Graph ID."""
    time_zone: str = field(default="", kw_only=True, metadata=FILLED_BY_REQUESTS)
    """His mailbox's IANA zone, filled in by `Requests` from his mailbox settings (M1); a value given
    here is replaced."""
    comment: str | None = None
    """A message to the organiser with his answer; left out, none. Not allowed with `send` false."""
    send: bool = True
    """Whether the organiser is sent his answer; true if left out."""
    version: str | None = None
    """The event's `changeKey` as last read; only recorded, never checked, so it may be left out."""


@dataclass(frozen=True)
class AcceptTentatively:
    """He accepts an invitation tentatively (C16). It has no result."""

    event: str
    """The event's Graph ID."""
    time_zone: str = field(default="", kw_only=True, metadata=FILLED_BY_REQUESTS)
    """His mailbox's IANA zone, filled in by `Requests` from his mailbox settings (M1); a value given
    here is replaced."""
    comment: str | None = None
    """A message to the organiser with his answer; left out, none. Not allowed with `send` false."""
    send: bool = True
    """Whether the organiser is sent his answer; true if left out."""
    version: str | None = None
    """The event's `changeKey` as last read; only recorded, never checked, so it may be left out."""


@dataclass(frozen=True)
class Decline:
    """He declines an invitation (C17). It has no result."""

    event: str
    """The event's Graph ID."""
    time_zone: str = field(default="", kw_only=True, metadata=FILLED_BY_REQUESTS)
    """His mailbox's IANA zone, filled in by `Requests` from his mailbox settings (M1); a value given
    here is replaced."""
    comment: str | None = None
    """A message to the organiser with his answer; left out, none. Not allowed with `send` false."""
    send: bool = True
    """Whether the organiser is sent his answer; true if left out."""
    version: str | None = None
    """The event's `changeKey` as last read; only recorded, never checked, so it may be left out."""


def _accept(_: Submit, request: Accept, asked_by: Asker) -> Call:
    return accept_call(
        request.event,
        request.time_zone,
        asked_by,
        comment=request.comment,
        send=request.send,
        version=request.version,
    )


def _accept_tentatively(_: Submit, request: AcceptTentatively, asked_by: Asker) -> Call:
    return accept_tentatively_call(
        request.event,
        request.time_zone,
        asked_by,
        comment=request.comment,
        send=request.send,
        version=request.version,
    )


def _decline(_: Submit, request: Decline, asked_by: Asker) -> Call:
    return decline_call(
        request.event,
        request.time_zone,
        asked_by,
        comment=request.comment,
        send=request.send,
        version=request.version,
    )


# C18, a new time proposed


@dataclass(frozen=True)
class ProposeTime:
    """He proposes a new time for an invitation, accepting it tentatively, or declining it where
    `decline` (C18). The times are his wall-clock times in `time_zone`. It has no result."""

    event: str
    """The event's Graph ID."""
    start: datetime
    """The proposed start, his wall-clock time in `time_zone`, without an offset."""
    end: datetime
    """The proposed end, after `start`, in the same form."""
    time_zone: str = field(default="", kw_only=True, metadata=FILLED_BY_REQUESTS)
    """His mailbox's IANA zone, filled in by `Requests` from his mailbox settings (M1); a value given
    here is replaced."""
    decline: bool = False
    """True declines as it proposes; left out, he accepts tentatively."""
    comment: str | None = None
    """A message to the organiser with the proposal; left out, none."""
    version: str | None = None
    """The event's `changeKey` as last read; only recorded, never checked, so it may be left out."""


def _propose_time(submit: Submit, request: ProposeTime, asked_by: Asker) -> Call:
    return checked_proposal(
        submit,
        request.event,
        request.start,
        request.end,
        request.time_zone,
        asked_by,
        decline=request.decline,
        comment=request.comment,
        version=request.version,
    )


def _proposal_not_taken(error: M365Error) -> NotDone | None:
    """The answer to Graph's refusal of a proposal, which `propose_time` gives where it submits."""
    # Imported here: `requests` imports this module, so a top-level import is a cycle.
    from stevens_assistant.requests.answers import NotDone, Reason

    if not (isinstance(error, NotFoundOrInvalid) and proposal_refused(error)):
        return None
    return NotDone(Reason.NOT_FOUND_OR_INVALID, PROPOSALS_NOT_TAKEN)


# C11 and C12, a delete and a cancel; on an invitation he does not organise, C17 instead

_MGRAPHCTLS_DECLINE = "Declined."
"""All mgraphctl 0.6.0 prints for a decline made without `--json`; a delete and a cancel answer in
JSON."""


@dataclass(frozen=True)
class DeclinedInstead:
    """What he is told where a delete or a cancel was made as a decline (R-382, R-383)."""

    note: str = "He does not organise this event, so it was declined instead."


@dataclass(frozen=True)
class DeleteEvent:
    """He deletes an event (C11); an invitation is declined instead (R-382). Its result is None, or
    `DeclinedInstead`."""

    event: str
    """The event's Graph ID."""
    time_zone: str = field(default="", kw_only=True, metadata=FILLED_BY_REQUESTS)
    """His mailbox's IANA zone, filled in by `Requests` from his mailbox settings (M1); a value given
    here is replaced."""
    send: bool = True
    """Read only where it is declined: whether the organiser is sent his answer (R-386)."""
    version: str | None = None
    """The event's `changeKey` as last read; only recorded, never checked, so it may be left out."""


@dataclass(frozen=True)
class CancelMeeting:
    """He cancels a meeting (C12); one he does not organise is declined instead (R-383). Its result
    is None, or `DeclinedInstead`."""

    event: str
    """The event's Graph ID."""
    comment: str
    """The cancellation's message, or the decline's comment."""
    time_zone: str = field(default="", kw_only=True, metadata=FILLED_BY_REQUESTS)
    """His mailbox's IANA zone, filled in by `Requests` from his mailbox settings (M1); a value given
    here is replaced."""
    send: bool = True
    """Read only where it is declined: whether the organiser is sent his answer (R-386)."""
    version: str | None = None
    """The event's `changeKey` as last read; only recorded, never checked, so it may be left out."""


def _delete(submit: Submit, request: DeleteEvent, asked_by: Asker) -> Call:
    if read_standing(submit, request.event, request.time_zone, asked_by).organises:
        return delete_event_call(
            request.event, request.time_zone, asked_by, version=request.version
        )
    declined = decline_call(
        request.event,
        request.time_zone,
        asked_by,
        send=request.send,
        version=request.version,
    )
    return _instead(declined, "deleted", request.send)


def _cancel(submit: Submit, request: CancelMeeting, asked_by: Asker) -> Call:
    if read_standing(submit, request.event, request.time_zone, asked_by).organises:
        return cancel_meeting_call(
            request.event,
            request.comment,
            request.time_zone,
            asked_by,
            version=request.version,
        )
    declined = decline_call(
        request.event,
        request.time_zone,
        asked_by,
        comment=request.comment or None,
        send=request.send,
        version=request.version,
    )
    return _instead(declined, "cancelled", request.send)


def _instead(declined: Call, asked: str, send: bool) -> Call:
    """The decline with the line its prompt shows first (R-382, R-383)."""
    answer = "your answer" if send else "no answer"
    line = (
        f"You do not organise this meeting, so it will be declined rather than {asked}, which"
        f" takes it off your calendar, and {answer} is sent to the organiser."
    )
    return replace(declined, instead_of=line)


def _declined_instead(answer: str) -> DeclinedInstead | None:
    """Never raises, because the call has been made."""
    return DeclinedInstead() if answer.strip() == _MGRAPHCTLS_DECLINE else None


# C10 and C13, a change and attendees added


@dataclass(frozen=True)
class ChangeEvent:
    """He changes an event (C10; M12 where he gives the whole list of categories). It has no
    result."""

    event: str
    """The event's Graph ID."""
    change: EventChange
    """Fields to set, others stay; `start`/`end` without offset; a list replaces the whole list."""
    time_zone: str = field(default="", kw_only=True, metadata=FILLED_BY_REQUESTS)
    """His mailbox's IANA zone, filled in by `Requests` from his mailbox settings (M1); a value given
    here is replaced."""
    version: str | None = None
    """The event's `changeKey` as last read; only recorded, never checked, so it may be left out."""


@dataclass(frozen=True)
class AddAttendees:
    """He adds people to a meeting (C13). It has no result."""

    event: str
    """The event's Graph ID."""
    added: tuple[Invitee, ...]
    """The people to add, each by email address and required or optional; a room is refused."""
    time_zone: str = field(default="", kw_only=True, metadata=FILLED_BY_REQUESTS)
    """His mailbox's IANA zone, filled in by `Requests` from his mailbox settings (M1); a value given
    here is replaced."""
    version: str | None = None
    """The event's `changeKey` as last read; only recorded, never checked, so it may be left out."""


@dataclass(frozen=True)
class AddEventCategory:
    """He adds one category to an event, keeping those it has (M12). It has no result."""

    event: str
    """The event's Graph ID."""
    category: str
    """The category's name."""
    time_zone: str = field(default="", kw_only=True, metadata=FILLED_BY_REQUESTS)
    """His mailbox's IANA zone, filled in by `Requests` from his mailbox settings (M1); a value given
    here is replaced."""
    version: str | None = None
    """The event's `changeKey` as last read; only recorded, never checked, so it may be left out."""


def _add_event_category(submit: Submit, request: AddEventCategory, asked_by: Asker) -> Call:
    standing = read_standing(submit, request.event, request.time_zone, asked_by)
    return add_event_category_call(
        request.event,
        request.category,
        request.time_zone,
        standing,
        asked_by,
        version=request.version,
    )


def _change(submit: Submit, request: ChangeEvent, asked_by: Asker) -> Call:
    standing = read_standing(submit, request.event, request.time_zone, asked_by)
    return change_event_call(
        request.event,
        request.change,
        request.time_zone,
        standing,
        asked_by,
        version=request.version,
    )


def _add_attendees(submit: Submit, request: AddAttendees, asked_by: Asker) -> Call:
    standing = read_standing(submit, request.event, request.time_zone, asked_by)
    return add_attendees_call(
        request.event,
        request.added,
        request.time_zone,
        standing,
        asked_by,
        version=request.version,
    )


# C14 and C24, a forward and an attachment taken off


@dataclass(frozen=True)
class ForwardEvent:
    """He forwards an event (C14). It has no result."""

    event: str
    """The event's Graph ID."""
    to: tuple[str, ...]
    """The email address of each person it is forwarded to, at least one."""
    comment: str
    """The message sent with it; empty for none."""
    time_zone: str = field(default="", kw_only=True, metadata=FILLED_BY_REQUESTS)
    """His mailbox's IANA zone, filled in by `Requests` from his mailbox settings (M1); a value given
    here is replaced."""
    version: str | None = None
    """The event's `changeKey` as last read; only recorded, never checked, so it may be left out."""


@dataclass(frozen=True)
class RemoveAttachment:
    """He takes an attachment off an event (C24), never off an invitation (R-427). It has no
    result."""

    event: str
    """The event's Graph ID."""
    attachment: str
    """The attachment's Graph ID, from the list of the event's attachments."""
    time_zone: str = field(default="", kw_only=True, metadata=FILLED_BY_REQUESTS)
    """His mailbox's IANA zone, filled in by `Requests` from his mailbox settings (M1); a value given
    here is replaced."""
    version: str | None = None
    """The event's `changeKey` as last read; only recorded, never checked, so it may be left out."""


def _forward(_: Submit, request: ForwardEvent, asked_by: Asker) -> Call:
    return forward_event_call(
        request.event,
        request.to,
        request.comment,
        request.time_zone,
        asked_by,
        version=request.version,
    )


def _remove_attachment(
    submit: Submit, request: RemoveAttachment, asked_by: Asker
) -> Call:
    return checked_removal(
        submit,
        request.event,
        request.attachment,
        request.time_zone,
        asked_by,
        version=request.version,
    )


# C26 and C27, an event's reminder


@dataclass(frozen=True)
class SetReminder:
    """He sets an event's reminder, or with `minutes` None turns it off (C26). It has no result."""

    event: str
    """The event's Graph ID."""
    minutes: int | None
    """Minutes before the start, 0 or more; null turns the reminder off."""
    version: str | None = None
    """The event's `changeKey` as last read; only recorded, never checked, so it may be left out."""


@dataclass(frozen=True)
class SnoozeReminder:
    """He snoozes an event's reminder to a time, or by a length from now (C27). It has no
    result."""

    event: str
    """The event's Graph ID."""
    until: datetime | timedelta
    """A time with its offset, or a length."""
    version: str | None = None
    """The event's `changeKey` as last read; only recorded, never checked, so it may be left out."""


@dataclass(frozen=True)
class DismissReminder:
    """He dismisses an event's reminder (C27). It has no result."""

    event: str
    """The event's Graph ID."""
    version: str | None = None
    """The event's `changeKey` as last read; only recorded, never checked, so it may be left out."""


def _set_reminder(_: Submit, request: SetReminder, asked_by: Asker) -> Call:
    return set_reminder_call(request.event, request.minutes, asked_by, version=request.version)


def _snooze(_: Submit, request: SnoozeReminder, asked_by: Asker) -> Call:
    until = snooze_time(request.until)
    return snooze_reminder_call(request.event, until, asked_by, version=request.version)


def _dismiss(_: Submit, request: DismissReminder, asked_by: Asker) -> Call:
    return dismiss_reminder_call(request.event, asked_by, version=request.version)


# C8, C9 and C19, an event or a series created


@dataclass(frozen=True)
class CreateEvent:
    """He creates an event (C8, and C20 with `NewEvent.teams`). Its result is the event made, an
    `ItemVersion`. A meeting an email proposes, or agrees in reply to a proposal, is set up as he
    asks. Where he does not say whom to invite, its `attendees` are the latest such email's sender
    and each address in its To and Cc but his own, never an address written only in its text
    (assistant R-217, R-185). Where the email is a notice that a service has already booked or
    registered him, such as a webinar registration or a reservation it holds, and not a person's
    reply agreeing a time, invite no one."""

    new: NewEvent
    """The event to create; its `start` and `end` are date-times with their offsets."""
    time_zone: str = field(default="", kw_only=True, metadata=FILLED_BY_REQUESTS)
    """His mailbox's IANA zone, filled in by `Requests` from his mailbox settings (M1); a value given
    here is replaced."""


@dataclass(frozen=True)
class CreateEventIn:
    """He creates an event in one of his other calendars (C9). Its result is the event made, an
    `ItemVersion`."""

    calendar: str
    """The calendar's Graph ID."""
    new: NewEvent
    """The event to create; its `start` and `end` are date-times with their offsets."""
    time_zone: str = field(default="", kw_only=True, metadata=FILLED_BY_REQUESTS)
    """His mailbox's IANA zone, filled in by `Requests` from his mailbox settings (M1); a value given
    here is replaced."""
    calendar_version: str | None = None
    """The calendar's `changeKey` as last read; recorded only, never checked; may be left out."""


@dataclass(frozen=True)
class CreateSeries:
    """He creates a repeating event (C19). Its result is the series made, an `ItemVersion`."""

    new: NewEvent
    """The first event of the series; its `start` and `end` are date-times with their offsets."""
    recurrence: Recurrence
    """How it repeats and ends; `first` is the date of `new.start` in `time_zone`."""
    time_zone: str = field(default="", kw_only=True, metadata=FILLED_BY_REQUESTS)
    """His mailbox's IANA zone, filled in by `Requests` from his mailbox settings (M1); a value given
    here is replaced."""


def _create(_: Submit, request: CreateEvent, asked_by: Asker) -> Call:
    return create_event_call(request.new, request.time_zone, asked_by)


def _create_in(_: Submit, request: CreateEventIn, asked_by: Asker) -> Call:
    return create_event_in_call(
        request.calendar,
        request.new,
        request.time_zone,
        asked_by,
        calendar_version=request.calendar_version,
    )


def _create_series(_: Submit, request: CreateSeries, asked_by: Asker) -> Call:
    return create_series_call(request.new, request.recurrence, request.time_zone, asked_by)


def _made(answer: str) -> ItemVersion | None:
    """`event_made`, which reads a made call's answer alone."""
    return event_made(Done(answer, ()))


# C19, a series changed or its occurrences listed; C20, a Teams link; C21, a Teams meeting


@dataclass(frozen=True)
class ChangeSeries:
    """He changes how a series repeats or ends (C19). It has no result."""

    series: str
    """The Graph ID of the series itself, not of one occurrence."""
    recurrence: Recurrence
    """How it is to repeat and end, given whole; it replaces the present pattern."""
    time_zone: str = field(default="", kw_only=True, metadata=FILLED_BY_REQUESTS)
    """His mailbox's IANA zone, filled in by `Requests` from his mailbox settings (M1); a value given
    here is replaced."""
    version: str | None = None
    """The series' `changeKey` as last read; only recorded, never checked, so it may be left out."""


@dataclass(frozen=True)
class ListOccurrences:
    """The occurrences of a series between two times (C19). Its result is an `EventList`. Text
    others wrote comes marked as from others, with text he would not see left out; where that
    cannot be checked, the text is left out and its field says so."""

    calendar: str
    """The Graph ID of the calendar that holds the series."""
    series: str
    """The Graph ID of the series itself."""
    start: datetime
    """Where the range starts, a date-time with its offset."""
    end: datetime
    """Where the range ends, after `start`, a date-time with its offset."""


@dataclass(frozen=True)
class AddTeamsLink:
    """He adds a Teams meeting link to an event he has (C20). It has no result."""

    event: str
    """The event's Graph ID."""
    time_zone: str = field(default="", kw_only=True, metadata=FILLED_BY_REQUESTS)
    """His mailbox's IANA zone, filled in by `Requests` from his mailbox settings (M1); a value given
    here is replaced."""
    version: str | None = None
    """The event's `changeKey` as last read; only recorded, never checked, so it may be left out."""


@dataclass(frozen=True)
class CreateTeamsMeeting:
    """He creates a Teams meeting that is not in his calendar (C21). Its result is a
    `TeamsMeeting`."""

    subject: str
    """The meeting's title."""
    start: datetime
    """When it starts, a date-time with its offset."""
    end: datetime
    """When it ends, after `start`, a date-time with its offset."""


def _change_series(submit: Submit, request: ChangeSeries, asked_by: Asker) -> Call:
    standing = read_standing(submit, request.series, request.time_zone, asked_by)
    return change_series_call(
        request.series,
        request.recurrence,
        request.time_zone,
        standing,
        asked_by,
        version=request.version,
    )


def _occurrences(_: Submit, request: ListOccurrences, asked_by: Asker) -> Call:
    return occurrences_call(
        request.calendar, request.series, request.start, request.end, asked_by
    )


def _add_teams_link(submit: Submit, request: AddTeamsLink, asked_by: Asker) -> Call:
    standing = read_standing(submit, request.event, request.time_zone, asked_by)
    return add_teams_link_call(
        request.event, request.time_zone, standing, asked_by, version=request.version
    )


def _teams_meeting(_: Submit, request: CreateTeamsMeeting, asked_by: Asker) -> Call:
    return teams_meeting_call(request.subject, request.start, request.end, asked_by)


CARRIED_OUT_BY: Mapping[type, OneCall[Any, Any]] = {
    Accept: OneCall(_accept, answer_alone(_no_result)),
    AcceptTentatively: OneCall(_accept_tentatively, answer_alone(_no_result)),
    Decline: OneCall(_decline, answer_alone(_no_result)),
    ProposeTime: OneCall(_propose_time, answer_alone(_no_result), _proposal_not_taken),
    DeleteEvent: OneCall(_delete, answer_alone(_declined_instead)),
    CancelMeeting: OneCall(_cancel, answer_alone(_declined_instead)),
    ChangeEvent: OneCall(_change, answer_alone(_no_result)),
    AddAttendees: OneCall(_add_attendees, answer_alone(_no_result)),
    AddEventCategory: OneCall(_add_event_category, answer_alone(_no_result)),
    ForwardEvent: OneCall(_forward, answer_alone(_no_result)),
    RemoveAttachment: OneCall(_remove_attachment, answer_alone(_no_result)),
    SetReminder: OneCall(_set_reminder, answer_alone(_no_result)),
    SnoozeReminder: OneCall(_snooze, answer_alone(_no_result)),
    DismissReminder: OneCall(_dismiss, answer_alone(_no_result)),
    CreateEvent: OneCall(_create, answer_alone(_made)),
    CreateEventIn: OneCall(_create_in, answer_alone(_made)),
    CreateSeries: OneCall(_create_series, answer_alone(_made)),
    ChangeSeries: OneCall(_change_series, answer_alone(_no_result)),
    ListOccurrences: OneCall(_occurrences, answer_alone(events_shown)),
    AddTeamsLink: OneCall(_add_teams_link, answer_alone(_no_result)),
    CreateTeamsMeeting: OneCall(_teams_meeting, answer_alone(teams_meeting_in)),
}

NOT_A_REQUEST: frozenset[str] = frozenset()
"""The primitives' calls that no kind of request makes. C23's `attach_file_call` has its kind in
`calendars`, with the other entries that need the working folder."""
