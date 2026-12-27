"""Setup's marks in the core folder's `setup\\`: the commit installed, an update's mark and the first run's (the design, "Data" and steps 12 and 14; E9.5 outcomes 5 and 6).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import PureWindowsPath
from typing import Any

from stevens_setup import windows
from stevens_setup.plan import TASK_NAME, SetupConfig, Step
from stevens_setup.system import QUESTION_CEILING, Process, System, TaskState

INSTALLED = "installed.json"
UPDATE = "update.json"
FIRST_RUN = "first-run.json"
SET_UP_ENDED = "set-up-ended.json"
"""Written by the core once a run of `set_up_product` has returned and been judged good
(`start-core.md`, extension 10a)."""
EXIT_WAIT_SECONDS = 60.0


def marks_folder(config: SetupConfig) -> PureWindowsPath:
    return config.core / "setup"


def _head(system: System, config: SetupConfig) -> str:
    ran = system.run(["git", "rev-parse", "HEAD"], cwd=config.app, ceiling=QUESTION_CEILING)
    if ran.code != 0:
        raise RuntimeError(f"git rev-parse HEAD failed: {ran.err.strip() or ran.out.strip()}")
    return ran.out.strip()


def _installed(system: System, config: SetupConfig) -> str | None:
    text = system.read_file(marks_folder(config) / INSTALLED)
    if text is None:
        return None
    commit: Any = json.loads(text).get("commit")
    return commit if isinstance(commit, str) else None


def record_commit(
    config: SetupConfig, *, now: Callable[[], datetime] = lambda: datetime.now(UTC)
) -> Step:
    """Step 12: `update.json` where `installed.json` names another commit, then `installed.json`.
    The update mark is written first, so a stop between the two leaves an update the core still
    runs; the core removes it once `settings`' update step has committed."""
    folder = marks_folder(config)

    def done(system: System) -> bool:
        return _installed(system, config) == _head(system, config)

    def do(system: System) -> None:
        head = _head(system, config)
        before = _installed(system, config)
        system.make_folder(folder)
        if before is not None and before != head:
            system.write_file(folder / UPDATE, json.dumps({"from": before, "to": head}))
        system.write_file(
            folder / INSTALLED, json.dumps({"commit": head, "at": now().isoformat()})
        )

    return Step(
        "record the version installed",
        done,
        do,
        (
            "git rev-parse HEAD",
            f"write {folder / UPDATE} if the commit changed",
            f"write {folder / INSTALLED}",
        ),
    )


def first_run(
    config: SetupConfig,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    clock: Callable[[], float] = time.monotonic,
) -> list[Step]:
    """`first-run` (step 14): the mark, then the core stopped, waited for and started, so that its
    `start_core` starts `set_up_product`. Refuses where `set-up-ended.json` is there, since setup
    has ended well and a second run needs both marks removed; and where no logon task is
    registered or it is disabled, since the install has not finished. Where `first-run.json` is
    there alone, setup was asked for and has not ended well, as after a wait that timed out or a
    run that failed: the mark is kept and the core is stopped, waited for and started."""
    folder = marks_folder(config)

    def mark(system: System) -> None:
        ended = folder / SET_UP_ENDED
        if system.read_file(ended) is not None:
            raise RuntimeError(
                f"setup has already ended well, so it is not run again: {ended} is there; "
                f"a second run needs it and {folder / FIRST_RUN} removed first"
            )
        task = system.task(TASK_NAME)
        if task is None:
            raise RuntimeError(
                f'the install has not been run yet: there is no scheduled task "{TASK_NAME}"; '
                "run install first"
            )
        if task[1] is TaskState.DISABLED:
            raise RuntimeError(
                f'the install has not finished: the scheduled task "{TASK_NAME}" is disabled; '
                "run install again first"
            )
        if system.read_file(folder / FIRST_RUN) is not None:
            return  # Asked for already and not ended: the rest of the command starts it again.
        system.make_folder(folder)
        system.write_file(folder / FIRST_RUN, json.dumps({"at": now().isoformat()}))

    def wait(system: System) -> None:
        """Waits on the exit of the core's tree, the trigger, and lists the processes again after
        each wait, since the core may start a child while it stops; the deadline is a ceiling. The
        core's Claude Code runs and Microsoft 365 servers are not waited for: they hold no pipe and
        may outlive it."""
        tree: set[Process] = set()
        left = windows.core_tree(system, config, tree)  # Taken before the stop, from one listing.
        system.stop_task(TASK_NAME)
        pipe = windows.core_pipe(system, config)
        deadline = clock() + EXIT_WAIT_SECONDS

        def fail(named: str) -> RuntimeError:
            if system.read_file(folder / SET_UP_ENDED) is not None:
                after = "setup has already ended well"
            else:
                after = "the core will start set_up_product at its next start"
            return RuntimeError(
                "the assistant did not stop"
                + named
                + f"; the task is stopped, and {after}"
            )

        exited: set[Process] = set()  # A process Windows still lists while a handle to it is open.
        while left:
            remaining = deadline - clock()
            if remaining <= 0:
                raise fail(
                    f" in time: the core has not exited {EXIT_WAIT_SECONDS:.0f} s after the task was stopped: "
                    + ", ".join(f"{process.program} (process {process.pid})" for process in left)
                )
            if windows.wait_on(system, left, remaining):
                exited.update(left)
            left = [process for process in windows.core_tree(system, config, tree) if process not in exited]
        if not system.pipe_free(pipe):
            # No process the step knows holds it, so nothing can be waited on.
            raise fail(
                f": no process of the assistant is left, but the pipe {pipe} is still taken"
            )

    def never(system: System) -> bool:
        return False

    return [
        Step(
            "the first run's mark",
            never,
            mark,
            (
                f"refuse where {folder / SET_UP_ENDED} is there",
                f'refuse where the scheduled task "{TASK_NAME}" is missing or disabled',
                f"write {folder / FIRST_RUN} unless it is there",
            ),
        ),
        Step(
            "wait for the core to exit",
            never,
            wait,
            (
                f'stop the scheduled task "{TASK_NAME}"',
                f"wait up to {EXIT_WAIT_SECONDS:.0f} s until no process runs from "
                f"{config.app / '.venv'} or descends from one, and the launcher's pipe is free",
            ),
        ),
        Step(
            "start",
            never,
            _start,
            (f'start the scheduled task "{TASK_NAME}"',),
        ),
    ]


def _start(system: System) -> None:
    """Starts the task, which the mark step found enabled, and so, unlike install's step 13, leaves it
    enabled where the start fails: the core then takes the first run up at his next logon."""
    system.start_task(TASK_NAME)
