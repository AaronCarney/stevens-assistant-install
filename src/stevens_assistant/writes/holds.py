"""The checks against the same result, for each effect that has one, bound to his account's records
(Stevens project, `docs/design/writes.md`, "Pieces", the check against the same result; assistant
C-24; E6.4 outcome 6).

`Writes` uses `result_holds(records)` where it is given no checks of its own. Each module's checks
answer False for a command not their own, so where two modules check one effect, the result holds
where either says so.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from stevens_assistant.calls import Call, Effect
from stevens_assistant.records import Records
from stevens_assistant.writes import holds_calendar, holds_mail, holds_other

type _Check = Callable[[Call, Records], bool]

_MODULES: tuple[Mapping[Effect, _Check], ...] = (
    holds_mail.HOLDS,
    holds_calendar.HOLDS,
    holds_other.HOLDS,
)


def result_holds(records: Records) -> dict[Effect, Callable[[Call], bool]]:
    """For each effect with a check, whether a call's result already holds on `records` or the
    call's reads before it."""
    checks: dict[Effect, list[_Check]] = {}
    for module in _MODULES:
        for effect, check in module.items():
            checks.setdefault(effect, []).append(check)
    return {effect: _any_of(found, records) for effect, found in checks.items()}


def _any_of(checks: list[_Check], records: Records) -> Callable[[Call], bool]:
    def holds(call: Call) -> bool:
        return any(check(call, records) for check in checks)

    return holds
