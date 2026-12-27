"""The types `take_in_account`'s steps share (Stevens project, `docs/areas/records/design/take-in.md`,
"Interface" and "Pieces"). Each source's module, `mail`, `calendar` and `contacts`, gives the same
three functions:

- `read_whole(reads, found) -> SourceRead`: at setup, every item the source holds (records R-69).
- `read_since(reads, marks, found) -> SourceRead`: at the core's start, what changed since each
  reader's kept mark, starting again from no mark where the source no longer takes one (R-70);
  also for a `CatchUp` of that source.
- `from_change(reads, change, found) -> tuple[Happening, ...]`: the happenings for one entry the
  delta query gave, passed as the whole `ChangeFound`, since mail needs the folder it was read in
  (the chain, step 4).

None of them writes to the records or keeps a mark: the chain does, once a read is whole.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from stevens_assistant.calendar.primitives.reads import Event, EventChanges, EventDetail
from stevens_assistant.contacts.primitives.reads import (
    Contact,
    RemovedContact,
    RemovedFolder,
)
from stevens_assistant.mail.primitives import ListedMessage
from stevens_assistant.mail.primitives.changes import FolderChanges, FolderListChanges
from stevens_assistant.mail.primitives.message import ReadMessage
from stevens_assistant.records import IMMUTABLE_ID
from stevens_assistant.records.happenings import Happening
from stevens_assistant.records.lookups import Unreadable


class Source(StrEnum):
    """A source of his account, as `happenings.source` and `coverage.source` name it."""

    MAIL = "mail"
    CALENDAR = "calendar"
    CONTACTS = "contacts"


class ItemKind(StrEnum):
    """The kinds of item the chain takes in, as `items.kind` holds them."""

    MESSAGE = "message"
    EVENT = "event"
    CONTACT = "contact"


GRAPH_ID = "graph id"
"""The identity type of an ID Graph gives without `Prefer: IdType="ImmutableId"`, which a move
changes (`docs/design/writes.md`, "What identifies an item"). The take-in gives none since every read
of each source asks for immutable IDs (E7.6 phase document, "Immutable IDs, source by source";
records R-66); records made before then may still hold it."""


def identity_type(source: Source) -> str:
    """The identity type of the items `source` gives: every source is read with immutable IDs
    (meta's ruling C; contacts in E7.6, mail and events in records R-66)."""
    del source  # Each source once had its own; kept so that callers say which they read.
    return IMMUTABLE_ID


@dataclass(frozen=True)
class Setup:
    """Started by `set_up_product` (R-69)."""


@dataclass(frozen=True)
class CoreStart:
    """Started by `start_core`, before the triggers start (R-70)."""


@dataclass(frozen=True)
class ChangeFound:
    """Started by `find_changes` for one entry its delta pass gave, as the primitive gave it: a
    `MessageChange` with the folder it was read in, an `Event` or `Removed`, a `Contact` or
    `RemovedContact`."""

    source: Source
    change: object
    folder: str | None = None
    """For mail, the ID of the folder whose delta gave the change."""
    read: datetime | None = None
    """When the delta pass read the entry, which the happening is found at, so that one run late is
    not taken for news after a removal written since (meta's review of fix round 2, item 3). None
    takes the time the chain runs, for a start made as soon as the entry is read."""
    folder_read: datetime | None = None
    """For mail, when the folder `folder` was last read before this pass, as `folder_read` gives
    it, taken before the pass keeps a mark. A product move ended before then is not the move this
    entry shows (records R-161; meta's reviews of the R-66 fix rounds). None where no read of the
    folder is recorded."""


@dataclass(frozen=True)
class CatchUp:
    """Started by `find_changes`, for one source, where its delta pass cannot give the source's read
    as entries without losing removals; the source is read as at the core's start, that source
    alone."""

    source: Source


type Start = Setup | CoreStart | ChangeFound | CatchUp


class ContactChanges(Protocol):
    """What contacts' `changes_since` returns, as far as the chain reads it. A protocol, because
    `contacts.operations` ranks above `chains` and may not be imported here (CH-153)."""

    @property
    def contacts(self) -> tuple[Contact, ...]: ...

    @property
    def removed_contacts(self) -> tuple[RemovedContact, ...]: ...

    @property
    def restarted(self) -> bool: ...

    @property
    def removed_folders(self) -> tuple[RemovedFolder, ...]: ...


FOLDER_UNREAD = "unread:mail:folder:"
"""How the name starts under which `reader_marks` keeps, for one mail folder by its ID, when a
delta pass began whose read of that folder failed or was not made. It names no reader: its mark is
empty, and only its time is used, by `folder_read`. It lies outside `delta:mail:`, so the take-in's
reader names, its missed span and its dropping of gone folders' marks never see it."""


class MarkTimes(Protocol):
    """When each reader in `reader_marks` kept its mark (`Records.reader_mark_kept`)."""

    def reader_mark_kept(self, reader: str) -> datetime | None: ...


def folder_read(marks: MarkTimes, folder: str) -> datetime | None:
    """When the mail folder `folder` was last read, or a delta pass last failed to read it,
    whichever is later; None where neither is kept. A product move into the folder must have ended
    after it to be the move a later entry of the folder shows: a read since the move found it, or
    found it undone, and after a failed read whose move it was cannot be told (record-happening
    chain, step 5; records R-161; meta's review of the R-66 third fix round, item 1)."""
    times = (
        marks.reader_mark_kept(f"delta:mail:folder:{folder}"),
        marks.reader_mark_kept(FOLDER_UNREAD + folder),
    )
    return max((time for time in times if time is not None), default=None)


class Marks(Protocol):
    """The readers' marks, `reader_marks`, by reader name. The same shape as contacts'
    `ReaderMarks`, so one value serves both."""

    def mark(self, name: str) -> str | None: ...

    def keep(self, name: str, mark: str) -> None: ...


@dataclass(frozen=True)
class Reads:
    """The reads the chain uses, each already bound to `writes`' `submit` and the chain's `Asker`.
    They are passed in because `changes_since` ranks above `chains` (CH-153)."""

    list_messages: Callable[[], tuple[ListedMessage, ...]]
    """Mail 1, every message in all his folders."""
    folder_list_changes: Callable[[str | None], FolderListChanges]
    """His folder list's changes since the mark given, or the whole list for None."""
    folder_changes: Callable[[str, str | None], FolderChanges]
    """One folder's message changes since the mark given, or every message for None."""
    sent_items_folder: Callable[[], str]
    """The ID of his Sent Items folder (Mail 25 for the well-known name `sentitems`), so that a
    message in it is taken in as sent."""
    read_message: Callable[[str], ReadMessage]
    """Mail 5, one message by its ID."""
    event_changes: Callable[
        [str | None, datetime | None, datetime | None], EventChanges
    ]
    """C34: from a delta link, or with None a first read of the range given. Raises
    `ChangesExpired` for a link Graph no longer takes."""
    see_range: Callable[[datetime, datetime], tuple[Event, ...]]
    """C3: each event of his main calendar that overlaps the range given, each occurrence of a
    repeating event on its own, for the years the take-in reads with no delta."""
    read_event: Callable[[str], EventDetail]
    """C3, one event by its ID."""
    contact_changes: Callable[[Marks], ContactChanges]
    """Contacts' `changes_since` for the reader `delta`, keeping its marks through the value
    given."""
    own_domains: Callable[[], tuple[str, ...]] = lambda: ()
    """His own domains, for the sender check (arrivals R-120: the domain of his own address alone).
    A call, because the core learns his address only once it is opened. None given marks mail from
    inside his organisation too, the safe side."""
    own_addresses: Callable[[], tuple[str, ...]] = lambda: ()
    """His own addresses: a message with no headers from one of them is his sent copy, wherever it
    is filed, and is not checked (the reviewer's M3). A call, as for `own_domains`. None given
    checks every such copy, the safe side."""
    arrival_time: Callable[[str], datetime | None | Unreadable] = lambda _: None
    """The time received the records hold for a message by its Graph ID, or None where they hold
    none (`Records.find_arrival_time`). A removal and an arrival pair as a move only where it
    equals the arrival's time received (records Q-193). None given pairs nothing, the ruling's safe
    side: each arrival is written as new and checked."""


@dataclass(frozen=True)
class Span:
    """A span of a source's items the record does not hold, as `coverage_gaps` keeps it."""

    kind: ItemKind
    since: datetime
    until: datetime
    why: str
    """'not yet taken in' or 'could not be taken in'."""


@dataclass(frozen=True)
class WholeRange:
    """A calendar read whole over a range of starts, and no further."""

    location: str
    since: datetime
    until: datetime


@dataclass(frozen=True)
class SourceRead:
    """What one source's read gave."""

    happenings: tuple[Happening, ...]
    """To be written in this order."""
    marks: Mapping[str, str]
    """Each reader's mark, by reader name, to be kept once every happening is written."""
    whole: Mapping[str, frozenset[str]] = field(
        default_factory=dict[str, frozenset[str]]
    )
    """For each folder or calendar read whole because no mark was given or taken, the identities
    the read found there, so that the chain can write as removed each item the record holds there
    that the read did not give."""
    every_folder: frozenset[str] | None = None
    """Where a mark was refused or had expired, every folder the source holds now, so that the chain
    takes each other folder the record holds items in as read whole and empty."""
    whole_range: WholeRange | None = None
    """Where the calendar's read was started again, the range it is whole for: the chain writes as
    removed each event the record holds that starts in it and that the read did not give."""
    lost: bool = False
    """Whether the read lost removals it cannot recover: a mark was refused or had expired, or the
    calendar's read was started again. A folder that is merely new or gone loses none, though it
    is in `whole`."""
    dated_by: tuple[str, ...] = ()
    """The readers whose kept mark says since when removals may have been lost, where any were: the
    lasting row starts at the oldest of them. A reader of a folder that is gone is not among
    them."""
    from_no_mark: frozenset[str] = frozenset()
    """The mail folders read whole because no mark was kept for them, which are new unless the
    records hold items in them."""
    folder_marks: str | None = None
    """How the names of the source's folder readers start, where `marks` holds one for every folder
    the source has now, so that the chain drops the others."""
    standing: tuple[Span, ...] = ()
    """Spans the read cannot reach, such as events beyond the calendar's range, which the chain
    keeps in `coverage_gaps` in place of the source's earlier ones."""


@dataclass(frozen=True)
class SourceTaken:
    new: int
    again: int
    failed: tuple[str, ...] = ()
    """Each failed read's error text."""


@dataclass(frozen=True)
class Taken:
    by_source: Mapping[Source, SourceTaken]


class FollowOn(StrEnum):
    """The work a new happening starts (the chain, step 7)."""

    TAG_PEOPLE = "tag_people"
    WITHDRAW_ANSWERED_REQUEST = "withdraw_answered_request"
    PUT_CATEGORIES_ON_EVENTS = "put_categories_on_events"


@dataclass(frozen=True)
class FollowOns:
    """Each follow-on is given the happening and its new ID. Until each lands, its caller passes a
    function that does nothing."""

    tag_people: Callable[[Happening, int], None]
    withdraw_answered_request: Callable[[Happening, int], None]
    put_categories_on_events: Callable[[Happening, int], None]
    on_existing: Callable[[FollowOn], bool]
    """Whether the follow-on runs on items already on his account at setup: its setting's field
    (settings R-99; the chain, extension 2a)."""


def same_arrival(held: datetime | None | Unreadable, received: datetime | None) -> bool:
    """Whether the time received the records hold is the arrival's, compared as instants. No time
    on either side, or records that cannot be read, is not the same (records Q-193)."""
    return isinstance(held, datetime) and received is not None and held == received
