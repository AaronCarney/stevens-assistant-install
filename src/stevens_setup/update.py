"""`update`: step 0, which stops and disables the logon task, checks the core has exited, then pulls
`origin` with `--ff-only`; then `install` started again as a new process, so the pulled commit's
steps run and not the ones this process loaded (the design, "Interface", "Order of steps" and
"When a step fails"; E9.5 outcome 6).
"""

from __future__ import annotations

import os
from pathlib import PureWindowsPath

from stevens_setup import windows
from stevens_setup.plan import SetupConfig, Step
from stevens_setup.system import Completed, System
from stevens_setup.windows import UPDATE_PIDS

__all__ = ["UPDATE_PIDS", "install_command", "start_install", "stop_and_pull"]

_STATUS = ("git", "status", "--porcelain", "--untracked-files=no")
_PULL = ("git", "pull", "--ff-only", "origin", "main")  # Named, so no upstream is needed.
_STOPPED = "the update stops before step 1 with the task disabled; install enables it again"
_NO_PROMPT = {"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
"""Stop git's password prompt and Git Credential Manager's sign-in window: the pull fails rather
than waits."""
"""Git fails where it would ask for a user name or password, which no one would see."""


def _said(done: Completed) -> str:
    return (done.err.strip() or done.out.strip())[-2000:]


def _pull(app: PureWindowsPath) -> Step:
    def done(system: System) -> bool:
        return False  # A pull with nothing to fetch changes nothing, so it always runs.

    def do(system: System) -> None:
        status = system.run(_STATUS, cwd=app)
        if status.code != 0:
            raise RuntimeError(
                f"`{' '.join(_STATUS)}` exited {status.code}: {_said(status)}; {_STOPPED}"
            )
        if changes := status.out.strip("\r\n"):
            raise RuntimeError(
                f"the laptop repository {app} has uncommitted changes:\n{changes}\n{_STOPPED}"
            )
        pulled = system.run(_PULL, cwd=app, env=_NO_PROMPT)
        if pulled.code != 0:
            raise RuntimeError(
                f"`{' '.join(_PULL)}` exited {pulled.code}: {_said(pulled)}; {_STOPPED}"
            )

    commands = (
        f"in {app}: {' '.join(_STATUS)}, and stop where it lists any change",
        f"in {app}: {' '.join(_PULL)}",
    )
    return Step("pull", done, do, commands)


def stop_and_pull(config: SetupConfig) -> list[Step]:
    """Step 0: install's step 3, which stops and disables the task and checks that the core has
    exited, then the pull."""
    return [windows.stop_core(config), _pull(config.app)]


def install_command(config: SetupConfig, *, dry_run: bool) -> tuple[str, ...]:
    """The design's command line for `install`, run from the laptop repository's folder, with the
    values `core.toml` holds."""
    command = (
        "uv", "run", "--no-project", "--python", "3.13", "--directory", "src",
        "python", "-m", "stevens_setup", "install",
        "--client-id", config.client_id,
        "--tenant", config.tenant,
        "--address", config.address,
    )  # fmt: skip
    return (*command, "--dry-run") if dry_run else command


def start_install(system: System, config: SetupConfig, *, dry_run: bool) -> Completed:
    """Runs the new `install` and waits for it, its output and errors going straight to this
    process's, so a long or stuck step shows as it runs; it writes its own `setup.log` entry. Its
    step 3 would find this process, on the venv's base Python, among the survivors, so this process
    and its parent are handed to it by `UPDATE_PIDS` to be left out. `PYTHONUTF8` makes it write
    UTF-8, since Python 3.13 on Windows writes redirected output in the ANSI code page with strict
    errors, where a character outside that page would make a print raise after its steps ran."""
    return system.run(
        install_command(config, dry_run=dry_run),
        cwd=config.app,
        env={UPDATE_PIDS: f"{os.getpid()} {os.getppid()}", "PYTHONUTF8": "1"},
        stream=True,
    )
