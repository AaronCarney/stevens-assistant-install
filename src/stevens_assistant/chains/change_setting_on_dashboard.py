"""`change_setting_on_dashboard`, the route of a change he makes with the dashboard's settings
controls (Stevens project, `docs/design/chains/setting-changes.md`; dashboard FR-66, CH-11). No model
takes part. The controls that start it are E7.5's.

A change that widens gated work done without asking ends here at the gate's `Waiting`, and is stored
once he answers, by `store_setting_change.setting_answered`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime

from stevens_assistant.chains import Chain, Kind, Step, run
from stevens_assistant.chains.store_setting_change import (
    Ended,
    Proposed,
    StartRun,
    store_setting_change,
)
from stevens_assistant.gate import Gate
from stevens_assistant.records import Records
from stevens_assistant.settings.records import NamedValue, Route, Setting
from stevens_assistant.settings.store import SettingsStore

__all__ = ["change_setting_on_dashboard"]


def change_setting_on_dashboard(
    store: SettingsStore,
    records: Records,
    gate: Gate,
    clock: Callable[[], datetime],
    *,
    runs: Mapping[str, StartRun] | None = None,
) -> Chain[Setting | NamedValue, Ended]:
    """`runs` is passed to `store_setting_change`: a setting's ID to the function that starts its
    run over items already on his account."""

    def take(change: Setting | NamedValue) -> Proposed:
        return Proposed(change, Route.DASHBOARD)

    def store_change(proposed: Proposed) -> Ended:
        return run(
            store_setting_change(store, records, gate, clock, runs=runs), proposed
        )

    take_step = Step(
        "dashboard_control_used",
        "take the change from the dashboard's settings control",
        take,
    )
    store_step = Step(
        "store_this_change", "store_setting_change", store_change, Kind.SUB_CHAIN
    )
    return Chain("change_setting_on_dashboard", take_step, {take_step: store_step})
