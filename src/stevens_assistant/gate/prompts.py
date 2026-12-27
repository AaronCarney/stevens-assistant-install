"""An approval prompt as typed fields, built by code from the held call alone (Stevens project,
`docs/areas/approvals/design/approval-prompts.md`, and each kind's fields in
`approval-prompt-fields.md`). Thin: E4.3 completes the message's fields, E4.4
adds the warning before deleting for good, and later epochs add their own kinds. E5.1 adds the
event's kind, read from the command and the event as `submit` read it before the call.
"""

from __future__ import annotations

import base64
import binascii
import json
import mimetypes
import re
import unicodedata
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from stevens_assistant.arrivals import HiddenTextUnchecked, read_visible_html
from stevens_assistant.calls import (
    Attachment,
    Call,
    Command,
    Effect,
    FolderHolds,
    Message,
    RepliesNow,
    Route,
)
from stevens_assistant.records import ContentHash, ShownField
from stevens_assistant.settings.changes import (
    LIMITS_ON_UNASKED_WORK,
    ROW_EFFECTS,
    SENDS,
    NeedsConfirmation,
    acts,
    as_confirmed,
    held_level,
    needs_prompt,
    reaches_anyone_inside,
    reaches_people,
    setting_acts,
)
from stevens_assistant.settings.changes import Effect as ChangeEffect
from stevens_assistant.settings.first_defaults import load_named_values
from stevens_assistant.settings.records import (
    ConditionKind,
    Level,
    NamedValue,
    Part,
    Reach,
    Setting,
)
from stevens_assistant.settings.named_words import name_of, shown_of
from stevens_assistant.settings.names import kind_name, level_name
from stevens_assistant.settings.sentences import (
    HELD_PREFIX,
    by_sender,
    condition_text,
    held_by_sender,
    sentences,
)
from stevens_assistant.settings.update import Member, UpdateAsk

DESCRIPTION = "The assistant's description"
HEADING = "Heading"
"""The name the record gives a prompt's own heading (project R-124)."""
"""The name the record gives a session's own words, which no field of the prompt comes from."""

CHOICES = "The approving choices"
"""The name the record gives the controls he was shown to approve with, where a prompt has choices."""


_HIDDEN_CATEGORIES = {"Cc", "Cf", "Cs", "Zl", "Zp", "Zs"}
"""The Unicode categories of characters that break a line, change its direction, or show as nothing
or as a gap."""

_HIDDEN = {
    chr(code)
    for first, last in (
        (0x034F, 0x034F),
        (0x115F, 0x1160),
        (0x17B4, 0x17B5),
        (0x180B, 0x180F),
        (0x2800, 0x2800),
        (0x3164, 0x3164),
        (0xFE00, 0xFE0E),
        (0xFFA0, 0xFFA0),
        (0xE0100, 0xE01EF),
    )
    for code in range(first, last + 1)
}
"""The characters of other categories that show as nothing: Unicode's Default_Ignorable_Code_Point,
which `unicodedata` does not hold, and the blank braille pattern."""

_SHOWN = {" ", "\u00a0", "\ufe0f"}
"""Spaces that look like one, and the selector that common emoji end with."""


ZONE = re.compile(r"[A-Za-z0-9_+/-]+")
"""A time zone as `--tz` takes it: an IANA name, which no Windows name with its spaces is. The
effect table and the calendar primitives use this one, through `writes.effects`."""


def without_his_zone(command: Command) -> Command | None:
    """`command` without a leading `--tz <zone>` pair, mgraphctl's root option that sets how times
    are read and shown and changes no effect; `writes` puts the pair before the subcommand, the only
    place mgraphctl takes it (lane-b, 2026-12-22). None where the pair's zone is not a zone name."""
    arguments = command.arguments
    if command.route is not Route.MGRAPHCTL or arguments[:1] != ("--tz",):
        return command
    if len(arguments) < 2 or not ZONE.fullmatch(arguments[1]):
        return None
    return replace(command, arguments=arguments[2:])


GRAPH_ID = r"[A-Za-z0-9_=-]+"
"""A Graph ID as one part of a path: no character that could end the part or stand for another. The
effect table takes it from here."""

_AN_EVENT = re.compile(rf"/me/events/({GRAPH_ID})")
_FILES_EXPANDED = "$expand=attachments($select=id,name,contentType,size)"
_HIS_ZONE_ASKED = re.compile(
    r'Prefer:outlook\.timezone="[^"\\\x00-\x1f\x7f]+", outlook\.body-content-type="text"'
)

_REMOVES_AN_EVENTS_FILE = re.compile(
    rf"/me/events/({GRAPH_ID})/attachments/({GRAPH_ID})"
)
"""C24's path, with `DELETE`; its groups are the event's ID and the attachment's."""


def removed_attachment(command: Command) -> tuple[str, str] | None:
    """The event's and the attachment's IDs where `command` is C24's, mgraphctl's `api DELETE` of an
    event's attachment exactly as `responding.remove_attachment_call` builds it (carried R-394);
    None for any other. The one test of C24, for the effect table and the prompt, so that a call
    held as C24 is shown with its event. It reads `command` as given: each caller first takes his
    zone off, once, with `without_his_zone`, so a `--tz` still there makes it no C24."""
    if (command.route, command.name) != (Route.MGRAPHCTL, "api"):
        return None
    match command.arguments:
        case ("DELETE", str(path), "--json"):
            found = _REMOVES_AN_EVENTS_FILE.fullmatch(path)
            return None if found is None else (found[1], found[2])
        case _:
            return None


def _removed_by(command: Command) -> tuple[str, str] | None:
    """`removed_attachment` of `command`, his zone taken off."""
    stripped = without_his_zone(command)
    return None if stripped is None else removed_attachment(stripped)


def is_graph_id(text: str) -> bool:
    """Whether `text` can stand as one part of a Graph path: an ID, or a folder's well-known name."""
    return re.fullmatch(GRAPH_ID, text) is not None


def event_with_files(command: Command) -> str | None:
    """The ID of the event `command` reads with its files, where it is C24's `api GET` exactly;
    None for any other. His zone is already off `command`."""
    match command.arguments:
        case (
            "GET",
            str(path),
            "--query",
            query,
            "--header",
            str(header),
            "--json",
        ) if query == _FILES_EXPANDED and _HIS_ZONE_ASKED.fullmatch(header):
            found = _AN_EVENT.fullmatch(path)
            return None if found is None else found[1]
        case _:
            return None


def _event_read_by(before: Command) -> str | None:
    """The ID of the event `before` reads, where it is mgraphctl's `calendar get <id> --json`, or
    C24's `api GET` of the event with its files."""
    stripped = without_his_zone(before)
    if stripped is None or stripped.route is not Route.MGRAPHCTL:
        return None
    if stripped.name == "api":
        return event_with_files(stripped)
    if stripped.name != "calendar get":
        return None
    match stripped.arguments:
        case (str(event), "--json") if not event.startswith("-") and is_graph_id(event):
            return event
        case _:
            return None


def _event_named(command: Command) -> str | None:
    """The ID of the existing event that `command` changes, answers, forwards or removes, where it
    is one of `_ON_AN_EVENT`'s or C24; None for any other. His zone is already off `command`."""
    removed = removed_attachment(command)
    if removed is not None:
        return removed[0]
    key = (command.route, command.name)
    if key not in _ON_AN_EVENT:
        return None
    if command.route is Route.MGRAPHCTL:
        first = command.arguments[0] if command.arguments else ""
        return first if not first.startswith("-") and is_graph_id(first) else None
    try:
        event: object = command.inputs().get("eventId")
    except (ValueError, AttributeError, RecursionError):
        return None
    return event if isinstance(event, str) and is_graph_id(event) else None


def reads_the_named_event(call: Call) -> bool:
    """Whether the call's one read before it reads the event the call names, told from the two
    commands alone (meta's low 1 on b358f80). The effect and the prompt take nothing from a read
    of another event."""
    before, command = call.sole_before(), without_his_zone(call.command)
    if before is None or command is None:
        return False
    named = _event_named(command)
    return named is not None and _event_read_by(before) == named


class PromptKind(StrEnum):
    MESSAGE = "message"
    EVENT = "event"
    OTHER = "other"
    SETTING = "setting"
    """FR-72's prompt, which approves work ahead of time (confirmation R-95)."""
    CATEGORY_DELETE = "category delete"
    FOCUSED_OVERRIDE = "focused override"
    """These two are shown from the call's read before it, by `lookup_prompts` (approval-prompts
    design, "A category deleted, and a Focused Inbox override changed")."""
    RULE = "rule"
    """A change to his inbox rules, shown from the call's reads before it, by `rule_prompts`
    (approval prompt fields design, "An inbox rule's fields")."""
    GROUP = "group"
    """The group's prompt, which approves every line on it at once (many-items R-93, R-207)."""


class HeadsUp(StrEnum):
    """The heads-ups of the settings appendix's list (project R-248) that an event's prompt gives,
    each on until he turns it off."""

    DELETING_A_MEETING = (
        "deleting a meeting he organises emails its attendees a cancellation"
    )
    CANCELLING_A_MEETING = (
        "cancelling a meeting he organises emails its attendees his message"
    )


_HEADS_UP_LINES = {
    HeadsUp.DELETING_A_MEETING: (
        "Deleting this meeting emails each of its attendees a cancellation."
    ),
    HeadsUp.CANCELLING_A_MEETING: (
        "Cancelling this meeting emails each of its attendees your message."
    ),
}


class PromptNotBuilt(Exception):
    """No prompt can show this call as it would be carried out, so it is not carried out."""


@dataclass(frozen=True)
class Text:
    """Words of the action's content. Shown as text, never as markup; the record keeps a hash."""

    words: str


@dataclass(frozen=True)
class Field:
    """One line of the prompt. A plain value holds no hidden character, so it cannot look like
    another field; only a `Text` keeps its content as it is."""

    name: str
    values: tuple[str | Text | Attachment, ...]
    in_list: bool = False
    """A group's line past the number shown (approvals R-157): the dashboard and the record show it,
    and the chat's text leaves it out and says once that the whole list is on the dashboard, one tap
    away (many-items R-208; group-approval design, Data)."""


@dataclass(frozen=True)
class GroupLine:
    """One line of a group's prompt: the call's fields as its own prompt would show them (project
    R-87), and where its item goes and how it can be reversed (many-items R-208)."""

    fields: tuple[Field, ...]
    undo: str
    outside: bool
    """Its action reaches an address outside his organisation, so it is shown first."""
    heads_up: tuple[str, ...] = ()
    """The heads-ups its own prompt gives (project R-248), shown after its fields, since each speaks
    of its own item, such as "this meeting"."""


@dataclass(frozen=True)
class GroupLeft:
    """An item the run left for him, shown on the group's prompt as left and not counted."""

    shown_as: str
    """The details that name it, such as a message's sender, subject and date."""
    reason: str
    """The `LeftForHimReason`'s text."""


@dataclass(frozen=True)
class GroupAddress:
    """A full address the group reaches (many-items R-208; deciding R-182)."""

    address: str
    name: str | None
    """The name his contacts give it, and no other; None where they give none."""
    outside: bool
    """Outside his organisation: marked, and shown on the prompt itself whatever `shown_first`."""


@dataclass(frozen=True)
class GroupShown:
    """The group's prompt in parts, for an edge that lays it out (many-items R-208, R-209, R-240).
    `Prompt.fields` holds the same, flattened."""

    scope: str | Text | None
    """`Text` where it is the assistant's reading of his request, a model's words; a plain value
    where code built it from a setting's parts."""
    scope_is_his_request_read: bool
    """The scope is the assistant's reading of his request, and is marked so."""
    counts: tuple[tuple[str, int], ...]
    """One count for each kind of action, such as ("moved to Receipts", 12); an item given two
    actions is in both (R-240)."""
    lines: tuple[GroupLine, ...]
    """Every line, those reaching outside his organisation first."""
    shown_first: int
    """How many lines show before the whole list, one tap away (approvals R-157)."""
    left: tuple[GroupLeft, ...]
    """The items left for him, shown as left and not counted."""
    addresses: tuple[GroupAddress, ...]
    """Each full address the group reaches, those outside his organisation first."""
    approve_label: str
    """The approving control's name, from the counts, such as "Approve: 200 moved to Archive, 14
    moved to Deleted Items". Neither control is chosen in advance (R-209)."""


@dataclass(frozen=True)
class Prompt:
    kind: PromptKind
    fields: tuple[Field, ...]
    """What he is shown. On a group's prompt, the whole group flattened, so that every place that
    shows or records a prompt shows it all without knowing the kind (group-approval design, Data)."""
    heads_up: tuple[str, ...] = ()
    """The consequences he is warned of (project R-248); E4 and E5 add them with their actions."""
    description: str | None = None
    """A session's own words, shown apart and marked as the assistant's (project R-87)."""
    choices: tuple[str, ...] = ()
    """The approving choices, each its own control named for what it does, such as a time picked
    from a scheduling request's free times (approvals R-143) or the deletion a warning offers, alone
    or beside the move (R-158); empty for a plain approval. One choice is a lone approving control
    with its own name, which the set word approves as a plain one is (approvals R-138, R-141).
    An answer names one by its place in this tuple."""
    heading: str | None = None
    """A heading of its own, such as FR-72's that it approves work ahead of time (R-95)."""
    can_put_off: bool = True
    """False for FR-72's prompt, which stays until he answers it (confirmation R-148)."""
    group: GroupShown | None = None
    """The group in parts; set exactly when the kind is `GROUP`."""

    def __post_init__(self) -> None:
        if (self.group is not None) != (self.kind is PromptKind.GROUP):
            raise ValueError("a prompt's group is set exactly when its kind is GROUP")
        if self.group is not None:
            _check_group_head(self.group, self.fields)
        if self.group is not None and self.fields != group_fields(self.group):
            raise ValueError(
                "a group's fields are what it places on the prompt itself, then every one of its"
                " lines, in the design's order (many-items R-208)"
            )


_READING = "the assistant's reading of your request"


def _check_group_head(group: GroupShown, fields: tuple[Field, ...]) -> None:
    """Refuses, with `ValueError`, a group's prompt that lacks R-208's head fields, the scope where
    there is one, the counts and the approving label, or that marks any field before the lines
    `in_list`, which the chat's text would leave out (many-items R-208, R-209; group-approval
    design, Data; meta's wave-3 line 15)."""
    if not group.counts or not group.approve_label.strip():
        raise ValueError("a group's head fields hold its counts and its approving label (R-208)")
    if group.scope_is_his_request_read and group.scope is None:
        raise ValueError("a group's head fields hold the scope it marks as his request's reading")
    body = sum(len(line.fields) + 1 + bool(line.heads_up) for line in group.lines)
    head = max(len(fields) - body, 0)
    if any(each.in_list for each in fields[:head]):
        raise ValueError("no field before a group's lines is marked in_list (R-208)")
    names = ("Scope",) * (group.scope is not None) + ("Count", "Approving")
    if tuple(each.name for each in fields[: len(names)]) != names:
        raise ValueError(
            "a group's head fields are the scope where there is one, the counts and the approving"
            " label, before its lines (R-208)"
        )


def group_fields(group: GroupShown) -> tuple[Field, ...]:
    """The group as fields (group-approval design, Data): first what R-208 places on the prompt
    itself, the scope, the counts, the approving control's label, the items left, one undo line for
    each distinct undo and each address, none of them `in_list`; then each line's fields, its undo
    and its own heads-up, the lines past `shown_first` marked `in_list`."""
    head: list[Field] = []
    if group.scope is not None:
        marked = (_READING,) if group.scope_is_his_request_read else ()
        head.append(Field("Scope", (group.scope, *marked)))
    head.append(Field("Count", tuple(f"{count} {kind}" for kind, count in group.counts)))
    head.append(Field("Approving", (group.approve_label,)))
    if group.left:
        head.append(Field("Left for you", tuple(f"{e.shown_as}: {e.reason}" for e in group.left)))
    head.append(Field("Where they go", tuple(dict.fromkeys(line.undo for line in group.lines))))
    if group.addresses:
        head.append(Field("Reaches", tuple(map(_address_shown, group.addresses))))
    body: list[Field] = []
    for at, line in enumerate(group.lines):
        own = (*line.fields, Field("Where it goes", (line.undo,)))
        if line.heads_up:
            own += (Field("Heads-up", line.heads_up),)
        body += (replace(each, in_list=at >= group.shown_first) for each in own)
    return (*head, *body)


def _address_shown(address: GroupAddress) -> str:
    """The address, with the name his contacts give it quoted, so that a name that reads as an
    address or a mark is not taken for one, and marked where it is outside his organisation."""
    words = address.address
    if address.name is not None:
        words += f", name in your contacts {_json(address.name)}"
    return f"{words}, outside your organisation" if address.outside else words


def build_prompt(
    call: Call,
    effect: Effect,
    turned_off: frozenset[HeadsUp] = frozenset(),
    *,
    carried_names: bool = True,
) -> Prompt:
    """Raises `PromptNotBuilt` where the call lacks what its prompt must show. An event's prompt
    gives no heads-up in `turned_off`, which the gate reads from his settings (`heads_ups_turned_off`).
    With `carried_names` False, a person is shown without the name the action carries, as a group's
    prompt shows him (many-items R-208)."""
    if effect is Effect.DELETING_FOR_GOOD:
        raise PromptNotBuilt(
            "deleting for good needs its own warning, which is not built yet"
        )
    if effect is Effect.SENDING:
        if call.content is None or not (
            call.content.to or call.content.cc or call.content.bcc
        ):
            raise PromptNotBuilt(
                "a message is sent only with its recipients and text shown"
            )
        fields, heads_up = _message_shown(call.content, call.command, call.zone)
        return Prompt(
            PromptKind.MESSAGE, fields, heads_up=heads_up, description=call.description
        )
    # Imported here, because `lookup_prompts` builds on this module.
    from stevens_assistant.gate import lookup_prompts, rule_prompts

    if rule_prompts.is_rule_change(call):
        return rule_prompts.rule_prompt(call, effect)
    if (lookup := lookup_prompts.lookup_prompt(call)) is not None:
        return lookup
    key = (call.command.route, call.command.name)
    if key in _CREATING or key in _ON_AN_EVENT or _removed_by(call.command):
        return event_prompt(
            call, call.sole_read(), turned_off=turned_off, carried_names=carried_names
        )
    if key == _SETS_REPLIES:
        return _replies_prompt(call)
    if key == _BLOCKS_A_SENDER and blocked_senders_added(call.command) is not None:
        return _sender_block_prompt(call)
    fields = (
        # As an event's prompt shows it, first (`event_prompt`).
        Field("Instead", () if call.instead_of is None else (_shown_plain(call.instead_of),)),
        Field("Action", (_shown_plain(f"{call.command.route} {call.command.name}"),)),
        Field(
            "Items", tuple(_shown_plain(_needed(item.item, "an item's ID")) for item in call.items)
        ),
        # An argument can carry an item's words, which the record may not hold.
        Field(
            "Details",
            tuple(Text(_plain(argument)) for argument in call.command.arguments),
        ),
    )
    read_fields, heads_up = _from_read(call, carried_names=carried_names)
    if key == _DELETES_A_CONTACT_FOLDER:
        read_fields, heads_up = _folder_held(call.folder_holds)
    content, body_heads_up = (
        ((), ()) if call.content is None else _message_shown(call.content, call.command, call.zone)
    )
    if effect is Effect.MOVING_TO_DELETED_ITEMS_OR_JUNK:
        # Only Mail 37's delete of a draft carries a message here; nothing of it goes to anyone.
        body_heads_up = tuple(
            _DELETED_DRAFT_LINES.get(line, line) for line in body_heads_up
        )
    return Prompt(
        PromptKind.OTHER,
        _filled(fields + read_fields) + content,
        heads_up=heads_up + body_heads_up,
        description=call.description,
    )


# What deleting a contact folder (K11) and setting his automatic replies (M3) show, from what each
# primitive tells the gate (contacts design and account design, Order of steps; contacts spec R-407;
# account spec R-412; many-items spec R-97, R-210; E5.2 outcome 6).

_DELETES_A_CONTACT_FOLDER = (Route.SOFTERIA, "delete-contact-folder")
_SETS_REPLIES = (Route.MGRAPHCTL, "mailbox oof set")


def _folder_held(
    holds: FolderHolds | None,
) -> tuple[tuple[Field, ...], tuple[str, ...]]:
    """Raises `PromptNotBuilt` without the counts, which R-407 has the approval name."""
    if holds is None:
        raise PromptNotBuilt(
            "a contact folder is deleted only with what it holds counted"
        )
    fields = (
        Field("Folder", (_marked(holds.name),)),
        Field(
            "Contacts in it", (f"{holds.contacts}, counted through every subfolder",)
        ),
        Field("Subfolders in it", (str(holds.subfolders),)),
    )
    # Fixed, not a `HeadsUp` he can turn off: where it goes is what he approves (`action-facts.A38`).
    return fields, (
        "The folder goes to Deleted Items with every contact and subfolder in it.",
    )


_OUTSIDE = {
    "none": "Nobody outside your organisation",
    "contacts": "Only your contacts outside your organisation",
    "all": "Everyone outside your organisation",
}
"""Who outside his organisation gets a reply, by `mailbox oof set --external`'s word."""

_REPLIES_VALUED = {"--message", "--external", "--external-message", "--start", "--end"}
_REPLIES_SWITCHES = {"--clear", "--json"}

_REPLIES_ON = (
    "Outlook replies to mail that arrives from now on, as each message arrives, without showing"
    " you first; mail already in your mailbox gets no reply."
)
_REPLIES_OFF = "Outlook will stop sending your automatic replies."


def _replies_prompt(call: Call) -> Prompt:
    """His replies as they are and as they will be, every time in his mailbox's zone (R-210,
    R-412). Raises `PromptNotBuilt` without them as they are, in a zone that is not known, or for
    an option it cannot show."""
    now = call.replies_now
    if now is None:
        raise PromptNotBuilt(
            "automatic replies are set only with them shown as they are"
        )
    zone = _his_zone(now.zone)
    given = replies_options(call.command)
    off = "--clear" in given
    if off:
        action, will_be = "Turn your automatic replies off", "Off"
    elif "--start" in given or "--end" in given:
        action = "Turn your automatic replies on, on a schedule"
        will_be = _schedule_shown(given.get("--start"), given.get("--end"), zone)
    else:
        action, will_be = "Turn your automatic replies on", "On"
    fields = [
        Field("Action", (action,)),
        *_replies_now_fields(now, zone),
        Field("Will be", (_shown_plain(will_be),)),
    ]
    if not off:
        message = given.get("--message")
        if message is None:
            raise PromptNotBuilt("automatic replies are turned on only with their text")
        # mgraphctl takes "all" where --external is not given (`mgraphctl.G47`).
        outside = given.get("--external", "all")
        if outside not in _OUTSIDE:
            raise PromptNotBuilt("who outside gets a reply is not one mgraphctl takes")
        fields += [
            Field("Reply inside", (Text(message),)),
            Field("Outside", (_OUTSIDE[outside],)),
        ]
        if outside != "none":
            # mgraphctl sends the inside reply outside where no outside one is given (G47).
            reply = given.get("--external-message", message)
            fields.append(Field("Reply outside", (Text(reply),)))
    return Prompt(
        PromptKind.OTHER,
        _filled(tuple(fields)),
        heads_up=(_REPLIES_OFF if off else _REPLIES_ON,),
        description=call.description,
    )


# Adding a blocked sender (Mail 55), shown from the read of his junk settings before the call
# (approval-prompts design, "A blocked sender added"; sorting spec R-362; many-items spec R-97, R-210).

_BLOCKS_A_SENDER = (Route.EXCHANGE, "Set-MailboxJunkEmailConfiguration")
_READS_JUNK_SETTINGS = (Route.EXCHANGE, "Get-MailboxJunkEmailConfiguration")

_BLOCK_ACTS = (
    "Outlook applies the block to mail that arrives from now on, as each message arrives, without"
    " showing you first; mail already in the mailbox stays where it is."
)


_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
# A last label of digits alone is an IP address's, not a domain's.
_BLOCKED_DOMAIN = rf"(?:{_LABEL}\.)+(?![0-9]+$){_LABEL}"
# No wildcard (`*`, `?`) and no list separator.
_BLOCKED_ADDRESS = re.compile(rf"[A-Za-z0-9!#$%&'+/=^_`{{|}}~.-]+@({_BLOCKED_DOMAIN})")
_BLOCKED_DOMAIN_ALONE = re.compile(_BLOCKED_DOMAIN)


def blocked_sender_form(entry: str) -> str | None:
    """"address" or "domain" for an entry of his blocked senders as Mail 55 adds it, one address
    or a bare domain with no wildcard; None for anything else."""
    if _BLOCKED_ADDRESS.fullmatch(entry) is not None:
        return "address"
    if _BLOCKED_DOMAIN_ALONE.fullmatch(entry) is not None:
        return "domain"
    return None


def blocked_entry_key(entry: str) -> str:
    """An entry of his blocked senders as compared, so that `@contoso.com` and `contoso.com` are one
    entry in any letter case; the prompt and `mail.primitives.blocking` compare by it alike."""
    return entry.removeprefix("@").casefold()


def blocked_senders_added(command: Command) -> tuple[str, ...] | None:
    """What a `Set-MailboxJunkEmailConfiguration` adds to a mailbox's blocked senders, where it names
    the mailbox as a string, adding them is all it does and each is an address or a domain
    (`blocked_sender_form`); None otherwise. The
    effect table and the prompt both take Mail 55's change by this one test."""
    inputs = command.inputs()
    # The mailbox must be named as a string, so that the prompt can show which one changes.
    if inputs.keys() != {"Identity", "BlockedSendersAndDomains"} or not isinstance(
        inputs["Identity"], str
    ):
        return None
    change = _dict(inputs["BlockedSendersAndDomains"])
    if change is None or change.keys() != {"Add"}:
        return None
    added = _list(change["Add"])
    if not added:
        return None
    entries = tuple(each for each in added if isinstance(each, str))
    if len(entries) != len(added) or None in map(blocked_sender_form, entries):
        return None
    return entries


@dataclass(frozen=True)
class _JunkNow:
    """What the prompt, and so the approval, takes from his junk settings read before the call."""

    blocked: tuple[str, ...]
    enabled: bool


def _sender_block_prompt(call: Call) -> Prompt:
    """Raises `PromptNotBuilt` without his junk settings read as they are, for a change that is not
    an addition of addresses or domains, or for a mailbox named by a `_blank` value (`_needed`)."""
    added = blocked_senders_added(call.command)
    if added is None:
        raise PromptNotBuilt("a sender is blocked only with each address or domain named")
    mailbox = _needed(str(call.command.inputs()["Identity"]), "the mailbox's name")
    now = _junk_now(call)
    after = list(now.blocked)
    for each in added:
        if blocked_entry_key(each) not in {blocked_entry_key(kept) for kept in after}:
            after.append(each)
    fields = (
        Field("Action", ("Block a sender",)),
        Field("Mailbox", (_shown_plain(mailbox),)),
        Field("Blocks", tuple(_shown_plain(_what_it_blocks(each)) for each in added)),
        # A blank entry of his is left out; "None" is said only of a list with no entry.
        Field("Blocked senders now", _shown_entries(now.blocked) or ("None",) * (not now.blocked)),
        Field("Blocked senders after", _shown_entries(after)),
        Field("Mail it catches", tuple(_shown_plain(_mail_caught(each)) for each in added)),
        Field("Junk mail filter", ("On" if now.enabled else "Off",)),
    )
    return Prompt(
        PromptKind.OTHER, _filled(fields), heads_up=(_BLOCK_ACTS,), description=call.description
    )


def _shown_entries(entries: Sequence[str]) -> tuple[str, ...]:
    """His blocked senders as the prompt shows them, a `_blank` entry left out: the lists say how
    his settings stand, and the senders he adds are shown without it."""
    return tuple(_shown_plain(each) for each in entries if not _blank(each))


def _junk_now(call: Call) -> _JunkNow:
    """His blocked senders and his filter's state, from the read of the same mailbox's settings."""
    before, read = call.sole_before(), call.sole_read()
    if (
        before is None
        or read is None
        or (before.route, before.name) != _READS_JUNK_SETTINGS
        or before.inputs().get("Identity") != call.command.inputs().get("Identity")
    ):
        raise PromptNotBuilt("a sender is blocked only with his blocked senders read first")
    try:
        answer = json.loads(read)
    except (ValueError, RecursionError) as error:
        raise PromptNotBuilt("his junk settings read before the call cannot be read") from error
    objects = _list(answer)
    found = _dict(objects[0]) if objects is not None and len(objects) == 1 else None
    held = (found or {}).get("BlockedSendersAndDomains", ())
    # Exchange may answer an empty list as null (meta's E4.5 review, item 5).
    blocked = [] if found is not None and held is None else _list(held)
    enabled = (found or {}).get("Enabled")
    if blocked is None or not isinstance(enabled, bool):
        raise PromptNotBuilt("his junk settings read before the call are not one mailbox's")
    if not all(isinstance(each, str) for each in blocked):
        raise PromptNotBuilt("his blocked senders read before the call are not addresses")
    return _JunkNow(tuple(cast("list[str]", blocked)), enabled)


def _what_it_blocks(blocked: str) -> str:
    if blocked_sender_form(blocked) == "address":
        return f"{blocked}, this one address"
    return f"{blocked}, every address at this domain"


def _mail_caught(blocked: str) -> str:
    one = blocked_sender_form(blocked) == "address"
    sender = blocked if one else f"any address at {blocked}"
    return f"Mail from {sender}, which Outlook moves to Junk Email"


def _his_zone(name: str) -> ZoneInfo:
    if not ZONE.fullmatch(name):
        raise PromptNotBuilt("his mailbox's zone is not an IANA zone name")
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise PromptNotBuilt("his mailbox's zone is not known") from error


def replies_options(command: Command) -> dict[str, str]:
    """`mailbox oof set`'s options, each with its value; a switch has an empty one."""
    stripped = without_his_zone(command)
    if stripped is None:
        raise PromptNotBuilt("the zone the call names is not a zone name")
    given: dict[str, str] = {}
    arguments = iter(stripped.arguments)
    for option in arguments:
        if option in given:
            raise PromptNotBuilt(f"{option} is given twice")
        if option in _REPLIES_SWITCHES:
            given[option] = ""
        elif option in _REPLIES_VALUED:
            value = next(arguments, None)
            if value is None:
                raise PromptNotBuilt(f"{option} has no value")
            given[option] = value
        else:
            raise PromptNotBuilt(f"the prompt cannot show {_plain(option)!r}")
    return given


def _replies_now_fields(now: RepliesNow, zone: ZoneInfo) -> list[Field]:
    if now.status == "disabled":
        return [Field("Now", ("Off",))]
    if now.status == "alwaysEnabled":
        shown = "On"
    elif now.status == "scheduled":
        shown = _schedule_shown(now.start, now.end, zone)
    else:
        raise PromptNotBuilt(
            "his replies as they are have a status Graph does not give"
        )
    if now.external not in _OUTSIDE:
        raise PromptNotBuilt("who outside gets a reply now is not known")
    fields = [
        Field("Now", (_shown_plain(shown),)),
        Field("Reply inside now", (Text(now.message),) if now.message else ()),
        Field("Outside now", (_OUTSIDE[now.external],)),
    ]
    if now.external != "none" and now.external_message:
        fields.append(Field("Reply outside now", (Text(now.external_message),)))
    return fields


def _schedule_shown(start: str | None, end: str | None, zone: ZoneInfo) -> str:
    """Raises `PromptNotBuilt` for a schedule without both times, or a time without its offset,
    which mgraphctl would read in its own zone (`mgraphctl.G47`)."""
    if start is None or end is None:
        raise PromptNotBuilt("a schedule is shown only with its start and its end")
    begins, ends = _offset_time(start), _offset_time(end)
    zone_name = zone.key
    return (
        f"On a schedule, {begins.astimezone(zone):%Y-%m-%d %H:%M} to"
        f" {ends.astimezone(zone):%Y-%m-%d %H:%M}, {zone_name}"
    )


def _offset_time(value: str) -> datetime:
    try:
        time = datetime.fromisoformat(value)
    except ValueError as error:
        raise PromptNotBuilt("a time of the schedule is not a time") from error
    if time.utcoffset() is None:
        raise PromptNotBuilt("a time of the schedule is given without its offset")
    return time


# What a calendar's delete and a change to who has access show from the read before the call
# (calendar design, Data; calendar spec R-375, R-377; E5.1b task 6, gap 1).

_CALENDAR_EVENTS = (Route.SOFTERIA, "list-specific-calendar-events")
_WHO_HAS_ACCESS = (Route.SOFTERIA, "list-my-calendar-permissions")
_READ_FIRST: dict[tuple[Route, str], tuple[Route, str]] = {
    (Route.SOFTERIA, "delete-calendar"): _CALENDAR_EVENTS,
    (Route.SOFTERIA, "update-my-calendar-permission"): _WHO_HAS_ACCESS,
    (Route.SOFTERIA, "delete-my-calendar-permission"): _WHO_HAS_ACCESS,
}
"""Each command whose prompt shows what `submit` read before it, with the read it must be."""


def _from_read(
    call: Call, *, carried_names: bool = True
) -> tuple[tuple[Field, ...], tuple[str, ...]]:
    """The fields and heads-ups a command of `_READ_FIRST` shows from its read; none for any other.
    With `carried_names` False, a share with no address shows no person.
    Raises `PromptNotBuilt` where the read is missing, of another item, or not the list it names."""
    key = (call.command.route, call.command.name)
    wanted = _READ_FIRST.get(key)
    if wanted is None:
        return (), ()
    before, read = call.sole_before(), call.sole_read()
    if before is None or read is None or (before.route, before.name) != wanted:
        raise PromptNotBuilt(
            f"{call.command.name} is shown with what it acts on, read first"
        )
    try:
        inputs, read_inputs, listing = (
            call.command.inputs(),
            before.inputs(),
            json.loads(read),
        )
    except (ValueError, AttributeError, RecursionError) as error:
        raise PromptNotBuilt(
            "the read before the call is not the list it names"
        ) from error
    listed = _list((_dict(listing) or {}).get("value"))
    entries = [_dict(each) for each in listed or []]
    if listed is None or None in entries:
        raise PromptNotBuilt("the read before the call is not the list it names")
    found = [entry for entry in entries if entry is not None]
    # Only the read as its primitive builds it: a filter or a page size would narrow the list.
    if wanted == _CALENDAR_EVENTS:
        if read_inputs != {
            "calendarId": inputs.get("calendarId"),
            "fetchAllPages": True,
        }:
            raise PromptNotBuilt(
                "the events read are not all of the calendar's the call deletes"
            )
        # Whole only where marked so: no `_meta`, or an object whose `result_has_more` is absent or
        # exactly false, as `writes.holds_calendar` reads it; any other value says nothing, and the
        # count is shown as not whole (the pattern of lane-h's security review of E6.4, fault 12).
        meta = (_dict(listing) or {}).get("_meta", {})
        whole = isinstance(meta, dict) and cast(
            "dict[str, object]", meta
        ).get("result_has_more", False) is False
        if whole and "@odata.nextLink" in (_dict(listing) or {}):
            raise PromptNotBuilt(
                "the list of the calendar's events stopped before its end unmarked"
            )
        return _calendar_contents(found, whole=whole)
    if read_inputs != {"fetchAllPages": True}:
        raise PromptNotBuilt("the read is not the whole list of who has access")
    permission = inputs.get("calendarPermissionId")
    held = _access_held(found, permission, carried_names=carried_names)
    return (*held, *_access_given(inputs)), ()


def _access_given(inputs: dict[str, Any]) -> tuple[Field, ...]:
    """The access a change of a share gives, as the call sends it (project R-87); none for a
    removal, which sends no role."""
    if "body" not in inputs:
        return ()
    role = (_dict(inputs["body"]) or {}).get("role")
    if not isinstance(role, str) or _blank(role):
        raise PromptNotBuilt("the change of access does not say the access it gives")
    return (Field("Access given", (_shown_plain(role),)),)


def _calendar_contents(
    events: list[dict[str, Any]], *, whole: bool
) -> tuple[tuple[Field, ...], tuple[str, ...]]:
    """softeria's list of a calendar's events gives a repeating event once (`actions.C4`)."""
    count = (
        str(len(events))
        if whole
        else f"at least {len(events)}: the list stopped before its end"
    )
    meetings = 0
    for event in events:
        if event.get("isOrganizer") is not True:
            continue
        people = _people(event.get("attendees"))
        if people is None:
            raise PromptNotBuilt(
                "an event of his in the calendar does not say who is on it"
            )
        meetings += bool(people)
    # Fixed, not a `HeadsUp` he can turn off: calendar spec R-375 has the approval itself say it,
    # and the settings appendix's list of heads-ups (project R-248) does not hold it.
    heads_up = (
        (
            (
                f"{meetings} meeting{'s' if meetings != 1 else ''} you organise in this calendar"
                f" {'have' if meetings != 1 else 'has'} attendees, and none of them is told it is"
                " deleted."
            ),
        )
        if meetings
        else ()
    )
    return (Field("Events in it", (count,)),), heads_up


def _access_held(
    permissions: list[dict[str, Any]], permission: object, *, carried_names: bool
) -> tuple[Field, ...]:
    for held in permissions:
        if held.get("id") == permission:
            address, name = (_inner(held, "emailAddress", key) for key in ("address", "name"))
            role = held.get("role")
            if (address is None and name is None) or not isinstance(role, str):
                break
            # A blank address is none, so the person is named by the name where there is one.
            unaddressed = address is None or _blank(address)
            person = _needed(
                (name or "") if unaddressed else cast("str", address),
                "the address and the name of the person whose access changes",
                plural=True,
            )
            access = Field("Access now", () if _blank(role) else (_shown_plain(role),))
            if not carried_names and unaddressed:
                return (access,)
            # A name quoted, as the people lines quote one (fix 2 of lane-a's review of fdaea0fb).
            shown = _quoted(person) if unaddressed else _shown_plain(person)
            return Field("Person", (shown,)), access
    raise PromptNotBuilt(
        "who has access, as read, does not list the share the call changes"
    )


def covered_read(call: Call) -> object:
    """What an approval covers of the answer to the call's read before it (gate design, "Data"):
    only what the effect (`writes.effects.effect_after_read`) and the prompt take from it, in the
    form they use it. A field they take only under a condition is covered whenever it is there.

    The one place that says which read fields are covered: `_taken_from_event` for an event, which
    the event's prompt reads it through, `_from_read`'s own fields for a list, and
    `lookup_prompts.lookup_covered` for a category delete and an override change. A field the effect
    or a prompt comes to take is added there. An answer that cannot be read so is covered whole,
    which only asks him again."""
    if not call.read:
        return None
    from stevens_assistant.gate import rule_prompts

    if rule_prompts.is_rule_change(call):
        try:
            return rule_prompts.rule_covered(call)
        except (PromptNotBuilt, RecursionError):
            return list(call.read)
    read = call.sole_read()
    if read is None:
        return list(call.read)
    from stevens_assistant.gate import lookup_prompts

    key = (call.command.route, call.command.name)
    try:
        if lookup_prompts.kind_of(call) is not None:
            return lookup_prompts.lookup_covered(call)
        if key in _READ_FIRST:
            fields, heads_up = _from_read(call)
            return [[(field.name, field.values) for field in fields], heads_up]
        if (key in _ON_AN_EVENT or _removed_by(call.command)) and reads_the_named_event(
            call
        ):
            return _taken_from_event(_event_read(read))
        if key == _BLOCKS_A_SENDER:
            now = _junk_now(call)
            return [list(now.blocked), now.enabled]
    except (PromptNotBuilt, RecursionError):
        pass
    return read


class HeadsUpValues(Protocol):
    """What `heads_ups_turned_off` reads of core's settings reader, `settings.Current`."""

    def heads_up_on(self, name: str) -> bool: ...


def heads_ups_turned_off(values: HeadsUpValues) -> frozenset[HeadsUp]:
    """The heads-ups his settings turn off, each named in them as its member's name in kebab case
    (project R-248)."""
    return frozenset(kind for kind in HeadsUp if not values.heads_up_on(heads_up_name(kind)))


def heads_up_name(kind: HeadsUp) -> str:
    """The name his settings give the heads-up: its member's name in kebab case (project R-248)."""
    return kind.name.lower().replace("_", "-")


def build_setting_prompt(
    marked: NeedsConfirmation[Setting] | NeedsConfirmation[NamedValue],
) -> Prompt:
    """FR-72's prompt for a change `settings.propose` marked, built from its fields alone: R-95's
    list, what is added and the setting's sentences as it will stand, each of the setting as
    `settings.changes.confirm` will store it (`as_confirmed`). No setting deletes for good
    without asking until approvals R-159's path is built (`settings.changes.check_change` refuses
    one), so no prompt carries R-159's warning yet.

    An offer (assistant FR-78) comes here too, since every offer waits for his confirmation. One that
    widens gated work done without asking is made as FR-72's prompt (confirmation R-149); any other
    is headed as an offer and shows the setting as it would stand (dashboard R-233)."""
    change = marked.change
    if isinstance(change, NamedValue):
        assert marked.current is None or isinstance(marked.current, NamedValue)
        widens = needs_prompt(marked.current, change)
        fields = _named_value_fields(change, marked.current, widens=widens)
        if not widens:
            return Prompt(
                PromptKind.SETTING, _filled(fields), heading=OFFER_HEADING, can_put_off=False
            )
    else:
        assert marked.current is None or isinstance(marked.current, Setting)
        if not needs_prompt(marked.current, change):
            return _offer_prompt(change)
        # What he approves is what `confirm` stores: a member a return brought back marked
        # waiting is in force once he approves (Q-188), so it is shown so.
        change = as_confirmed(
            NeedsConfirmation(change, marked.route, marked.current, marked.added)
        )
        fields = _setting_fields(change)
    # What is added and how it will stand, whether or not a value is stored (R-95, R-233).
    fields += (Field("Added", tuple(_plain(line) for line in marked.added)),)
    if isinstance(change, Setting):
        stand = tuple(_plain(line.text) for line in sentences(change).lines)
        fields += (Field("As it will stand", stand),)
    return Prompt(
        PromptKind.SETTING, _filled(fields), heading=SETTING_HEADING, can_put_off=False
    )


def build_update_prompt(ask: UpdateAsk) -> Prompt:
    """FR-72's prompt for what an update of the product would let be done without asking, built
    from the fields the gate keeps (confirmation R-151 to R-153): the kind of action, the update
    that brought it, each member, what the update changed (or, for the members it left alike, that
    nothing about what each does, where it puts items or whom it reaches changed), each setting as
    it will stand, and what doing without asking means. A removal says which part goes and what it
    held back; a raised limit shows its old and new value."""
    prompt = ask.prompt
    brought = Field("Brought by", (_plain(f"The update {prompt.update_id}"),))
    if prompt.named is not None:
        named = _named_value_fields(prompt.named, ask.named)
        fields = (named[0], brought, *named[1:])
        return Prompt(
            PromptKind.SETTING, _filled(fields), heading=SETTING_HEADING, can_put_off=False
        )
    by_id = {s.id: s for s in ask.settings}
    kinds = tuple(dict.fromkeys(_kind(s.id) for s in ask.settings))
    members = tuple(
        _plain(line) for m in prompt.members for line in _member_lines(by_id[m.setting_id], m)
    )
    changed = prompt.differences or (_NOTHING_CHANGED,)
    standing = tuple(
        _without(s, prompt.members) if prompt.removes else s for s in ask.settings
    )
    removed: tuple[Field, ...] = ()
    if prompt.removes:
        removed = (
            Field(
                "Removed",
                tuple(
                    _plain(line)
                    for m in prompt.members
                    for line in _removed_lines(by_id[m.setting_id], m)
                ),
            ),
        )
    fields = (
        Field("Kind of action", tuple(_plain(k) for k in kinds)),
        brought,
        Field("Settings and parts", members),
        Field("What the update changed", tuple(_plain(line) for line in changed)),
        *removed,
        Field(
            "As it will stand",
            tuple(_plain(line.text) for s in standing for line in sentences(s).lines),
        ),
        Field("Automatic", (_WITHOUT_ASKING,)),
        Field("To undo", (_TO_UNDO,)),
    )
    return Prompt(PromptKind.SETTING, _filled(fields), heading=SETTING_HEADING, can_put_off=False)


_NOTHING_CHANGED = (
    "Nothing about what each does, where it puts items or whom it reaches changed"
)


def _kind(setting_id: str) -> str:
    return kind_name(setting_id)


def _numbered(setting: Setting, part_id: str) -> tuple[int, Part] | None:
    return next(
        ((n, p) for n, p in enumerate(setting.parts, start=1) if p.id == part_id), None
    )


def _member_lines(setting: Setting, member: Member) -> tuple[str, ...]:
    """A member by its setting's kind and its part's number with its conditions, or the setting's
    own items."""
    if member.part_id is None:
        return (f"{_kind(setting.id)}: the setting's own items",)
    found = _numbered(setting, member.part_id)
    if found is None:
        return (f"{_kind(setting.id)}: a part no longer held",)
    number, part = found
    return tuple(f"{_kind(setting.id)}, part {number}: {line}" for line in _scope_lines(part))


def _removed_lines(setting: Setting, member: Member) -> tuple[str, ...]:
    found = None if member.part_id is None else _numbered(setting, member.part_id)
    if found is None:
        return ()
    number, part = found
    return tuple(
        f"Part {number} goes, which held items to {level_name(part.level)}: {line}"
        for line in _scope_lines(part)
    )


def _scope_lines(part: Part) -> tuple[str, ...]:
    """Each condition of the part's scope, or for an empty scope that it covers every item."""
    return tuple(condition_text(c) for c in part.scope) or (_EVERY_ITEM,)


def _without(setting: Setting, members: tuple[Member, ...]) -> Setting:
    """The setting as it will stand once the members' parts are removed."""
    gone = {m.part_id for m in members if m.setting_id == setting.id}
    return replace(setting, parts=tuple(p for p in setting.parts if p.id not in gone))


def _offer_prompt(change: Setting) -> Prompt:
    stand = tuple(_plain(line.text) for line in sentences(change).lines)
    fields = (
        Field("Kind of action", (_plain(kind_name(change.id)),)),
        Field("As it will stand", stand),
    )
    return Prompt(
        PromptKind.SETTING, _filled(fields), heading=OFFER_HEADING, can_put_off=False
    )


OFFER_HEADING = "Offers a setting"
"""The heading of an offer that widens nothing FR-72 covers (assistant FR-78)."""
SETTING_HEADING = "Approves work ahead of time"
"""FR-72's prompt's own heading (confirmation R-95)."""
_WITHOUT_ASKING = "Each action it covers happens without your seeing it first."
_TO_UNDO = "To make it ask you again, or to turn it off, change it in the dashboard's settings."
_NOTHING_MORE = (
    "It is no limit on work done without asking, so nothing more happens without your seeing it"
    " first."
)
_LOWERS = (
    "It lowers a limit on work done without asking, so less happens without your seeing it first."
)
_LEAVES = "It leaves this limit on work done without asking as it is."
_TO_CHANGE_BACK = "To change it back, change it in the dashboard's settings."
_EVERY_ITEM = "every item of this kind"
_ANYONE_INSIDE = "Anyone in your organisation"
_PEOPLE_KINDS = (
    ConditionKind.RECIPIENT,
    ConditionKind.SENDER_ADDRESS,
    ConditionKind.SENDER_DOMAIN,
)


_W = ChangeEffect
EFFECT_WORDS: Mapping[str, tuple[tuple[ChangeEffect, str], ...]] = {
    "reading": ((_W.READ, "reads your items"),),
    "marking-flagging-or-categorising-a-message": (
        (_W.MARK, "marks, flags or categorises messages"),
    ),
    "moving-a-message-or-folder": ((_W.MOVE, "moves messages or folders"),),
    "writing-a-draft": ((_W.DRAFT, "writes drafts"),),
    "importing-items": ((_W.OTHER, "imports items"),),
    "sending-a-message": ((_W.SEND, "sends messages"), (_W.FORWARD, "forwards messages")),
    "moving-to-deleted-items-or-junk": (
        (_W.MOVE, "moves messages to Deleted Items or Junk Email"),
    ),
    "deleting-a-message-for-good": ((_W.DELETE_FOR_GOOD, "deletes messages for good"),),
    "deleting-a-folder-a-category-an-attachment-a-calendar-a-contact-or-a-contact-folder": (
        (
            _W.DELETE,
            "deletes folders, categories, attachments, calendars, contacts or contact folders",
        ),
    ),
    "creating-or-changing-a-meeting-or-forwarding-an-event": (
        (_W.OTHER, "creates or changes meetings"),
        (_W.SEND, "sends their invitations, updates and cancellations"),
        (_W.FORWARD, "forwards events"),
        (_W.DELETE, "cancels meetings"),
    ),
    "answering-an-invitation": (
        (_W.OTHER, "answers invitations"),
        (_W.SEND, "sends your answers"),
        (_W.DELETE, "removes the events you decline"),
    ),
    "sharing-his-calendar-or-changing-who-has-access-to-it": (
        (_W.GRANT_ACCESS, "gives people access to your calendar"),
        (_W.DELETE, "removes people's access to it"),
        (_W.OTHER, "changes how it is shared"),
    ),
    "setting-automatic-replies-or-forwarding": (
        (_W.MAILBOX_FORWARDING, "forwards all your mail by your mailbox's forwarding"),
        (
            _W.SEND,
            "sends automatic replies that reach anyone who writes to you, inside or outside your "
            "organisation",
        ),
    ),
    "creating-a-task": ((_W.OTHER, "creates tasks"),),
    "creating-or-renaming-a-calendar-or-a-contact-folder": (
        (_W.OTHER, "creates or renames calendars or contact folders"),
    ),
    "changing-a-message": ((_W.OTHER, "changes messages"),),
    "changing-how-his-mail-is-sorted-as-it-arrives": (
        (_W.OTHER, "changes how your mail is sorted as it arrives"),
    ),
    "moving-marketing-out-of-the-inbox": (
        (_W.MOVE, "moves marketing, cold pitches and automatic notifications out of your inbox"),
    ),
    "marking-new-mail-by-need": (
        (
            _W.MARK,
            "marks each new message \"Action\" or \"FYI\" by whether it needs something from you",
        ),
    ),
    "preparing-suggestions-unasked": (
        (_W.OTHER, "prepares suggestions for new mail that needs your reply, before you ask"),
    ),
    "creating-moving-or-changing-an-event-that-sends-no-message": (
        (_W.OTHER, "creates, moves or changes events without sending any message"),
    ),
    "deleting-an-event": ((_W.DELETE, "deletes events"), (_W.SEND, "sends their cancellations")),
    "categorising-an-event-by-a-part": ((_W.OTHER, "categorises events"),),
    "recording-a-person": ((_W.OTHER, "records people"),),
    "tagging-a-person": ((_W.OTHER, "tags people"),),
    "adding-a-contact-to-his-outlook-contacts-or-editing-a-contacts-card": (
        (_W.OTHER, "adds contacts to your Outlook contacts or edits contact cards"),
    ),
    "offering-a-contact": ((_W.OTHER, "offers contacts"),),
    "finding-duplicate-contacts": ((_W.OTHER, "finds duplicate contacts"),),
    "merging-contacts": ((_W.OTHER, "merges contacts"),),
    "synopsis": ((_W.OTHER, "writes synopses"),),
    "report-of-a-settings-work": ((_W.OTHER, "reports on a setting's work"),),
}
"""What each effect a row's calls carry does, in plain words, by the row's name and in the order
"What it does" gives them (confirmation R-95). The prompt states only the effects the row carries
in `ROW_EFFECTS`, which `deciding` does whatever the setting's words say, and not those the gate
refuses on every call of the row (`REFUSED_ON_ROW`); a test holds that each of the rest has words
here. A setting-automatic-replies-or-forwarding call that sets automatic replies
sends them to whoever writes to him, so its SEND says so (meta's ruling of 2026-12-22, deciding
R-181)."""
del _W

REFUSED_ON_ROW: Mapping[str, frozenset[ChangeEffect]] = {
    "setting-automatic-replies-or-forwarding": frozenset(
        {ChangeEffect.INBOX_RULE_FORWARD, ChangeEffect.OTHER}
    ),
}
"""The effects a row carries in `ROW_EFFECTS` that the gate's `_check_action` refuses on every call
of the row yet, so that no setting of the row does them, by the row's name. "What it does" has no
words for them. Automatic replies or forwarding: `gate.approvals._replies_or_forwarding` lets
through only automatic replies (a send) and the mailbox's forwarding; no call forwards by an inbox
rule yet, and any other call is refused (fail closed)."""

_OWN_WORDS = "In the setting's own words: "
"""How the setting's or a part's action words are marked after the row's effects: they are not
always his, since an offer (assistant FR-78) and a default bring words he did not write."""

FORWARDS = frozenset(
    {ChangeEffect.FORWARD, ChangeEffect.INBOX_RULE_FORWARD, ChangeEffect.MAILBOX_FORWARDING}
)
"""The effects `deciding._capped` holds to asks where they go outside his organisation or their
recipients are not known (R-181); a test holds them equal to `deciding`'s."""


@dataclass(frozen=True)
class Held:
    """One constraint `deciding._capped` applies, as "Held to asking" and the dashboard's sentences
    word it (dashboard R-227)."""

    words: str
    effects: frozenset[ChangeEffect] | None
    """The effects it holds; None for R-172's, which holds gated work by sender, whatever it does."""
    warning: bool = False


HELD = (
    Held("a deletion for good", frozenset({ChangeEffect.DELETE_FOR_GOOD}), warning=True),
    Held("granting access", frozenset({ChangeEffect.GRANT_ACCESS})),
    Held("forwarding outside your organisation", FORWARDS),
    Held("a send, reply or forward to an address no part names", SENDS),
    Held("gated work whose sender is not verified", None),
)
"""The constraints that ask him at most, in the order the sentences give them: each effect in
`ASKS_ALWAYS`, `SENDS` and `FORWARDS`, then R-172's. `settings/constraints.toml`, which the
sentences read, is held equal to this table and `ROW_EFFECTS` by a test."""
_HELD_PREFIX = HELD_PREFIX


def _what_it_does(setting: Setting, words: Iterable[str]) -> tuple[str, ...]:
    """The row's effects in plain words as one sentence, then each action's own words, marked."""
    carried = ROW_EFFECTS.get(setting.id, frozenset()) - REFUSED_ON_ROW.get(setting.id, frozenset())
    phrases = [p for e, p in EFFECT_WORDS.get(setting.id, ()) if e in carried]
    lines = [_own_words(w) for w in words]
    if not phrases:
        return tuple(lines)
    said = phrases[0] if len(phrases) == 1 else f"{', '.join(phrases[:-1])} and {phrases[-1]}"
    return (f"{said[:1].upper()}{said[1:]}", *lines)


def _own_words(words: str) -> str:
    return f"{_OWN_WORDS}{words}"


def _held_lines(setting: Setting, acting: list[tuple[int, Part]]) -> tuple[str, ...]:
    """Each constraint that holds some of the work done without asking to asks, built from the row's
    effects as `deciding._capped` applies them (`HELD`), never from the setting's words. R-172's
    holds each acting part scoped by sender, on a gated row, and ends where an acting part with no
    sender condition also covers the item, since `deciding._capped` does an item under any part
    holding it that is not by sender (`held_by_sender` names those parts). A row whose work is held
    in its own way says so in its own words (`_ROW_HELD_WORDS`)."""
    carried = ROW_EFFECTS.get(setting.id, frozenset()) - REFUSED_ON_ROW.get(setting.id, frozenset())
    lines: list[str] = []
    for held in HELD:
        warning = ", with a warning" if held.warning else ""
        text = _ROW_HELD_WORDS.get(
            (setting.id, held.words), f"{held.words} stays at {level_name(Level.ASKS)}{warning}."
        )
        if held.effects is None:
            if setting.gated:
                ending = [n for n, p in acting if not by_sender(p)]
                lines += [
                    f"{_HELD_PREFIX}in part {number}, {held_by_sender(text, ending)}"
                    for number, part in acting
                    if by_sender(part)
                ]
        elif carried & held.effects:
            lines.append(f"{_HELD_PREFIX}{text}")
    return tuple(lines)


_ROW_HELD_WORDS: Mapping[tuple[str, str], str] = {
    ("setting-automatic-replies-or-forwarding", "forwarding outside your organisation"): (
        "forwarding outside your organisation stays at ask first, and so does clearing your "
        "mailbox's forwarding."
    ),
    ("setting-automatic-replies-or-forwarding", "a send, reply or forward to an address no part names"): (
        "automatic replies stay at ask first: they go to whoever writes to you, whatever a part names."
    ),
}
"""A constraint of `HELD` in a row's own words, by the row's name and the constraint's words, where
the general words would say less than the row does; `settings/constraints.toml` gives the
dashboard's sentences the same words (`row_words`), and a test holds the two equal. Automatic
replies or forwarding (`gate.approvals._replies_or_forwarding`): the one send a call makes is
automatic replies, to whoever writes to him, so it always asks; a call that clears the mailbox's
forwarding reaches no address, and a forward whose recipients are not known asks (deciding R-181)."""

_UNNAMED_SENDS = frozenset({"setting-automatic-replies-or-forwarding"})
"""The rows whose one send reaches no address a part can name, so that it always asks, and whose
forwards reach a named address without asking only inside his organisation (R-181, R-182):
automatic replies go to whoever writes to him (`gate.approvals._replies_or_forwarding`)."""


def _reaches_named(row: str) -> bool:
    """Whether some call of the row's work can reach an address an acting part names
    (`reaches_people`), leaving out a row whose one send is to no one a part can name and whose
    forwards reach a named address only where R-181 lets any address of his organisation be
    reached, which "Anyone in your organisation" already says (`_UNNAMED_SENDS`)."""
    return reaches_people(row) and row not in _UNNAMED_SENDS


def _setting_fields(setting: Setting) -> tuple[Field, ...]:
    """R-95's list, from the setting's fields and its parts' own values. Each field shows all the
    work done without asking, judged as `deciding` judges it, and nothing else: the setting's own
    items where its level is "done" and it is not waiting for an update's confirmation, and each
    part at "done" that is neither waiting nor inside a stricter part (both of which ask), leaving
    out work R-100's constraints hold wholly to asks (`setting_acts`, `acts`). Where the setting's
    own items are done, every part held stricter is shown as an exception.

    The people it can reach are only those the acting parts name, and only for work whose row's
    calls send, forward or grant access (`_reaches_named`): a move scoped by sender reaches no one,
    and on automatic replies or forwarding a named address is reached without asking only where it
    is in his organisation, which "Anyone in your organisation" says.
    Work that forwards by an inbox rule or the mailbox's forwarding reaches anyone in his
    organisation too, which R-181 does not hold to asks (`reaches_anyone_inside`).
    "What it does" states the row's effects in plain words first (`EFFECT_WORDS`), since `deciding`
    does the row's work whatever the setting's words say, then those words, marked as the
    setting's own. "Held to asking" names each constraint `deciding._capped` applies to the row's
    effects (`HELD`), in the words the setting's sentences use (dashboard R-227)."""
    own = setting_acts(setting)
    numbered = list(enumerate(setting.parts, start=1))
    acting = [(n, p) for n, p in numbered if acts(p, setting)]
    actions: dict[str, None] = dict.fromkeys(
        [*([setting.action] if own else []), *(p.action or setting.action for _, p in acting)]
    )
    places = dict.fromkeys(
        d
        for d in (
            *([setting.destination] if own else []),
            *(p.destination or setting.destination for _, p in acting),
        )
        if d
    )
    people = dict.fromkeys(
        str(v)
        for _, p in (acting if _reaches_named(setting.id) else [])
        for c in p.scope
        if c.kind in _PEOPLE_KINDS
        for v in c.values
    )
    if (own or acting) and reaches_anyone_inside(setting.id):
        people[_ANYONE_INSIDE] = None
    held = _held_lines(setting, acting) if own or acting else ()
    does = _what_it_does(setting, actions) if own or acting else ()
    if own:
        covers = ["Every item of this kind of work"] + [
            f"Except part {number}, {held_level(p)}: {line}"
            for number, p in numbered
            if held_level(p) is not Level.DONE
            for line in _scope_lines(p)
        ]
    else:
        covers = [f"Part {number}: {line}" for number, p in acting for line in _scope_lines(p)]
    reach = (
        "items already on his account too"
        if setting.reach is Reach.EXISTING_TOO
        else "new items only"
    )
    return (
        Field("Kind of action", (_plain(kind_name(setting.id)),)),
        Field("What it does", tuple(_plain(a) for a in does)),
        Field("Where items go", tuple(_plain(d) for d in places)),
        Field("People it can reach", tuple(_plain(p) for p in people)),
        Field("Covers", tuple(_plain(c) for c in covers)),
        Field("Reaches", (reach,)),
        Field("Automatic", (_WITHOUT_ASKING,)),
        Field("Held to asking", tuple(_plain(line) for line in held)),
        Field("To undo", (_TO_UNDO,)),
    )


def _named_value_fields(
    value: NamedValue, current: NamedValue | None, *, widens: bool = True
) -> tuple[Field, ...]:
    """A named value's change, from the value as it stands: the stored one, else its first
    default, as the chains read an unstored value. The without-asking line only where the change
    lets more be done without asking; any other change says what it does instead (R-95)."""
    before = current or _first_default(value.id)
    was = "" if before is None else f" from {_named_text(before)}"
    if widens:
        without, undo = _WITHOUT_ASKING, _TO_UNDO
    else:
        without, undo = _not_widening(value, before), _TO_CHANGE_BACK
    return (
        Field("Kind of action", (_plain(name_of(value.id)),)),
        Field("What it does", (_plain(f"Changes it{was} to {_named_text(value)}"),)),
        Field("Automatic", (without,)),
        Field("To undo", (undo,)),
    )


def _first_default(value_id: str) -> NamedValue | None:
    return next((v for v in load_named_values() if v.id == value_id), None)


def _not_widening(value: NamedValue, before: NamedValue | None) -> str:
    """What a change of a named value that widens nothing does to work done without asking."""
    if value.id not in LIMITS_ON_UNASKED_WORK:
        return _NOTHING_MORE
    old, new = None if before is None else before.value, value.value
    if isinstance(old, int) and isinstance(new, int) and new < old:
        return _LOWERS
    return _LEAVES


def _named_text(value: NamedValue) -> str:
    return shown_of(value.id, value.value)


def shown_fields(prompt: Prompt) -> tuple[ShownField, ...]:
    """What he was shown, as the record keeps it (project R-124): a prompt's own heading first,
    as code wrote it."""
    fields = prompt.fields
    if prompt.heading is not None:
        fields = (Field(HEADING, (prompt.heading,)), *fields)
    if prompt.description is not None:
        fields += (Field(DESCRIPTION, (Text(prompt.description),)),)
    if prompt.choices:
        fields += (Field(CHOICES, prompt.choices),)
    return tuple(
        ShownField(field.name, tuple(_recorded(value) for value in field.values))
        for field in fields
    )


HIDDEN_TEXT_LINE = (
    "This message also holds text you would not see on opening it, and that text goes to the"
    " recipients too. The text shown leaves it out."
)
"""Said where an HTML body holds text he would not see (meta's ruling of 2026-12-22 on a draft's
HTML in the approval prompt, after project R-248)."""

DELETED_DRAFT_HIDDEN_TEXT_LINE = (
    "This draft also holds text you would not see on opening it. The text shown leaves it out."
)
"""`HIDDEN_TEXT_LINE` on the prompt of a draft's delete, where nothing goes to the recipients
(meta's review of lane-k/e65-read-arrival, 2026-12-22, choice 1)."""

UNCHECKED_LINE = (
    "This message is formatted, and could not be shown as text. Its text below is the formatted"
    " source, as it will be sent."
)
"""Said where an HTML body's text cannot be told apart from its hidden text, so its source is shown
(the same ruling)."""

DELETED_DRAFT_UNCHECKED_LINE = (
    "This draft is formatted, and could not be shown as text. Its text below is the formatted"
    " source, as the draft holds it."
)
"""`UNCHECKED_LINE` on the prompt of a draft's delete, where nothing is sent (meta's review of
lane-f/e65-read-arrival-fixes at 84a6b560, fix 1)."""

_DELETED_DRAFT_LINES = {
    HIDDEN_TEXT_LINE: DELETED_DRAFT_HIDDEN_TEXT_LINE,
    UNCHECKED_LINE: DELETED_DRAFT_UNCHECKED_LINE,
}
"""Each line a message's body gives, as a draft's delete says it."""


def _message_shown(
    message: Message, command: Command, zone: str | None
) -> tuple[tuple[Field, ...], tuple[str, ...]]:
    """The message's fields, and the line its body needs, if any. A plain body is shown as it is. An
    HTML body is shown as the text he would see, which `arrivals` reads from the body that is sent,
    the body itself unchanged, with `HIDDEN_TEXT_LINE` where it holds text he would not see; where
    that text cannot be read, as its source under `UNCHECKED_LINE`. The quoted part, which is HTML
    with the body, is read the same way, and each line is said once for the two."""
    if message.body_type != "html":
        return _message_fields(message, message.text, message.quoted, command, zone), ()
    text, text_line = _html_shown(message.text)
    quoted, quoted_line = _html_shown(message.quoted) if message.quoted else ("", None)
    lines = tuple(
        line for line in (UNCHECKED_LINE, HIDDEN_TEXT_LINE) if line in (text_line, quoted_line)
    )
    return _message_fields(message, text, quoted, command, zone), lines


def _html_shown(html: str) -> tuple[str, str | None]:
    """The text of `html` that he would see and the line it needs, if any, as `_message_shown`
    sets."""
    try:
        read = read_visible_html(html)
    except HiddenTextUnchecked:
        return html, UNCHECKED_LINE
    return read.text, HIDDEN_TEXT_LINE if read.hidden else None


def _message_fields(
    message: Message, text: str, quoted: str, command: Command, zone: str | None
) -> tuple[Field, ...]:
    """Where it goes comes before any long text, which could push it out of sight. Reply-to stands
    with it because it sends the answers elsewhere, and the sender because a message sent on
    someone's behalf goes out under another name; the call does not hold his own address, so any
    sender that is set is shown. Importance has a line only where it is not normal, and the body's
    type none, because the text is shown as text whatever its type (the lead's decisions of
    2026-12-22): `text` and `quoted` are what `_message_shown` reads from the body. Goes at is in his zone (`_goes_at`).

    Graph's `sender`, the mailbox that sends it, stands with the From address as "Sent by" where it
    is not the same address, and the receipts it asks for have a line where it asks for any, because
    a receipt tells the recipient's side when he read it (meta's merge review of E4.3, writes half
    item 6). The time before which it is not delivered (Outlook's "Do not deliver before") stands
    with Goes at, in the same zone (rest half item 1).

    A subject that is empty or only U+0020 spaces (`_blank`) is left out. Any other goes out with
    the message, so it is kept, shown as every plain value is (`_shown_plain`)."""
    subject = _shown_plain(message.subject)
    return _filled(
        (
            Field("To", _recipients(message.to)),
            Field("Cc", _recipients(message.cc)),
            Field("Bcc", _recipients(message.bcc)),
            Field("Reply to", _recipients(message.reply_to)),
            Field("Sender", (_shown_plain(message.sender),) if message.sender else ()),
            Field("Sent by", _sent_by(message)),
            Field("Subject", () if _blank(message.subject) else (subject,)),
            Field(
                "Importance",
                () if message.importance == "normal" else (_shown_plain(message.importance),),
            ),
            Field("Receipts", _receipts(message)),
            Field("Goes at", _goes_at(message, command, zone)),
            Field(
                "Not delivered before",
                _goes_at(replace(message, send_at=message.deliver_at), command, zone),
            ),
            Field(
                "Attachments",
                tuple(
                    Attachment(_marked(file.name), file.content)
                    for file in message.attachments
                ),
            ),
            Field("Text", (Text(text),)),
            Field("Quoted text", (Text(quoted),) if quoted else ()),
        )
    )


def _sent_by(message: Message) -> tuple[str, ...]:
    """Graph's `sender`, where it is set and is not the From address, compared without regard to
    case; the prompt is not given his own address, so any other is shown."""
    sent_by = message.sent_by
    if not sent_by or (message.sender and sent_by.casefold() == message.sender.casefold()):
        return ()
    return (_shown_plain(sent_by),)


def _receipts(message: Message) -> tuple[str, ...]:
    return tuple(
        name
        for name, asked in (
            ("Read receipt", message.read_receipt),
            ("Delivery receipt", message.delivery_receipt),
        )
        if asked
    )


def _goes_at(message: Message, command: Command, zone: str | None) -> tuple[str, ...]:
    """When a message waiting to go later goes, in his mailbox's zone with the zone's name, as his
    automatic replies' schedule shows its times (R-210, R-412). The zone is the leading `--tz <zone>`
    of an mgraphctl command, which the send primitive puts there as the calendar calls put theirs;
    where the command carries none, it is `zone`, the call's own (`Call.zone`). Raises
    `PromptNotBuilt` where neither names a zone or the one named is not known, rather than show
    Graph's UTC unlabelled, and for a send time without its offset."""
    if message.send_at is None:
        return ()
    arguments = command.arguments
    if command.route is Route.MGRAPHCTL and arguments[:1] == ("--tz",) and len(arguments) > 1:
        zone = arguments[1]
    if zone is None:
        raise PromptNotBuilt(
            "a message that goes later is shown only in his zone, which the call does not name"
        )
    shown_in = _his_zone(zone)
    try:
        at = datetime.fromisoformat(message.send_at)
    except ValueError as error:
        raise PromptNotBuilt("the message's send time is not a time") from error
    if at.utcoffset() is None:
        raise PromptNotBuilt("the message's send time is given without its offset")
    return (_shown_plain(f"{at.astimezone(shown_in):%Y-%m-%d %H:%M}, {shown_in.key}"),)


def _recipients(addresses: Sequence[str]) -> tuple[str, ...]:
    return tuple(_shown_plain(_needed(each, "a recipient's address")) for each in addresses)


def _plain(value: str) -> str:
    """`value` with each hidden character written as its code, such as [U+202E]."""
    return "".join(_code(character) if _is_hidden(character) else character for character in value)


def _with_codes(value: str) -> str:
    """`value` as it is where it shows something (`_shows_something`); else `value` followed by the
    code of each of its characters but U+0020, such as "\\u0301 [U+0301]" for a combining mark alone,
    which the page shows and which keeps every character he would otherwise not see. Empty or only
    U+0020 spaces, it stays as it is."""
    if _shows_something(value) or not value.strip(" "):
        return value
    return f"{value} " + "".join(_code(character) for character in value if character != " ")


def _shown_plain(value: str) -> str:
    """A plain value as a prompt shows it, by the dashboard's rule for one (`_shows_something`): as
    `_plain` writes it where that shows something, else followed by its codes (`_with_codes`), so
    that he sees what is there. Empty or only U+0020 spaces (`_blank`), it stays so and shows
    nothing: each site leaves it out where the prompt says what he approves without it, or gives it
    the form lane-a ruled on for term 3: a value that names what the call acts on or where it goes
    refuses the call (`_needed`), a name his own data can hold takes a marker (`_marked`), and a
    changed event's blank value sent is shown as what it does (`_BLANK_SENT`, `_category`)."""
    return _with_codes(_plain(value))


def _needed(value: str, what: str, *, plural: bool = False) -> str:
    """`value`, a value that names what the call acts on or where it goes, such as an item's ID or a
    recipient's address. Raises `PromptNotBuilt`, naming the field as `what`, where it is `_blank`:
    the call is malformed, and is refused before any prompt is built (lane-a's ruling 1, term 3)."""
    if _blank(value):
        raise PromptNotBuilt(f"{what} {'are' if plural else 'is'} empty or only spaces")
    return value


def _marked(name: str) -> str:
    """A name his own data can hold, such as a folder's or an attachment's, as a prompt shows it:
    "(empty)" for an empty one and "(spaces: N)" for N U+0020 spaces alone, else `_shown_plain`
    (lane-a's ruling 2 of term 3). A real name equal to a marker is `_quoted`."""
    if not name:
        return "(empty)"
    if _blank(name):
        return f"(spaces: {len(name)})"
    if name == "(empty)" or _SPACES_MARKER.fullmatch(name):
        return _quoted(name)
    return _shown_plain(name)


_SPACES_MARKER = re.compile(r"\(spaces: [0-9]+\)")


def _quoted(value: str) -> str:
    """A real value shown quoted, as the people lines quote a name, where it equals a form lane-a
    ruled on for a blank one, so that it is not read as that form (fix 1 of lane-a's review of
    fdaea0fb); also a person's name, so that one like an address is not read as one (fix 2)."""
    return _shown_plain(_json(value))


_NAMELESS_CATEGORY = "A category with no name"

_ALL_CATEGORIES_REMOVED = "Every category is removed"
"""The words `_from_before` shows in Categories where the call takes every category off."""


def _category(name: str) -> str:
    """A category the call sends, as a prompt shows it: a `_blank` one, which Outlook keeps as a
    tag, as `_NAMELESS_CATEGORY` beside the others (lane-a's rulings 3 and 4 of term 3); a real one
    equal to it or to `_ALL_CATEGORIES_REMOVED` `_quoted`."""
    if _blank(name):
        return _NAMELESS_CATEGORY
    if name in (_NAMELESS_CATEGORY, _ALL_CATEGORIES_REMOVED):
        return _quoted(name)
    return _shown_plain(name)


def _blank(value: str) -> bool:
    """Empty or only U+0020 spaces: the one value `_shown_plain` cannot make show something."""
    return not value.strip(" ")


def _code(character: str) -> str:
    return f"[U+{ord(character):04X}]"


_BLANKS = {"\u2800", "\U0001d159", "\U00016fe4", "\U00013441", "\U00013442"}
"""`BLANKS` in `edge_dashboard/page/frame.ts`: the blank braille pattern, the null notehead, the
Khitan filler and the Egyptian full and half blanks, which no category below holds."""

_SHOWS_NOTHING_CATEGORIES = {"Cc", "Cf", "Zs", "Zl", "Zp", "Cn"}
"""The categories of `SHOWS_NOTHING` in `frame.ts` (`\\p{Cc}`, `\\p{Cf}`, `\\p{Z}`), and Cn, a code
point Python's Unicode does not know. Python (Unicode 15.1) is older than the page's (17), so a
character it does not know may be a combining mark or a format character to the page; counted as
showing nothing, it gets its codes, and the page shows those. Cn also holds the default-ignorable
code points no character is assigned to, such as U+2065, U+FFF0 to U+FFF8 and U+E0000."""


def _shows_something(value: str) -> bool:
    """Whether `value` shows anything where it stands, the rule by which the dashboard shows a plain
    value: a Python copy of `showsSomething` in `edge_dashboard/page/frame.ts`, which refuses a text
    made only of characters of `SHOWS_NOTHING` and combining marks (`\\p{M}`). `\\p{DI}`, Unicode's
    Default_Ignorable_Code_Point, which `unicodedata` does not hold, is taken as `_plain` takes it:
    the assigned ones outside Cc, Cf and Z are `_HIDDEN`, and the unassigned ones are Cn."""
    return any(
        unicodedata.category(character) not in _SHOWS_NOTHING_CATEGORIES
        and not unicodedata.category(character).startswith("M")
        and character not in _HIDDEN
        and character not in _BLANKS
        for character in value
    )


def _is_hidden(character: str) -> bool:
    return character not in _SHOWN and (
        character in _HIDDEN or unicodedata.category(character) in _HIDDEN_CATEGORIES
    )


def _filled(fields: tuple[Field, ...]) -> tuple[Field, ...]:
    return tuple(field for field in fields if field.values)


def _recorded(value: str | Text | Attachment) -> str | ContentHash:
    match value:
        case Text(words):
            return ContentHash.of(words.encode("utf-8", "surrogatepass"))
        case Attachment(content=content):
            return ContentHash.of(content)
        case _:
            return value


# The event's prompt (E5.1b step 6.3)

_CREATING = {
    (Route.MGRAPHCTL, "calendar create"),
    (Route.SOFTERIA, "create-calendar-event"),
}
"""The commands that make a new event, which has no state before the call."""

_POSITIONALS = {
    (Route.MGRAPHCTL, "calendar update"): 1,
    (Route.MGRAPHCTL, "calendar delete"): 1,
    (Route.MGRAPHCTL, "calendar respond"): 2,
}
"""The mgraphctl commands on an existing event, with how many leading words each takes: the event's
ID, and for `respond` the answer."""

_ON_AN_EVENT = {
    *_POSITIONALS,
    *(
        (Route.SOFTERIA, tool)
        for tool in (
            "update-calendar-event",
            "cancel-calendar-event",
            "forward-calendar-event",
            "snooze-calendar-event-reminder",
            "dismiss-calendar-event-reminder",
            "add-calendar-event-attachment",
        )
    ),
}


_DELETING = {(Route.MGRAPHCTL, "calendar delete")}
_CANCELLING = {(Route.SOFTERIA, "cancel-calendar-event")}

_VALUED = (
    *("--tz", "--subject", "--start", "--end", "--duration", "--attendees", "--optional"),
    *("--body", "--location", "--reminder", "--show-as", "--category", "--calendar"),
    *("--transaction-id", "--comment", "--propose-start", "--propose-end"),
)
_FLAGS = (
    *("--all-day", "--no-all-day", "--teams", "--no-teams", "--html", "--send", "--no-send"),
    *("--dry-run", "--json"),
)
CALENDAR_OPTIONS: Mapping[str, bool] = dict.fromkeys(_VALUED, True) | dict.fromkeys(_FLAGS, False)
"""Each option of mgraphctl's `calendar create`, `update` and `respond`, and its root `--tz`
(mgraphctl G41), with whether it takes a value. The one table of them in `gate`."""

_SHOWN_SWITCHES = {"--teams", "--send", "--no-send", "--json"}

_NO_FIELD = {"--duration", "--show-as"}
"""The options whose value shows under Details; `--duration` shows in Time too."""

_UNSHOWN_SWITCHES = {"--no-teams", "--all-day", "--no-all-day"}
"""The switches of mgraphctl's `calendar update` that change what Link or Time show, which no field
can show."""


_SERIES_TIME_LINE = (
    "Any occurrence of this series that was changed on its own loses those changes: its own time,"
    " subject and attendees."
)
"""Given for a change of a series' time or pattern, because a change of its time removes every
occurrence's own changes (events design, When a step fails; `action-facts.A27`). Said of any such
occurrence, because the read before the call is of the series alone, which does not show them."""

_MAYBE_SERIES_TIME_LINE = (
    "If this event is a series, any occurrence of it that was changed on its own loses those"
    " changes: its own time, subject and attendees."
)
"""`_SERIES_TIME_LINE` for a read whose `type` is none or not one Graph gives, which may be a series
(`ALONE_TYPES`), worded so that it holds whatever the event is (meta's review of 28cc16e7, low 1)."""

_SERIES_ENDING_LINES = {
    True: {
        HeadsUp.DELETING_A_MEETING: (
            "Deleting this series deletes every occurrence of it, including any that was changed on"
            " its own to add people."
        ),
        HeadsUp.CANCELLING_A_MEETING: (
            "Cancelling this series cancels every occurrence of it, including any that was changed"
            " on its own to add people."
        ),
    },
    False: {
        HeadsUp.DELETING_A_MEETING: (
            "If this event is a series, deleting it deletes every occurrence of it, including any"
            " that was changed on its own to add people."
        ),
        HeadsUp.CANCELLING_A_MEETING: (
            "If this event is a series, cancelling it cancels every occurrence of it, including any"
            " that was changed on its own to add people."
        ),
    },
}
"""Given for a delete or cancel of an event he organises with no one on it whose `type` is not one
of `ALONE_TYPES`, as `writes.effects._kind_read` reads it, so a series or what may be one: an
occurrence changed on its own may have people on it, and the read before the call is of the series
alone, which does not show them. Keyed by whether the read shows a series, then by the heads-up
that turns the line off; a read whose `type` is none or not one Graph gives gets the "If this event
is a series" form (meta's reviews of 28cc16e7, lows 1 and 2). The line says only what the call asks
Exchange to do, and nothing of what those people receive: what their mail shows is outside the
product (Aaron, 2026-12-24, through meta; Stevens project, calendar open questions, Q-186)."""

_FORWARD_ALONE_LINE = (
    "No one else is on this event, so each person receives only its subject: not your comment or"
    " the event's details. Inviting them gives them the event."
)
"""Given for a forward of an event with no attendees, because Exchange delivers it as a plain
message with an empty body (events design, When a step fails; test T89). A fact of the event, so no
setting turns it off."""

_FORWARD_MAYBE_ALONE_LINE = (
    "If no one else is on this event, each person receives only its subject: not your comment or"
    " the event's details."
)
"""The same, for a forward whose event was read with no list of attendees, so it may have none."""

_TEAMS_LINK = "A Teams meeting link is made for it"
_REMOVED = "Removed, each sent a cancellation"

_PATTERN_WORDS = {
    "daily": "daily",
    "weekly": "weekly",
    "absoluteMonthly": "monthly",
    "relativeMonthly": "monthly",
    "absoluteYearly": "yearly",
    "relativeYearly": "yearly",
}

_ORDER = (
    "Instead",
    "Action",
    "Event",
    "Calendar",
    "Organiser",
    "Answer",
    "Attendees",
    _REMOVED,
    "Forwarded to",
    "Subject",
    "Time",
    "Proposed time",
    "Recurrence",
    "Place",
    "Link",
    "Reminder",
    "Categories",
    "Snoozed to",
    "Attachments",
    "Attachment removed",
    "Details",
    "Text",
)
"""What is done in place of what he asked first, then where it goes and to whom before any long
text, which could push it out of sight."""

type _Value = str | Text | Attachment
type _Person = tuple[str, str, str | None]
"""An attendee's address, type (required, optional or resource) and name where the call sends
one."""


class _Shown:
    """The fields as they are read, with the people the call leaves where it sets them."""

    def __init__(self, carried_names: bool = True) -> None:
        self.values: dict[str, list[_Value]] = {}
        self.carried_names = carried_names
        """Whether a person is shown with the name the action carries (`build_prompt`)."""
        self.people: list[_Person] | None = None
        self.clears_categories = False
        """Whether the call takes every category off an existing event."""

    def put(self, name: str, *values: _Value) -> None:
        self.values.setdefault(name, []).extend(values)

    def set(self, name: str, value: _Value) -> None:
        """Fills a field of one value. Raises `PromptNotBuilt` where a part of the call has already
        filled it, because the second would hide the first, and both are sent."""
        if name in self.values:
            raise PromptNotBuilt(f"two parts of the call set the field {name}")
        self.values[name] = [value]

    def detail(self, text: str) -> None:
        self.put("Details", Text(_plain(text)))

    def person(self, address: str, kind: str) -> None:
        if self.people is None:
            self.people = []
        self.people.append((address, kind, None))


def event_prompt(
    call: Call,
    before: str | None,
    *,
    turned_off: frozenset[HeadsUp] = frozenset(),
    carried_names: bool = True,
) -> Prompt:
    """The prompt of a call that makes, changes, answers or removes an event: each field read from
    the call's own command, and what the command leaves as it was from `before`, the event as
    `submit` read it before the call (mgraphctl's `calendar get --json`, or for C24 its `api GET`
    of the event with its files, of the same shape). Every argument it does not
    name shows under Details. Raises `PromptNotBuilt` where the command is no event write, or a call
    on an existing event comes without the event as read, or with something that is no event, or
    where the event, the calendar or a person is named by a `_blank` value (`_needed`). With
    `carried_names` False, people are shown without the names the call carries."""
    key = (call.command.route, call.command.name)
    removed = _removed_by(call.command)
    on_an_event = key in _ON_AN_EVENT or removed is not None
    if key not in _CREATING and not on_an_event:
        raise PromptNotBuilt(f"{call.command.name} is not a write to an event")
    event: _Taken | None = None
    if on_an_event:
        if before is None:
            raise PromptNotBuilt(
                "a change to an event is shown with the event as it stands"
            )
        event = _taken_from_event(_event_read(before))
    shown = _Shown(carried_names)
    if call.instead_of is not None:
        shown.put("Instead", _shown_plain(call.instead_of))
    shown.put("Action", _shown_plain(f"{call.command.route} {call.command.name}"))
    if removed is not None:
        shown.put("Event", _shown_plain(removed[0]))
    elif call.command.route is Route.MGRAPHCTL:
        _from_options(call.command, shown, on_an_event=on_an_event)
    else:
        _from_inputs(call.command, shown, on_an_event=on_an_event)
    # The event shown must be the one changed, whatever the primitive built (lane-a's review).
    if event is not None:
        read_id = event["id"]
        # A call with no read before it has no `sole_read`, so `build_prompt` passes no event.
        if (
            (call.before and not reads_the_named_event(call))
            or not isinstance(read_id, str)
            or shown.values.get("Event") != [_shown_plain(read_id)]
        ):
            raise PromptNotBuilt("the event as read is not the event the call changes")
        if removed is not None:
            shown.put("Attachment removed", _shown_plain(_file_read(event, removed[1])))
    # Read before `_from_before` fills what the call leaves as it was.
    series_time = (
        event is not None
        and event["type"] not in ALONE_TYPES
        and ("Time" in shown.values or "Recurrence" in shown.values)
    )
    # A series as read, or what may be one, whose lines then say "if".
    known_series = event is not None and event["series"]
    _blanks_sent(shown, new=event is None)
    _from_before(event, shown)
    forward_line = (
        _forward_line(event) if key == _FORWARDS_AN_EVENT and event is not None else None
    )
    meeting = (
        event is not None and event["isOrganizer"] is True and bool(event["attendees"])
    )
    heads_up = tuple(
        _HEADS_UP_LINES[kind]
        for kind, applies in (
            (HeadsUp.DELETING_A_MEETING, key in _DELETING),
            (HeadsUp.CANCELLING_A_MEETING, key in _CANCELLING),
        )
        if meeting and applies and kind not in turned_off
    ) + (
        ((_SERIES_TIME_LINE if known_series else _MAYBE_SERIES_TIME_LINE),) if series_time else ()
    )
    if (
        event is not None
        and event["type"] not in ALONE_TYPES
        and event["isOrganizer"] is True
        and not meeting
    ):
        ending = (
            HeadsUp.DELETING_A_MEETING
            if key in _DELETING
            else HeadsUp.CANCELLING_A_MEETING
            if key in _CANCELLING
            else None
        )
        if ending is not None and ending not in turned_off:
            heads_up += (_SERIES_ENDING_LINES[bool(known_series)][ending],)
    if forward_line is not None:
        heads_up += (forward_line,)
    fields = tuple(Field(name, tuple(shown.values.get(name, ()))) for name in _ORDER)
    return Prompt(
        PromptKind.EVENT,
        _filled(fields),
        heads_up=heads_up,
        description=call.description,
    )


_FORWARDS_AN_EVENT = (Route.SOFTERIA, "forward-calendar-event")

_BLANK_SENT = {"Subject": "Removed (the subject is set to empty)", "Place": "Removed"}
"""The fields whose `_blank` value sent is given a form, with the form an existing event's takes: a
blank one sent changes what is there (lane-a's ruling 3 of term 3). A new event's is left out: it
has none of them but what the call sends, and Outlook shows one with a blank subject or place as it
shows one with none, so the field's absence says what it gets (ruling 4). A blank category is no
field's blank value but a tag Outlook keeps, shown by `_category` on any event."""


def _blanks_sent(shown: _Shown, *, new: bool) -> None:
    """Gives each `_BLANK_SENT` field's blank value its form, and on an existing event `_quoted` a
    real value sent equal to a form. Runs before `_from_before` fills the fields the call leaves
    from the event as read, so that each value here is the call's."""
    for name, form in _BLANK_SENT.items():
        values = shown.values.get(name, [])
        if any(isinstance(each, str) and _blank(each) for each in values):
            shown.values[name] = [] if new else [form]
        elif not new and name in shown.values:
            shown.values[name] = [
                _quoted(each) if isinstance(each, str) and each in _FORMS_SENT else each
                for each in values
            ]


_FORMS_SENT = frozenset(_BLANK_SENT.values())


def _forward_line(event: _Taken) -> str | None:
    """The line a forward of the event as read carries; None where its attendees are a list that is
    not empty and can be read whole. A list with an entry that has no address may hide that no one
    else is on it, so it carries the hedged line (meta's low 2 on b358f80)."""
    if not event["listed"] or event["attendees"] is None:
        return _FORWARD_MAYBE_ALONE_LINE
    return _FORWARD_ALONE_LINE if event["attendees"] == [] else None


def may_forward_a_lone_event(call: Call) -> bool:
    """Whether `call` forwards an event that may have no one else on it, so that its prompt, or the
    want of the event as read, must reach him and no setting approves it (events design, When a step
    fails)."""
    if (call.command.route, call.command.name) != _FORWARDS_AN_EVENT:
        return False
    read = call.sole_read()
    if read is None or not reads_the_named_event(call):
        return True
    try:
        return _forward_line(_taken_from_event(_event_read(read))) is not None
    except (PromptNotBuilt, RecursionError):
        return True


def _event_read(before: str) -> Mapping[str, Any]:
    try:
        event = json.loads(before)
    except ValueError as error:
        raise PromptNotBuilt(
            "the event as read before the call is not an event"
        ) from error
    read = _dict(event)
    if read is None:
        raise PromptNotBuilt("the event as read before the call is not an event")
    return read


ALONE_TYPES = frozenset({"singleInstance", "occurrence", "exception"})
"""The values of an event's `type` that Graph gives an event that is not a series. An event he
organises with no one on it is alone only with one of these; any other `type`, or none, may be a
series with an occurrence that has attendees (meta's review of 12f7612, item 3)."""


type _Taken = Mapping[str, Any]
"""What `_taken_from_event` gives."""


def _taken_from_event(event: Mapping[str, Any]) -> _Taken:
    """Everything the event's prompt and `writes.effects._kind_read` take from the event as read, as
    they use it. The prompt reads the event through this alone, and an approval covers all of it
    (`covered_read`)."""
    subject, recurrence, kind = event.get("subject"), event.get("recurrence"), event.get("type")
    files = [_dict(each) for each in _list(event.get("attachments")) or []]
    return {
        "id": event.get("id"),
        "isOrganizer": event.get("isOrganizer"),
        "series": kind == "seriesMaster",
        "type": kind if isinstance(kind, str) else None,
        "organiser": _inner(event.get("organizer"), "emailAddress", "address"),
        "attendees": _people(event.get("attendees")),
        "listed": isinstance(event.get("attendees"), list),
        "categorised": event.get("categories") not in (None, []),
        "files": [
            {key: file.get(key) for key in ("id", "name", "contentType", "size")}
            for file in files
            if file is not None
        ],
        "Subject": subject if isinstance(subject, str) else None,
        # Whole but for the fractions: Details holds only what is sent.
        "Time": _graph_span(event.get("start"), event.get("end"), whole=True),
        "Place": _inner(event.get("location"), "displayName") or None,
        "Link": _inner(event.get("onlineMeeting"), "joinUrl"),
        "Recurrence": (_recurrence(recurrence) or (None,))[0] if recurrence else None,
    }


def _file_read(event: _Taken, attachment: str) -> str:
    """The name, content type and size of the event's attachment with the ID `attachment`, as read
    before the call, a blank name with its marker (`_marked`). An attached item or link may have no
    content type. Raises `PromptNotBuilt` where it is not among those read, or lacks its name or
    size."""
    for file in event["files"]:
        if file["id"] != attachment:
            continue
        name, kind, size = file["name"], file["contentType"], file["size"]
        if isinstance(name, str) and isinstance(kind, str | None) and type(size) is int:
            return f"{_marked(name)} ({kind or 'no content type'}, {size} bytes)"
        break
    raise PromptNotBuilt(
        "the attachment the call removes is not shown by the event as read"
    )


def _dict(value: object) -> dict[str, Any] | None:
    """`value` where it is a JSON object, typed as one."""
    return cast("dict[str, Any]", value) if isinstance(value, dict) else None


def _list(value: object) -> list[Any] | None:
    """`value` where it is a JSON array, typed as one."""
    return cast("list[Any]", value) if isinstance(value, list) else None


def calendar_arguments(arguments: Sequence[str]) -> Iterator[tuple[str, str, str | None]]:
    """Each argument of `calendar create`, `update` or `respond` as written, with the option it
    names, empty for a positional, and that option's value. An option of `CALENDAR_OPTIONS` that
    takes a value takes the next argument, whatever it is, as mgraphctl reads it; a value joined by
    "=" is split off. The value is None where there is none."""
    left = iter(arguments)
    for argument in left:
        if not argument.startswith("--"):
            yield argument, "", None
            continue
        option, joined, value = argument.partition("=")
        if joined:
            yield argument, option, value
        else:
            yield argument, option, next(left, None) if CALENDAR_OPTIONS.get(option) else None


def _from_options(command: Command, shown: _Shown, *, on_an_event: bool) -> None:
    """mgraphctl's arguments: each option as the program reads it, the next argument its value. An
    option joined to its value, `--x=value`, builds no prompt. Nor, on an existing event, does one
    of `--start` and `--end` without the other, which mgraphctl sends, or a switch of
    `_UNSHOWN_SWITCHES`. Nor does an all-day event whose start and end are not both sent as
    midnight, because mgraphctl 0.6.0 checks only the start, before converting it. A value option
    given last with no value, and one proposed time without the other, need no such rule: mgraphctl
    0.6.0 refuses both."""
    leading = _POSITIONALS.get((command.route, command.name), 0)
    positionals: list[str] = []
    options: dict[str, list[str]] = {}
    send = True
    all_day = False
    for argument, _, value in calendar_arguments(command.arguments):
        if on_an_event and argument in _UNSHOWN_SWITCHES:
            raise PromptNotBuilt(f"the prompt cannot show {argument} in its field")
        if argument in ("--all-day", "--no-all-day"):
            all_day = argument == "--all-day"
        if CALENDAR_OPTIONS.get(argument):
            if value is None:
                shown.detail(argument)
            elif argument in _NO_FIELD:
                shown.detail(argument)
                shown.detail(value)
            else:
                options.setdefault(argument, []).append(value)
        elif argument in _SHOWN_SWITCHES:
            options.setdefault(argument, [])
            if argument in ("--send", "--no-send"):
                send = argument == "--send"
        elif not argument.startswith("-") and len(positionals) < leading:
            positionals.append(argument)
        elif _joined_option(argument):
            raise PromptNotBuilt(f"the prompt cannot show {argument} in its field")
        else:
            shown.detail(argument)
    if positionals:
        shown.put("Event", _shown_plain(_needed(positionals[0], "the event's ID")))
    if len(positionals) > 1:
        sent = "sent to the organiser" if send else "not sent"
        shown.put("Answer", _shown_plain(f"{positionals[1]}, {sent}"))
    zone = options.get("--tz", [])
    if on_an_event and ("--start" in options) != ("--end" in options):
        raise PromptNotBuilt(
            "the prompt cannot show the one time the call sends in its field"
        )
    if zone and any(option in options for option in _TIME_OPTIONS):
        _refuse_unknown_zone(zone[-1])
    new = (command.route, command.name) in _CREATING
    # Before the given times are judged, so a new event with no end says that its end is unknown.
    new_time = _new_events_time(command) if new and "--end" not in options else None
    times = {
        option: _time_sent(option, _last(options, option), zone)
        for option in _TIME_OPTIONS
        if option in options
    }
    if all_day:
        sent = new_time or (times.get("--start", ""), times.get("--end", ""))
        if not all(time.endswith("T00:00:00") for time in sent):
            raise PromptNotBuilt(
                "the call sends an all-day event with times that are not midnight"
            )
    for start, end, name in (
        ("--start", "--end", "Time"),
        ("--propose-start", "--propose-end", "Proposed time"),
    ):
        if start in options or end in options:
            shown.put(
                name, _shown_plain(_span(times.get(start, "?"), times.get(end, "?"), zone))
            )
    if new_time:
        # In place of the span above, whose end is unknown.
        shown.values["Time"] = [_shown_plain(_span(*new_time, zone))]
    for option, kind in (("--attendees", "required"), ("--optional", "optional")):
        for address in options.get(option, ()):
            shown.person(address, kind)
    for option, name in (
        ("--subject", "Subject"),
        ("--location", "Place"),
    ):
        if option in options:
            shown.set(name, _shown_plain(_last(options, option)))
    if "--calendar" in options:
        # `id:` only tells mgraphctl the value is an ID, so the calendar shows without it.
        calendar = _last(options, "--calendar")
        shown.set(
            "Calendar", _shown_plain(_needed(calendar.removeprefix("id:"), "the calendar's ID"))
        )
    for option in ("--body", "--comment"):
        if option in options:
            shown.set("Text", Text(_last(options, option)))
    if "--teams" in options:
        shown.set("Link", _TEAMS_LINK)
    if "--reminder" in options:
        shown.set("Reminder", _shown_plain(f"{_last(options, '--reminder')} minutes before"))
    shown.put("Categories", *map(_category, options.get("--category", ())))
    for value in options.get("--transaction-id", ()):
        shown.detail(f"--transaction-id {value}")


def _new_events_time(command: Command) -> tuple[str, str] | None:
    """The start and end mgraphctl 0.6.0's `calendar create` sends where it is given no `--end`
    (`commands/calendar.py` `_resolve_window`, `graph/calendar.py` `event_body`), each option the
    last of its name; None where there is no start. Raises `PromptNotBuilt` where the end cannot be
    worked out exactly."""
    given: dict[str, str] = {}
    all_day = False
    for argument, _, value in calendar_arguments(command.arguments):
        if argument in ("--all-day", "--no-all-day"):
            all_day = argument == "--all-day"
        elif CALENDAR_OPTIONS.get(argument):
            given[argument] = value or ""
    if "--start" not in given:
        return None
    zone, duration = given.get("--tz"), given.get("--duration")
    try:
        start = _moment(given["--start"])
        length = timedelta(days=1) if all_day else timedelta(minutes=30)
        # Added before the zone is applied, as mgraphctl adds it.
        end = start + (length if duration is None else _duration(duration))
        begins_sent, ends_sent = (_sent_in(at, zone) for at in (start, end))
    except (ValueError, OverflowError, ZoneInfoNotFoundError) as error:
        raise PromptNotBuilt(
            "the prompt cannot work out the end the call sends"
        ) from error
    return begins_sent, ends_sent


def _moment(value: str) -> datetime:
    """`value` as a fixed date or time in ISO 8601, which is how mgraphctl 0.6.0 reads a time that
    does not depend on when it runs; a trailing "Z" is UTC. Raises `ValueError` for anything else,
    such as "tomorrow" or "+1d"."""
    return datetime.fromisoformat(value.strip())


def _sent_in(at: datetime, zone: str | None) -> str:
    """The wall-clock time mgraphctl 0.6.0 puts in the request for `at`, with `zone` as the event's
    time zone: a time with an offset becomes that zone's local time, and a time without one goes
    unchanged, since mgraphctl takes it as already in that zone. Raises `ValueError` for a time with
    an offset where the call names no zone, since mgraphctl then uses the PC's."""
    if at.tzinfo is not None:
        if zone is None:
            raise ValueError("the zone the time is sent in is the PC's")
        at = at.astimezone(ZoneInfo(zone))
    # The form Graph's dateTime field takes, which mgraphctl sends: seconds, no fraction, no offset.
    return at.strftime("%Y-%m-%dT%H:%M:%S")


_TIME_OPTIONS = ("--start", "--end", "--propose-start", "--propose-end")


def _refuse_unknown_zone(zone: str) -> None:
    """Raises `PromptNotBuilt` where `zoneinfo.ZoneInfo` cannot load `zone`: mgraphctl 0.6.0 then
    takes the PC's zone, for an empty one, or refuses the call."""
    try:
        ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError, OSError) as error:
        raise PromptNotBuilt(
            "the call's time zone is not one the prompt knows"
        ) from error


_TIME_WORDS = {"now", "today", "tomorrow", "yesterday"}
_RELATIVE_TIME = re.compile(r"[+-]\d+[dh]")


def _time_sent(option: str, value: str, zone: list[str]) -> str:
    """The time mgraphctl 0.6.0 sends for `value`, in the form it sends it. Raises `PromptNotBuilt`
    where the call does not fix it: a time worked out when it runs, such as "now" or "+2h", one
    with an offset where the call names no zone, so it is converted to the PC's, or one the gate
    cannot read as a time or convert."""
    text = value.strip()
    if text.lower() in _TIME_WORDS or _RELATIVE_TIME.fullmatch(text):
        raise PromptNotBuilt(
            f"the time {option} gives is worked out when the call runs"
        )
    try:
        at = _moment(value)
        if at.tzinfo is not None and not zone:
            raise PromptNotBuilt(
                f"the time {option} gives is sent in the PC's zone, which is not named"
            )
        return _sent_in(at, zone[-1] if zone else None)
    except (ValueError, OverflowError, ZoneInfoNotFoundError) as error:
        raise PromptNotBuilt(
            f"the prompt cannot read the time {option} gives"
        ) from error


# The three forms mgraphctl 0.6.0 accepts for `--duration`: a count of minutes, hours or days; ISO
# 8601 days; and ISO 8601 hours, minutes and seconds, at least one of them given.
_DURATION = re.compile(r"(\d+)([mhd])|P(\d+)D|PT(?=\d)((?:\d+H)?(?:\d+M)?(?:\d+S)?)")
_DURATION_PART = re.compile(r"(\d+)([HMS])")
_DURATION_UNITS = {"d": "days", "h": "hours", "m": "minutes", "s": "seconds"}


def _duration(value: str) -> timedelta:
    """How long `--duration` makes the event: `30m`, `2h` or `1d`, or ISO 8601 such as `PT1H30M`
    or `P2D`, the forms mgraphctl 0.6.0 accepts. Raises `ValueError` for any other."""
    found = _DURATION.fullmatch(value.strip())
    if found is None:
        raise ValueError(f"{value!r} is not a duration")
    count, unit, days, clock = found.groups()
    if count is not None:
        parts = [(count, unit)]
    elif days is not None:
        parts = [(days, "d")]
    else:
        parts = _DURATION_PART.findall(clock)
    return sum(
        (timedelta(**{_DURATION_UNITS[letter.lower()]: int(number)}) for number, letter in parts),
        timedelta(),
    )


def _joined_option(argument: str) -> bool:
    """Whether `argument` is an option of `CALENDAR_OPTIONS`, joined to a value by "="."""
    name, joined, _ = argument.partition("=")
    return bool(joined) and name in CALENDAR_OPTIONS


def _last(options: Mapping[str, list[str]], option: str) -> str:
    """The value mgraphctl takes where an option is given twice: the last."""
    values = options.get(option, [])
    return values[-1] if values else "?"


def _span(start: str, end: str, zone: list[str]) -> str:
    where = zone[-1] if zone else "the zone mgraphctl falls back to"
    return f"{start} to {end}, {where}"


def _from_inputs(command: Command, shown: _Shown, *, on_an_event: bool) -> None:
    """softeria's inputs; the event's own fields are in `body`. Raises `PromptNotBuilt` where an
    argument is not a JSON object, so he is told the call was not made, or as `_from_body` does."""
    try:
        inputs = command.inputs()
    except (ValueError, AttributeError, RecursionError) as error:
        raise PromptNotBuilt("the call's inputs are not JSON objects") from error
    for name, value in inputs.items():
        if name == "eventId" and isinstance(value, str):
            shown.put("Event", _shown_plain(_needed(value, "the event's ID")))
        elif name == "calendarId" and isinstance(value, str):
            shown.put("Calendar", _shown_plain(_needed(value, "the calendar's ID")))
        elif name == "body" and (body := _dict(value)) is not None:
            _from_body(body, shown, on_an_event=on_an_event)
        else:
            shown.detail(_json({name: value}))


def keys_by_case(body: Mapping[str, object]) -> dict[str, str] | None:
    """Each key of an event's body by its casefolded form, because Graph reads a key in any case
    (`softeria.F79`); None where two keys differ only in case, since both are sent, and None where a
    key holds a character that is not ASCII, since `casefold` reads `ſubject` as `subject` and how
    Graph folds such a key cannot be told (review CM item 1). The effect table (`writes.effects`)
    and the prompt read a body's keys through this."""
    if any(not key.isascii() for key in body):
        return None
    known = {key.casefold(): key for key in body}
    return None if len(known) < len(body) else known


_FILLED_FROM_READ = (
    "organizer",
    "attendees",
    "subject",
    "start",
    "end",
    "location",
    "onlineMeeting",
    "isOnlineMeeting",
    "onlineMeetingProvider",
    "recurrence",
    "locations",
    "isAllDay",
)
"""The body keys whose field the prompt fills from the event as read where the call leaves it. A null
`recurrence` fills its field, saying the event no longer repeats. Some, such as `organizer`, fill no field
from a body, so on an existing event none of their values builds a prompt; so do `locations` and
`isAllDay`, which change what Place and Time show."""


def _from_body(body: Mapping[str, Any], shown: _Shown, *, on_an_event: bool) -> None:
    """Graph's event as softeria sends it. A key is read whatever its case, because softeria's
    schemas capitalise some (`softeria.F79`); two keys that differ only in case build no prompt,
    because one would be shown and the other sent unseen. A key whose value is not of the shape a
    field shows goes under Details, whole, except that on an existing event a key of
    `_FILLED_FROM_READ` that cannot fill its field builds no prompt, because the field would show
    the event's own value while the call sends another."""
    known = keys_by_case(body)
    if known is None:
        raise PromptNotBuilt(
            "two keys of the event's body differ only in case, or a key is not ASCII"
        )

    def take(name: str) -> Any:
        """The value of the key `name`, or `_ABSENT`; a key held with null is sent, so it is read."""
        key = known.pop(name.casefold(), None)
        return _ABSENT if key is None else body[key]

    def unread(name: str, value: Any) -> None:
        if on_an_event and name.casefold() in map(str.casefold, _FILLED_FROM_READ):
            raise PromptNotBuilt(
                f"the prompt cannot show the {name} the call sends in its field"
            )
        shown.detail(_json({name: value}))

    start, end = take("start"), take("end")
    if start is not _ABSENT or end is not _ABSENT:
        span = _graph_span(start, end)
        if span is None:
            for name, value in (("start", start), ("end", end)):
                if value is not _ABSENT:
                    unread(name, value)
        else:
            shown.put("Time", _shown_plain(span))
            _rest_of_time("start", start, shown)
            _rest_of_time("end", end, shown)
    for name in ("subject", "location", "body", "comment", "recurrence", "categories"):
        if name.casefold() not in known:
            continue
        value = take(name)
        if name == "categories" and on_an_event and value == []:
            shown.clears_categories = True
        elif not _read_field(name, value, shown):
            unread(name, value)
    attendees = take("attendees")
    if attendees is not _ABSENT:
        people = _sent_people("attendees", attendees, shown, typed=True)
        if people is None:
            unread("attendees", attendees)
        else:
            shown.people = people
    recipients = take("toRecipients")
    if recipients is not _ABSENT:
        people = _sent_people("toRecipients", recipients, shown, typed=False)
        if people is None:
            unread("toRecipients", recipients)
        else:
            shown.put("Forwarded to", *_people_shown(people, shown, _FORWARDED_TO))
    online, provider = _peek(known, body, "isOnlineMeeting", "onlineMeetingProvider")
    if online is True and provider in (_ABSENT, "teamsForBusiness"):
        take("isOnlineMeeting")
        take("onlineMeetingProvider")
        shown.set("Link", _TEAMS_LINK)
    on, minutes = _peek(known, body, "isReminderOn", "reminderMinutesBeforeStart")
    if on is False and minutes is _ABSENT:
        take("isReminderOn")
        shown.set("Reminder", "Off")
    elif (on is _ABSENT or on is True) and _minutes(minutes):
        take("isReminderOn")
        take("reminderMinutesBeforeStart")
        shown.set("Reminder", _shown_plain(f"{minutes} minutes before"))
    snooze = take("newReminderTime")
    if snooze is not _ABSENT:
        moment = _graph_time(snooze)
        if moment is None:
            unread("newReminderTime", snooze)
        else:
            shown.put("Snoozed to", _shown_plain(f"{moment[0]}, {moment[1]}"))
            _rest_of_time("newReminderTime", snooze, shown)
    content = take("contentBytes")
    if content is not _ABSENT:
        name = take("name")
        file = _attachment(name, content)
        if file is None:
            unread("contentBytes", None if content is None else "…")
            if name is not _ABSENT:
                unread("name", name)
        else:
            shown.put("Attachments", file)
            kind, given = _peek(known, body, "@odata.type", "contentType")
            if kind in (_ABSENT, _FILE_ATTACHMENT):
                take("@odata.type")
            if given in (_ABSENT, _implied_type(name)):
                take("contentType")
    for key in known.values():
        unread(key, body[key])


def _sent_people(
    field: str, listed: object, shown: _Shown, *, typed: bool
) -> list[_Person] | None:
    """`_people` of a list the call sends, each with the name it sends; every other key of an entry
    goes under Details, its type too where `typed` is False, for a list whose field shows none."""
    people = _people(listed)
    if people is None:
        return None
    named: list[_Person] = []
    for (address, kind, _), entry in zip(people, _list(listed) or [], strict=True):
        rest = dict(_dict(entry) or {})
        email = dict(_dict(rest.pop("emailAddress", None)) or {})
        del email["address"]
        name = email.get("name")
        if isinstance(name, str):
            del email["name"]
        else:
            name = None
        if typed and isinstance(rest.get("type"), str):
            del rest["type"]
        if email:
            rest["emailAddress"] = email
        if rest:
            shown.detail(_json({f"{field} {address}": rest}))
        named.append((address, kind if typed else "required", name))
    return named


def _rest_of_time(name: str, value: object, shown: _Shown) -> None:
    """Under Details, what a `dateTimeTimeZone` holds beside what `_graph_time` shows of it."""
    rest = {
        key: each
        for key, each in (_dict(value) or {}).items()
        if key not in ("dateTime", "timeZone")
    }
    if past := _past_fraction(value):
        rest = {"dateTime": past} | rest
    if rest:
        shown.detail(_json({name: rest}))


_ABSENT = object()
"""A key the body does not hold, told apart from one that holds null."""

_FILE_ATTACHMENT = "#microsoft.graph.fileAttachment"


def _peek(
    known: Mapping[str, str], body: Mapping[str, Any], *names: str
) -> tuple[Any, ...]:
    """The value of each of `names` in `body`, whatever its case, without taking it."""
    return tuple(
        body[known[name.casefold()]] if name.casefold() in known else _ABSENT
        for name in names
    )


def _minutes(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _implied_type(name: str) -> str:
    """The content type the attachment primitive gives a file of this name (`responding.py`)."""
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def _read_field(name: str, value: Any, shown: _Shown) -> bool:
    """Puts `value` in its field; False where it is not of the shape Graph gives that field."""
    match name, value:
        case "subject", str():
            shown.set("Subject", _shown_plain(value))
        case "location", {"displayName": str(place)} if value.keys() == {"displayName"}:
            shown.set("Place", _shown_plain(place))
        case "body", {"contentType": "text", "content": str(text)} if len(value) == 2:
            shown.set("Text", Text(text))
        case "comment", str():
            shown.set("Text", Text(value))
        case "recurrence", None:
            shown.set("Recurrence", "No longer repeats")
        case "recurrence", _:
            read = _recurrence(value)
            if read is None:
                return False
            words, rest = read
            shown.set("Recurrence", _shown_plain(words))
            if rest:
                shown.detail(_json({"recurrence": rest}))
        case "categories", [*names] if all(isinstance(each, str) for each in names):
            shown.put("Categories", *map(_category, names))
        case _:
            return False
    return True


def _from_before(event: _Taken | None, shown: _Shown) -> None:
    """What the call leaves as it was, as the event stands; the people it removes where it sets
    them anew (events spec R-381)."""
    if event is None:
        if shown.people is not None:
            shown.put("Attendees", *_people_shown(shown.people, shown))
        return
    organiser = event["organiser"]
    if organiser is not None and not _blank(organiser):
        shown.put("Organiser", _shown_plain(organiser))
    if shown.clears_categories and event["categorised"]:
        # An empty field is dropped, and he would not be told they go.
        shown.put("Categories", _ALL_CATEGORIES_REMOVED)
    standing: list[_Person] = event["attendees"] or []
    if shown.people is None:
        shown.put("Attendees", *_people_shown(standing, shown))
    else:
        shown.put("Attendees", *_people_shown(shown.people, shown))
        kept = {address.casefold() for address, _, _ in shown.people}
        shown.put(
            _REMOVED,
            *(
                _shown_plain(_needed(address, _AN_ATTENDEE))
                for address, _, _ in standing
                if address.casefold() not in kept
            ),
        )
    for name in ("Subject", "Time", "Place", "Link", "Recurrence"):
        value = _maybe_plain(event[name])
        if name in _BLANK_SENT and value is not None and value in _FORMS_SENT:
            # A value as read equal to a form, quoted as one sent is (`_blanks_sent`).
            value = _quoted(value)
        if name not in shown.values and value is not None:
            shown.set(name, value)


def _maybe_plain(value: str | None) -> str | None:
    """A value of the event as read, which the prompt shows only to say how the event stands: None
    where there is none or it is `_blank`, since the change he approves is shown without it."""
    return None if value is None or _blank(value) else _shown_plain(value)


def _people(listed: object) -> list[_Person] | None:
    """Graph's attendees or recipients; None where it is not such a list."""
    entries = _list(listed)
    if entries is None:
        return None
    people: list[_Person] = []
    for entry in entries:
        address = _inner(entry, "emailAddress", "address")
        if address is None:
            return None
        kind = (_dict(entry) or {}).get("type")
        people.append((address, kind if isinstance(kind, str) else "required", None))
    return people


_AN_ATTENDEE = "an attendee's address"
_FORWARDED_TO = "the address of a person it is forwarded to"


def _people_shown(
    people: list[_Person], shown: _Shown, what: str = _AN_ATTENDEE
) -> Iterator[str]:
    """Each person, with the name the call carries where `shown.carried_names`. Raises
    `PromptNotBuilt` for a `_blank` address, naming it as `what` (`_needed`)."""
    for address, kind, name in people:
        _needed(address, what)
        words = address if kind == "required" else f"{address} ({kind})"
        if name is not None and shown.carried_names:
            # Quoted, so that a name that reads as an address is not taken for one.
            words = f"{words}, name {_json(name)}"
        yield _shown_plain(words)


def plain(value: str) -> str:
    """`value` as a prompt shows a plain value (`_shown_plain`), for the values a caller puts into
    one, such as a group's undo lines and scope (`gate.groups`)."""
    return _shown_plain(value)


def _inner(value: object, *keys: str) -> str | None:
    for key in keys:
        found = _dict(value)
        if found is None:
            return None
        value = found.get(key)
    return value if isinstance(value, str) else None


_FRACTION = re.compile(r"(?<=T[0-9]{2}:[0-9]{2}:[0-9]{2})\.[0-9]+(?![0-9.])")
"""The fraction of a second, which Graph pads a time with: digits after a "." that directly follows
the seconds of a time after its "T", with no further "." after them. A "." anywhere else starts no
fraction."""


def _split_fraction(at: str) -> tuple[str, str]:
    """`at` up to its fraction and what follows the fraction; `at` whole and "" where it has none."""
    found = _FRACTION.search(at)
    return (at, "") if found is None else (at[: found.start()], at[found.end() :])


def _past_fraction(value: object) -> str:
    """What a `dateTimeTimeZone`'s time holds after its fraction, such as an offset; `_graph_time`
    leaves it out, so a sent time shows it under Details and the event's own time within itself."""
    return _split_fraction(_inner(value, "dateTime") or "")[1]


def _graph_time(value: object) -> tuple[str, str] | None:
    """Graph's `dateTimeTimeZone`, its time up to its fraction: what follows the fraction is given
    by `_past_fraction`."""
    at, zone = _inner(value, "dateTime"), _inner(value, "timeZone")
    if at is None or zone is None:
        return None
    return _split_fraction(at)[0], zone


def _graph_span(start: object, end: object, *, whole: bool = False) -> str | None:
    """The two times in one line; `whole` keeps in it what follows each time's fraction."""
    first, last = _graph_time(start), _graph_time(end)
    if first is None or last is None:
        return None
    zone = first[1] if first[1] == last[1] else f"{first[1]} to {last[1]}"
    begins, ends = first[0], last[0]
    if whole:
        begins, ends = begins + _past_fraction(start), ends + _past_fraction(end)
    return f"{begins} to {ends}, {zone}"


def _recurrence(value: object) -> tuple[str, dict[str, Any]] | None:
    """Graph's `patternedRecurrence` in plain words, and what of it the words do not say; None
    where it is not one."""
    recurrence = _dict(value) or {}
    pattern, span = _dict(recurrence.get("pattern")), _dict(recurrence.get("range"))
    if pattern is None or span is None:
        return None
    kind, interval = pattern.get("type"), pattern.get("interval")
    days = _list(pattern.get("daysOfWeek") or [])
    if not isinstance(kind, str) or not isinstance(interval, int) or days is None:
        return None
    if not all(isinstance(day, str) for day in days):
        return None
    words = [_PATTERN_WORDS.get(kind, kind), f"every {interval}"]
    # The keys the words say, filled beside the words.
    said, said_of_span = {"type", "interval"}, {"type", "startDate"}
    month = pattern.get("month")
    of_month = f" of month {month}" if isinstance(month, int) and month else ""
    if kind.startswith("relative") and days:
        index = pattern.get("index") or "first"
        words.append(f"on the {index} {' and '.join(days)}{of_month}")
        said |= {"index", "daysOfWeek"} | ({"month"} if of_month else set[str]())
    elif days:
        words.append("on " + ", ".join(days))
        said.add("daysOfWeek")
    day = pattern.get("dayOfMonth")
    if isinstance(day, int) and day:
        words.append(f"on day {day}{of_month}")
        said |= {"dayOfMonth"} | ({"month"} if of_month else set[str]())
    first, last, times = (
        span.get("startDate"),
        span.get("endDate"),
        span.get("numberOfOccurrences"),
    )
    match span.get("type"):
        case "endDate" if isinstance(last, str):
            words.append(f"from {first} to {last}")
            said_of_span.add("endDate")
        case "numbered" if isinstance(times, int):
            words.append(f"from {first}, {times} times")
            said_of_span.add("numberOfOccurrences")
        case "noEnd":
            words.append(f"from {first}, with no end")
        case _:
            return None
    rest = {
        key: each for key, each in recurrence.items() if key not in ("pattern", "range")
    }
    for name, part, keys in (("pattern", pattern, said), ("range", span, said_of_span)):
        if unsaid := {key: each for key, each in part.items() if key not in keys}:
            rest[name] = unsaid
    return ", ".join(words), rest


def _attachment(name: object, content: object) -> Attachment | None:
    if not isinstance(name, str) or not isinstance(content, str):
        return None
    try:
        return Attachment(_marked(name), base64.b64decode(content, validate=True))
    except (binascii.Error, ValueError):
        return None


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)
