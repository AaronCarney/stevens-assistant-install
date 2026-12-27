"""`confirm_after_update`, FR-72's prompt after an update of the product (Stevens project,
`docs/design/chains/setting-changes.md`, "`confirm_after_update`"; confirmation R-151 to R-153).

- Step 1, `update_changes_default`, and step 3, `compare_before_after`, are `settings.update`'s
  `apply_update`, which `run_update` runs: it records each setting and named value the update wrote,
  by the records route "update", and hands each prompt the update brings to the gate to keep. The
  update commits before its records, so a version whose record raised stays kept as unrecorded in
  the settings store, and `store_setting_change.record_unrecorded` records it: at the next run of
  that chain, at the core's start or in its minute loop.
- Step 2, `first_action_held`, is the gate's: `Gate.authorise` holds a call `deciding` rules held
  on the kept prompt whose members include its setting or part, and opens that prompt the first
  time one of them would act.
- Step 4, `store_this_change`, is `update_answered`, which the gate runs when he answers: it stores
  his answer with `answer_update_prompt` and records each change it made, naming his answer's
  approval entry. The update's changes are stored by the update step, not by `store_setting_change`,
  so this step records as that sub-chain's `setting_answered` does without running its chain.
- Step 5, `release_held_items`, is the gate's again: once `update_answered` has run, the gate rules
  each held call again on the settings as his answer left them, carries out each one his
  confirmation's member now does without asking, and puts each other one to him alone.

The gate runs `update_answered` outside its own transactions, and runs it again with the same entry
where a run raised or the process stopped before the gate finished his answer.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime

from stevens_assistant.chains.store_setting_change import record_ends_first, record_version
from stevens_assistant.gate import Gate
from stevens_assistant.records import Records
from stevens_assistant.records import Route as Recorded
from stevens_assistant.settings.first_defaults import load_named_values, load_settings
from stevens_assistant.settings.records import NamedValue, Reach, Setting
from stevens_assistant.settings.store import SettingsStore, UnknownSetting
from stevens_assistant.settings.update import (
    Member,
    Update,
    UpdateAsk,
    UpdatePrompt,
    answer_update_prompt,
    apply_update,
    update_ask,
    update_from_package,
)

__all__ = ["run_update", "settings_update_step", "update_answered"]

type _Value = Setting | NamedValue


def run_update(
    store: SettingsStore, records: Records, gate: Gate, update: Update, at: datetime
) -> tuple[UpdatePrompt, ...]:
    """Steps 1 and 3: runs the update step, gives each prompt it brings to the gate to keep until he
    answers, and records each setting and named value it wrote by the route "update". Returns the
    prompts.

    The prompts are kept before the records, so that a record that raises cannot leave a waiting
    member with no prompt to ask him by (E6.7, review item 8). A record that raises is raised to
    the caller, its version and any later one staying kept as unrecorded for
    `store_setting_change.record_unrecorded`."""
    keys = [(s.id, False) for s in update.settings] + [(v.id, True) for v in update.named_values]
    for setting in update.settings:
        record_ends_first(store, records, setting.id, at)
    before = {key: _read(store, *key) for key in keys}
    with store.together():
        prompts = apply_update(store, update, at)
        _keep_runs_owed(store, before, None)
    for prompt in prompts:
        gate.keep_update_prompt(update_ask(store, prompt))
    for key in keys:
        old, new = before[key], _read(store, *key)
        if new is not None and (old is None or new.version != old.version):
            # Kept as recorded once it is. Where this raises, `apply_update` has committed and its
            # prompts are kept: the version stays kept as unrecorded, for `record_unrecorded`.
            record_version(
                store, records, old, new, route=Recorded.UPDATE, at=at, confirmed_by=None
            )
    return prompts


def update_answered(
    store: SettingsStore, records: Records, clock: Callable[[], datetime]
) -> Callable[[UpdateAsk, bool, int], frozenset[Member]]:
    """Step 4, the step the gate runs when he answers an update's prompt (`Gate.on_update_answer`):
    his answer is stored, and each change it made recorded naming his answer's approval entry, a
    confirmation by the route "update" and a refusal as "prompt refused". Returns the members his
    answer reached, for the gate to release the held calls by (step 5).

    Each setting the prompt names, and the named value of a raised limit's prompt, is answered in a
    turn of its own, by two steps each safe to run twice with the same entry (`gate.md`, "Order of
    steps", Step 2), so a raise or a stop between settings leaves each wholly done or found and
    finished on the next run:

    1. Store: where the settings store holds a version of it this entry confirmed, it is kept, and
       the members it reached are read from how that version differs from the one before it;
       otherwise his answer is stored for its members alone, marked with the entry in the same
       transaction, and the members it reached are those `answer_update_prompt` returns.
    2. Record: where the records hold that version naming the entry, it is kept; otherwise the
       version step 1 stored is recorded, against the one before it, at the time it was stored.
       Either way it is then kept as recorded in the settings store.

    Run again, it so returns every setting's members his answer reached, not only the first's."""

    def answered(ask: UpdateAsk, approved: bool, entry: int) -> frozenset[Member]:
        prompt = ask.prompt
        route = Recorded.UPDATE if approved else Recorded.PROMPT_REFUSED
        reached: set[Member] = set()
        for one in _turns(prompt):
            value_id = one.members[0].setting_id
            named = one.named is not None
            stored = _confirmed(store, value_id, named, entry)
            if stored is not None:
                reached |= _reached_by(store, one, stored)
            else:
                at = clock()
                if not named:
                    # Before the transaction: the records' write would outlast a rollback.
                    record_ends_first(store, records, value_id, at)
                key = (value_id, named)
                was = {key: _read(store, *key)}
                with store.confirming(entry, update_answer=True):
                    reached |= answer_update_prompt(store, one, approved=approved, at=at)
                    _keep_runs_owed(store, was, entry)
                stored = _confirmed(store, value_id, named, entry)
            if stored is None:
                continue
            # Records nothing where an earlier run recorded it naming the entry.
            record_version(
                store,
                records,
                _before(store, stored),
                stored,
                route=route,
                at=_stored_at(store, stored),
                confirmed_by=entry,
            )
        return frozenset(reached)

    return answered


def _keep_runs_owed(
    store: SettingsStore, before: dict[tuple[str, bool], _Value | None], entry: int | None
) -> None:
    """Keeps as pending the run over existing items owed by each setting stored since `before`
    whose new version reaches them, in the transaction that stored it, so that a stop before the
    run starts cannot lose it; `start_pending_runs` starts it (meta's review of e6.7-after, medium
    3: every stored version that reaches existing items gets its run, whatever path stored it)."""
    for (value_id, named), old in before.items():
        if named:
            continue
        new = _read(store, value_id, named)
        if (
            isinstance(new, Setting)
            and new.version != (0 if old is None else old.version)
            and new.reach is Reach.EXISTING_TOO
        ):
            store.mark_run_pending(new, entry)


def _turns(prompt: UpdatePrompt) -> list[UpdatePrompt]:
    """The prompt as one prompt for each setting it names, each with that setting's members and
    what the prompt showed of them; a raised named value's prompt is one turn already."""
    if prompt.named is not None:
        return [prompt]
    shown = dict(zip(prompt.members, prompt.shown, strict=False))
    turns: list[UpdatePrompt] = []
    for setting_id in dict.fromkeys(m.setting_id for m in prompt.members):
        members = tuple(m for m in prompt.members if m.setting_id == setting_id)
        turns.append(
            replace(
                prompt,
                members=members,
                shown=tuple(shown[m] for m in members if m in shown),
            )
        )
    return turns


def _reached_by(store: SettingsStore, one: UpdatePrompt, stored: _Value) -> set[Member]:
    """The members of `one` that the version his answer stored changed: a confirmation clears a
    member's waiting mark or removes the part, and a refusal sets its level and source, so a
    member his answer did not reach is the same in the version before."""
    if isinstance(stored, NamedValue):
        return set(one.members)
    before = _before(store, stored)
    assert before is None or isinstance(before, Setting)
    old_parts = {} if before is None else {p.id: replace(p, version=0) for p in before.parts}
    new_parts = {p.id: replace(p, version=0) for p in stored.parts}

    def own(setting: Setting | None) -> Setting | None:
        return None if setting is None else replace(setting, version=0, parts=())

    found: set[Member] = set()
    for member in one.members:
        if member.part_id is None:
            if own(before) != own(stored):
                found.add(member)
        elif old_parts.get(member.part_id) != new_parts.get(member.part_id):
            found.add(member)
    return found


def _confirmed(store: SettingsStore, value_id: str, named: bool, entry: int) -> _Value | None:
    return store.named_confirmed(value_id, entry) if named else store.confirmed(value_id, entry)


def _before(store: SettingsStore, stored: _Value) -> _Value | None:
    if stored.version == 1:
        return None
    if isinstance(stored, NamedValue):
        return store.named_at_version(stored.id, stored.version - 1)
    return store.at_version(stored.id, stored.version - 1)


def _stored_at(store: SettingsStore, stored: _Value) -> datetime:
    if isinstance(stored, NamedValue):
        return store.named_stored(stored.id, stored.version)[1]
    return store.stored(stored.id, stored.version)[1]


def _read(store: SettingsStore, value_id: str, named: bool) -> _Value | None:
    try:
        return store.named(value_id) if named else store.current(value_id)
    except UnknownSetting:
        return None



def _packaged() -> tuple[list[Setting], list[NamedValue]]:
    return load_settings(), load_named_values()


def settings_update_step(
    store: SettingsStore,
    records: Records,
    gate: Gate,
    clock: Callable[[], datetime],
    *,
    package: Callable[[], tuple[list[Setting], list[NamedValue]]] = _packaged,
) -> Callable[[str], None]:
    """The `update_settings` the core passes to `start_core` (`docs/design/chains/start-core.md`,
    step 3): called with the commit `setup\\update.json` names as `to`, it builds the update from
    the packaged defaults that differ from the stored ones (`update_from_package`; settings
    decisions 2026-12-22-2), leaving out a stricter part whose removal prompt the gate still keeps
    (`Gate.kept_removals`; Q-194), and runs steps 1 and 3 with `run_update`. `package` gives the
    updated product's appendix data: the installed package's, but for a test. A raise reaches
    `start_core`, which keeps the mark, so the next start runs it again; run again, the update
    finds nothing left to change."""

    def step(to: str) -> None:
        settings, named = package()
        update = update_from_package(
            store, to, settings, named, removals_asked=gate.kept_removals()
        )
        run_update(store, records, gate, update, clock())

    return step
