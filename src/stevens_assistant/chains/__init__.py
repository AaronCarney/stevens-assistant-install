"""The chains of layers 2 and 3 (Stevens project, `docs/design/chains.md`): what a chain is, how one is
run and how one is drawn. Each chain has a module here.

Only this package imports the chain library. A chain is defined in the types below, from which both
the library's workflow and the drawing are made, so the drawing shows what runs.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any

from agent_framework import FunctionExecutor, Workflow, WorkflowBuilder, WorkflowContext

__all__ = ["Branch", "Case", "Chain", "Kind", "Step", "drawing", "run"]


class Kind(Enum):
    """What carries a step out, with the shape it is drawn in."""

    CODE = ("[", "]")
    CLAUDE = ("{{", "}}")
    PERSON = ("([", "])")
    SUB_CHAIN = ("[[", "]]")


@dataclass(frozen=True)
class Step:
    id: str
    """A domain name, unique across the chains."""
    text: str
    """What the drawing says of it."""
    does: Callable[[Any], Any]
    """Takes what the step before it returned, or the chain's input."""
    kind: Kind = Kind.CODE


@dataclass(frozen=True)
class Case:
    name: str
    holds: Callable[[Any], bool]
    then: Step


@dataclass(frozen=True)
class Branch:
    """Passes what the step before it returned to the first case that holds."""

    id: str
    text: str
    cases: tuple[Case, ...]

    def choose(self, answer: object) -> Step:
        for case in self.cases:
            if case.holds(answer):
                return case.then
        raise LookupError(f"no case of {self.id} takes a {type(answer).__name__}")


@dataclass(frozen=True)
class Chain[In, Out]:
    name: str
    first: Step
    then: Mapping[Step, Step | Branch]
    """What follows each step. A step that is not here ends the chain, and what it returns is the
    chain's result."""


def run[In, Out](chain: Chain[In, Out], given: In) -> Out:
    """Runs `chain` and returns its result. An error a step raises comes out as it was raised, and no
    later step runs. Each step runs in a thread of its own, so it may run another chain; code inside
    an event loop calls this from a thread."""
    workflow = _workflow(chain)

    async def results() -> list[_Passed]:
        return (await workflow.run(_Passed(given))).get_outputs()

    (result,) = asyncio.run(results())
    return result.value


@dataclass(frozen=True)
class _Passed:
    """What one step passes to the next. The library copies each message for its events; this one is
    never copied, because a copy that failed after a write would make the write look failed."""

    value: Any

    def __deepcopy__(self, memo: dict[int, Any]) -> _Passed:
        return self


def _workflow(chain: Chain[Any, Any]) -> Workflow:
    """Made afresh for each run, because the library's workflow keeps its state between runs and takes
    one run at a time."""
    steps = {
        node: _executor(node, last=node not in chain.then)
        for node in _nodes(chain)
        if isinstance(node, Step)
    }
    builder = WorkflowBuilder(name=chain.name, start_executor=steps[chain.first])
    for step, executor in steps.items():
        match chain.then.get(step):
            case None:
                pass
            case Step() as following:
                builder.add_edge(executor, steps[following])
            case Branch() as branch:
                targets = dict.fromkeys(case.then for case in branch.cases)
                builder.add_multi_selection_edge_group(
                    executor, [steps[target] for target in targets], _selection(branch)
                )
    return builder.build()


def _executor(step: Step, *, last: bool) -> FunctionExecutor:
    async def carry_out(passed: _Passed, context: WorkflowContext[_Passed, _Passed]) -> None:
        returned = _Passed(await asyncio.to_thread(step.does, passed.value))
        if last:
            await context.yield_output(returned)
        else:
            await context.send_message(returned)

    return FunctionExecutor(carry_out, id=step.id)


def _selection(branch: Branch) -> Callable[[Any, list[str]], list[str]]:
    """Not the library's switch, which must have a default: an answer no case takes is a defect."""

    def select(passed: _Passed, _: list[str]) -> list[str]:
        return [branch.choose(passed.value).id]

    return select


def drawing(chain: Chain[Any, Any]) -> str:
    """The chain in Mermaid, by the drawing convention of `docs/design/chains/README.md`. The library's
    own drawing gives every step one shape and leaves out the names of a branch's cases."""
    shapes: list[str] = []
    arrows: list[str] = []
    for node in _nodes(chain):
        match node:
            case Step():
                left, right = node.kind.value
                shapes.append(f"  {node.id}{left}{node.text}{right}")
                if node in chain.then:
                    arrows.append(f"  {node.id} --> {chain.then[node].id}")
            case Branch():
                shapes.append(f"  {node.id}{{{node.text}}}")
                arrows.extend(f"  {node.id} -->|{case.name}| {case.then.id}" for case in node.cases)
    return "\n".join(["flowchart TD", *shapes, "", *arrows, ""])


def _nodes(chain: Chain[Any, Any]) -> list[Step | Branch]:
    """Every step and branch the first step leads to, the nearest first."""
    nodes: list[Step | Branch] = [chain.first]
    for node in nodes:
        if isinstance(node, Branch):
            following: list[Step | Branch] = [case.then for case in node.cases]
        else:
            following = [chain.then[node]] if node in chain.then else []
        nodes.extend(after for after in dict.fromkeys(following) if after not in nodes)
    return nodes
