"""The reads of the record of his account that scheduling chains make (Stevens project,
`docs/design/chains/check-scheduling-request.md`, steps 7 and 12, and
`docs/design/chains/new-mail.md`, step 8), and the read of the item a prepared entry concerns, which
the dashboard's prepared-work view shows (`docs/areas/dashboard/design/work-pages.md`, "Data",
`concerns`; arrivals R-120), and of an event's subject, which names it in a raised request's clashes
(`content`, `what`).

Each one reaches happenings through `lookups.select_matching` (lookups CH-15). Where a `Query`
cannot express what a read needs, the read adds it around the selection, and every value is bound.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime

from stevens_assistant.records.happenings import (
    ONE_ITEM_EACH,
    SAME_IDENTITY,
    Happened,
    identity_types,
)
from stevens_assistant.records.holders import HOLDER
from stevens_assistant.records.lookups import (
    FIELDS,
    Exact,
    Period,
    Query,
    Unreadable,
    select_matching,
)
from stevens_assistant.store import Change, Row, Store, StoreError, Value


@dataclass(frozen=True)
class Clash:
    """An event on his calendar that overlaps a span."""

    identity_type: str
    identity: str
    start: datetime
    end: datetime
    show_as: str


@dataclass(frozen=True)
class BookedEvent:
    """An event the product booked."""

    identity_type: str
    identity: str


@dataclass(frozen=True)
class ItemHappening:
    """One happening on an item."""

    happened: Happened
    time: datetime
    by_product: bool
    """Whether a `work` entry of the product took it."""


@dataclass(frozen=True)
class Sender:
    """Who sent an item: the address it came from, and the person's name where it may be given."""

    name: str | None
    address: str


@dataclass(frozen=True)
class ItemConcern:
    """The item a prepared entry concerns, as the prepared-work view needs it."""

    kind: str
    identity_type: str
    identity: str
    sender: Sender | None
    """The sender, or for an event its organiser; None where the item names neither."""
    unverified: bool
    """Whether the item is marked unverified where it is shown (arrivals R-120): `items.marked`, so
    a colleague's item, unverified but unmarked, shows no mark. The field keeps its name, which the
    dashboard's prepared view and its approval prompt read; the sender's name is still left out on
    `items.unverified` (R-121)."""


@dataclass(frozen=True)
class ShownFacts:
    """What the records hold of how an item is shown, from which `Records.find_item_shown` builds an
    `ItemShown`, which this module cannot import (records' `__init__` imports this module)."""

    kind: str
    """`message` or `event`."""
    title: str
    """The latest recorded subject, or empty where none is held."""
    when: datetime
    """A message's received time, an event's latest start, or else the item's first recorded
    time."""
    sender: str | None
    """A message's sender's address, as `find_item_concern` finds the sender; None for an event."""


_CLASHING = ("busy", "oof", "tentative")
"""The ways his calendar shows him at an event that make it a clash (assistant R-65)."""


def find_request_clashes(
    store: Store,
    start: datetime,
    end: datetime,
    leaving_out: tuple[str, str] | None = None,
) -> tuple[Clash, ...] | Unreadable:
    """The events that overlap the span from `start` to `end` at which his calendar shows him busy,
    out of office or tentative, by their latest values, the earliest first
    (check_scheduling_request step 7, assistant R-65). A series' own item, a removed event and a
    cancelled one are left out.

    `leaving_out` is the identity type and identity of the request's own event. Every item with that
    identity is left out, and every occurrence of it where it is a series."""
    try:
        with store.transaction() as read:
            starts = _events(read, Query(period=Period(until=end, on="start")))
            ends = {
                row[0]: _time(row[3])
                for row in _events(read, Query(period=Period(since=start, on="end")))
            }
            shown = {
                row[0]: show_as
                for show_as in _CLASHING
                for row in _events(read, Query(fields=(Exact("show_as", show_as),)))
            }
            gone = _items(read, Query(happened=(Happened.REMOVED,)))
            gone |= _items(read, Query(fields=(Exact("is_cancelled", True),)))
            series_items = _items(read, Query(fields=(Exact("type", "seriesMaster"),)))
            # Which series an item belongs to is held on the item, which a `Query` does not reach.
            links = read("SELECT series FROM items WHERE series IS NOT NULL")
            series_items |= {row[0] for row in links}
            own = {
                row[0]
                for row in read(
                    "SELECT i.id FROM items i LEFT JOIN items s ON s.id = i.series"
                    " WHERE i.kind = 'event'"
                    " AND ((i.identity_type IN (SELECT value FROM json_each(?1)) AND i.identity = ?2)"
                    " OR (s.identity_type IN (SELECT value FROM json_each(?1)) AND s.identity = ?2))",
                    (identity_types(leaving_out[0]), leaving_out[1])
                    if leaving_out
                    else ("[]", None),
                )
            }
    except StoreError as error:
        return _unreadable(error)
    left_out = gone | series_items | own
    clashes = (
        Clash(
            str(identity_type),
            str(identity),
            _time(starts_at),
            ends[item],
            shown[item],
        )
        for item, identity_type, identity, starts_at in starts
        # A period's `since` takes in its bound, and an event that ends then does not overlap.
        if item in ends
        and ends[item] > start
        and item in shown
        and item not in left_out
    )
    return tuple(sorted(clashes, key=lambda clash: (clash.start, clash.identity)))


def find_booked_event_thread(
    store: Store, conversation: str
) -> BookedEvent | None | Unreadable:
    """The event on his calendar that the product booked from the thread `conversation`, or None
    (new_mail step 8, assistant R-3).

    The product booked an event where the happening that created it names a `work` entry and carries
    that thread as `booked_from_thread`, and a removed event is not one. Of several, the one booked
    last is given."""
    query = Query(
        kinds=("event",),
        happened=(Happened.CREATED,),
        fields=(Exact("booked_from_thread", conversation),),
    )
    try:
        with store.transaction() as read:
            selection = select_matching(query, ())
            # A `Query` cannot ask for the work a happening names, or what that happening itself
            # carried where it asks for a field's latest value.
            found = read(
                "SELECT i.id, i.identity_type, i.identity"
                f" FROM ({selection.sql}) m JOIN happenings h ON h.id = m.happening"
                " JOIN items i ON i.id = m.item"
                " WHERE h.work IS NOT NULL AND EXISTS (SELECT 1 FROM happening_fields f"
                " WHERE f.happening = h.id AND f.field = ?)"
                " ORDER BY h.time DESC, h.id DESC",
                (*selection.values, FIELDS["booked_from_thread"].stored),
            )
            removed = _items(read, Query(happened=(Happened.REMOVED,)))
    except StoreError as error:
        return _unreadable(error)
    return next(
        (
            BookedEvent(str(identity_type), str(identity))
            for item, identity_type, identity in found
            if item not in removed
        ),
        None,
    )


def find_item_happenings(
    store: Store, kind: str, identity_type: str, identity: str, after: datetime
) -> tuple[ItemHappening, ...] | Unreadable:
    """What happened to an item after `after`, the earliest first, so that the caller can tell
    whether he answered a request by another route since (check_scheduling_request step 12,
    assistant R-63). Every item of that kind with that identity is read."""
    try:
        with store.transaction() as read:
            selection = select_matching(
                Query(kinds=(kind,), period=Period(since=after)), ()
            )
            # A `Query` cannot name an item, nor ask for the work a happening names.
            found = read(
                "SELECT h.happened, m.time, h.work IS NOT NULL"
                f" FROM ({selection.sql}) m JOIN happenings h ON h.id = m.happening"
                " JOIN items i ON i.id = m.item"
                f" WHERE i.{SAME_IDENTITY} AND i.identity = ? ORDER BY m.time, h.id",
                (*selection.values, identity_types(identity_type), identity),
            )
    except StoreError as error:
        return _unreadable(error)
    return tuple(
        ItemHappening(Happened(str(happened)), _time(time), bool(by_product))
        for happened, time, by_product in found
        # A period's `since` takes in its bound, and a happening at that time is not after it.
        if _time(time) > after
    )


def find_arrival_time(
    store: Store, kind: str, identity_type: str, identity: str
) -> datetime | None | Unreadable:
    """The time of the item's latest arrival, which is its time received, or None where the records
    hold none: a message he sent stands at the time sent, and an arrival with `time_found` set at
    when the product found it. Take-in pairs a removal and an arrival as a move only where this
    time equals the arrival's (records Q-193, ruled in Stevens edc42278)."""
    try:
        with store.transaction() as read:
            # Neither `select_matching` nor `find_item_happenings` reads one happening kind of an
            # item without a period, so the read is its own.
            found = read(
                "SELECT h.time FROM happenings h JOIN items i ON i.id = h.item"
                f" WHERE i.kind = ? AND i.{SAME_IDENTITY} AND i.identity = ?"
                " AND h.happened = ? AND h.time_found = 0"
                " ORDER BY h.time DESC, h.id DESC LIMIT 1",
                (kind, identity_types(identity_type), identity, Happened.ARRIVED.value),
            )
    except StoreError as error:
        return _unreadable(error)
    return _time(found[0][0]) if found else None


_SENDING = ("sender", "organiser")
"""The parts that say who sent an item: a message's sender, an event's organiser."""


def find_item_concern(store: Store, identity: str) -> ItemConcern | None | Unreadable:
    """The item whose identity is `identity`, as a prepared entry names it, or None where the records
    hold no one such item.

    An identity held by two items, under two identity types, names neither, so that neither's sender
    or mark is given as the entry's. A Graph ID or an immutable ID names one item, an occurrence
    included, which take-in records under its own ID with its start; any other identity type names
    the series, the row with no occurrence start (records R-74; meta's review of 12f7612). So an
    occurrence held under such a type, say an iCalUId, would be given as its series; take-in holds
    events by Graph ID alone, so none is held so today (meta's review of 0a714a0, low 1).

    The sender is the one the item's first happening that names a sender or organiser gives. Where
    the item's sender is unverified, marked or not, the sender is given by address alone: the
    records keep no name from an unverified sender's header, and a name they hold for that address
    from other mail would make a forged sender look known (R-121). The mark given is `items.marked`
    (R-120), which a colleague's item does not carry."""
    try:
        with store.transaction() as read:
            items = read(
                "SELECT id, kind, identity_type, identity, unverified, marked FROM items"
                f" WHERE identity = ? AND (occurrence_start IS NULL OR {SAME_IDENTITY})",
                (identity, identity_types(_ONE_ITEM)),
            )
            if len(items) != 1:
                return None
            item, kind, identity_type, held, unverified, marked = items[0]
            sender = _sender(read, item, unverified=bool(unverified))
    except StoreError as error:
        return _unreadable(error)
    return ItemConcern(str(kind), str(identity_type), str(held), sender, bool(marked))


def _sender(read: Change, item: Value, *, unverified: bool) -> Sender | None:
    selection = select_matching(Query(), ())
    # A `Query` cannot name an item, nor ask for the people of a happening.
    # The sender is the address's holder at the item's people time, not the linked person, which a
    # card happening recorded late can leave stale (meta's review of 623284d, item 3).
    found = read(
        "SELECT o.person, a.address"
        f" FROM ({selection.sql}) m JOIN happenings h ON h.id = m.happening"
        " JOIN happening_people p ON p.happening = h.id"
        f" JOIN addresses a ON a.id = p.address JOIN addresses o ON o.id = {HOLDER}"
        f" WHERE m.item = ? AND p.part IN ({', '.join('?' for _ in _SENDING)})"
        " ORDER BY m.time, m.happening LIMIT 1",
        (*selection.values, item, *_SENDING),
    )
    if not found:
        return None
    person, address = found[0]
    return Sender(None if unverified else _name(read, person), str(address))


def _name(read: Change, person: Value) -> str | None:
    """The person's name now, or the last one held where none is held now."""
    rows = read(
        "SELECT s.value FROM person_details d JOIN strings s ON s.id = d.value"
        " WHERE d.person = ? AND d.detail = 'name'"
        " ORDER BY d.until IS NULL DESC, d.since DESC, d.id DESC LIMIT 1",
        (person,),
    )
    return str(rows[0][0]) if rows else None


def _items(read: Change, query: Query) -> set[Value]:
    """The events the query matches."""
    return {row[0] for row in _events(read, query)}


def _unreadable(error: StoreError) -> Unreadable:
    return Unreadable(f"the records could not be read: {error}")


def _events(read: Change, query: Query) -> list[Row]:
    """Each event the query matches, once: its item, identity type, identity and the time the
    query's period is set on."""
    selection = select_matching(replace(query, kinds=("event",)), ())
    return read(
        "SELECT DISTINCT i.id, i.identity_type, i.identity, m.time"
        f" FROM ({selection.sql}) m JOIN items i ON i.id = m.item",
        selection.values,
    )


def _time(stored: object) -> datetime:
    return datetime.fromisoformat(str(stored))


def find_item_subject(
    store: Store, identity_type: str, identity: str
) -> str | None | Unreadable:
    """The latest subject of the item held under that identity type and identity, or None where the
    records hold no one such item or no subject for it. A clash's event is named by it (dashboard
    work-pages decisions, 2026-12-22). A Graph ID or an immutable ID names an occurrence too, since
    a clash holds the ID the calendar gave the occurrence; any other type names the series, the row
    with no occurrence start (records R-74; meta's review of 12f7612). So a clash on an occurrence
    held under such a type, say an iCalUId, would be named by its series' subject; take-in holds
    events by Graph ID alone, so none is held so today (meta's review of 0a714a0, low 1)."""
    try:
        with store.transaction() as read:
            items = read(
                f"SELECT id FROM items WHERE {SAME_IDENTITY} AND identity = ?"
                + ("" if identity_type in ONE_ITEM_EACH else " AND occurrence_start IS NULL"),
                (identity_types(identity_type), identity),
            )
            if len(items) != 1:
                return None
            selection = select_matching(Query(), ())
            # A `Query` cannot name an item, nor give a field's value.
            found = read(
                "SELECT s.value"
                f" FROM ({selection.sql}) m JOIN happening_fields f ON f.happening = m.happening"
                " LEFT JOIN strings s ON s.id = f.string WHERE m.item = ? AND f.field = ?"
                " ORDER BY m.time DESC, m.happening DESC LIMIT 1",
                (*selection.values, items[0][0], FIELDS["subject"].stored),
            )
    except StoreError as error:
        return _unreadable(error)
    return None if not found or found[0][0] is None else str(found[0][0])


_SHOWN_KINDS = ("message", "event")
"""The kinds of item an `ItemShown` shows."""


_ONE_ITEM = min(ONE_ITEM_EACH)
"""Either type of `ONE_ITEM_EACH`, which `identity_types` widens to both."""


def find_item_shown(store: Store, identity: str) -> ShownFacts | None | Unreadable:
    """How the item whose identity is `identity` is shown, from its recorded happenings, for
    `leave_for_him`, whose callers give the item's identity alone (chains `leave_for_him`). None
    where the records hold no one such item, as `find_item_concern` finds it, where it is neither a
    message nor an event, or where no time is recorded for it.

    A message's title is its latest recorded subject, its time the time it was received (its
    earliest happening whose time its source gave) and its sender the address `find_item_concern`
    gives. An event's title is its latest subject and its time its latest start; it has no sender. A
    missing subject is an empty title, and a missing time the item's first recorded time."""
    try:
        with store.transaction() as read:
            # A Graph ID or an immutable ID names one item, an occurrence included, which take-in
            # records with its start (meta's review of the join, item 4); any other identity type
            # names the series, the row with no occurrence start (records R-74).
            items = read(
                "SELECT id, kind, unverified FROM items WHERE identity = ?"
                f" AND (occurrence_start IS NULL OR {SAME_IDENTITY})",
                (identity, identity_types(_ONE_ITEM)),
            )
            if len(items) != 1:
                return None
            item, kind, unverified = items[0]
            if kind not in _SHOWN_KINDS:
                return None
            title = _latest_field(read, item, "subject")
            first, received = _first_times(read, item)
            if kind == "message":
                when = received or first
                sender = _sender(read, item, unverified=bool(unverified))
                address = None if sender is None else sender.address
            else:
                start = _latest_field(read, item, "start")
                when = _time(start) if start is not None else first
                address = None
    except StoreError as error:
        return _unreadable(error)
    if when is None:
        return None
    return ShownFacts(str(kind), title or "", when, address)


def _latest_field(read: Change, item: Value, name: str) -> str | None:
    """The field's value as the item's latest happening that set it holds it, string or small, or
    None where none set it or the latest emptied it."""
    selection = select_matching(Query(), ())
    # A `Query` cannot name an item, nor give a field's value.
    found = read(
        "SELECT coalesce(s.value, f.value)"
        f" FROM ({selection.sql}) m JOIN happening_fields f ON f.happening = m.happening"
        " LEFT JOIN strings s ON s.id = f.string"
        " WHERE m.item = ? AND f.field = ? AND f.position = 0"
        " ORDER BY m.time DESC, m.happening DESC LIMIT 1",
        (*selection.values, item, FIELDS[name].stored),
    )
    return None if not found or found[0][0] is None else str(found[0][0])


def _first_times(read: Change, item: Value) -> tuple[datetime | None, datetime | None]:
    """The item's first recorded time, and its first time its source gave, None where none is."""
    selection = select_matching(Query(), ())
    # A `Query` cannot name an item, nor ask whether a happening's time was its source's.
    found = read(
        "SELECT min(m.time), min(CASE WHEN h.time_found = 0 THEN m.time END)"
        f" FROM ({selection.sql}) m JOIN happenings h ON h.id = m.happening WHERE m.item = ?",
        (*selection.values, item),
    )
    first, given = found[0] if found else (None, None)
    return (
        None if first is None else _time(first),
        None if given is None else _time(given),
    )
