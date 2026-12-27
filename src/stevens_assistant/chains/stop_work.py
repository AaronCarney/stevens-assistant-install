"""`stop_work`, stopping work on more than one item (Stevens project,
`docs/design/chains/stop-work.md`; many-items FR-81, R-98, R-212). `Runs.stop` runs it for a tap or
the stop tool, and `Runs.stop_all` once for each run in progress for the stop word.

Each step runs in a thread of its own, so the caller holds no run's lock: `halt` takes it, and
withdraws the run's prompts and marks it stopped before letting it go. That costs two things (meta's
ruling of 2026-12-22 on E8.3 item 10): a stop is called outside an event loop, so code inside one
calls it from a thread; and a stop from the thread that holds the run's lock waits forever, since
`halt` waits for that lock in another thread.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any, Protocol

from stevens_assistant.chains import Branch, Case, Chain, Kind, Step

__all__ = ["Halt", "StoppableRun", "Stop", "stop_work"]


@dataclass(frozen=True)
class Halt:
    """What halting a run found, and what is left to do for it."""

    nothing_to_stop: bool = False
    """The run had ended, or an earlier stop halted it, so this stop does nothing and is not
    counted as work stopped (approvals R-140; E8.3 wave 4 security finding 7)."""
    setting: bool = False
    """A setting's run, for whose setting the offer is made."""
    hand_end: bool = False
    """The run was handed to `Runs`, so the stop ends it."""
    groups: tuple[Any, ...] = ()
    """The groups the run opened, for their makers to be told."""


class StoppableRun(Protocol):
    def halt(self) -> Halt:
        """Under the run's lock: withdraws the run's prompts and marks it stopped, so that it sends
        no further change or message."""
        ...

    def offer_narrower(self) -> None: ...

    def tell_withdrawn_groups(self, halt: Halt) -> None: ...

    def end(self) -> object: ...


@dataclass(frozen=True)
class Stop[R: StoppableRun]:
    """One stop: a tap or the stop tool names the run by `run_id`, and the stop word, which takes
    every run in progress, gives each as `run`."""

    run_id: str | None
    run: R | None = None


@dataclass(frozen=True)
class _Halted[R: StoppableRun]:
    run: R
    halt: Halt


def stop_work[R: StoppableRun](find: Callable[[str], R | None]) -> Chain[Stop[R], R | None]:
    """The chain's steps, for one run. `find` gives the run in progress with an ID, or None. It
    returns the run it stopped, or None where there was none to stop."""

    def take(stop: Stop[R]) -> Stop[R]:
        return stop

    def find_tapped(stop: Stop[R]) -> Stop[R]:
        assert stop.run_id is not None
        return replace(stop, run=find(stop.run_id))

    def take_in_turn(stop: Stop[R]) -> Stop[R]:
        return stop

    def nothing(_: object) -> None:
        return None

    def halt(stop: Stop[R]) -> _Halted[R]:
        assert stop.run is not None
        return _Halted(stop.run, stop.run.halt())

    def stopped(halted: _Halted[R]) -> R:
        return halted.run

    def offer(halted: _Halted[R]) -> _Halted[R]:
        halted.run.offer_narrower()
        return halted

    def tell(halted: _Halted[R]) -> _Halted[R]:
        halted.run.tell_withdrawn_groups(halted.halt)
        return halted

    def report(halted: _Halted[R]) -> R:
        halted.run.end()
        return halted.run

    take_step = Step("take_the_stop", "take the stop and how it came", take)
    tapped_step = Step("stop_tapped_run", "take the run the tap or his words name", find_tapped)
    word_step = Step("stop_word_runs", "take each run in progress in turn", take_in_turn)
    nothing_step = Step("tell_nothing_to_stop", "tell him no work is in progress", nothing)
    halt_step = Step(
        "halt_run",
        "withdraw the run's prompts, then send no further change or message for it",
        halt,
    )
    offer_step = Step("offer_narrow_setting", "offer_setting", offer, Kind.SUB_CHAIN)
    tell_step = Step("tell_withdrawn_groups", "tell the makers of its withdrawn groups", tell)
    report_step = Step("report_stopped_run", "report_run", report, Kind.SUB_CHAIN)
    leave_step = Step(
        "leave_report_to_holder", "leave the report to the work that holds the run", stopped
    )

    how = Branch(
        "stop_start",
        "how did the stop come?",
        (
            Case("tap or other words", lambda stop: stop.run_id is not None, tapped_step),
            Case("stop word", lambda stop: stop.run_id is None, word_step),
        ),
    )
    found = Branch(
        "runs_found",
        "is there such a run?",
        (
            Case("none", lambda stop: stop.run is None, nothing_step),
            Case("yes", lambda stop: stop.run is not None, halt_step),
        ),
    )
    setting = Branch(
        "setting_run",
        "halted now, and a setting's run?",
        (
            Case(
                "it had ended or was stopped already",
                lambda halted: halted.halt.nothing_to_stop,
                nothing_step,
            ),
            Case("a setting's", lambda halted: halted.halt.setting, offer_step),
            Case(
                "not a setting's",
                lambda halted: not halted.halt.nothing_to_stop and not halted.halt.setting,
                tell_step,
            ),
        ),
    )
    handed = Branch(
        "run_handed_over",
        "does the stop end the run?",
        (
            Case("yes", lambda halted: halted.halt.hand_end, report_step),
            Case("no", lambda halted: not halted.halt.hand_end, leave_step),
        ),
    )
    then = {
        take_step: how,
        tapped_step: found,
        word_step: found,
        halt_step: setting,
        offer_step: tell_step,
        tell_step: handed,
    }
    return Chain("stop_work", take_step, then)
