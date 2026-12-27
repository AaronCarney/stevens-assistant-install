"""The one-command install's report, written as the install goes (the Stevens project's setup
design, `docs/design/setup-and-updates.md`).

Whatever is useless for an install is left out: the report holds only the outcome, each step's word,
its time, and a failed step's error. It holds no step output, commands, versions or other values,
and no readings step. What finding a failure's cause needs goes to `install-failure.txt` beside it
(`FailureFile`), which the handoff to Claude Code reads.
"""

from __future__ import annotations

import subprocess
import traceback
from collections.abc import Callable
from datetime import datetime
from pathlib import PureWindowsPath

from stevens_setup.plan import CommandFailed, Report, SetupConfig, StepResult, StillToMake
from stevens_setup.system import System

REPORT_NAME = "install-report.txt"
FAILURE_NAME = "install-failure.txt"
OUTPUT_LINES = 40
"""How many of each output stream's last lines `install-failure.txt` and `setup.log` keep."""


def report_path(config: SetupConfig) -> PureWindowsPath:
    """`%LOCALAPPDATA%\\StevensAssistant\\install-report.txt`: the product's folder is the parent of
    the `app` folder (`__main__.folders`)."""
    return config.app.parent / REPORT_NAME


class InstallReport:
    """Writes each line through the `System` as soon as it is known, so a crash leaves everything
    written up to that point. The constructor writes nothing."""

    def __init__(self, system: System, path: PureWindowsPath, now: Callable[[], datetime]) -> None:
        self._system = system
        self._path = path
        self._now = now

    def start(self) -> None:
        """Replaces any earlier report with its first line, making the product's folder where there
        is none, since the report starts before the step that makes the folders."""
        self._system.make_folder(self._path.parent)
        began = self._now().isoformat(timespec="seconds")
        self._system.write_file(self._path, f"Stevens Assistant install, {began}\n")

    def add(self, result: StepResult) -> None:
        """Appends the step's word and time, and a failed or went-on step's error; `run`'s
        `on_result`."""
        line = f"{result.name}: {result.outcome}"
        if result.seconds is not None:
            line += f" ({result.seconds:.1f} s)"
        line += "\n"
        if result.outcome in ("failed", "went on"):
            line += "".join(f"  {part}\n" for part in str(result.error).splitlines() or [""])
        self._system.append_file(self._path, line)

    def finish(self, report: Report) -> None:
        """Appends the closing line. `install-all` prints the window's last line itself, since it
        also says where the report could not be written."""
        failed = next((r for r in report.results if r.outcome == "failed"), None)
        if failed is None:
            self._system.append_file(self._path, "Done.\n")
        else:
            self._system.append_file(self._path, f"Stopped at {failed.name}: {failed.error}\n")


def _indented(text: str) -> str:
    return "".join(f"  {line}\n" for line in text.splitlines())


def command_text(error: CommandFailed) -> str:
    """The failed command, the reason kept out of the window, and the last lines of each stream it
    printed something on, as `install-failure.txt` and `setup.log` hold them."""
    text = f"Command: {subprocess.list2cmdline(error.command)}\n"
    if error.reason:
        text += f"Reason: {error.reason}\n"
    for stream, printed in (("output", error.out), ("error output", error.err)):
        if printed.strip():
            last = "\n".join(printed.splitlines()[-OUTPUT_LINES:])
            text += f"The last {OUTPUT_LINES} lines of its {stream}:\n{_indented(last)}"
    return text


def _trace(error: Exception) -> str:
    return "Python's traceback:\n" + _indented("".join(traceback.format_exception(error)))


def _plain(error: Exception) -> bool:
    """Whether the error is one setup's own code raises to say what failed, so that its message is
    enough. The type is exact for `RuntimeError`, since Python raises subclasses of it."""
    return isinstance(error, (CommandFailed, StillToMake)) or type(error) is RuntimeError


class FailureFile:
    """`install-failure.txt`: each step that failed, or went on after a real failure, with its error
    whole, its command and the end of what the command printed. A step still to make is none. It is
    there only where something failed in the last run. The constructor writes nothing."""

    def __init__(self, system: System, path: PureWindowsPath, now: Callable[[], datetime]) -> None:
        self._system = system
        self._path = path
        self._now = now
        self._begun = False

    def clear(self) -> None:
        """Removes an earlier run's file."""
        self._system.delete_file(self._path)

    def add(self, result: StepResult) -> None:
        """Adds the step where it failed; `run`'s `on_result`."""
        if result.outcome not in ("failed", "went on") or result.still_to_make:
            return
        error = result.exception
        text = f"Step: {result.name} ({result.outcome})\nError: {result.error}\n"
        if isinstance(error, CommandFailed):
            text += command_text(error)
        elif result.commands:
            text += "What the step runs:\n" + _indented("\n".join(result.commands))
        if error is not None and not _plain(error):
            text += _trace(error)
        self._write(text)

    def add_unstepped(self, error: Exception) -> None:
        """Adds an error raised outside any step, with its traceback whatever its type."""
        self._write(f"Outside any step\nError: {error}\n{_trace(error)}")

    def _write(self, text: str) -> None:
        """The run's first failure replaces the file, in case an earlier run's was not removed."""
        if self._begun:
            self._system.append_file(self._path, f"\n{text}")
            return
        self._system.make_folder(self._path.parent)
        began = self._now().isoformat(timespec="seconds")
        self._system.write_file(self._path, f"Stevens Assistant install failure, {began}\n\n{text}")
        self._begun = True
