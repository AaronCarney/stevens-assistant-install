"""`store_setting_change`, the sub-chain every route that changes a setting, a part or a named value
runs (Stevens project, `docs/design/chains/store-setting-change.md`).

The chain ends at FR-72's prompt where a change widens gated work done without asking, returning the
gate's `Waiting`; his answer reaches `setting_answered`, which the gate runs, and the change is
stored, or kept as it was, there (confirmation R-150). The design's `setting_answer` branch and the
steps after it on that path are therefore `setting_answered`, not steps of this chain.

The last step, `start_existing_items_run`, starts the run over items already on his account where
the version stored reaches them (`put-categories-on-events.md`, extension S1). `runs` holds, by a
setting's ID, the function that starts its run (`StartRun`), which is called in the step's own
thread; `setting_answered` does the same after it records a confirmation. A version that reaches
existing items is kept as having its run pending, by setting and version, in the transaction that
stores it, and `start_pending_runs` starts each pending run and then clears it: the chain's last
step, `setting_answered` and the core's start and minute sweep run it, so a stop anywhere after the
version commits leaves the run to start, with or without a prompt (meta's review of E6.7 round 2,
open items 3 and 5). The start is at least once, and a starter does nothing on a second start for
the same setting and version (E6.7's lead, second fix round, finding 1).

Each run of the chain first records each stored version the settings store keeps as not yet
recorded: one whose record raised, or was cut off by a stop, after its version committed, whether
written here, by an update (`confirm_after_update.run_update`) or by the step that stores his answer,
which it records naming that answer (`record_unrecorded`). The core runs the same at its start and
each minute, so a version is recorded soon even where no change follows it (E6.7, review items 5
and 7). Two writers that record one version give one record: the records take a change they hold
already as recorded (`Records.add_setting_changes`).

Step 2, `find_hidden_parts` (deciding R-105), is deferred to version 0.6 and has no step yet.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from stevens_assistant.chains import Branch, Case, Chain, Kind, Step, run
from stevens_assistant.gate import SETTING_CHANGE, Gate, Waiting
from stevens_assistant.records import Records, SettingChange, WorkEntry, approval
from stevens_assistant.records import Route as Recorded
from stevens_assistant.settings.changes import (
    ChangeRefused,
    NeedsConfirmation,
    as_made,
    check_change,
    confirm,
    held_return_stands,
    needs_prompt,
    propose,
    widenings,
)
from stevens_assistant.settings.ends import setting_ends_reached
from stevens_assistant.settings.records import NamedValue, Reach, Route, Setting
from stevens_assistant.settings.sentences import moment
from stevens_assistant.settings.store import (
    NamedValueRefused,
    SettingsStore,
    UnknownSetting,
    fields_digest,
    value_to_body,
)

__all__ = [
    "LAPSE",
    "Ended",
    "Proposed",
    "Refused",
    "StartRun",
    "Stored",
    "record_ends_first",
    "record_unrecorded",
    "start_pending_runs",
    "setting_answered",
    "store_setting_change",
    "store_timer_changes",
]

LAPSE = "lapse"
"""The kind of asking a lapse that waited is kept under in the settings store's `asked` table."""


@dataclass(frozen=True)
class Proposed:
    """A change as field values, and the route that made it (project R-131)."""

    change: Setting | NamedValue
    route: Route


@dataclass(frozen=True)
class Stored:
    value: Setting | NamedValue
    """As stored, with its new version."""
    work: int
    """The work entry that records the change (records R-102, R-110). Where one change touches the
    setting's own fields and parts, each has an entry of its own, and this is the first."""


@dataclass(frozen=True)
class Refused:
    """Nothing was stored (extension 1a)."""

    reason: str


type Ended = Stored | Refused | Waiting

type StartRun = Callable[[Setting, int | None], None]
"""Starts a setting's run over items already on his account, given the version of the setting in
force when the run starts and the approval entry that confirmed that version.

The entry is None where no prompt confirmed the version, as for a change on the dashboard that
narrows or needs no prompt, and where the version in force is a later one than the version whose run
was pending, such as the timer's lapse of a part, which starts no run of its own. The start is at
least once: a stop between the start and its clearing starts it again, and two sweeps may start it
together. A starter therefore does nothing on a second start for the same setting ID and version,
whatever entry it is given (`tests/chains/start_run_contract.py` checks a starter for E8.6)."""


@dataclass(frozen=True)
class _Kept:
    written: _Written
    stored: Stored


@dataclass(frozen=True)
class _Judged:
    proposed: Proposed
    current: Setting | NamedValue | None
    widens_gated: bool
    taken: _TakenOut | None = None
    """What of the change had ended and `judge` took out (`_without_ended`)."""


@dataclass(frozen=True)
class _Unwritten:
    """Nothing was written, since the setting changed between `judge` and `write`: how the change
    ends instead, carried past the steps after `write` (E6.7 round 4, F1)."""

    ended: Waiting | Refused


@dataclass(frozen=True)
class _Written:
    current: Setting | NamedValue | None
    """The setting as it stood when the version was written, read in the transaction that wrote it."""
    stored: Setting | NamedValue
    route: Route
    at: datetime
    """The time the change was written at: a new version's stored time, and a resend's own."""


_log = logging.getLogger(__name__)

_RECORDED = {
    Route.DASHBOARD: Recorded.DASHBOARD,
    Route.GATE_CONFIRMATION: Recorded.OFFER_CONFIRMED,
    Route.GATE_REFUSAL: Recorded.PROMPT_REFUSED,
    Route.TIMER: Recorded.END_REACHED,
    Route.SETUP: Recorded.FIRST_DEFAULT,
    Route.UPDATE: Recorded.UPDATE,
}
"""Each route of project R-131 by the name the records give it (records R-102)."""

def store_setting_change(
    store: SettingsStore,
    records: Records,
    gate: Gate,
    clock: Callable[[], datetime],
    *,
    runs: Mapping[str, StartRun] | None = None,
) -> Chain[Proposed, Ended]:
    def check_fields(proposed: Proposed) -> Proposed | Refused:
        try:
            record_unrecorded(store, records)
        except Exception:  # noqa: BLE001 - left kept as unrecorded, for the next start
            _log.exception("the settings not yet recorded could not be recorded")
        try:
            check_change(proposed.change)
        except ChangeRefused as refused:
            return Refused(str(refused))
        if isinstance(proposed.change, NamedValue):
            # Judged as the route would store it, his source included (`as_made`).
            now = _current(store, proposed.change)
            made = as_made(
                proposed.change,
                now if isinstance(now, NamedValue) else None,
                proposed.route,
                clock(),
            )
            reason = store.named_refusal(made)
            if reason is not None:
                return Refused(reason)
        return proposed

    def refuse(refused: Refused) -> Refused:
        return refused

    def judge(proposed: Proposed) -> _Judged:
        at = clock()
        if isinstance(proposed.change, Setting) and proposed.route is not Route.TIMER:
            # The timer proposes the ends that need no prompt itself.
            record_ends_first(store, records, proposed.change.id, at)
        change, taken = _without_ended(store, proposed.change, at)
        proposed = Proposed(change, proposed.route)
        current = _current(store, change)
        if _nothing_left(taken, change, current):
            # Goes to `write`, which finds the same under its lock and tells him so.
            return _Judged(proposed, current, False, taken)
        return _Judged(proposed, current, _needs_prompt(current, change), taken)

    def build_prompt(
        judged: _Judged,
    ) -> NeedsConfirmation[Setting] | NeedsConfirmation[NamedValue]:
        return _marked(judged)

    def ask(
        marked: NeedsConfirmation[Setting] | NeedsConfirmation[NamedValue],
    ) -> Waiting:
        return gate.ask_setting(marked)

    def write(judged: _Judged) -> _Written | _Unwritten:
        """Writes the change where the setting still stands at the version `judge` read. The read,
        the check and the write are one transaction holding the store's write lock, so that no
        other process's write comes between them, to be overwritten and leave the wrong "before"
        recorded; such a write raises instead, and its own route sees this version when it runs
        again. Where the version changed, nothing is written: the change was built from a value
        that no longer stands, and writing it would undo the other change, as it would drop a part
        he confirmed meanwhile. It is judged again against the setting as it now stands and put
        to him again where that judgement asks; otherwise it is refused, for him to make again
        from the setting as it stands (E6.7 round 4, F1; round 3, item 7)."""
        route = judged.proposed.route
        stored: (
            Setting
            | NamedValue
            | NeedsConfirmation[Setting]
            | NeedsConfirmation[NamedValue]
            | None
        ) = None
        with store.writing():
            # The time and the ends are read under the lock, with the version, so that an end
            # stored before it is taken out of a change judged again below.
            at = clock()
            change, taken_now = _without_ended(store, judged.proposed.change, at)
            taken = judged.taken or taken_now
            current = _current(store, change)
            left = not _nothing_left(taken, change, current)
            if left and _version(current) == _version(judged.current):
                if isinstance(change, NamedValue):
                    stored = propose(store, change, route, at)
                else:
                    stored = propose(store, change, route, at)
                    if isinstance(stored, Setting) and _reaches_existing(current, stored, route):
                        store.mark_run_pending(stored, None)
        if _version(current) != _version(judged.current) and _digest_equal(current, change):
            # Another route made the setting what this change sets: nothing ended, and nothing is
            # left for him to make again (meta's review of 515b539e, item 2).
            return _Unwritten(Refused(_already_stands(change.id)))
        if not left:
            assert taken is not None
            return _Unwritten(Refused(_ended_before_stored(change.id, taken)))
        match stored:
            case None:
                _log.warning("%s changed while a change to it was being stored", change.id)
                again = _Judged(Proposed(change, route), current, _needs_prompt(current, change))
                if again.widens_gated:
                    return _Unwritten(gate.ask_setting(_marked(again)))
                return _Unwritten(
                    Refused(
                        f"{change.id} changed while this change was being stored, so it was not"
                        " stored: make it again from the setting as it now stands."
                    )
                )
            case NeedsConfirmation():  # Judged at this very version, so it cannot ask now.
                raise RuntimeError(f"{change.id} changed while it was being stored")
            case _:
                return _Written(current, stored, route, at)

    def apply_narrowing(written: _Written | _Unwritten) -> _Written | _Unwritten:
        """Nothing to do here: `deciding.cover_that_holds` reads, for each action, the setting as it
        stands and as it stood when the work was queued, so a narrowing holds at once and a widening
        only for work queued after it (deciding R-176, R-177)."""
        return written

    def record(written: _Written | _Unwritten) -> _Kept | _Unwritten:
        if isinstance(written, _Unwritten):
            return written
        if written.stored.version == _version(written.current):
            # Equal to the setting as it stood, so no version was written. Where the version in
            # force is still unrecorded, its own change is recorded first, against its own before,
            # since a record of no change cannot stand for it (review item 6). Either way the
            # resend has its own record, against the version in force, by its own route and at its
            # own time, and `Stored.work` is that record (E6.7 round 3, N2).
            _record_kept(store, records, written.stored)
            work = _record(
                records,
                written.current,
                written.stored,
                version=written.stored.version,
                route=_RECORDED[written.route],
                at=written.at,
                confirmed_by=None,
            )
        else:
            # At the time the version was stored, as the sweep records it, so that the two give
            # one record where they race (`Records.add_setting_changes`); against the version
            # stored just before it, as the sweep records it too (E6.7 round 4, F1).
            work = record_version(
                store,
                records,
                _before(store, written.stored),
                written.stored,
                route=_RECORDED[written.route],
                at=written.at,
                confirmed_by=None,
            )
        return _Kept(written, Stored(written.stored, work))

    def start_run(kept: _Kept | _Unwritten) -> Ended:
        if isinstance(kept, _Unwritten):
            return kept.ended
        start_pending_runs(store, runs)
        return kept.stored

    check_step = Step(
        "check_change_fields",
        "check the change against the fixed fields and what code reads",
        check_fields,
    )
    refuse_step = Step("refuse_setting_change", "refuse the change and say why", refuse)
    judge_step = Step(
        "judge_widening",
        "judge from the fields whether the change widens the setting",
        judge,
    )
    build_step = Step(
        "build_setting_prompt", "build FR-72's prompt from the fields", build_prompt
    )
    ask_step = Step("ask_to_confirm_setting", "ask_his_approval", ask, Kind.SUB_CHAIN)
    write_step = Step(
        "write_setting_version",
        "write the setting with a new version and its source",
        write,
    )
    narrowing_step = Step(
        "apply_narrowing_now",
        "apply a narrowing at once to work not yet done",
        apply_narrowing,
    )
    record_step = Step(
        "record_setting_change",
        "record the old and new values, when and by which route",
        record,
    )
    start_step = Step(
        "start_existing_items_run",
        "start the run over items already on his account where the setting reaches them",
        start_run,
    )
    fields_state = Branch(
        "fields_state",
        "can be stored?",
        (
            Case("no", lambda checked: isinstance(checked, Refused), refuse_step),
            Case("yes", lambda checked: isinstance(checked, Proposed), judge_step),
        ),
    )
    widening_state = Branch(
        "widening_state",
        "widens gated work done without asking?",
        (
            Case("yes", lambda judged: judged.widens_gated, build_step),
            Case("no", lambda judged: not judged.widens_gated, write_step),
        ),
    )
    return Chain(
        "store_setting_change",
        check_step,
        {
            check_step: fields_state,
            judge_step: widening_state,
            build_step: ask_step,
            write_step: narrowing_step,
            narrowing_step: record_step,
            record_step: start_step,
        },
    )


_NOT_STORED_KEY = "setting not stored: "
"""The start of the idempotency key of that record, which names his approval."""


def store_timer_changes(
    store: SettingsStore,
    records: Records,
    gate: Gate,
    clock: Callable[[], datetime],
    changes: tuple[Setting, ...],
    *,
    runs: Mapping[str, StartRun] | None = None,
) -> tuple[Ended, ...]:
    """Runs the chain on each change the timer found (`settings.ends`), by the timer's route, in
    order, and keeps each that ends at FR-72's prompt as asked (`LAPSE`), so that the timer does
    not put it to him again: `lapse_setting_end`'s store step, and a held return put to him again
    by `setting_answered`. `runs` starts the run over existing items of a version stored, as the
    chain's own `runs` does."""
    ended: list[Ended] = []
    for change in changes:
        result = run(
            store_setting_change(store, records, gate, clock, runs=runs),
            Proposed(change, Route.TIMER),
        )
        if isinstance(result, Waiting):
            store.record_asked(LAPSE, change, clock())
        ended.append(result)
    return tuple(ended)


def setting_answered(
    store: SettingsStore,
    records: Records,
    clock: Callable[[], datetime],
    *,
    gate: Gate | None = None,
    runs: Mapping[str, StartRun] | None = None,
) -> Callable[
    [NeedsConfirmation[Setting] | NeedsConfirmation[NamedValue], bool, int], None
]:
    """The step the gate runs when he answers FR-72's prompt (`Gate.on_setting_answer`): on his
    confirmation the change is stored and recorded naming his approval entry; on his refusal the
    setting stays as it was and the refusal is recorded by its own route (extension 4b), naming the
    entry of his answer too.

    A confirmation that finds the value changed since he was asked, by another route, stores
    nothing: what he confirmed was built from a value that no longer stands, and storing it would
    undo the other change. The change is put to him again through `gate`, judged against the value
    as it now stands: as FR-72's confirmation where it still widens, and as an offer where it no
    longer does. The core always passes the gate, and without one the change is only dropped.
    Where only the timer stored versions meanwhile and the change no longer widens, it is stored:
    the timer lapses only parts whose ends had passed, `_without_ended` drops such a part from the
    change only where the change carries it exactly as last held, and a part he gave a new end is
    stored with the end he was shown and confirmed; where the setting already stands as he
    confirmed it, or nothing of his change is left, nothing is stored and he is not asked again.

    A confirmation of a held return or lapse applies only while what it would store equals what
    the return or lapse gives now (`settings.changes.held_return_stands`). Where a later update's
    kept default has changed that since, nothing is stored, as for a value changed by another route, and the return
    to the default as it now stands is put to him again from the timer's own site
    (`settings.ends.setting_ends_reached`, `store_timer_changes`): held for his prompt, or stored
    where it needs none (R-165). Without a gate, the timer's next run does so.

    The gate may run it again with the same entry, after a raise or a stop (`gate.md`, "Order of
    steps", Step 2), so each of its three steps finds what an earlier run did under that entry and
    does nothing more:

    1. Store: where the settings store holds a version this entry confirmed, it is kept; otherwise
       the change is stored, marked with the entry in the same transaction. Only here is the
       version compared with the one he was asked about, so a change already in force is never put
       to him again, nor stored twice.
    2. Record: where the records hold a change of this setting naming the entry, it is kept;
       otherwise the change is recorded from the version step 1 stored and the one before it, at
       the time it was stored, not from the setting as it now stands. The version is then kept as
       recorded in the settings store.
    3. Start the run over existing items: step 1 keeps it as pending with the version, in the
       same transaction, and `start_pending_runs` starts it for the version in force and clears
       it. Where a later version replaced his, the run starts as that version stands, and not at
       all where it no longer reaches existing items, so a version that starts no run of its own,
       such as the timer's, does not lose his. A stop between the start and the clearing starts it
       again, which the starter, keyed by setting and version, takes as already started (B3;
       meta's review of E6.7 round 2)."""

    def answered(
        marked: NeedsConfirmation[Setting] | NeedsConfirmation[NamedValue],
        approved: bool,
        entry: int,
    ) -> None:
        recorded = _recorded(records, entry, marked.change)
        if not approved:
            if not recorded:
                at = clock()
                if isinstance(marked.change, Setting):
                    record_ends_first(store, records, marked.change.id, at)
                current = _current(store, marked.change)
                change, taken = _without_ended(store, marked.change, at)
                if _nothing_left(taken, change, current):
                    # He refused only what had already ended: no change of his to record.
                    _log.info("%s: a refusal of a change that had ended records nothing", change.id)
                    return
                _record(
                    records,
                    current,
                    change,
                    version=0 if current is None else current.version,
                    route=Recorded.PROMPT_REFUSED,
                    at=at,
                    confirmed_by=entry,
                )
            return
        stored = _confirmed(store, marked.change, entry)
        if stored is not None:
            old, at = _before(store, stored), _stored_at(store, stored)
        elif recorded:
            # An earlier run stored nothing new (the change equalled the setting) and recorded it.
            return
        else:
            at = clock()
            # Before the transaction, not inside it: the records are another store, and their write
            # would outlast a rollback. An end stored here is the timer's version: below, his change
            # is stored over it where it no longer widens, and put to him again where it does.
            if isinstance(marked.change, Setting):
                record_ends_first(store, records, marked.change.id, at)
            change, taken = _without_ended(store, marked.change, at)
            marked = _with_change(marked, change)
            # The read, the check and the write in one transaction, so that no write by another
            # route comes between them, to be overwritten and leave the wrong "before" recorded
            # (E6.7 round 3, item 7).
            try:
                with store.confirming(entry):
                    current = _current(store, marked.change)
                    outdated = not _return_stands(store, marked, current, at)
                    left = not outdated and not _nothing_left(taken, marked.change, current)
                    changed = left and _version(current) != _version(marked.current)
                    already = changed and _digest_equal(current, marked.change)
                    if already:
                        changed = False
                        left = False
                    elif (
                        changed
                        and _only_timer_since(store, marked, current)
                        and not _needs_prompt(current, marked.change)
                    ):
                        # Only the timer stored versions meanwhile. It lapses only parts whose ends
                        # had passed, and `_without_ended` drops a part from his change only where
                        # the change carries it exactly as last held, so a part he gave a new end
                        # is kept with that end. His change no longer widens, so it is not put to
                        # him again (meta's review of 515b539e, item 2; of e6.7-lows, item 1).
                        marked = _with_current(marked, current)
                        changed = False
                    if left and not changed:
                        stored = _confirm(store, marked, at)
                        if isinstance(stored, Setting) and _reaches_existing(
                            current, stored, marked.route
                        ):
                            store.mark_run_pending(stored, entry)
            except NamedValueRefused as refused:
                # Another route stored a word meanwhile that his named value would now equal, so
                # the store refuses it and the transaction is rolled back: nothing is stored, and
                # nothing is raised to the gate (lane-k's merge review, finding 1). His approval
                # is not left looking carried out: the work is recorded as not done under it, with
                # the store's reason, once though the gate runs this step again (the premerge
                # review, medium).
                _log.warning("%s: the store refused his confirmed value: %s", change.id, refused)
                key = f"{_NOT_STORED_KEY}{approval(entry)}"
                if records.not_done_work(key) is None:
                    records.add_not_done(
                        WorkEntry(at, SETTING_CHANGE, approval(entry), key=key), str(refused)
                    )
                return
            if outdated:
                # A held return or lapse that no longer stands: a later update's kept default has
                # replaced the default it was built from, so storing it would put the older
                # update's value in force (R-165), or he changed the setting himself since, so it
                # would undo his change. Nothing is stored, and the return or lapse as it now
                # stands, from the timer's own site, is put to him again, held for his prompt or
                # stored where it needs none; where his own change leaves none, nothing is asked
                # (the second review of Q-187 to Q-189, item 1). Without a gate the timer's next
                # run does it.
                _log.warning(
                    "%s: the return he was asked to confirm no longer stands, since the setting or"
                    " its default changed; nothing stored, and any return that stands now is put"
                    " to him again",
                    marked.change.id,
                )
                if gate is not None:
                    found = setting_ends_reached(store, marked.change.id, at)
                    store_timer_changes(
                        store,
                        records,
                        gate,
                        clock,
                        tuple(c for c in found if not store.asked_before(LAPSE, c)),
                        runs=runs,
                    )
                return
            if not left:
                # What he confirmed had ended before his answer, or the setting meanwhile came to
                # stand as he confirmed it, and nothing of his change is left: nothing is stored or
                # recorded, and he is not asked again (meta's note of 2026-12-22 1658; review of
                # 515b539e, item 2).
                _log.info("%s: a confirmation with nothing of it left stores nothing", change.id)
                return
            if changed:
                _log.warning(
                    "%s changed while he was asked to confirm it; put to him again",
                    marked.change.id,
                )
                # Another route changed the setting, and storing his change would undo that; or
                # only the timer did, and his change still widens the setting as it now stands. It
                # is put to him again, judged against the setting as it now stands: as FR-72's
                # confirmation where it still widens, and as an offer where it no longer does
                # (meta's reviews of 515b539e, item 2, and of b0f4f95b, high 2; lane-k's round 6
                # probe).
                if gate is not None:
                    gate.ask_setting(
                        _marked(
                            _Judged(Proposed(marked.change, marked.route), current, True)
                        )
                    )
                return
            assert stored is not None
            old = current
            if stored.version == _version(old):
                # Nothing new was stored. Where the version in force is unrecorded, its own change
                # is recorded first, as the chain's resend does, since the record of no change
                # below cannot stand for it (E6.7 round 4, F4's kind).
                _record_kept(store, records, stored)
        # Finds the record where an earlier run made it, and keeps the version as recorded.
        record_version(
            store,
            records,
            old,
            stored,
            route=_RECORDED[marked.route],
            at=at,
            confirmed_by=entry,
        )
        start_pending_runs(store, runs)

    return answered


def record_version(
    store: SettingsStore,
    records: Records,
    old: Setting | NamedValue | None,
    stored: Setting | NamedValue,
    *,
    route: Recorded,
    at: datetime,
    confirmed_by: int | None,
) -> int:
    """Records a version the settings store holds, against `old`, the one before it, then keeps it
    as recorded there (records R-102). Where the records already hold that version naming the same
    answer, as after a stop between the records' commit and the mark, nothing more is recorded.
    Returns the first work entry that records it."""
    found = records.setting_version_works(
        stored.id,
        stored.version,
        named_value=isinstance(stored, NamedValue),
        confirmed_by=confirmed_by,
    )
    work = found[0] if found else _record(
        records, old, stored, version=stored.version, route=route, at=at, confirmed_by=confirmed_by
    )
    store.mark_recorded(stored)
    return work


def record_ends_first(
    store: SettingsStore, records: Records, setting_id: str, at: datetime
) -> None:
    """Writes the ends of the setting that need no prompt, reached by `at`, as a version by the
    timer's route, and records it, so that a change is then judged and recorded against a stored
    version that holds them and a lapse is not recorded as his change or an update's (meta's
    reviews of d53ea50 and da0ec72, item 1). Every route that judges or records a change of a
    setting calls it before it reads: this chain's `judge`, `setting_answered`, `offer_setting`'s
    check, and `confirm_after_update`'s update and answer. The dashboard calls the store's
    `record_ends` itself, before its version check. A setting whose own end is reached with no
    default to return to writes nothing here, and `_current` reads it as no setting."""
    try:
        if store.record_ends(setting_id, at):
            record_unrecorded(store, records)
    except UnknownSetting:
        pass


def record_unrecorded(store: SettingsStore, records: Records) -> None:
    """Records each version the settings store keeps as not yet recorded, against the version
    before it, at the time and by the route it was stored, naming the answer that confirmed it
    where one did. A confirmed version is recorded here too, not left to the gate's re-run of the
    answer's handler, since the gate's `answers` row that would re-run it can go (its store
    deleted, or the answer no longer parsing). The handler's re-run then finds the record naming
    its entry and records nothing more (E6.7, review item 5).

    Each version is read and recorded in a turn of its own: one whose body no longer parses, or
    whose record raises, is logged and stays kept as unrecorded for the next run, and the versions
    after it are still recorded (E6.7 round 3, N3; round 4, F2)."""
    for named_value, value_id, version in store.unrecorded_versions():
        try:
            # Read in its own turn, so that a body that no longer parses stops only its version
            # (E6.7 round 4, F2).
            stored: Setting | NamedValue = (
                store.named_at_version(value_id, version)
                if named_value
                else store.at_version(value_id, version)
            )
            _record_kept(store, records, stored)
        except Exception:  # noqa: BLE001 - kept as unrecorded, for the next run
            _log.exception(
                "%s version %s could not be recorded; it stays kept as unrecorded",
                value_id,
                version,
            )


def _record_kept(
    store: SettingsStore, records: Records, stored: Setting | NamedValue
) -> int | None:
    """Records `stored` as `record_unrecorded` does, where the settings store keeps it as not yet
    recorded, and returns its first work entry; None where it is kept as recorded. His answer to
    an update's prompt is stored by the route "gate confirmation" and recorded, as
    `confirm_after_update.update_answered` records it, by the route "update"."""
    found = store.unrecorded_version(stored)
    if found is None:
        return None
    confirmed_by, update_answer = found
    route, at = _stored_route(store, stored)
    recorded = (
        Recorded.UPDATE
        if update_answer and route is Route.GATE_CONFIRMATION
        else _RECORDED[route]
    )
    return record_version(
        store,
        records,
        _before(store, stored),
        stored,
        route=recorded,
        at=at,
        confirmed_by=confirmed_by,
    )


def _stored_route(store: SettingsStore, stored: Setting | NamedValue) -> tuple[Route, datetime]:
    if isinstance(stored, NamedValue):
        return store.named_stored(stored.id, stored.version)
    return store.stored(stored.id, stored.version)


def _recorded(records: Records, entry: int, change: Setting | NamedValue) -> bool:
    """Whether the records hold a change of this setting or named value naming approval entry
    `entry`. `_record` writes all of one change's entries in one transaction, so one is enough."""
    named_value = isinstance(change, NamedValue)
    return any(
        c.setting == change.id and c.named_value == named_value
        for c in records.setting_changes_confirmed_by(entry)
    )


def _confirmed(
    store: SettingsStore, change: Setting | NamedValue, entry: int
) -> Setting | NamedValue | None:
    """The version of this setting or named value that approval entry `entry` confirmed, or None."""
    if isinstance(change, NamedValue):
        return store.named_confirmed(change.id, entry)
    return store.confirmed(change.id, entry)


def _before(
    store: SettingsStore, stored: Setting | NamedValue
) -> Setting | NamedValue | None:
    """The version stored just before `stored`, or None for a first version."""
    if stored.version == 1:
        return None
    if isinstance(stored, NamedValue):
        return store.named_at_version(stored.id, stored.version - 1)
    return store.at_version(stored.id, stored.version - 1)


def _stored_at(store: SettingsStore, stored: Setting | NamedValue) -> datetime:
    return _stored_route(store, stored)[1]


def start_pending_runs(store: SettingsStore, runs: Mapping[str, StartRun] | None) -> None:
    """Starts the runs over existing items the settings store keeps as pending (assistant R-235),
    one per setting, then clears that setting's marks. The run is started once, for the version of
    the setting in force, given the entry of the mark for that version where there is one and None
    otherwise, so that a run is tied to his answer to the version that stands even where older
    versions are pending too (meta's review of e6.7-after, high 1). Where the version in force no
    longer reaches existing items, or the setting has none, nothing starts and the marks are
    cleared. Only marks up to the version read are cleared, so a mark written meanwhile for a later
    version waits for the next sweep. A run whose setting has no starter in `runs` stays pending. A
    starter that raises is logged and its marks stay, for the next sweep (medium 2); a setting that
    cannot be read likewise.

    Each setting's version in force is read before its marks: a version and its mark commit in one
    transaction, so the mark of the version read is among the marks read after it, though a later
    version commits between the two reads (meta's review of e6.7-after round 2, high 1)."""
    for setting_id in dict.fromkeys(setting for setting, _, _ in store.pending_runs()):
        start = (runs or {}).get(setting_id)
        if start is None:
            continue
        try:
            current: Setting | None = store.current(setting_id)
        except UnknownSetting:
            current = None
        except Exception:  # noqa: BLE001 - kept as pending, for the next sweep
            _log.exception("%s could not be read; its run over existing items waits", setting_id)
            continue
        pending = {
            version: entry
            for setting, version, entry in store.pending_runs()
            if setting == setting_id
        }
        if not pending:
            continue
        if current is not None and current.reach is Reach.EXISTING_TOO:
            try:
                start(current, pending.get(current.version))
            except Exception:  # noqa: BLE001 - kept as pending, for the next sweep
                _log.exception("the run over existing items for %s did not start", setting_id)
                continue
        upto = max(pending) if current is None else current.version
        for version in pending:
            if version <= upto:
                store.clear_run_pending(setting_id, version)


def _reaches_existing(
    old: Setting | NamedValue | None, stored: Setting | NamedValue, route: Route
) -> bool:
    """Whether storing `stored` over `old` by `route` starts a run over items already on his
    account. A part's lapse by timer only narrows, so it has nothing new to apply. A return to the
    default when the setting's own end is reached is the timer's too, but the default can reach
    existing items where his version did not, so it gets its run like any other version (meta's
    round 2 on e6.7-after, ruling 3); `SettingsStore.record_ends` marks the returns it stores."""
    return (
        isinstance(stored, Setting)
        and stored.version != _version(old)
        and stored.reach is Reach.EXISTING_TOO
        and (route is not Route.TIMER or _is_return(old, stored))
    )


def _is_return(old: Setting | NamedValue | None, stored: Setting) -> bool:
    """Whether the timer's `stored` is the setting's return to its default: `old` held an own end,
    which a read applies (`ended`) or holds as stored while the return waits on his prompt, and
    `stored` has none. A part's lapse keeps the setting's own end, so it is not a return."""
    return (
        isinstance(old, Setting)
        and (old.ended or old.end is not None)
        and stored.end is None
    )


def _return_stands(
    store: SettingsStore,
    marked: NeedsConfirmation[Setting] | NeedsConfirmation[NamedValue],
    current: Setting | NamedValue | None,
    at: datetime,
) -> bool:
    """Whether a held return or lapse still stands at `at` (`settings.changes.held_return_stands`):
    judged against the change the timer's own site gives now for the setting's latest stored
    version (`settings.ends.setting_ends_reached`), its last, the one that can wait on his prompt.
    A change by any route but the timer's is no return or lapse and stands."""
    if marked.route is not Route.TIMER or not isinstance(marked.change, Setting):
        return True
    assert isinstance(marked.current, Setting)
    found = setting_ends_reached(store, marked.change.id, at) if current is not None else ()
    held = NeedsConfirmation(marked.change, marked.route, marked.current, marked.added)
    return held_return_stands(held, found[-1] if found else None)


def _version(value: Setting | NamedValue | None) -> int:
    return 0 if value is None else value.version


def _confirm(
    store: SettingsStore,
    marked: NeedsConfirmation[Setting] | NeedsConfirmation[NamedValue],
    at: datetime,
) -> Setting | NamedValue:
    if isinstance(marked.change, NamedValue):
        assert marked.current is None or isinstance(marked.current, NamedValue)
        return confirm(
            store,
            NeedsConfirmation(
                marked.change, marked.route, marked.current, marked.added
            ),
            at,
        )
    assert marked.current is None or isinstance(marked.current, Setting)
    return confirm(
        store,
        NeedsConfirmation(marked.change, marked.route, marked.current, marked.added),
        at,
    )


def _only_timer_since(
    store: SettingsStore,
    marked: NeedsConfirmation[Setting] | NeedsConfirmation[NamedValue],
    current: Setting | NamedValue | None,
) -> bool:
    """Whether every version of the setting stored after the one he was asked about was the
    timer's. The timer only lapses parts whose ends had passed: `_without_ended` drops such a part
    from his change where it carries the part exactly as last held, and keeps one he gave a new end,
    which he was shown and confirmed."""
    if not isinstance(current, Setting) or marked.current is None:
        return False
    return all(
        store.stored(current.id, version)[0] is Route.TIMER
        for version in range(marked.current.version + 1, current.version + 1)
    )


def _with_current(
    marked: NeedsConfirmation[Setting] | NeedsConfirmation[NamedValue],
    current: Setting | NamedValue | None,
) -> NeedsConfirmation[Setting] | NeedsConfirmation[NamedValue]:
    """`marked` judged against the setting as it now stands, so that `confirm` stores it there."""
    assert isinstance(marked.change, Setting) and isinstance(current, Setting)
    return NeedsConfirmation(marked.change, marked.route, current, marked.added)


def _current(
    store: SettingsStore, change: Setting | NamedValue
) -> Setting | NamedValue | None:
    """The setting as a read gives it, with the ends that need no prompt applied. A change is still
    judged and recorded against the version as stored (meta's ruling of 2026-12-22): every route
    that reads it to judge or record a change calls `record_ends_first` before, except the timer,
    whose proposal is that write; and an end that needs a prompt is held, so the read gives the
    stored version (`test_a_lapse_beside_one_held_is_judged_against_the_version_as_stored`,
    `test_a_change_after_an_end_that_needs_no_prompt_records_the_end_first`)."""
    try:
        if isinstance(change, NamedValue):
            return store.named(change.id)
        return store.current(change.id)
    except UnknownSetting:
        return None


def _without_ended(
    store: SettingsStore, change: Setting | NamedValue, at: datetime
) -> tuple[Setting | NamedValue, _TakenOut | None]:
    """The change as every read would give it once stored (`SettingsStore.ends_taken_out`): without
    its parts whose end is reached by `at` and whose lapse needs no prompt, and, where its own end
    is reached and its return needs no prompt, at the default that end returns it to; and its own
    end where that was taken out, else None. A change built before such an end was reached, and
    stored, put to him again or recorded as refused after it, would otherwise hold the ended part
    or end: shown to him with an end already passed, stored and recorded as his, and its end
    recorded a second time (meta's review of 4f24ac3c, item 1, and note of 2026-12-22 1658). The
    rest of the change stands, so what else he asked for is not lost, as it would be were the
    change refused. Returns what was taken out, None where nothing was. A named value has no ends
    and is returned as it is."""
    if isinstance(change, Setting):
        lapsed, ended = store.ends_taken_out(change, at)
        if fields_digest(lapsed) == fields_digest(change):
            return change, None
        return lapsed, _TakenOut(change.end if ended else None)
    return change, None


@dataclass(frozen=True)
class _TakenOut:
    """Something of a change had ended and was taken out (`_without_ended`)."""

    own_end: datetime | None
    """The change's own end, where the setting's return was taken out with it."""


def _nothing_left(
    taken: _TakenOut | None,
    change: Setting | NamedValue,
    current: Setting | NamedValue | None,
) -> bool:
    """Whether something ended was taken out of the change and what is left of it is the setting as
    it stands: then nothing of his change is left to store, ask about or record (meta's note of
    2026-12-22 1658 and review of e929663b, item 2). A change equal to the setting for any other
    reason is still stored and recorded as a resend."""
    return (
        taken is not None
        and current is not None
        and fields_digest(current) == fields_digest(change)
    )


def _digest_equal(current: Setting | NamedValue | None, change: Setting | NamedValue) -> bool:
    return current is not None and fields_digest(current) == fields_digest(change)


def _already_stands(setting_id: str) -> str:
    return f"{setting_id} already stands as this change would set it, so nothing was changed."


def _ended_before_stored(setting_id: str, taken: _TakenOut) -> str:
    if taken.own_end is not None:
        return (
            f"This change to {setting_id} was to end at"
            f" {moment(taken.own_end)}, which has passed, so it ended before"
            " it could be stored and nothing was changed."
        )
    return (
        f"What this change to {setting_id} would add had ended before it could be stored, so"
        " nothing was changed."
    )


def _with_change(
    marked: NeedsConfirmation[Setting] | NeedsConfirmation[NamedValue],
    change: Setting | NamedValue,
) -> NeedsConfirmation[Setting] | NeedsConfirmation[NamedValue]:
    """`marked` holding `change`, the same change with its ended parts taken out (`_without_ended`):
    the added lines are his prompt's, and what is stored is checked against the store again."""
    if change == marked.change:
        return marked
    if isinstance(change, NamedValue):
        assert marked.current is None or isinstance(marked.current, NamedValue)
        return NeedsConfirmation(change, marked.route, marked.current, marked.added)
    assert marked.current is None or isinstance(marked.current, Setting)
    return NeedsConfirmation(change, marked.route, marked.current, marked.added)


def _needs_prompt(
    current: Setting | NamedValue | None, change: Setting | NamedValue
) -> bool:
    if isinstance(change, NamedValue):
        assert current is None or isinstance(current, NamedValue)
        return needs_prompt(current, change)
    assert current is None or isinstance(current, Setting)
    return needs_prompt(current, change)


def _marked(
    judged: _Judged,
) -> NeedsConfirmation[Setting] | NeedsConfirmation[NamedValue]:
    change, current, route = (
        judged.proposed.change,
        judged.current,
        judged.proposed.route,
    )
    if isinstance(change, NamedValue):
        assert current is None or isinstance(current, NamedValue)
        return NeedsConfirmation(change, route, current, widenings(current, change))
    assert current is None or isinstance(current, Setting)
    return NeedsConfirmation(change, route, current, widenings(current, change))


def _record(
    records: Records,
    old: Setting | NamedValue | None,
    new: Setting | NamedValue,
    *,
    version: int,
    route: Recorded,
    at: datetime,
    confirmed_by: int | None,
) -> int:
    """Records one entry for the setting's own fields or the named value, where they changed or the
    setting is new, and one for each part that was added, changed or removed (records R-102). Where
    nothing differs, as for a change only of where a value came from, the setting's own entry is
    kept so that the change is recorded. Returns the first entry's number."""
    entries: list[SettingChange] = []

    def entry(
        old_text: str | None, new_text: str | None, part: str | None = None
    ) -> SettingChange:
        return SettingChange(
            time=at,
            setting=new.id,
            version=version,
            old=old_text,
            new=new_text,
            route=route,
            part=part,
            named_value=isinstance(new, NamedValue),
            confirmed_by=confirmed_by,
        )

    old_own, new_own = _own_body(old), value_to_body(new)
    new_own.pop("parts", None)
    new_own.pop("removed", None)
    own = entry(_text(old_own), _text(new_own))
    if old_own is None or _differs(old_own, new_own):
        entries.append(own)
    old_parts, new_parts = _part_bodies(old), _part_bodies(new)
    for part_id in dict.fromkeys([*old_parts, *new_parts]):
        before, after = old_parts.get(part_id), new_parts.get(part_id)
        if before is None or after is None or _differs(before, after):
            entries.append(entry(_text(before), _text(after), part_id))
    # One transaction, so that a step run again finds all of what one answer changed or none.
    return records.add_setting_changes(entries or [own])[0]


def _own_body(value: Setting | NamedValue | None) -> dict[str, Any] | None:
    if value is None:
        return None
    body = value_to_body(value)
    body.pop("parts", None)
    # A removal is recorded by the part's own entry, the part gone (the review of
    # lane-i/removed-parts, F2).
    body.pop("removed", None)
    return body


def _part_bodies(value: Setting | NamedValue | None) -> dict[str, dict[str, Any]]:
    if not isinstance(value, Setting):
        return {}
    return {part["id"]: part for part in value_to_body(value)["parts"]}


def _differs(old: dict[str, Any], new: dict[str, Any]) -> bool:
    """Whether the values differ, apart from the version and where the value came from."""

    def kept(body: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in body.items() if k not in ("version", "source")}

    return kept(old) != kept(new)


def _text(body: dict[str, Any] | None) -> str | None:
    return None if body is None else json.dumps(body, sort_keys=True)
