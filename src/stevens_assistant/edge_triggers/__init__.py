"""stevens_assistant.edge_triggers: what starts unasked work (Stevens project,
`docs/areas/assistant/areas/unasked-work/design/triggers.md`; ARCHITECTURE.md, section 2).

An edge, a caller and never called. It starts the chains of unasked work by name, on timers
(`timers.py`) and on what Graph's delta query finds (`changes.py`, which runs the chain
`find_changes`). It reads his account only through that chain, whose steps call the primitives,
which pass `writes.submit`.

A new kind of unasked work is added by naming it, the chain it starts and what starts it, as a
`Kind`, with no change to how kinds are started (unasked-work C-17).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import time
from enum import StrEnum

from stevens_assistant.settings import Setting
from stevens_assistant.settings.records import StartKind
from stevens_assistant.settings.schedules import Schedule, ScheduleRefused

_log = logging.getLogger(__name__)

type StartChain = Callable[[str, object], object]
"""Starts the chain of that name on its input and returns at once; the core passes it, because only
the core knows every chain. A chain not built yet is logged and skipped there, not here."""


class Happening(StrEnum):
    """What the delta query finds that starts a kind of work."""

    NEW_MAIL = "new mail"
    CHANGE_FOUND = "change found"
    """Any other change: a message he sent, one moved or deleted, an event changed or removed."""


@dataclass(frozen=True)
class Kind:
    """A kind of unasked work: its name, the chain it starts, and what starts it."""

    name: str
    chain: str
    starts: Schedule | Happening


DAY_REPORT_AT = time(0, 10)
"""Each day's report (many-items FR-87) is made just after midnight, for the day before. No source
gives a time; lane-f's choice, E6.2."""

WEEKLY_COMPARISON = Schedule(at=time(0, 30), weekday=0)
"""The weekly comparison runs early on Monday, for the week before. No source gives a day or time;
lane-f's choice, E6.2."""

KINDS: tuple[Kind, ...] = (
    Kind("new_mail", "new_mail", Happening.NEW_MAIL),
    Kind("take_in_account", "take_in_account", Happening.CHANGE_FOUND),
    Kind("compare_sent_weekly", "compare_sent_weekly", WEEKLY_COMPARISON),
    Kind("day_report", "report_day", Schedule(at=DAY_REPORT_AT)),
)
"""The kinds this edge starts whatever the settings say. The kinds of the settings whose start is a
schedule come from `setting_kinds`."""

SETTING_CHAINS: dict[str, str] = {
    "make the synopsis": "make_synopsis",
}
"""The chain each scheduled setting's action starts, by the action's name in the settings. The
duplicate contacts' chain, `find_duplicate_contacts`, returns here with E8.5 outcome 9 in 0.1.4
(Aaron's ninth cut, the Stevens project's `docs/plans/overview.md`, "Version 0.1.0")."""


def setting_kinds(settings: Sequence[object]) -> tuple[Kind, ...]:
    """One kind for each setting in force whose start is a schedule and whose action has a chain in
    `SETTING_CHAINS`, named by the setting's ID. A setting whose times `Schedule.parse` refuses
    gives no kind, and is logged. A setting with no times gives no kind and is not logged: the
    synopsis has none by design until Q-130 is settled, so a warning at each start would report no
    fault. `settings` are `stevens_assistant.settings.Setting`s."""
    kinds: list[Kind] = []
    for setting in settings:
        assert isinstance(setting, Setting)
        chain = SETTING_CHAINS.get(setting.action)
        if setting.start.kind is not StartKind.SCHEDULE or chain is None or not setting.start.times:
            continue
        try:
            schedule = Schedule.parse(setting.start.times)
        except ScheduleRefused:
            # The refusal's text quotes the entry, so it is not logged.
            _log.warning("setting %s: its times are refused; its timer never runs", setting.id)
            continue
        kinds.append(Kind(setting.id, chain, schedule))
    return tuple(kinds)
