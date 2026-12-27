"""`take_in_account`, the chain that takes in his account (Stevens project,
`docs/design/chains/take-in-account.md`; `docs/areas/records/design/take-in.md`).

Each source is read in turn; a source whose read or write fails is left with no mark kept and its
gap open, and the next source still runs ("When a step fails"). A mark is kept only once every
happening of its read is written, so a stop mid-read reads again from the old mark.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Protocol

from stevens_assistant.chains import Branch, Case, Chain, Kind, Step
from stevens_assistant.chains.take_in_account.follow_on import start_intake_follow_on
from stevens_assistant.chains.take_in_account.types import (
    identity_type,
    CatchUp,
    ChangeFound,
    FOLDER_UNREAD,
    CoreStart,
    FollowOns,
    ItemKind,
    Marks,
    Reads,
    Setup,
    Source,
    SourceRead,
    SourceTaken,
    Span,
    Start,
    Taken,
    WholeRange,
    folder_read,
    same_arrival,
)
from stevens_assistant.records import IMMUTABLE_ID
from stevens_assistant.records.counts import ByField, Count, Counted
from stevens_assistant.records.happenings import Happened, Happening
from stevens_assistant.records.lookups import (
    Answer,
    BeforeFirstReached,
    Period,
    Query,
    Refusal,
    Unreadable,
)

__all__ = ["EARLIEST", "IntakeRecords", "SourceReader", "take_in_account"]

_log = logging.getLogger(__name__)

EARLIEST = datetime(1900, 1, 1, tzinfo=UTC)
"""The start of the gap setup opens before it reads: earlier than anything a source holds."""

NOT_YET = "not yet taken in"
COULD_NOT = "could not be taken in"

KINDS: Mapping[Source, ItemKind] = {
    Source.MAIL: ItemKind.MESSAGE,
    Source.CALENDAR: ItemKind.EVENT,
    Source.CONTACTS: ItemKind.CONTACT,
}

PREFIXES: Mapping[Source, str] = {
    Source.MAIL: "delta:mail:",
    Source.CALENDAR: "delta:calendar",
    Source.CONTACTS: "contacts:delta:",
}
"""The start of each source's reader names (the design's "Pieces", "The readers")."""

_LIST_READERS: Mapping[Source, str] = {
    Source.MAIL: "delta:mail:folders",
    Source.CALENDAR: "delta:calendar",
    Source.CONTACTS: "contacts:delta:folders",
}
"""The reader of each source's folder list, or of the calendar's delta link."""

_FOLDER_READERS: Mapping[Source, str] = {
    Source.MAIL: "delta:mail:folder:",
    Source.CONTACTS: "contacts:delta:folder:",
}
"""How the name of a source's folder reader starts, before the folder's ID."""


def _folders_read(records: IntakeRecords) -> dict[str, datetime]:
    """When each mail folder the record keeps a mark or a failed read for was last read, as
    `folder_read` gives it."""
    prefixes = (_FOLDER_READERS[Source.MAIL], FOLDER_UNREAD)
    folders = {
        name[len(prefix) :] for prefix in prefixes for name in records.reader_names(prefix)
    }
    times = {folder: folder_read(records, folder) for folder in folders}
    return {folder: time for folder, time in times.items() if time is not None}


class SourceReader(Protocol):
    """One source's module: `mail`, `calendar` or `contacts` (`types.py`'s docstring)."""

    def read_whole(self, reads: Reads, found: datetime) -> SourceRead: ...

    def read_since(self, reads: Reads, marks: Marks, found: datetime) -> SourceRead: ...

    def from_change(
        self, reads: Reads, change: ChangeFound, found: datetime
    ) -> tuple[Happening, ...]: ...


class Placed(Protocol):
    """Where the record holds an item: `records.coverage.Place`."""

    @property
    def location(self) -> str | None: ...

    @property
    def since(self) -> datetime | None: ...


class IntakeRecords(Protocol):
    """What the chain uses of `Records`."""

    def record_happening(self, happening: Happening) -> int | None: ...

    def reader_mark(self, reader: str) -> str | None: ...

    def keep_reader_mark(self, reader: str, mark: str, time: datetime) -> None: ...

    def marks_kept_since(self, prefix: str) -> datetime | None: ...

    def reader_names(self, prefix: str) -> frozenset[str]: ...

    def reader_mark_kept(self, reader: str) -> datetime | None: ...

    def drop_reader_marks(
        self, prefix: str, *, seen: AbstractSet[str], keep: AbstractSet[str]
    ) -> None: ...

    def earliest_held(self, source: str, kind: str, location: str) -> datetime | None: ...

    def reach_source(self, source: str, kind: str, time: datetime) -> None: ...

    def open_gap(
        self, source: str, kind: str, since: datetime, until: datetime, why: str
    ) -> int: ...

    def close_gap(self, gap: int) -> None: ...

    def replace_standing(
        self, source: str, kind: str, spans: tuple[Span, ...], *, keep: frozenset[int]
    ) -> None: ...

    def held_items(
        self, source: str, kind: str, location: str, *, with_removed: bool = False
    ) -> frozenset[str]: ...

    def items_with_field(self, kind: str, name: str, value: str) -> tuple[str, ...]: ...

    def find_arrival_time(
        self, kind: str, identity_type: str, identity: str
    ) -> datetime | None | Unreadable: ...

    def move_work(self, message: str, after: datetime, folder: str) -> int | None: ...

    def item_place(
        self, kind: str, identity_type: str, identity: str
    ) -> Placed | None: ...

    def count(self, count: Count) -> Counted | Refusal | Unreadable: ...

    def look_up(self, query: Query) -> Answer | Refusal | Unreadable: ...


@dataclass
class _Done:
    """One source's outcome as the chain goes."""

    source: Source
    written: list[tuple[Happening, int | None]] = field(
        default_factory=list[tuple[Happening, int | None]]
    )
    failed: list[str] = field(default_factory=list[str])

    def taken(self) -> SourceTaken:
        new = sum(1 for _, number in self.written if number is not None)
        return SourceTaken(new, len(self.written) - new, tuple(self.failed))


@dataclass(frozen=True)
class _Read:
    """A source's read in hand, with the gap opened for it."""

    source: Source
    read: SourceRead | None
    gap: int | None
    began: datetime
    """When the source's read began, the time each of its marks is kept at."""
    failed: str | None = None
    unmarked: bool = False
    """Whether the source was read for what it missed with no mark kept, as after a setup whose
    read failed."""
    seen: frozenset[str] = frozenset()
    """The source's readers that had a mark when the read began."""
    folders_read: Mapping[str, datetime] = field(default_factory=dict[str, datetime])
    """For mail, when each folder was last read before this read, as `folder_read` gives it, taken
    before it keeps a mark, which bounds the product's move a move found names
    (`_Held._move_bound`)."""


@dataclass(frozen=True)
class _Batch:
    start: Start
    reads: tuple[_Read, ...]


class _RecordsMarks:
    """The records' marks as a source's read sees them; a mark a read keeps is held back until the
    chain keeps it."""

    def __init__(self, records: IntakeRecords) -> None:
        self._records = records

    def mark(self, name: str) -> str | None:
        return self._records.reader_mark(name)

    def keep(self, name: str, mark: str) -> None:
        raise RuntimeError("a source's read returns its marks; the chain keeps them")


def take_in_account(
    reads: Reads,
    records: IntakeRecords,
    follow_ons: FollowOns,
    *,
    sources: Mapping[Source, SourceReader] | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Chain[Start, Taken]:
    """The chain for one start, which is its input. `sources` stands in for the source modules in
    tests; by default each of `mail`, `calendar` and `contacts`."""
    readers = _default_sources() if sources is None else sources

    def begin(start: Start) -> Start:
        return start

    def read_whole(start: Setup) -> _Batch:
        now = clock()
        done: list[_Read] = []
        for source, reader in readers.items():
            kind = KINDS[source]
            records.reach_source(source.value, kind.value, now)
            gap = records.open_gap(source.value, kind.value, EARLIEST, now, NOT_YET)
            done.append(_attempt(source, gap, lambda r=reader: r.read_whole(reads, now), clock))
        return _Batch(start, tuple(done))

    def read_missed(start: CoreStart | CatchUp) -> _Batch:
        """Every source at the core's start; a catch-up's one source, read the same way."""
        now = clock()
        marks = _RecordsMarks(records)
        done: list[_Read] = []
        for source, reader in readers.items():
            if isinstance(start, CatchUp) and source is not start.source:
                continue
            unmarked = records.marks_kept_since(PREFIXES[source]) is None
            seen = records.reader_names(PREFIXES[source])
            since = _missed_since(records, source, seen)
            gap = records.open_gap(
                source.value, KINDS[source].value, since or EARLIEST, now, NOT_YET
            )
            folders_read = _folders_read(records)
            read = _attempt(source, gap, lambda r=reader: r.read_since(reads, marks, now), clock)
            done.append(replace(read, unmarked=unmarked, seen=seen, folders_read=folders_read))
        return _Batch(start, tuple(done))

    def read_changed(start: ChangeFound) -> _Batch:
        now = clock()
        reader = readers[start.source]
        read = _attempt(
            start.source,
            None,
            lambda: SourceRead(
                reader.from_change(reads, start, start.read or now), {}
            ),
            clock,
        )
        folders_read = (
            {start.folder: start.folder_read}
            if start.folder is not None and start.folder_read is not None
            else {}
        )
        return _Batch(start, (replace(read, folders_read=folders_read),))

    def record(batch: _Batch) -> tuple[_Batch, tuple[_Done, ...]]:
        now = clock()
        return batch, tuple(_record_read(records, each, now) for each in batch.reads)

    def follow(recorded: tuple[_Batch, tuple[_Done, ...]]) -> Taken:
        batch, done = recorded
        at_setup = isinstance(batch.start, Setup)
        for each in done:
            for happening, number in each.written:
                start_intake_follow_on(happening, number, follow_ons, at_setup=at_setup)
        return Taken({each.source: each.taken() for each in done})

    first = Step("start_account_intake", "start taking in his account", begin)
    whole = Step("read_whole_account", "submit_call", read_whole, Kind.SUB_CHAIN)
    missed = Step("read_missed_changes", "submit_call", read_missed, Kind.SUB_CHAIN)
    changed = Step("read_changed_item", "submit_call", read_changed, Kind.SUB_CHAIN)
    written = Step(
        "record_account_happening", "record_happening", record, Kind.SUB_CHAIN
    )
    after = Step("start_intake_follow_on", "start the work a happening sets", follow)
    kind = Branch(
        "intake_kind_state",
        "what started it",
        (
            Case("setup", lambda start: isinstance(start, Setup), whole),
            # A catch-up reads as the core's start does, so it takes that case and its step, and
            # the drawing is unchanged (lane-f's choice, E6.2b).
            Case(
                "core start",
                lambda start: isinstance(start, CoreStart | CatchUp),
                missed,
            ),
            Case("change found", lambda start: isinstance(start, ChangeFound), changed),
        ),
    )
    return Chain(
        "take_in_account",
        first,
        {
            first: kind,
            whole: written,
            missed: written,
            changed: written,
            written: after,
        },
    )


def _attempt(
    source: Source,
    gap: int | None,
    read: Callable[[], SourceRead],
    clock: Callable[[], datetime],
) -> _Read:
    # A read gives no time for each of its readers, such as the list and each folder, so they share
    # the time it began, which is no later than any of theirs: a later gap can only start earlier.
    began = clock()
    try:
        return _Read(source, read(), gap, began)
    except Exception as error:  # noqa: BLE001 - any failed read leaves the source for next time.
        _log.exception("taking in %s: the read failed", source.value)
        return _Read(source, None, gap, began, str(error))


def _missed_since(
    records: IntakeRecords, source: Source, seen: AbstractSet[str]
) -> datetime | None:
    """Where the source's missed changes begin, for the gap opened before its read (core-start step
    1): the oldest of the marks the read uses, and the calendar's link without its range. The read
    has not listed the folders yet, so every folder with a mark kept counts as still listed: a good
    read drops the marks of folders no list names, and an empty folder, whose mark may be the
    oldest, can still have arrivals to give. A folder gone since the last good read is counted too,
    which can only start the gap earlier. None where none of those marks is kept."""
    names = [_LIST_READERS[source]]
    prefix = _FOLDER_READERS.get(source)
    if prefix is not None:
        names += [name for name in seen if name.startswith(prefix)]
    kept = [records.reader_mark_kept(name) for name in names]
    return min((time for time in kept if time is not None), default=None)


def _record_read(records: IntakeRecords, each: _Read, now: datetime) -> _Done:
    done = _Done(each.source)
    if each.read is None:
        done.failed.append(each.failed or "the read failed")
        return done
    read = each.read
    kind = KINDS[each.source]
    try:
        # A folder read from no mark that the records already hold items in is not new: a pass
        # keeps no mark for a folder whose starts did not all begin. Asked before the writes, which
        # put items in folders that are new.
        half = [
            folder
            for folder in read.from_no_mark
            if records.held_items(each.source.value, kind.value, folder)
        ]
        lost = read.lost or bool(half)
        # Where removals may have been lost: since the oldest of the marks this read used, or
        # since setup reached the source where none of them is kept. Taken before the new marks.
        since = None
        if each.gap is not None and (lost or each.unmarked):
            kept = [records.reader_mark_kept(name) for name in read.dated_by]
            since = min((time for time in kept if time is not None), default=None)
            since = since or _setup_reached(records, each.source)
            if half:
                # The other marks have moved on since such a folder was last read, so the row
                # starts no later than setup, or than its items where setup is not recorded: none
                # was found before setup reached the source.
                reached = _setup_reached(records, each.source)
                times = [since, reached]
                if reached is None:
                    times += [
                        records.earliest_held(each.source.value, kind.value, folder)
                        for folder in half
                    ]
                since = min((time for time in times if time is not None), default=None)
        held = _Held(records, each.folders_read)
        for given in _with_removals(records, each.source, read, now):
            for happening in held.settle(given):
                done.written.append((happening, records.record_happening(happening)))
    except Exception as error:  # noqa: BLE001 - a failed write leaves the mark for next time.
        _log.exception("taking in %s: a write failed", each.source.value)
        done.failed.append(str(error))
        return done
    for name, mark in read.marks.items():
        records.keep_reader_mark(name, mark, each.began)
    if read.folder_marks is not None:
        records.drop_reader_marks(read.folder_marks, seen=each.seen, keep=read.marks.keys())
    if each.gap is None:
        return done
    # A read with no mark names no removal of what a failed setup wrote, so it loses them too.
    if since is not None:
        records.open_gap(each.source.value, kind.value, since, now, COULD_NOT)
    standing = tuple(span for span in read.standing)
    records.replace_standing(
        each.source.value,
        kind.value,
        standing,
        keep=frozenset({each.gap}) if standing else frozenset[int](),
    )
    records.close_gap(each.gap)
    return done


class _Held:
    """Settles whether an event or contact a read gives is created or changed, by whether the
    record holds it: a delta entry does not say, and a restarted read gives each as created. An
    item the record holds as removed counts as held, because the records write a creation once: a
    read of it found after the removal is its change, which they write as its return.

    A message's delta entry carries its time received whether it is new to the folder or not
    (T93), so an arrival or sending of a message the record holds in that folder is its change,
    undated, since the time received is the arrival's.

    An item under immutable IDs keeps its ID when it moves, so it is looked up by its identity, not
    its folder (meta's review of fix round 2, item 1; messages since records R-66). Found in a
    folder other than the one the record holds it in, removed or not, it is written `moved` to the
    new folder, then as changed. A message's move names the product's move that put it in that
    folder, where `move_work` finds one done since its latest happening other than a removal
    (record-happening chain, step 5; records R-161). A removal from a folder the record no longer
    holds it in says nothing of it now and is not written. A message the record does not hold
    keeps its arrival or sending."""

    _SETTLED = (ItemKind.EVENT, ItemKind.CONTACT, ItemKind.MESSAGE)
    _FOUND = (Happened.CREATED, Happened.CHANGED, Happened.ARRIVED, Happened.SENT)

    def __init__(
        self, records: IntakeRecords, folders_read: Mapping[str, datetime] | None = None
    ) -> None:
        self._records = records
        self._folders_read = folders_read or {}
        self._held: dict[tuple[str, str, str], set[str]] = {}
        # Where each item looked up is held, and the time of its latest happening other than a
        # removal, as `item_place` gives them, kept as this run writes happenings.
        self._places: dict[tuple[str, str], tuple[str | None, datetime | None]] = {}

    def settle(self, happening: Happening) -> tuple[Happening, ...]:
        if happening.kind == ItemKind.MESSAGE and happening.identity_type != IMMUTABLE_ID:
            return (self._message(happening),)
        if happening.kind not in self._SETTLED:
            return (happening,)
        if happening.identity_type == IMMUTABLE_ID:
            return self._by_identity(happening)
        return (self._by_location(happening),)

    def _message(self, happening: Happening) -> Happening:
        if (
            happening.happened not in (Happened.ARRIVED, Happened.SENT)
            or happening.location is None
        ):
            return happening
        held = self._held_in(happening.source, happening.kind, happening.location)
        if happening.identity in held:
            return replace(happening, happened=Happened.CHANGED, time=None)
        held.add(happening.identity)
        return happening

    def _held_in(self, source: str, kind: str, location: str) -> set[str]:
        key = (source, kind, location)
        if key not in self._held:
            self._held[key] = set(self._records.held_items(*key, with_removed=True))
        return self._held[key]

    def _by_location(self, happening: Happening) -> Happening:
        if (
            happening.happened not in (Happened.CREATED, Happened.CHANGED)
            or happening.location is None
        ):
            return happening
        held = self._held_in(happening.source, happening.kind, happening.location)
        if happening.identity in held:
            return _as(happening, Happened.CHANGED)
        held.add(happening.identity)
        return _as(happening, Happened.CREATED)

    def _by_identity(self, happening: Happening) -> tuple[Happening, ...]:
        key = (happening.kind, happening.identity)
        if key not in self._places:
            place = self._records.item_place(
                happening.kind, happening.identity_type, happening.identity
            )
            if place is not None:
                self._places[key] = (place.location, place.since)
        held = key in self._places
        where, since = self._places.get(key, (None, None))
        if happening.happened is Happened.REMOVED:
            if held and where is not None and happening.location not in (None, where):
                return ()
            return (happening,)
        if happening.happened is Happened.MOVED and happening.location is not None:
            self._places[key] = (happening.location, happening.time or happening.found)
            return (happening,)
        if happening.happened not in self._FOUND or happening.location is None:
            return (happening,)
        # A held item's happening is written undated, so at the time found.
        self._places[key] = (
            happening.location,
            happening.found if held else happening.time or happening.found,
        )
        message = happening.kind == ItemKind.MESSAGE
        if not held:
            # A message keeps the arrival or sending its entry gives.
            return (happening if message else _as(happening, Happened.CREATED),)
        changed = _as(happening, Happened.CHANGED)
        if message:
            # A message's entry carries its time received whether it is new to the folder or not
            # (T93), so one already held is its change, undated.
            changed = replace(changed, time=None)
        if where in (None, happening.location):
            return (changed,)
        work = (
            self._records.move_work(
                happening.identity, self._move_bound(since, happening.location), happening.location
            )
            if message
            else None
        )
        moved = replace(
            happening, happened=Happened.MOVED, time=None, fields={}, people=(), work=work
        )
        return (moved, changed)

    def _move_bound(self, since: datetime | None, folder: str) -> datetime:
        """The time a product's move must have ended after to be the move found: the item's latest
        happening other than a removal, or when the folder `folder` it was found in was last read,
        or last failed to be read, before this read, whichever is later (`folder_read`). A move
        ended before that read was found by it, or was undone before it, since a read that finds
        the message back where the record holds it writes nothing; and where that read failed,
        whose move it was cannot be told, so none is named. The folder's time comes with the read,
        taken before any mark of this one is kept, because the pass starts each take-in in its own
        thread and keeps its marks straight after; and it is the folder's own, so that no other
        folder's declined start moves it (meta's reviews of R-66, item 1, and of its fix rounds)."""
        earliest = datetime.min.replace(tzinfo=UTC)
        return max(since or earliest, self._folders_read.get(folder) or earliest)


def _as(happening: Happening, happened: Happened) -> Happening:
    return happening if happening.happened is happened else replace(happening, happened=happened)


def _with_removals(
    records: IntakeRecords, source: Source, read: SourceRead, now: datetime
) -> Iterator[Happening]:
    """The read's happenings, with each item the records hold in a folder read whole that the read
    did not give, and each event held in a range read whole that it did not give, written as
    removed, or as moved where an arrival elsewhere carries its internet
    message ID (core-start step 4). A removal the read gives is paired the same way, because
    Graph's delta gives a moved message's removal with its old ID alone."""
    kind = KINDS[source]
    # Under immutable IDs an item keeps its ID when it moves, so one the read gives in a folder is
    # not removed by a removal from, or its absence in, another (meta's review of fix round 2,
    # item 1); `_Held` writes the move.
    immutable = identity_type(source) == IMMUTABLE_ID
    given = (
        {
            happening.identity: happening.location
            for happening in read.happenings
            if happening.happened is not Happened.REMOVED and happening.location is not None
        }
        if immutable
        else {}
    )
    absent: dict[str, str] = {}
    whole = dict(read.whole)
    if read.every_folder is not None:
        for folder in _folders_recorded(records, kind) - read.every_folder:
            whole.setdefault(folder, frozenset())
    for location, found in whole.items():
        for identity in records.held_items(source.value, kind.value, location) - found:
            if identity not in given:
                absent[identity] = location
    if read.whole_range is not None:
        over = read.whole_range
        present = {
            happening.identity
            for happening in read.happenings
            if happening.happened is not Happened.REMOVED
        }
        held = records.held_items(source.value, kind.value, over.location)
        for identity in (held & _starting_in(records, kind, over)) - present:
            absent[identity] = over.location
    removed = {
        happening.identity
        for happening in read.happenings
        if happening.happened is Happened.REMOVED
    }
    pairs: dict[int, str] = {}
    for index, happening in enumerate(read.happenings):
        moved_from = _moved_from(records, happening, absent.keys() | removed)
        if moved_from is not None:
            pairs[index] = moved_from
            absent.pop(moved_from, None)
            removed.discard(moved_from)
    paired = set(pairs.values())
    for index, happening in enumerate(read.happenings):
        moved_from = pairs.get(index)
        if moved_from is None:
            if happening.happened is Happened.REMOVED and (
                happening.identity in paired
                or given.get(happening.identity, happening.location) != happening.location
            ):
                continue
            yield happening
            continue
        # A move paired across two IDs names no work: every source is read under immutable IDs,
        # and the product's move keeps the ID, so `_Held` names its work (records R-161, R-66).
        yield replace(
            happening,
            identity=moved_from,
            happened=Happened.MOVED,
            time=None,
            fields={},
            people=(),
        )
    for identity in sorted(absent):
        yield Happening(
            kind=kind.value,
            identity_type=identity_type(source),
            identity=identity,
            happened=Happened.REMOVED,
            time=None,
            found=now,
            source=source.value,
            location=absent[identity] if immutable else None,
        )


def _folders_recorded(records: IntakeRecords, kind: ItemKind) -> set[str]:
    """Every folder the record holds an item of the kind in, removed items' folders among them: a
    count of the kind by folder, since the records keep no list of folders. Raises where the records
    cannot answer, so that no mark is kept."""
    answer = records.count(Count(Query(kinds=(kind.value,)), ByField("folder")))
    if not isinstance(answer, Counted):
        raise RuntimeError(f"the records could not count by folder: {answer.why}")
    return {str(tally.key) for tally in answer.parts if tally.key is not None}


def _setup_reached(records: IntakeRecords, source: Source) -> datetime | None:
    """When setup first reached the source, or None where it never did. A count of the source's
    kind with no period states it (lookups R-75). Raises where the records cannot answer, so that
    no mark is kept."""
    answer = records.count(Count(Query(kinds=(KINDS[source].value,))))
    if not isinstance(answer, Counted):
        raise RuntimeError(f"the records could not say what they cover: {answer.why}")
    for missing in answer.covered.missing:
        if isinstance(missing, BeforeFirstReached) and missing.source == source.value:
            return missing.first_reached
    return None


def _starting_in(records: IntakeRecords, kind: ItemKind, over: WholeRange) -> set[str]:
    """The identities of the items of the kind whose latest start is in the range. An event that
    began before the range and runs into it is left out, so that none is taken as removed that the
    read might not have to give."""
    period = Period(over.since, over.until, on="start")
    answer = records.look_up(Query(kinds=(kind.value,), period=period))
    if not isinstance(answer, Answer):
        raise RuntimeError(f"the records could not find by start: {answer.why}")
    return {entry.identity for entry in answer.entries}


def _moved_from(
    records: IntakeRecords, happening: Happening, gone: AbstractSet[str]
) -> str | None:
    """The ID, among those `gone`, that the arrival `happening` was moved from, if any: one with its
    internet message ID whose time received in the records is the arrival's, since that ID is the
    sender's to choose and the time is Exchange's (records Q-193)."""
    if happening.happened not in (Happened.ARRIVED, Happened.SENT) or not gone:
        return None
    imid = happening.fields.get("internet_message_id")
    if not isinstance(imid, str):
        return None
    for identity in records.items_with_field(
        happening.kind, "internet_message_id", imid
    ):
        if (
            identity in gone
            and identity != happening.identity
            and same_arrival(
                records.find_arrival_time(happening.kind, happening.identity_type, identity),
                happening.time,
            )
        ):
            return identity
    return None


def _default_sources() -> Mapping[Source, SourceReader]:
    from stevens_assistant.chains.take_in_account import calendar, contacts, mail

    return {Source.MAIL: mail, Source.CALENDAR: calendar, Source.CONTACTS: contacts}  # type: ignore[dict-item]
