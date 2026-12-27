"""Each effect's row of the settings appendix "First defaults" (Stevens project,
`docs/areas/approvals/design/gate.md`; project R-129, R-130)."""

from __future__ import annotations

from stevens_assistant import settings
from stevens_assistant.calls import Effect
from stevens_assistant.settings import Row

_ROWS = {
    Effect.READING: "reading",
    Effect.WRITING_A_DRAFT: "writing-a-draft",
    Effect.SENDING: "sending-a-message",
    Effect.SETTING_REPLIES_OR_FORWARDING: "setting-automatic-replies-or-forwarding",
    Effect.EVENT_WITHOUT_A_MESSAGE: "creating-moving-or-changing-an-event-that-sends-no-message",
    Effect.ADDING_OR_EDITING_A_CONTACT: (
        "adding-a-contact-to-his-outlook-contacts-or-editing-a-contacts-card"
    ),
    Effect.CREATING_OR_RENAMING_A_FOLDER: "creating-or-renaming-a-calendar-or-a-contact-folder",
    Effect.MEETING: "creating-or-changing-a-meeting-or-forwarding-an-event",
    Effect.ANSWERING: "answering-an-invitation",
    Effect.DELETING_AN_EVENT: "deleting-an-event",
    Effect.SHARING_HIS_CALENDAR: "sharing-his-calendar-or-changing-who-has-access-to-it",
    Effect.MARKING_A_MESSAGE: "marking-flagging-or-categorising-a-message",
    Effect.CHANGING_HOW_MAIL_IS_SORTED: "changing-how-his-mail-is-sorted-as-it-arrives",
    Effect.CHANGING_A_MESSAGE: "changing-a-message",
    Effect.DELETING_A_FOLDER_OR_ITEM: (
        "deleting-a-folder-a-category-an-attachment-a-calendar-a-contact-or-a-contact-folder"
    ),
    Effect.MOVING_A_MESSAGE: "moving-a-message-or-folder",
    Effect.MOVING_TO_DELETED_ITEMS_OR_JUNK: "moving-to-deleted-items-or-junk",
}


def row_of(effect: Effect) -> Row | None:
    """The row that covers `effect`, or None where none does."""
    name = _ROWS.get(effect)
    return None if name is None else settings.row(name)


def is_gated(effect: Effect) -> bool:
    """An effect no row covers is gated until a row is added."""
    row = row_of(effect)
    return row is None or row.gated
