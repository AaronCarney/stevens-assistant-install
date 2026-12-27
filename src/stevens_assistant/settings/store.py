"""The settings store: each setting, part and named value by ID and version, every version kept
(Stevens project, `docs/areas/settings/design/settings.md`, Data; settings R-164, R-166).

Each write is one transaction of the store engine, so a write that fails part way leaves the store
as it was and raises (the settings design's Q-129, settled by E6.1).

Each version of a setting or named value keeps the approval entry that confirmed it (`confirmed_by`,
None for a change no prompt confirmed), written in the same transaction as the version, so that a
step the gate runs again with the same answer finds the change already in force (`gate.md`, "Order
of steps", Step 2). The store is made fresh before version 0.1.0, so the column has no migration.

Each version also keeps whether it has been recorded (`recorded`, records R-102): written false in
the same transaction as the version, and set true by `mark_recorded` once the record commits, so that
a version whose record raised or was cut off by a stop is offered by `unrecorded` to be recorded
later. The records and this store commit apart, so no single transaction can hold both.

A version his answer to an update's prompt stored keeps that it did (`update_answer`), written in
the same transaction: such a version is stored by the route "gate confirmation", as an offer he
confirms is, but recorded by the route "update" (confirmation R-151), so a later record of it
must tell the two apart (`chains.store_setting_change.record_unrecorded`).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, time
from functools import cache
from pathlib import Path
from types import MappingProxyType
from typing import Any, Self, cast

from stevens_assistant.calls import Hidden
from stevens_assistant.store import Change, Store, StoreName, open_store
from stevens_assistant.settings.first_defaults import load_named_values, load_settings

# Re-exported, so that the core, which may not import the store engine, can tell him a store's
# refusal at its start in its own words.
from stevens_assistant.store import StoreRefused as StoreRefused
from stevens_assistant.settings.records import (
    Condition,
    ConditionKind,
    ConditionValue,
    Level,
    NamedValue,
    NamedValueType,
    Part,
    Reach,
    Route,
    Setting,
    Source,
    SourceKind,
    Start,
    StartKind,
    TimeWindow,
    fold_words,
)

SCHEMA_VERSION = 6
"""Raised from 1 when `confirmed_by`, `recorded`, `update_answer` and the table `run_started` came,
from 2 when `run_pending`, keyed by setting and version, replaced `run_started`, keyed by approval
entry, from 3 when `run_claimed` came (`claim`), from 4 when its `ended` came (`end_claim`), and
from 5 when the table `update_default` came, with no migration: before 0.1.0 a store made at an
older version is refused at open and deleted first (the records store's decision of 2026-12-22,
"How the schema changes before 0.1.0")."""

SCHEMA = (
    "CREATE TABLE setting (id TEXT NOT NULL, version INTEGER NOT NULL, route TEXT NOT NULL,"
    " stored_at TEXT NOT NULL, body TEXT NOT NULL, confirmed_by INTEGER,"
    " recorded INTEGER NOT NULL DEFAULT 0, update_answer INTEGER NOT NULL DEFAULT 0,"
    " PRIMARY KEY (id, version))",
    "CREATE TABLE part (setting_id TEXT NOT NULL, setting_version INTEGER NOT NULL,"
    " position INTEGER NOT NULL, body TEXT NOT NULL,"
    " PRIMARY KEY (setting_id, setting_version, position))",
    "CREATE TABLE named_value (id TEXT NOT NULL, version INTEGER NOT NULL, route TEXT NOT NULL,"
    " stored_at TEXT NOT NULL, body TEXT NOT NULL, confirmed_by INTEGER,"
    " recorded INTEGER NOT NULL DEFAULT 0, update_answer INTEGER NOT NULL DEFAULT 0,"
    " PRIMARY KEY (id, version))",
    "CREATE TABLE asked (kind TEXT NOT NULL, digest TEXT NOT NULL, setting_id TEXT NOT NULL,"
    " asked_at TEXT NOT NULL, PRIMARY KEY (kind, digest))",
    "CREATE TABLE run_pending (setting_id TEXT NOT NULL, version INTEGER NOT NULL, entry INTEGER,"
    " PRIMARY KEY (setting_id, version))",
    "CREATE TABLE run_claimed (setting_id TEXT NOT NULL, version INTEGER NOT NULL,"
    " ended INTEGER NOT NULL DEFAULT 0 CHECK (ended IN (0, 1)),"
    " PRIMARY KEY (setting_id, version))",
    # The default an update brought that a value of his keeps out, which the update does not
    # store as a version since his value stays (R-165), kept so that his end or his part's lapse
    # gives it (Q-187, Q-189): the setting with its parts as `value_to_body` writes it, the latest
    # version stored when it was kept, and when.
    "CREATE TABLE update_default (entry INTEGER PRIMARY KEY, setting_id TEXT NOT NULL,"
    " after_version INTEGER NOT NULL, stored_at TEXT NOT NULL, body TEXT NOT NULL)",
)


class UnknownSetting(LookupError):
    """No setting or named value has this ID, or none has this version."""


@dataclass(frozen=True)
class AllCurrent:
    """What `SettingsStore.all_current` reads: the settings it could read, and the IDs of those it
    could not, which a caller shows or reports rather than passing over."""

    settings: tuple[Setting, ...]
    unreadable: tuple[str, ...]


class EndedWithoutDefault(UnknownSetting):
    """The setting exists and its own end is reached, but the appendix "First defaults" has no row
    for it, so there is nothing to return to (R-162, R-103). An `UnknownSetting`, so that callers
    that fall back on a first default go on doing so, but a caller that tells a missing setting
    from a failed read can tell this one apart."""


type Restore = Callable[[str], Part | None]
"""For a part of his that lapses inside a setting whose own source is not him, the part of the same
ID that the setting's default holds and that takes its place, or None (Q-189): `SettingsStore.restorer`."""


type Widens = Callable[[Setting, Setting], bool]
"""Whether a change from the first setting to the second lets gated work be done without asking
where it was not: `settings.changes.needs_prompt`, which imports this module and so is passed in."""


WORD_NAMES = {"set-word": "set word", "refusing-word": "refusing word", "stop-word": "stop word"}
"""The three words that must stay distinct (approvals R-146, R-147; many-items R-98), by ID."""

TIME_NAMES = {
    "approval-stays-good-seconds": "the time an approval stays good",
    "changed-prompt-wait-seconds": "the set time",
    "check-wait-seconds": "the wait time of a check",
    "delta-query-interval-seconds": "how often the assistant looks for new mail and changed events",
}
"""The times checked on write and read, by ID: the three of project R-126, approvals R-138 and R-146
and assistant R-200, and the delta query's interval, which the core turns into its poller's wait
(settings R-103). None of the spec entries states a limit, so each is the lead's: a whole number of
seconds from its `SHORTEST_SECONDS`, else 1, to `LONGEST_SECONDS`. The bounds keep the core working,
since `timedelta` raises on a number past its limit and so would stop the core at start (meta's
ruling of 2026-12-23 0345, ask 4). The product range of each is Q-196's."""

LONGEST_SECONDS = 86_400
"""One day."""

SHORTEST_SECONDS: Mapping[str, int] = MappingProxyType({"delta-query-interval-seconds": 30})
"""A time whose shortest is above 1 second, by ID. The delta query runs Graph's delta reads on his
mail and calendar each interval; below 30 seconds the poller would run near without pause, and
Graph throttles a mailbox read that often. 30 seconds is the lead's, a quarter of the first default
of two minutes."""

KEPT_AS_REQUESTS = ("yes", "y", "ok", "okay", "yeah", "yep", "sure", "no", "nope")
"""The words approvals R-134 keeps as requests, which none of the three words may be once folded
(approvals R-147). R-134 names "yes" and "OK" as examples; no list existed, so this is the lead's
of 2026-12-22. Each is already as `fold_words` gives it."""


UNTIL_CONFIRMED_LATER: Mapping[str, str] = MappingProxyType(
    {
        "set-word-approves-delete-warning": (
            "The set word cannot approve the warning before deleting for good in this version: the"
            " warning asks you to tap to approve it."
        ),
    }
)
"""The named values that take effect only once he confirms them, which this version gives him no
way to confirm, with the words a refused change shows him. Approvals R-142's confirmation comes in
0.1.7 with the named-value tap (Stevens 15226b97, version 0.1.7); until then the set word approves
nothing on the deletion warning, so no route turns the value on and no change of his to it is
stored, since his value would be in force (R-164). Setup and an update store its first default, off
(meta's review of 1d99ee6b, ruling 4)."""


def later_refusal(value: NamedValue) -> str | None:
    """Why `value` cannot be stored in this version, or None: a value of `UNTIL_CONFIRMED_LATER`
    that is on, or that is his."""
    told = UNTIL_CONFIRMED_LATER.get(value.id)
    if told is None or (value.value is False and value.source.kind is not SourceKind.HIM):
        return None
    return told


def time_refusal(value_id: str, value: NamedValueType) -> str | None:
    """Why `value` cannot be the time `value_id`, or None where it can, or `value_id` is no time."""
    if value_id not in TIME_NAMES:
        return None
    shortest = SHORTEST_SECONDS.get(value_id, 1)
    if type(value) is int and shortest <= value <= LONGEST_SECONDS:
        return None
    return (
        f"{TIME_NAMES[value_id].capitalize()} must be a whole number of seconds from"
        f" {shortest:,} to {LONGEST_SECONDS:,}."
    )


LOOKS = ("light", "dark")
"""The values of the named value `light-or-dark` (dashboard CH-12, R-228)."""


def look_refusal(value_id: str, value: NamedValueType) -> str | None:
    """Why `value` cannot be `light-or-dark`, or None where it can, or `value_id` is another."""
    if value_id != "light-or-dark" or (isinstance(value, str) and value in LOOKS):
        return None
    return 'Light or dark must be "light" or "dark".'


def _alone_refusal(value_id: str, value: NamedValueType) -> str | None:
    """Why `value` cannot be the word `value_id` whatever the other two are, or None."""
    name = WORD_NAMES[value_id]
    if not isinstance(value, str):
        return f"The {name} must be text."
    folded = fold_words(value)
    if not folded:
        return f"The {name} must hold a letter or a number."
    if len(folded) == 1 and folded[0] in KEPT_AS_REQUESTS:
        return f'The {name} must differ from "{folded[0]}", which is kept as a request.'
    return None


def _folded(value: NamedValueType) -> tuple[str, ...] | None:
    return fold_words(value) if isinstance(value, str) else None


def words_in_use(
    stored: Mapping[str, NamedValueType], defaults: Mapping[str, NamedValueType]
) -> frozenset[str]:
    """The IDs of the words read as stored; each other word is read as its first default. Taken in
    the order set, refusing, stop: a stored word is in use where it passes `_alone_refusal`, differs
    once folded from each other word's first default, and differs from each earlier word in use.
    So the three words read always differ (approvals R-147). `stored` holds only the words the
    store holds, by ID; `defaults` each word's first default."""
    in_use: list[str] = []
    for word_id in WORD_NAMES:
        if word_id not in stored or _alone_refusal(word_id, stored[word_id]) is not None:
            continue
        folded = _folded(stored[word_id])
        taken = [_folded(defaults[other]) for other in WORD_NAMES if other != word_id]
        taken += [_folded(stored[earlier]) for earlier in in_use]
        if folded not in taken:
            in_use.append(word_id)
    return frozenset(in_use)


def word_refusal(
    value_id: str,
    value: NamedValueType,
    stored: Mapping[str, NamedValueType],
    defaults: Mapping[str, NamedValueType],
) -> str | None:
    """Why `value` cannot be written as the word `value_id`, or None where it can, or `value_id` is
    no word. It must pass `_alone_refusal`, and differ once folded from each other word as read now
    (`words_in_use`) and from each other word's first default. `stored` holds the words the store
    holds now, by ID. A refusal names each other word as it reads, which is how the page shows it, or
    quotes the first default; a word written that it accepts is then in use, and every word in use
    stays so (Stevens project, `docs/areas/settings/design/settings-decisions/2026-12-22-3.md`,
    "Each word is read on its own, in the order set, refusing, stop")."""
    if value_id not in WORD_NAMES:
        return None
    own = _alone_refusal(value_id, value)
    if own is not None:
        return own
    name = WORD_NAMES[value_id]
    folded = _folded(value)
    in_use = words_in_use(stored, defaults)
    for other_id, other_name in WORD_NAMES.items():
        if other_id == value_id:
            continue
        default = defaults[other_id]
        read = stored[other_id] if other_id in in_use else default
        if _folded(read) == folded:
            return (
                f"The {name} must differ from the {other_name}, leaving aside case, spaces and"
                " punctuation."
            )
        if _folded(default) == folded:
            return (
                f'The {name} must differ from "{default}", the {other_name}\'s first default, leaving'
                " aside case, spaces and punctuation."
            )
    return None


class NamedValueRefused(ValueError):
    """A named value `write_named` refuses, and stores nothing of: one of the three words equal to
    another as folded, or to a word kept as a request, or folding to nothing (approvals R-147), or
    one of the three times not a whole number of seconds from 1 to 86,400, or light or dark not one
    of the two looks. `value_id` names the
    value; the text is the reason, written for him."""

    def __init__(self, value_id: str, reason: str) -> None:
        super().__init__(reason)
        self.value_id = value_id


class SettingsStore:
    """`clock` gives the time at which `current` applies ends (R-162); read at each call.
    `current_at` applies them at a time the caller gives, so that a caller that also records ends
    reads at the same time (settings design, "An end met by a change").

    `widens` holds back an end whose lapse needs FR-72's prompt: every read gives such an end as
    stored, until the timer's change is confirmed, and for good if he refuses it (confirmation
    R-151, R-155; meta's ruling of 2026-12-22). It has no default, so that no store is opened that
    would widen gated work at an end without asking."""

    def __init__(
        self,
        store: Store,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        *,
        widens: Widens,
    ) -> None:
        self._store = store
        self._clock = clock
        self._widens = widens
        self._confirmed_by: int | None = None
        self._update_answer = False

    def fill_if_new(self) -> bool:
        """Gives a store that holds no value every row's and named value's first default, each
        version 1 by the route "setup", kept as unrecorded for `record_unrecorded` to record as a
        first default (records R-102), and returns whether it filled. One transaction, so a stop
        leaves the store empty and the next start fills it; a store that holds any value is never
        filled again, so a row an update adds is one it lacks (settings decisions 2026-12-22-2,
        second entry). The core calls it as it opens the store, before anything reads it; a test
        that opens a store of its own starts from an empty one unless it calls it."""
        with self._store.transaction() as change:
            held = change(
                "SELECT (SELECT COUNT(*) FROM setting) + (SELECT COUNT(*) FROM named_value)"
            )
            if int(str(held[0][0])):
                return False
            at = self._clock()
            for setting in load_settings():
                self._insert(setting, None, Route.SETUP, at, change)
            for value in load_named_values():
                self._insert_named(value, None, Route.SETUP, at, change)
        return True

    @classmethod
    def open(
        cls,
        folder: Path,
        key: Hidden[bytes] | bytes,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        *,
        widens: Widens,
    ) -> Self:
        return cls(
            open_store(folder, StoreName.SETTINGS, key, SCHEMA, version=SCHEMA_VERSION),
            clock,
            widens=widens,
        )

    def close(self) -> None:
        self._store.close()

    @contextmanager
    def together(self) -> Generator[None]:
        """Makes every write inside the block one transaction: all are kept on leaving it, or none
        if it raises (the update step, Q-129). The engine's transactions nest."""
        with self._store.transaction():
            yield

    @contextmanager
    def writing(self) -> Generator[None]:
        """Makes every write inside the block one transaction, as `together` does, holding the
        store's write lock from the block's start, so that what the block reads stays as read until
        it commits: another connection's write meanwhile raises the engine's error and writes
        nothing, and the block itself raises it at its start where another connection is writing.
        A block that reads a value, checks it and writes against it uses it, so that no other
        process's write comes between (E6.7 round 4, F1)."""
        with self._store.transaction() as change:
            # A write that changes nothing takes the lock now: SQLite takes it at a transaction's
            # first write, not at its start, and a write after a read in WAL mode would raise
            # where another connection had committed since the read.
            change("UPDATE setting SET recorded = recorded WHERE 0")
            yield

    @contextmanager
    def confirming(self, entry: int, *, update_answer: bool = False) -> Generator[None]:
        """Makes every write inside the block one transaction, as `together` does, and keeps with
        each version it stores that approval entry `entry` confirmed it, and, with
        `update_answer`, that the entry is his answer to an update's prompt. The engine's lock is
        held for the block, so no other thread's write is marked."""
        with self._store.transaction():
            before = self._confirmed_by, self._update_answer
            self._confirmed_by, self._update_answer = entry, update_answer
            try:
                yield
            finally:
                self._confirmed_by, self._update_answer = before

    def confirmed(self, setting_id: str, entry: int) -> Setting | None:
        """The last version of the setting that approval entry `entry` confirmed, or None."""
        rows = self._store.rows(
            "SELECT version, body FROM setting WHERE id = ? AND confirmed_by = ?"
            " ORDER BY version DESC LIMIT 1",
            (setting_id, entry),
        )
        if not rows:
            return None
        return self._read(setting_id, int(str(rows[0][0])), str(rows[0][1]), self._store.rows)

    def named_confirmed(self, value_id: str, entry: int) -> NamedValue | None:
        """The last version of the named value that approval entry `entry` confirmed, or None."""
        rows = self._store.rows(
            "SELECT version, body FROM named_value WHERE id = ? AND confirmed_by = ?"
            " ORDER BY version DESC LIMIT 1",
            (value_id, entry),
        )
        if not rows:
            return None
        return _named_from(value_id, int(str(rows[0][0])), str(rows[0][1]))

    def mark_run_pending(self, setting: Setting, entry: int | None) -> None:
        """Keeps that the run over existing items for this version of the setting is still to
        start, with the approval entry that confirmed the version, or None. Called inside the
        transaction that stores the version, so that a stop after the version commits leaves the
        run to start (`chains.store_setting_change.start_pending_runs`)."""
        with self._store.transaction() as change:
            change(
                "INSERT OR IGNORE INTO run_pending (setting_id, version, entry) VALUES (?, ?, ?)",
                (setting.id, setting.version, entry),
            )

    def pending_runs(self) -> list[tuple[str, int, int | None]]:
        """Each run kept as still to start, as (setting ID, version, confirming entry or None),
        by setting ID and version."""
        return [
            (str(row[0]), int(str(row[1])), None if row[2] is None else int(str(row[2])))
            for row in self._store.rows(
                "SELECT setting_id, version, entry FROM run_pending ORDER BY setting_id, version"
            )
        ]

    def clear_run_pending(self, setting_id: str, version: int) -> None:
        """Keeps that the run for this version of the setting no longer waits to start."""
        with self._store.transaction() as change:
            change(
                "DELETE FROM run_pending WHERE setting_id = ? AND version = ?",
                (setting_id, version),
            )

    def claim(self, setting_id: str, version: int) -> bool:
        """Marks a run over existing items as started for this version of the setting, and returns
        True only where that version was not marked before (`StartedRuns.claim`, extension S1).
        The check and the mark are one statement, so of two starts for one version only one runs.
        The marks live here, beside the versions they are keyed by, so a fresh store starts with
        none."""
        with self._store.transaction() as change:
            claimed = change(
                "INSERT OR IGNORE INTO run_claimed (setting_id, version) VALUES (?, ?)"
                " RETURNING version",
                (setting_id, version),
            )
        return bool(claimed)

    def end_claim(self, setting_id: str, version: int) -> None:
        """Keeps that the run this version's claim started has ended, however it ended, so that the
        next start does not take it for a run a kill cut short (`StartedRuns.end_claim`)."""
        with self._store.transaction() as change:
            change(
                "UPDATE run_claimed SET ended = 1 WHERE setting_id = ? AND version = ?",
                (setting_id, version),
            )

    def claims_not_ended(self) -> tuple[tuple[str, int], ...]:
        """Each setting and version claimed whose run has no end mark, by setting and version. At
        the core's start no run is under way, so each is a run a kill or crash cut short."""
        with self._store.transaction() as read:
            rows = read(
                "SELECT setting_id, version FROM run_claimed WHERE ended = 0"
                " ORDER BY setting_id, version"
            )
        return tuple((str(setting_id), int(cast(int, version))) for setting_id, version in rows)

    def mark_recorded(self, value: Setting | NamedValue) -> None:
        """Keeps that this version of the setting or named value is recorded. Called once its
        record has committed, or found already there."""
        table = "named_value" if isinstance(value, NamedValue) else "setting"
        with self._store.transaction() as change:
            change(
                f"UPDATE {table} SET recorded = 1 WHERE id = ? AND version = ?",
                (value.id, value.version),
            )

    def unrecorded_version(self, value: Setting | NamedValue) -> tuple[int | None, bool] | None:
        """Where this version of the setting or named value is not yet kept as recorded, the
        approval entry that confirmed it, or None, and whether that entry is his answer to an
        update's prompt; None where it is kept as recorded, or not stored."""
        table = "named_value" if isinstance(value, NamedValue) else "setting"
        rows = self._store.rows(
            f"SELECT confirmed_by, update_answer FROM {table}"
            " WHERE id = ? AND version = ? AND recorded = 0",
            (value.id, value.version),
        )
        if not rows:
            return None
        entry, update_answer = rows[0]
        return (None if entry is None else int(str(entry))), bool(update_answer)

    def unrecorded_versions(self) -> list[tuple[bool, str, int]]:
        """Each stored version of a setting or named value not yet kept as recorded, as (whether it
        is a named value, its ID, its version), settings first, then by ID and version. No body is
        parsed, so that the sweep reads each version in a turn of its own and one spoilt body hides
        no other (E6.7 round 4, F2)."""
        found: list[tuple[bool, str, int]] = []
        for named, table in ((False, "setting"), (True, "named_value")):
            for row in self._store.rows(
                f"SELECT id, version FROM {table} WHERE recorded = 0 ORDER BY id, version"
            ):
                found.append((named, str(row[0]), int(str(row[1]))))
        return found

    def unrecorded(self) -> list[tuple[Setting | NamedValue, int | None]]:
        """Each stored version of a setting or named value not yet kept as recorded, settings first,
        then by ID and version, each with the approval entry that confirmed it, or None."""
        found: list[tuple[Setting | NamedValue, int | None]] = []
        for row in self._store.rows(
            "SELECT id, version, body, confirmed_by FROM setting WHERE recorded = 0"
            " ORDER BY id, version"
        ):
            setting = self._read(str(row[0]), int(str(row[1])), str(row[2]), self._store.rows)
            found.append((setting, None if row[3] is None else int(str(row[3]))))
        for row in self._store.rows(
            "SELECT id, version, body, confirmed_by FROM named_value WHERE recorded = 0"
            " ORDER BY id, version"
        ):
            value = _named_from(str(row[0]), int(str(row[1])), str(row[2]))
            found.append((value, None if row[3] is None else int(str(row[3]))))
        return found

    def write(self, setting: Setting, route: Route, at: datetime) -> Setting:
        """Stores `setting` as its next version, with the route of the change and its time, and
        returns it as stored. A part that changed gets its next version, a new part version 1; a
        setting equal to the current one is not written again. Only `settings.changes.propose`
        calls it outside tests, so that every change passes its checks."""
        with self._store.transaction() as change:
            return self._insert(setting, self._latest(setting.id, change), route, at, change)

    def record_ends(self, setting_id: str, at: datetime) -> bool:
        """Where the latest stored version holds an end reached by `at`, its own or a part's,
        writes the form `current` reads at `at` as the next version, by the timer's route, and
        returns whether it wrote (settings design, "An end met by a change"; R-162). The read and
        the write are one transaction, so a version stored meanwhile cannot be written over. A
        return to a default that reaches existing items marks its run in that transaction
        (`mark_run_pending`). Raises `EndedWithoutDefault` where the setting's own end is reached and it has no first
        default, and writes nothing then."""
        with self._store.transaction() as change:
            latest = self._latest(setting_id, change)
            if latest is None:
                return False
            ended = _ends_applied(
                latest,
                at,
                self._widens,
                lambda: self._default(latest, at, change),
                self._restorer(latest, at, change),
            )
            if ended == latest:
                return False
            inserted = self._insert(ended, latest, Route.TIMER, at, change)
            if ended.ended and inserted.reach is Reach.EXISTING_TOO and inserted != latest:
                # A return to the default can reach existing items where his version did not, so
                # its run is marked with it, as the chain marks it (meta's round 2 on e6.7-after,
                # ruling 3). A part's lapse only narrows and starts nothing.
                self.mark_run_pending(inserted, None)
        return True

    def _insert(
        self, setting: Setting, current: Setting | None, route: Route, at: datetime, change: Change
    ) -> Setting:
        """Stores `setting` as the version after `current`, inside the caller's transaction.
        `ended` is never stored, so it is cleared before the comparison with `current`."""
        setting = replace(setting, ended=False)
        prior_parts = {} if current is None else {p.id: p for p in current.parts}
        parts = tuple(_versioned(part, prior_parts.get(part.id)) for part in setting.parts)
        if current is not None and replace(setting, version=current.version, parts=parts) == current:
            return current
        stored = replace(setting, version=1 if current is None else current.version + 1, parts=parts)
        change(
            "INSERT INTO setting (id, version, route, stored_at, body, confirmed_by,"
            " update_answer) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                stored.id,
                stored.version,
                route.value,
                at.isoformat(),
                json.dumps(_setting_body(stored)),
                self._confirmed_by,
                int(self._update_answer),
            ),
        )
        _after_setting_row()
        for position, part in enumerate(stored.parts):
            change(
                "INSERT INTO part (setting_id, setting_version, position, body)"
                " VALUES (?, ?, ?, ?)",
                (stored.id, stored.version, position, json.dumps(part_body(part))),
            )
        return stored

    def current(self, setting_id: str) -> Setting:
        """The latest version, with the ends reached by the clock's time applied (R-162)."""
        return self.current_at(setting_id, self._clock())

    def current_at(self, setting_id: str, at: datetime) -> Setting:
        """The latest version, with the ends reached by `at` applied (R-162). Raises
        `UnknownSetting` for a setting not stored, and `EndedWithoutDefault` for one whose own end
        is reached and which has no default."""
        with self._store.transaction() as change:
            setting = self._latest(setting_id, change)
            if setting is None:
                raise UnknownSetting(f"no setting {setting_id}")
            return self._applied(setting, at, change)

    def parts_lapsed(self, setting: Setting, at: datetime) -> Setting:
        """`setting` with each part whose end is reached by `at` lapsed, as every read lapses it:
        a part whose lapse needs his prompt stays (`parts_lapsed`). For a change built before an end
        was reached, so that it is stored, put to him or recorded without the ended part (meta's
        review of 4f24ac3c, item 1). The setting's own end is not applied."""
        return parts_lapsed(setting, at, self._widens, self.restorer(setting, at))[0]

    def ends_taken_out(self, change: Setting, at: datetime) -> tuple[Setting, bool]:
        """`change`, built before it is stored, as every read would give it at `at` once stored as
        the next version: its parts lapsed as `parts_lapsed` lapses them and, where its own end is
        reached and its return needs no prompt, at the default `returned` gives, with no end; and
        whether its own end was so taken out (meta's note of 2026-12-22 1658). A part the store
        has lapsed, carried exactly as the store last held it (`_lapsed_parts`), goes first, and the
        rest, a part the change adds among them, are then judged against the change so reduced.
        The default is found
        from the versions stored before it and the defaults kept by `at`, as for a version stored
        after the latest (`default`). A return that
        needs his prompt leaves the change with its own end, as a read holds it. The version stays
        the change's. Where its own end is reached and there is no default, its parts alone are
        lapsed, as a read of it would raise."""
        rows = self._store.rows("SELECT MAX(version) FROM setting WHERE id = ?", (change.id,))
        latest = 0 if not rows or rows[0][0] is None else int(str(rows[0][0]))
        if latest:
            # A part the store has lapsed goes whatever the change's own level would make of its
            # lapse, so that the change agrees with the read (meta's review of e929663b, item 1).
            # Any other part, one the change adds among them, is judged as `parts_lapsed` judges
            # it (meta's review of 515b539e, item 1).
            lapsed = self._lapsed_parts(change.id, latest)
            change = replace(
                change, parts=tuple(part for part in change.parts if part not in lapsed)
            )
        following = replace(change, version=latest + 1)
        try:
            read = _ends_applied(
                following,
                at,
                self._widens,
                lambda: self.default(following, at),
                self.restorer(following, at),
            )
        except EndedWithoutDefault:
            return self.parts_lapsed(change, at), False
        return replace(read, version=change.version, ended=False), read.ended

    def _lapsed_parts(self, setting_id: str, latest: int) -> list[Part]:
        """The parts the store lapsed, each exactly as the last version to hold it held it: held by
        an earlier version, not by `latest`, and with an end reached when the version that first
        left it out was stored. A part is matched whole, never on its ID alone, so that one the
        change adds back with a new end or scope, one another route removed, or an ID reused for
        someone else is not taken for it (meta's review of b0f4f95b, high 1)."""
        versions = [self.at_version(setting_id, number) for number in range(1, latest + 1)]
        held = {part.id for part in versions[-1].parts}
        last: dict[str, tuple[Part, int]] = {}
        for number, version in enumerate(versions[:-1], start=1):
            for part in version.parts:
                last[part.id] = (part, number)
        lapsed: list[Part] = []
        for part_id, (part, number) in last.items():
            if part_id in held or part.end is None:
                continue
            if part.end <= self.stored(setting_id, number + 1)[1]:
                lapsed.append(part)
        return lapsed

    def returned(self, setting: Setting, at: datetime) -> Setting:
        """What the setting's own end returns it to at `at`, as every read applies it (R-162): for
        the timer's change. Raises `EndedWithoutDefault` where there is no default."""
        return _returned(setting, at, self.default(setting, at))

    def default(self, setting: Setting, at: datetime | None = None) -> Setting:
        """The default `setting`, one of the setting's versions or the one after the latest, returns
        to at `at` (R-162, R-165): a default an update kept where a value of his kept something of
        it out (`keep_update_default`) by `at`, while that version or a later one up to `setting`
        was the latest; else the latest stored version up to `setting` whose own source is not him
        and that names no part he removed, or `setting` itself where it is such a version; else the
        first default. A version's source
        is the setting's, not its parts'. In each case it holds nothing of his: each part whose
        source is him is replaced by the default's part of the same ID behind it, as `_default_part`
        finds it, its own end respected, or left out where there is none (Q-189), and it names no
        part as removed, since a version that names one is passed over (R-162, R-165). Every read, the
        timer and the update step take the default from here. `at` None takes every kept default
        and any part's end, as the update step does. Raises `EndedWithoutDefault` where there is
        none."""
        with self._store.transaction() as change:
            return self._default(setting, at, change)

    def default_without_his(self, setting: Setting, at: datetime | None = None) -> Setting:
        """`default`, which holds no part of his: the setting as it would stand had no value of his
        been given, which the update step merges an update into to keep the update's default
        (`keep_update_default`; R-165). Raises `EndedWithoutDefault` where there is no default."""
        return self.default(setting, at)

    def _default(self, setting: Setting, at: datetime | None, query: Change) -> Setting:
        """`default`, inside the caller's transaction."""
        found = self._default_found(setting, at, query)[0]
        parts: list[Part] = []
        for part in found.parts:
            if part.source.kind is not SourceKind.HIM:
                parts.append(part)
                continue
            behind = self._default_part(setting, part.id, at, query)
            if behind is not None:
                parts.append(behind)
        return replace(found, parts=tuple(parts))

    def restorer(self, setting: Setting, at: datetime) -> Restore:
        """What takes the place of a part of his that lapses at `at` inside `setting`, one of the
        setting's versions or the one after the latest, as every read and the timer lapse it
        (`lapse`; Q-189)."""
        return self._restorer(setting, at, self._store.rows)

    def _restorer(self, setting: Setting, at: datetime, query: Change) -> Restore:
        return lambda part_id: self._default_part(setting, part_id, at, query)

    def _default_part(
        self, setting: Setting, part_id: str, at: datetime | None, query: Change
    ) -> Part | None:
        """The part `part_id` of the default `setting` returns to at `at`, where that part is not
        his and its own end is not reached by `at` (any end, for None); else None. A setting whose own source is not
        him is its own default, and one his return left holds his part: where the default holds
        the part as his, the default of the version before the one it came from is looked at in
        turn, so that the default's own part is found behind his. A default that lacks the part,
        or a kept or first default that holds it as his, has none."""
        looked = setting
        while True:
            try:
                default, number = self._default_found(looked, at, query)
            except EndedWithoutDefault:
                return None
            part = next((each for each in default.parts if each.id == part_id), None)
            if part is None:
                return None
            if part.source.kind is not SourceKind.HIM:
                return part if at is None or part.end is None or part.end > at else None
            if number is None or number <= 1:
                return None
            looked = self._at_version(setting.id, number - 1, query)

    def _default_found(
        self, setting: Setting, at: datetime | None, query: Change
    ) -> tuple[Setting, int | None]:
        """The setting or version `_default` is built from, as stored, a part of his in it among
        them, with the stored version it is, or None for a kept or first default. A setting not his
        is its own, unless a default was kept while it was the latest, where a part of his kept
        something of the update's out (Q-189). A version that names a part he removed counts as
        his here, whatever its own source, and is passed over like one of his, so that the default
        holds the part his removal left out (R-162, R-165); a kept default stored after it still
        wins."""
        if not _counts_as_his(setting.source, setting.removed):
            kept = self._kept_default(setting, at, query)
            if kept is not None and kept[0] >= setting.version:
                return kept[1], None
            return setting, setting.version
        rows = query(
            "SELECT version, body FROM setting WHERE id = ? AND version < ?"
            " ORDER BY version DESC",
            (setting.id, setting.version),
        )
        found: Setting | None = None
        for row in rows:
            body = json.loads(str(row[1]))
            if not _counts_as_his(_source_from(body["source"]), body.get("removed", ())):
                found = self._read(setting.id, int(str(row[0])), str(row[1]), query)
                break
        kept = self._kept_default(setting, at, query)
        if kept is not None and (found is None or kept[0] >= found.version):
            return kept[1], None
        if found is not None:
            return found, found.version
        default = next((each for each in load_settings() if each.id == setting.id), None)
        if default is None:
            raise EndedWithoutDefault(f"setting {setting.id} has ended and has no default")
        return default, None

    def _kept_default(
        self, setting: Setting, at: datetime | None, query: Change
    ) -> tuple[int, Setting] | None:
        """The last default kept for the setting by `at` (any time, for None) while a version up to
        `setting`'s was the latest, with that version."""
        rows = query(
            "SELECT after_version, stored_at, body FROM update_default"
            " WHERE setting_id = ? AND after_version <= ? ORDER BY entry DESC",
            (setting.id, setting.version),
        )
        for row in rows:
            if at is None or datetime.fromisoformat(str(row[1])) <= at:
                kept = value_from_body(json.loads(str(row[2])))
                assert isinstance(kept, Setting)
                return int(str(row[0])), kept
        return None

    def keep_update_default(self, default: Setting, at: datetime) -> None:
        """Keeps `default`, the setting as an update would have left it, with its waiting marks, had
        no value of his been given (`default_without_his`), as the default his setting's end
        returns to and his part's lapse gives the part of from `at` (R-162, R-165; Q-187, Q-189).
        The update step calls it, inside its own transaction, wherever the setting holds a value
        of his, its own, a part's or a removal of a part. It holds no part of his, and names no
        part as removed, since the default it is merged from names none (`default`).
        A default equal in its fields to the one the latest version returns to now (`default`,
        with every kept default), the latest kept default among them, is not kept, so that the
        step run again, for the same update or a later one, keeps nothing more."""
        with self._store.transaction() as change:
            latest = self._latest(default.id, change)
            if latest is None:
                raise UnknownSetting(f"no setting {default.id}")
            try:
                now = fields_digest(self._default(latest, None, change))
            except EndedWithoutDefault:
                now = None
            if now == fields_digest(default):
                return
            change(
                "INSERT INTO update_default (setting_id, after_version, stored_at, body)"
                " VALUES (?, ?, ?, ?)",
                (default.id, latest.version, at.isoformat(), json.dumps(value_to_body(default))),
            )

    def _applied(self, setting: Setting, at: datetime, query: Change) -> Setting:
        return _ends_applied(
            setting,
            at,
            self._widens,
            lambda: self._default(setting, at, query),
            self._restorer(setting, at, query),
        )

    def at_version(self, setting_id: str, version: int) -> Setting:
        return self._at_version(setting_id, version, self._store.rows)

    def _at_version(self, setting_id: str, version: int, query: Change) -> Setting:
        rows = query("SELECT body FROM setting WHERE id = ? AND version = ?", (setting_id, version))
        if not rows:
            raise UnknownSetting(f"no setting {setting_id} at version {version}")
        return self._read(setting_id, version, str(rows[0][0]), query)

    def stored(self, setting_id: str, version: int) -> tuple[Route, datetime]:
        """The route and time by which this version of the setting was stored."""
        return self._stored("setting", setting_id, version)

    def named_stored(self, value_id: str, version: int) -> tuple[Route, datetime]:
        return self._stored("named_value", value_id, version)

    def in_force(self, setting_id: str, at: datetime) -> Setting:
        """The version stored last at or before `at`, with the ends reached by `at` applied (R-162).
        Raises `UnknownSetting` where none was stored by then: a setting stored after work was
        queued does not reach that work (R-177)."""
        return self._applied(self._stored_by(setting_id, at), at, self._store.rows)

    def in_force_as_now(self, setting_id: str, queued_at: datetime) -> Setting:
        """The version stored last at or before `queued_at`, with the ends reached by the clock's
        time applied, the time at which `current` applies them: so a version or part in force when
        the work was queued that has lapsed since is read as lapsed (R-162), while a version he
        stored after it does not reach the work (R-177). `record_ends` writes an end as a version of
        its own, so the end is read off the queued version itself, not off the present reading
        (meta's second-round review of E6.4, item 1). Raises `UnknownSetting` where none was stored
        by `queued_at`, and `EndedWithoutDefault` where that version's own end is reached and it has
        no first default."""
        return self._applied(self._stored_by(setting_id, queued_at), self._clock(), self._store.rows)

    def _stored_by(self, setting_id: str, at: datetime) -> Setting:
        """The version stored last at or before `at`, as stored, with no end applied."""
        rows = self._store.rows(
            "SELECT version, stored_at FROM setting WHERE id = ? ORDER BY version", (setting_id,)
        )
        version = None
        for row in rows:
            if datetime.fromisoformat(str(row[1])) <= at:
                version = int(str(row[0]))
        if version is None:
            raise UnknownSetting(f"no version of setting {setting_id} stored by {at.isoformat()}")
        return self.at_version(setting_id, version)

    def _stored(self, table: str, row_id: str, version: int) -> tuple[Route, datetime]:
        rows = self._store.rows(
            f"SELECT route, stored_at FROM {table} WHERE id = ? AND version = ?", (row_id, version)
        )
        if not rows:
            raise UnknownSetting(f"no {row_id} at version {version}")
        return Route(str(rows[0][0])), datetime.fromisoformat(str(rows[0][1]))

    def all_current(self) -> AllCurrent:
        """Every stored setting as `current` gives it, by ID. One that cannot be read, its own end
        reached with no stored version whose own source is not him and no first default
        (`EndedWithoutDefault`), is named in `unreadable` and blocks none of the others
        (Aaron, 2026-12-22, on research R1 item 82)."""
        settings: list[Setting] = []
        unreadable: list[str] = []
        for (setting_id,) in self._store.rows("SELECT DISTINCT id FROM setting ORDER BY id"):
            try:
                settings.append(self.current(str(setting_id)))
            except EndedWithoutDefault:
                unreadable.append(str(setting_id))
        return AllCurrent(tuple(settings), tuple(unreadable))

    def all_stored(self) -> list[Setting]:
        """Each setting's latest stored version as written, with no end applied, in the order of
        the IDs: for the timer, which finds in it the ends it records as changes (R-162)."""
        with self._store.transaction() as change:
            rows = change("SELECT DISTINCT id FROM setting ORDER BY id")
            found = (self._latest(str(row[0]), change) for row in rows)
            return [setting for setting in found if setting is not None]

    def write_named(self, value: NamedValue, route: Route, at: datetime) -> NamedValue:
        """Stores `value` as its next version; one equal to the current is not written again.
        Raises `NamedValueRefused`, and stores nothing, for a time `time_refusal` refuses, a look
        `look_refusal` refuses or a word `word_refusal` refuses. Each refusal names the other words as `Current` reads them, so writing
        back any word as read is accepted, and a word accepted is the word `Current` reads."""
        with self._store.transaction() as change:
            reason = self._refusal(value, change)
            if reason is not None:
                raise NamedValueRefused(value.id, reason)
            rows = change(
                "SELECT version, body FROM named_value WHERE id = ? ORDER BY version DESC LIMIT 1",
                (value.id,),
            )
            current = (
                _named_from(value.id, int(str(rows[0][0])), str(rows[0][1])) if rows else None
            )
            return self._insert_named(value, current, route, at, change)

    def _insert_named(
        self, value: NamedValue, current: NamedValue | None, route: Route, at: datetime,
        change: Change,
    ) -> NamedValue:
        """Stores `value` as the version after `current`, inside the caller's transaction; one
        equal to `current` is not written again."""
        if current is not None and replace(value, version=current.version) == current:
            return current
        stored = replace(value, version=1 if current is None else current.version + 1)
        change(
            "INSERT INTO named_value (id, version, route, stored_at, body, confirmed_by,"
            " update_answer) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                stored.id,
                stored.version,
                route.value,
                at.isoformat(),
                json.dumps(_named_body(stored)),
                self._confirmed_by,
                int(self._update_answer),
            ),
        )
        return stored

    def named_refusal(self, value: NamedValue) -> str | None:
        """Why `write_named` would refuse `value` now, or None where it would store it: the same
        check, so that a chain refuses a change before it is offered or judged, rather than when he
        has confirmed it (lane-k's review of the merge of main, finding 1)."""
        with self._store.transaction() as change:
            return self._refusal(value, change)

    def _refusal(self, value: NamedValue, change: Change) -> str | None:
        return (
            later_refusal(value)
            or time_refusal(value.id, value.value)
            or look_refusal(value.id, value.value)
            or word_refusal(
                value.id,
                value.value,
                self._stored_words(change),
                {each.id: each.value for each in load_named_values()},
            )
        )

    @staticmethod
    def _stored_words(change: Change) -> dict[str, NamedValueType]:
        """Each of the three words the store holds, its latest version, by ID."""
        words: dict[str, NamedValueType] = {}
        for word_id in WORD_NAMES:
            rows = change(
                "SELECT version, body FROM named_value WHERE id = ? ORDER BY version DESC LIMIT 1",
                (word_id,),
            )
            if rows:
                words[word_id] = _named_from(word_id, int(str(rows[0][0])), str(rows[0][1])).value
        return words

    def named(self, value_id: str) -> NamedValue:
        rows = self._store.rows(
            "SELECT version, body FROM named_value WHERE id = ? ORDER BY version DESC LIMIT 1",
            (value_id,),
        )
        if not rows:
            raise UnknownSetting(f"no named value {value_id}")
        return _named_from(value_id, int(str(rows[0][0])), str(rows[0][1]))

    def named_value(self, value_id: str) -> NamedValue:
        """The stored value, else its first default; raises `UnknownSetting` where neither exists.
        `deciding.NamedValues`, with the contract of `settings.Current.named_value`. The core hands
        the gate and `writes` a `Current` over this store, not the store itself, and `deciding`
        reads R-204's and R-205's numbers through that `Current`, which reads the same stored
        values, so that his values for them apply (lane-h's re-review of E6.4's security fixes,
        finding 1)."""
        try:
            return self.named(value_id)
        except UnknownSetting:
            pass
        default = _first_named().get(value_id)
        if default is None:
            raise UnknownSetting(f"no named value {value_id}")
        return default

    def named_at_version(self, value_id: str, version: int) -> NamedValue:
        rows = self._store.rows(
            "SELECT body FROM named_value WHERE id = ? AND version = ?", (value_id, version)
        )
        if not rows:
            raise UnknownSetting(f"no named value {value_id} at version {version}")
        return _named_from(value_id, version, str(rows[0][0]))

    def record_asked(
        self, kind: str, change: Setting | NamedValue, at: datetime
    ) -> None:
        """Keeps that he was asked about this change, by `kind` of asking, so that he is asked once:
        an offer (assistant FR-78), or a lapse that waits on FR-72's prompt."""
        with self._store.transaction() as change_rows:
            change_rows(
                "INSERT OR IGNORE INTO asked (kind, digest, setting_id, asked_at) VALUES (?, ?, ?, ?)",
                (kind, fields_digest(change), change.id, at.isoformat()),
            )

    def asked_before(self, kind: str, change: Setting | NamedValue) -> bool:
        """Whether he was asked about this change by `kind` before, whatever its versions and
        sources say."""
        rows = self._store.rows(
            "SELECT 1 FROM asked WHERE kind = ? AND digest = ?",
            (kind, fields_digest(change)),
        )
        return bool(rows)

    def _latest(self, setting_id: str, change: Change) -> Setting | None:
        rows = change(
            "SELECT version, body FROM setting WHERE id = ? ORDER BY version DESC LIMIT 1",
            (setting_id,),
        )
        if not rows:
            return None
        return self._read(setting_id, int(str(rows[0][0])), str(rows[0][1]), change)

    @staticmethod
    def _read(setting_id: str, version: int, body: str, query: Change) -> Setting:
        part_rows = query(
            "SELECT body FROM part WHERE setting_id = ? AND setting_version = ? ORDER BY position",
            (setting_id, version),
        )
        parts = tuple(part_from(json.loads(str(row[0]))) for row in part_rows)
        return _setting_from(setting_id, version, json.loads(body), parts)


def fields_digest(value: Setting | NamedValue) -> str:
    """A digest of the value's fields without its versions and sources, in its parts too, and
    without a setting's `removed`, which does no work of its own: two values with the same digest
    do the same work. So a change built from the setting as read, which carries `removed` as read,
    equals a stored setting with the same fields and parts (the review of lane-i/removed-parts,
    F1)."""
    body = value_to_body(value)
    body.pop("removed", None)
    for each in (body, *body.get("parts", ())):
        del each["version"], each["source"]
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def _ends_applied(
    setting: Setting,
    at: datetime,
    widens: Widens,
    default: Callable[[], Setting],
    restore: Restore | None = None,
) -> Setting:
    """`setting` as it holds at `at` (R-162): each part whose end is reached lapses, and a setting
    whose own end is reached is at the default `_returned` gives, marked `ended`. The version stays
    the stored one, so that a change made on what he is shown is checked against the store's latest
    version. An end whose lapse `widens` stays as stored, as the timer's change waits on his answer
    (R-151, R-155): the parts `parts_lapsed` holds, and the setting's own end where its return
    widens from the setting with the other parts lapsed. Every end that needs no prompt applies,
    beside a held one too. A return to a value an update marked waiting is held so too, as
    `widens` (`settings.changes.needs_prompt`) judges it (Q-188). `default` gives the default the
    setting returns to (`SettingsStore.default`), read only where its own end is reached; `restore`
    what takes the place of a part of his that lapses (`lapse`). Raises
    `EndedWithoutDefault` for an ended setting with no default, where its return is not held."""
    lapsed, _ = parts_lapsed(setting, at, widens, restore)
    if setting.end is not None and setting.end <= at:
        returned = _returned(setting, at, default())
        return lapsed if widens(lapsed, returned) else replace(returned, ended=True)
    return lapsed


def parts_lapsed(
    setting: Setting, at: datetime, widens: Widens, restore: Restore | None = None
) -> tuple[Setting, tuple[str, ...]]:
    """The setting with each part whose end is reached by `at` lapsed, in the parts' order, except
    a part whose lapse, after those lapsed before it, `widens` from the setting as stored; and the
    IDs of the parts so held. Where several lapses widen only together, the last of them needed is
    held and the others lapse, as does a part unrelated to them (meta's review of d53ea50, item 3).
    A held part is tried again once others have lapsed, until a pass lapses none, so that a part
    held only because a later one had not yet lapsed lapses too (meta's review of da0ec72, item
    3). Which part is held where lapses widen only together still depends on the order: under
    DONE, with Carol ASKS and Carol NOT_DONE both ended, whichever comes last is held (meta's
    review of 4f24ac3c, low a). A part lapses as `lapse` lapses it, so that a part of his inside a
    setting not his gives way to the default's part of the same ID, which is judged by `widens`
    like any other lapse (Q-189): one that brings back a part marked waiting is held for his
    prompt (Q-188). The timer's changes are built from it too (`settings.ends`), so
    that they and every read agree."""
    lapsed = setting
    held = [part.id for part in setting.parts if part.end is not None and part.end <= at]
    trying = True
    while trying:
        trying = False
        for part_id in list(held):
            without = lapse(lapsed, {part_id}, restore)
            if not widens(setting, without):
                lapsed = without
                held.remove(part_id)
                trying = True
    return lapsed, tuple(held)


def lapse(setting: Setting, part_ids: set[str], restore: Restore | None) -> Setting:
    """`setting` with the parts `part_ids` lapsed (R-162): each goes, except that a part of his
    inside a setting whose own source is not him gives way, in its place, to the part `restore`
    gives, where it gives one: his part stood in for the default's until its own end (Q-189). That
    part is the default's as stored, an update's kept part among them, with its waiting mark;
    whether the lapse is held for his prompt is `parts_lapsed`'s to judge, by `widens`."""
    parts: list[Part] = []
    for part in setting.parts:
        if part.id not in part_ids:
            parts.append(part)
            continue
        if (
            restore is not None
            and setting.source.kind is not SourceKind.HIM
            and part.source.kind is SourceKind.HIM
        ):
            standing = restore(part.id)
            if standing is not None:
                parts.append(standing)
    return replace(setting, parts=tuple(parts))


def _returned(setting: Setting, at: datetime, default: Setting) -> Setting:
    """What the setting's own end returns it to at `at` (R-162): `default`, as
    `SettingsStore.default` finds it (a default an update kept while his setting was in force among
    them, with its waiting marks), with no end and without its parts ended by `at`, and with his
    parts whose own end is still ahead: each in place of the default's part of the same ID, which
    applies again once his part's own end is reached (`lapse`), the rest after the default's own
    (Q-189). It names no part as removed, since a default holds nothing of his (R-162). Every read
    and the timer's change take it from here, so that they agree (meta's ruling of 2026-12-22). The
    version stays the stored one."""
    ahead = {
        part.id: part
        for part in setting.parts
        if part.source.kind is SourceKind.HIM and part.end is not None and part.end > at
    }
    parts: list[Part] = []
    for part in default.parts:
        if part.id in ahead:
            parts.append(ahead.pop(part.id))
        elif part.end is None or part.end > at:
            parts.append(part)
    parts += ahead.values()
    return replace(default, version=setting.version, end=None, parts=tuple(parts), removed=())


def _counts_as_his(source: Source, removed: Sequence[str]) -> bool:
    """Whether a version counts as his where its default is looked for: its own source is him, or
    it names a part he removed (`Setting.removed`)."""
    return source.kind is SourceKind.HIM or bool(removed)


def _after_setting_row() -> None:
    """A seam between the setting's row and its parts' rows, where a test makes a write fail."""


def _versioned(part: Part, prior: Part | None) -> Part:
    if prior is None:
        return replace(part, version=1)
    if replace(part, version=prior.version) == prior:
        return prior
    return replace(part, version=prior.version + 1)


def _source_body(source: Source) -> dict[str, Any]:
    return {
        "kind": source.kind.value,
        "update": source.update,
        "at": None if source.at is None else source.at.isoformat(),
    }


def _source_from(body: dict[str, Any]) -> Source:
    at = body["at"]
    return Source(
        SourceKind(body["kind"]), update=body["update"], at=None if at is None else datetime.fromisoformat(at)
    )


def _start_body(start: Start | None) -> dict[str, Any] | None:
    if start is None:
        return None
    return {"kind": start.kind.value, "happening": start.happening, "times": list(start.times)}


def _start_from(body: dict[str, Any] | None) -> Start | None:
    if body is None:
        return None
    return Start(StartKind(body["kind"]), happening=body["happening"], times=tuple(body["times"]))


def _when(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _when_from(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


def _value_body(value: ConditionValue) -> Any:
    if isinstance(value, TimeWindow):
        return {"start": value.start.isoformat(), "end": value.end.isoformat()}
    return value


def _value_from(kind: ConditionKind, body: Any) -> ConditionValue:
    if kind is ConditionKind.TIME_WINDOW:
        return TimeWindow(time.fromisoformat(body["start"]), time.fromisoformat(body["end"]))
    if kind in (ConditionKind.COUNT, ConditionKind.DAYS_IN_FOLDER):
        return int(body)
    return str(body)


def part_body(part: Part) -> dict[str, Any]:
    """`part` as a JSON object, as the store keeps it; the gate keeps a held line's request parts
    the same way, through `deciding.action_body`. `part_from` reads it back."""
    return {
        "id": part.id,
        "version": part.version,
        "source": _source_body(part.source),
        "scope": [
            {"kind": c.kind.value, "values": [_value_body(v) for v in c.values]} for c in part.scope
        ],
        "level": part.level.value,
        "start": _start_body(part.start),
        "action": part.action,
        "destination": part.destination,
        "end": _when(part.end),
        "waiting": part.waiting,
    }


def part_from(body: dict[str, Any]) -> Part:
    """The part `part_body` wrote."""
    scope: list[Condition] = []
    for c in body["scope"]:
        kind = ConditionKind(c["kind"])
        scope.append(Condition(kind, tuple(_value_from(kind, v) for v in c["values"])))
    return Part(
        id=body["id"],
        version=body["version"],
        source=_source_from(body["source"]),
        scope=tuple(scope),
        level=Level(body["level"]),
        start=_start_from(body["start"]),
        action=body["action"],
        destination=body["destination"],
        end=_when_from(body["end"]),
        waiting=body.get("waiting", False),
    )


def _setting_body(setting: Setting) -> dict[str, Any]:
    """The setting's own fields as its stored body. `removed` is written only where it names a
    part, so that a setting holding no removal is stored with the body it had before `removed`
    came."""
    body: dict[str, Any] = {
        "source": _source_body(setting.source),
        "gated": setting.gated,
        "start": _start_body(setting.start),
        "action": setting.action,
        "destination": setting.destination,
        "reach": setting.reach.value,
        "level": setting.level.value,
        "alert": setting.alert,
        "end": _when(setting.end),
        "waiting": setting.waiting,
    }
    if setting.removed:
        body["removed"] = list(setting.removed)
    return body


def _setting_from(setting_id: str, version: int, body: dict[str, Any], parts: tuple[Part, ...]) -> Setting:
    start = _start_from(body["start"])
    assert start is not None
    return Setting(
        id=setting_id,
        version=version,
        source=_source_from(body["source"]),
        gated=body["gated"],
        start=start,
        action=body["action"],
        destination=body["destination"],
        reach=Reach(body["reach"]),
        level=Level(body["level"]),
        alert=body["alert"],
        parts=parts,
        end=_when_from(body["end"]),
        waiting=body.get("waiting", False),
        # A body stored before `removed` came holds no removal.
        removed=tuple(map(str, body.get("removed", ()))),
    )


def _named_body(value: NamedValue) -> dict[str, Any]:
    raw = value.value
    return {
        "source": _source_body(value.source),
        "value": list(raw) if isinstance(raw, tuple) else raw,
    }


@cache
def _first_named() -> Mapping[str, NamedValue]:
    """The first defaults of the named values by ID, read once: the appendix does not change while
    the product runs."""
    return MappingProxyType({each.id: each for each in load_named_values()})


def _named_from(value_id: str, version: int, body: str) -> NamedValue:
    data = json.loads(body)
    raw: Any = data["value"]
    typed: NamedValueType = tuple(map(str, cast(list[Any], raw))) if isinstance(raw, list) else raw
    return NamedValue(id=value_id, version=version, source=_source_from(data["source"]), value=typed)


def value_to_body(value: Setting | NamedValue) -> dict[str, Any]:
    """A setting with its parts, or a named value, as JSON-ready data with its ID and version."""
    if isinstance(value, NamedValue):
        return {"named": True, "id": value.id, "version": value.version, **_named_body(value)}
    return {
        "named": False,
        "id": value.id,
        "version": value.version,
        **_setting_body(value),
        "parts": [part_body(part) for part in value.parts],
    }


def value_from_body(body: dict[str, Any]) -> Setting | NamedValue:
    """The inverse of `value_to_body`."""
    if body["named"]:
        return _named_from(body["id"], body["version"], json.dumps(body))
    parts = tuple(part_from(part) for part in body["parts"])
    return _setting_from(body["id"], body["version"], body, parts)
