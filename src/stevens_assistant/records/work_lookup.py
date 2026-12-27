"""Reads the record of the product's work for the dashboard's history (Stevens project,
`docs/areas/records/areas/lookups/design/lookups.md`, "A work lookup").

As in every lookup (lookups CH-15), the SQL text is this module's own and every value the caller
gives is bound as a parameter.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime

from stevens_assistant.records.lookups import Period, Refusal, Unreadable
from stevens_assistant.store import Change, Store, StoreError, Value

HISTORY_ROWS = ("tagging-a-person", "merging-contacts")
"""The settings appendix rows whose work the history shows (dashboard R-59). The actions on an
item after its report, R-59's third kind, enter with the reports (E8.4). A kind added later, such
as 0.2.0's (Q-174), adds its row here, and to `_PERSON_ROWS` below for a row whose entries name a
person, with no other code."""

APPENDIX_ROWS = frozenset(
    {
        "reading",
        "writing-a-draft",
        "sending-a-message",
        "setting-automatic-replies-or-forwarding",
        "marking-flagging-or-categorising-a-message",
        "changing-how-his-mail-is-sorted-as-it-arrives",
        "deleting-a-folder-a-category-an-attachment-a-calendar-a-contact-or-a-contact-folder",
        "adding-a-contact-to-his-outlook-contacts-or-editing-a-contacts-card",
        "answering-an-invitation",
        "categorising-an-event-by-a-part",
        "changing-a-message",
        "creating-moving-or-changing-an-event-that-sends-no-message",
        "creating-or-renaming-a-calendar-or-a-contact-folder",
        "creating-a-task",
        "creating-or-changing-a-meeting-or-forwarding-an-event",
        "deleting-a-message-for-good",
        "deleting-an-event",
        "importing-items",
        "moving-a-message-or-folder",
        "moving-marketing-out-of-the-inbox",
        "marking-new-mail-by-need",
        "preparing-suggestions-unasked",
        "moving-to-deleted-items-or-junk",
        "offering-a-contact",
        "recording-a-person",
        "report-of-a-settings-work",
        "sharing-his-calendar-or-changing-who-has-access-to-it",
        "synopsis",
        *HISTORY_ROWS,
    }
)
"""The settings appendix rows a lookup may name: those of the first defaults and the history's. The
list is kept here because `records` may not import `settings`, which is above it (CH-153), and a
test holds the two equal."""

MOST_ENTRIES = 200
"""The most entries one lookup may ask for."""

_LOWEST_NUMBER, _HIGHEST_NUMBER = -(2**63), 2**63 - 1
"""The bounds of the entry numbers the store can bind: a signed 64-bit integer."""

_PERSON_ROWS = ("tagging-a-person",)
"""The rows whose entries name a person by ID. Every other row's entries name an item by its
identity, which for some kinds could be read as a number too, so the row tells them apart."""

_UNASKED = "automatic"
_APPROVED = "ask first, approved by you"
_ASKED = "ask first"
"""What work he was asked about is named where it was not done: the approval it names did not
carry it out, so the history does not say he approved it."""
_NOT_DONE = "not done"
"""The level of an entry not done under a setting or a part. The entry holds which of them decided
it and not their level, and the history must not say the product acted unasked."""
_NOT_KNOWN = "not known"
"""The name of a form of approval no write call of `records` builds. One such entry is shown with
it rather than hiding the rest of the history."""

_LEVEL_NAMES = {
    r"none needed": _UNASKED,
    r"setting \S+ version \d+ own level": _UNASKED,
    r"setting \S+ version \d+ part \S+": _UNASKED,
    r"approval \d+": _APPROVED,
    r"deletion warning \d+": _APPROVED,
}
"""Each form `work.approved_by` takes, as the functions of `records` build it, and the one name the
history gives it (dashboard R-232, settings R-99). A setting or a part approves work only where its
level is done without asking, since work he is asked about names his approval. Work not done
is named apart, in `_entries`."""


@dataclass(frozen=True)
class WorkLookup:
    rows: tuple[str, ...]
    """The settings appendix rows whose work is asked for, at least one."""
    before: int | None = None
    """Only entries with a lower number, or every entry where None, from the newest."""
    limit: int = 50
    period: Period | None = None
    """A span of the entries' own times, from `since` up to but not including `until`."""


@dataclass(frozen=True)
class EntryItem:
    """An item a work entry names, as the records hold it: enough to open it on his account."""

    kind: str
    identity_type: str
    identity: str
    unverified: bool = False
    """Whether the records show it marked unverified (arrivals R-120), on any item holding its
    identity: `items.marked`, so a colleague's item, unverified but unmarked, shows no mark. The
    field keeps its name, which the dashboard's history reads."""


@dataclass(frozen=True)
class HistoryEntry:
    number: int
    time: datetime
    row: str
    action: str
    level: str
    """What let it run: its level's name, or that he approved it."""
    subject: str
    """The person's current name, or else an address of theirs; an item's kind, since the record
    holds none of its content (records CH-14); or empty where the entry names neither."""
    outcome: str | None
    """None until the work finishes."""
    reversed_by: int | None
    """The number of the later entry that reversed this one."""
    reversible: bool
    """Whether it can be reversed now: only a tag that was put on and still stands can be."""
    item: EntryItem | None = None
    """The item the entry names, where the records hold one by the entry's subject; None for an
    entry that names a person, names nothing, or names an item the records do not hold. The
    dashboard offers to open an entry's item only where this is set."""


def look_up_work(
    store: Store, lookup: WorkLookup
) -> tuple[HistoryEntry, ...] | Refusal | Unreadable:
    """The entries of the rows asked, newest first by number: at most `limit` of them and, where
    `before` is given, only those below it. A lookup that fails the check is returned as a
    `Refusal`, and a store that cannot be read as `Unreadable`, not raised, so that the dashboard
    can say why."""
    refusal = _check(lookup)
    if refusal is not None:
        return refusal
    rows = tuple(dict.fromkeys(lookup.rows))
    marks = ", ".join("?" * len(rows))
    condition = f"row IN ({marks})"
    values: list[Value] = [*rows]
    if lookup.before is not None:
        condition += " AND number < ?"
        values.append(lookup.before)
    if lookup.period is not None:
        for test, bound in ((">=", lookup.period.since), ("<", lookup.period.until)):
            if bound is not None:
                condition += f" AND time {test} ?"
                values.append(bound.astimezone(UTC).isoformat())
    try:
        with store.transaction() as read:
            return _entries(read, condition, (*values, lookup.limit))
    except StoreError as error:
        return Unreadable(f"the records could not be read: {error}")


def _check(lookup: WorkLookup) -> Refusal | None:
    """The first thing in the lookup that cannot be run, if any."""
    if not lookup.rows:
        return Refusal("rows", "the lookup asks for no row; it must name at least one")
    for row in lookup.rows:
        if row not in APPENDIX_ROWS:
            return Refusal(row, f"the settings appendix has no row named {row!r}")
    # The type is compared exactly, so that a `bool` is refused too.
    given: list[tuple[str, object]] = [("limit", lookup.limit)]
    if lookup.before is not None:
        given.append(("before", lookup.before))
    for name, value in given:
        if type(value) is not int:
            return Refusal(
                name, f"the lookup's {name} must be a whole number, not {value!r}"
            )
    if not 1 <= lookup.limit <= MOST_ENTRIES:
        return Refusal(
            "limit",
            f"the lookup asks for {lookup.limit} entries; it may ask for 1 to {MOST_ENTRIES}",
        )
    if lookup.before is not None and not (
        _LOWEST_NUMBER <= lookup.before <= _HIGHEST_NUMBER
    ):
        return Refusal(
            "before", f"the entry number {lookup.before} is one no work entry can have"
        )
    if lookup.period is None:
        return None
    if lookup.period.on is not None:
        return Refusal(
            lookup.period.on,
            "a work lookup's period is set on the entry's own time, on no field",
        )
    for bound in (lookup.period.since, lookup.period.until):
        if bound is None:
            continue
        try:
            bound.astimezone(UTC)
        except OverflowError:
            return Refusal(
                "period",
                f"the period's bound {bound.isoformat()} lies outside the times the records hold",
            )
    return None


def _entries(
    read: Change, condition: str, values: tuple[Value, ...]
) -> tuple[HistoryEntry, ...]:
    entries: list[HistoryEntry] = []
    for number, time, row, action, approved_by, subject, outcome, reversed_by in read(
        "SELECT number, time, row, action, approved_by, subject, outcome, reversed_by FROM work"
        f" WHERE {condition} ORDER BY number DESC LIMIT ?",
        values,
    ):
        level = _level(str(approved_by))
        item = (
            None
            if subject is None or str(row) in _PERSON_ROWS
            else _item(read, str(subject))
        )
        if outcome == "not done":
            if level == _APPROVED:
                level = _ASKED
            elif str(approved_by).startswith("setting ") and level == _UNASKED:
                level = _NOT_DONE
        entries.append(
            HistoryEntry(
                number=int(str(number)),
                time=datetime.fromisoformat(str(time)),
                row=str(row),
                action=str(action),
                level=level,
                subject=_subject(read, str(row), subject, item),
                outcome=None if outcome is None else str(outcome),
                reversed_by=None if reversed_by is None else int(str(reversed_by)),
                reversible=action == "person tagged"
                and outcome == "done"
                and reversed_by is None,
                item=item,
            )
        )
    return tuple(entries)


def _level(approved_by: str) -> str:
    for form, name in _LEVEL_NAMES.items():
        if re.fullmatch(form, approved_by):
            return name
    return _NOT_KNOWN


def _item(read: Change, subject: str) -> EntryItem | None:
    """The item the records hold by this identity, the first written where occurrences share it,
    marked unverified where any item holding the identity is."""
    held = read(
        "SELECT kind, identity_type, identity,"
        " (SELECT MAX(marked) FROM items WHERE identity = ?1)"
        " FROM items WHERE identity = ?1 ORDER BY id LIMIT 1",
        (subject,),
    )
    if not held:
        return None
    kind, identity_type, identity, unverified = held[0]
    return EntryItem(str(kind), str(identity_type), str(identity), unverified == 1)


def _subject(read: Change, row: str, subject: Value, item: EntryItem | None) -> str:
    """The display text for what an entry names, as the records hold it now."""
    if subject is None:
        return ""
    if row not in _PERSON_ROWS:
        return "item" if item is None else item.kind
    shown = read(
        "SELECT s.value FROM person_details d JOIN strings s ON s.id = d.value"
        " WHERE d.person = ? AND d.detail = 'name' AND d.until IS NULL"
        " ORDER BY d.since DESC, d.id DESC LIMIT 1",
        (subject,),
    ) or read(
        "SELECT address FROM addresses WHERE person = ? AND until IS NULL"
        " ORDER BY since, id LIMIT 1",
        (subject,),
    )
    return str(shown[0][0]) if shown else "person"
