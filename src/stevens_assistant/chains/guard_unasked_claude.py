"""`guard_unasked_claude`, the sub-chain every chain of unasked work runs before each Claude step
(Stevens project, `docs/design/chains/guard-unasked-claude.md`; E6.3 outcome 5).

A step reports a content refusal by returning `Refused()` or `judgement.REFUSED`, which is what
`judgement.ask` and `read` give (extension 2a), and a hold or usage limit by raising `ClaudeStopped`
(extension 2b), as they do where a run gave no answer under a stop. Whatever else it returns is its
answer, and any other error comes out to the caller as it was raised.

Where the step raises, the guard ends the step's `Go` (`Limits.ended`), since a try left unended
would hold the stop for good (R-202); ending a `Go` the callee has already ended does nothing. Where
the step returns, the callee ends it: `Sessions.start` returns while its job is still queued.

lane-f's choices, E6.3:
- A sign-in that needs him is looked for before the limits are asked, so that no `Go` is taken for a
  step that does not run.
- `stop_for_hold` calls nothing: the stop is the limits' own. A callee that finds a stop in its run
  must have the limits record it.
- The guard alerts for no stop (meta's ruling on its review of b49dc6f): every stop it sees comes
  from the `Limits` it is given, and `ClaudeLimits`' `on_stop` gives the one alert for it (R-202).
  `AlwaysAllow` never stops.
- `end_refused_session` ends nothing itself: a judgement's run has ended when it answers, and a
  background session is ended, and its items left for him, by `sessions`.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace

from stevens_assistant.chains import Branch, Case, Chain, Kind, Step
from stevens_assistant.judgement import REFUSED
from stevens_assistant.m365.errors import SignIn
from stevens_assistant.sessions.limits import ClaudeStopped, Go, Limits, StopNow

__all__ = ["ClaudeStep", "Guarded", "Left", "Ran", "Refused", "guard_unasked_claude"]

_log = logging.getLogger(__name__)

WHY_REFUSED = "Anthropic refused the Claude step for its content."


@dataclass(frozen=True)
class ClaudeStep:
    """One Claude step of unasked work, on one item."""

    item: str
    kind: str
    """The item's kind, as the records name it (`Records.leave_item`)."""
    left_by: str
    """The name of the chain whose step it is, one the core can start by name, so that
    `take_up_left_items` starts it again for an item this step leaves waiting."""
    sign_ins: frozenset[SignIn]
    """The sign-ins the step's work goes through (R-247)."""
    run: Callable[[Go], object]
    """The caller's step, such as a judgement call or `sessions.start` of a chain's job. It passes the
    `Go` on as `go=`, so that the limits are asked once and the callee calls `limits.ended(go)`."""
    can_try: bool = True
    """False for a step that is never to be the try (`Limits.may_start`)."""


@dataclass(frozen=True)
class Ran:
    """The step ran; the caller goes on with its answer."""

    answer: object


@dataclass(frozen=True)
class Refused:
    """Anthropic refused the step for content in it. A step returns this, or `judgement.REFUSED`, to
    say so."""


@dataclass(frozen=True)
class Left:
    """The item is left waiting, and why."""

    why: StopNow | SignIn


Guarded = Ran | Refused | Left


def guard_unasked_claude(
    *,
    limits: Limits,
    needs_him: Callable[[SignIn], bool],
    leave_waiting: Callable[[ClaudeStep, StopNow | SignIn], None],
    leave_for_him: Callable[[str, str, str], None],
) -> Chain[ClaudeStep, Guarded]:
    """`leave_waiting` keeps the step's item as it is, with why, for `take_up_left_items`; it is given
    the step whole, whose `kind` and `left_by` the records need; `leave_for_him` is
    the chain of that name, given the item, its kind and why."""

    def check(step: ClaudeStep) -> _Passing:
        for sign_in in SignIn:
            if sign_in in step.sign_ins and needs_him(sign_in):
                return _Passing(step, stopped=sign_in)
        may = limits.may_start(can_try=step.can_try)
        if isinstance(may, StopNow):
            return _Passing(step, stopped=may)
        return _Passing(step, go=may)

    def run_step(passing: _Passing) -> _Passing:
        assert passing.go is not None  # The branch sends a stopped step elsewhere.
        try:
            answer = passing.step.run(passing.go)
        except ClaudeStopped as error:
            limits.ended(passing.go)
            return replace(passing, stopped=error.stopped)
        except BaseException:
            # BaseException and not Exception: a `KeyboardInterrupt` must not leave a try unended
            # either. Never ended after a normal return (see the module's docstring).
            limits.ended(passing.go)
            raise
        return replace(passing, answer=answer)

    def leave(passing: _Passing) -> Left:
        assert passing.stopped is not None
        leave_waiting(passing.step, passing.stopped)
        return Left(passing.stopped)

    def end_refused(passing: _Passing) -> Refused:
        """A mark that cannot be made is logged, as `Sessions` logs one, and the step still ends
        refused, so that its caller is told (meta's review of the join, item 5)."""
        step = passing.step
        try:
            leave_for_him(step.item, step.kind, WHY_REFUSED)
        except Exception as error:
            # The kind of error only, because its text could hold the item's.
            _log.error(
                "the item %s could not be left for him (%s)", step.item, type(error).__name__
            )
        return Refused()

    def stop(passing: _Passing) -> _Passing:
        return passing

    def answered(passing: _Passing) -> Ran:
        return Ran(passing.answer)

    check_step = Step(
        "check_claude_paused", "check whether unasked Claude work is stopped", check
    )
    claude_step = Step(
        "run_claude_step", "run the Claude step within its turns", run_step, Kind.CLAUDE
    )
    leave_step = Step(
        "leave_item_waiting", "leave the item as it is until the work starts again", leave
    )
    refused_step = Step(
        "end_refused_session", "end the refused session and leave its items for him", end_refused
    )
    stop_step = Step("stop_for_hold", "stop unasked Claude work while the hold lasts", stop)
    answer_step = Step("return_step_answer", "return the step's answer", answered)
    paused = Branch(
        "paused_state",
        "stopped?",
        (
            Case("yes", lambda passing: passing.stopped is not None, leave_step),
            Case("no", lambda passing: passing.stopped is None, claude_step),
        ),
    )
    outcome = Branch(
        "claude_outcome",
        "outcome",
        (
            Case(
                "refused for content",
                lambda passing: isinstance(passing.answer, Refused) or passing.answer == REFUSED,
                refused_step,
            ),
            Case("on hold or usage limit", lambda passing: passing.stopped is not None, stop_step),
            Case("answered", lambda passing: True, answer_step),
        ),
    )
    return Chain(
        "guard_unasked_claude",
        check_step,
        {check_step: paused, claude_step: outcome, stop_step: leave_step},
    )


@dataclass(frozen=True)
class _Passing:
    """One Claude step on its way through the chain."""

    step: ClaudeStep
    go: Go | None = None
    stopped: StopNow | SignIn | None = None
    answer: object = None
