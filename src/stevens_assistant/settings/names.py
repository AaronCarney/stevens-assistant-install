"""The written names he reads for the kinds of work and the levels, and the words of the rows'
happenings addressed to him (Stevens project, `docs/areas/settings/design/sentences.md`; dashboard
R-104, R-232; settings R-99).

Each kind's name is the settings spec's appendix "First defaults" naming of its row, before the
row's detail, with "his" as "your"; a key with no name here reads as its words, hyphens as spaces.
"""

from __future__ import annotations

from types import MappingProxyType

from stevens_assistant.settings.records import Level

LEVEL_NAMES = MappingProxyType(
    {Level.DONE: "automatic", Level.ASKS: "ask first", Level.NOT_DONE: "not done"}
)
"""Each level's one name, wherever code shows it (dashboard R-232; settings R-99, as the owner
approved them on 2026-12-24)."""

KIND_NAMES = MappingProxyType(
    {
        "reading": (
            "Reading your mail, calendar, contacts, To Do lists or mailbox settings, with nothing"
            " changed"
        ),
        "marking-flagging-or-categorising-a-message": "Marking, flagging or categorising a message",
        "moving-a-message-or-folder": (
            "Moving, copying or archiving a message, or making or changing a folder"
        ),
        "writing-a-draft": "Writing or changing a draft",
        "importing-items": "Importing items into your mailbox",
        "sending-a-message": "Sending a message",
        "moving-to-deleted-items-or-junk": (
            "Moving a message, draft or folder into Deleted Items or Junk Email"
        ),
        "deleting-a-message-for-good": "Deleting a message for good",
        "deleting-a-folder-a-category-an-attachment-a-calendar-a-contact-or-a-contact-folder": (
            "Deleting a folder, a category, an attachment, a calendar, a contact or a contact folder"
        ),
        "creating-or-changing-a-meeting-or-forwarding-an-event": (
            "Creating or changing a meeting, or forwarding an event"
        ),
        "answering-an-invitation": "Answering an invitation",
        "sharing-his-calendar-or-changing-who-has-access-to-it": (
            "Sharing your calendar or changing who has access to it"
        ),
        "setting-automatic-replies-or-forwarding": (
            "Setting your automatic replies or the forwarding of your mail"
        ),
        "creating-a-task": "Creating a task in your To Do lists",
        "creating-or-renaming-a-calendar-or-a-contact-folder": (
            "Creating or renaming a calendar or a contact folder"
        ),
        "changing-a-message": "Changing a message that is not a draft",
        "changing-how-his-mail-is-sorted-as-it-arrives": (
            "Changing how your mail is sorted as it arrives"
        ),
        "creating-moving-or-changing-an-event-that-sends-no-message": (
            "Creating, moving or changing an event that sends no message"
        ),
        "deleting-an-event": "Deleting an event",
        "categorising-an-event-by-a-part": "Putting a category on an event by a part you set",
        "moving-marketing-out-of-the-inbox": (
            "Moving marketing, cold pitches and automatic notifications out of your inbox as they"
            " arrive"
        ),
        "marking-new-mail-by-need": "Marking new mail by whether it needs something from you",
        "preparing-suggestions-unasked": (
            "Preparing suggestions for new mail that needs your reply, before you ask"
        ),
        "recording-a-person": "Recording a person, or a detail on one, in the record of your account",
        "tagging-a-person": 'Putting on a person a kind of tag you have asked for, such as "personal"',
        "adding-a-contact-to-his-outlook-contacts-or-editing-a-contacts-card": (
            "Adding a contact to your Outlook contacts, or editing a contact's card"
        ),
        "offering-a-contact": "Offering, from your mail, a contact to add or a contact's new details",
        "synopsis": "The synopsis",
        "report-of-a-settings-work": "The report of a setting's work for a day",
    }
)
"""Each kind of work's written name, by its row's key in `first_defaults.toml`."""

HAPPENING_WORDS = MappingProxyType(
    {
        "a new message is marked as needing his reply": (
            "a new message is marked as needing your reply"
        ),
        "someone contacts him": "someone contacts you",
        "his mail shows a contact to add or new details": (
            "your mail shows a contact to add or new details"
        ),
    }
)
"""The happenings `first_defaults.toml` words of him, as the sentences say them to him; the data
keeps its words, which other code reads."""


def level_name(level: Level) -> str:
    return LEVEL_NAMES[level]


def kind_name(setting_id: str) -> str:
    name = KIND_NAMES.get(setting_id)
    if name is None:
        words = setting_id.replace("-", " ")
        name = f"{words[:1].upper()}{words[1:]}"
    return name
