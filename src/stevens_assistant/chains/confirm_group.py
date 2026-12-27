"""`confirm_group`, the one confirmation before the actions of a request or a setting's run are taken
(Stevens project, `docs/design/chains/confirm-group.md`; many-items R-93, R-207). `Run.confirm_group`
runs it.

The gate counts the actions and builds and opens the prompt in one call, `gate.confirm_group`, which
opens no group in 0.1.0 (`gate.approvals.GROUPS_ON`), so it is one step here. The chain ends once the
prompt is open or none is: carrying out his answer is `Runs.release`'s part.

Each step runs in a thread of its own, while the caller holds the run's lock throughout, so no step
may take that lock.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace

from stevens_assistant.chains import Branch, Case, Chain, Step
from stevens_assistant.gate import GroupWaiting, Left, Line, NoGroup, Scope

__all__ = ["Confirming", "confirm_group"]


@dataclass(frozen=True)
class Confirming:
    """One confirmation: what the caller passes, and what the steps find."""

    lines: Sequence[Line]
    scope: Scope | None
    left: Sequence[Left]
    check: str | None
    request: bool
    """A request's run, which waits on its group's answer."""
    kept: tuple[Line, ...] = ()
    """The lines whose reads completed, as read."""
    result: NoGroup | GroupWaiting = field(default_factory=NoGroup)


def confirm_group(
    read_items: Callable[[Sequence[Line]], tuple[Line, ...]],
    open_group: Callable[[Confirming], NoGroup | GroupWaiting],
    list_kept_off: Callable[[NoGroup | GroupWaiting], object],
    wait_for_answer: Callable[[GroupWaiting], object],
    list_waiting: Callable[[GroupWaiting], object],
) -> Chain[Confirming, tuple[NoGroup | GroupWaiting, tuple[Line, ...]]]:
    """The chain's steps. It returns the gate's answer, or `NoGroup` where no line was read, and
    the lines read that the answer neither sets apart nor leaves unoffered, for the caller to submit
    on `NoGroup`."""

    def read(confirming: Confirming) -> Confirming:
        return replace(confirming, kept=read_items(confirming.lines))

    def ask_gate(confirming: Confirming) -> Confirming:
        return replace(confirming, result=open_group(confirming))

    def list_off(confirming: Confirming) -> Confirming:
        list_kept_off(confirming.result)
        return confirming

    def leave(confirming: Confirming) -> tuple[NoGroup | GroupWaiting, tuple[Line, ...]]:
        result = confirming.result
        off = list(result.set_apart)
        if isinstance(result, NoGroup):
            off += result.not_offered
        return result, tuple(line for line in confirming.kept if line not in off)

    def wait(confirming: Confirming) -> tuple[NoGroup | GroupWaiting, tuple[Line, ...]]:
        assert isinstance(confirming.result, GroupWaiting)
        wait_for_answer(confirming.result)
        return leave(confirming)

    def hold_waiting(confirming: Confirming) -> tuple[NoGroup | GroupWaiting, tuple[Line, ...]]:
        assert isinstance(confirming.result, GroupWaiting)
        list_waiting(confirming.result)
        return leave(confirming)

    read_step = Step("read_items_now", "read the items the actions act on as they now stand", read)
    gate_step = Step(
        "count_and_open_group",
        "have the gate count the actions and open the group's prompt where one is needed",
        ask_gate,
    )
    off_step = Step("list_lines_kept_off", "list the lines kept off as not finished", list_off)
    leave_step = Step("leave_lines_to_caller", "leave the lines to the caller to submit", leave)
    wait_step = Step("wait_for_group_answer", "hold the run until the group is answered", wait)
    waiting_step = Step(
        "list_held_lines_waiting", "list each held line waiting on the group", hold_waiting
    )

    any_read = Branch(
        "any_line_read",
        "was any line's read made?",
        (
            Case("yes", lambda confirming: bool(confirming.kept), gate_step),
            Case("no", lambda confirming: not confirming.kept, leave_step),
        ),
    )
    needed = Branch(
        "group_prompt_needed",
        "did the gate open a group?",
        (
            Case("no", lambda confirming: isinstance(confirming.result, NoGroup), leave_step),
            Case(
                "yes, for a request",
                lambda confirming: confirming.request,
                wait_step,
            ),
            Case("yes, for a setting", lambda confirming: not confirming.request, waiting_step),
        ),
    )
    then = {read_step: any_read, gate_step: off_step, off_step: needed}
    return Chain("confirm_group", read_step, then)
