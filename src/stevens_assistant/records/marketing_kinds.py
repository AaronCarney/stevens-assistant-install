"""The kind `move_marketing_out_of_inbox` judged an item, kept on the item so that a setting part's
scope can name it (Stevens project, `docs/design/chains/move-marketing-out-of-inbox.md`, step 4;
settings spec R-163). The kind is held as text, because `records` ranks below the module that
defines its values."""

from __future__ import annotations

from datetime import UTC, datetime

from stevens_assistant.calls import ItemVersion
from stevens_assistant.records.happenings import (
    SAME_IDENTITY,
    identity_types,
    item_by_identity,
)
from stevens_assistant.store import Change, Store

_KIND = "message"


def _identity_type() -> str:
    """How `items` holds a message: `records.IMMUTABLE_ID`, since an `ItemVersion` gives its identity
    alone and the chain that keeps a marketing kind reads only mail (`docs/design/writes.md`). Read
    when called, because `records` imports this module before it defines the constant."""
    from stevens_assistant.records import IMMUTABLE_ID

    return IMMUTABLE_ID


def keep_marketing_kind(store: Store, item: ItemVersion, kind: str, time: datetime) -> None:
    """Keeps the item's kind with the time it was kept, in place of any kept before, and adds the
    item where the records hold none yet."""
    with store.transaction() as change:
        number = _item_number(change, item.item)
        change(
            "INSERT INTO marketing_kinds (item, kind, time) VALUES (?, ?, ?)"
            " ON CONFLICT (item) DO UPDATE SET kind = excluded.kind, time = excluded.time",
            (number, kind, time.astimezone(UTC).isoformat()),
        )


def _item_number(change: Change, identity: str) -> int:
    """The message's row in `items`, added where the records hold none yet, found under the Graph
    ID take-in holds it by as well (`happenings.item_by_identity`)."""
    key = (_KIND, _identity_type(), identity)
    rows = item_by_identity(change, *key)
    if not rows:
        rows = change(
            "INSERT INTO items (kind, identity_type, identity) VALUES (?, ?, ?) RETURNING id", key
        )
    return int(str(rows[0][0]))


def marketing_kind(store: Store, item: ItemVersion) -> str | None:
    """The kind kept for the item, or None where none was."""
    rows = store.rows(
        "SELECT m.kind FROM marketing_kinds m JOIN items i ON i.id = m.item"
        f" WHERE i.kind = ? AND i.{SAME_IDENTITY} AND i.identity = ?"
        " AND i.occurrence_start IS NULL",
        (_KIND, identity_types(_identity_type()), item.item),
    )
    return str(rows[0][0]) if rows else None
