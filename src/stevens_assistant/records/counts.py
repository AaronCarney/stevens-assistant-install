"""Counts the items in the records that match a typed query, by code alone, broken down by a detail
and by span of time (Stevens project, `docs/design/chains/look-up-records.md`, extension 4a).

A count matches happenings with the lookup's own compiled query, so that the two never differ in
what they find (lookups CH-15). As there, every SQL text is built from fixed text of the records
modules, and every value the caller gives is bound as a parameter.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum

from stevens_assistant.records.happenings import SmallValue
from stevens_assistant.records.holders import HOLDER
from stevens_assistant.records.lookups import (
    CANCELLED_BEFORE,
    FIELDS,
    Covered,
    Query,
    Refusal,
    Selection,
    Unreadable,
    check_kinds,
    check_query,
    check_spans,
    item_latest,
    select_matching,
    state_covered,
    widen_people,
)
from stevens_assistant.store import Change, Store, StoreError, Value


class Unit(StrEnum):
    """A span of time a count is broken down by, taken in UTC."""

    DAY = "day"
    WEEK = "week"
    MONTH = "month"
    QUARTER = "quarter"
    YEAR = "year"


@dataclass(frozen=True)
class ByField:
    """By the latest value of a field a query may name."""

    field: str


@dataclass(frozen=True)
class ByPerson:
    """By each person the matched happenings concern, with the part the query names, where it names
    one. A part's key is the person's ID."""


@dataclass(frozen=True)
class ByDetail:
    """By a detail on those people, such as a firm, as it stood at the happening."""

    detail: str


@dataclass(frozen=True)
class ByKind:
    """By the kind of item."""


type Breakdown = ByField | ByPerson | ByDetail | ByKind


@dataclass(frozen=True)
class Count:
    query: Query
    """The filters and the period, as for a lookup."""
    by: Breakdown | None = None
    span: Unit | None = None


@dataclass(frozen=True)
class CountedItem:
    item: int
    unverified: bool
    """Whether it is marked unverified where it is shown (arrivals R-120): `items.marked`, so a
    colleague's item, unverified but unmarked, is not. The field keeps its name, which the answers'
    "N with an unverified sender" reads."""


@dataclass(frozen=True)
class Tally:
    """One part of the breakdown."""

    key: SmallValue | None
    """The field's value, the person's ID, the detail's value or the kind. None where the count has
    no breakdown by a detail, and for the items that have no value for it."""
    start: date | None
    """The first day of the span of time, or None where the count has no span."""
    items: tuple[CountedItem, ...]
    """Each distinct item in the part, by ID."""

    @property
    def number(self) -> int:
        return len(self.items)

    @property
    def unverified(self) -> int:
        """How many of the items are marked unverified (arrivals R-120)."""
        return sum(each.unverified for each in self.items)


@dataclass(frozen=True)
class Counted:
    parts: tuple[Tally, ...]
    """The parts that hold an item, by span and then by key, the part with no key last."""
    covered: Covered


def count_records(store: Store, count: Count) -> Counted | Refusal | Unreadable:
    """Checks the count, then counts each item at most once in each part (lookups R-74). A count
    that fails the check is returned as a `Refusal`, and a store that cannot be read as
    `Unreadable`, not raised, as `look_up_records` does."""
    refusal = check_query(count.query)
    if refusal is not None:
        return refusal
    if isinstance(count.by, ByField) and count.by.field not in FIELDS:
        return Refusal(
            count.by.field,
            f"the records have no field named {count.by.field!r}; they have"
            f" {', '.join(FIELDS)}",
        )
    try:
        with store.transaction() as read:
            refusal = check_kinds(read, count.query.kinds)
            if refusal is not None:
                return refusal
            if isinstance(count.by, ByDetail):
                refusal = _check_detail(read, count.by.detail)
                if refusal is not None:
                    return refusal
            widened = widen_people(read, count.query.people)
            refusal = check_spans(count.query, widened)
            if refusal is not None:
                return refusal
            selection = select_matching(count.query, widened)
            return Counted(
                _tallies(read, count, selection),
                state_covered(read, count.query, widened),
            )
    except StoreError as error:
        return Unreadable(f"the records could not be read: {error}")


def _check_detail(read: Change, detail: str) -> Refusal | None:
    """The details are not a fixed list, so the known ones are those the records hold on anyone."""
    known = [
        str(row[0])
        for row in read("SELECT DISTINCT detail FROM person_details ORDER BY detail")
    ]
    if detail in known:
        return None
    return Refusal(
        detail,
        f"the records have no detail on a person named {detail!r}; they have"
        f" {', '.join(known) or 'none'}",
    )


SERIES_OWN = (
    "(EXISTS (SELECT 1 FROM items o WHERE o.series = i.id)"
    f" OR ifnull({item_latest('s.value', 'type')}, '') = 'seriesMaster')"
)
"""The item `i` stands for a recurring series and not for one of its occurrences, so that no count
takes it in (records-store design, Data, "Occurrences")."""

def _tallies(read: Change, count: Count, selection: Selection) -> tuple[Tally, ...]:
    keys = _keys(read, count, selection)
    # The keys each item has in each span, from all its matched happenings there, so that it falls
    # in the part with no key only where none of them gives one.
    found: dict[tuple[CountedItem, date | None], set[SmallValue]] = {}
    for happening, item, time, unverified in read(
        "SELECT m.happening, m.item, m.time, i.marked"
        f" FROM ({selection.sql}) m JOIN items i ON i.id = m.item"
        f" WHERE NOT {SERIES_OWN} AND NOT {CANCELLED_BEFORE}",
        selection.values,
    ):
        start = None if count.span is None else _start(str(time), count.span)
        counted = CountedItem(int(str(item)), bool(unverified))
        found.setdefault((counted, start), set()).update(
            keys.get(int(str(happening)), ())
        )
    parts: dict[tuple[date | None, SmallValue | None], list[CountedItem]] = {}
    for (counted, start), held in found.items():
        for key in held or (None,):
            parts.setdefault((start, key), []).append(counted)
    return tuple(
        Tally(key, start, tuple(sorted(items, key=lambda each: each.item)))
        for (start, key), items in sorted(
            parts.items(), key=lambda part: _order(*part[0])
        )
    )


def _order(start: date | None, key: SmallValue | None) -> tuple[date, bool, int, str]:
    number = key if isinstance(key, int) else 0
    text = "" if key is None or isinstance(key, int) else str(key)
    return start or date.min, key is None, number, text


def _keys(
    read: Change, count: Count, selection: Selection
) -> dict[int, set[SmallValue]]:
    """The values of the breakdown that each matched happening gives."""
    part, by = count.query.part, count.by
    match by:
        case None:
            return {}
        case ByKind():
            return _gathered(
                read(
                    f"SELECT m.happening, i.kind FROM ({selection.sql}) m"
                    " JOIN items i ON i.id = m.item",
                    selection.values,
                )
            )
        case ByField():
            return _field_keys(read, by.field, selection)
        case ByPerson():
            return _gathered(_people_rows(read, part, selection, "o.person"))
        case ByDetail():
            return _gathered(
                _people_rows(
                    read,
                    part,
                    selection,
                    "s.value",
                    " JOIN person_details d ON d.person = o.person AND d.detail = ?"
                    " AND d.since <= h.time AND (d.until IS NULL OR h.time < d.until)"
                    " JOIN strings s ON s.id = d.value",
                    (by.detail,),
                )
            )


def _gathered(rows: list[tuple[Value, ...]]) -> dict[int, set[SmallValue]]:
    keys: dict[int, set[SmallValue]] = {}
    for happening, key in rows:
        keys.setdefault(int(str(happening)), set()).add(
            key if isinstance(key, int) else str(key)
        )
    return keys


def _people_rows(
    read: Change,
    part: str | None,
    selection: Selection,
    column: str,
    join: str = "",
    bound: tuple[Value, ...] = (),
) -> list[tuple[Value, ...]]:
    """The column for each person on each matched happening who had the part, where one is named.
    The person `o.person` is the address's one holder at the item's people time
    (`holders.people_time`), as a lookup takes it (lookups R-73)."""
    return read(
        f"SELECT m.happening, {column} FROM ({selection.sql}) m"
        " JOIN happenings h ON h.id = m.happening"
        " JOIN happening_people p ON p.happening = h.id"
        " JOIN addresses a ON a.id = p.address"
        f" JOIN addresses o ON o.id = {HOLDER}" + join + " WHERE ? IS NULL OR p.part = ?",
        (*selection.values, *bound, part, part),
    )


def _field_keys(
    read: Change, field: str, selection: Selection
) -> dict[int, set[SmallValue]]:
    """Each value of the field as the latest happening that set it on the item left it."""
    declared = FIELDS[field]
    keys: dict[int, set[SmallValue]] = {}
    for happening, string, value in read(
        f"SELECT m.happening, s.value, f.value FROM ({selection.sql}) m"
        " JOIN happening_fields f ON f.field = ? AND f.happening = (SELECT e.id"
        " FROM happenings e JOIN happening_fields g ON g.happening = e.id"
        " WHERE e.item = m.item AND g.field = ? ORDER BY e.time DESC, e.id DESC LIMIT 1)"
        " LEFT JOIN strings s ON s.id = f.string",
        (*selection.values, declared.stored, declared.stored),
    ):
        key: SmallValue
        if string is not None:
            key = str(string)
        elif value is None:
            continue  # The latest change emptied the field.
        elif declared.time:
            key = datetime.fromisoformat(str(value))
        else:
            # The only small field that is no time holds a truth value.
            key = str(value) == "1"
        keys.setdefault(int(str(happening)), set()).add(key)
    return keys


def _start(time: str, unit: Unit) -> date:
    """The first day of the span that holds the time, in UTC. A week starts on Monday."""
    day = datetime.fromisoformat(time).astimezone(UTC).date()
    match unit:
        case Unit.DAY:
            return day
        case Unit.WEEK:
            return day - timedelta(days=day.weekday())
        case Unit.MONTH:
            return day.replace(day=1)
        case Unit.QUARTER:
            return day.replace(month=day.month - (day.month - 1) % 3, day=1)
        case Unit.YEAR:
            return day.replace(month=1, day=1)
