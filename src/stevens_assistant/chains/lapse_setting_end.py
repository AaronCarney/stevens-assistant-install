"""`lapse_setting_end`, what an end he gave does when it is reached (Stevens project,
`docs/design/chains/setting-changes.md`; settings R-162): the part lapses, or the setting returns to
its default. The timer that fires it is `edge_triggers`'.

A return that widens gated work done without asking ends at the gate's `Waiting` like any other
change (confirmation R-151), and is stored once he answers, by
`store_setting_change.setting_answered`. A lapse that waited is asked once: after he refuses it, the
timer does not propose it again, and what he kept stays until he changes the setting himself.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime

from stevens_assistant.chains import Chain, Kind, Step
from stevens_assistant.chains.store_setting_change import (
    LAPSE,
    Ended,
    StartRun,
    store_timer_changes,
)
from stevens_assistant.gate import Gate
from stevens_assistant.records import Records
from stevens_assistant.settings.ends import ends_reached
from stevens_assistant.settings.records import Setting
from stevens_assistant.settings.store import SettingsStore

__all__ = ["LAPSE", "lapse_setting_end"]


def lapse_setting_end(
    store: SettingsStore,
    records: Records,
    gate: Gate,
    clock: Callable[[], datetime],
    *,
    runs: Mapping[str, StartRun] | None = None,
) -> Chain[datetime, tuple[Ended, ...]]:
    """Takes the time the timer fires, and returns how each change ended, in the order of the
    settings' IDs. A change he was asked about before is left out. `runs` starts the run over
    existing items of a return to a default that reaches them, as `store_setting_change` does;
    without it the run is kept pending for `start_pending_runs`."""

    def find(now: datetime) -> tuple[Setting, ...]:
        return tuple(
            c for c in ends_reached(store, now) if not store.asked_before(LAPSE, c)
        )

    def store_changes(changes: tuple[Setting, ...]) -> tuple[Ended, ...]:
        return store_timer_changes(store, records, gate, clock, changes, runs=runs)

    end_step = Step("end_reached", "settings timer finds an end reached", find)
    store_step = Step(
        "store_this_change", "store_setting_change", store_changes, Kind.SUB_CHAIN
    )
    return Chain("lapse_setting_end", end_step, {end_step: store_step})
