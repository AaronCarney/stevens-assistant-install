"""The records: the record of the product's work and of his account (Stevens project,
`docs/areas/records/design/records-store.md`). Other modules write to them through one method of
`Records` per kind of entry (`records-store-decisions/2026-12-22.md`).

No field takes an item's text or a secret's value: text is kept as a `ContentHash`, and work on a
secret names it.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Collection, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Self

from stevens_assistant.calls import Effect, Hidden, ItemVersion
from stevens_assistant.records import (
    contact_sets,
    coverage,
    flood_counts,
    left_items,
    marketing_kinds,
    sent_copies,
)
from stevens_assistant.records.answers import (
    NO_FOLDERS,
    Folders,
    Visible,
    describe,
    describe_count,
    describe_people,
    describe_who,
)
from stevens_assistant.records.counts import (
    ByDetail,
    ByField,
    ByKind,
    ByPerson,
    Count,
    Counted,
    CountedItem,
    Tally,
    Unit,
    count_records,
)
from stevens_assistant.records.coverage import Gap as CoverageGap
from stevens_assistant.records.coverage import StandingSpan
from stevens_assistant.records.happenings import (
    SAME_IDENTITY,
    AddressKind,
    Happened,
    Happening,
    Part,
    PersonOnItem,
    address_holder,
    fold_doubled_items,
    identity_types,
    item_by_identity,
    name_send,
    record_happening,
)
from stevens_assistant.records.contact_sets import (
    ContactSetAlreadyAnswered,
    ContactSetAnswer,
    KnownContactSets,
)
from stevens_assistant.records.flood_counts import FLOOD_WINDOW, NamedItem
from stevens_assistant.records.holders import people_time
from stevens_assistant.records.left_items import LeftItem, LeftReason
from stevens_assistant.records.lookups import (
    FIELDS,
    Address,
    Answer,
    Covered,
    Entry,
    Exact,
    Matching,
    Period,
    PersonDetail,
    Query,
    Refusal,
    Unreadable,
    look_up_records,
)
from stevens_assistant.records.people import (
    Contact,
    FoundPerson,
    Mail,
    Meetings,
    WhoIs,
    find_people,
    names_a_word,
    who_is,
)
from stevens_assistant.records.reads import (
    BookedEvent,
    Clash,
    ItemConcern,
    ItemHappening,
    Sender,
    find_arrival_time,
    find_booked_event_thread,
    find_item_concern,
    find_item_happenings,
    find_item_shown,
    find_item_subject,
    find_request_clashes,
)
from stevens_assistant.records.schema import SCHEMA, SCHEMA_VERSION
from stevens_assistant.records.sent_copies import (
    MissingReason,
    MissingSentCopy,
    PendingSentCopy,
    SentCopy,
)
from stevens_assistant.records.tags import (
    Level,
    NotRemoved,
    Removed,
    TagKind,
    every_person,
    people_concerned,
    remove_person_tag,
    tag_happening_people,
    tag_people,
)
from stevens_assistant.records.work_lookup import (
    HISTORY_ROWS,
    EntryItem,
    HistoryEntry,
    WorkLookup,
    look_up_work,
)
from stevens_assistant.store import Change, Row, Store, StoreName, open_store

__all__ = [
    "FIELDS",
    "FLOOD_WINDOW",
    "HISTORY_ROWS",
    "IMMUTABLE_ID",
    "ITEM_WORK",
    "NONE_NEEDED",
    "SCHEMA",
    "SCHEMA_VERSION",
    "Address",
    "AddressKind",
    "Answer",
    "ApprovalEntry",
    "BookedEvent",
    "ByDetail",
    "ByField",
    "ByKind",
    "ByPerson",
    "Clash",
    "Contact",
    "ContentHash",
    "Count",
    "Counted",
    "CountedItem",
    "CoverageGap",
    "Covered",
    "ContactSetAlreadyAnswered",
    "ContactSetAnswer",
    "Entry",
    "EntryItem",
    "Exact",
    "FoundPerson",
    "Happened",
    "Happening",
    "HistoryEntry",
    "ItemConcern",
    "ItemFloodCounts",
    "ItemHappening",
    "ItemShown",
    "KnownContactSets",
    "LeftForHimReason",
    "LeftItem",
    "LeftMark",
    "LeftReason",
    "Mail",
    "Matching",
    "Meetings",
    "MissingReason",
    "MissingSentCopy",
    "ModelsAnswer",
    "NotRemoved",
    "Outcome",
    "Part",
    "PendingSentCopy",
    "Period",
    "PersonDetail",
    "PersonOnItem",
    "Query",
    "NamedItem",
    "Records",
    "RecordsFloodCounts",
    "Refusal",
    "Removed",
    "Route",
    "Sender",
    "SentCopy",
    "SettingChange",
    "ShownField",
    "ShownKind",
    "TagKind",
    "Tally",
    "Unit",
    "Unreadable",
    "WhoIs",
    "Work",
    "WorkEntry",
    "WorkLookup",
    "approval",
    "deletion_warning",
    "describe",
    "describe_count",
    "describe_people",
    "describe_who",
    "names_a_word",
    "setting_level",
    "setting_part",
]

NONE_NEEDED = "none needed"
"""What `WorkEntry.approved_by` holds for an action that is not gated."""

IMMUTABLE_ID = "immutable id"
"""The identity type of an item named by Graph's immutable ID: a message, an event or a contact read
with `Prefer: IdType="ImmutableId"`. Every lane records those items under this name, so that one
item is never two (meta's ruling of 2026-12-22 1041). Another constant joins it only for an identity
of another kind, such as an event's iCalUId."""


def approval(number: int) -> str:
    """What `WorkEntry.approved_by` holds for work done on his approval, by its entry's number.
    `gate.approvals` stores this text and looks work up by it, so it must not change."""
    return f"approval {number}"


def deletion_warning(number: int) -> str:
    """What `WorkEntry.approved_by` holds for deleting for good on his answer to the warning,
    kept as approval entry `number` (approvals spec R-156)."""
    return f"deletion warning {number}"


def setting_part(setting: str, version: int, part: str) -> str:
    """What `WorkEntry.approved_by` holds for work a part of a setting decided, with the setting's
    version, so that the entry names the version that applied after the setting changes (R-101)."""
    return f"setting {_id(setting)} version {version} part {_id(part)}"


def setting_level(setting: str, version: int) -> str:
    """What `WorkEntry.approved_by` holds where no part covered the work and the setting's own level
    decided it (R-101)."""
    return f"setting {_id(setting)} version {version} own level"


_APPROVED_BY = re.compile(
    r"none needed|(?:approval|deletion warning) \d+"
    r"|setting \S+ version \d+ (?:part \S+|own level)"
)


def _id(name: str) -> str:
    if not name or re.search(r"\s", name):
        raise ValueError(f"a setting's or part's ID holds no space: {name!r}")
    return name


def _checked(entry: WorkEntry) -> WorkEntry:
    """Refuses what approved an action unless one of the functions above built it (R-101, R-109)."""
    if not _APPROVED_BY.fullmatch(entry.approved_by):
        raise ValueError(
            f"no known form says what approved this work: {entry.approved_by!r}"
        )
    return entry


class Outcome(StrEnum):
    DONE = "done"
    FAILED = "failed"
    UNKNOWN = "unknown"
    """Whether the work was done cannot be told, so it is never repeated (project R-127)."""
    NOT_DONE = "not done"
    """It was refused, or did nothing; `Work.why` says why."""


@dataclass(frozen=True)
class WorkEntry:
    """A piece of work as it starts. `key` is its idempotency key."""

    time: datetime
    action: str
    approved_by: str
    row: str | None = None
    key: str | None = None
    request: str | None = None
    session: str | None = None
    secret: str | None = None
    """The name of the secret saved or used, never its value (records R-62)."""
    preference: tuple[str, int] | None = None
    """The stated preference, by ID and version, whose case this work is (preferences design,
    Data)."""
    fields: str | None = None
    """For a write under a setting, each item field its conditions read with its hash, as a JSON
    object, against which a later run's are judged (writes design, "Pieces", the check against the
    same write; C-24)."""


class Route(StrEnum):
    """The routes by which a setting, a part or a named value changes (project spec R-131)."""

    DASHBOARD = "dashboard"
    OFFER_CONFIRMED = "offer confirmed"
    PROMPT_REFUSED = "prompt refused"
    END_REACHED = "end reached"
    FIRST_DEFAULT = "first default"
    UPDATE = "update"


@dataclass(frozen=True)
class SettingChange:
    """A first default or a change of a setting, one of its parts or a named value (records R-102,
    R-110). The values are code's own text, such as JSON, never a session's."""

    time: datetime
    """When the change took effect."""
    setting: str
    """The setting's ID, or a named value's name."""
    version: int
    """The setting's version once changed."""
    old: str | None
    """None for a first default."""
    new: str | None
    """None for a part whose end is reached."""
    route: Route
    part: str | None = None
    named_value: bool = False
    confirmed_by: int | None = None
    """The approval entry of his answer, where approvals FR-72's prompt was shown."""


@dataclass(frozen=True)
class ModelsAnswer:
    """What a model decided at a step, so that reports count it apart from code's decisions (reports
    R-236), or a model run that filled a schema and decided nothing (`decides` False)."""

    step: str
    model: str
    answer: str | None
    """A value of the step's fixed set, never the model's own text; None where it gave no answer,
    and always None where the run filled a schema (CH-14)."""
    cost: float | None
    """In US dollars, where it is known."""
    decides: bool = True
    """False for a run that filled a schema, such as wording a request; reports count only the rows
    that decide among a model's decisions (R-236, R-237)."""


@dataclass(frozen=True)
class Work:
    """A work entry as it stands; `outcome` is None until the work finishes."""

    number: int
    entry: WorkEntry
    outcome: Outcome | None
    finished: datetime | None
    items: tuple[ItemVersion, ...]
    why: str | None = None
    """Why it was not done, in code's words, for `Outcome.NOT_DONE` alone."""
    judged: ModelsAnswer | None = None
    """For a judgement alone: what decided it is a model."""
    destination: str | None = None
    """For a move alone: the folder the move's answer put the message in (records R-161)."""


@dataclass(frozen=True)
class ContentHash:
    """Stands in the record for a text or an attachment (project R-124)."""

    sha256: str

    @classmethod
    def of(cls, content: bytes) -> Self:
        return cls(hashlib.sha256(content).hexdigest())


@dataclass(frozen=True)
class ShownField:
    """One field of a prompt as he was shown it, with each text and attachment as its hash."""

    name: str
    values: tuple[str | ContentHash, ...]


@dataclass(frozen=True)
class ApprovalEntry:
    """His answer to a prompt, what he was shown, and the digests of the calls it binds."""

    time: datetime
    approved: bool
    shown: tuple[ShownField, ...]
    digests: tuple[str, ...]
    heads_up: tuple[str, ...]
    lapses: datetime | None
    """When the approval lapses unused; None for a refusal."""
    choice: str | None = None
    """The approving choice he tapped, as the prompt named it; None for a refusal or a prompt
    without choices (project R-124)."""
    choice_place: int | None = None
    """That choice's place among the prompt's choices, since two may share a label."""


class LeftForHimReason(StrEnum):
    """Why a run left an item for him: text built by code, never a session's words (records CH-14;
    chains `leave_for_him`)."""

    COULD_BE_IMPORTANT = "it could be important"
    NOT_QUITE_WITHIN_THE_WORK = "it is not quite within the work"
    PARTS_DISAGREE = "its parts disagree"
    COVER_CANNOT_TELL = "its cover cannot tell"
    CHECK_FAILED_TWICE = "a check on it failed twice"
    ATTACHMENT_HIDES_TEXT = "an attachment hides text"
    CHANGE_REFUSED = "a change to it was refused"
    """A move the server refused, or a category that cannot be made."""
    REFUSED_FOR_CONTENT = "Anthropic refused to read it"
    """Its own session was refused for its content (unasked-work R-201; meta's ruling of 2026-12-22
    13:16)."""
    JOB_STOPPED_FOR_CONTENT = (
        "Anthropic stopped the work it was part of for its content, so it may already be done"
    )
    """A background job it was part of was refused for its content part-way. Every item of the job
    is marked, so the words never say the item waits (meta's ruling on join item 4, 2026-12-22
    14:52; a report of each item done is for 0.2)."""
    HIDDEN_TEXT_UNCHECKED = "its hidden text could not be checked"
    """A new message whose HTML `read_arrival` could not check for hidden text, so no model read it
    (meta's placing of 2026-12-22 19:35; lane-a's words of 21:30)."""
    ASKING_NOT_BUILT = "its setting asks you first, which this version cannot do yet"
    """A marketing move whose setting asks him, which needs a group prompt while groups are off in
    0.1.0, so the message stays in the inbox (lane-a's words of 2026-12-22 21:30)."""


class ShownKind(StrEnum):
    MESSAGE = "message"
    EVENT = "event"


@dataclass(frozen=True)
class ItemShown:
    """How an item is shown: typed fields built by code from the item, never a session's or a
    model's words (records CH-14; group-runs design, Data). The records keep `title` through
    `strings` and `sender` through `people` (CH-16)."""

    kind: ShownKind
    title: str
    """A message's subject or an event's title."""
    when: datetime
    """A message's date or an event's start, with its zone."""
    sender: str | None = None
    """A message's sender's address; None for an event."""

    def text(self) -> str:
        """The item as a line of text, built where it is shown, such as "From a@b.com, 'Invoice',
        3 December 2026", or for an event "'Review', 3 December 2026 at 14:30 UTC". The date and
        the start are given in UTC, as the records hold times."""
        when = self.when.astimezone(UTC)
        day = f"{when.day} {when:%B %Y}"
        if self.kind is ShownKind.EVENT:
            title = f"'{self.title}'" if self.title else "no title"
            return f"{title}, {day} at {when:%H:%M} UTC"
        title = f"'{self.title}'" if self.title else "no subject"
        sender = f"From {self.sender}, " if self.sender else ""
        return f"{sender}{title}, {day}"


@dataclass(frozen=True)
class LeftMark:
    """An item a run left for him (assistant FR-77; group-runs design, Data)."""

    run_id: str
    """The run's ID; empty for work on one item outside a run."""
    item: str
    shown: ItemShown
    reason: LeftForHimReason
    time: datetime
    setting_id: str | None = None
    """The setting whose run left it; None for a run of his own request."""
    emergency: bool = False
    """The item's alert is an emergency (unasked-work FR-89), which is alerted whatever the setting's
    alert field says."""
    alert_due: bool = False
    """Whether an alert was due when the item was left: a setting's work (`setting_id` set) whose
    alert field was on, or an emergency. A later sweep reads this, never the field's current value,
    so that rows left while the field was off, and his own request's rows, are never alerted
    later."""
    alerted: datetime | None = None
    """When its items-left alert went; None until then (reports R-216)."""


class Records:
    def __init__(self, store: Store, *, visible: Visible) -> None:
        """`visible` is the hidden-text step's character pass, `arrivals.visible_text`, which the
        text the records give back applies to all text from others (arrivals R-114). It has no
        default, so that records made without it cannot give hidden text."""
        self._store = store
        self._visible = visible

    @classmethod
    def open(cls, folder: Path, key: Hidden[bytes] | bytes, *, visible: Visible) -> Self:
        """Opens the records, folding into one any item a mark held twice
        (`happenings.fold_doubled_items`). A store made at an older `SCHEMA_VERSION` is refused,
        and before 0.1.0 deleted first, so every index of `SCHEMA` is made with the store."""
        store = open_store(folder, StoreName.RECORDS, key, SCHEMA, version=SCHEMA_VERSION)
        with store.transaction() as change:
            fold_doubled_items(change, datetime.now(UTC))
        return cls(store, visible=visible)

    def close(self) -> None:
        self._store.close()

    def start_work(self, entry: WorkEntry) -> int:
        """Records work about to be done, and returns the entry's number."""
        with self._store.transaction() as change:
            rows = change(
                "INSERT INTO work (time, action, approved_by, row, key, request, session, secret,"
                " preference, fields) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING number",
                _given(_checked(entry)),
            )
        return _number(rows)

    def add_not_done(self, entry: WorkEntry, why: str) -> int:
        """Records what was refused or did nothing (project R-132, records R-145), and returns the
        entry's number. `why` is code's own text and holds none of a session's."""
        with self._store.transaction() as change:
            rows = change(
                "INSERT INTO work (time, action, approved_by, row, key, request, session, secret,"
                " preference, fields, outcome, finished, why)"
                " VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?1, ?12) RETURNING number",
                (*_given(_checked(entry)), Outcome.NOT_DONE.value, why),
            )
        return _number(rows)

    def add_judgement(
        self,
        entry: WorkEntry,
        judged: ModelsAnswer,
        outcome: Outcome,
        finished: datetime,
        items: tuple[ItemVersion, ...],
    ) -> int:
        """Records a judgement once it has ended, and returns the entry's number. It changes nothing, so
        one that a stop cut off needs no entry. Raises ValueError where a run that filled a schema
        carries an answer, since that answer is the model's own text (CH-14)."""
        if not judged.decides and judged.answer is not None:
            raise ValueError("a run that fills a schema records no answer")
        with self._store.transaction() as change:
            rows = change(
                "INSERT INTO work (time, action, approved_by, row, key, request, session, secret,"
                " preference, fields, outcome, finished, items, step, model, answer, cost, decides)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING number",
                (
                    *_given(_checked(entry)),
                    outcome.value,
                    _text(finished),
                    _items(items),
                    judged.step,
                    judged.model,
                    judged.answer,
                    judged.cost,
                    int(judged.decides),
                ),
            )
            number = _number(rows)
            _write_work_items(change, number, items)
        return number

    def finish_work(
        self,
        number: int,
        outcome: Outcome,
        time: datetime,
        items: tuple[ItemVersion, ...] = (),
        pending: PendingSentCopy | None = None,
        *,
        ends_pending: bool = False,
        destination: str | None = None,
    ) -> None:
        """Records how the work ended, and with it, in the same transaction, `pending`, the read of
        a send's sent copy still to be made, so that no stop between the two loses the read
        (`record_pending_sent_copy`; the review of E4.3 outcomes 3 to 5, fault 4). With
        `ends_pending`, the work's pending read, written before a send that then failed, ends in
        the same transaction instead (meta's merge review of E4.3, writes half item 5). Raises
        `LookupError` where the work has already ended, and `ValueError` where `pending` is out of
        form, is not for this work entry or is given with `ends_pending`; either way nothing is
        recorded. `destination` is, for a move, the folder its answer put the message in, which
        `move_work` matches."""
        if pending is not None and ends_pending:
            raise ValueError("a pending sent-copy read is either kept or ended, not both")
        if pending is not None:
            why = sent_copies.pending_refusal(pending)
            if why is None and pending.work != number:
                why = f"a pending sent-copy read for work entry {pending.work} ends no other"
            if why is not None:
                raise ValueError(why)
        with self._store.transaction() as change:
            rows = change(
                "UPDATE work SET outcome = ?, finished = ?, items = ?, destination = ?"
                " WHERE number = ? AND outcome IS NULL RETURNING number",
                (
                    outcome.value,
                    _text(time),
                    _items(items),
                    destination,
                    number,
                ),
            )
            if not rows:
                raise LookupError(f"no unfinished work has the number {number}")
            _write_work_items(change, number, items)
            if pending is not None:
                _insert_pending(change, pending)
            if ends_pending:
                change("DELETE FROM pending_sent_copies WHERE work = ?", (number,))

    def work(self, number: int) -> Work:
        rows = self._store.rows(
            f"SELECT {_WORK_COLUMNS} FROM work WHERE number = ?", (number,)
        )
        if not rows:
            raise LookupError(f"no work has the number {number}")
        return _work(rows[0])

    def done_work(self, key: str) -> Work | None:
        """The latest work with this idempotency key that was done, if any."""
        rows = self._store.rows(
            f"SELECT {_WORK_COLUMNS} FROM work WHERE key = ? AND outcome = ?"
            " ORDER BY number DESC LIMIT 1",
            (key, Outcome.DONE.value),
        )
        return _work(rows[0]) if rows else None

    def not_done_work(self, key: str) -> Work | None:
        """The latest work with this idempotency key recorded as not done, if any, so that a writer
        that may run twice records it once."""
        rows = self._store.rows(
            f"SELECT {_WORK_COLUMNS} FROM work WHERE key = ? AND outcome = ?"
            " ORDER BY number DESC LIMIT 1",
            (key, Outcome.NOT_DONE.value),
        )
        return _work(rows[0]) if rows else None

    def unknown_work(self, key: str) -> Work | None:
        """The latest work with this idempotency key whose outcome is unknown, unless work under the
        key was done after it, which is known to have landed. A later attempt that failed or was not
        done tells nothing of whether the unknown work landed, so it stays (lane-a's note of 1115;
        project R-127)."""
        rows = self._store.rows(
            f"SELECT {_WORK_COLUMNS} FROM work WHERE key = ? AND outcome = ?"
            " AND NOT EXISTS (SELECT 1 FROM work later WHERE later.key = work.key"
            " AND later.outcome = ? AND later.number > work.number)"
            " ORDER BY number DESC LIMIT 1",
            (key, Outcome.UNKNOWN.value, Outcome.DONE.value),
        )
        return _work(rows[0]) if rows else None

    def item_work(
        self, item: str, *, action: str | None = None, step: str | None = None
    ) -> list[Work]:
        """The done work whose `items` hold the item, by its ID matched exactly, newest first;
        narrowed to one action, and to one judgement step, where given (lane-a's note of 2026-12-22
        20:20: a take-up of a message skips a triage chain whose work on it is done)."""
        filters = ""
        given: list[str] = [item, Outcome.DONE.value]
        if action is not None:
            filters += " AND w.action = ?"
            given.append(action)
        if step is not None:
            filters += " AND w.step = ?"
            given.append(step)
        rows = self._store.rows(ITEM_WORK.format(filters=filters), tuple(given))
        return [_work(row) for row in rows]

    def move_work(self, message: str, after: datetime, folder: str) -> int | None:
        """The number of the product's move that put the message `message` in `folder`, or None:
        the newest done work whose `items` hold the ID and whose action is one of the two moving
        rows, where it finished after `after`, its destination is `folder`, and no happening names
        it yet. Under immutable IDs a message keeps its ID through every move, so a send of it or an
        earlier move also holds the ID. `after` is the latest of the item's latest happening before
        this move and the time his folders were last read before the read that found it (the folder
        list's mark time), since that read would have found a move made before it; it keeps a move
        the take-in never saw from being credited to a later one. Only the newest move
        counts: where it went elsewhere or a happening names it, a later move took the message on,
        and the move found is his (record-happening chain, step 5; records R-161, R-66; meta's R-66
        review, item 1). A move whose answer gave no destination is matched to no folder."""
        for done in self.item_work(message):
            if not _MOVES & set(done.entry.action.split("; ")):
                continue
            if done.finished is None or done.finished <= after:
                return None
            if done.destination != folder or self._store.rows(
                "SELECT 1 FROM happenings WHERE work = ? LIMIT 1", (done.number,)
            ):
                return None
            return done.number
        return None

    def work_by_key(self, key: str) -> list[Work]:
        """Every work entry with this idempotency key, whatever its outcome or none, newest first,
        so that a retry sees an earlier attempt that failed, ended unknown or has not ended."""
        rows = self._store.rows(
            f"SELECT {_WORK_COLUMNS} FROM work WHERE key = ? ORDER BY number DESC", (key,)
        )
        return [_work(row) for row in rows]

    def work_approved_by(self, approved_by: str) -> list[Work]:
        """Every work entry made under the approval or setting `approved_by`, newest first, so that
        the core's start finds the work of a call the last stop cut off (`docs/areas/approvals/
        design/gate.md`, "When a step fails")."""
        rows = self._store.rows(
            f"SELECT {_WORK_COLUMNS} FROM work WHERE approved_by = ? ORDER BY number DESC",
            (approved_by,),
        )
        return [_work(row) for row in rows]

    def unfinished_work(self) -> list[Work]:
        """The work that has started and not ended, oldest first."""
        rows = self._store.rows(
            f"SELECT {_WORK_COLUMNS} FROM work WHERE outcome IS NULL ORDER BY number"
        )
        return [_work(row) for row in rows]

    def look_up(self, query: Query) -> Answer | Refusal | Unreadable:
        """Finds entries by a typed query, with what the answer covered
        (`docs/design/chains/look-up-records.md`)."""
        return look_up_records(self._store, query)

    def find_people(self, words: str) -> tuple[FoundPerson, ...] | Unreadable:
        """Each person a name, address or number names
        (`docs/design/chains/tell-who-someone-is.md`, steps 2 and 3)."""
        return find_people(self._store, words)

    def who_is(
        self, person: int, now: datetime
    ) -> WhoIs | Refusal | Unreadable | None:
        """The fixed set of lookups for one person, or None where the records hold no such person
        (`docs/design/chains/tell-who-someone-is.md`, steps 3 and 5)."""
        return who_is(self._store, person, now)

    def count(self, count: Count) -> Counted | Refusal | Unreadable:
        """Counts distinct items in each part of a breakdown (lookups R-74)."""
        return count_records(self._store, count)

    def describe(self, answer: Answer, folders: Folders = NO_FOLDERS) -> str | Unreadable:
        """The text the lookup tool gives the session for an answer
        (`docs/design/chains/look-up-and-count.md`, step 5), with each folder of `folders` shown
        by its well-known name."""
        return describe(self._store, answer, self._visible, folders)

    def describe_count(
        self, count: Count, counted: Counted, folders: Folders = NO_FOLDERS
    ) -> str | Unreadable:
        """The text the count tool gives the session for a count."""
        return describe_count(self._store, count, counted, self._visible, folders)

    def describe_people(self, words: str, found: tuple[FoundPerson, ...]) -> str:
        """The text the person finder gives the session for the people the words found
        (`docs/design/chains/tell-who-someone-is.md`, step 4 and extension 4a)."""
        return describe_people(words, found, self._visible)

    def describe_who(self, who: WhoIs) -> str | Unreadable:
        """The text the who-is tool gives the session for one person
        (`docs/design/chains/tell-who-someone-is.md`, steps 3 and 5)."""
        return describe_who(self._store, who, self._visible)

    def find_request_clashes(
        self, start: datetime, end: datetime, leaving_out: tuple[str, str] | None = None
    ) -> tuple[Clash, ...] | Unreadable:
        """The events that clash with a span (`check_scheduling_request`, step 7)."""
        return find_request_clashes(self._store, start, end, leaving_out)

    def find_booked_event_thread(
        self, conversation: str
    ) -> BookedEvent | None | Unreadable:
        """The event the product booked from a thread (`new_mail`, step 8)."""
        return find_booked_event_thread(self._store, conversation)

    def find_item_happenings(
        self, kind: str, identity_type: str, identity: str, after: datetime
    ) -> tuple[ItemHappening, ...] | Unreadable:
        """An item's happenings after a time (`check_scheduling_request`, step 12)."""
        return find_item_happenings(self._store, kind, identity_type, identity, after)

    def find_arrival_time(
        self, kind: str, identity_type: str, identity: str
    ) -> datetime | None | Unreadable:
        """An item's time received, or None where the records hold none, which take-in's move
        pairing compares (records Q-193; `reads.find_arrival_time`)."""
        return find_arrival_time(self._store, kind, identity_type, identity)

    def find_item_concern(self, identity: str) -> ItemConcern | None | Unreadable:
        """The item a prepared entry concerns, with its sender and unverified mark (the dashboard's
        prepared-work view, work-pages "Data", `concerns`)."""
        return find_item_concern(self._store, identity)

    def find_item_shown(self, identity: str) -> ItemShown | None | Unreadable:
        """How the item whose identity is `identity` is shown, built from its recorded happenings,
        for the core's `leave_for_him`, whose callers give the identity alone (chains
        `leave_for_him`). None where the records hold no one such message or event, or no time for
        it (`reads.find_item_shown`)."""
        facts = find_item_shown(self._store, identity)
        if facts is None or isinstance(facts, Unreadable):
            return facts
        return ItemShown(ShownKind(facts.kind), facts.title, facts.when, facts.sender)

    def find_item_subject(self, identity_type: str, identity: str) -> str | None | Unreadable:
        """An item's latest subject, which names an event a raised request clashes with (the
        dashboard's prepared-work view, work-pages "Data", `what`)."""
        return find_item_subject(self._store, identity_type, identity)

    def record_happening(self, happening: Happening) -> int | None:
        """Records a happening on his account (`docs/design/chains/record-happening.md`), and
        returns its ID, or None where it was already recorded."""
        return record_happening(self._store, happening)

    def add_flood_count(
        self, address: str, verified: bool, at: datetime, item: NamedItem | None = None
    ) -> None:
        """Counts one item from `address` for the flood check, deleting counts older than the
        window, and not counting again an `item` counted already (unasked-work R-198).
        `RecordsFloodCounts.add`, and `ItemFloodCounts.add` with its item."""
        flood_counts.add(self._store, address, verified, at, item)

    def flood_count_since(self, address: str, verified: bool, start: datetime) -> int:
        """How many items from `address`, of the same verified state, were counted from `start`.
        `RecordsFloodCounts.since`."""
        return flood_counts.since(self._store, address, verified, start)

    def is_flood_item(self, item: NamedItem) -> bool:
        """Whether the records mark the item, a `Happening` or a `LeftItem`, a flood's, which no
        model reads in unasked work (unasked-work R-198, R-199). It is read where no entry of the
        item is: new_mail reads it before it counts, so that an item `take_up_left_items` starts it
        on again is still a flood's."""
        return flood_counts.is_flood_item(self._store, item)

    def look_up_work(
        self, lookup: WorkLookup
    ) -> tuple[HistoryEntry, ...] | Refusal | Unreadable:
        """The product's work of the rows asked, newest first, for the dashboard's history
        (`docs/areas/records/areas/lookups/design/lookups.md`, "A work lookup")."""
        return look_up_work(self._store, lookup)

    def tag_people(
        self,
        person_id: int,
        *,
        kinds: Sequence[TagKind],
        decide_level: Callable[[TagKind], Level],
        time: datetime,
    ) -> None:
        """Puts on the person each kind of tag he asked for that applies to them
        (`docs/design/chains/tag-people.md`)."""
        tag_people(
            self._store, person_id, kinds=kinds, decide_level=decide_level, time=time
        )

    def people_concerned(self, happening: int) -> tuple[int, ...]:
        """Each person the happening concerns: the holder of each of its addresses at its item's
        people time (lookups R-73)."""
        return people_concerned(self._store, happening)

    def every_person(self) -> tuple[int, ...]:
        """Each person in the records, by ID, for a run over the people already in them."""
        return every_person(self._store)

    def tag_happening_people(
        self,
        happening: int,
        *,
        kinds: Sequence[TagKind],
        decide_level: Callable[[TagKind], Level],
        time: datetime,
    ) -> None:
        """Runs `tag_people` for each person the happening concerns (settings R-163, R-180)."""
        tag_happening_people(
            self._store, happening, kinds=kinds, decide_level=decide_level, time=time
        )

    def remove_person_tag(
        self, entry_number: int, *, time: datetime
    ) -> Removed | NotRemoved:
        """Takes off the tag a work entry put on, from the history
        (`docs/design/chains/reverse-from-history.md`, extension 2a)."""
        return remove_person_tag(self._store, entry_number, time=time)

    def add_setting_change(self, change: SettingChange) -> int:
        """Records a first default or a change, as a work entry and its setting change in one
        transaction, and returns the work entry's number. The work names his confirmation where
        there was one, and otherwise that it needed none (R-109, R-110)."""
        return self.add_setting_changes([change])[0]

    def add_setting_changes(self, changes: Sequence[SettingChange]) -> list[int]:
        """Records several changes, each as `add_setting_change` does, all in one transaction, so
        that the changes one answer made are recorded all or none. Returns the work entries'
        numbers in order.

        A change whose setting, version, target, part, approval entry, old and new values, route
        and time the records already hold is taken as recorded: its entry's number is returned and
        nothing is written for it. The look and the write are in the one transaction, so two
        writers that each found a version unrecorded record it once (E6.7, review item 9): each
        writer of a version's record carries the route and time the settings store keeps for that
        version (`chains.store_setting_change`). A resend that changes nothing is recorded against
        the version in force by its own route and at its own time, so each resend is a record of
        its own, not merged into the version's or an earlier resend's (E6.7 round 3, N2). A UNIQUE
        index cannot hold this, since `part` and `approval` are NULL for most changes and SQLite
        takes no two NULLs as equal."""
        numbers: list[int] = []
        with self._store.transaction() as write:
            for change in changes:
                target = (
                    "part"
                    if change.part is not None
                    else "named value"
                    if change.named_value
                    else "setting"
                )
                found = write(
                    "SELECT work FROM setting_changes WHERE setting = ? AND version = ?"
                    " AND target = ? AND part IS ? AND approval IS ? AND old_value IS ?"
                    " AND new_value IS ? AND route = ? AND took_effect = ? ORDER BY id LIMIT 1",
                    (
                        change.setting,
                        change.version,
                        target,
                        change.part,
                        change.confirmed_by,
                        change.old,
                        change.new,
                        change.route.value,
                        _text(change.time),
                    ),
                )
                if found:
                    numbers.append(int(str(found[0][0])))
                    continue
                approved_by = (
                    NONE_NEEDED
                    if change.confirmed_by is None
                    else approval(change.confirmed_by)
                )
                when = _text(change.time)
                number = _number(
                    write(
                        "INSERT INTO work (time, action, approved_by, outcome, finished)"
                        " VALUES (?1, ?2, ?3, ?4, ?1) RETURNING number",
                        (when, SETTING_CHANGED, approved_by, Outcome.DONE.value),
                    )
                )
                write(
                    "INSERT INTO setting_changes (target, setting, part, version, old_value,"
                    " new_value, took_effect, route, approval, work)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        target,
                        change.setting,
                        change.part,
                        change.version,
                        change.old,
                        change.new,
                        when,
                        change.route.value,
                        change.confirmed_by,
                        number,
                    ),
                )
                numbers.append(number)
        return numbers

    def setting_change(self, work: int) -> SettingChange:
        """The setting change that work entry `work` made."""
        rows = self._store.rows(f"{_SETTING_CHANGE_COLUMNS} WHERE work = ?", (work,))
        if not rows:
            raise LookupError(f"no setting change has the work entry {work}")
        return _setting_change(rows[0])

    def setting_changes_confirmed_by(self, entry: int) -> tuple[SettingChange, ...]:
        """The setting changes that name approval entry `entry` as his answer, in the order
        recorded. A step the gate may run again with the same answer reads by it what it already
        recorded (`gate.md`, "Order of steps")."""
        return tuple(
            _setting_change(row)
            for row in self._store.rows(
                f"{_SETTING_CHANGE_COLUMNS} WHERE approval = ? ORDER BY id", (entry,)
            )
        )

    def setting_version_works(
        self, setting: str, version: int, *, named_value: bool, confirmed_by: int | None
    ) -> tuple[int, ...]:
        """The work entries that record this version of a setting, its parts included, or of a
        named value, naming approval entry `confirmed_by` as his answer, or no answer where it is
        None; in the order recorded. A step that records a stored version reads by it whether the
        version is recorded already, as after a stop between the records' commit and the settings
        store's mark (`settings.store`, `recorded`)."""
        return tuple(
            int(str(row[0]))
            for row in self._store.rows(
                "SELECT work FROM setting_changes WHERE setting = ? AND version = ?"
                " AND (target = 'named value') = ? AND approval IS ? ORDER BY id",
                (setting, version, int(named_value), confirmed_by),
            )
        )

    def add_approval(self, entry: ApprovalEntry) -> int:
        """Records his answer, and returns the entry's number."""
        shown = [
            [
                field.name,
                [
                    {"sha256": value.sha256}
                    if isinstance(value, ContentHash)
                    else value
                    for value in field.values
                ],
            ]
            for field in entry.shown
        ]
        with self._store.transaction() as change:
            rows = change(
                "INSERT INTO approvals (time, approved, shown, digests, heads_up, lapses, choice,"
                " choice_place) VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING number",
                (
                    _text(entry.time),
                    int(entry.approved),
                    json.dumps(shown, ensure_ascii=False),
                    json.dumps(entry.digests),
                    json.dumps(entry.heads_up, ensure_ascii=False),
                    None if entry.lapses is None else _text(entry.lapses),
                    entry.choice,
                    entry.choice_place,
                ),
            )
        return _number(rows)

    def approval(self, number: int) -> ApprovalEntry:
        rows = self._store.rows(
            "SELECT time, approved, shown, digests, heads_up, lapses, choice, choice_place"
            " FROM approvals"
            " WHERE number = ?",
            (number,),
        )
        if not rows:
            raise LookupError(f"no approval has the number {number}")
        time, approved, shown, digests, heads_up, lapses, choice, place = rows[0]
        return ApprovalEntry(
            time=datetime.fromisoformat(str(time)),
            approved=bool(approved),
            shown=tuple(
                ShownField(
                    name,
                    tuple(
                        ContentHash(value["sha256"])
                        if isinstance(value, dict)
                        else value
                        for value in values
                    ),
                )
                for name, values in _shown(str(shown))
            ),
            digests=tuple(json.loads(str(digests))),
            heads_up=tuple(json.loads(str(heads_up))),
            lapses=None if lapses is None else datetime.fromisoformat(str(lapses)),
            choice=None if choice is None else str(choice),
            choice_place=None if place is None else int(str(place)),
        )

    def record_sent_copy(self, copy: SentCopy) -> None:
        """Records what was read back of a sent message, beside its send's work entry (records
        R-108), and ends its pending read. Raises ValueError where a field is out of form, the work
        entry does not exist, or a copy or its absence is already recorded for it: a send has one
        copy, recorded once."""
        why = sent_copies.refusal(copy)
        if why is not None:
            raise ValueError(why)
        with self._store.transaction() as change:
            _check_no_copy_yet(change, copy.work, "a sent copy")
            change(
                "INSERT INTO sent_copies (work, internet_message_id, message_hash, text_hash,"
                " submitted_hash, read, mark) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (copy.work, copy.internet_message_id, copy.message_hash, copy.text_hash,
                 copy.submitted_hash, _text(copy.read), copy.mark),
            )
            change("DELETE FROM pending_sent_copies WHERE work = ?", (copy.work,))
            name_send(change, copy.internet_message_id)

    def sent_copy(self, work: int) -> SentCopy | None:
        """The sent copy recorded for the send's work entry `work`, or None where none is."""
        rows = self._store.rows(
            "SELECT internet_message_id, message_hash, text_hash, submitted_hash, read, mark"
            " FROM sent_copies WHERE work = ?",
            (work,),
        )
        if not rows:
            return None
        message_id, message_hash, text_hash, submitted_hash, read, mark = rows[0]
        return SentCopy(
            work, str(message_id), str(message_hash), str(text_hash), str(submitted_hash),
            datetime.fromisoformat(str(read)), None if mark is None else str(mark),
        )

    def mark_left(self, left: LeftMark) -> None:
        """Marks an item left for him, with how it is shown and its reason, so that the run's report
        lists it in a part of its own (many-items reports R-239; group-runs design, Data), adding
        the item and its sender where the records hold none. A run leaves an item once: a second
        mark of the same item in the same run keeps the first, its reason included. Work outside a
        run is kept each time. `left.alerted` is not read; `mark_alerted` and
        `mark_alerted_outside_run` set it. Raises ValueError for an empty item ID or a time without
        a zone, as `leave_item` does, for an alert due or an emergency with no setting, and for an
        emergency with no alert due (unasked-work FR-89)."""
        shown = left.shown
        if not left.item.strip():
            raise ValueError("a left mark names its item")
        if left.time.utcoffset() is None or shown.when.utcoffset() is None:
            raise ValueError("a left mark's times need an offset")
        if left.setting_id is None and (left.alert_due or left.emergency):
            raise ValueError("an alert due or an emergency is a setting's work: name the setting")
        if left.emergency and not left.alert_due:
            raise ValueError("an emergency is always alerted: its alert is due")
        with self._store.transaction() as change:
            item = _item_row(change, shown.kind.value, left.item)
            if left.run_id and change(
                "SELECT 1 FROM left_for_him WHERE run_id = ? AND item = ?", (left.run_id, item)
            ):
                return
            sender, address = (
                _sender(change, item, shown.sender, shown.when, left.time)
                if shown.sender
                else (None, None)
            )
            change(
                "INSERT INTO left_for_him (run_id, item, kind, title, shown_when, sender,"
                " sender_address, reason, time, setting_id, emergency, alert_due)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    left.run_id,
                    item,
                    shown.kind.value,
                    _string(change, shown.title),
                    _text(shown.when),
                    sender,
                    address,
                    left.reason.value,
                    _text(left.time),
                    left.setting_id,
                    int(left.emergency),
                    int(left.alert_due),
                ),
            )

    def left(self, run_id: str) -> tuple[LeftMark, ...]:
        """The items the run left for him, in the order they were marked."""
        rows = self._store.rows(
            f"{_LEFT_MARKS} WHERE l.run_id = ? ORDER BY l.number", (run_id,)
        )
        return tuple(_left_mark(row) for row in rows)

    def mark_alerted(self, run_id: str, items: Sequence[str], when: datetime) -> None:
        """Marks the named items of the run alerted (reports R-216). A mark already alerted keeps its
        time. Raises ValueError for an empty run ID, since work outside a run is marked by
        `mark_alerted_outside_run`, and for a time without a zone."""
        if not run_id:
            raise ValueError("mark_alerted is for a run's rows: name the run")
        if when.utcoffset() is None:
            raise ValueError("an alert's time needs an offset")
        with self._store.transaction() as change:
            for item in items:
                change(
                    "UPDATE left_for_him SET alerted = ? WHERE run_id = ? AND alerted IS NULL"
                    f" AND item IN (SELECT id FROM items WHERE {SAME_IDENTITY} AND identity = ?)",
                    (_text(when), run_id, identity_types(IMMUTABLE_ID), item),
                )

    def mark_alerted_outside_run(self, mark: LeftMark, when: datetime) -> None:
        """Marks alerted the rows of work outside a run that have `mark`'s item, item kind, setting
        ID and reason and are not yet alerted (reports R-216). The reason is part of the match,
        since a new reason for the same item is a new alert, so a row with another reason is still
        to be alerted. Raises ValueError for a mark with a run ID or a time without a zone."""
        if mark.run_id:
            raise ValueError("this mark is a run's: mark it with mark_alerted")
        if when.utcoffset() is None:
            raise ValueError("an alert's time needs an offset")
        with self._store.transaction() as change:
            change(
                "UPDATE left_for_him SET alerted = ? WHERE run_id = '' AND alerted IS NULL"
                f" AND item IN (SELECT id FROM items WHERE {SAME_IDENTITY} AND identity = ?)"
                " AND kind = ? AND setting_id IS ? AND reason = ?",
                (
                    _text(when),
                    identity_types(IMMUTABLE_ID),
                    mark.item,
                    mark.shown.kind.value,
                    mark.setting_id,
                    mark.reason.value,
                ),
            )

    def unalerted(self) -> tuple[LeftMark, ...]:
        """Every mark whose alert has not gone, oldest first, for the core's start (group-runs
        design, "When a step fails"). Marks with no alert due, his own request's included, are among
        them: the sweep keeps those with `alert_due`."""
        rows = self._store.rows(
            f"{_LEFT_MARKS} WHERE l.alerted IS NULL ORDER BY l.time, l.number"
        )
        return tuple(_left_mark(row) for row in rows)

    def record_missing_sent_copy(self, missing: MissingSentCopy) -> None:
        """Records that a send's sent copy was not found after the bounded reads, and ends its
        pending read. Raises ValueError where the work entry does not exist or a copy or its
        absence is already recorded for it."""
        with self._store.transaction() as change:
            _check_no_copy_yet(change, missing.work, "a missing sent copy")
            change(
                "INSERT INTO missing_sent_copies (work, reason, read) VALUES (?, ?, ?)",
                (missing.work, missing.reason.value, _text(missing.read)),
            )
            change("DELETE FROM pending_sent_copies WHERE work = ?", (missing.work,))

    def missing_sent_copy(self, work: int) -> MissingSentCopy | None:
        """The absence recorded for the send's work entry `work`, or None where none is."""
        rows = self._store.rows(
            "SELECT reason, read FROM missing_sent_copies WHERE work = ?", (work,)
        )
        if not rows:
            return None
        reason, read = rows[0]
        return MissingSentCopy(work, MissingReason(str(reason)), datetime.fromisoformat(str(read)))

    def record_pending_sent_copy(self, pending: PendingSentCopy) -> None:
        """Records that a send's sent copy is still to be read, so that the read survives the
        process ending. Raises ValueError where a field is out of form, the work entry does not
        exist, a read is already pending for it, or its copy or absence is already recorded."""
        why = sent_copies.pending_refusal(pending)
        if why is not None:
            raise ValueError(why)
        with self._store.transaction() as change:
            _insert_pending(change, pending)

    def pending_sent_copies(self) -> list[PendingSentCopy]:
        """Every sent-copy read still to be made, soonest due first."""
        rows = self._store.rows(
            "SELECT work, item, due, submitted_hash FROM pending_sent_copies ORDER BY due, work"
        )
        return [
            PendingSentCopy(int(str(work)), str(item), datetime.fromisoformat(str(due)), str(digest))
            for work, item, due, digest in rows
        ]

    def keep_marketing_kind(self, item: ItemVersion, kind: str, time: datetime) -> None:
        """Keeps the kind judged for the item, in place of any kept before
        (`move_marketing_out_of_inbox`, step 4; settings spec R-163)."""
        marketing_kinds.keep_marketing_kind(self._store, item, kind, time)

    def marketing_kind(self, item: ItemVersion) -> str | None:
        """The kind kept for the item, or None where none was."""
        return marketing_kinds.marketing_kind(self._store, item)

    def leave_item(
        self, kind: str, identity: str, reason: LeftReason, left_by: str, time: datetime
    ) -> int:
        """Records that unasked work left the item, adding the item where the records hold none, and
        returns the row's number. An item already left keeps its row, whose number is returned.
        Raises `ValueError` where nothing is named as leaving it or the time has no offset."""
        why = left_items.refusal(left_by, time)
        if why is not None:
            raise ValueError(why)
        with self._store.transaction() as change:
            item = _item_row(change, kind, identity)
            left = change(
                "SELECT number FROM left_items WHERE item = ? AND taken_up IS NULL", (item,)
            )
            if left:
                return _number(left)
            rows = change(
                "INSERT INTO left_items (item, reason, left_by, left_at) VALUES (?, ?, ?, ?)"
                " RETURNING number",
                (item, reason.value, left_by, _text(time)),
            )
        return _number(rows)

    def left_items(self) -> list[LeftItem]:
        """The items still left, oldest first, the number breaking ties."""
        rows = self._store.rows(
            "SELECT l.number, i.kind, i.identity, l.reason, l.left_by, l.left_at"
            " FROM left_items l JOIN items i ON i.id = l.item WHERE l.taken_up IS NULL"
            " ORDER BY l.left_at, l.number"
        )
        return [
            LeftItem(
                int(str(number)), str(kind), str(identity), LeftReason(str(reason)), str(left_by),
                datetime.fromisoformat(str(left)),
            )
            for number, kind, identity, reason, left_by, left in rows
        ]

    def take_up_left_item(self, number: int, time: datetime) -> None:
        """Marks the left item's row taken up. Raises `LookupError` where no row has the number and
        `ValueError` where it is already taken up or the time has no offset."""
        why = left_items.time_refusal(time)
        if why is not None:
            raise ValueError(why)
        with self._store.transaction() as change:
            rows = change("SELECT taken_up FROM left_items WHERE number = ?", (number,))
            if not rows:
                raise LookupError(f"no left item has the number {number}")
            if rows[0][0] is not None:
                raise ValueError(f"left item {number} is already taken up")
            change("UPDATE left_items SET taken_up = ? WHERE number = ?", (_text(time), number))

    def put_contact_set(
        self,
        contact_ids: Collection[str],
        run_id: str,
        time: datetime,
        line_ids: Sequence[str],
    ) -> int:
        """Records the set of contacts, by their ordinary Graph IDs, as put to him by the run
        `run_id` and waiting for his approval (`find_duplicate_contacts`, step 5), with the contacts
        `line_ids` that the group's lines name, kept in their order, and returns the row's number. Raises `ValueError`
        where it holds fewer than two contacts or an empty ID, the run's ID is empty, the lines name
        none or a contact outside the set, the time has no offset, or a contact is in a set still
        waiting, since two merges must never act on one contact. The store refuses a second set for
        one run."""
        why = contact_sets.refusal(contact_ids, run_id, time, line_ids)
        if why is not None:
            raise ValueError(why)
        ids = sorted(set(contact_ids))
        with self._store.transaction() as change:
            for (held,) in change("SELECT contacts FROM contact_sets WHERE answer IS NULL"):
                if set(json.loads(str(held))) & set(ids):
                    raise ValueError("a contact of the set is in a set still waiting")
            rows = change(
                "INSERT INTO contact_sets (contacts, lines, run_id, put) VALUES (?, ?, ?, ?)"
                " RETURNING number",
                (json.dumps(ids), json.dumps(list(line_ids)), run_id, _text(time)),
            )
        return _number(rows)

    def answer_contact_set(self, run_id: str, answer: ContactSetAnswer, time: datetime) -> None:
        """Records how the waiting set the run `run_id` put left waiting: approved, turned down (the
        chain's extension 7a), lapsed (5a) or failed (5a, 7b or a line not done). Raises
        `LookupError` where no set is of that run, `ContactSetAlreadyAnswered` where it is answered
        and `ValueError` where the time has no offset."""
        why = contact_sets.time_refusal(time)
        if why is not None:
            raise ValueError(why)
        with self._store.transaction() as change:
            rows = change("SELECT answer FROM contact_sets WHERE run_id = ?", (run_id,))
            if not rows:
                raise LookupError("no contact set is of this run")
            if rows[0][0] is not None:
                raise contact_sets.ContactSetAlreadyAnswered("the run's contact set is answered")
            change(
                "UPDATE contact_sets SET answer = ?, answered = ? WHERE run_id = ?",
                (answer.value, _text(time), run_id),
            )

    def contact_set_lines(self, run_id: str) -> tuple[str, ...]:
        """The contacts the lines of the set of the run `run_id` name, in the lines' order. Raises
        `LookupError` where no set is of that run."""
        rows = self._store.rows("SELECT lines FROM contact_sets WHERE run_id = ?", (run_id,))
        if not rows:
            raise LookupError("no contact set is of this run")
        return tuple(json.loads(str(rows[0][0])))

    def waiting_set_lines(self, contact_id: str) -> tuple[str, ...] | None:
        """The contacts the lines of the waiting set that holds `contact_id` name, in the lines'
        order, or None where no waiting set holds it. No contact is in two waiting sets."""
        rows = self._store.rows("SELECT contacts, lines FROM contact_sets WHERE answer IS NULL")
        return contact_sets.lines_of(((str(a), str(b)) for a, b in rows), contact_id)

    def known_contact_sets(self) -> KnownContactSets:
        """The sets still waiting and those he turned down, in the order put (the chain's step
        4)."""
        rows = self._store.rows(
            "SELECT contacts, answer FROM contact_sets"
            " WHERE answer IS NULL OR answer = ? ORDER BY number",
            (ContactSetAnswer.TURNED_DOWN.value,),
        )
        sets = [(tuple(json.loads(str(ids))), answer) for ids, answer in rows]
        return KnownContactSets(
            tuple(ids for ids, answer in sets if answer is None),
            tuple(ids for ids, answer in sets if answer is not None),
        )

    def reader_mark(self, reader: str) -> str | None:
        """The mark `reader` kept last, or None where it has kept none. `reader` says whose mark it is
        and over what folder or list."""
        rows = self._store.rows(
            "SELECT mark FROM reader_marks WHERE reader = ?", (reader,)
        )
        return str(rows[0][0]) if rows else None

    def keep_reader_mark(self, reader: str, mark: str, time: datetime) -> None:
        """Keeps `mark`, the delta link or token Graph returned to `reader`, in place of its old one. No
        other reader's mark moves (mail spec R-316, R-317)."""
        with self._store.transaction() as change:
            change(
                "INSERT INTO reader_marks (reader, mark, time) VALUES (?, ?, ?)"
                " ON CONFLICT (reader) DO UPDATE SET mark = excluded.mark, time = excluded.time",
                (reader, mark, _text(time)),
            )

    def reader_mark_kept(self, reader: str) -> datetime | None:
        """When `reader` kept its mark, or None where it has kept none."""
        rows = self._store.rows("SELECT time FROM reader_marks WHERE reader = ?", (reader,))
        return datetime.fromisoformat(str(rows[0][0])) if rows else None

    def reader_names(self, prefix: str) -> frozenset[str]:
        """The names of the readers that start with `prefix` and have a mark kept. The prefix is
        matched as text."""
        rows = self._store.rows(
            "SELECT reader FROM reader_marks WHERE substr(reader, 1, length(?1)) = ?1",
            (prefix,),
        )
        return frozenset(str(name) for (name,) in rows)

    def drop_reader_marks(
        self, prefix: str, *, seen: AbstractSet[str], keep: AbstractSet[str]
    ) -> None:
        """Drops the mark of each reader whose name starts with `prefix`, is in `seen` and is not in
        `keep`: the readers of folders that are gone. A reader not in `seen` kept its first mark
        after the caller looked, so the caller cannot say its folder is gone. The prefix is matched
        as text."""
        with self._store.transaction() as change:
            rows = change(
                "SELECT reader FROM reader_marks WHERE substr(reader, 1, length(?1)) = ?1",
                (prefix,),
            )
            for row in rows:
                if str(row[0]) in seen and str(row[0]) not in keep:
                    change("DELETE FROM reader_marks WHERE reader = ?", (str(row[0]),))

    def marks_kept_since(self, prefix: str) -> datetime | None:
        """When the oldest of the marks of the readers whose names start with `prefix` was kept, or
        None where none is kept: where a source's missed changes begin (take-in, core-start step 1).
        The prefix is matched as text, not as a pattern."""
        rows = self._store.rows(
            "SELECT min(time) FROM reader_marks WHERE substr(reader, 1, length(?1)) = ?1",
            (prefix,),
        )
        oldest = rows[0][0] if rows else None
        return None if oldest is None else datetime.fromisoformat(str(oldest))

    def reach_source(self, source: str, kind: str, time: datetime) -> None:
        """Keeps the time setup first reached the source for the kind; a later call changes
        nothing."""
        coverage.reach_source(self._store, source, kind, time)

    def open_gap(
        self, source: str, kind: str, since: datetime, until: datetime, why: str
    ) -> int:
        """Keeps a span of the source's items of the kind the record does not hold; gives its ID."""
        return coverage.open_gap(self._store, source, kind, since, until, why)

    def close_gap(self, gap: int) -> None:
        """Removes a span, once the record holds it."""
        coverage.close_gap(self._store, gap)

    def gaps(self, source: str, kind: str) -> tuple[CoverageGap, ...]:
        """The spans of the source's items of the kind the record does not hold, earliest first."""
        return coverage.gaps(self._store, source, kind)

    def replace_standing(
        self,
        source: str,
        kind: str,
        spans: Sequence[StandingSpan],
        *,
        keep: frozenset[int],
    ) -> None:
        """Writes the spans no read can reach in place of the source's and kind's gaps, leaving
        those in `keep` and every row that could not be taken in, which lasts for good. The spans
        are of this kind only."""
        coverage.replace_standing(self._store, source, kind, spans, keep=keep)

    def held_items(
        self, source: str, kind: str, location: str, *, with_removed: bool = False
    ) -> frozenset[str]:
        """The identities of the items of the kind in `location`, given by the source and not
        removed, or removed too where `with_removed`."""
        return coverage.held_items(
            self._store, source, kind, location, with_removed=with_removed
        )

    def earliest_held(self, source: str, kind: str, location: str) -> datetime | None:
        """The earliest time of the source's happenings on the items `held_items` gives for
        `location`, or None where it gives none. That is when the source dates it, or when it was
        found, so never later than the product first found one of them."""
        rows = self._store.rows(
            "SELECT min(h.time) FROM items i JOIN strings s ON s.id = i.location"
            " JOIN happenings h ON h.item = i.id"
            " WHERE i.kind = ? AND s.value = ? AND h.source = ?"
            " AND (SELECT happened FROM happenings WHERE item = i.id"
            " ORDER BY time DESC, id DESC LIMIT 1) <> 'removed'",
            (kind, location, source),
        )
        earliest = rows[0][0] if rows else None
        return None if earliest is None else datetime.fromisoformat(str(earliest))

    def item_place(
        self, kind: str, identity_type: str, identity: str
    ) -> coverage.Place | None:
        """Where the record holds the item, removed or not, or None where it holds no such
        item."""
        return coverage.item_place(self._store, kind, identity_type, identity)

    def items_with_field(self, kind: str, name: str, value: str) -> tuple[str, ...]:
        """The identities of the items of the kind with a happening whose field `name` holds
        `value`, removed items among them."""
        return coverage.items_with_field(self._store, kind, name, value)


SETTING_CHANGED = "setting changed"
"""The action of the work entry for a setting change."""

_WORK_COLUMNS = (
    "number, time, action, approved_by, row, key, request, session, secret, preference, fields,"
    " outcome, finished, items, why, step, model, answer, cost, decides, destination"
)

ITEM_WORK = (
    "SELECT "
    + ", ".join(f"w.{column.strip()}" for column in _WORK_COLUMNS.split(","))
    + " FROM work_items i JOIN work w ON w.number = i.work"
    " WHERE i.item = ? AND w.outcome = ?{filters} ORDER BY i.work DESC"
)
"""The done work on one item through `work_items`; `{filters}` takes `item_work`'s narrowing."""


_MOVES = frozenset({Effect.MOVING_A_MESSAGE.value, Effect.MOVING_TO_DELETED_ITEMS_OR_JUNK.value})
"""The actions of a work entry that moves a message, which `move_work` looks for; `writes` joins an
entry's actions with "; "."""


def _write_work_items(change: Change, number: int, items: tuple[ItemVersion, ...]) -> None:
    """Writes the entry's items into `work_items` (`schema.WORK_ITEMS`). The entry has none there
    yet: `add_judgement` makes it, and `finish_work` writes `items` once, on work not yet ended."""
    for each in items:
        change(
            "INSERT OR IGNORE INTO work_items (item, work) VALUES (?, ?)", (each.item, number)
        )


_LEFT_MARKS = (
    "SELECT l.run_id, i.identity, l.kind, s.value, l.shown_when, a.address, l.reason, l.time,"
    " l.setting_id, l.emergency, l.alert_due, l.alerted"
    " FROM left_for_him l JOIN items i ON i.id = l.item"
    " JOIN strings s ON s.id = l.title LEFT JOIN addresses a ON a.id = l.sender_address"
)


class RecordsFloodCounts:
    """`arrivals.FloodCounts` kept in the records' `flood_counts` table, so that the counts last
    across a restart (unasked-work R-198). `add` deletes the counts older than `FLOOD_WINDOW`."""

    def __init__(self, records: Records) -> None:
        self._records = records

    def add(self, address: str, verified: bool, at: datetime) -> None:
        self._records.add_flood_count(address, verified, at)

    def since(self, address: str, verified: bool, start: datetime) -> int:
        return self._records.flood_count_since(address, verified, start)

    def for_item(self, item: NamedItem) -> ItemFloodCounts:
        """The counts as one item's check makes them, so that the item is counted once however
        often new_mail is started on it (unasked-work R-198). `arrivals.FloodCounts.add` takes no
        item, so the item is bound here, and `arrivals.is_flood` is given these counts."""
        return ItemFloodCounts(self._records, item)


class ItemFloodCounts:
    """`arrivals.FloodCounts` for one item's check: `add` counts the item once, and leaves the
    count as it is where the item is counted already (unasked-work R-198)."""

    def __init__(self, records: Records, item: NamedItem) -> None:
        self._records = records
        self._item = item

    def add(self, address: str, verified: bool, at: datetime) -> None:
        self._records.add_flood_count(address, verified, at, self._item)

    def since(self, address: str, verified: bool, start: datetime) -> int:
        return self._records.flood_count_since(address, verified, start)


def _left_mark(row: Row) -> LeftMark:
    run_id, item, kind, title, when, sender, reason, time, setting_id, *flags = row
    emergency, alert_due, alerted = flags
    shown = ItemShown(
        ShownKind(str(kind)),
        str(title),
        datetime.fromisoformat(str(when)),
        None if sender is None else str(sender),
    )
    return LeftMark(
        str(run_id),
        str(item),
        shown,
        LeftForHimReason(str(reason)),
        datetime.fromisoformat(str(time)),
        None if setting_id is None else str(setting_id),
        bool(emergency),
        bool(alert_due),
        None if alerted is None else datetime.fromisoformat(str(alerted)),
    )


def _string(change: Change, value: str) -> int:
    """The string's row, which is stored once (records CH-16)."""
    change("INSERT INTO strings (value) VALUES (?) ON CONFLICT (value) DO NOTHING", (value,))
    return _number(change("SELECT id FROM strings WHERE value = ?", (value,)))


def _sender(
    change: Change, item: int, address: str, when: datetime, found: datetime
) -> tuple[int, int]:
    """The person who held the email address at the item's people time, or at its date `when` where
    no happening of it names people, and the address's row, as `record_happening` links a sender:
    its one holder then, made where nobody held it (lookups R-73, records R-109; meta's review of
    R-73 round 4, low on item 3)."""
    [(time,)] = change(f"SELECT coalesce({people_time('?')}, ?)", (item, _text(when)))
    row, person = address_holder(
        change, PersonOnItem(address, AddressKind.EMAIL, Part.SENDER), str(time), found
    )
    return person, row


def _given(entry: WorkEntry) -> tuple[str | None, ...]:
    return (
        _text(entry.time),
        entry.action,
        entry.approved_by,
        entry.row,
        entry.key,
        entry.request,
        entry.session,
        entry.secret,
        None if entry.preference is None else json.dumps(list(entry.preference)),
        entry.fields,
    )


def _items(items: tuple[ItemVersion, ...]) -> str:
    return json.dumps([[item.item, item.version] for item in items])


def _shown(text: str) -> list[tuple[str, list[str | dict[str, str]]]]:
    return json.loads(text)


def _work(row: Row) -> Work:
    *rest, destination = row
    number, time, *given, outcome, finished, items, why, step, model, answer, cost, decides = rest
    action, approved_by, *optional = given
    *optional, preference, fields = optional
    row_name, key, request, session, secret = (
        None if value is None else str(value) for value in optional
    )
    return Work(
        number=int(str(number)),
        entry=WorkEntry(
            time=datetime.fromisoformat(str(time)),
            action=str(action),
            approved_by=str(approved_by),
            row=row_name,
            key=key,
            request=request,
            session=session,
            secret=secret,
            preference=None if preference is None else _preference(str(preference)),
            fields=None if fields is None else str(fields),
        ),
        outcome=None if outcome is None else Outcome(str(outcome)),
        finished=None if finished is None else datetime.fromisoformat(str(finished)),
        items=tuple(
            ItemVersion(item, version) for item, version in json.loads(str(items))
        ),
        why=None if why is None else str(why),
        judged=None
        if step is None
        else ModelsAnswer(
            step=str(step),
            model=str(model),
            answer=None if answer is None else str(answer),
            cost=None if cost is None else float(str(cost)),
            decides=bool(decides),
        ),
        destination=None if destination is None else str(destination),
    )


def _insert_pending(change: Change, pending: PendingSentCopy) -> None:
    """Inserts `pending` in the transaction `change`. Raises ValueError where its work entry does
    not exist, a read is already pending for it, or its copy or absence is already recorded."""
    _check_no_copy_yet(change, pending.work, "a pending sent-copy read")
    if change("SELECT 1 FROM pending_sent_copies WHERE work = ?", (pending.work,)):
        raise ValueError(f"work entry {pending.work} already has a pending sent-copy read")
    change(
        "INSERT INTO pending_sent_copies (work, item, due, submitted_hash) VALUES (?, ?, ?, ?)",
        (pending.work, pending.item, _text(pending.due), pending.submitted_hash),
    )


def _check_no_copy_yet(change: Change, work: int, what: str) -> None:
    """Raises ValueError where work entry `work` does not exist, or already has its sent copy or
    its absence recorded."""
    if not change("SELECT 1 FROM work WHERE number = ?", (work,)):
        raise ValueError(f"no work entry {work} to record {what} for")
    if change("SELECT 1 FROM sent_copies WHERE work = ?", (work,)):
        raise ValueError(f"work entry {work} already has its sent copy, recorded once")
    if change("SELECT 1 FROM missing_sent_copies WHERE work = ?", (work,)):
        raise ValueError(f"work entry {work} already has its sent copy recorded missing")


def _item_row(change: Change, kind: str, identity: str) -> int:
    """The item's row in `items`, added under the immutable ID where the records hold none yet. An
    item take-in holds under its Graph ID is found too, and so is an occurrence of a recurring event
    (records store design, "Occurrences"), so that it gets no second row; where a store holds two,
    the row `record_happening` takes."""
    key = (kind, IMMUTABLE_ID, identity)
    rows = item_by_identity(change, *key) or change("INSERT INTO items (kind, identity_type, identity) VALUES (?, ?, ?) RETURNING id", key)
    return _number(rows)


def _preference(text: str) -> tuple[str, int]:
    name, version = json.loads(text)
    return (str(name), int(version))


def _number(rows: list[Row]) -> int:
    return int(str(rows[0][0]))


def _text(time: datetime) -> str:
    return time.astimezone(UTC).isoformat()


_SETTING_CHANGE_COLUMNS = (
    "SELECT target, setting, part, version, old_value, new_value, took_effect, route, approval"
    " FROM setting_changes"
)


def _setting_change(row: Sequence[object]) -> SettingChange:
    target, setting, part, version, old, new, took_effect, route, confirmed_by = row
    return SettingChange(
        time=datetime.fromisoformat(str(took_effect)),
        setting=str(setting),
        version=int(str(version)),
        old=None if old is None else str(old),
        new=None if new is None else str(new),
        route=Route(str(route)),
        part=None if part is None else str(part),
        named_value=target == "named value",
        confirmed_by=None if confirmed_by is None else int(str(confirmed_by)),
    )
