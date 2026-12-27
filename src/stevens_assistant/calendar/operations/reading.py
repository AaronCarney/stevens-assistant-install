"""What a model reads of the calendar's reads: the text others wrote marked as from others, with the
text he would not see left out (arrivals R-86, R-114), by the same step `read_arrival` uses for a
message. The calendar's read requests give their results through these, so that no read tool gives a
session text of others unmarked or hidden text (Stevens project, E9.2 lane i, the task on the
request tools).

A text that cannot be checked is left out and its field holds `UNCHECKED`, as `summarise_mail`
leaves out a message `read_arrival` cannot check: a body given as text and not HTML, a body whose
HTML the check cannot read, and Microsoft Search's summary, which it makes from the body as text.
An empty text stays empty, since it holds nothing to mark."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

from stevens_assistant.arrivals import (
    HiddenTextUnchecked,
    mark_from_others,
    visible_html_text,
    visible_text,
)
from stevens_assistant.calendar.primitives.calendars import (
    Calendar,
    CalendarGroup,
    CalendarPermission,
    EventAttachment,
    Reminder,
    Sharing,
)
from stevens_assistant.calendar.primitives.reads import (
    Attendee,
    Event,
    EventDetail,
    EventList,
    FoundEvent,
    MeetingTimes,
    event_in,
)
from stevens_assistant.writes.from_others import UNCHECKED as UNCHECKED


def marked(field: str, text: str) -> str:
    """`text` marked as from others under `field`, its invisible characters left out; "" as it is."""
    return mark_from_others([(field, text)]) if text else text


def _marked_or_none(field: str, text: str | None) -> str | None:
    return None if text is None else marked(field, text)


def _address(address: str | None) -> str | None:
    """An address with the character pass the mark applies and no mark, since other tools take
    addresses as they are given: a quoted local part can carry text he does not see (meta's
    review of the R-114 branch, medium 4)."""
    return None if address is None else visible_text(address)


def _body(html: str) -> str:
    """The text of an HTML body he would see, marked; `UNCHECKED` where it cannot be checked."""
    if not html:
        return html
    try:
        return marked("body", visible_html_text(html))
    except HiddenTextUnchecked:
        return UNCHECKED


def shown_event(event: Event) -> Event:
    """The event with its subject, place and organiser's name marked, and the organiser's address
    given the character pass (`_address`)."""
    return replace(
        event,
        subject=marked("subject", event.subject),
        place=marked("location", event.place),
        organizer=_address(event.organizer),
        organizer_name=_marked_or_none("organizer-name", event.organizer_name),
    )


def shown_events(listed: EventList) -> EventList:
    return replace(listed, events=tuple(shown_event(event) for event in listed.events))


def shown_range(events: tuple[Event, ...]) -> tuple[Event, ...]:
    return tuple(shown_event(event) for event in events)


def _attendee(attendee: Attendee) -> Attendee:
    """The name marked; the address given the character pass (`_address`)."""
    return replace(attendee, name=marked("name", attendee.name), address=visible_text(attendee.address))


def read_event_shown(answer: str) -> EventDetail:
    """`event_in`'s event, its texts marked and its body as the text he would see. The body is
    checked only where mgraphctl gave it as HTML; any other form is left out."""
    detail = event_in(answer)
    body = _body(detail.body) if _is_html(answer) else (UNCHECKED if detail.body else "")
    return replace(
        detail,
        event=shown_event(detail.event),
        body=body,
        attendees=tuple(_attendee(attendee) for attendee in detail.attendees),
    )


def _is_html(answer: str) -> bool:
    """Whether the event's body is given as HTML. `event_in` has read the answer already."""
    event: Any = json.loads(answer)
    match event:
        case {"body": {"contentType": str(kind)}}:
            return kind.lower() == "html"
        case _:
            return False


def shown_found(found: tuple[FoundEvent, ...]) -> tuple[FoundEvent, ...]:
    """Each event found with its subject marked and its summary, made from the body as text, left
    out."""
    return tuple(
        replace(
            each,
            subject=marked("subject", each.subject),
            summary=UNCHECKED if each.summary else "",
        )
        for each in found
    )


def shown_attachments(attachments: tuple[EventAttachment, ...]) -> tuple[EventAttachment, ...]:
    """Each attachment's name, content type and a link's address, marked: whoever attached it
    wrote all three."""
    return tuple(
        replace(
            each,
            name=marked("name", each.name),
            content_type=_marked_or_none("content-type", each.content_type),
            link=_marked_or_none("link", each.link),
        )
        for each in attachments
    )


def shown_calendar(calendar: Calendar) -> Calendar:
    """The calendar's name and its owner's name marked, since a shared calendar's name is the
    sharer's text (meta's review of the R-114 branch, low 5), and the owner's address given the
    character pass (`_address`)."""
    return replace(
        calendar,
        name=marked("name", calendar.name),
        owner=_address(calendar.owner),
        owner_name=_marked_or_none("owner-name", calendar.owner_name),
    )


def shown_groups(groups: tuple[CalendarGroup, ...]) -> tuple[CalendarGroup, ...]:
    """His groups, whose names are his own, with each calendar's owner's name marked."""
    return tuple(
        replace(group, calendars=tuple(shown_calendar(each) for each in group.calendars))
        for group in groups
    )


def shown_sharing(sharing: Sharing) -> Sharing:
    """Each share with the name of whom it is with marked."""
    return replace(sharing, permissions=tuple(_permission(each) for each in sharing.permissions))


def _permission(permission: CalendarPermission) -> CalendarPermission:
    return replace(
        permission,
        name=_marked_or_none("name", permission.name),
        address=_address(permission.address),
    )


def shown_reminders(reminders: tuple[Reminder, ...]) -> tuple[Reminder, ...]:
    """Each reminder with its event's subject and place marked."""
    return tuple(
        replace(
            each,
            subject=marked("subject", each.subject),
            location=_marked_or_none("location", each.location),
        )
        for each in reminders
    )


def shown_meeting_times(times: MeetingTimes) -> MeetingTimes:
    """The times found with each attendee's address given the character pass."""
    return replace(
        times,
        suggestions=tuple(
            replace(
                each,
                attendees=tuple(
                    replace(one, address=visible_text(one.address)) for one in each.attendees
                ),
            )
            for each in times.suggestions
        ),
    )
