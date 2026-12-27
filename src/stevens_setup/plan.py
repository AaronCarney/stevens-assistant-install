"""Setup's steps, their order, and the runner (Stevens project, `docs/design/setup-and-updates.md`,
"Interface" and "Order of steps"). Each step module of E9.5 builds its own steps; this module
alone says their order.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import PureWindowsPath
from typing import Any, Literal

INSTALL_STEPS = (
    "check the machine",
    "make the assistant's folders",
    "stop the assistant",
    "install the Python packages",
    "install the Node packages",
    "install the Exchange tools",
    "write the assistant's settings",
    "register the assistant's web links",
    "make the two shortcuts",
    "set the assistant to start with Windows",
    "record the version installed",
    "start the assistant",
    "add the secretary skill",
)
"""Steps 1 to 13 of "Order of steps", then the secretary skill, by name."""

TASK_NAME = "Stevens Assistant"
APP_USER_MODEL_ID = "StevensAssistant.Assistant"
"""`stevens_assistant.notify.APP_ID`, which setup cannot import."""


@dataclass(frozen=True)
class SetupConfig:
    """The three folders and the three values `install` is given. Refuses folders that hold one
    another (project spec R-88)."""

    app: PureWindowsPath
    core: PureWindowsPath
    work: PureWindowsPath
    client_id: str
    tenant: str
    address: str

    def __post_init__(self) -> None:
        folders = {"app": self.app, "core": self.core, "work": self.work}
        for name, folder in folders.items():
            for other_name, other in folders.items():
                if name != other_name and folder.is_relative_to(other):
                    raise ValueError(f"the {name} folder is inside the {other_name} folder")


@dataclass(frozen=True)
class Step:
    """One step: `done` says whether its result is already in place, `do` puts it in place, and
    `commands` is what a dry run reports. Text `do` returns is kept for the install report. A step
    with `stops` false that fails is reported as `went on`, and the run goes on (the one-command
    install: a failed Exchange sign-in does not stop it)."""

    name: str
    done: Callable[[Any], bool]
    do: Callable[[Any], str | None]
    commands: tuple[str, ...]
    stops: bool = True


class CommandFailed(RuntimeError):
    """A command a step ran failed: the message says what failed, and the command and the two
    streams it printed go to `install-failure.txt` and `setup.log` (`report.command_text`). A step
    module raises it in place of a `RuntimeError` that would quote the output. `reason` is why it
    failed, in words the window must not show: it goes to those two files alone."""

    def __init__(
        self,
        message: str,
        command: Sequence[str],
        out: str = "",
        err: str = "",
        reason: str = "",
    ) -> None:
        super().__init__(message)
        self.command = tuple(command)
        self.out = out
        self.err = err
        self.reason = reason


class StillToMake(RuntimeError):
    """Not a failure: a sign-in he has not made yet and can still make, or what waits on one."""


Outcome = Literal["done", "skipped", "failed", "went on", "would run"]


@dataclass(frozen=True)
class StepResult:
    name: str
    outcome: Outcome
    commands: tuple[str, ...] = ()
    error: str | None = None
    seconds: float | None = None
    """How long the step took, `done` included; none for a dry run."""
    output: str | None = None
    """The text the step's `do` returned, for the install report."""
    still_to_make: bool = False
    """Whether the step ended with `StillToMake`."""
    exception: Exception | None = field(default=None, repr=False, compare=False)
    """What the step raised, for `install-failure.txt`."""


@dataclass(frozen=True)
class Report:
    results: tuple[StepResult, ...]
    report_errors: tuple[str, ...] = ()
    """Errors raised while reporting a result, each after its step's name; they fail no step."""

    @property
    def ok(self) -> bool:
        return all(result.outcome != "failed" for result in self.results)


def run(
    steps: Sequence[Step],
    system: object,
    *,
    dry_run: bool,
    clock: Callable[[], float] = time.monotonic,
    on_result: Callable[[StepResult], None] | None = None,
    on_start: Callable[[Step], None] | None = None,
) -> Report:
    """Runs each step whose result is not in place, in order, and stops at the first that raises,
    unless that step's `stops` is false; a dry run reports each step's commands and runs none. Each
    result carries the step's time, and is given to `on_result` as the step ends. An error raised
    by `on_result` neither fails the step nor stops the run: it is kept in `Report.report_errors`,
    so that a report file that cannot be written loses no result. `on_start` is given each step
    about to do its work, its `done` having said no, and an error it raises is kept likewise."""
    results: list[StepResult] = []
    report_errors: list[str] = []

    def ended(result: StepResult) -> None:
        results.append(result)
        if on_result is None:
            return
        try:
            on_result(result)
        except Exception as error:  # noqa: BLE001 - the report's failure is not the step's
            report_errors.append(f"{result.name}: {error}")

    def starting(step: Step) -> None:
        if on_start is None:
            return
        try:
            on_start(step)
        except Exception as error:  # noqa: BLE001 - as `on_result`'s
            report_errors.append(f"{step.name}: {error}")

    for step in steps:
        if dry_run:
            ended(StepResult(step.name, "would run", step.commands))
            continue
        began = clock()
        try:
            if step.done(system):
                result = StepResult(step.name, "skipped", seconds=clock() - began)
            else:
                starting(step)
                output = step.do(system)
                result = StepResult(step.name, "done", seconds=clock() - began, output=output)
        except Exception as error:  # noqa: BLE001 - any failure is reported; a stopping one ends the run
            outcome: Outcome = "failed" if step.stops else "went on"
            result = StepResult(
                step.name,
                outcome,
                step.commands,
                str(error),
                clock() - began,
                still_to_make=isinstance(error, StillToMake),
                exception=error,
            )
        ended(result)
        if result.outcome == "failed":
            break
    return Report(tuple(results), tuple(report_errors))


def steps(config: SetupConfig) -> list[Step]:
    """Steps 1 to 13 of "Order of steps", in order, then the secretary skill: after step 13 and
    unnumbered, so that `update`, which runs the new release's `install`, recopies it and no step
    is renumbered (meta, 2026-12-25)."""
    from stevens_setup import artefacts, marks, programs, skill, windows

    return [
        artefacts.check_machine(config),
        windows.make_folders(config),
        windows.stop_core(config),
        artefacts.uv_sync(config),
        artefacts.npm_ci(config),
        artefacts.exchange_module(config),
        programs.core_toml(config),
        windows.uri_scheme(config),
        windows.shortcuts(config),
        windows.logon_task(config),
        marks.record_commit(config),
        windows.start(config),
        skill.secretary_skill(config),
    ]


def install_all_steps(config: SetupConfig) -> list[Step]:
    """Every part of the one-command install, in order (lane-h's `one-command-plan.md`, "The
    interface each lane builds to"): the checks before install, today's install steps, which end
    with the start confirmation (their `start` step) and the secretary skill (meta, 2026-12-24
    23:39), the claude.ai sign-in, and the Microsoft sign-ins, which need the core that step starts.
    The claude.ai sign-in comes just before the dashboard opens, because the dashboard's chat panel
    starts Claude Code, which would ask him to sign in during the Microsoft sign-ins."""
    from stevens_setup import claude_signin, prerequisites, signins

    return [
        *prerequisites.steps(config),
        *steps(config),
        *claude_signin.steps(config),
        *signins.steps(config),
    ]


def not_built(name: str) -> Callable[[Any], Any]:
    """A step's `done` or `do` until the outcome that builds it."""

    def stub(system: object) -> Any:
        raise NotImplementedError(f"{name} is not built yet")

    return stub


def stub_step(name: str) -> Step:
    return Step(name, not_built(name), not_built(name), ())
