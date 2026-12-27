"""The flood counts and the flood mark as the records keep them (Stevens project, arrivals design,
The flood count; unasked-work R-198, R-199; lane-d's ruling of 2026-12-22 on lane-f's note, point
3). `Records` calls these with its store; `RecordsFloodCounts` is in `records`."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Protocol

from stevens_assistant.records.happenings import item_by_identity
from stevens_assistant.store import Store

FLOOD_WINDOW = timedelta(minutes=60)
"""The sixty minutes the flood check reads. It must equal `arrivals.floods.WINDOW`, which is not
imported because `records` ranks below `arrivals` (CH-153); `tests/chains/test_new_mail.py`
compares the two."""

IMMUTABLE_ID = "immutable id"
"""Must equal `records.IMMUTABLE_ID`, which is not imported because `records` imports this module.
The Graph ID and the immutable ID are one name space (`happenings.ONE_ITEM_EACH`)."""


class NamedItem(Protocol):
    """An item named by its kind and identity, such as a `Happening` or a `LeftItem`."""

    @property
    def kind(self) -> str: ...

    @property
    def identity(self) -> str: ...


def add(
    store: Store, address: str, verified: bool, at: datetime, item: NamedItem | None = None
) -> None:
    """Counts one item, and deletes the counts older than the window before `at`. A count exactly
    that old stays, since `is_flood` reads from `at - WINDOW` on. Where `item` is given and is
    counted already, the count is not added again (unasked-work R-198): new_mail started again on
    it, as `take_up_left_items` does, would otherwise count it once for each start. Where its
    earlier count has been deleted as too old, it is counted again, which still keeps one count of
    it at most.

    A known limit: an item counted after a later one, out of received order, may find counts from
    its own window already deleted, and so is counted short. Its mark is not lost: a flood's item
    once marked stays marked (`is_flood_item`)."""
    with store.transaction() as change:
        change("DELETE FROM flood_counts WHERE time < ?", (_text(at - FLOOD_WINDOW),))
        # `DO NOTHING` with no target answers only a unique index, here `flood_counts_once_an_item`.
        change(
            "INSERT INTO flood_counts (address, verified, time, kind, identity)"
            " VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            (
                address,
                int(verified),
                _text(at),
                None if item is None else item.kind,
                None if item is None else item.identity,
            ),
        )


def since(store: Store, address: str, verified: bool, start: datetime) -> int:
    """How many items from `address`, of the same verified state, were counted from `start`."""
    [(number,)] = store.rows(
        "SELECT count(*) FROM flood_counts WHERE address = ? AND verified = ? AND time >= ?",
        (address, int(verified), _text(start)),
    )
    return int(str(number))


def is_flood_item(store: Store, item: NamedItem) -> bool:
    """Whether the records mark the item a flood's, under its Graph ID or its immutable ID; false
    for an item they do not hold."""
    with store.transaction() as change:
        rows = item_by_identity(change, item.kind, IMMUTABLE_ID, item.identity)
        if not rows:
            return False
        held = ", ".join("?" * len(rows))
        [(flood,)] = change(
            f"SELECT max(flood) FROM items WHERE id IN ({held})", tuple(row[0] for row in rows)
        )
    return flood == 1


def _text(time: datetime) -> str:
    return time.astimezone(UTC).isoformat()
