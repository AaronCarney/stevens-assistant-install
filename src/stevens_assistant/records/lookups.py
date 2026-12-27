"""Finds entries in the records by code alone, from a typed query, and says what the answer covered
(Stevens project, `docs/design/chains/look-up-records.md`, the "find" branch).

No model writes SQL (lookups CH-15): every SQL text here is built from this module's own fixed
text, and every value the caller gives is bound as a parameter.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from stevens_assistant.records.happenings import (
    AddressKind,
    Happened,
    Part,
    SmallValue,
)
from stevens_assistant.records.holders import HOLDER, holder_at
from stevens_assistant.store import Change, Store, StoreError, Value

NOT_RECORDED = frozenset({"call"})
"""The kinds of item the product does not record, which an answer that was asked for one says
(lookups R-75)."""

MOST_NAMED = 50
"""The most kinds, fields, happenings, people, addresses or details one query may name. Each costs
queries and bound values, so a query past it is refused as too large rather than run, or failed as
records that cannot be read."""
MOST_SPANS = 2000
"""The most addresses, and spans in which the people named held one, that a query may search. Past
it a lookup grows slow, and near 8,200 the store cannot bind them, so it is refused with why."""

NUMBER = re.compile(r"\+?[\d\s().\-]+")
"""Words that are a phone number: digits with the marks a number is written with."""

_FULL_NUMBER = 10
"""The fewest digits a number keeps once its country code is left off, so that a number given
without its country code still finds the number held with it, and a part of a number finds none."""

_ID_RANGE = range(-(2**63), 2**63)
"""The IDs the store can bind: a signed 64-bit integer."""


class Held(StrEnum):
    """How `happening_fields` holds a field's value."""

    STRING = "string"
    SMALL = "small"


@dataclass(frozen=True)
class QueryField:
    """A field a query may name."""

    name: str
    stored: str
    """Its name in `happening_fields`."""
    held: Held
    time: bool = False
    """Whether a period may be set on it."""


FIELDS = {
    declared.name: declared
    for declared in (
        QueryField("subject", "subject", Held.STRING),
        QueryField("folder", "location", Held.STRING),
        # The take-in keeps an event's place as the field `place`; its location is the calendar.
        QueryField("place", "place", Held.STRING),
        QueryField("categories", "categories", Held.STRING),
        QueryField("start", "start", Held.SMALL, time=True),
        QueryField("end", "end", Held.SMALL, time=True),
        # How his calendar shows him at an event: busy, oof, tentative, free or workingElsewhere,
        # as Graph's `showAs` gives it (assistant R-65).
        QueryField("show_as", "show_as", Held.STRING),
        # A message's thread, Graph's `conversationId`.
        QueryField("conversation", "conversation", Held.STRING),
        # On an event the product booked, the thread of the item it was booked from, written on
        # the event's creation (new_mail step 8, assistant R-3).
        QueryField("booked_from_thread", "booked_from_thread", Held.STRING),
        # Graph's event type, so a count can leave out a series' own item (records-store design,
        # Data, "Occurrences").
        QueryField("type", "type", Held.STRING),
        # Whether an event is cancelled, as Graph's `isCancelled` gives it (lookups R-74).
        QueryField("is_cancelled", "is_cancelled", Held.SMALL),
    )
}
"""The fields a query may name. `folder` reads the stored `location`, where `record_happening`
keeps the folder an item is in; `place` reads the field the calendar take-in keeps an event's place
in (E9.2 F9)."""


@dataclass(frozen=True)
class Exact:
    """A field that holds exactly this value, or has it among its values."""

    field: str
    value: SmallValue


@dataclass(frozen=True)
class Matching:
    """A string field that holds every word of this text, in any order and either letter case."""

    field: str
    text: str


@dataclass(frozen=True)
class Address:
    """An email address or phone number named as such."""

    address: str
    kind: AddressKind


@dataclass(frozen=True)
class PersonDetail:
    """A detail on a person, such as a firm, as `person_details` holds it."""

    detail: str
    value: str


@dataclass(frozen=True)
class Period:
    """From `since` up to but not including `until`, where None leaves that side open. It is set on
    when the happening took place, or, where `on` names a time field, on the item's latest value of
    that field (lookups R-72, R-74)."""

    since: datetime | None = None
    until: datetime | None = None
    on: str | None = None


@dataclass(frozen=True)
class Query:
    """A typed query. A filter left empty leaves nothing out."""

    kinds: tuple[str, ...] = ()
    """The kinds of item, any one of them."""
    fields: tuple[Exact | Matching, ...] = ()
    """Every one of them holds, each on the item's latest value of the field."""
    happened: tuple[str, ...] = ()
    """The kinds of happening, any one of them, as `Happened` names them."""
    people: tuple[int, ...] = ()
    """Person IDs, each taken with every address and number that person held, for its time."""
    addresses: tuple[Address, ...] = ()
    """Addresses and numbers that stay with themselves. A happening concerns any one of the people
    or addresses named (lookups R-73). A number also names each held number that is the same
    (`same_numbers`)."""
    details: tuple[PersonDetail, ...] = ()
    """Details on a person as they stood when the happening took place (lookups R-72)."""
    part: str | None = None
    """The part a person had, as `Part` names it. The people or addresses, the details and the part
    are all met by one person on the happening."""
    period: Period | None = None
    verified_only: bool = False
    """Whether to leave out each item whose sender is unverified (arrivals R-121). It is part of the
    search, not a filter on its answer, so that what was covered says so."""


@dataclass(frozen=True)
class Refusal:
    """Why a query was not run (the chain's extension 1a)."""

    name: str
    """The field, kind of happening or part at fault."""
    why: str


@dataclass(frozen=True)
class Unreadable:
    """Why the records could not be read during a lookup. Nothing is found, and his account is not
    read instead (lookups design, "When a step fails")."""

    why: str


@dataclass(frozen=True)
class Span:
    """An address a person held, from `since` up to `until`."""

    kind: AddressKind
    address: str
    since: datetime | None
    """None for the address's first holder, whose span has no start (see `widen_people`)."""
    until: datetime | None
    """None while the person still holds it."""


@dataclass(frozen=True)
class Widened:
    person: int
    held: tuple[Span, ...]
    holds: tuple[Span, ...]
    """The times within `held` in which the person is the address's one holder
    (`holders.holder_at`), which a reader of his mail by sender, such as `summarise_mail`, keeps
    to: an address passed to another person, or on an earlier standing card too, is theirs then
    (meta's review of `lane-k/e65-read-arrival` at 04f50d55, item 1). In the order of `held`, each
    span's times in order."""


@dataclass(frozen=True)
class Concerned:
    """A person on an item, with the address used and the part had."""

    person: int
    kind: AddressKind
    address: str
    part: Part


@dataclass(frozen=True)
class Matched:
    """A happening the query matched."""

    number: int
    happened: str
    time: datetime


@dataclass(frozen=True)
class Entry:
    """An item found."""

    item: int
    kind: str
    identity_type: str
    identity: str
    happenings: tuple[Matched, ...]
    people: tuple[Concerned, ...]
    """Everyone on any of the item's happenings."""
    removed: datetime | None
    """When the item was removed, or None where it was not (lookups R-72)."""
    unverified: bool
    """Whether it is marked unverified where it is shown (arrivals R-120): `items.marked`, so a
    colleague's item, unverified but unmarked, is not. The field keeps its name, which the answers
    and the dashboard read; `verified_only` (R-121) reads `items.unverified`."""


@dataclass(frozen=True)
class NotRecorded:
    """A kind asked for that the product does not record."""

    kind: str


@dataclass(frozen=True)
class NoFirstReached:
    """A kind searched that no source has a first-reached date for, so the records cannot say from
    when they hold it."""

    kind: str


@dataclass(frozen=True)
class BeforeFirstReached:
    """The dates searched start before the source was first reached for the kind. The records hold
    that earlier time only as far as the source still held it then."""

    source: str
    kind: str
    first_reached: datetime


@dataclass(frozen=True)
class Gap:
    """A span within the dates searched that the records do not hold."""

    source: str
    kind: str
    since: datetime
    until: datetime
    why: str
    """'not yet taken in' or 'could not be taken in', as `coverage_gaps` holds it."""


type Missing = NotRecorded | NoFirstReached | BeforeFirstReached | Gap


@dataclass(frozen=True)
class Covered:
    """What an answer covered (lookups R-75)."""

    kinds: tuple[str, ...]
    """The kinds of item searched: those asked for, or else every kind the records know of."""
    people: tuple[Widened, ...]
    addresses: tuple[Address, ...]
    since: datetime | None
    """The start of the dates searched, or None where it was left open, as `until` may be."""
    until: datetime | None
    on: str | None
    """The time field the dates are set on, or None for when happenings took place."""
    missing: tuple[Missing, ...]
    """Each part of that the records do not hold."""
    verified_only: bool = False
    """Whether items whose sender is unverified were left out of the search (arrivals R-121)."""


@dataclass(frozen=True)
class Answer:
    entries: tuple[Entry, ...]
    covered: Covered


@dataclass(frozen=True)
class Selection:
    """A query on the records and the values bound to it. It gives the columns `happening`, `item`
    and `time`, the time being the one the period is set on."""

    sql: str
    values: tuple[Value, ...]


def widen_people(read: Change, people: tuple[int, ...]) -> tuple[Widened, ...]:
    """Every address and number each person held, each for its time (lookups R-73).

    A row's `since` is when the record first met the address, and a catch-up may later record older
    mail from it. So the first holder of an address has no start: the record knows of nobody who
    held it earlier."""
    widened: list[Widened] = []
    for person in people:
        rows = read(
            "SELECT a.id, a.kind, a.address, a.since, a.until, EXISTS (SELECT 1 FROM addresses b"
            " WHERE b.kind = a.kind AND b.address = a.address COLLATE NOCASE"
            " AND b.since < a.since) FROM addresses a WHERE a.person = ? ORDER BY a.since, a.id",
            (person,),
        )
        held = tuple(
            Span(
                AddressKind(str(kind)),
                str(address),
                datetime.fromisoformat(str(since)) if earlier else None,
                None if until is None else datetime.fromisoformat(str(until)),
            )
            for _, kind, address, since, until, earlier in rows
        )
        holds = tuple(
            span
            for row, each in zip(rows, held, strict=True)
            for span in _holding(read, int(str(row[0])), each, str(row[3]))
        )
        widened.append(Widened(person, held, holds))
    return tuple(widened)


_BEFORE_ALL = ""
"""A time, as stored text, before every time the store holds, at which no card stands yet."""


def _holding(read: Change, row: int, span: Span, since: str) -> tuple[Span, ...]:
    """The times within `span`, the `addresses` row `row`, in which that row holds the address
    (`holders.holder_at`). Which row holds it changes only where a span of the address starts or
    ends, or a happening of an item of one of its holders' people changes whether a card stands,
    so the holder is read once at the start of each stretch between those times, and the stretches
    it holds are joined."""
    start = None if span.since is None else since
    end = None if span.until is None else _text(span.until)
    times: set[str] = set()
    for others_since, others_until in read(
        "SELECT since, until FROM addresses WHERE kind = ? AND address = ? COLLATE NOCASE",
        (span.kind.value, span.address),
    ):
        times.add(str(others_since))
        if others_until is not None:
            times.add(str(others_until))
    for (time,) in read(
        "SELECT h.time FROM happenings h JOIN items i ON i.id = h.item WHERE i.person IN"
        " (SELECT person FROM addresses WHERE kind = ? AND address = ? COLLATE NOCASE)",
        (span.kind.value, span.address),
    ):
        times.add(str(time))
    inside = sorted(
        time
        for time in times
        if (start is None or time > start) and (end is None or time < end)
    )
    starts: list[str | None] = [start, *inside]
    ends: list[str | None] = [*inside, end]
    held: list[tuple[str | None, str | None]] = []
    for first, last in zip(starts, ends, strict=True):
        rows = read(
            f"SELECT {holder_at('?1', '?2', '?3')}",
            (span.kind.value, span.address, _BEFORE_ALL if first is None else first),
        )
        if not rows or rows[0][0] is None or int(str(rows[0][0])) != row:
            continue
        if held and held[-1][1] == first:
            held[-1] = (held[-1][0], last)
        else:
            held.append((first, last))
    return tuple(
        Span(
            span.kind,
            span.address,
            None if first is None else datetime.fromisoformat(first),
            None if last is None else datetime.fromisoformat(last),
        )
        for first, last in held
    )


def select_matching(query: Query, widened: tuple[Widened, ...]) -> Selection:
    """Compiles the query's filters into the happenings that match, for a lookup or a count.
    `widened` is what `widen_people` gives for the query's people."""
    conditions: list[str] = []
    values: list[Value] = []
    time = "h.time"
    period = query.period
    if period is not None and period.on is not None:
        latest = _latest("f.value", "f.position = 0")
        time = f"({latest})"
        if period.on == "start":
            # An occurrence's start is the one its series gave it until a change moves it
            # (records-store design, Data, "Occurrences").
            time = f"coalesce({time}, i.occurrence_start)"
        name = FIELDS[period.on].stored
        values += [name]
    if query.kinds:
        conditions.append(f"i.kind IN ({_marks(len(query.kinds))})")
        values += query.kinds
    if query.verified_only:
        conditions.append("i.unverified = 0")
    if query.happened:
        conditions.append(f"h.happened IN ({_marks(len(query.happened))})")
        values += query.happened
    if query.people or query.addresses or query.details or query.part is not None:
        condition, bound = _concerning(query, widened)
        conditions.append(condition)
        values += bound
    for wanted in query.fields:
        name = FIELDS[wanted.field].stored
        match, value = (
            _exact(FIELDS[wanted.field], wanted.value)
            if isinstance(wanted, Exact)
            else _matching(wanted.text)
        )
        conditions.append(
            "EXISTS (SELECT 1 FROM happening_fields w WHERE w.field = ?"
            f" AND w.happening = ({_latest('e.id')}) AND {match})"
        )
        values += [name, name, value]
    outer: list[str] = []
    if period is not None:
        if period.on is not None:
            outer.append("time IS NOT NULL")
        if period.since is not None:
            outer.append("time >= ?")
            values.append(_text(period.since))
        if period.until is not None:
            outer.append("time < ?")
            values.append(_text(period.until))
    sql = (
        f"SELECT h.id AS happening, h.item AS item, {time} AS time"
        " FROM happenings h JOIN items i ON i.id = h.item" + _where(conditions)
    )
    return Selection(f"SELECT * FROM ({sql}){_where(outer)}", tuple(values))


def digits(text: str) -> str:
    return "".join(each for each in text if each.isdigit())


def same_numbers(given: Iterable[str]) -> tuple[str, list[Value]]:
    """A query for the IDs of the `addresses` rows whose number is one of those given, at least one,
    however either is written. Numbers are compared on their digits: the same where all are, or
    where the shorter has `_FULL_NUMBER` or more and ends the longer. It is the one rule for
    `find_people` and a lookup or count, and is in SQL so that `select_matching`, which reads
    nothing itself, can hold it. A held number with no digit is no given number."""
    wanted: list[Value] = [digits(each) for each in given]
    rows = ", ".join("(?)" for _ in wanted)
    return (
        "WITH RECURSIVE read_digits(id, rest, held) AS ("
        "SELECT id, address, '' FROM addresses WHERE kind = 'phone'"
        " UNION ALL SELECT id, substr(rest, 2),"
        " held || CASE WHEN substr(rest, 1, 1) GLOB '[0-9]' THEN substr(rest, 1, 1) ELSE '' END"
        " FROM read_digits WHERE rest <> '')"
        f" SELECT r.id FROM read_digits r, (VALUES {rows}) w"
        " WHERE r.rest = '' AND r.held <> '' AND (r.held = w.column1"
        " OR (min(length(r.held), length(w.column1)) >= ?"
        " AND (substr(r.held, -length(w.column1)) = w.column1"
        " OR substr(w.column1, -length(r.held)) = r.held)))"
    ), [*wanted, _FULL_NUMBER]


def _concerning(query: Query, widened: tuple[Widened, ...]) -> tuple[str, list[Value]]:
    """The condition that one link between the happening and a person meets every filter on
    people."""
    conditions = ["p.happening = h.id"]
    values: list[Value] = []
    if query.people or query.addresses:
        # Each address is a row of a table of values rather than a term of an OR chain, whose depth
        # the store limits to 1,000.
        matches: list[str] = []
        if query.addresses:
            rows = ", ".join("(?, ?)" for _ in query.addresses)
            matches.append(
                f"EXISTS (SELECT 1 FROM (VALUES {rows}) s WHERE a.kind = s.column1"
                " AND a.address = s.column2 COLLATE NOCASE)"
            )
            values += [
                value for named in query.addresses for value in (named.kind.value, named.address)
            ]
        numbers = [
            named.address
            for named in query.addresses
            if named.kind is AddressKind.PHONE
            and NUMBER.fullmatch(named.address.strip())
            and digits(named.address)
        ]
        if numbers:
            same, bound = same_numbers(numbers)
            matches.append(f"a.id IN ({same})")
            values += bound
        if widened:
            matches.append(
                f"(SELECT x.person FROM addresses x WHERE x.id = {HOLDER})"
                f" IN ({_marks(len(widened))})"
            )
            values += [person.person for person in widened]
        conditions.append(f"({' OR '.join(matches)})")
    if query.part is not None:
        conditions.append("p.part = ?")
        values.append(query.part)
    if query.details:
        held = [f"o.id = {HOLDER}"]
        for wanted in query.details:
            held.append(
                "EXISTS (SELECT 1 FROM person_details d WHERE d.person = o.person"
                " AND d.detail = ? AND d.value IN (SELECT id FROM strings WHERE value = ?)"
                " AND d.since <= h.time AND (d.until IS NULL OR h.time < d.until))"
            )
            values += [wanted.detail, wanted.value]
        conditions.append(f"EXISTS (SELECT 1 FROM addresses o{_where(held)})")
    return (
        "EXISTS (SELECT 1 FROM happening_people p JOIN addresses a ON a.id = p.address"
        + _where(conditions)
        + ")"
    ), values


def item_latest(column: str, field: str) -> str:
    """The column of the field, given as fixed text, as the latest happening that set it on the item
    `i` left it."""
    return (
        f"(SELECT {column} FROM happenings e JOIN happening_fields f ON f.happening = e.id"
        f" LEFT JOIN strings s ON s.id = f.string WHERE e.item = i.id AND f.field = '{field}'"
        " AND f.position = 0 ORDER BY e.time DESC, e.id DESC LIMIT 1)"
    )


_LATEST_START = f"ifnull({item_latest('f.value', 'start')}, i.occurrence_start)"

CANCELLED_BEFORE = (
    "(i.kind = 'event' AND ifnull(EXISTS (SELECT 1 FROM happenings r WHERE r.item = i.id"
    f" AND r.happened = 'removed' AND r.time < {_LATEST_START})"
    f" OR {item_latest("CASE WHEN f.value = '1' THEN e.time END", 'is_cancelled')}"
    f" < {_LATEST_START}, 0))"
)
"""The item `i` is an event cancelled or deleted before it took place, which a count leaves out
(lookups R-74) and a lookup does not list (R-72), unless the lookup asks for `is_cancelled`. An event
with no start recorded cannot be judged, and stays in."""


def look_up_records(store: Store, query: Query) -> Answer | Refusal | Unreadable:
    """Checks the query, compiles it and runs it on the records alone (lookups CH-15). A query that
    fails the check is returned as a `Refusal`, and a store that cannot be read as `Unreadable`,
    not raised, so that the caller can tell him why nothing was found."""
    refusal = check_query(query)
    if refusal is not None:
        return refusal
    try:
        with store.transaction() as read:
            refusal = check_kinds(read, query.kinds)
            if refusal is not None:
                return refusal
            widened = widen_people(read, query.people)
            refusal = check_spans(query, widened)
            if refusal is not None:
                return refusal
            return Answer(
                _entries(read, _held_only(query, select_matching(query, widened))),
                state_covered(read, query, widened),
            )
    except StoreError as error:
        return Unreadable(f"the records could not be read: {error}")


def _held_only(query: Query, selection: Selection) -> Selection:
    """The selection without events cancelled or deleted before they took place (R-72), unless the
    query asks for `is_cancelled`, as a lookup for cancelled meetings does."""
    if any(wanted.field == "is_cancelled" for wanted in query.fields):
        return selection
    return Selection(
        f"SELECT m.* FROM ({selection.sql}) m JOIN items i ON i.id = m.item"
        f" WHERE NOT {CANCELLED_BEFORE}",
        selection.values,
    )


def check_query(query: Query) -> Refusal | None:
    """The first thing in the query that the records' schema cannot answer, if any. The kinds are
    checked against the store, by `check_kinds`."""
    for name, named in (
        ("kinds", query.kinds),
        ("fields", query.fields),
        ("happened", query.happened),
        ("people", query.people),
        ("addresses", query.addresses),
        ("details", query.details),
    ):
        if len(named) > MOST_NAMED:
            return Refusal(
                name, f"the query names {len(named)} {name}; it may name at most {MOST_NAMED}"
            )
    for wanted in query.fields:
        declared = FIELDS.get(wanted.field)
        if declared is None:
            return _unknown("field", wanted.field, FIELDS)
        if isinstance(wanted, Matching):
            if declared.held is not Held.STRING:
                return _refused(wanted.field, "holds no text to match")
            if not _words(wanted.text):
                return _refused(
                    wanted.field, "was given no word to match: the search reads only letters and digits"
                )
        elif declared.time:
            return _refused(wanted.field, "is a time: set a period on it instead")
        elif isinstance(wanted.value, str) != (declared.held is Held.STRING):
            return _refused(wanted.field, f"is held as a {declared.held} value")
    for person in query.people:
        if person not in _ID_RANGE:
            return Refusal("people", f"the people named include {person}, which no person ID can be")
    if query.period is not None:
        for bound in (query.period.since, query.period.until):
            if bound is None:
                continue
            try:
                bound.astimezone(UTC)
            except OverflowError:
                return Refusal(
                    "period", f"the period's bound {bound.isoformat()} lies outside the times the records hold"
                )
    for happened in query.happened:
        if happened not in set(Happened):
            return _unknown("kind of happening", happened, Happened)
    if query.part is not None and query.part not in set(Part):
        return _unknown("part", query.part, Part)
    on = None if query.period is None else query.period.on
    if on is not None:
        declared = FIELDS.get(on)
        if declared is None:
            return _unknown("field", on, FIELDS)
        if not declared.time:
            return _refused(on, "is not a time a period can be set on")
    return None


def check_spans(query: Query, widened: tuple[Widened, ...]) -> Refusal | None:
    """A refusal where the query's addresses and its people's spans pass `MOST_SPANS`."""
    spans = len(query.addresses) + sum(len(person.held) for person in widened)
    if spans <= MOST_SPANS:
        return None
    return Refusal(
        "people",
        f"the people and addresses named hold {spans} addresses between them; a query may search"
        f" at most {MOST_SPANS}",
    )


def check_kinds(read: Change, kinds: tuple[str, ...]) -> Refusal | None:
    """The first kind the records know nothing of, if any. Kinds are not a fixed list, so the known
    ones are those of the items and coverage the records hold, and those the product does not
    record."""
    if not kinds:
        return None
    known = {
        str(row[0])
        for row in read(
            "SELECT kind FROM items UNION SELECT kind FROM coverage"
            " UNION SELECT kind FROM coverage_gaps"
        )
    } | NOT_RECORDED
    for kind in kinds:
        if kind not in known:
            # A kind the product does not record is taken, but naming it as one the records have
            # would be untrue.
            return _unknown("kind of item", kind, sorted(known - NOT_RECORDED))
    return None


def _unknown(what: str, name: str, known: Iterable[str]) -> Refusal:
    return Refusal(
        name,
        f"the records have no {what} named {name!r}; they have {', '.join(known) or 'none yet'}",
    )


def _refused(name: str, why: str) -> Refusal:
    return Refusal(name, f"the field {name!r} {why}")


def _entries(read: Change, selection: Selection) -> tuple[Entry, ...]:
    items = f"SELECT item FROM ({selection.sql})"
    removed = {
        int(str(item)): datetime.fromisoformat(str(time))
        for item, time in read(
            "SELECT item, max(time) FROM happenings WHERE happened = 'removed'"
            f" AND item IN ({items}) GROUP BY item",
            selection.values,
        )
    }
    people: dict[int, list[Concerned]] = {}
    for item, person, kind, address, part in read(
        "SELECT DISTINCT h.item, o.person, a.kind, a.address, p.part FROM happenings h"
        " JOIN happening_people p ON p.happening = h.id"
        " JOIN addresses a ON a.id = p.address"
        f" JOIN addresses o ON o.id = {HOLDER}"
        f" WHERE h.item IN ({items}) ORDER BY h.item, o.person, a.address, p.part",
        selection.values,
    ):
        people.setdefault(int(str(item)), []).append(
            Concerned(
                int(str(person)), AddressKind(str(kind)), str(address), Part(str(part))
            )
        )
    matched: dict[tuple[int, str, str, str, int], list[Matched]] = {}
    for item, kind, identity_type, identity, unverified, number, happened, time in read(
        "SELECT i.id, i.kind, i.identity_type, i.identity, i.marked, h.id, h.happened, h.time"
        f" FROM ({selection.sql}) m JOIN happenings h ON h.id = m.happening"
        " JOIN items i ON i.id = m.item ORDER BY m.time, i.id, h.time, h.id",
        selection.values,
    ):
        key = (
            int(str(item)),
            str(kind),
            str(identity_type),
            str(identity),
            int(str(unverified)),
        )
        matched.setdefault(key, []).append(
            Matched(int(str(number)), str(happened), datetime.fromisoformat(str(time)))
        )
    return tuple(
        Entry(
            item=item,
            kind=kind,
            identity_type=identity_type,
            identity=identity,
            happenings=tuple(happenings),
            people=tuple(people.get(item, ())),
            removed=removed.get(item),
            unverified=bool(unverified),
        )
        for (item, kind, identity_type, identity, unverified), happenings in (
            matched.items()
        )
    )


def state_covered(read: Change, query: Query, widened: tuple[Widened, ...]) -> Covered:
    """States what was searched and what of it the records do not hold, from `coverage` and
    `coverage_gaps` (lookups R-75). The dates searched are compared with those tables' times as they
    stand, whether the period is set on happenings or on a time the item holds."""
    kinds = tuple(dict.fromkeys(query.kinds)) or tuple(
        str(row[0])
        for row in read(
            "SELECT kind FROM items UNION SELECT kind FROM coverage"
            " UNION SELECT kind FROM coverage_gaps ORDER BY kind"
        )
    )
    period = query.period or Period()
    missing: list[Missing] = []
    for kind in kinds:
        if kind in NOT_RECORDED:
            missing.append(NotRecorded(kind))
            continue
        sources = read(
            "SELECT source, first_reached FROM coverage WHERE kind = ? ORDER BY source",
            (kind,),
        )
        if not sources:
            missing.append(NoFirstReached(kind))
        for source, first_reached in sources:
            first = datetime.fromisoformat(str(first_reached))
            if period.since is None or period.since < first:
                missing.append(BeforeFirstReached(str(source), kind, first))
        for source, since, until, why in read(
            "SELECT source, since, until, why FROM coverage_gaps WHERE kind = ?"
            " ORDER BY since, source",
            (kind,),
        ):
            start = datetime.fromisoformat(str(since))
            end = datetime.fromisoformat(str(until))
            if (period.since is None or end >= period.since) and (
                period.until is None or start < period.until
            ):
                missing.append(Gap(str(source), kind, start, end, str(why)))
    return Covered(
        kinds,
        widened,
        query.addresses,
        period.since,
        period.until,
        period.on,
        tuple(missing),
        query.verified_only,
    )


def _latest(column: str, also: str = "true") -> str:
    """The column from the item's latest happening that set a field, whose name is bound."""
    return (
        f"SELECT {column} FROM happenings e JOIN happening_fields f ON f.happening = e.id"
        f" WHERE e.item = h.item AND f.field = ? AND {also}"
        " ORDER BY e.time DESC, e.id DESC LIMIT 1"
    )


def _exact(declared: QueryField, value: SmallValue) -> tuple[str, Value]:
    """The condition on a `happening_fields` row `w`, with the value as the row holds it."""
    if declared.held is Held.STRING:
        return "w.string IN (SELECT id FROM strings WHERE value = ?)", str(value)
    match value:
        case datetime():
            return "w.value = ?", _text(value)
        case bool() | int():
            return "w.value = ?", str(int(value))
        case str():
            raise TypeError("a small value is not given as text")


def _matching(text: str) -> tuple[str, Value]:
    """The condition on a `happening_fields` row `w`. Each word is quoted, so that nothing in the
    text is read as the search's own syntax."""
    words = _words(text)
    phrases = " ".join('"' + word.replace('"', '""') + '"' for word in words)
    return (
        "w.string IN (SELECT rowid FROM strings_search WHERE strings_search MATCH ?)",
        phrases,
    )


def _words(text: str) -> list[str]:
    """The text's words that hold a letter or digit, which the search's tokenizer, FTS5's
    `unicode61`, reads as word characters, so that each word given can find something.

    The match is close, not exact, in both directions, because the tokenizer's tables are those of
    Unicode 6.1: 21 code points Python counts as letters (U+19B0 to U+19C0, U+19C8 to U+19C9,
    U+1CF2 to U+1CF3) are separators to it, so a word of only those passes here and finds nothing;
    and about 3,300 characters added since 6.1 that Python counts as neither letter nor digit, such as U+20BD, the
    tokenizer reads as word characters, so a word of only those is refused though it could match."""
    return [
        word
        for word in text.replace("\0", " ").split()
        if any(unicodedata.category(each)[0] in "LN" or unicodedata.category(each) == "Co"
               for each in word)
    ]


def _marks(count: int) -> str:
    return ", ".join("?" * count)


def _where(conditions: list[str]) -> str:
    return " WHERE " + " AND ".join(conditions) if conditions else ""


def _text(time: datetime) -> str:
    return time.astimezone(UTC).isoformat()
