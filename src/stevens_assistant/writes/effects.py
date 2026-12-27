"""The effect table: what each command of the three routes does, found from the command alone (Stevens
project, `docs/design/writes.md`, "Pieces"; project R-129).

A command whose name does not say what it does is keyed by its arguments too. The commands no phase
has reached are listed by name in `unreached.toml`: like a command the table lacks they are unknown,
and so gated (project R-130), but the test that every command is in the table passes them.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Callable, Sequence
from functools import cache
from pathlib import Path, PurePath
from typing import cast
from importlib.resources import files

from stevens_assistant.calls import Call, Command, Effect, EventKind, Route
from stevens_assistant.calls.rules import (
    ChangeKind,
    Rule,
    RulesNotRead,
    by_lower_case,
    forwards_outside,
    listed_rule_deletes_for_good,
    reaching_more,
    read_rules,
    sends_permanent_delete,
)
from stevens_assistant.gate.prompts import (
    ZONE as ZONE,
)  # Re-exported: the primitives' check.
from stevens_assistant.gate.prompts import GRAPH_ID as _ID
from stevens_assistant.gate.prompts import (
    ALONE_TYPES,
    blocked_senders_added,
    event_with_files,
    keys_by_case,
    reads_the_named_event,
    removed_attachment,
    without_his_zone,
)
from stevens_assistant.gate.prompts import (
    is_graph_id as is_graph_id,
)  # Re-exported: the primitives' check.
from stevens_assistant.workfolder import Refused, WorkFolder
from stevens_assistant.writes.sent import CREATES_A_FORWARD, CREATES_A_MESSAGE, CREATES_A_REPLY

_CALENDAR = re.compile(rf"id:{_ID}")
"""A calendar's ID with the `id:` that makes mgraphctl take it as one: a bare value under 40
characters mgraphctl looks up as a calendar's name, which the prompt would show as if an ID."""

_SENDS_A_DRAFT = re.compile(rf"/me/messages/({_ID})/send")

_SAVES_AN_EVENTS_FILE = re.compile(rf"/me/events/{_ID}/attachments/{_ID}/\$value")
"""C22's save, with `--raw --output`; a read only into the working folder (`_saved_into`)."""
_SAVES_A_MESSAGES_FILE = re.compile(rf"/me/messages/{_ID}/attachments/{_ID}/\$value")
"""Mail 10's save, taken exactly as C22's is (mail decisions of 2026-12-22, part 4)."""

_AN_ATTACHMENT = re.compile(rf"/me/messages/{_ID}/attachments/{_ID}")
_ATTACHMENT_DETAILS = "$select=name,contentType,size,isInline"
"""The query of Mail 9's read of one attachment's details, as `get_attachment_call` builds it."""
_ITEM_EXPANDED = "$expand=microsoft.graph.itemattachment/item"
"""The query of Mail 10's read of an attached item's kind, as `item_kind_call` builds it."""

_UTC = r"[0-9T:Z.+-]+"
"""A time in a Graph path's function arguments: no quote, so it cannot close its argument."""

_TEAMS_MEETING_KEYS = frozenset({"subject", "startDateTime", "endDateTime"})
"""The keys of a Teams meeting's body that C21 sends; a meeting with participants may tell them."""

_GRAPH = r"(https://graph\.microsoft\.com/v1\.0)?"
"""The start Graph puts on a link it returns, such as a next page or a delta mark."""
_LINK_QUERY = r"(\?[^#\s]*)?"
_V1 = r"https://graph\.microsoft\.com/v1\.0"
"""The start of a link Graph returns, where the row takes only such a link."""

_PSETID_COMMON = r"\{00062008-0000-0000-C000-000000000046\}"
_REMINDER_PROPERTY = re.compile(
    rf"Boolean {_PSETID_COMMON} Id 0x8503|SystemTime {_PSETID_COMMON} Id 0x85(02|60)"
)
"""PidLidReminderSet, PidLidReminderTime and PidLidReminderSignalTime (`action-facts.A9`)."""

type _Body = dict[str, object] | None
"""The JSON object an `api` call sends with `--body`; None where it sends none."""


def _no_body(body: _Body) -> bool:
    return body is None


def _only(*keys: str) -> Callable[[_Body], bool]:
    return lambda body: body is not None and body.keys() == set(keys)


def _sets_a_reminder(body: _Body) -> bool:
    """Mail 13: the reminder's extended properties and nothing else."""
    if body is None or body.keys() != {"singleValueExtendedProperties"}:
        return False
    properties = body["singleValueExtendedProperties"]
    if not isinstance(properties, list) or not properties:
        return False
    return all(_a_reminder_property(entry) for entry in cast(list[object], properties))


def _a_reminder_property(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    entry = cast(dict[str, object], entry)
    identity = entry.get("id")
    return (
        entry.keys() == {"id", "value"}
        and isinstance(identity, str)
        and _REMINDER_PROPERTY.fullmatch(identity) is not None
    )


def _searches_messages(body: _Body) -> bool:
    """Mail 4: one search, of messages and nothing else."""
    if body is None or body.keys() != {"requests"}:
        return False
    match body["requests"]:
        case [{"entityTypes": ["message"]}]:
            return True
        case _:
            return False


_MESSAGE_KEYS = frozenset(
    {
        "subject",
        "body",
        "toRecipients",
        "ccRecipients",
        "bccRecipients",
        "importance",
        "replyTo",
        "isReadReceiptRequested",
        "isDeliveryReceiptRequested",
        "singleValueExtendedProperties",
    }
)
"""The keys a draft created from JSON may hold (writing design, Pieces). None sets `from` or
`sender`, because no send sets them (assistant CH-5), and none makes the item anything but a draft.
None sets `internetMessageHeaders`, because no prompt shows a header and no product create adds one
but the mark, which `writes` adds after the effect is found (fault 2 of meta's review of E4.3)."""

_PROPERTIES_A_DRAFT_MAY_SET = re.compile(r"Integer 0x3FDF|SystemTime 0x3FEF")
"""R-203's header (PR_AUTO_RESPONSE_SUPPRESS, `docs/design/writes.md`, Pieces) and the time of a
send later (PR_DEFERRED_SEND_TIME, Mail 50, `action-facts.A10`)."""


def _a_message_to_create(body: _Body) -> bool:
    """Mail 42, 43 and 50: a new message's draft, `POST /me/messages`."""
    if body is None or not body.keys() <= _MESSAGE_KEYS:
        return False
    properties: object = body.get("singleValueExtendedProperties", [])
    if not isinstance(properties, list):
        return False
    return all(_a_property_a_draft_may_set(entry) for entry in cast(list[object], properties))


def _a_property_a_draft_may_set(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    held = cast(dict[str, object], entry)
    return (
        held.keys() == {"id", "value"}
        and _PROPERTIES_A_DRAFT_MAY_SET.fullmatch(str(held["id"])) is not None
    )


def _a_reply_to_create(body: _Body) -> bool:
    """Mail 44 and 45: a reply's or a reply to all's draft, its message inside `message` and a
    comment beside it."""
    return _a_create_beside(body, {"message", "comment"})


def _a_forward_to_create(body: _Body) -> bool:
    """Mail 46: a forward's draft, which also takes its recipients beside `message`; a reply
    takes them only inside it."""
    return _a_create_beside(body, {"message", "toRecipients", "comment"})


def _a_create_beside(body: _Body, keys: set[str]) -> bool:
    if body is None or not body.keys() <= keys:
        return False
    message = body.get("message", {})
    return isinstance(message, dict) and _a_message_to_create(message)  # pyright: ignore[reportUnknownArgumentType]


_CATEGORIES = "/me/outlook/masterCategories"

_API: tuple[tuple[str, re.Pattern[str], Callable[[_Body], bool], Effect], ...] = (
    ("GET", re.compile(rf"/me/messages/{_ID}{_LINK_QUERY}"), _no_body, Effect.READING),
    ("POST", _SENDS_A_DRAFT, _no_body, Effect.SENDING),
    # A send's draft, created from JSON so that it carries the product's mark (`writes.sent`).
    ("POST", CREATES_A_MESSAGE, _a_message_to_create, Effect.WRITING_A_DRAFT),
    ("POST", CREATES_A_REPLY, _a_reply_to_create, Effect.WRITING_A_DRAFT),
    ("POST", CREATES_A_FORWARD, _a_forward_to_create, Effect.WRITING_A_DRAFT),
    # Mail 4: a search, which Graph takes as a POST and which changes nothing.
    ("POST", re.compile(r"/search/query"), _searches_messages, Effect.READING),
    # The translation of a message's ID into its immutable form, which filing in bulk makes to tell
    # one message selected by two forms of its ID (Stevens probe T106); Graph takes it as a POST,
    # and it changes nothing.
    (
        "POST",
        re.compile(r"/me/translateExchangeIds"),
        _only("inputIds", "sourceIdType", "targetIdType"),
        Effect.READING,
    ),
    # The mail reads (E4.1): Mail 27, 57, 59 and 60, with the next pages and marks Graph returns.
    ("GET", re.compile(rf"/me/mailFolders/{_ID}"), _no_body, Effect.READING),
    # Mail 1 and 2 with their headers, page by page: the first request's bare path, and Graph's
    # full link to a next page, with its query, in either form Graph writes a folder in.
    (
        "GET",
        re.compile(rf"/me/messages|{_V1}/me/messages\?[^#\s]+"),
        _no_body,
        Effect.READING,
    ),
    (
        "GET",
        re.compile(
            # The bare path is also `unknown_send.sent_items_read`'s read of Sent Items and
            # `sent.drafts_read`'s of Drafts (E4.3).
            rf"/me/mailFolders/{_ID}/messages"
            rf"|{_V1}/me/(?i:mailFolders)(/{_ID}|\('{_ID}'\))/messages\?[^#\s]+"
        ),
        _no_body,
        Effect.READING,
    ),
    (
        "GET",
        re.compile(rf"{_GRAPH}/me/mailFolders/delta{_LINK_QUERY}"),
        _no_body,
        Effect.READING,
    ),
    # Microsoft's examples write the folder of a link Graph returns as `mailFolders/{id}` and as
    # `mailfolders('{id}')`, and `mailFolders` in either case.
    (
        "GET",
        re.compile(
            rf"{_GRAPH}/me/(?i:mailFolders)(/{_ID}|\('{_ID}'\))/messages/delta{_LINK_QUERY}"
        ),
        _no_body,
        Effect.READING,
    ),
    # A mail folder at the top of his mailbox, by its name alone: the install's newsletter folder,
    # made by the core through the gate (meta, 2026-12-24 about 22:08; project R-122).
    ("POST", re.compile(r"/me/mailFolders"), _only("displayName"), Effect.MOVING_A_MESSAGE),
    # His category list (Mail 15).
    (
        "POST",
        re.compile(_CATEGORIES),
        _only("displayName", "color"),
        Effect.MARKING_A_MESSAGE,
    ),
    (
        "PATCH",
        re.compile(rf"{_CATEGORIES}/{_ID}"),
        _only("color"),
        Effect.MARKING_A_MESSAGE,
    ),
    (
        "DELETE",
        re.compile(rf"{_CATEGORIES}/{_ID}"),
        _no_body,
        Effect.DELETING_A_FOLDER_OR_ITEM,
    ),
    # A message's reminder (Mail 13); any other change to a message is unknown.
    (
        "PATCH",
        re.compile(rf"/me/messages/{_ID}"),
        _sets_a_reminder,
        Effect.MARKING_A_MESSAGE,
    ),
    # The calendar's reads (E5.1).
    ("GET", re.compile(rf"/me/calendars/{_ID}"), _no_body, Effect.READING),
    ("GET", re.compile(rf"/me/calendarGroups(/{_ID}/calendars)?"), _no_body, Effect.READING),
    (
        "GET",
        re.compile(rf"/me/reminderView\(startDateTime='{_UTC}',endDateTime='{_UTC}'\)"),
        _no_body,
        Effect.READING,
    ),
    ("GET", re.compile(rf"/me/events/{_ID}/attachments(/{_ID})?"), _no_body, Effect.READING),
    ("GET", re.compile(r"/places/microsoft\.graph\.room(list)?"), _no_body, Effect.READING),
    (
        "GET",
        re.compile(rf"/places/{_ID}/microsoft\.graph\.roomList/rooms"),
        _no_body,
        Effect.READING,
    ),
    (
        "GET",
        re.compile(rf"{_GRAPH}/me/calendarView/delta\?[^#\s]+"),
        _no_body,
        Effect.READING,
    ),
    # The take-in's read of a range of his main calendar by immutable ID, by its first request or
    # a next link Graph gave (records R-66).
    ("GET", re.compile(rf"{_GRAPH}/me/calendarView{_LINK_QUERY}"), _no_body, Effect.READING),
    # The listing of one calendar's events by immutable ID, by its first request or a next link
    # (records R-66).
    (
        "GET",
        re.compile(rf"{_GRAPH}/me/calendars/{_ID}/events{_LINK_QUERY}"),
        _no_body,
        Effect.READING,
    ),
    # The contacts reads (E5.2): a folder, his main one by its well-known name, and the changes of a
    # folder's contacts or of the folder list, by the first request or a link Graph gave, in either
    # form Graph writes a key in.
    (
        "GET",
        re.compile(
            rf"(https://graph\.microsoft\.com/v1\.0)?/me/contactFolders(/{_ID}|\('{_ID}'\))"
            rf"(/contacts/delta)?(\?[^#\s]+)?",
            re.IGNORECASE,
        ),
        _no_body,
        Effect.READING,
    ),
    # The account reads (E5.2): O2, and O1's and O4's whole lists.
    ("GET", re.compile(r"/me|/users|/me/people"), _no_body, Effect.READING),
    # The renewal of mgraphctl's sign-in, in the one form `Writes.renew` builds (sign-ins design,
    # Order of steps, 3; writes-decisions/2026-12-23.md).
    ("GET", re.compile(r"/me\?\$select=id"), _no_body, Effect.READING),
)


_ON_BETA: tuple[tuple[str, re.Pattern[str], Callable[[_Body], bool], Effect], ...] = (
    # Mail 57: his archive mailbox, which Graph gives only on its beta interface.
    ("GET", re.compile(r"/me/settings/exchange"), _no_body, Effect.READING),
    ("GET", re.compile(r"/users[/(][^\s#]*"), _no_body, Effect.READING),
)
"""The calls known with `--beta`, besides Mail 10's read of a link, which `_reads_an_attachment`
knows in its whole form; any other call with it is unknown."""


class _JsonObject:
    """In `_HARMLESS`, an option whose value must be a JSON object's text: never `@FILE`, which
    mgraphctl would read from his PC."""


_LINE = re.compile(r"[^\r\n]*")
_ANY = re.compile(r".*", re.DOTALL)
_ADDRESS = re.compile(r"[^\s,@-][^\s,@]*@[^\s,@]+")
"""One address as one argument: no leading dash, so mgraphctl cannot read it as an option."""

_HARMLESS: dict[str, dict[str, re.Pattern[str] | type[_JsonObject] | None]] = {
    "api": {
        "--dry-run": None,
        "--json": None,
        "--header": re.compile(r"Prefer:[^\r\n]*"),
        "--query": _LINE,
        "--body": _JsonObject,
    },
    "mail drafts create": {
        "--to": _ANY,
        "--cc": _ANY,
        "--bcc": _ANY,
        "--subject": _ANY,
        "--body-file": re.compile("-"),
        "--html": None,
        "--importance": _ANY,
        "--json": None,
    },
    "mail list": {"--folder": _ANY, "--limit": _ANY, "--all": None, "--json": None},
    "mail read": {"--headers": None, "--json": None},
    "mail mark": {
        "--read": None,
        "--unread": None,
        "--category": _ANY,
        "--clear-categories": None,
        "--importance": re.compile("low|normal|high"),
        "--json": None,
    },
    "mail folders": {"--depth": re.compile(r"[1-9][0-9]*"), "--json": None},
    # The filing reads (E4.4). The moves go by `api`, whose one form `_move_destination` reads.
    "mail attachments": {"--json": None},
    "mail categories": {"--json": None},
    "calendar list": {
        "--start": _ANY,
        "--end": _ANY,
        "--calendar": _CALENDAR,
        "--select": re.compile(r"[A-Za-z]+(,[A-Za-z]+)*"),
        "--all": None,
        "--json": None,
    },
    # `--html` gives the body as HTML, for the read tool's hidden-text check (arrivals R-114).
    "calendar get": {"--html": None, "--json": None},
    "search": {"--type": re.compile("event"), "--all": None, "--json": None},
    # mgraphctl takes one address per --users or --attendees and the option repeated for each;
    # it refuses a second value after one (mgraphctl 0.6.0).
    "calendar availability": {
        "--users": _ADDRESS,
        "--start": _ANY,
        "--end": _ANY,
        "--json": None,
    },
    "calendar find-times": {
        "--attendees": _ADDRESS,
        "--duration": re.compile(r"[1-9][0-9]*m"),
        "--start": _ANY,
        "--end": _ANY,
        "--json": None,
    },
    # The calendar's writes (E5.1b step 6.1), each option its primitive sends.
    "calendar create": {
        "--subject": _ANY,
        "--start": _ANY,
        "--end": _ANY,
        "--attendees": _ADDRESS,
        "--optional": _ADDRESS,
        "--body": _ANY,
        "--location": _ANY,
        "--teams": None,
        "--reminder": re.compile(r"[0-9]+"),
        "--category": _ANY,
        "--calendar": _CALENDAR,
        "--transaction-id": re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}"),
        "--json": None,
    },
    "calendar update": {
        "--attendees": _ADDRESS,
        "--optional": _ADDRESS,
        "--teams": None,
        "--json": None,
    },
    "calendar respond": {
        "--comment": _ANY,
        "--no-send": None,
        "--propose-start": _ANY,
        "--propose-end": _ANY,
        "--json": None,
    },
    "calendar delete": {"--json": None},
    # The contacts' and the account's (E5.2), each option its primitive sends.
    "people contact": {"--json": None},
    "people users": {"--all": None, "--json": None},
    "people search": {"--all": None, "--json": None},
    "mailbox settings": {"--json": None},
    "mailbox oof get": {"--json": None},
    "mailbox oof set": {
        "--message": _ANY,
        "--external": re.compile("all|contacts|none"),
        "--external-message": _ANY,
        "--start": _ANY,
        "--end": _ANY,
        "--clear": None,
        "--json": None,
    },
}
"""For each mgraphctl command with an effect, the options that change neither the effect nor reach a
file on his PC, with the values each may take; None is an option that takes no value. Any other
option, the form `--option=value` included, makes the effect unknown. `api`'s body is read by
`_API`, since what it changes depends on its keys."""

_PAGES = {**_HARMLESS["api"], "--all": None}
"""`api`'s options for a GET: `--all` follows every page. mgraphctl pages with GET whatever the
method is, so with another method the call would not do what its row says. A delta read takes none
of it, since mgraphctl drops the next and delta links as it pages (`_of_changes`)."""

_MESSAGES_BY_IMMUTABLE_ID = (
    "/me/mailFolders/sentitems/messages",
    "/me/mailFolders/drafts/messages",
)
"""The paths of `unknown_send.sent_items_read` and `sent.drafts_read`, which read a folder's
messages with `Prefer: IdType="ImmutableId"` so that a send's draft and its copy are named by one
ID. Each answers messages, not the folders whose IDs a move by a folder's ID compares, so the bar on
`Prefer:` in a mail folder's read leaves them be (the merge of main into E4.3)."""

_IMMUTABLE_IDS = re.compile(re.escape('Prefer: IdType="ImmutableId"'))
"""The one `Prefer:` a mail folder's read may send."""

_FORWARDING = {"ForwardingSmtpAddress", "DeliverToMailboxAndForward"}


def _of_api(command: Command) -> Effect:
    """By the method and the path, mgraphctl's first two arguments, and the body's keys."""
    method, path, *options = (*command.arguments, "", "")[: max(2, len(command.arguments))]
    if (method, path) == ("POST", "/me/onlineMeetings"):
        return _of_teams_meeting(options)
    # Mail 19, 21 and 22, and the delete of a draft, in their one form (records R-66, R-161).
    if _move_destination(command) is not None:
        return _of_move(command)
    # C24, by the prompt's own test of it, which takes none of the options below: its row turns on
    # the event's people before the call (E5.1b step 6.2).
    if removed_attachment(command) is not None:
        return Effect.CHANGING_AN_EVENT
    # C24's read before it, in its whole form: no other read of an event by `api` is a row.
    if event_with_files(command) is not None:
        return Effect.READING
    # The take-in's read of one event by immutable ID, in its whole form (records R-66).
    if _take_in_event_read(command):
        return Effect.READING
    # Mail 9's and Mail 10's reads of one attachment, in their whole forms.
    if _reads_an_attachment(command):
        return Effect.READING
    rows = _API
    if "--beta" in options:
        options.remove("--beta")
        rows = _ON_BETA
    pages = method == "GET" and not _of_changes(path)
    allowed = _PAGES if pages else _HARMLESS["api"]
    if "/mailfolders" in path.casefold() and path not in _MESSAGES_BY_IMMUTABLE_ID:
        # No primitive sends `Prefer:` on a read of a mail folder itself, and a read with it may
        # answer an ID in another form than the moves' reads compare (review j, fault 2). The
        # reads of a send's messages by immutable ID are no folder's read
        # (`_MESSAGES_BY_IMMUTABLE_ID`). The take-in's delta reads of the folder list and of a
        # folder's messages send `Prefer: IdType="ImmutableId"` and no other `Prefer:` (records
        # R-66); none of them is a read the moves compare, which `_of_move_after_read` matches
        # whole.
        if _of_changes(path):
            allowed = {**allowed, "--header": _IMMUTABLE_IDS}
        else:
            allowed = {option: values for option, values in allowed.items() if option != "--header"}
    harmless, body = _read_options(allowed, options)
    if not harmless:
        return Effect.UNKNOWN
    for its_method, its_path, its_body, effect in rows:
        if method == its_method and its_path.fullmatch(path) and its_body(body):
            return effect
    return Effect.UNKNOWN


_TAKE_IN_EVENT_PREFER = re.compile(
    rf'Prefer: outlook\.timezone="{ZONE.pattern}", outlook\.body-content-type="text", '
    r'IdType="ImmutableId"'
)


def _take_in_event_read(command: Command) -> bool:
    """Whether `command` is `calendar.primitives.reads.event_by_immutable_id_call` exactly."""
    match command.arguments:
        case ("GET", str(path), "--header", str(header), "--json"):
            return bool(
                re.fullmatch(rf"/me/events/{_ID}", path) and _TAKE_IN_EVENT_PREFER.fullmatch(header)
            )
        case _:
            return False


def _of_changes(path: str) -> bool:
    """Whether `path` is a delta read's, by the first request or a link Graph gave."""
    return path.partition("?")[0].lower().endswith("/delta")


def _by_ids(effect: Effect) -> Callable[[Command], Effect]:
    """For `mail read` and `mail mark`, which take the messages' IDs before their options. An ID
    that starts with `-` is unknown, since mgraphctl would read it as an option."""

    def of(command: Command) -> Effect:
        arguments = command.arguments
        ids = 0
        while ids < len(arguments) and not arguments[ids].startswith("-"):
            if not is_graph_id(arguments[ids]):
                return Effect.UNKNOWN
            ids += 1
        if ids == 0 or (command.name == "mail read" and ids > 1):
            return Effect.UNKNOWN
        return effect if _harmless(command.name, arguments[ids:]) else Effect.UNKNOWN

    return of


def _reads_an_attachment(command: Command) -> bool:
    """Whether `command` is Mail 9's read of an attachment's details or one of Mail 10's reads of a
    whole attachment, with its item expanded or not, exactly as `get_attachment_call`,
    `item_kind_call` and `attachment_link_call` build them. Any other option is refused, since
    `--raw --output` would save the content to a file on his PC."""
    match command.arguments:
        case ("GET", str(path), "--query", query, "--json") if query in (
            _ATTACHMENT_DETAILS,
            _ITEM_EXPANDED,
        ):
            pass
        case ("GET", str(path), "--beta", "--json"):
            pass
        case _:
            return False
    return _AN_ATTACHMENT.fullmatch(path) is not None


def _of_teams_meeting(options: Sequence[str]) -> Effect:
    """C21, by its one `--body`: a JSON object of the keys C21 sends, never `@file`, which reads a
    file on his PC."""
    read = _read({**_HARMLESS["api"], "--body": _ANY}, options)
    if read is None or len(read.get("--body", ())) != 1:
        return Effect.UNKNOWN
    body = _json(read["--body"][0] or "")
    if not isinstance(body, dict) or not body.keys() <= _TEAMS_MEETING_KEYS:
        return Effect.UNKNOWN
    return Effect.EVENT_WITHOUT_A_MESSAGE


def _json(text: str) -> object:
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None
def _by_options(effect: Effect) -> Callable[[Command], Effect]:
    """For a command whose name says what it does, unless an option changes that."""
    return lambda command: effect if _harmless(command.name, command.arguments) else Effect.UNKNOWN


WELL_KNOWN_FOLDERS = frozenset(
    {
        "inbox",
        "drafts",
        "sentitems",
        "deleteditems",
        "junkemail",
        "archive",
        "outbox",
        "clutter",
        "conversationhistory",
        "msgfolderroot",
    }
)
"""The folders mgraphctl takes by their well-known names, in lower case, which it matches in any case
(mgraphctl 0.6.0, `resolve.WELL_KNOWN_FOLDERS`)."""

_FOLDER_ID_LENGTH = 40


def is_folder_id(text: str) -> bool:
    """Whether mgraphctl takes `text` as a folder's ID as it stands: a Graph ID of 40 characters or
    more with no leading dash. A shorter value that is not a well-known name mgraphctl looks up as a
    folder's display name (`mgraphctl.G19`)."""
    return is_graph_id(text) and not text.startswith("-") and len(text) >= _FOLDER_ID_LENGTH


_INTO_DELETED_OR_JUNK = frozenset({"deleteditems", "junkemail"})

_FILED_INTO = frozenset({"archive", "inbox", "drafts", "sentitems"})
"""The well-known names a move into is moving a message (filing R-421; Mail 19 and 21): his own
folders other than Deleted Items and Junk Email. Drafts is one: a received message moved there
keeps `isDraft` false, so it cannot be sent from there. Not the Outbox, since a message moved there may be
sent, and for the same reason `_of_move_after_read` bars the Outbox's ID and every folder under it; not
msgfolderroot, clutter or conversationhistory, which no filing action needs; and not the
Recoverable Items folders, which are near a delete for good and which mgraphctl would look up as a
display name in any case."""


_MOVES_ONE_MESSAGE = re.compile(rf"/me/messages/({_ID})/move")

MOVE_HEADER = 'Prefer: IdType="ImmutableId"'
"""The one header a move sends, so that Graph's answer names the moved message by its immutable
ID, the form the take-in reads it in (records R-66)."""


def move_command(message: str, folder: str) -> Command:
    """The move of the message with the ID `message` to the folder `folder`, by its ID or Graph's
    well-known name, in the one form `moved` reads: mgraphctl's `api`, because its `mail move`
    cannot send the header (mgraphctl 0.6.0; records R-66). The caller checks both values."""
    body = json.dumps({"destinationId": folder})
    return Command(
        Route.MGRAPHCTL,
        "api",
        ("POST", f"/me/messages/{message}/move", "--body", body, "--header", MOVE_HEADER, "--json"),
    )


def moved(command: Command) -> tuple[str, str] | None:
    """The message's ID and the `destinationId` of a move of one message by `api`, in the one form
    `move_command` builds: `POST /me/messages/{id}/move`, a `--body` holding `destinationId` alone
    as one string, `--header` exactly `MOVE_HEADER`, and `--json`, in that order. None for any
    other form, a copy included, since a copy is not a move (lane-a's conditions, note of
    2026-12-23 05:45)."""
    if (command.route, command.name) != (Route.MGRAPHCTL, "api"):
        return None
    match command.arguments:
        case ("POST", str(path), "--body", str(text), "--header", header, "--json") if (
            header == MOVE_HEADER
        ):
            pass
        case _:
            return None
    found = _MOVES_ONE_MESSAGE.fullmatch(path)
    if found is None or found.group(1).startswith("-"):
        return None
    body = _json_object(text)
    if body is None or set(body) != {"destinationId"}:
        return None
    folder = body["destinationId"]
    return (found.group(1), folder) if isinstance(folder, str) else None


def _move_destination(command: Command) -> str | None:
    """The destination of a move in `move_command`'s form; None for any other command."""
    found = moved(command)
    return None if found is None else found[1]


def _of_move(command: Command) -> Effect:
    """Mail 19, 21 and 22 by their destination. A move by a folder's ID is taken as into Deleted
    Items or Junk Email, since each has an ID of its own and so has every folder under either, until
    `effect_after_read` finds otherwise. A well-known name outside `_FILED_INTO` and the two folders',
    and any other value, a display name included, is unknown."""
    folder = _move_destination(command)
    if folder is None:
        return Effect.UNKNOWN
    if folder.lower() in _FILED_INTO:
        return Effect.MOVING_A_MESSAGE
    if folder.lower() in _INTO_DELETED_OR_JUNK or is_folder_id(folder):
        return Effect.MOVING_TO_DELETED_ITEMS_OR_JUNK
    return Effect.UNKNOWN


def _after_a_word(
    word: Callable[[str], bool], effect: Effect
) -> Callable[[Command], Effect]:
    """For a command that takes one positional word first, then options, as the primitives send it;
    a word that begins with a dash is an option to mgraphctl, so it is never the word."""

    def reader(command: Command) -> Effect:
        first, *options = (*command.arguments, "")[: max(1, len(command.arguments))]
        if (
            first.startswith("-")
            or not word(first)
            or not _harmless(command.name, options)
        ):
            return Effect.UNKNOWN
        return effect

    return reader


def _a_query(text: str) -> bool:
    return bool(text.strip())


def _harmless(name: str, options: Sequence[str]) -> bool:
    harmless, body = _read_options(_HARMLESS[name], options)
    return harmless and body is None


def _read_options(
    allowed: dict[str, re.Pattern[str] | type[_JsonObject] | None], options: Sequence[str]
) -> tuple[bool, _Body]:
    """Whether every option is one of `allowed` and harmless, and the body the options send, read
    once."""
    body: _Body = None
    left = iter(options)
    for option in left:
        if option not in allowed:
            return False, None
        values = allowed[option]
        if values is None:
            continue
        value = next(left, None)  # The next argument, whatever it is, as mgraphctl reads it.
        if value is None:
            return False, None
        if isinstance(values, re.Pattern):
            if not values.fullmatch(value):
                return False, None
            continue
        found = _json_object(value)
        if found is None or body is not None:
            return False, None
        body = found
    return True, body


def _json_object(text: str) -> dict[str, object] | None:
    """The object `text` holds, read as mgraphctl reads it; None where it holds no object."""
    if not text.startswith("{"):
        return None
    try:
        found: object = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return cast(dict[str, object], found) if isinstance(found, dict) else None


_FORWARDING_ACTIONS = frozenset(
    name.casefold()
    for name in ("forwardTo", "forwardAsAttachmentTo", "redirectTo", "permanentDelete")
)
"""The actions of a mail rule that forward, redirect or delete for good, casefolded, since Graph
reads softeria's body keys in any case (Stevens project, `docs/reference/programs/softeria.json`,
F79)."""


_RECEIPTS = {"isReadReceiptRequested", "isDeliveryReceiptRequested"}
_WORDS_AND_RECIPIENTS = {"subject", "body", "toRecipients", "ccRecipients", "bccRecipients"}


def _of_message_update(command: Command) -> Effect:
    """softeria's `update-mail-message` sends any body: Mail 14's flag and Mail 53's move between
    Focused and Other are marking; Mail 17's receipts, and a change of words or recipients (Mail
    36's or Mail 62's), change what a message waiting to go later carries, so each is gated until
    `effect_after_read` has read the message; every other body is unknown."""
    inputs = command.inputs()
    body = inputs.get("body")
    message = inputs.get("messageId")
    if inputs.keys() != {"messageId", "body"} or not isinstance(body, dict):
        return Effect.UNKNOWN
    if not isinstance(message, str) or not is_graph_id(message):
        return Effect.UNKNOWN
    fields = cast(dict[str, object], body)
    keys = fields.keys()
    if keys in ({"flag"}, {"inferenceClassification"}):
        return Effect.MARKING_A_MESSAGE
    if _receipts_only(fields) or (keys and keys <= _WORDS_AND_RECIPIENTS):
        return Effect.CHANGING_A_MESSAGE
    return Effect.UNKNOWN


def _receipts_only(fields: dict[str, object]) -> bool:
    keys = fields.keys()
    return bool(keys) and keys <= _RECEIPTS and all(isinstance(fields[key], bool) for key in keys)


def _of_reply_or_forward_draft(command: Command) -> Effect:
    """Mail 47: softeria's `create-reply-draft`, `create-reply-all-draft` and
    `create-forward-draft` save a new draft and send nothing, with the comment the primitive gives
    and, for a forward, its recipients; any other form is unknown."""
    inputs = command.inputs()
    body = inputs.get("body")
    message = inputs.get("messageId")
    if inputs.keys() != {"messageId", "body"} or not isinstance(body, dict):
        return Effect.UNKNOWN
    if not isinstance(message, str) or not is_graph_id(message):
        return Effect.UNKNOWN
    fields = cast(dict[str, object], body)
    allowed = {"Comment", "ToRecipients"} if command.name == "create-forward-draft" else {"Comment"}
    if not isinstance(fields.get("Comment"), str) or not fields.keys() <= allowed:
        return Effect.UNKNOWN
    if "ToRecipients" in fields and not isinstance(fields["ToRecipients"], list):
        return Effect.UNKNOWN
    return Effect.WRITING_A_DRAFT


def _of_rule_change(command: Command) -> Effect:
    """A rule change's effect from the command alone, before its reads are made: deleting for good
    where its body sends `permanentDelete` (`calls.rules.sends_permanent_delete`), which the gate
    refuses, since 0.1.0 deletes nothing for good (choice B); one whose body forwards or redirects
    is unknown, and so gated, until `effect_after_read` finds its effect from his rules as they will
    be (`_of_rule_change_read`; deciding R-181). Keys are read in any case through
    `calls.rules.by_lower_case` (`softeria.F79`); inputs that do not parse, a body that is no
    object, an `actions` that is neither an object nor null, and two keys that differ only in case
    are unknown."""
    if sends_permanent_delete(command):
        return Effect.DELETING_FOR_GOOD
    try:
        body = command.inputs().get("body")
        if not isinstance(body, dict):
            return Effect.UNKNOWN
        actions: object = by_lower_case(cast(dict[str, object], body)).get("actions")
        if actions is None:
            return Effect.CHANGING_HOW_MAIL_IS_SORTED
        if not isinstance(actions, dict) or _FORWARDING_KEYS & by_lower_case(
            cast(dict[str, object], actions)
        ).keys():
            return Effect.UNKNOWN
    except (ValueError, AttributeError, RecursionError, RulesNotRead):
        return Effect.UNKNOWN
    return Effect.CHANGING_HOW_MAIL_IS_SORTED


_FORWARDING_KEYS = frozenset(action.lower() for action in _FORWARDING_ACTIONS)
"""`_FORWARDING_ACTIONS` in lower case, as `by_lower_case` gives a body's keys."""


def _read(
    allowed: dict[str, re.Pattern[str] | type[_JsonObject] | None], options: Sequence[str]
) -> dict[str, list[str | None]] | None:
    """Each option given, with its values in order (None for one that takes none); None where an
    option is not allowed or a value not of its form. An option whose value is a JSON body is not
    read here: `_read_options` reads it."""
    read: dict[str, list[str | None]] = {}
    left = iter(options)
    for option in left:
        if option not in allowed:
            return None
        values = allowed[option]
        value = None
        if values is not None:
            value = next(left, None)  # The next argument, whatever it is, as mgraphctl reads it.
            if value is None or not isinstance(values, re.Pattern) or not values.fullmatch(value):
                return None
        read.setdefault(option, []).append(value)
    return read

def _words(
    command: Command, *checks: Callable[[str], bool]
) -> dict[str, list[str | None]] | None:
    """The options after one leading positional word for each of `checks`, as the primitives send
    them; a word that begins with a dash is an option to mgraphctl, so it is never a word."""
    words = command.arguments[: len(checks)]
    if len(words) < len(checks):
        return None
    for word, check in zip(words, checks, strict=True):
        if word.startswith("-") or not check(word):
            return None
    return _read(_HARMLESS[command.name], command.arguments[len(checks) :])


_PEOPLE = ("--attendees", "--optional")


def _of_calendar_create(command: Command) -> Effect:
    """C8 and C9: a meeting where anyone is on it; there is no read before a creation, so the
    command alone gives the row."""
    read = _read(_HARMLESS[command.name], command.arguments)
    if read is None:
        return Effect.UNKNOWN
    if any(option in read for option in _PEOPLE):
        return Effect.MEETING
    return Effect.EVENT_WITHOUT_A_MESSAGE


def _of_calendar_update(command: Command) -> Effect:
    """C13's whole list of people is a meeting; C20's `--teams` alone turns on the people before."""
    read = _words(command, is_graph_id)
    if read is None:
        return Effect.UNKNOWN
    if any(option in read for option in _PEOPLE):
        return Effect.MEETING
    return Effect.CHANGING_AN_EVENT


_ANSWERS = frozenset({"accept", "tentative", "decline"})


def _of_calendar_respond(command: Command) -> Effect:
    """C15 to C18: an accept or tentative accept with no answer sent, no comment and no proposal
    sends nothing; any other answer is answering an invitation."""
    read = _words(command, is_graph_id, _ANSWERS.__contains__)
    if read is None:
        return Effect.UNKNOWN
    quiet = (
        command.arguments[1] != "decline"
        and "--no-send" in read
        and read.keys() <= {"--no-send", "--json"}
    )
    return Effect.EVENT_WITHOUT_A_MESSAGE if quiet else Effect.ANSWERING


def _inputs(command: Command, keys: set[str]) -> dict[str, object] | None:
    """softeria's inputs where they are exactly `keys`, each ID one part of a Graph path."""
    try:
        inputs = command.inputs()
    except (ValueError, AttributeError, RecursionError):
        return None
    if inputs.keys() != keys:
        return None
    for key in keys & {"eventId", "calendarId", "contactId", "contactFolderId"}:
        value = inputs[key]
        if not isinstance(value, str) or not is_graph_id(value):
            return None
    return inputs


def _body(command: Command, keys: set[str]) -> dict[str, object] | None:
    inputs = _inputs(command, keys)
    body = None if inputs is None else inputs["body"]
    if not isinstance(body, dict) or not body:
        return None
    return cast("dict[str, object]", body)


_HIS_OWN = frozenset({"isReminderOn", "reminderMinutesBeforeStart", "categories"})
"""The fields of an event that send no update when changed alone (`action-facts.A32`)."""

_CREATED = frozenset(
    {
        "subject",
        "start",
        "end",
        "attendees",
        "body",
        "location",
        "isOnlineMeeting",
        "onlineMeetingProvider",
        "isReminderOn",
        "reminderMinutesBeforeStart",
        "categories",
        "recurrence",
        "transactionId",
    }
)
"""The body keys C19's creation sends (the calendar's `creating._event_body`)."""


def _of_update_event(command: Command) -> Effect:
    """C10, C19 and C26: only the reminder or categories sends nothing; anyone on the new list of
    people is a meeting; any other change turns on the people before."""
    body = _body(command, {"eventId", "body"})
    known = None if body is None else keys_by_case(body)
    if body is None or known is None:
        return Effect.UNKNOWN
    if known.keys() <= {key.casefold() for key in _HIS_OWN}:
        return Effect.EVENT_WITHOUT_A_MESSAGE
    if "attendees" in known and body[known["attendees"]]:
        return Effect.MEETING
    return Effect.CHANGING_AN_EVENT


def _of_create_event(command: Command) -> Effect:
    body = _body(command, {"body"})
    if body is None or not body.keys() <= _CREATED:
        return Effect.UNKNOWN
    return Effect.MEETING if body.get("attendees") else Effect.EVENT_WITHOUT_A_MESSAGE


def _of_snooze(command: Command) -> Effect:
    body = _body(command, {"eventId", "body"})
    if body is None or body.keys() != {"NewReminderTime"}:
        return Effect.UNKNOWN
    return Effect.EVENT_WITHOUT_A_MESSAGE


def _of_dismiss(command: Command) -> Effect:
    if _inputs(command, {"eventId"}) is None:
        return Effect.UNKNOWN
    return Effect.EVENT_WITHOUT_A_MESSAGE


def _naming(keys: set[str]) -> Callable[[Command], Effect]:
    """C30's creation or renaming of a calendar, its body its name alone."""

    def reader(command: Command) -> Effect:
        body = _body(command, keys)
        if body is None or body.keys() != {"name"} or not isinstance(body["name"], str):
            return Effect.UNKNOWN
        return Effect.CREATING_OR_RENAMING_A_FOLDER

    return reader


def _of_contact(keys: set[str]) -> Callable[[Command], Effect]:
    """K4 and K5: a contact's details, which tell no one, so any detail softeria's schema takes."""
    return lambda command: (
        Effect.UNKNOWN
        if _body(command, keys) is None
        else Effect.ADDING_OR_EDITING_A_CONTACT
    )


def _naming_a_contact_folder(keys: set[str]) -> Callable[[Command], Effect]:
    """K9's creation or K10's renaming of a contact folder, its body its name alone."""

    def reader(command: Command) -> Effect:
        body = _body(command, keys)
        if body is None or body.keys() != {"displayName"}:
            return Effect.UNKNOWN
        if not isinstance(body["displayName"], str):
            return Effect.UNKNOWN
        return Effect.CREATING_OR_RENAMING_A_FOLDER

    return reader


def _of_set_mailbox(command: Command) -> Effect:
    """By its parameters, because the cmdlet changes many settings and one call can change several."""
    changed = command.inputs().keys() - {"Identity"}
    if changed and changed <= _FORWARDING:
        return Effect.SETTING_REPLIES_OR_FORWARDING
    return Effect.UNKNOWN


def _of_set_junk_settings(command: Command) -> Effect:
    """Mail 55 adds addresses or domains to his blocked list, `@{Add=...}`, and nothing else (the
    sorting design, Pieces), by the gate's own test, so the prompt shows what is gated; a
    replacement of the whole list, a removal or another setting is no phase's yet."""
    if blocked_senders_added(command) is None:
        return Effect.UNKNOWN
    return Effect.CHANGING_HOW_MAIL_IS_SORTED


_EFFECTS: dict[tuple[Route, str], Effect | Callable[[Command], Effect]] = {
    (Route.MGRAPHCTL, "api"): _of_api,
    (Route.MGRAPHCTL, "mail drafts create"): _by_options(Effect.WRITING_A_DRAFT),
    (Route.MGRAPHCTL, "mail list"): _by_options(Effect.READING),
    (Route.MGRAPHCTL, "mail read"): _by_ids(Effect.READING),
    (Route.MGRAPHCTL, "mail mark"): _by_ids(Effect.MARKING_A_MESSAGE),
    (Route.MGRAPHCTL, "mail folders"): _by_options(Effect.READING),
    (Route.MGRAPHCTL, "mail attachments"): _after_a_word(is_graph_id, Effect.READING),
    (Route.MGRAPHCTL, "mail categories"): _by_options(Effect.READING),
    (Route.MGRAPHCTL, "calendar list"): _by_options(Effect.READING),
    (Route.MGRAPHCTL, "calendar get"): _after_a_word(is_graph_id, Effect.READING),
    (Route.MGRAPHCTL, "search"): _after_a_word(_a_query, Effect.READING),
    (Route.MGRAPHCTL, "calendar availability"): _by_options(Effect.READING),
    (Route.MGRAPHCTL, "calendar find-times"): _by_options(Effect.READING),
    (Route.MGRAPHCTL, "calendar create"): _of_calendar_create,
    (Route.MGRAPHCTL, "calendar update"): _of_calendar_update,
    (Route.MGRAPHCTL, "calendar respond"): _of_calendar_respond,
    (Route.MGRAPHCTL, "calendar delete"): _after_a_word(is_graph_id, Effect.DELETING_AN_EVENT),
    (Route.MGRAPHCTL, "people contact"): _after_a_word(is_graph_id, Effect.READING),
    (Route.MGRAPHCTL, "people users"): _after_a_word(_a_query, Effect.READING),
    (Route.MGRAPHCTL, "people search"): _after_a_word(_a_query, Effect.READING),
    (Route.MGRAPHCTL, "mailbox settings"): _by_options(Effect.READING),
    (Route.MGRAPHCTL, "mailbox oof get"): _by_options(Effect.READING),
    (Route.MGRAPHCTL, "mailbox oof set"): _by_options(Effect.SETTING_REPLIES_OR_FORWARDING),
    # softeria makes each of these a GET whatever its inputs are.
    (Route.SOFTERIA, "list-mail-folder-messages"): Effect.READING,
    (Route.SOFTERIA, "list-mail-messages"): Effect.READING,
    (Route.SOFTERIA, "list-mail-folder-messages-delta"): Effect.READING,
    (Route.SOFTERIA, "get-mail-message"): Effect.READING,
    (Route.SOFTERIA, "get-mail-message-mime"): Effect.READING,
    (Route.SOFTERIA, "get-mail-tips"): Effect.READING,
    (Route.SOFTERIA, "list-focused-inbox-overrides"): Effect.READING,
    (Route.SOFTERIA, "list-mail-rules"): Effect.READING,
    (Route.SOFTERIA, "update-mail-message"): _of_message_update,
    (Route.SOFTERIA, "create-reply-draft"): _of_reply_or_forward_draft,
    (Route.SOFTERIA, "create-reply-all-draft"): _of_reply_or_forward_draft,
    (Route.SOFTERIA, "create-forward-draft"): _of_reply_or_forward_draft,
    (
        Route.SOFTERIA,
        "create-focused-inbox-override",
    ): Effect.CHANGING_HOW_MAIL_IS_SORTED,
    (
        Route.SOFTERIA,
        "update-focused-inbox-override",
    ): Effect.CHANGING_HOW_MAIL_IS_SORTED,
    (
        Route.SOFTERIA,
        "delete-focused-inbox-override",
    ): Effect.CHANGING_HOW_MAIL_IS_SORTED,
    (Route.SOFTERIA, "create-mail-rule"): _of_rule_change,
    (Route.SOFTERIA, "update-mail-rule"): _of_rule_change,
    (Route.SOFTERIA, "delete-mail-rule"): Effect.CHANGING_HOW_MAIL_IS_SORTED,
    (Route.SOFTERIA, "list-calendar-events"): Effect.READING,
    (Route.SOFTERIA, "list-specific-calendar-events"): Effect.READING,
    (Route.SOFTERIA, "list-calendar-event-instances"): Effect.READING,
    (Route.SOFTERIA, "list-my-calendar-permissions"): Effect.READING,
    (Route.SOFTERIA, "list-outlook-contacts"): Effect.READING,
    # The renewal of softeria's sign-in, `Writes.renew`'s (sign-ins design, Order of steps, 3).
    (Route.SOFTERIA, "get-current-user"): Effect.READING,
    (Route.SOFTERIA, "list-contact-folder-contacts"): Effect.READING,
    (Route.SOFTERIA, "list-contact-folders"): Effect.READING,
    (Route.SOFTERIA, "list-contact-folder-child-folders"): Effect.READING,
    (Route.SOFTERIA, "create-outlook-contact"): _of_contact({"body"}),
    (Route.SOFTERIA, "create-contact-in-folder"): _of_contact(
        {"contactFolderId", "body"}
    ),
    (Route.SOFTERIA, "update-outlook-contact"): _of_contact({"contactId", "body"}),
    (Route.SOFTERIA, "create-contact-folder"): _naming_a_contact_folder({"body"}),
    (Route.SOFTERIA, "create-contact-child-folder"): _naming_a_contact_folder(
        {"contactFolderId", "body"}
    ),
    (Route.SOFTERIA, "update-contact-folder"): _naming_a_contact_folder(
        {"contactFolderId", "body"}
    ),
    (Route.SOFTERIA, "update-calendar-event"): _of_update_event,
    (Route.SOFTERIA, "create-calendar-event"): _of_create_event,
    (Route.SOFTERIA, "snooze-calendar-event-reminder"): _of_snooze,
    (Route.SOFTERIA, "dismiss-calendar-event-reminder"): _of_dismiss,
    (Route.SOFTERIA, "create-calendar"): _naming({"body"}),
    (Route.SOFTERIA, "update-calendar"): _naming({"calendarId", "body"}),
    # Gated whatever their inputs, so read by the tool alone.
    (Route.SOFTERIA, "cancel-calendar-event"): Effect.MEETING,
    (Route.SOFTERIA, "forward-calendar-event"): Effect.MEETING,
    (Route.SOFTERIA, "add-calendar-event-attachment"): Effect.CHANGING_AN_EVENT,
    (Route.SOFTERIA, "delete-calendar"): Effect.DELETING_A_FOLDER_OR_ITEM,
    (Route.SOFTERIA, "delete-outlook-contact"): Effect.DELETING_A_FOLDER_OR_ITEM,
    (Route.SOFTERIA, "delete-contact-folder"): Effect.DELETING_A_FOLDER_OR_ITEM,
    (Route.SOFTERIA, "create-my-calendar-permission"): Effect.SHARING_HIS_CALENDAR,
    (Route.SOFTERIA, "update-my-calendar-permission"): Effect.SHARING_HIS_CALENDAR,
    (Route.SOFTERIA, "delete-my-calendar-permission"): Effect.SHARING_HIS_CALENDAR,
    (Route.EXCHANGE, "Get-Mailbox"): Effect.READING,
    (Route.EXCHANGE, "Set-Mailbox"): _of_set_mailbox,
    (Route.EXCHANGE, "Get-MailboxJunkEmailConfiguration"): Effect.READING,
    (Route.EXCHANGE, "Set-MailboxJunkEmailConfiguration"): _of_set_junk_settings,
}


def effect_of(command: Command, folder: WorkFolder | None = None) -> Effect:
    """The effect of `command`. `folder` is the working folder, without which C22's or Mail 10's
    save into it is unknown, and so gated."""
    stripped = without_his_zone(command)
    if stripped is None:
        return Effect.UNKNOWN
    command = stripped
    if folder is not None and _saved_into(command, folder):
        return Effect.READING
    found = _EFFECTS.get((command.route, command.name), Effect.UNKNOWN)
    return found if isinstance(found, Effect) else found(command)


# Without .doc, .xls, .ppt and OpenDocument's endings, because these formats can carry macros and
# are saved without the internet marking Outlook adds.
SAVED_ENDINGS = frozenset(
    {
        *(".pdf", ".rtf", ".txt", ".md", ".csv"),
        *(".docx", ".xlsx", ".pptx"),
        *(".png", ".jpg", ".jpeg", ".gif"),
        *(".eml", ".ics", ".vcf"),
    }
)
"""The endings, in lower case, of what C22 saves into the working folder: documents, pictures and
the three kinds of saved item. A session's programs run in the folder, and Windows looks there first
for a command, so a script, a program or a file with no ending is never saved there unasked."""


def _saved_into(command: Command, folder: WorkFolder) -> bool:
    """Whether `command` is C22's save, exactly as `save_call` builds it, of an event's attachment,
    or Mail 10's of a message's, exactly as `download_attachment_call` builds it, to a file of the
    working folder that does not exist yet. The path must be the one the folder's own `resolve`
    gives for its last part, so that `..`, a link out of the folder, or a file that controls a
    session or a program is refused; an ending in `SAVED_ENDINGS`; and nothing there yet, so that
    none of his files is overwritten (lane-a's go of 2026-12-22)."""
    output = save_target(command)
    if output is None:
        return False
    given = PurePath(output)
    if not given.is_absolute():
        return False
    if given.suffix.casefold() not in SAVED_ENDINGS:
        return False
    try:
        resolved = folder.resolve(given.name)
    except Refused:
        return False
    return (
        str(resolved) == output
        and resolved.parent == folder.resolve(".")
        and not resolved.exists()
        and not resolved.is_symlink()
    )


def save_target(command: Command) -> str | None:
    """The file C22's or Mail 10's save, of any ending, writes to, with or without his zone before
    it; None for any other command. Keyed on the path of an event's or a message's attachment's
    `$value`, not on `api` alone. The one test of the save, for the effect table and for `writes`,
    which puts the file at this name itself (review j, fault 3)."""
    stripped = without_his_zone(command)
    if stripped is None or (stripped.route, stripped.name) != (Route.MGRAPHCTL, "api"):
        return None
    match stripped.arguments:
        case ("GET", str(path), "--raw", "--output", str(output), "--json"):
            saves = _SAVES_AN_EVENTS_FILE.fullmatch(path) or _SAVES_A_MESSAGES_FILE.fullmatch(path)
            return output if saves else None
        case _:
            return None


def saves_over_a_file(command: Command) -> bool:
    """Whether `command` is C22's or Mail 10's save, of any ending, to a file or link already
    there, or to a target that cannot be checked, with or without his zone before it. `submit` refuses it before
    the gate, because a held save is carried out by `submit` again after his approval and the gate
    does not look at the target again (Q-167)."""
    output = save_target(command)
    if output is None:
        return False
    target = Path(output)
    try:
        return target.exists() or target.is_symlink()
    except (
        OSError
    ):  # Such as a folder the core cannot read: a target it cannot check is taken.
        return True


_RULE_CHANGES = frozenset({"create-mail-rule", "update-mail-rule", "delete-mail-rule"})

_LEAVES_IT_ACTING = frozenset({ChangeKind.CREATE, ChangeKind.CHANGE, ChangeKind.TURN_ON})


def _of_rule_change_read(call: Call) -> Effect:
    """A rule change's effect from the command and its reads, the first that applies (Stevens
    project, `inbox-rules.md`, Order of steps, the last item): deleting for good, where a create or
    change sends `permanentDelete: true`, read or not (`sends_permanent_delete`), or a create,
    change or turning on leaves the rule with it, on or off, which 0.1.0 refuses (choice B; review
    CM, lead item 6), and where the reads fail but the rule list shows a change or turning on of a
    rule that deletes for good (`calls.rules.listed_rule_deletes_for_good`); letting a rule that
    deletes for good reach more mail (`calls.rules.reaching_more`, many-items R-211's test);
    forwarding outside his organisation by a rule, judged the same way; changing how his mail is
    sorted for any other, a forward only inside his organisation included; unknown where a read is
    missing or does not parse, or the list does not hold the rule (`calls.rules.read_rules`)."""
    if sends_permanent_delete(call.command):
        return Effect.DELETING_FOR_GOOD
    try:
        read = read_rules(call)
    except RulesNotRead:
        if listed_rule_deletes_for_good(call):
            return Effect.DELETING_FOR_GOOD
        return Effect.UNKNOWN
    will_be = read.will_be
    if read.kind in _LEAVES_IT_ACTING and will_be is not None and will_be.deletes_for_good:
        return Effect.DELETING_FOR_GOOD
    if reaching_more(read, _deletes_for_good):
        return Effect.LETTING_A_RULE_DELETE_FOR_GOOD
    if reaching_more(read, forwards_outside(read)):
        return Effect.FORWARDING_OUTSIDE_BY_A_RULE
    return Effect.CHANGING_HOW_MAIL_IS_SORTED


def _deletes_for_good(rule: Rule) -> bool:
    return rule.deletes_for_good


def also_effects(call: Call, effect: Effect) -> tuple[Effect, ...]:
    """The effects a rule change has beside `effect`, the first that applies, so that its record
    and its dry run name each (meta's review of lead item 6, item 5): forwarding outside by a rule,
    where the change both lets a rule that deletes for good and a rule that forwards outside reach
    more mail. None for any other call, or where the reads cannot be judged."""
    if effect is not Effect.LETTING_A_RULE_DELETE_FOR_GOOD:
        return ()
    try:
        read = read_rules(call)
    except RulesNotRead:
        return ()
    if reaching_more(read, forwards_outside(read)):
        return (Effect.FORWARDING_OUTSIDE_BY_A_RULE,)
    return ()


def effect_after_read(call: Call, effect: Effect) -> Effect:
    """A rule change's effect, from its command and its reads before it, whatever `effect_of` found
    from the command alone (`_of_rule_change_read`); and the row of a change to an event, from the
    event as `submit` read it before the call (`call.read`) and the kind its primitive tells of the
    event after it (Stevens project, `docs/design/writes.md`, Order of steps, step 1). An event with
    no one else on it both before and after sends no message, and a file removed from one (C24) is
    deleting an attachment; any other is a meeting. A change of a message's words or recipients read
    as a draft is writing a draft (Mail 36). A move by a folder's ID is moving a message where the
    reads before it show the destination sits under msgfolderroot through none of Deleted Items,
    Junk Email and the Outbox (`_of_move_after_read`). Every other effect, and a change read as no
    event or no draft or told of by no primitive, stays as it was, and so gated."""
    if (call.command.route, call.command.name) in {
        (Route.SOFTERIA, name) for name in _RULE_CHANGES
    }:
        return _of_rule_change_read(call)
    if effect is Effect.CHANGING_A_MESSAGE:
        return _message_after_read(call)
    if effect is Effect.MOVING_TO_DELETED_ITEMS_OR_JUNK:
        return _of_move_after_read(call, effect)
    if (
        effect is not Effect.CHANGING_AN_EVENT
        or call.event is None
        or call.sole_read() is None
    ):
        return effect
    command = without_his_zone(
        call.command
    )  # Once, for every test of the command below.
    if command is None:
        return effect
    read = call.sole_read()
    if read is None or not reads_the_named_event(call):
        return effect  # The read is not of the event the call changes.
    before = _kind_read(read)
    if before is None:
        return effect
    after = call.event.kind or before
    if (
        before is not EventKind.ALONE
        or after is not EventKind.ALONE
        or call.event.also_to
    ):
        return Effect.MEETING
    if removed_attachment(command) is not None:
        return Effect.DELETING_A_FOLDER_OR_ITEM
    return Effect.EVENT_WITHOUT_A_MESSAGE


_DRAFT_EXPANDED = (
    "$expand=attachments,singleValueExtendedProperties("
    "$filter=id eq 'SystemTime 0x3FEF' or id eq 'SystemTime 0x000F')"
)
"""`writes.messages.DRAFT_EXPANDED`, which this module cannot import; a test holds the two the
same."""


def _message_after_read(call: Call) -> Effect:
    """Where `call.before` is only `writes.messages.read_draft`'s read of the message the update names
    and its answer shows no send time (`SystemTime 0x3FEF`, a message waiting to go later, Mail 50)
    and no time before which it is not delivered (`SystemTime 0x000F`, "Do not deliver before"):
    receipts are marking it, and a change of words or recipients on a draft is writing a draft.
    Otherwise it stays gated, because a waiting message would go out changed (`action-facts.A10`).

    What is read here of the answer is covered by an approval in `gate.prompts.covered_read`,
    which covers a message's read whole."""
    inputs = call.command.inputs()
    message = inputs.get("messageId")
    if not isinstance(message, str) or not is_graph_id(message):
        return Effect.CHANGING_A_MESSAGE
    read_first, read_answer = call.sole_before(), call.sole_read()
    if read_first is None or read_answer is None:
        return Effect.CHANGING_A_MESSAGE
    read = (
        *("GET", f"/me/messages/{message}"),
        *("--query", _DRAFT_EXPANDED),
        *("--header", 'Prefer: IdType="ImmutableId"'),
        "--json",
    )
    if (read_first.route, read_first.name, read_first.arguments) != (
        Route.MGRAPHCTL,
        "api",
        read,
    ):
        return Effect.CHANGING_A_MESSAGE
    try:
        answer: object = json.loads(read_answer)
    except (ValueError, RecursionError):
        return Effect.CHANGING_A_MESSAGE
    if not isinstance(answer, dict):
        return Effect.CHANGING_A_MESSAGE
    fields = cast("dict[str, object]", answer)
    if fields.get("singleValueExtendedProperties") not in (None, []):
        return Effect.CHANGING_A_MESSAGE  # Waiting to go later, or a form not known.
    body = inputs.get("body")
    if isinstance(body, dict) and _receipts_only(cast(dict[str, object], body)):
        return Effect.MARKING_A_MESSAGE if isinstance(fields.get("isDraft"), bool) else (
            Effect.CHANGING_A_MESSAGE
        )
    return Effect.WRITING_A_DRAFT if fields.get("isDraft") is True else Effect.CHANGING_A_MESSAGE


def deletes_an_event_alone(call: Call, effect: Effect) -> bool:
    """Whether `call` deletes an event that its one read before it, of that same event, shows with
    no one else on it, so that the delete sends no cancellation whatever its primitive told (meta's
    review of the core-wiring fixes, item 7). The effect stays deleting an event, so the gate's row
    and prompt are as they were; only the unasked-send refusal reads this."""
    if effect is not Effect.DELETING_AN_EVENT or not reads_the_named_event(call):
        return False
    read = call.sole_read()
    return read is not None and _kind_read(read) is EventKind.ALONE


FOLDER_READS = tuple(
    Command(
        Route.MGRAPHCTL,
        "api",
        ("GET", f"/me/mailFolders/{folder}", "--query", "$select=id", "--json"),
    )
    for folder in ("deleteditems", "junkemail", "outbox", "msgfolderroot")
)
"""The reads of Deleted Items', Junk Email's, the Outbox's and msgfolderroot's IDs, in that order, that
a move by a folder's ID makes first before the call (`filing.move_call`). None sends `Prefer:`, so
that each ID is in the form the reads of `place_read` give."""

MOST_FOLDERS_UP = 16
"""The most folders a move by a folder's ID reads, from the destination up; a folder further from
msgfolderroot is gated."""


def place_read(folder: str) -> Command:
    """The read of where the folder with the ID `folder` sits: its ID and its parent's, in the form
    Graph gives without `Prefer:`."""
    arguments = (
        *("GET", f"/me/mailFolders/{folder}"),
        *("--query", "$select=id,parentFolderId", "--json"),
    )
    return Command(Route.MGRAPHCTL, "api", arguments)


def move_reads(folder: str, above: Sequence[str]) -> tuple[Command, ...]:
    """The reads before a move to the folder with the ID `folder`: `FOLDER_READS`, then `place_read`
    of the folder and of each folder in `above`, its parent first, as the builder of the call found
    them."""
    return (*FOLDER_READS, *(place_read(each) for each in (folder, *above)))


def _of_move_after_read(call: Call, effect: Effect) -> Effect:
    """Moving a message, where `call` is a move by a folder's ID whose reads before it are
    `move_reads` of its destination and at most `MOST_FOLDERS_UP` folders, and the answers show a
    chain of parents from the destination to msgfolderroot: each folder's parent is the next
    folder read, the last one's is msgfolderroot, and none is Deleted Items, Junk Email or the
    Outbox, in any case, so that an ID Graph gives in another case is never taken as another
    folder's. The Outbox is barred because a message moved there may be sent, as `_FILED_INTO`
    says, so a move by its ID or into a folder under it stays gated as one by its name. Every ID
    compared comes from a read without `Prefer:`, so all are in one form. Anything else, a missing
    or unreadable answer included, leaves `effect`, which is gated."""
    command = without_his_zone(call.command)
    if command is None:
        return effect
    folder = _move_destination(command)
    if folder is None or not is_folder_id(folder):
        return effect
    known = len(FOLDER_READS)
    chain = call.before[known:]
    if (
        call.before[:known] != FOLDER_READS
        or not 1 <= len(chain) <= MOST_FOLDERS_UP
        or chain[0] != place_read(folder)
        or not all(_a_place_read(read) for read in chain)
        or len(call.read) != len(call.before)
    ):
        return effect
    found = [_folder_id_in(answer) for answer in call.read[:known]]
    places = [_place_in(answer) for answer in call.read[known:]]
    deleted_items, junk_email, outbox, root = found
    if deleted_items is None or junk_email is None or outbox is None or root is None:
        return effect
    barred = {deleted_items.casefold(), junk_email.casefold(), outbox.casefold()}
    parents = [*(place[0] if place else None for place in places[1:]), root]
    for place, parent in zip(places, parents, strict=True):
        if place is None or place[0].casefold() in barred or place[1] != parent:
            return effect
    return Effect.MOVING_A_MESSAGE


def _a_place_read(command: Command) -> bool:
    """Whether `command` is `place_read` of some folder's ID."""
    path = command.arguments[1] if len(command.arguments) > 1 else ""
    folder = path.removeprefix("/me/mailFolders/")
    return path != folder and is_graph_id(folder) and command == place_read(folder)


def _folder_id_in(answer: str) -> str | None:
    """The ID a read of a folder with `$select=id` answered; None where it holds none."""
    try:
        folder = json.loads(answer)
    except (ValueError, RecursionError):
        return None
    match folder:
        case {"id": str(identity)} if identity:
            return identity
        case _:
            return None


def _place_in(answer: str) -> tuple[str, str] | None:
    """The folder's ID and its parent's, from the answer to `place_read`; None where it holds no
    ID, or a parent that is not text."""
    try:
        folder = json.loads(answer)
    except (ValueError, RecursionError):
        return None
    match folder:
        case {"id": str(identity), "parentFolderId": str(parent)} if identity:
            return identity, parent
        case _:
            return None




def _kind_read(read: str) -> EventKind | None:
    """The kind of the event a read `reads_the_named_event` takes answered; None where the answer has
    no `isOrganizer` that is true or false and no list of attendees each with an address. An event
    he organises with no one on it is alone only where its `type` is one of `ALONE_TYPES`.

    What is read here of the answer is covered by an approval in `gate.prompts.covered_read`; a
    further field read here is added there."""
    try:
        event = json.loads(read)
    except (ValueError, RecursionError):
        return None
    if not isinstance(event, dict):
        return None
    fields = cast("dict[str, object]", event)
    organises, attendees = fields.get("isOrganizer"), fields.get("attendees")
    if not isinstance(organises, bool) or not isinstance(attendees, list):
        return None
    for attendee in cast("list[object]", attendees):
        entry = (
            cast("dict[str, object]", attendee) if isinstance(attendee, dict) else {}
        )
        address = entry.get("emailAddress")
        named = cast("dict[str, object]", address) if isinstance(address, dict) else {}
        if not isinstance(named.get("address"), str):
            return None
    if not organises:
        return EventKind.INVITATION
    if attendees:
        return EventKind.OWN_MEETING
    # A series master may have no one on it while one changed occurrence has attendees, whom a
    # change or delete of the series reaches; a read with no type, or a type not named, cannot rule
    # that out (meta's reviews of 393597c, item 1, and of 12f7612, item 3). Each is taken as his
    # meeting, so it is never read as alone.
    kind = fields.get("type")
    alone = isinstance(kind, str) and kind in ALONE_TYPES
    return EventKind.ALONE if alone else EventKind.OWN_MEETING


def draft_sent(command: Command) -> str | None:
    """The ID of the draft `command` sends; None where it sends none."""
    if (command.route, command.name) != (Route.MGRAPHCTL, "api"):
        return None
    if effect_of(command) is not Effect.SENDING:
        return None
    command = without_his_zone(command) or command
    path = _SENDS_A_DRAFT.fullmatch(command.arguments[1])
    return None if path is None else path[1]


def names(route: Route) -> frozenset[str]:
    """Every command of `route` the table holds."""
    return reached(route) | unreached(route)


def reached(route: Route) -> frozenset[str]:
    """The commands a phase has given an effect."""
    return frozenset(name for its_route, name in _EFFECTS if its_route is route)


def unreached(route: Route) -> frozenset[str]:
    """The commands no phase has reached yet."""
    return _unreached()[route]


@cache
def _unreached() -> dict[Route, frozenset[str]]:
    listed = tomllib.loads(
        files(__package__).joinpath("unreached.toml").read_text("utf-8")
    )
    return {route: frozenset(listed[route]) for route in Route}
