"""The mail slice's tools for the reads of his messages, folders, headers, source, attachments,
conversations, mail tips, changes and archive; the save of an attachment into the working folder; a
search, plain or ranked; the marks of read state, categories, flag, reminder, importance and Focused
or Other; a message's move, archive and delete; his category list, inbox rules and Focused Inbox
overrides; and the block of a sender (Stevens project, `docs/design/claude-code-edge.md`, "The
product's tools").

As with the calendar's tools, each tool's fields are named as its kind's fields, so the request is
built from the validated fields. Unlike them, each description and field is written here, because a
model reads it, and the kinds' docstrings are written for code. The record keeps a tool's name, so a
tool that is renamed must keep its old name.
"""

from __future__ import annotations

import functools
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Protocol, cast

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    Field,
    create_model,
    model_validator,
)

from stevens_assistant.edge_mcp.calendar_tools import REFUSES_THE_LINE
from stevens_assistant.mail.requests import (
    AddHisCategory,
    ArchiveMessage,
    BlockSender,
    ChangeInboxRule,
    CreateInboxRule,
    DeleteHisCategory,
    DeleteInboxRule,
    DeleteMessage,
    GetConversation,
    GetFolder,
    GetHeaders,
    GetMailTips,
    GetMessage,
    GetMessageAttachment,
    GetSource,
    ListFocusedOverrides,
    ListFolders,
    ListHisCategories,
    ListInboxRules,
    ListMessageAttachments,
    ListMessages,
    ListSubfolders,
    MailRequest,
    MarkRead,
    MoveInboxRule,
    MoveMessage,
    MoveToFocusedOrOther,
    ReadArchive,
    ReadFolderChanges,
    ReadFolderListChanges,
    RecolourHisCategory,
    SaveMessageAttachment,
    SearchMessages,
    SearchRanked,
    SetCategories,
    SetFlag,
    SetFocusedOverride,
    SetImportance,
    SetReminder,
    TurnInboxRule,
)
from stevens_assistant.settings import NamedValue, load_named_values


@dataclass(frozen=True)
class MailTool[F: BaseModel]:
    name: str
    description: str
    fields: type[F]
    request: Callable[[F], MailRequest]
    """Builds the request from the validated fields."""


_ISO_TIME = re.compile(r"\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}")


def _iso_text_only(given: object) -> object:
    if not isinstance(given, str) or not _ISO_TIME.match(given):
        raise ValueError("a time is given as ISO 8601 text, with its time zone")
    return given


type _Time = Annotated[AwareDatetime, Field(strict=False), BeforeValidator(_iso_text_only)]
"""A time as ISO 8601 text with its zone. A number, which pydantic would read as seconds in UTC, is
refused, as it names no zone, and so is a time without one."""

_NOT_BLANK = r"\S"
"""A value that holds more than spaces, which JSON Schema and pydantic both search for anywhere."""

type _Id = Annotated[str, Field(min_length=1, max_length=512, pattern=_NOT_BLANK)]
"""Graph's IDs of messages run to about 150 characters; this leaves room and bounds the call."""
type _Words = Annotated[str, Field(min_length=1, max_length=500, pattern=_NOT_BLANK)]
type _Address = Annotated[str, Field(min_length=1, max_length=320, pattern=_NOT_BLANK)]
"""320 characters: 64 before the @ and 255 after it, the most an address's parts may hold."""
type _Category = Annotated[str, Field(min_length=1, max_length=255, pattern=_NOT_BLANK)]
"""Outlook takes a category's name of up to 255 characters."""

_FOLDER = (
    _Id,
    Field(
        description=(
            "The folder's well-known name, such as inbox or archive, or a folder's ID. A move"
            " to deleteditems is a delete; one to junkemail is refused."
        )
    ),
)

_MOST_CATEGORIES = 25
"""More categories than this on one message is not a request a model gets right."""

_MESSAGE = (
    _Id,
    Field(description="The message's ID, as a list or a search of his mail gave it."),
)

_ATTACHMENT = (
    _Id,
    Field(description="The attachment's ID, as mail_list_attachments gave it."),
)

_RULE = (
    _Id,
    Field(description="The rule's ID, as a list of his inbox rules gave it."),
)

_RULE_FIELDS_SHAPE = (
    " An object of Graph's messageRule fields, named as Graph names them: displayName, sequence,"
    " isEnabled, conditions, exceptions and actions, the last three each an object of Graph's"
    " messageRulePredicates or messageRuleActions, such as"
    ' {"conditions": {"senderContains": ["lab@"]}, "actions": {"moveToFolder": "<folder ID>"}}.'
    " A condition or exception set to false is refused, because Graph keeps none for it."
)

_RULE_FIELDS_NEW = (
    dict[str, Any],
    Field(description="The new rule's fields. It needs a displayName." + _RULE_FIELDS_SHAPE),
)

_RULE_FIELDS_CHANGED = (
    dict[str, Any],
    Field(description="The fields to change, and only those." + _RULE_FIELDS_SHAPE),
)


AT_ONCE = "confirm-once-above-count"
"""The named value that is many-items R-93's number: a request that would change more items than
this waits for his one confirmation."""


class NamedValues(Protocol):
    """What the tools read of the settings reader, `settings.Current`."""

    def named_value(self, value_id: str) -> NamedValue: ...


class FirstDefaults:
    """The named values as first given, for a caller that has no settings reader to give."""

    def named_value(self, value_id: str) -> NamedValue:
        (value,) = (each for each in load_named_values() if each.id == value_id)
        return value


def at_once(settings: NamedValues) -> int:
    """Many-items R-93's number, as `settings` gives it now."""
    value = settings.named_value(AT_ONCE).value
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{AT_ONCE} holds {value!r}, not a whole number")
    return value


_MOST_TIPPED = 20
"""More recipients than this in one ask for mail tips is not a message he writes; it also bounds
the three calls and the answer, each of which tells of every address. An address given twice, in
any case, counts once, as the primitive sends it once (meta's review of E4.1b item 7, low 5)."""


def _tipped(addresses: list[str]) -> list[str]:
    if len({each.casefold() for each in addresses}) > _MOST_TIPPED:
        raise ValueError(f"mail tips are asked for at most {_MOST_TIPPED} recipients at once")
    return addresses

_A_FOLDER = (
    _Id,
    Field(description="The folder's ID, as a list of his folders gave it."),
)


def _named(fields: BaseModel) -> BaseModel:
    """A search that names nothing would list every message he has."""
    if all(value is None for value in fields.model_dump().values()):
        raise ValueError("nothing to search by is given: give words, an address, a read state or a time")
    return fields


_COLOURS = (
    "Red",
    "Orange",
    "Brown",
    "Yellow",
    "Green",
    "Teal",
    "Olive",
    "Blue",
    "Purple",
    "Cranberry",
    "Steel",
    "Dark steel",
    "Gray",
    "Dark gray",
    "Black",
    "Dark red",
    "Dark orange",
    "Dark brown",
    "Dark yellow",
    "Dark green",
    "Dark teal",
    "Dark olive",
    "Dark blue",
    "Dark purple",
    "Dark cranberry",
)
"""Outlook's names for Graph's colours `preset0` to `preset24`, in order, as the gate's prompts
name them."""

type _Colour = Literal[
    "none", "preset0", "preset1", "preset2", "preset3", "preset4", "preset5", "preset6",
    "preset7", "preset8", "preset9", "preset10", "preset11", "preset12", "preset13", "preset14",
    "preset15", "preset16", "preset17", "preset18", "preset19", "preset20", "preset21",
    "preset22", "preset23", "preset24",
]  # fmt: skip
"""Graph's names for a category's colour, which `mail.primitives.lists.Category` gives."""

_COLOUR = (
    _Colour,
    Field(
        description=(
            "The category's colour, by Graph's name for it: none for no colour, or "
            + ", ".join(f"preset{number} for {words.lower()}" for number, words in enumerate(_COLOURS))
            + "."
        )
    ),
)

_CATEGORY_ID = (
    _Id,
    Field(description="The category's ID, as mail_list_categories gave it."),
)


def _one_place(fields: BaseModel) -> BaseModel:
    """The archive is read at one place: a folder or a message, not both."""
    if getattr(fields, "folder") is not None and getattr(fields, "message") is not None:
        raise ValueError("give a folder's ID or a message's, not both")
    return fields


FROM_OTHERS = (
    " Text others wrote comes marked as from others, with text he would not see left out; where"
    " that cannot be checked, the text is left out and its field says so."
)
"""The sentence that ends the description of each read whose answer gives text others wrote, which
`mail.operations.reading` marks and checks for text he would not see (arrivals R-86, R-114)."""

_TOOLS: tuple[tuple[str, str, type, Mapping[str, Any]], ...] = (
    (
        "mail_get_message",
        (
            "Reads one of his messages: its sender, recipients, categories, flag and text. A message"
            " that was unread stays unread. Where `body_cut_short` is true, the text is only its"
            " start, because the whole would not fit one answer."
            + FROM_OTHERS
        ),
        GetMessage,
        {"message": _MESSAGE},
    ),
    (
        "mail_search_messages",
        (
            "Finds the messages in all his folders that meet everything given: words they hold, a"
            " sender, a recipient, read or unread, and when they arrived. Where cut_short is true,"
            " messages that match may be missing; tell him so, or search more narrowly."
            + FROM_OTHERS
        ),
        SearchMessages,
        {
            "words": (
                _Words | None,
                Field(None, description="Words the message holds, in capitals or not."),
            ),
            "sender": (_Address | None, Field(None, description="The sender's whole address.")),
            "recipient": (
                _Address | None,
                Field(None, description="A recipient's whole address, in To, Cc or Bcc."),
            ),
            "read": (
                bool | None,
                Field(None, description="True for read messages only, false for unread only."),
            ),
            "after": (
                _Time | None,
                Field(None, description="Mail received at or after this time, with its time zone."),
            ),
            "before": (
                _Time | None,
                Field(None, description="Mail received at or before this time, with its time zone."),
            ),
        },
    ),
    (
        "mail_mark_read",
        "Marks one or more of his messages read or unread.",
        MarkRead,
        {
            "messages": (
                list[_Id],
                Field(
                    min_length=1,
                    description=(
                        "The messages' IDs, as a list or a search of his mail gave them. A list"
                        " longer than the number he confirms once above is refused."
                    ),
                ),
            ),
            "read": (bool, Field(description="True to mark them read, false to mark them unread.")),
        },
    ),
    (
        "mail_set_categories",
        (
            "Sets the categories one of his messages holds, in place of those it holds. An empty"
            " list clears them."
        ),
        SetCategories,
        {
            "message": _MESSAGE,
            "categories": (
                list[_Category],
                Field(
                    max_length=_MOST_CATEGORIES,
                    description=(
                        "Every category the message is to hold, by its name. One not on his list"
                        " is added to it."
                    ),
                ),
            ),
        },
    ),
    (
        "mail_set_flag",
        "Flags one of his messages for follow-up, marks its flag complete, or clears it.",
        SetFlag,
        {
            "message": _MESSAGE,
            "status": (
                Literal["flagged", "complete", "cleared"],
                Field(description="flagged to flag it, complete to mark it done, cleared to clear it."),
            ),
            "start": (
                _Time | None,
                Field(None, description="When the follow-up starts, with its time zone."),
            ),
            "due": (
                _Time | None,
                Field(
                    None,
                    description="When the follow-up is due, with its time zone. It needs a start.",
                ),
            ),
        },
    ),
    (
        "mail_move_message",
        (
            "Moves one of his messages to another of his folders, and tells its new ID. A move to"
            " Deleted Items is carried out as a delete, and one to Junk Email is refused."
        ),
        MoveMessage,
        {"message": _MESSAGE, "folder": _FOLDER},
    ),
    (
        "mail_archive_message",
        "Moves one of his messages to his Archive folder, and tells its new ID.",
        ArchiveMessage,
        {"message": _MESSAGE},
    ),
    (
        "mail_delete_message",
        (
            "Deletes one of his messages to Deleted Items, from where he can take it back, and"
            " tells its new ID. A message already in Deleted Items is not deleted, because"
            " nothing is deleted for good."
        ),
        DeleteMessage,
        {"message": _MESSAGE},
    ),
    (
        "mail_list_messages",
        (
            "Lists the messages in all his folders together, the newest first: at most the newest"
            " 100, or fewer where they would not fit one answer. `more` counts the older ones left"
            " out; find those with mail_search_messages and `before`."
            + FROM_OTHERS
        ),
        ListMessages,
        {},
    ),
    (
        "mail_search_ranked",
        (
            "Finds his messages that match words, the three Microsoft Search ranks most relevant"
            " first, then the rest newest first; `ranked_by_relevance` counts those in order of"
            " relevance. Tell him that only the first `ranked_by_relevance` are in order of"
            " relevance, since Microsoft Search ranks no more. Use it only when he asks for"
            " messages ranked by relevance, and"
            " mail_search_messages for every other search. Where `more` is true, messages that"
            " match may be missing; tell him so."
            + FROM_OTHERS
        ),
        SearchRanked,
        {"words": (_Words, Field(description="The words to search for."))},
    ),
    (
        "mail_get_headers",
        "Reads the internet headers of one of his messages, in the order the message holds them."
        + FROM_OTHERS,
        GetHeaders,
        {"message": _MESSAGE},
    ),
    (
        "mail_get_source",
        (
            "Reads the MIME source of one of his messages: its headers, and each of its parts with"
            " where it sits, its content type, file name and size. A plain or HTML text part that"
            " is not an attached file gives its text; no other part gives its content. Where"
            " `cut_short` is true, the later parts, or the later headers and every part, are left"
            " out, because the whole would not fit one answer."
            + FROM_OTHERS
        ),
        GetSource,
        {"message": _MESSAGE},
    ),
    (
        "mail_list_attachments",
        (
            "Lists the attachments of one of his messages, inline pictures and attached messages"
            " included, each with its ID, name, kind (file, item for an attached message or other"
            " Outlook item, or link for a file kept elsewhere), content type, size in bytes and"
            " whether it is inline. No content is given."
            + FROM_OTHERS
        ),
        ListMessageAttachments,
        {"message": _MESSAGE},
    ),
    (
        "mail_get_attachment",
        (
            "Reads the details of one attachment of one of his messages: its name, kind, content"
            " type, size in bytes and whether it is inline. No content is given."
            + FROM_OTHERS
        ),
        GetMessageAttachment,
        {"message": _MESSAGE, "attachment": _ATTACHMENT},
    ),
    (
        "mail_save_attachment",
        (
            "Saves one attachment of one of his messages as a file in the working folder, an"
            " attached message as an .eml file, and gives the file's path there, which the files"
            " tools take. Only documents, pictures and attached items are saved; a document that"
            " can carry macros is saved only once he approves. A link holds no content, so nothing"
            " is saved and its address is given instead."
            + FROM_OTHERS
        ),
        SaveMessageAttachment,
        {"message": _MESSAGE, "attachment": _ATTACHMENT},
    ),
    (
        "mail_list_folders",
        "Lists his mail folders at the top level, each with its ID and its unread and total counts.",
        ListFolders,
        {},
    ),
    (
        "mail_list_subfolders",
        (
            "Lists the folders under one of his mail folders, each with its ID, its counts and the"
            " folders under it as far down as asked."
        ),
        ListSubfolders,
        {
            "folder": _A_FOLDER,
            "depth": (
                int | None,
                Field(
                    None,
                    ge=1,
                    description="How many levels down, at least 1; leave it out for all of them.",
                ),
            ),
        },
    ),
    (
        "mail_get_folder",
        "Reads the name and the unread and total counts of one of his mail folders.",
        GetFolder,
        {
            "folder": (
                _Id,
                Field(
                    description=(
                        "The folder's ID, as a list of his folders gave it, or its well-known"
                        " name, such as inbox or sentitems."
                    )
                ),
            )
        },
    ),
    (
        "mail_get_conversation",
        (
            "Lists every message of one conversation, in whichever of his folders it sits, in the"
            " order sent, as far as they fit one answer. `more` counts the later ones left out."
            + FROM_OTHERS
        ),
        GetConversation,
        {
            "conversation": (
                _Id,
                Field(description="The conversation's ID, as a read of one of its messages gave it."),
            )
        },
    ),
    (
        "mail_get_mail_tips",
        (
            "Tells, for each address, what Outlook would warn of before a message is sent to it:"
            " an automatic reply, a full mailbox, and whether it is outside his organisation."
            + FROM_OTHERS
        ),
        GetMailTips,
        {
            "addresses": (
                Annotated[list[_Address], AfterValidator(_tipped)],
                Field(
                    min_length=1,
                    description="The recipients' whole email addresses, at most 20 different.",
                ),
            )
        },
    ),
    (
        "mail_set_reminder",
        "Sets the reminder of one of his messages to a time.",
        SetReminder,
        {
            "message": _MESSAGE,
            "time": (_Time, Field(description="When the reminder is to show, with its time zone.")),
        },
    ),
    (
        "mail_set_importance",
        "Sets the importance of one of his messages or drafts.",
        SetImportance,
        {
            "message": (
                _Id,
                Field(
                    description=(
                        "The message's or the draft's ID, as a list or a search of his mail gave it."
                    )
                ),
            ),
            "importance": (
                Literal["low", "normal", "high"],
                Field(description="low, normal or high."),
            ),
        },
    ),
    (
        "mail_move_to_focused_or_other",
        (
            "Moves one of his messages to his Focused Inbox or to Other. Only this message is moved:"
            " later mail from its sender still goes where it would have gone."
        ),
        MoveToFocusedOrOther,
        {
            "message": _MESSAGE,
            "to": (
                Literal["focused", "other"],
                Field(description="focused for his Focused Inbox, other for Other."),
            ),
        },
    ),
    (
        "mail_list_categories",
        (
            "Lists the categories on his list, each with its ID, name and colour. Where more is"
            " above 0, that many more categories did not fit in one answer; tell him so."
        ),
        ListHisCategories,
        {},
    ),
    (
        "mail_add_category",
        (
            "Adds a category to his list, in a colour. It tells no ID; list his categories to find"
            " it. A category's name cannot be changed once it is added."
        ),
        AddHisCategory,
        {
            "name": (_Category, Field(description="The category's name.")),
            "colour": _COLOUR,
        },
    ),
    (
        "mail_recolour_category",
        "Changes the colour of a category on his list.",
        RecolourHisCategory,
        {"category": _CATEGORY_ID, "colour": _COLOUR},
    ),
    (
        "mail_delete_category",
        "Deletes a category from his list, once he approves it at a prompt.",
        DeleteHisCategory,
        {"category": _CATEGORY_ID},
    ),
    (
        "mail_list_focused_overrides",
        (
            "Lists each sender whose mail he has put always in Focused or always in Other. Where"
            " `more` is above 0, that many are left out, because they would not fit one answer."
        ),
        ListFocusedOverrides,
        {},
    ),
    (
        "mail_set_focused_override",
        (
            "Puts one sender's later mail always in his Focused Inbox or always in Other, or takes"
            " his override for that sender off. He approves the change first."
        ),
        SetFocusedOverride,
        {
            "sender": (_Address, Field(description="The sender's one whole address.")),
            "classify_as": (
                Literal["focused", "other"] | None,
                Field(
                    description=(
                        "focused or other, where the sender's mail is to go; null takes his"
                        " override for the sender off."
                    )
                ),
            ),
        },
    ),
    (
        "mail_block_sender",
        (
            "Blocks one address, or every address at one domain: Outlook then moves their mail that"
            " arrives from then on to Junk Email, and mail already in the mailbox stays where it is."
            " He approves the change first."
        ),
        BlockSender,
        {
            "sender": (
                _Address,
                Field(
                    description=(
                        "One whole address, such as name@example.com, or one domain, as"
                        " example.com or @example.com."
                    )
                ),
            )
        },
    ),
    (
        "mail_list_inbox_rules",
        (
            "Lists his inbox rules in the order they run, each with its ID and its whole Graph"
            " messageRule in `fields`. Where `more` is above 0, that many later rules are left"
            " out, because they would not fit one answer."
        ),
        ListInboxRules,
        {},
    ),
    (
        "mail_create_inbox_rule",
        (
            "Makes a new inbox rule from Graph's messageRule fields. He approves the change first;"
            " a rule that would delete mail for good is refused."
        ),
        CreateInboxRule,
        {"fields": _RULE_FIELDS_NEW},
    ),
    (
        "mail_change_inbox_rule",
        (
            "Changes fields of one of his inbox rules, as Graph's messageRule names them. Each"
            " field given replaces the rule's own. He approves the change first; a rule that"
            " would delete mail for good is refused."
        ),
        ChangeInboxRule,
        {"rule": _RULE, "fields": _RULE_FIELDS_CHANGED},
    ),
    (
        "mail_turn_inbox_rule",
        "Turns one of his inbox rules on or off. He approves the change first.",
        TurnInboxRule,
        {
            "rule": _RULE,
            "on": (bool, Field(description="True to turn the rule on, false to turn it off.")),
        },
    ),
    (
        "mail_move_inbox_rule",
        (
            "Moves one of his inbox rules to another place in the order the rules run. He"
            " approves the change first."
        ),
        MoveInboxRule,
        {
            "rule": _RULE,
            "sequence": (
                int,
                Field(
                    description=(
                        "The rule's new place in the order, as the `sequence` a list of his rules"
                        " gives; 1 runs first."
                    )
                ),
            ),
        },
    ),
    (
        "mail_delete_inbox_rule",
        "Deletes one of his inbox rules. He approves the change first.",
        DeleteInboxRule,
        {"rule": _RULE},
    ),
    (
        "mail_read_folder_changes",
        (
            "Tells what changed among the messages of one of his folders since this was last"
            " asked for it: messages that arrived or changed, and those that left it, which have"
            " only their ID and removed true. Where full is true, it was never asked before or"
            " the last time is too long ago, so every message in the folder is given. Where"
            " cut_short is true, only the first changes are given and `more` counts those left"
            " out; tell him so. Where full is also true, those left out are messages already in"
            " the folder, which this tool does not give again and mail_list_folder lists only"
            " as far as its newest 100; where full is false, the next call gives them again."
            + FROM_OTHERS
        ),
        ReadFolderChanges,
        {
            "folder": (
                _Id,
                Field(description="The folder's well-known name, such as inbox, or a folder's ID."),
            )
        },
    ),
    (
        "mail_read_folder_list_changes",
        (
            "Tells which of his mail folders were added, renamed or moved since this was last asked"
            " for, and which were removed, which have only their ID and removed true. Where full"
            " is true, every folder is given. Where cut_short is true, only the first changes are"
            " given and `more` counts those left out; tell him so. Then, where full is true, find"
            " his other folders with mail_list_folders and mail_list_subfolders, because the next"
            " call gives only what changes from now; where full is false, the next call gives"
            " them again."
        ),
        ReadFolderListChanges,
        {},
    ),
    (
        "mail_read_archive",
        (
            "Reads his archive mailbox: with no ID, the folders at its top; with a folder's ID, its"
            " folders and its messages, the newest first; with a message's ID, that message with"
            " its text. more_folders and more_messages count those left out because they would"
            " not fit one answer; where text_cut_short is true, the text is only its start. It"
            " fails until an administrator approves the permission it needs; tell him so."
            + FROM_OTHERS
        ),
        ReadArchive,
        {
            "folder": (
                _Id | None,
                Field(None, description="A folder's ID, as a read of his archive gave it."),
            ),
            "message": (
                _Id | None,
                Field(
                    None,
                    description=(
                        "A message's ID, as a read of his archive gave it; not with a folder."
                    ),
                ),
            ),
        },
    ),
)


_READ_ONLY = frozenset(
    {
        "mail_get_message",
        "mail_search_messages",
        "mail_list_messages",
        "mail_search_ranked",
        "mail_get_headers",
        "mail_get_source",
        "mail_list_attachments",
        "mail_get_attachment",
        "mail_save_attachment",
        "mail_list_folders",
        "mail_list_subfolders",
        "mail_get_folder",
        "mail_get_conversation",
        "mail_get_mail_tips",
        "mail_list_categories",
        "mail_list_focused_overrides",
        "mail_list_inbox_rules",
        "mail_read_folder_changes",
        "mail_read_folder_list_changes",
        "mail_read_archive",
    }
)
_ONE_MESSAGE = frozenset(
    {
        "mail_set_categories",
        "mail_set_flag",
        "mail_move_message",
        "mail_archive_message",
        "mail_delete_message",
        "mail_set_reminder",
        "mail_set_importance",
        "mail_move_to_focused_or_other",
        "mail_add_category",
        "mail_recolour_category",
        "mail_delete_category",
        "mail_set_focused_override",
        "mail_create_inbox_rule",
        "mail_change_inbox_rule",
        "mail_turn_inbox_rule",
        "mail_move_inbox_rule",
        "mail_delete_inbox_rule",
        "mail_block_sender",
    }
)
_MANY_MESSAGES = frozenset({"mail_mark_read"})

if sorted(name for name, *_ in _TOOLS) != sorted(_READ_ONLY | _ONE_MESSAGE | _MANY_MESSAGES):
    # So that a tool added here is noticed at the start, and never offered uncounted.
    raise RuntimeError("each mail tool is to be sorted into those that read and those that change")


def _rule(fields: BaseModel) -> str:
    return f"rule:{getattr(fields, 'rule')}"


def _new_rule(fields: BaseModel) -> str:
    """A rule to be made has no ID yet, so it is named by the whole of what makes it, as the
    calendar names an event to be made by its request (meta's review of E4.1b item 7, low 3): the
    same create again under the same words is answered as already done by `writes`, and makes no
    second rule, while Graph makes a second rule of the same name from any other create. Its fields
    are a free object, so they are named with their keys sorted, and the same fields given in
    another order name one item (meta's note of 2026-12-22 22:23, 3). The calendar's and contacts'
    creates are typed requests with no free object, so their `repr` needs no such care."""
    return f"new:rule:{json.dumps(getattr(fields, 'fields'), sort_keys=True)}"


def _blocked_sender(fields: BaseModel) -> str:
    """A domain given with its `@` or in another letter case is the one entry of his list. This
    repeats `gate.prompts.blocked_entry_key`, which the tools modules may not import
    (`test_the_tools_modules_never_name_the_gate`)."""
    return f"sender:{getattr(fields, 'sender').removeprefix('@').casefold()}"


_ACCOUNT_ITEMS: Mapping[str, Callable[[BaseModel], str]] = {
    "mail_add_category": lambda fields: f"new:category:{getattr(fields, 'name')}",
    "mail_recolour_category": lambda fields: f"category:{getattr(fields, 'category')}",
    "mail_delete_category": lambda fields: f"category:{getattr(fields, 'category')}",
    "mail_set_focused_override": lambda fields: f"override:{getattr(fields, 'sender')}",
    "mail_create_inbox_rule": _new_rule,
    "mail_change_inbox_rule": _rule,
    "mail_turn_inbox_rule": _rule,
    "mail_move_inbox_rule": _rule,
    "mail_delete_inbox_rule": _rule,
    "mail_block_sender": _blocked_sender,
}
"""The item of his that each change to his account's lists changes, one item as a message is, so
that its tool is among `_ONE_MESSAGE`: a category of his list, an inbox rule and a Focused Inbox
override are items of his account, which R-93 counts, as the calendar slice counts a calendar's
sharing. So is a blocked sender, named `sender:` and the address or domain. A category is named
`category:` and its ID, a rule `rule:` and its ID, an override `override:` and its sender. A
category to be added has no ID yet, so it is named by its name, and
the same add again counts once, because his list holds one category of a name (Stevens
`docs/reference/microsoft/action-facts.json`, A65, which leaves Graph's refusal unchecked); a rule
to be created is named by all its fields, because Graph makes a second rule of the same name."""


def items_changed(name: str, fields: BaseModel) -> frozenset[str]:
    """The messages a call of the tool `name` changes, each named `message:` and its ID, which
    `Tools` counts against many-items R-93's number across one request's or run's calls, with the
    calendar tools' items (meta's ruling of 2026-12-22, and its review of that day, item 1); none
    for a tool that only reads. A category his list lacks, which `mail_set_categories` adds to it,
    is not counted: it is changed only as a step of carrying out the request (R-93). A change to
    his category list, his inbox rules, his Focused Inbox overrides or his blocked senders names
    what it changes instead (`_ACCOUNT_ITEMS`)."""
    if name in _ACCOUNT_ITEMS:
        return frozenset({_ACCOUNT_ITEMS[name](fields)})
    if name in _MANY_MESSAGES:
        messages = cast("list[str]", getattr(fields, "messages"))
    elif name in _ONE_MESSAGE:
        messages = [cast(str, getattr(fields, "message"))]
    else:
        messages = []
    return frozenset(f"message:{each}" for each in messages)


def mail_tools[F: BaseModel](base: type[F]) -> tuple[MailTool[F], ...]:
    """A tool for each of these kinds of request of the mail slice, made once for each `base`. Each
    model of fields is made from `base`, whose configuration says what is refused. Many-items R-93
    is checked by `Tools`, which counts across calls (`items_changed`)."""
    return cast("tuple[MailTool[F], ...]", _made_from(base))


@functools.cache
def _made_from(base: type[BaseModel]) -> tuple[MailTool[BaseModel], ...]:
    return tuple(
        MailTool(
            name,
            description + ("" if name in _READ_ONLY else REFUSES_THE_LINE),
            model,
            _builder(kind),
        )
        for name, description, kind, definitions in _TOOLS
        for model in (_model(base, kind, definitions),)
    )


def _model[F: BaseModel](base: type[F], kind: type, definitions: Mapping[str, Any]) -> type[F]:
    validators: dict[str, Any] = {}
    if kind is SearchMessages:
        validators["_named"] = model_validator(mode="after")(_named)
    if kind is ReadArchive:
        validators["_one_place"] = model_validator(mode="after")(_one_place)
    return create_model(
        kind.__name__, __base__=base, __validators__=validators, **dict(definitions)
    )


def _builder(kind: type) -> Callable[[BaseModel], MailRequest]:
    """A list a model gave is the kind's tuple."""

    def request(given: BaseModel) -> MailRequest:
        values: dict[str, object] = {}
        for name in type(given).model_fields:
            value: object = getattr(given, name)
            values[name] = tuple(cast("list[object]", value)) if isinstance(value, list) else value
        return kind(**values)

    return request
