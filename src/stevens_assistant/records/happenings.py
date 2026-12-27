"""Writes one happening on his account into the record of his account (Stevens project,
`docs/design/chains/record-happening.md`)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum

from stevens_assistant.records.holders import holder_at, people_time
from stevens_assistant.records.tags import move_person_tag
from stevens_assistant.store import Change, Row, Store, Value


class Happened(StrEnum):
    """What happened to an item (records R-66)."""

    ARRIVED = "arrived"
    SENT = "sent"
    CREATED = "created"
    CHANGED = "changed"
    REMOVED = "removed"
    MOVED = "moved"


class AddressKind(StrEnum):
    EMAIL = "email"
    PHONE = "phone"


class Part(StrEnum):
    """The part a person had in a happening (records R-67)."""

    SENDER = "sender"
    RECIPIENT = "recipient"
    ORGANISER = "organiser"
    ATTENDEE = "attendee"


@dataclass(frozen=True)
class PersonOnItem:
    """A person as the item gives them."""

    address: str
    kind: AddressKind
    part: Part
    name: str | None = None
    """The display name the header gave."""


type SmallValue = str | int | bool | datetime
type Field = SmallValue | tuple[SmallValue, ...] | None


@dataclass(frozen=True)
class Happening:
    """One happening as the caller read it. The item's kind and identity are as `items` holds
    them."""

    kind: str
    identity_type: str
    identity: str
    happened: Happened
    time: datetime | None
    """When it happened, or None where the source gave no time."""
    found: datetime
    """When the product found it."""
    source: str
    location: str | None = None
    """The folder or place the item is in now, or None where the source gave none."""
    fields: Mapping[str, Field] = field(default_factory=dict[str, Field])
    """The fields as read, by name. A field with several values is a tuple, and one the item no
    longer has is None. A field left out was not read."""
    people: tuple[PersonOnItem, ...] = ()
    unverified: bool = False
    """Whether the sender was not verified (arrivals R-119)."""
    marked: bool | None = None
    """Whether the item is marked unverified wherever it is shown (arrivals R-120), as
    `arrivals.SenderCheck.marked`. None marks it where `unverified` is set, for a caller that gives
    no mark of its own; new_mail and the take-in's mail give theirs. Only an unverified item may be
    marked."""
    flood: bool = False
    """Whether the item is a flood's, which no model reads in unasked work (unasked-work R-198,
    R-199), as new_mail's `mark_flood_item` finds it. Like the marks above it is never cleared."""
    work: int | None = None
    """The number of the product's `work` entry that took the action, or None where someone else
    did it (records R-108, R-161)."""
    series: str | None = None
    """For an occurrence, the recurring event's identity, of the same kind and identity type."""
    occurrence_start: datetime | None = None
    """For an occurrence, the start the series gave it."""


CONTACT = "contact"
"""The kind of item a contact is, whose happening may list the email addresses it holds."""

EMAIL_ADDRESSES = "email_addresses"
"""The field of a contact's happening that lists every email address the contact holds, so that
`record_happening` gives them to the contact's person (lookups R-73)."""

NONE_NEEDED = "none needed"
"""What the work entry for recording a person says approved it (records R-109). It must equal
`records.NONE_NEEDED`, which is not imported because `records` imports this module."""

_LOCATION = "location"
"""The field under which each happening keeps where it put the item, so that an item's earlier
places are in its history."""

_ONCE = (Happened.ARRIVED, Happened.SENT, Happened.CREATED)
"""What happens to an item only once."""

type _Stored = tuple[tuple[str | None, str | None], ...]
"""A field as `happening_fields` holds it: a string or a small value for each position."""

_EMPTIED: _Stored = ((None, None),)


ONE_ITEM_EACH = frozenset({"graph id", "immutable id"})
"""The identity types that name one item each, an occurrence of a series included, so that an item
is found by its identity alone: a Graph ID, ordinary or immutable, stays with an occurrence that is
moved, and a removal names no series or start (records R-74). The second must equal
`records.IMMUTABLE_ID`, which is not imported because `records` imports this module.

The two types are one name space: take-in holds mail and events under the Graph ID and a left mark
under the immutable ID, both given the same identity, so an item held under either is found under
both (meta's note of 2026-12-22 14:20, on lane-a's of 14:50)."""

SAME_IDENTITY = "identity_type IN (SELECT value FROM json_each(?))"
"""A condition on `items` for the identity types an item may be held under; its value is
`identity_types`."""


def identity_types(identity_type: str) -> str:
    """The identity types an item named by this type may be held under, as `SAME_IDENTITY` takes
    them: both types of `ONE_ITEM_EACH` for either, else the type alone."""
    types = ONE_ITEM_EACH if identity_type in ONE_ITEM_EACH else {identity_type}
    return json.dumps(sorted(types))


_HELD_ONCE = (
    ("left_for_him", "item"),
    ("left_items", "item"),
    ("marketing_kinds", "item"),
)
"""The columns besides `happenings.item` and `items.series` that name a row of `items`. Each is held
at most once per item, by `left_for_him_once_in_a_run`, `left_items_still_left` and the
`marketing_kinds` key, so that two rows folded into one may hold one twice."""


_SAME_ROWS = (
    "NOT EXISTS (SELECT {columns} FROM {table} WHERE happening = o.id"
    " EXCEPT SELECT {columns} FROM {table} WHERE happening = k.id)"
    " AND NOT EXISTS (SELECT {columns} FROM {table} WHERE happening = k.id"
    " EXCEPT SELECT {columns} FROM {table} WHERE happening = o.id)"
)
"""That two happenings `o` and `k` hold the same rows of a table, so that folding one into the
other loses nothing (meta's review of cb4c48d, low 1)."""
_ITEM_LINKS = (
    "SELECT p.happening, p.address, p.part FROM happening_people p"
    " JOIN happenings h ON h.id = p.happening WHERE h.item = ?"
)
"""The links, as `_relink` takes them, of every happening of the item `?`."""
_ADDRESS_LINKS = (
    "SELECT p.happening, p.address, p.part FROM addresses a"
    " JOIN happening_people p ON p.address = a.id JOIN happenings h ON h.id = p.happening"
    " WHERE a.kind = ? AND a.address = ? COLLATE NOCASE"
)
"""The links, as `_relink` takes them, on every span of the address `?2` of kind `?1`."""
_FIELD = "field, position, string, value"
_PERSON = "person, address, part"


def fold_doubled_items(change: Change, found: datetime) -> None:
    """Folds into one row the rows of one item held under both types of `ONE_ITEM_EACH`, which
    marks made before the two were one name space. The row kept is the first made that holds a
    happening, else the first made, so that the item's location and marks as take-in kept them
    stand. Rows of one type alone are left as they are, for `item_by_identity`.

    A row is folded into the kept one only where their starts are equal or either has none, since a
    mark's row is made with no start; and never where one row is the other's series, as with a
    series and its occurrence of one identity (meta's review of d0510a4, item 4).

    The kept row's links are then linked again at its people time, which a folded happening can
    make earlier; a person made so is recorded at `found` (meta's review of R-73 round 4, A)."""
    types = json.dumps(sorted(ONE_ITEM_EACH))
    doubled = change(
        f"SELECT kind, identity FROM items WHERE {SAME_IDENTITY}"
        " GROUP BY kind, identity HAVING count(DISTINCT identity_type) > 1",
        (types,),
    )
    for kind, identity in doubled:
        rows = change(
            f"SELECT i.id, i.series, i.occurrence_start FROM items i"
            f" WHERE i.kind = ? AND i.{SAME_IDENTITY} AND i.identity = ?"
            " ORDER BY NOT EXISTS (SELECT 1 FROM happenings h WHERE h.item = i.id), i.id",
            (kind, types, identity),
        )
        (kept, kept_series, kept_start), *others = rows
        for other, series, start in others:
            if None not in (kept_start, start) and kept_start != start:
                continue
            if series == kept or kept_series == other:
                continue
            _fold(change, int(str(kept)), int(str(other)))
            _relink(change, _ITEM_LINKS, (kept,), found)


def _fold(change: Change, kept: int, other: int) -> None:
    """Moves to the kept row what names the other row, drops what the kept row already holds, keeps
    on it what only the other held, and deletes the other (meta's review of d0510a4, items 4, 5).
    A happening is held already where one of the same kind, time, work, source, found time, fields
    and people is (meta's reviews of cb4c48d, low 1, and of cb8e38f, low 2).

    A known limit: two `arrived`, `sent` or `created` happenings at one time whose fields differ
    both stay, so his history would show the item arriving twice. Meta found no way to reach this
    today (meta's review of cb8e38f, low 3)."""
    change(
        "UPDATE items SET"
        " unverified = max(items.unverified, o.unverified),"
        " marked = max(items.marked, o.marked),"
        " flood = max(items.flood, o.flood),"
        " location = ifnull(items.location, o.location),"
        " person = ifnull(items.person, o.person),"
        " series = ifnull(items.series, o.series),"
        " occurrence_start = CASE WHEN items.series IS NULL"
        " THEN o.occurrence_start ELSE items.occurrence_start END"
        " FROM (SELECT * FROM items WHERE id = ?) o WHERE items.id = ?",
        (other, kept),
    )
    twice = (
        "SELECT o.id FROM happenings o JOIN happenings k"
        " ON k.item = ? AND k.happened = o.happened AND k.time = o.time AND k.work IS o.work"
        " AND k.source = o.source AND k.time_found = o.time_found"
        f" WHERE o.item = ? AND {_SAME_ROWS.format(table='happening_fields', columns=_FIELD)}"
        f" AND {_SAME_ROWS.format(table='happening_people', columns=_PERSON)}"
    )
    # Found before any is deleted, since deleting a happening's fields changes what matches.
    held = [int(str(number)) for (number,) in change(twice, (kept, other))]
    for table in ("happening_fields", "happening_people"):
        for number in held:
            change(f"DELETE FROM {table} WHERE happening = ?", (number,))
    for number in held:
        change("DELETE FROM happenings WHERE id = ?", (number,))
    change("UPDATE happenings SET item = ? WHERE item = ?", (kept, other))
    change("UPDATE items SET series = ? WHERE series = ?", (kept, other))
    # A run's mark on both rows keeps the kept row's copy, so it takes the other's alert first,
    # the earlier where both went, so that he is not alerted again (meta's review of cb4c48d,
    # low 1).
    change(
        "UPDATE left_for_him SET alerted = coalesce("
        "min(left_for_him.alerted, o.alerted), left_for_him.alerted, o.alerted)"
        " FROM left_for_him o WHERE left_for_him.item = ? AND o.item = ?"
        " AND left_for_him.run_id <> '' AND o.run_id = left_for_him.run_id",
        (kept, other),
    )
    for table, column in _HELD_ONCE:
        change(f"UPDATE OR IGNORE {table} SET {column} = ? WHERE {column} = ?", (kept, other))
        change(f"DELETE FROM {table} WHERE {column} = ?", (other,))
    change("DELETE FROM items WHERE id = ?", (other,))


def record_happening(store: Store, happening: Happening) -> int | None:
    """Runs the chain's steps in one transaction and returns the new happening's ID, or None where
    it was already recorded."""
    if _LOCATION in happening.fields:
        raise ValueError("the item's location is passed as `location`, not as a field")
    if happening.marked and not happening.unverified:
        raise ValueError("only an unverified item is marked (arrivals R-120)")
    timed = happening.time is not None
    time = _text(happening.time or happening.found)
    with store.transaction() as change:
        happening = _naming_send(change, happening)
        item = _item(change, happening)
        # Marked before either early return, so that an unverified write of a happening already
        # recorded, or one older than the item's removal, still marks the item; the mark is never
        # cleared (lane-d's ruling of 2026-12-22, point 2). A name kept by an earlier verified write
        # stays kept.
        unverified = _mark(change, item, happening)
        removal = _latest_removal(change, item)
        back = removal is not None and happening.happened is not Happened.REMOVED
        if removal is not None and back:
            if _moved_away(change, item, happening):
                # A removal from the folder the item has left says nothing of the folder it is now
                # in, whenever the move was found (meta's review of fix round 3, N1), so the move is
                # written, and never before the removal, so that it is the item's latest happening.
                time = max(time, removal)
            elif _before(change, item, happening, removal):
                return None
        if not timed:
            time = max(time, _moved_into(change, item, happening.location) or time)
        changed = _changed(change, item, happening, time)
        recorded = None if back else _recorded(change, item, happening, changed, time)
        if recorded is not None:
            if _name_work(change, recorded, happening.work):
                _add_missing_fields(change, recorded, changed)
            return None
        number = _id(
            change(
                "INSERT INTO happenings (item, happened, time, time_found, source, work)"
                " VALUES (?, ?, ?, ?, ?, ?) RETURNING id",
                (
                    item,
                    happening.happened.value,
                    time,
                    int(not timed),
                    happening.source,
                    happening.work,
                ),
            )
        )
        at = (
            _people_time(change, item, number, time, happening.found)
            if happening.people
            else time
        )
        for person in happening.people:
            holder = _link_person(change, number, person, happening, at)
            if not unverified:
                _keep_name(change, holder, person, happening.source, time)
        _write_fields(change, number, changed)
        _update_location(change, item, number, happening.location)
        if happening.kind == CONTACT and EMAIL_ADDRESSES in happening.fields:
            _hold_addresses(change, item, number, happening, time)
        return number


def _item(change: Change, happening: Happening) -> int:
    """Finds the item by its identity, and makes it where none exists (records R-66). An
    occurrence links to its series' item, which is made where none exists."""
    if (happening.series is None) != (happening.occurrence_start is None):
        raise ValueError("an occurrence has both its series and its start")
    series = None
    if happening.series is not None:
        series = _found_or_made(change, happening, happening.series)
    start = (
        None
        if happening.occurrence_start is None
        else _text(happening.occurrence_start)
    )
    return _found_or_made(change, happening, happening.identity, series, start)


def item_by_identity(change: Change, kind: str, identity_type: str, identity: str) -> list[Row]:
    """The row of the item an identity of a type in `ONE_ITEM_EACH` names, under either type, or
    none: the first made, where a store holds two from before identities of this type were matched
    alone. Every lookup of such an item goes through it, so a happening, a left item, a left mark
    and a marketing kind name one row."""
    return change(
        f"SELECT id FROM items WHERE kind = ? AND {SAME_IDENTITY} AND identity = ?"
        " ORDER BY id LIMIT 1",
        (kind, identity_types(identity_type), identity),
    )


def _found_or_made(
    change: Change,
    happening: Happening,
    identity: str,
    series: int | None = None,
    start: str | None = None,
) -> int:
    """The item's row, made where none exists. A row of `ONE_ITEM_EACH` found under the other type
    of the two, as a mark made before take-in leaves it, is held under the happening's type from
    then on, so that its type says what its identity is (meta's review of d0510a4, item 3)."""
    key = (happening.kind, happening.identity_type, identity)
    if happening.identity_type in ONE_ITEM_EACH:
        rows = item_by_identity(change, *key)
        if rows:
            change(
                "UPDATE OR IGNORE items SET identity_type = ? WHERE id = ?",
                (happening.identity_type, _id(rows)),
            )
    else:
        rows = change(
            "SELECT id FROM items WHERE kind = ? AND identity_type = ? AND identity = ?"
            " AND ifnull(occurrence_start, '') = ifnull(?, '')",
            (*key, start),
        )
    if not rows:
        rows = change(
            "INSERT INTO items (kind, identity_type, identity, series, occurrence_start)"
            " VALUES (?, ?, ?, ?, ?) RETURNING id",
            (*key, series, start),
        )
    return _id(rows)


def _changed(
    change: Change, item: int, happening: Happening, time: str
) -> dict[str, _Stored]:
    """The fields that differ from the item's details as its earlier happenings give them
    (records R-67)."""
    before = _details(change, item, time)
    given = {name: _stored(value) for name, value in happening.fields.items()}
    if happening.location is not None:
        given[_LOCATION] = _stored(happening.location)
    return {
        name: stored
        for name, stored in given.items()
        if stored != before.get(name, _EMPTIED)
    }


def _details(change: Change, item: int, time: str) -> dict[str, _Stored]:
    """The item's fields as they stood at `time`, from its happenings read in order."""
    rows = change(
        "SELECT h.id, f.field, s.value, f.value FROM happenings h"
        " JOIN happening_fields f ON f.happening = h.id"
        " LEFT JOIN strings s ON s.id = f.string"
        " WHERE h.item = ? AND h.time <= ? ORDER BY h.time, h.id, f.field, f.position",
        (item, time),
    )
    details: dict[str, _Stored] = {}
    latest: dict[str, str] = {}
    for number, name, string, value in rows:
        name, number = str(name), str(number)
        part = (
            None if string is None else str(string),
            None if value is None else str(value),
        )
        details[name] = (
            (*details[name], part) if latest.get(name) == number else (part,)
        )
        latest[name] = number
    return details


def _stored(given: Field) -> _Stored:
    if given is None or given == ():
        return _EMPTIED
    return tuple(
        _part(value) for value in (given if isinstance(given, tuple) else (given,))
    )


def _part(value: SmallValue) -> tuple[str | None, str | None]:
    match value:
        case str():
            return value, None
        case bool():
            return None, str(int(value))
        case int():
            return None, str(value)
        case datetime():
            return None, _text(value)


def _latest_removal(change: Change, item: int) -> str | None:
    """The time of the item's latest happening, where that is its removal."""
    rows = change(
        "SELECT happened, time FROM happenings WHERE item = ? ORDER BY time DESC, id DESC LIMIT 1",
        (item,),
    )
    if rows and rows[0][0] == Happened.REMOVED.value:
        return str(rows[0][1])
    return None


def _moved_away(change: Change, item: int, happening: Happening) -> bool:
    """Whether the happening moves the item to a folder other than the one the record holds it in."""
    if happening.happened is not Happened.MOVED or happening.location is None:
        return False
    rows = change(
        "SELECT s.value FROM items i LEFT JOIN strings s ON s.id = i.location WHERE i.id = ?",
        (item,),
    )
    return bool(rows) and rows[0][0] != happening.location


def _moved_into(change: Change, item: int, location: str | None) -> str | None:
    """The time of the item's latest happening, where that moved it into `location`. An undated
    read of the item there cannot come before it, though it was found earlier, as where the move
    was written at the removal it followed."""
    if location is None:
        return None
    rows = change(
        "SELECT h.happened, h.time, s.value FROM happenings h"
        " LEFT JOIN happening_fields f ON f.happening = h.id AND f.field = ?"
        " LEFT JOIN strings s ON s.id = f.string"
        " WHERE h.item = ? ORDER BY h.time DESC, h.id DESC LIMIT 1",
        (_LOCATION, item),
    )
    if rows and rows[0][0] == Happened.MOVED.value and rows[0][2] == location:
        return str(rows[0][1])
    return None


def _before(change: Change, item: int, happening: Happening, removal: str) -> bool:
    """Whether a read of an item whose latest happening is its removal says nothing of the item
    since: it was found, or its source dates it, at or before the removal, or it gives again the
    item's arrival, sending or creation, which happen once. A replayed or late read gives such a
    read, and writing it would invent the item's return."""
    if _text(happening.found) <= removal:
        return True
    if happening.time is not None and _text(happening.time) <= removal:
        return True
    return happening.happened in _ONCE and bool(
        change(
            "SELECT 1 FROM happenings WHERE item = ? AND happened = ? LIMIT 1",
            (item, happening.happened.value),
        )
    )


def _recorded(
    change: Change,
    item: int,
    happening: Happening,
    changed: Mapping[str, _Stored],
    time: str,
) -> int | None:
    """The happening already recorded that this one is, if any (records R-70). The caller asks
    only where the item is not recorded as removed, or the happening is a removal: a read of a
    removed item found after the removal, and not dated before it, is the item back in his account,
    and that is new.

    An item arrives, is sent or is created once. Anything else is the same happening where the
    source gives the same time. Where it gives none, it is the item's latest happening where it is
    of the same kind, no field differs and it names the item's people now or no one. An undated
    change that changes no field and names the item's people now or no one meets the latest
    happening of any kind, because every whole read and every series Graph resends gives the item
    again so."""
    if (
        happening.happened is Happened.CHANGED
        and happening.time is None
        and not changed
        and happening.work is None
    ):
        latest = change(
            "SELECT id FROM happenings WHERE item = ? ORDER BY time DESC, id DESC LIMIT 1",
            (item,),
        )
        if latest and _names_its_people(change, item, happening.people):
            return _id(latest)
    query = "SELECT id FROM happenings WHERE item = ? AND happened = ?"
    values: tuple[int | str, ...] = (item, happening.happened.value)
    untimed = happening.time is None and happening.happened not in _ONCE
    if untimed:
        if changed:
            return None
        query += " AND id = (SELECT id FROM happenings WHERE item = ? ORDER BY time DESC, id DESC LIMIT 1)"
        values += (item,)
    elif happening.time is not None and happening.happened not in _ONCE:
        query += " AND time = ?"
        values += (_text(happening.time),)
    rows = change(query, values)
    if not rows:
        return None
    number = _id(rows)
    if untimed and not _names_its_people(change, item, happening.people):
        return None
    return number


def _names_its_people(change: Change, item: int, people: tuple[PersonOnItem, ...]) -> bool:
    """Whether the people read are the item's people now, each in the same part: those its latest
    happening that names anyone names, since a move or a removal names no one. Addresses are
    compared, letter case set aside, not their holders: every address on an item has its holder at
    the item's people time (`people_time`), whoever holds it at the read's time or the link names,
    so a read recorded after the address passed on is not taken for a change (meta's review of
    623284d, item 3). A read that names no one, as one that cannot read them does, is not
    compared."""
    if not people:
        return True
    linked = change(
        "SELECT a.kind, a.address, p.part FROM happening_people p"
        " JOIN addresses a ON a.id = p.address WHERE p.happening = ("
        "SELECT h.id FROM happenings h WHERE h.item = ?"
        " AND EXISTS (SELECT 1 FROM happening_people q WHERE q.happening = h.id)"
        " ORDER BY h.time DESC, h.id DESC LIMIT 1)",
        (item,),
    )
    given = {
        (person.kind.value, person.address.casefold(), person.part.value)
        for person in people
    }
    return given == {
        (str(kind), str(address).casefold(), str(part)) for kind, address, part in linked
    }


INTERNET_MESSAGE_ID = "internet_message_id"
"""The field of a message's happening that holds its internet message ID, by which a send's copy in
Sent Items is joined to the sent copy `writes` recorded (records R-108)."""

SEND_WORK = (
    "SELECT work FROM sent_copies WHERE internet_message_id = ? LIMIT 2"
)
"""The sends whose recorded copy carries an internet message ID, two at most: an ID two sends'
copies carry names neither, since the copy cannot be told to be either's."""


def _naming_send(change: Change, happening: Happening) -> Happening:
    """The happening, naming the product's send where it is a message's sending, in Sent Items,
    whose internet message ID is that of the one sent copy `writes` recorded (records R-108). Read
    in the write's transaction, so that a copy recorded at the same time is seen by this write or
    names the entry itself (`name_send`). A copy that reached another folder, as where he was a
    recipient, arrived and names no work: only the send is the product's action."""
    imid = happening.fields.get(INTERNET_MESSAGE_ID)
    if happening.happened is not Happened.SENT or happening.work is not None:
        return happening
    if not isinstance(imid, str):
        return happening
    sends = change(SEND_WORK, (imid,))
    if len(sends) != 1:
        return happening
    return replace(happening, work=int(str(sends[0][0])))


def name_send(change: Change, internet_message_id: str) -> None:
    """Names the product's send on a sending of the message already recorded without work, where
    one sent copy carries its internet message ID (records R-108): the take-in may meet the copy in
    Sent Items before `writes` reads it back, and a later read meets it as a change, which is not
    the product's. Where a second copy carries the ID, the entry named for the first names neither,
    as it would had the copies been recorded first. Run in the transaction that records the copy."""
    sends = [int(str(row[0])) for row in change(SEND_WORK, (internet_message_id,))]
    sending = (
        " AND happened = ? AND id IN (SELECT f.happening FROM happening_fields f"
        " JOIN strings s ON s.id = f.string WHERE f.field = ? AND s.value = ?)"
    )
    of_the_message = (Happened.SENT.value, INTERNET_MESSAGE_ID, internet_message_id)
    if len(sends) == 1:
        change(
            f"UPDATE happenings SET work = ? WHERE work IS NULL{sending}",
            (sends[0], *of_the_message),
        )
    else:
        change(
            f"UPDATE happenings SET work = NULL WHERE work IN (?, ?){sending}",
            (*sends, *of_the_message),
        )


def _name_work(change: Change, number: int, work: int | None) -> bool:
    """Names the product's work on a happening recorded without it (records R-108), and says
    whether it did."""
    if work is None:
        return False
    return bool(
        change(
            "UPDATE happenings SET work = ? WHERE id = ? AND work IS NULL RETURNING id",
            (work, number),
        )
    )


def _add_missing_fields(
    change: Change, number: int, changed: Mapping[str, _Stored]
) -> None:
    """Adds to a happening first recorded from another source the fields the product's own record
    of it carries and that one lacks, such as the thread an event was booked from (new_mail step
    8). A field the happening already holds is left as recorded."""
    held = {
        str(row[0])
        for row in change(
            "SELECT DISTINCT field FROM happening_fields WHERE happening = ?", (number,)
        )
    }
    _write_fields(
        change,
        number,
        {name: stored for name, stored in changed.items() if name not in held},
    )


def _mark(change: Change, item: int, happening: Happening) -> bool:
    """Marks an unverified sender's item, shows it marked where the happening says so and marks a
    flood's item, never clearing any, and says whether the item is unverified (arrivals R-120,
    R-121; unasked-work R-199)."""
    marked = happening.unverified if happening.marked is None else happening.marked
    change(
        "UPDATE items SET unverified = max(unverified, ?), marked = max(marked, ?),"
        " flood = max(flood, ?) WHERE id = ?",
        (int(happening.unverified), int(marked), int(happening.flood), item),
    )
    return bool(change("SELECT unverified FROM items WHERE id = ?", (item,))[0][0])


def _people_time(change: Change, item: int, number: int, time: str, found: datetime) -> str:
    """The time the happening `number`'s people are linked at: the item's people time, or the
    happening's own where it names the first people of the item, or comes before the happening that
    did. In that case the item's other links are linked again at the new time (`_relink`), and a
    person made for one is recorded at `found`."""
    rows = change(f"SELECT {people_time('?')}", (item,))
    held = rows[0][0]
    if held is None:
        return time
    if time >= str(held):
        return str(held)
    _relink(
        change,
        "SELECT p.happening, p.address, p.part FROM happening_people p"
        " JOIN happenings h ON h.id = p.happening WHERE h.item = ? AND h.id <> ?",
        (item, number),
        found,
        time,
    )
    return time


def _relink(
    change: Change,
    links: str,
    values: tuple[Value, ...],
    found: datetime,
    time: str | None = None,
) -> None:
    """Links each of the links the query gives, as (happening, address row, part), to the address's
    holder at `time`, or at its item's people time where `time` is None (`address_holder`), so that
    a link stays where linking now would put it. A person made for a link is recorded at `found`,
    when the change that relinks it was found (records R-109; meta's review of R-73 round 4, D).

    Each link's holder is worked out once, into a temporary table that the three statements moving
    the links a span covers then read, whatever their number, so that a change to an address held on
    tens of thousands of links does not hold the transaction that arriving mail waits on for a call
    per link (meta's reviews of R-73 round 5, item 2, and round 6, low 2). The table is kept in
    memory, since a temporary file is not encrypted (`open_store`). Only a link no span covers is
    taken one at a time, earliest first, since each may need a person made for its gap, and the
    person made for the earliest covers the later links of the same gap. Making one changes no
    other link's holder: a gap begins where a span ends, and a span the time comes before would
    cover it as the address's first."""
    change("DROP TABLE IF EXISTS temp.relinked")
    change(
        "CREATE TEMP TABLE relinked AS"
        f" SELECT r.happening, r.span, r.part, r.kind, r.address, r.at,"
        f" {holder_at('r.kind', 'r.address', 'r.at')} AS holder FROM ("
        f"SELECT l.happening, l.address AS span, l.part, a.kind, a.address,"
        f" coalesce(?, {people_time('h.item')}) AS at FROM ({links}) l"
        " JOIN addresses a ON a.id = l.address JOIN happenings h ON h.id = l.happening) r",
        (time, *values),
    )
    change("PRAGMA defer_foreign_keys = ON")
    # A link whose happening already names the holder in the same part keeps that one alone.
    change(
        "UPDATE OR IGNORE happening_people SET address = r.holder, person = ho.person"
        " FROM temp.relinked r JOIN addresses ho ON ho.id = r.holder"
        " WHERE happening_people.happening = r.happening AND happening_people.address = r.span"
        " AND happening_people.part = r.part AND r.holder <> r.span"
    )
    # What is left on a moved span is a link the update ignored; a link it moved is on the holder.
    change(
        "DELETE FROM happening_people WHERE (happening, address, part) IN"
        " (SELECT happening, span, part FROM temp.relinked"
        " WHERE holder IS NOT NULL AND holder <> span)"
    )
    gaps = change(
        "SELECT happening, span, part, kind, address, at FROM temp.relinked"
        " WHERE holder IS NULL ORDER BY at, happening"
    )
    change("DROP TABLE temp.relinked")
    for happening, span, part, kind, address, at in gaps:
        row, holder = address_holder(
            change,
            PersonOnItem(str(address), AddressKind(str(kind)), Part(str(part))),
            str(at),
            found,
        )
        change(
            "UPDATE OR IGNORE happening_people SET person = ?, address = ?"
            " WHERE happening = ? AND address = ? AND part = ?",
            (holder, row, happening, span, part),
        )
        # A guard only, which no test reaches: the update is ignored only where the happening
        # already names the gap's person in the same part, which takes two links of one address
        # in one part on two spans, and linking makes one link per address and part.
        change(
            "DELETE FROM happening_people WHERE happening = ? AND address = ? AND part = ?",
            (happening, span, part),
        )


def _link_person(
    change: Change, number: int, person: PersonOnItem, happening: Happening, time: str
) -> int:
    """Links to the happening the person who held the address at the item's people time
    (`people_time`, `address_holder`), and returns the person's ID."""
    address, holder = address_holder(change, person, time, happening.found)
    change(
        "INSERT INTO happening_people (happening, person, address, part) VALUES (?, ?, ?, ?)"
        " ON CONFLICT DO NOTHING",
        (number, holder, address, person.part.value),
    )
    return holder


def address_holder(
    change: Change, person: PersonOnItem, time: str, found: datetime
) -> tuple[int, int]:
    """The address row that held the address at `time` and its person (`holder_at`), making a person
    and the address where no one did. Making one is entered in the product's work, at `found`, as
    needing no approval (records R-109). A person made so holds the address only for the gap no span
    covers: from the end of the span before the time, and up to the start of the span after it, so
    that old mail recorded late from an address that has passed on stays with whoever held it then
    (meta's review of f201fa2, item 2)."""
    held = _held(change, person, time)
    if held is not None:
        return held
    holder = _id(change("INSERT INTO people DEFAULT VALUES RETURNING id"))
    bounds = change(
        "SELECT (SELECT max(until) FROM addresses WHERE kind = ?1"
        " AND address = ?2 COLLATE NOCASE AND until <= ?3),"
        " (SELECT min(since) FROM addresses WHERE kind = ?1"
        " AND address = ?2 COLLATE NOCASE AND since > ?3)",
        (person.kind.value, person.address, time),
    )[0]
    rows = change(
        "INSERT INTO addresses (person, kind, address, since, until) VALUES (?, ?, ?, ?, ?)"
        " RETURNING id",
        (holder, person.kind.value, person.address, bounds[0] or time, bounds[1]),
    )
    change(
        "INSERT INTO work (time, action, approved_by, outcome, finished)"
        " VALUES (?1, 'person recorded', ?2, 'done', ?1)",
        (_text(found), NONE_NEEDED),
    )
    return _id(rows), holder


def _hold_addresses(
    change: Change, item: int, number: int, happening: Happening, time: str
) -> None:
    """Gives the contact's person each email address the contact lists, and ends each it held that
    the contact no longer lists, so that a lookup for the contact finds each address for the time it
    held it (lookups R-73). A happening recorded late, behind a later one, changes nothing. Mail
    linked to a span after the end given it is linked again (`_relink`), as linking would link it
    now (meta's review of 623284d, item 5), and so is every other link of each address whose span
    ends or starts, since any of them can change holder (meta's review of R-73 round 4, A).

    Where the address's holder at the time found (`holder_at`) is a person made only from mail, the
    address moves to the contact's person with its spans' happenings, because that mail named the
    address before the card did, and the card says whose it is. Where it is the person of another
    card, removed or not, the address stays with that person, and the contact's person gets a span
    of its own from the time found, beside it. Which of the two spans holds the address at any time,
    for linking and every read, is then `holder_at`'s one holder: the earliest span whose card
    stands then (lookups R-73; meta's ruling on fault 1 of the review of 8ab7451, and its rulings in
    the reviews of 1f49c7a and 623284d)."""
    latest = change(
        "SELECT id FROM happenings WHERE item = ? ORDER BY time DESC, id DESC LIMIT 1",
        (item,),
    )
    if _id(latest) != number:
        return
    listed = _listed(happening.fields[EMAIL_ADDRESSES])
    holder = _contact_person(change, item, listed, happening, time)
    if holder is None:
        return
    kind = AddressKind.EMAIL.value
    held = {
        str(address).casefold(): int(str(row))
        for row, address in change(
            "SELECT id, address FROM addresses WHERE person = ? AND kind = ? AND until IS NULL",
            (holder, kind),
        )
    }
    touched: list[str] = []
    for key, row in held.items():
        if key not in listed:
            change(
                "UPDATE addresses SET until = max(since, ?) WHERE id = ?", (time, row)
            )
            touched.append(key)
    for key, address in listed.items():
        if key in held:
            continue
        touched.append(key)
        now = _held(change, PersonOnItem(address, AddressKind.EMAIL, Part.SENDER), time)
        if now is not None and not _a_cards_person(change, now[1], item):
            _move_address(change, now[0], now[1], holder, time)
        else:
            change(
                "INSERT INTO addresses (person, kind, address, since) VALUES (?, ?, ?, ?)",
                (holder, kind, address, time),
            )
    # Any span's end or start can change who holds any link of the address, not only the links of
    # the span changed, so every link of each address changed is linked as linking now would link
    # it (meta's reviews of 623284d, item 5, and of R-73 round 4, A).
    for key in touched:
        _relink(change, _ADDRESS_LINKS, (kind, key), happening.found)


def _listed(given: Field) -> dict[str, str]:
    """The addresses a contact lists, by their letter-case-free form, each as first given."""
    values = given if isinstance(given, tuple) else () if given is None else (given,)
    listed: dict[str, str] = {}
    for value in values:
        if isinstance(value, str) and value.strip():
            listed.setdefault(value.strip().casefold(), value.strip())
    return listed


def _contact_person(
    change: Change, item: int, listed: Mapping[str, str], happening: Happening, time: str
) -> int | None:
    """The contact's person: the one it was given before; else the first person made only from
    mail who holds one of its addresses at `time`; else a new person, made only where the contact
    lists an address. Making one is entered as `_link_person` enters it."""
    rows = change("SELECT person FROM items WHERE id = ?", (item,))
    if rows[0][0] is not None:
        return int(str(rows[0][0]))
    holder = None
    for address in listed.values():
        now = _held(change, PersonOnItem(address, AddressKind.EMAIL, Part.SENDER), time)
        if now is not None and not _a_cards_person(change, now[1], item):
            holder = now[1]
            break
    if holder is None:
        if not listed:
            return None
        holder = _id(change("INSERT INTO people DEFAULT VALUES RETURNING id"))
        change(
            "INSERT INTO work (time, action, approved_by, outcome, finished)"
            " VALUES (?1, 'person recorded', ?2, 'done', ?1)",
            (_text(happening.found), NONE_NEEDED),
        )
    change("UPDATE items SET person = ? WHERE id = ?", (holder, item))
    return holder


def _a_cards_person(change: Change, person: int, item: int) -> bool:
    """Whether a contact other than `item` has the person as its own, removed or not. A removed
    card's person is not made only from mail, so another card takes neither it nor its history
    (meta's ruling on fault 1 of the review of 8ab7451)."""
    return bool(
        change(
            "SELECT 1 FROM items WHERE person = ? AND id <> ? LIMIT 1", (person, item)
        )
    )


def _move_address(change: Change, row: int, was: int, holder: int, time: str) -> None:
    """Gives every span of the address that `was` held to `holder`, with the happenings and left
    items that name them, and then the name and tags (`_move_details`). The span `row`, which holds
    the address at the time the card lists it, is left open. The rows that name a span name its
    person too, so the check of those pairs waits for the end of the transaction."""
    address = change("SELECT kind, address FROM addresses WHERE id = ?", (row,))[0]
    rows = tuple(
        int(str(each))
        for (each,) in change(
            "SELECT id FROM addresses WHERE person = ? AND kind = ? AND address = ? COLLATE NOCASE",
            (was, address[0], address[1]),
        )
    )
    change("PRAGMA defer_foreign_keys = ON")
    for span in rows:
        change("UPDATE addresses SET person = ? WHERE id = ?", (holder, span))
        change(
            "UPDATE happening_people SET person = ? WHERE address = ?", (holder, span)
        )
        change(
            "UPDATE left_for_him SET sender = ? WHERE sender_address = ?",
            (holder, span),
        )
    # The card lists the address from now on, so the span it took over stays open, whatever end a
    # gap person's span had (meta's review of R-73 round 5, item 1).
    change("UPDATE addresses SET until = NULL WHERE id = ?", (row,))
    _move_details(change, was, holder, time)


def _move_details(change: Change, was: int, holder: int, time: str) -> None:
    """Gives `holder` the name `was` holds now, where `holder` has none, and each tag `was` holds or
    had taken off by him that `holder` neither holds nor had taken off (tags step 4). A person made
    only from mail holds one address, so `was` is left with none, and the rows themselves move: a
    tag keeps the work entry that put it on, which then names `holder`, so that he can take it off
    as any other, and a tag he took off moves ended, so that tagging does not put it on again. Of a
    tag's rows, the one standing moves where there is one, so that a tag he took off and put back
    moves on (meta's review of 623284d, item 1). A
    name `holder` already has ends on `was`, so that no person no lookup reaches is found by name.
    A tag that stays is left as it is, since only his reversal ends a tag (meta's review of
    8ab7451, faults 2, 3 and 5, and of 1f49c7a, fault 1)."""
    for row, detail, value in change(
        "SELECT id, detail, value FROM person_details WHERE person = ?"
        " AND (detail = 'name' AND until IS NULL OR detail = 'tag')"
        " ORDER BY until IS NOT NULL, id",
        (was,),
    ):
        if detail == "name":
            if change(
                "SELECT 1 FROM person_details"
                " WHERE person = ? AND detail = 'name' AND until IS NULL",
                (holder,),
            ):
                change(
                    "UPDATE person_details SET until = max(since, ?) WHERE id = ?",
                    (time, row),
                )
            else:
                change("UPDATE person_details SET person = ? WHERE id = ?", (holder, row))
        elif not change(
            "SELECT 1 FROM person_details WHERE person = ? AND detail = 'tag' AND value = ?",
            (holder, value),
        ):
            change("UPDATE person_details SET person = ? WHERE id = ?", (holder, row))
            move_person_tag(change, int(str(row)), holder)


def _held(change: Change, person: PersonOnItem, time: str) -> tuple[int, int] | None:
    """The address row that holds the address at `time`, and its person (`holder_at`)."""
    rows = change(
        f"SELECT id, person FROM addresses WHERE id = {holder_at('?1', '?2', '?3')}",
        (person.kind.value, person.address, time),
    )
    return (int(str(rows[0][0])), int(str(rows[0][1]))) if rows else None


def _keep_name(
    change: Change, holder: int, person: PersonOnItem, source: str, time: str
) -> None:
    """Keeps the display name with its source (settings R-180), where the person has none now."""
    if person.name is None or not person.name.strip():
        return
    if change(
        "SELECT id FROM person_details WHERE person = ? AND detail = 'name' AND until IS NULL",
        (holder,),
    ):
        return
    change(
        "INSERT INTO person_details (person, detail, value, source, since)"
        " VALUES (?, 'name', ?, ?, ?)",
        (holder, _string(change, person.name), source, time),
    )


def _write_fields(change: Change, number: int, fields: Mapping[str, _Stored]) -> None:
    for name, stored in fields.items():
        for position, (string, value) in enumerate(stored):
            change(
                "INSERT INTO happening_fields (happening, field, position, string, value)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    number,
                    name,
                    position,
                    None if string is None else _string(change, string),
                    value,
                ),
            )


def _update_location(
    change: Change, item: int, number: int, location: str | None
) -> None:
    """Keeps where the item is now, which an older happening recorded late does not change."""
    latest = change(
        "SELECT id FROM happenings WHERE item = ? ORDER BY time DESC, id DESC LIMIT 1",
        (item,),
    )
    if location is not None and _id(latest) == number:
        change(
            "UPDATE items SET location = ? WHERE id = ?",
            (_string(change, location), item),
        )


def _string(change: Change, value: str) -> int:
    """The ID of the string, which is stored once (records CH-16)."""
    change(
        "INSERT INTO strings (value) VALUES (?) ON CONFLICT (value) DO NOTHING",
        (value,),
    )
    return _id(change("SELECT id FROM strings WHERE value = ?", (value,)))


def _id(rows: list[Row]) -> int:
    return int(str(rows[0][0]))


def _text(time: datetime) -> str:
    return time.astimezone(UTC).isoformat()
