"""`decide_level`, whether an action's work may run and at what level (Stevens project,
`docs/design/chains/decide-level.md`; deciding R-100, R-169 to R-175, R-181; assistant R-200).

Every step calls `deciding`, whose `decide` is composed of the same functions:

- `apply_constraints_first`: `constraint_before_parts`, the constraint that needs no part (the
  permission). The send check's bar binds only a send the level found would make without asking
  him, and the constraints that ask him at most (R-181, R-172, the warning before deleting for
  good) read the covering part, so `answer` applies them after the parts, and a stricter part
  still holds (extension 4b).
- `find_covering_parts`: `cover_that_holds`, which also picks between the setting as it is and as
  it was when the work was queued (R-176, R-177).
- `cover_known`: `Cover.known` and `Cover.parts`.
- `use_setting_level`, `pick_strictest_part`: the functions of those names; `parts_agree` reads the
  ruling of the second.
- `answer_asks_him`, `answer_leave_item`: `unknown_cover`, and for parts that disagree the ruling
  `pick_strictest_part` made.
- Each of the three last steps ends in `answer`, which applies R-174 (extension 4a) and the
  constraints above.

`check_level` runs the chain within the wait time of a check (extension 4c).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import timedelta
from queue import Empty, SimpleQueue
from threading import Thread
from typing import Protocol

from stevens_assistant.chains import Branch, Case, Chain, Step, run
from stevens_assistant.deciding import (
    Action,
    Asker,
    Cover,
    Decision,
    Outcome,
    Ruling,
    SettingsSource,
    answer,
    constraint_before_parts,
    cover_that_holds,
    pick_strictest_part,
    unknown_cover,
    use_setting_level,
)

__all__ = ["LevelSettings", "check_level", "decide_level"]

_log = logging.getLogger(__name__)


class LevelSettings(SettingsSource, Protocol):
    """What `check_level` reads of his settings: what `deciding` reads, and the wait time of a check
    (assistant R-200), both from core's one settings reader, `settings.Current`."""

    def check_wait(self) -> timedelta: ...


def decide_level(settings: SettingsSource, own_addresses: Sequence[str]) -> Chain[Action, Decision]:
    """`own_addresses` are his mailbox's addresses, as `deciding.decide` takes them."""

    def constraints(action: Action) -> Action | Decision:
        constrained = constraint_before_parts(action)
        return action if constrained is None else constrained

    def find(action: Action) -> Cover:
        return cover_that_holds(action, settings, own_addresses)

    def level(found: Decision | Ruling) -> Decision:
        return found if isinstance(found, Decision) else answer(found, own_addresses)

    def asks_him(cover: Cover) -> Decision:
        return answer(unknown_cover(cover), own_addresses)

    def leave_item(found: Cover | Ruling) -> Decision:
        ruling = unknown_cover(found) if isinstance(found, Cover) else found
        return answer(ruling, own_addresses)

    apply = Step(
        "apply_constraints_first",
        "apply the constraint that needs no part first",
        constraints,
    )
    find_parts = Step(
        "find_covering_parts", "find the parts whose scope and conditions cover the item", find
    )
    strictest = Step(
        "pick_strictest_part",
        "pick the strictest level among the covering parts",
        pick_strictest_part,
    )
    setting_level = Step("use_setting_level", "use the setting's own level", use_setting_level)
    level_step = Step("answer_level", "answer the level and what decided it", level)
    asks_step = Step("answer_asks_him", "answer asks him", asks_him)
    leave_step = Step("answer_leave_item", "answer leave the item for him", leave_item)
    constraint_result = Branch(
        "constraint_result",
        "a constraint decides?",
        (
            Case("yes", lambda found: isinstance(found, Decision), level_step),
            Case("no", lambda found: isinstance(found, Action), find_parts),
        ),
    )
    cover_known = Branch(
        "cover_known",
        "cover known?",
        (
            Case("no, gated", lambda c: not c.known and c.action.row.gated, asks_step),
            Case("no, not gated", lambda c: not c.known and not c.action.row.gated, leave_step),
            Case("no part covers", lambda c: c.known and not c.parts, setting_level),
            Case("parts cover", lambda c: c.known and bool(c.parts), strictest),
        ),
    )
    parts_agree = Branch(
        "parts_agree",
        "parts of that level agree?",
        (
            Case("yes", lambda r: r.decision.outcome is not Outcome.LEFT_FOR_HIM, level_step),
            Case("no", lambda r: r.decision.outcome is Outcome.LEFT_FOR_HIM, leave_step),
        ),
    )
    return Chain(
        "decide_level",
        apply,
        {
            apply: constraint_result,
            find_parts: cover_known,
            setting_level: level_step,
            strictest: parts_agree,
        },
    )


def check_level(
    action: Action,
    settings: LevelSettings,
    own_addresses: Sequence[str],
    wait: timedelta | None = None,
) -> Decision:
    """Runs `decide_level` for `action` within `wait`, by default `settings.check_wait()`. A check
    that errs or gives no answer in that time is not passed (assistant R-200): a gated action asks
    him, and other work is not done, of which he is told where he asked for it. A run that stalls
    is left behind in its thread, and its late answer is dropped."""
    answers: SimpleQueue[Decision | None] = SimpleQueue()

    def check() -> None:
        try:
            answers.put(run(decide_level(settings, own_addresses), action))
        except Exception:  # noqa: BLE001 - R-200: whatever the error, the check is not passed
            _log.exception("decide_level did not complete")
            answers.put(None)

    Thread(target=check, daemon=True).start()
    try:
        within = settings.check_wait() if wait is None else wait
        decided = answers.get(timeout=within.total_seconds())
    except Empty:
        _log.warning("decide_level gave no answer within the wait time")
        decided = None
    if decided is not None:
        return decided
    if action.row.gated:
        return Decision(Outcome.ASKS, limit="R-200")
    return Decision(
        Outcome.NOT_DONE, limit="R-200", tell_him=action.asked_by is Asker.REQUEST
    )
