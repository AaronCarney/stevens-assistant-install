"""A call on his account or phone, as data (Stevens project, `docs/design/writes.md`, "Data"). A
primitive builds a `Call`; `writes` finds its `Effect` and carries it out; the gate and `deciding`
read both. Thin: the content of a message only; each epoch adds the kinds its actions submit.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

UNCHECKED = "Left out, because the text in it that he would not see could not be checked."
"""The one line a read tool gives in place of a text from others whose hidden text could not be
checked. Here, below both `writes.from_others`, which names it to the mail and calendar reads, and
the working folder, which gives it for a saved attachment."""


class Route(StrEnum):
    MGRAPHCTL = "mgraphctl"
    SOFTERIA = "softeria"
    EXCHANGE = "exchange"


class Effect(StrEnum):
    """What a call does to its item, found by `writes` from the command and never from what a
    primitive, a tool or a model says of it (project R-129)."""

    READING = "reading"
    WRITING_A_DRAFT = "writing a draft"
    SENDING = "sending"
    SETTING_REPLIES_OR_FORWARDING = "setting automatic replies or forwarding"
    DELETING_FOR_GOOD = "deleting for good"
    MARKING_A_MESSAGE = "marking, flagging or categorising a message"
    """The appendix row of that name: Mail 11 to 14, 15 for adding and recolouring, 16, 17, 53."""
    CHANGING_HOW_MAIL_IS_SORTED = "changing how his mail is sorted as it arrives"
    """The appendix row of that name: Mail 52, 55, 56 but listing."""
    EVENT_WITHOUT_A_MESSAGE = "creating, moving or changing an event that sends no message"
    """The appendix row of that name: C8 to C10, C19, C20 with no one else on the event, a reminder
    or categories (C10, C26), C15 and C16 with no answer sent, C21 and C27."""
    ADDING_OR_EDITING_A_CONTACT = (
        "adding a contact to his Outlook contacts, or editing a contact's card"
    )
    """The appendix row of that name: K4, K5."""
    CREATING_OR_RENAMING_A_FOLDER = (
        "creating or renaming a calendar or a contact folder"
    )
    """The appendix row of that name: C30 for creating and renaming, K9, K10."""
    MEETING = "creating or changing a meeting, or forwarding an event"
    """The appendix row of that name: C8 to C10, C13, C19, C20 with people on the event, C12, C14."""
    ANSWERING = "answering an invitation"
    """The appendix row of that name: C15 to C18 with an answer sent, and any decline."""
    DELETING_AN_EVENT = "deleting an event"
    """The appendix row of that name: C11."""
    SHARING_HIS_CALENDAR = "sharing his calendar or changing who has access to it"
    """The appendix row of that name: C32, and X5 for his calendar."""
    DELETING_A_FOLDER_OR_ITEM = (
        "deleting a folder, a category, an attachment, a calendar, a contact or a contact folder"
    )
    """The appendix row of that name; for mail, Mail 15 for deleting; for the calendar, C30 for
    deleting."""
    MOVING_A_MESSAGE = (
        "moving, copying or archiving a message, or making or changing a folder"
    )
    """The appendix row of that name: Mail 19 and 21, `mail move` to a folder that is neither
    Deleted Items nor Junk Email."""
    MOVING_TO_DELETED_ITEMS_OR_JUNK = (
        "moving, copying or importing a message, draft or folder into Deleted Items or Junk Email"
    )
    """The appendix row of that name: Mail 22, and `mail move` by a folder's ID until the reads
    before it show the folder is neither (`writes.effects.effect_after_read`)."""
    CHANGING_AN_EVENT = "changing an event"
    """No appendix row: a change whose row turns on whether anyone else is on the event before it,
    such as its time, a series' pattern, a Teams link (C20) or an attachment (C23, C24). Gated until
    `submit` picks the row after its read before (E5.1b step 6.2)."""
    CHANGING_A_MESSAGE = "changing a message that is not a draft"
    """The appendix row of that name: Mail 62. softeria's one update serves Mail 36 too, so a change
    of a message's words or recipients is this row until `submit`'s read before it finds a draft."""
    FORWARDING_OUTSIDE_BY_A_RULE = "forwarding his mail outside his organisation by a rule"
    """No appendix row, on purpose: a rule change that lets a rule that is on forward, forward as an
    attachment or redirect to an address outside his organisation reach mail it does not reach now
    (inbox rules design, Order of steps; many-items R-211). An effect with no row is gated and never
    put to `deciding`, so no setting can approve it and he is always asked (deciding R-181)."""
    LETTING_A_RULE_DELETE_FOR_GOOD = (
        "letting a rule that deletes his mail for good reach more of it"
    )
    """No appendix row, on purpose: a rule change that moves a rule that is on and deletes for good,
    or moves behind it, turns off, changes or deletes a rule that is on, stops later rules and
    stood ahead of it, so that it may reach mail it does not reach now (inbox rules design, Order of
    steps; review CM, lead item 6). A rule he already has may delete for good, though 0.1.0 sets
    none (DELETING_FOR_GOOD). An effect with no row is gated and never put to `deciding`, so no
    setting can approve it and he is always asked (deciding R-181)."""
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Command:
    """The exact command: mgraphctl's command with its arguments as they are passed, or softeria's
    tool or the Exchange cmdlet with its named inputs, made by `of_inputs`."""

    route: Route
    name: str
    arguments: tuple[str, ...] = ()

    @classmethod
    def of_inputs(
        cls, route: Route, name: str, inputs: Mapping[str, object]
    ) -> Command:
        """Each input becomes one JSON text, in the order of their names, so that the same inputs
        always make the same command."""
        return cls(
            route,
            name,
            tuple(
                json.dumps({key: inputs[key]}, ensure_ascii=False, sort_keys=True)
                for key in sorted(inputs)
            ),
        )

    def inputs(self) -> dict[str, object]:
        """The named inputs `of_inputs` was given."""
        return {
            key: value
            for text in self.arguments
            for key, value in json.loads(text).items()
        }


@dataclass(frozen=True)
class ItemVersion:
    """An item by its ID, with the version marker last seen on it."""

    item: str
    version: str | None = None


@dataclass(frozen=True)
class Attachment:
    name: str
    content: bytes


@dataclass(frozen=True)
class ReadText:
    """A text a primitive read from his account and put in a call as it was read, and the place in
    the call where it stands (arrivals R-114). `place` starts with `"content"`, then the name of a
    field of the call's `Message`, then, for a field that holds several, the index of the one, and,
    for an attachment, `"name"`; or with `"command"`, then the name of an input and the keys and
    indexes to the text in its JSON (`Command.of_inputs`), or the index of an argument that is not
    JSON. The text counts as read only where the value at `place` is exactly it or, with `end`,
    ends with it, and then only that end: anywhere else the same characters are taken as given."""

    place: tuple[str | int, ...]
    text: str
    end: bool = False

    def __post_init__(self) -> None:
        if not self.place[1:] or self.place[0] not in ("content", "command"):
            raise ValueError(f"{self.place!r} is not a place in a call's content or command")


@dataclass(frozen=True)
class Message:
    """A message as it will be sent. `text` and `quoted` together are its whole body, which is
    HTML where `body_type` says so. `sender` is the From address where the draft names one; no send
    sets it (writing design, "Reasons on the line"). The prompt shows any sender that is set, because
    his own addresses do not reach it to compare with; `writes` refuses a send whose sender is not
    one of them (writing spec R-349)."""

    to: tuple[str, ...]
    subject: str
    text: str
    cc: tuple[str, ...] = ()
    bcc: tuple[str, ...] = ()
    quoted: str = ""
    attachments: tuple[Attachment, ...] = ()
    body_type: Literal["text", "html"] = "text"
    importance: Literal["low", "normal", "high"] = "normal"
    reply_to: tuple[str, ...] = ()
    sender: str | None = None
    send_at: str | None = None
    """When a message sent to go later goes, as Graph gives the draft's `SystemTime 0x3FEF` (Mail
    50, `action-facts.A10`); None for one that goes when it is sent. Text, so the digest covers it
    as it is read."""
    deliver_at: str | None = None
    """The time before which it is not delivered, as Graph gives the draft's `SystemTime 0x000F`,
    which Outlook's "Do not deliver before" sets (PR_DEFERRED_DELIVERY_TIME); None where it has
    none. A message with it or `send_at` waits to go later (`waits`)."""
    read_receipt: bool = False
    """Whether it asks for a read receipt, as Graph's `isReadReceiptRequested` says."""
    delivery_receipt: bool = False
    """Whether it asks for a delivery receipt, as Graph's `isDeliveryReceiptRequested` says."""
    sent_by: str | None = None
    """Graph's `sender`: the mailbox it is sent by, where the draft names one, which differs from
    `sender`, the From address, where it is sent on someone's behalf. No send sets it."""

    @property
    def waits(self) -> bool:
        """Whether it waits to go later: it holds a send time or a time before which it is not
        delivered."""
        return self.send_at is not None or self.deliver_at is not None


@dataclass(frozen=True)
class Asker:
    """Who asked: his request, or a setting's run, and the session it came through."""

    request: str | None = None
    setting_run: str | None = None
    session: str | None = None
    setting: str | None = None
    """For a setting's run, the setting's ID, which keys its writes (`docs/design/writes.md`, Data,
    the idempotency key); last, so that a call held before it reads back with none."""
    fields: str | None = None
    """For a setting's write, the item fields its conditions read with their hashes, as
    `Writes.submit` found them before the gate; set by `submit` alone, so that a call the gate holds
    keeps them for the write made on his approval. The digest leaves it out, as it does who asked."""


class EventKind(StrEnum):
    """Which of the appendix's kinds of event an event is (events spec R-426)."""

    OWN_MEETING = "a meeting he organises"
    INVITATION = "an invitation"
    ALONE = "an event with no one else on it"


@dataclass(frozen=True)
class EventAfter:
    """What a calendar primitive tells the gate of the event its call leaves, from its own inputs
    alone. `submit` reads the event as it stands, with its people, itself (Stevens project, events
    design, Interface)."""

    kind: EventKind | None = None
    """The event's kind after the call; None where the call leaves its people as they were, so its
    kind is the one `submit` reads."""
    gone: bool = False
    """Whether the call deletes or cancels the event."""
    sends_update: bool = False
    """Whether the call sends the event's people a message, such as an update, a cancellation or an
    answer to its organiser; a change of only the reminder or categories sends none
    (`action-facts.A32`)."""
    also_to: tuple[str, ...] = ()
    """Each address the call reaches beyond the people on the event before it: those it adds, or
    those it forwards the event to."""


@dataclass(frozen=True)
class FolderHolds:
    """What a contact folder holds through every level, which K11's primitive tells the gate from
    `count_folder` for its approval (Stevens project, contacts design, Order of steps; contacts spec
    R-407)."""

    name: str
    contacts: int
    subfolders: int


@dataclass(frozen=True)
class RepliesNow:
    """His automatic replies as they stand, from `automatic_replies_now`, and his mailbox's zone,
    from `mailbox_zone`, which M3's primitive tells the gate for its approval (Stevens project,
    account design, Order of steps; account spec R-412; many-items spec R-210)."""

    zone: str
    """His mailbox's IANA zone, in which the approval shows every time."""
    status: str
    """Graph's: "disabled", "alwaysEnabled" or "scheduled"."""
    external: str
    """Who outside his organisation gets a reply, as `mailbox oof set --external` names it: "none",
    "contacts" or "all"."""
    start: str | None = None
    """The schedule's start, ISO 8601 with its offset; it counts only where `status` is
    "scheduled"."""
    end: str | None = None
    message: str = ""
    """The reply inside his organisation, in plain words."""
    external_message: str = ""


@dataclass(frozen=True)
class Call:
    command: Command
    asked_by: Asker
    items: tuple[ItemVersion, ...] = ()
    content: Message | None = None
    description: str | None = None
    """A session's own words for the call: shown as the assistant's, and used for nothing else."""
    prepared: int | None = None
    """The number of the prepared entry the call carries out."""
    event: EventAfter | None = None
    """Set by a calendar primitive alone; the digest leaves it out, because only the command is
    carried out."""
    before: tuple[Command, ...] = ()
    """The reads of what the call acts on that `submit` makes before the call, in order, where the
    call's row or its prompt turns on what stands now, such as an event's people (Stevens project,
    `docs/design/writes.md`, "Data" and Order of steps, step 1). Set by the primitive; `submit`
    refuses one that is not a read. A call with one read holds a one-item tuple."""
    read: tuple[str, ...] = ()
    """The answers to `before`, the answer at each place being that of the read at the same place,
    set by `submit` alone, afresh each time it takes the call: the prompt shows the item from them,
    and the approval digest covers what the prompt and the effect take from them, so an approval
    holds only while the item stands as he was shown it (`gate/digest.py`, `approval_digest`)."""
    kind: str | None = None
    """The name of the kind of request the call carries out, such as "SendDraft". The gate keeps a
    held call as text, so the call carries the name and not the request object."""
    instead_of: str | None = None
    """A line telling him that the call does something other than what he asked, for the call's
    prompt to show as a line of its own."""
    zone: str | None = None
    """His mailbox's IANA zone, from `mailbox_zone`, for a prompt to show a waiting message's send
    time in, where the command has no place for it: a softeria tool's inputs go to the tool. An
    mgraphctl command names it as `--tz`. The approval digest covers it and `digest` does not."""
    folder_holds: FolderHolds | None = None
    """Set by K11's primitive alone: what the folder it deletes holds, for the prompt."""
    replies_now: RepliesNow | None = None
    """Set by M3's primitive alone: his replies as they stand and his zone, for the prompt."""
    made_from: str | None = None
    """The ID of the message a reply's or forward's send is made from, set by its primitive, so that
    the gate shows the message's unverified mark on the prompt (arrivals R-120). Not carried out, so
    neither digest covers it."""
    from_his_account: tuple[ReadText, ...] = ()
    """Each text a primitive read from his account and put in the call as it was read, with its
    place, such as the draft read back for its send or delete, or the part of a reply Graph quoted
    from his mailbox. `writes.from_others.as_written` leaves such a text as it is where it stands at
    its place, and takes marks out of, and refuses the left-out line in, everything else, as text a
    model or a chain gave (arrivals R-114). With none, the whole call is taken as given, so a
    primitive that names nothing here has all of it checked. The digest leaves it out, because it is
    not carried out."""

    def sole_before(self) -> Command | None:
        """The call's read before it where it has exactly one; None where it has none or several,
        so that what is shown or judged from one read is never taken from one of many."""
        return self.before[0] if len(self.before) == 1 else None

    def sole_read(self) -> str | None:
        """The answer to `sole_before`, once `submit` has read it; None otherwise."""
        if len(self.before) != 1 or len(self.read) != 1:
            return None
        return self.read[0]


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class Hidden[T: (bytes, str)]:
    """A secret value, such as the store key or a secret he saves on the dashboard, carried so that
    no traceback or log shows it: its repr and str name only the type and the length. A traceback
    prints each frame's arguments and may print its locals, so the value travels as this from where
    it is first held to the one call that needs it, which takes it out with `revealed()` in the
    call's own arguments (Stevens project, `docs/design/store-engine.md`, "Pieces", "The key")."""

    _value: T

    def revealed(self) -> T:
        return self._value

    def __len__(self) -> int:
        return len(self._value)

    def __repr__(self) -> str:
        unit = "bytes" if isinstance(self._value, bytes) else "characters"
        return f"Hidden(<{len(self._value)} {unit}>)"

    __str__ = __repr__
