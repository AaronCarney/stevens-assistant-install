"""The calendar primitives (Stevens project, `docs/areas/assistant/areas/calendar/design/calendar.md`
and `docs/areas/assistant/areas/calendar/areas/events/design/events.md`): one function per action.

Each has a function that builds its `Call` and, where its answer is read, one that reads it; those
stay in the file that holds them. The primitive joins them around `submit`, which is
`writes.submit` or a chain that ends in it. The package offers the primitives, the readers of what
a write made, and the restart error; the data types are imported from their files, where two share
a name (`calendars.Reminder`, `changing.Reminder`). ARCHITECTURE.md, section 2, places the module.
"""

from __future__ import annotations

from stevens_assistant.calendar.primitives.calendars import (
    event_attachments,
    find_room_lists,
    find_rooms,
    list_calendar_groups,
    list_sharing,
    read_calendar,
    upcoming_reminders,
)
from stevens_assistant.calendar.primitives.changing import (
    add_attendees,
    add_event_category,
    cancel_meeting,
    change_event,
    delete_event,
    dismiss_reminder,
    forward_event,
    set_reminder,
    snooze_reminder,
)
from stevens_assistant.calendar.primitives.creating import (
    add_teams_link,
    change_series,
    create_event,
    create_event_in,
    create_series,
    create_teams_meeting,
    event_made,
    list_occurrences,
    teams_meeting_made,
    transaction_id,
)
from stevens_assistant.calendar.primitives.reads import (
    ChangesExpired,
    event_changes,
    find_meeting_times,
    free_busy,
    list_calendar_events,
    list_events,
    read_event,
    search_events,
    see_range,
)
from stevens_assistant.calendar.primitives.responding import (
    accept,
    accept_tentatively,
    attach_file,
    attachment_made,
    decline,
    proposal_refused,
    propose_time,
    remove_attachment,
)
from stevens_assistant.calendar.primitives.shared import Submit, answer_of
from stevens_assistant.calendar.primitives.sharing import (
    calendar_contents,
    calendar_made,
    change_access,
    create_calendar,
    delete_calendar,
    permission_made,
    remove_access,
    rename_calendar,
    share_calendar,
)

__all__ = [
    "ChangesExpired",
    "Submit",
    "accept",
    "accept_tentatively",
    "add_attendees",
    "add_event_category",
    "add_teams_link",
    "answer_of",
    "attach_file",
    "attachment_made",
    "calendar_contents",
    "calendar_made",
    "cancel_meeting",
    "change_access",
    "change_event",
    "change_series",
    "create_calendar",
    "create_event",
    "create_event_in",
    "create_series",
    "create_teams_meeting",
    "decline",
    "delete_calendar",
    "delete_event",
    "dismiss_reminder",
    "event_attachments",
    "event_changes",
    "event_made",
    "find_meeting_times",
    "find_room_lists",
    "find_rooms",
    "forward_event",
    "free_busy",
    "list_calendar_events",
    "list_calendar_groups",
    "list_events",
    "list_occurrences",
    "list_sharing",
    "permission_made",
    "proposal_refused",
    "propose_time",
    "read_calendar",
    "read_event",
    "remove_access",
    "remove_attachment",
    "rename_calendar",
    "search_events",
    "see_range",
    "set_reminder",
    "share_calendar",
    "snooze_reminder",
    "teams_meeting_made",
    "transaction_id",
    "upcoming_reminders",
]
