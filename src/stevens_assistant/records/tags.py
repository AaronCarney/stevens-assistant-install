"""Puts on a person each kind of tag he has asked for, and takes a tag off again from the history,
in the records alone (Stevens project, `docs/design/chains/tag-people.md` and
`docs/design/chains/reverse-from-history.md`, extension 2a)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from stevens_assistant.records.holders import HOLDER
from stevens_assistant.store import Change, Store, Value

type Judgement = Literal["applies", "does not apply"]

type Level = Literal["done", "asks", "not done"]

TAG_ROW = "tagging-a-person"
"""The settings appendix row the work entries for a tag carry in `work.row`. The settings module
(E6.1, lane-a) will hold the row under this name."""

NONE_NEEDED = "none needed"
"""What a tag's work entry says approved it (records R-109). It must equal `records.NONE_NEEDED`,
which is not imported because `records` will import this module."""

_TAGGED = "person tagged"
"""The action of a work entry that put a tag on."""


@dataclass(frozen=True)
class TagKind:
    """A kind of tag he has asked for, as `find_tag_kinds` gives it."""

    name: str
    setting: str
    """The ID of the setting that holds the kind."""
    version: int
    details: Mapping[str, tuple[str, ...]]
    """The details the kind tests, each with the values that count, such as `domain` with
    `("example.com",)`."""


@dataclass(frozen=True)
class Removed:
    """A tag was taken off."""

    entry: int
    """The number of the work entry for taking it off."""


@dataclass(frozen=True)
class NotRemoved:
    """Nothing was written."""

    reason: str
    """Why, as code built it."""


def judge_person_tag(store: Store, person_id: int, kind: TagKind) -> Judgement:
    """Tests the details the records hold now for the person against those the kind names (chain
    step 3). A detail the person lacks, whether or not anyone holds it, counts like one that
    differs."""
    if _rests_on_unverified(store, person_id):
        return "does not apply"
    matches = bool(kind.details) and all(
        _held(store, person_id, detail) & {_compared(detail, value) for value in values}
        for detail, values in kind.details.items()
    )
    return "applies" if matches else "does not apply"


_FROM_ADDRESSES = ("address", "domain")
"""The details that are read from the person's addresses, not from `person_details`. Letter case
is set aside for them, as it is wherever the records match an address."""


RESTS_ON_UNVERIFIED = (
    "SELECT min(i.unverified) FROM addresses held"
    " JOIN addresses a ON a.kind = held.kind AND a.address = held.address COLLATE NOCASE"
    " JOIN happening_people p ON p.address = a.id"
    " JOIN happenings h ON h.id = p.happening JOIN items i ON i.id = h.item"
    f" JOIN addresses o ON o.id = {HOLDER}"
    " WHERE held.person = ?1 AND o.person = ?1"
)
"""Whether every item on which the person `?1` is the holder of its address at the item's people
time is marked unverified (1), or not (0), or NULL where there is none. It starts at the person's
spans (`addresses_by_person`), reaches every span of each address (`addresses_by_address`) and
their links (`happening_people_by_address`), so that it scans no table (meta's review of the R-73
round 4, B)."""


HOLDS_A_CARD = (
    "SELECT 1 FROM items i WHERE i.kind = 'contact' AND i.person = ?1 AND NOT EXISTS ("
    " SELECT 1 FROM happenings h WHERE h.id = ("
    "  SELECT id FROM happenings WHERE item = i.id ORDER BY time DESC, id DESC LIMIT 1)"
    " AND h.happened = 'removed') LIMIT 1"
)
"""Whether a contact card whose own person is `?1` is still in his contacts: its latest happening
is not its removal, as `happenings._latest_removal` reads it."""


def _rests_on_unverified(store: Store, person_id: int) -> bool:
    """Whether the person holds no detail now, no contact card of his is theirs, and every item
    concerning them is from an unverified sender. No tag is put on such a person, so that nothing about them rests on that
    sender (arrivals R-121), though the address alone would pass a test of `address` or `domain`.
    A tag is not counted as a detail here, since it is what was put on the person and no source
    for who they are."""
    if store.rows(
        "SELECT 1 FROM person_details"
        " WHERE person = ? AND until IS NULL AND detail <> 'tag' LIMIT 1",
        (person_id,),
    ):
        return False
    # A contact card he holds for them is his own source for who they are, though taking it in
    # writes its name and firm as its fields and not as details (E9.2 J4's third run).
    if store.rows(HOLDS_A_CARD, (person_id,)):
        return False
    # An item concerns the person who holds its address at its people time, not the linked person,
    # which a card happening recorded late can leave stale (meta's review of 623284d, item 3). Only
    # links of an address the person ever held are read.
    rows = store.rows(RESTS_ON_UNVERIFIED, (person_id,))
    return rows[0][0] == 1


def _compared(detail: str, value: str) -> str:
    return value.casefold() if detail in _FROM_ADDRESSES else value


def _held(store: Store, person_id: int, detail: str) -> set[str]:
    """The values of the detail that the person holds now."""
    if detail not in _FROM_ADDRESSES:
        rows = store.rows(
            "SELECT s.value FROM person_details d JOIN strings s ON s.id = d.value"
            " WHERE d.person = ? AND d.detail = ? AND d.until IS NULL",
            (person_id, detail),
        )
        return {str(row[0]) for row in rows}
    rows = store.rows(
        "SELECT kind, address FROM addresses WHERE person = ? AND until IS NULL",
        (person_id,),
    )
    if detail == "address":
        return {str(address).casefold() for _, address in rows}
    return {
        str(address).rpartition("@")[2].casefold()
        for kind, address in rows
        if kind == "email"
    }


def store_person_tag(
    store: Store, person_id: int, kind: TagKind, *, time: datetime
) -> int | None:
    """Keeps the tag on the person and enters the work, in one transaction, and returns the work
    entry's number (chain step 4). A tag of the kind's name that the person already holds is left
    as it is, with nothing written: the number returned is that of the entry that put it on, or
    None where no tagging did."""
    at = _text(time)
    with store.transaction() as change:
        held = change(
            "SELECT d.id FROM person_details d JOIN strings s ON s.id = d.value"
            " WHERE d.person = ? AND d.detail = 'tag' AND s.value = ? AND d.until IS NULL",
            (person_id, kind.name),
        )
        if held:
            added = change("SELECT number FROM work WHERE key = ?", (_key(held[0][0]),))
            return int(str(added[0][0])) if added else None
        change(
            "INSERT INTO strings (value) VALUES (?) ON CONFLICT (value) DO NOTHING",
            (kind.name,),
        )
        detail = change(
            "INSERT INTO person_details (person, detail, value, source, since)"
            " SELECT ?, 'tag', id, ?, ? FROM strings WHERE value = ? RETURNING id",
            (
                person_id,
                f"setting {kind.setting} version {kind.version}",
                at,
                kind.name,
            ),
        )
        return _enter_work(change, _TAGGED, str(person_id), at, key=_key(detail[0][0]))


def _key(detail: Value) -> str:
    """The idempotency key of the entry that put a tag on: it names the tag's `person_details`
    row, which is how the entry is found from the tag and the tag from the entry."""
    return f"person tag {detail}"


def move_person_tag(change: Change, detail: int, person: int) -> None:
    """Names `person` on the work entry that put on the tag row `detail`, once the row has moved to
    that person with an address (records-store design, "A contact's addresses"), so that the entry
    and the reversal it allows name the person who holds the tag."""
    change("UPDATE work SET subject = ? WHERE key = ?", (str(person), _key(detail)))


def _enter_work(
    change: Change, action: str, subject: str, at: str, *, key: str | None = None
) -> int:
    """Writes the entry for work done in the records alone, which needs no approval."""
    rows = change(
        "INSERT INTO work (time, action, approved_by, row, key, outcome, finished, subject)"
        " VALUES (?1, ?2, ?3, ?4, ?5, 'done', ?1, ?6) RETURNING number",
        (at, action, NONE_NEEDED, TAG_ROW, key, subject),
    )
    return int(str(rows[0][0]))


def _text(time: datetime) -> str:
    return time.astimezone(UTC).isoformat()


def _reversed_by_him(store: Store, person_id: int, kind: TagKind) -> bool:
    """Whether the person holds an ended tag of the kind's name. Only `remove_person_tag`, which
    takes his reversal, ends a tag."""
    return bool(
        store.rows(
            "SELECT 1 FROM person_details d JOIN strings s ON s.id = d.value"
            " WHERE d.person = ? AND d.detail = 'tag' AND s.value = ? AND d.until IS NOT NULL",
            (person_id, kind.name),
        )
    )


def close_person_tagging() -> None:
    """Ends the run for the person (chain extension 1a). Nothing is written: no work was done, and
    nothing was asked for that was refused."""


def tag_people(
    store: Store,
    person_id: int,
    *,
    kinds: Sequence[TagKind],
    decide_level: Callable[[TagKind], Level],
    time: datetime,
) -> None:
    """Puts on the person each kind of tag he has asked for that applies to them (chain steps 1 to
    4 and extensions 1a and 2a). `kinds` is the list `find_tag_kinds` returns."""
    # `decide_level` is a stand-in until E6.1 lands.
    for kind in kinds:
        # A tag's work is done unasked or not at all, so "asks" is treated as "not done".
        if decide_level(kind) != "done":
            continue
        if judge_person_tag(store, person_id, kind) != "applies":
            continue
        # Step 4: a tag he reversed is not put on again.
        if not _reversed_by_him(store, person_id, kind):
            store_person_tag(store, person_id, kind, time=time)
    close_person_tagging()


_PEOPLE_CONCERNED = (
    "SELECT DISTINCT o.person FROM happening_people p"
    " JOIN happenings h ON h.id = p.happening"
    " JOIN addresses a ON a.id = p.address"
    f" JOIN addresses o ON o.id = {HOLDER}"
    " WHERE h.id = ? ORDER BY o.person"
)
"""The people the happening `?` concerns: the holder of each of its addresses at its item's people
time (lookups R-73), as `RESTS_ON_UNVERIFIED` reads it."""


def people_concerned(store: Store, happening: int) -> tuple[int, ...]:
    """Each person the happening concerns, once, or none where the records do not hold it."""
    return tuple(int(str(row[0])) for row in store.rows(_PEOPLE_CONCERNED, (happening,)))


def tag_happening_people(
    store: Store,
    happening: int,
    *,
    kinds: Sequence[TagKind],
    decide_level: Callable[[TagKind], Level],
    time: datetime,
) -> None:
    """Runs `tag_people` for each person the happening concerns (settings R-163, R-180)."""
    for person in people_concerned(store, happening):
        tag_people(store, person, kinds=kinds, decide_level=decide_level, time=time)


_EVERY_PERSON = "SELECT id FROM people ORDER BY id"


def every_person(store: Store) -> tuple[int, ...]:
    """Each person in the records, by ID."""
    return tuple(int(str(row[0])) for row in store.rows(_EVERY_PERSON))


def remove_person_tag(
    store: Store, entry_number: int, *, time: datetime
) -> Removed | NotRemoved:
    """Takes off the tag that work entry `entry_number` put on, in one transaction: ends the
    detail, enters the work and names the new entry on the original one (reversal chain extension
    2a). It changes the records alone."""
    at = _text(time)
    with store.transaction() as change:
        entries = change(
            "SELECT action, key, subject, reversed_by FROM work WHERE number = ?",
            (entry_number,),
        )
        if not entries:
            return NotRemoved(f"there is no work entry {entry_number}")
        [(action, key, subject, reversed_by)] = entries
        if action != _TAGGED:
            return NotRemoved(f"work entry {entry_number} did not put a tag on")
        if reversed_by is not None:
            return NotRemoved(
                f"work entry {entry_number} was already reversed by work entry {reversed_by}"
            )
        # The key names the tag's row, so it is found by its ID and not by scanning every detail.
        detail = int(str(key).removeprefix(_key("")))
        ended = change(
            "UPDATE person_details SET until = ?1"
            " WHERE id = ?2 AND until IS NULL AND since <= ?1 RETURNING id",
            (at, detail),
        )
        if not ended:
            if change(
                "SELECT 1 FROM person_details WHERE id = ? AND until IS NULL", (detail,)
            ):
                return NotRemoved(
                    f"the removal time {at} is before the tag work entry {entry_number} put on"
                    " started"
                )
            return NotRemoved(
                f"the tag work entry {entry_number} put on is no longer held on the person"
            )
        number = _enter_work(change, "tag removed", str(subject), at)
        change(
            "UPDATE work SET reversed_by = ? WHERE number = ?", (number, entry_number)
        )
        return Removed(number)
