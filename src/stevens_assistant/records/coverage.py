"""What the record of his account covers: each source's first-reached time and the spans it does
not hold, in `coverage` and `coverage_gaps` (Stevens project,
`docs/areas/records/design/take-in.md`, "Interface" and "Data"), and the reads of the record that
taking in his account needs. Each lookup states what it covered from the two tables (lookups
R-75)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from stevens_assistant.records.happenings import SAME_IDENTITY, identity_types
from stevens_assistant.store import Change, Store

_LASTING = "could not be taken in"
"""The reason of a span that no later read can recover, such as when items a restarted read lost
were removed, so its row lasts for good and a count over it always says so (lookups R-75)."""

_WHY = ("not yet taken in", _LASTING)
"""The reasons `coverage_gaps` allows."""


@dataclass(frozen=True)
class Gap:
    """A span of a source's items of one kind that the record does not hold."""

    id: int
    source: str
    kind: str
    since: datetime
    until: datetime
    why: str
    """'not yet taken in' or 'could not be taken in'."""


class StandingSpan(Protocol):
    """A span no read can reach, as the chain's `Span` gives it. A protocol, because `records` may
    not import from `chains`."""

    @property
    def since(self) -> datetime: ...

    @property
    def until(self) -> datetime: ...

    @property
    def why(self) -> str: ...


def reach_source(store: Store, source: str, kind: str, time: datetime) -> None:
    """Keeps the time setup first reached the source for the kind. A later call changes nothing."""
    with store.transaction() as change:
        change(
            "INSERT INTO coverage (source, kind, first_reached) VALUES (?, ?, ?)"
            " ON CONFLICT (source, kind) DO NOTHING",
            (source, kind, _text(time)),
        )


def open_gap(
    store: Store, source: str, kind: str, since: datetime, until: datetime, why: str
) -> int:
    """Keeps a span the record does not hold, and returns its ID."""
    with store.transaction() as change:
        return _insert(change, source, kind, since, until, why)


def close_gap(store: Store, gap: int) -> None:
    """Removes a span, once the record holds it."""
    with store.transaction() as change:
        change("DELETE FROM coverage_gaps WHERE id = ?", (gap,))


def gaps(store: Store, source: str, kind: str) -> tuple[Gap, ...]:
    """The spans of the source's items of the kind that the record does not hold, earliest first."""
    with store.transaction() as change:
        rows = change(
            "SELECT id, since, until, why FROM coverage_gaps WHERE source = ? AND kind = ?"
            " ORDER BY since, id",
            (source, kind),
        )
    return tuple(
        Gap(
            int(str(number)),
            source,
            kind,
            datetime.fromisoformat(str(since)),
            datetime.fromisoformat(str(until)),
            str(why),
        )
        for number, since, until, why in rows
    )


def replace_standing(
    store: Store,
    source: str,
    kind: str,
    spans: Iterable[StandingSpan],
    *,
    keep: frozenset[int],
) -> None:
    """Writes `spans` in place of the source's and kind's gaps, leaving those whose IDs are in
    `keep`: the open gaps of a read in hand, which the table cannot tell from standing ones.

    A row that could not be taken in is never deleted, whatever `keep` holds. It is told by its
    reason here, so that no caller can forget it and the table needs no new column. A span that
    such a row already holds, or that `spans` gave before, is not written again, since each
    calendar read hands on the same one."""
    with store.transaction() as change:
        lasting: set[tuple[str, str]] = set()
        for number, since, until, why in change(
            "SELECT id, since, until, why FROM coverage_gaps WHERE source = ? AND kind = ?",
            (source, kind),
        ):
            if why == _LASTING:
                lasting.add((str(since), str(until)))
            elif number not in keep:
                change("DELETE FROM coverage_gaps WHERE id = ?", (number,))
        for span in spans:
            if span.why == _LASTING:
                times = (_text(span.since), _text(span.until))
                if times in lasting:
                    continue
                lasting.add(times)
            _insert(change, source, kind, span.since, span.until, span.why)


def held_items(
    store: Store, source: str, kind: str, location: str, *, with_removed: bool = False
) -> frozenset[str]:
    """The identities of the items of the kind now in `location` that the source has given a
    happening of and whose latest happening is not their removal, or, `with_removed`, whatever
    their latest happening, so that a read of one removed can be written as its return."""
    query = (
        "SELECT i.identity FROM items i JOIN strings s ON s.id = i.location"
        " WHERE i.kind = ? AND s.value = ?"
        " AND EXISTS (SELECT 1 FROM happenings WHERE item = i.id AND source = ?)"
    )
    if not with_removed:
        query += (
            " AND (SELECT happened FROM happenings WHERE item = i.id"
            " ORDER BY time DESC, id DESC LIMIT 1) <> 'removed'"
        )
    with store.transaction() as change:
        rows = change(query, (kind, location, source))
    return frozenset(str(identity) for (identity,) in rows)


@dataclass(frozen=True)
class Place:
    """Where the record holds an item now: the folder its latest happening that named one put it
    in, or None where none named one; and `since`, the time of its latest happening other than a
    removal, or None where it has none. A removal is left out because under immutable IDs it may
    be the trace of the very move the take-in then finds (`Records.move_work`, records R-161)."""

    location: str | None
    since: datetime | None = None


def item_place(
    store: Store, kind: str, identity_type: str, identity: str
) -> Place | None:
    """Where the record holds the item, removed or not, or None where it holds no such item. Of two
    made before identities of this type were matched alone, the first made, as `record_happening`
    finds it."""
    with store.transaction() as change:
        rows = change(
            "SELECT s.value, (SELECT max(h.time) FROM happenings h"
            " WHERE h.item = i.id AND h.happened <> 'removed')"
            " FROM items i LEFT JOIN strings s ON s.id = i.location"
            f" WHERE i.kind = ? AND i.{SAME_IDENTITY} AND i.identity = ? ORDER BY i.id LIMIT 1",
            (kind, identity_types(identity_type), identity),
        )
    if not rows:
        return None
    location, since = rows[0]
    return Place(
        None if location is None else str(location),
        None if since is None else datetime.fromisoformat(str(since)),
    )


def items_with_field(
    store: Store, kind: str, name: str, value: str
) -> tuple[str, ...]:
    """The identities of the items of the kind that have a happening whose field `name` holds the
    string `value`, removed items among them, in the order the items were first recorded."""
    with store.transaction() as change:
        rows = change(
            "SELECT i.identity FROM items i JOIN happenings h ON h.item = i.id"
            " JOIN happening_fields f ON f.happening = h.id"
            " JOIN strings s ON s.id = f.string"
            " WHERE i.kind = ? AND f.field = ? AND s.value = ?"
            " GROUP BY i.identity ORDER BY min(i.id)",
            (kind, name, value),
        )
    return tuple(str(identity) for (identity,) in rows)


def _insert(
    change: Change,
    source: str,
    kind: str,
    since: datetime,
    until: datetime,
    why: str,
) -> int:
    if why not in _WHY:
        raise ValueError(f"a gap is {' or '.join(map(repr, _WHY))}, not {why!r}")
    rows = change(
        "INSERT INTO coverage_gaps (source, kind, since, until, why)"
        " VALUES (?, ?, ?, ?, ?) RETURNING id",
        (source, kind, _text(since), _text(until), why),
    )
    return int(str(rows[0][0]))


def _text(time: datetime) -> str:
    """The time as the store holds it, in UTC, so that times sort as text."""
    return time.astimezone(UTC).isoformat()
