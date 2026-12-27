"""The one boundary between setup and Windows (Stevens project, `docs/design/setup-and-updates.md`,
"Interface"). Steps reach Windows only through a `System`; the tests pass a stand-in that records
each call, so each step's command is checked off Windows. `WindowsSystem` is built with the steps
that first need each operation (E9.5 outcomes 2 to 4).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import Enum
from pathlib import PureWindowsPath
from typing import Protocol


@dataclass(frozen=True)
class Completed:
    """A command's exit code and its output, decoded."""

    code: int
    out: str
    err: str


QUESTION_CEILING = 60.0
"""In seconds: the ceiling of a command that only asks something, such as a program's version."""


def no_answer(seconds: float) -> str:
    """How a step says that a command reached its ceiling, after the command's plain name."""
    minutes = round(seconds / 60)
    return f"gave no answer within {minutes} minute{'' if minutes == 1 else 's'}, so setup ended it"


class KnownFolder(Enum):
    """The Windows known folders setup finds, by lookup and not by path, since OneDrive can move
    the Desktop."""

    LOCAL_APP_DATA = "LocalAppData"
    DESKTOP = "Desktop"
    PROGRAMS = "Programs"
    """His Start menu's Programs folder."""


@dataclass(frozen=True)
class Shortcut:
    """A `.lnk` file: what it runs, with what, where, and the AppUserModelID it carries."""

    path: PureWindowsPath
    target: PureWindowsPath
    arguments: tuple[str, ...]
    start_in: PureWindowsPath
    app_user_model_id: str | None = None


@dataclass(frozen=True)
class TaskDefinition:
    """The logon task, as the design's "Pieces" sets it. The fields with defaults are the settings
    every task setup registers has; outcome 4's tests read each."""

    name: str
    user: str
    """His account, `DOMAIN\\name`: the trigger is his logon only."""
    program: PureWindowsPath
    arguments: tuple[str, ...]
    start_in: PureWindowsPath
    interactive: bool = True
    highest_privileges: bool = False
    start_on_batteries: bool = True
    stop_on_batteries: bool = False
    restart_every_minutes: int = 1
    restart_count: int = 255
    time_limit: str | None = None
    """The task's time limit as Task Scheduler holds it, an ISO 8601 duration such as `PT72H`, or
    None for no limit, which is what setup registers. A task read back with a limit compares unequal
    to the wanted one, so install registers it again."""
    second_instance: bool = False
    priority: int = 5
    """Normal process priority; Task Scheduler's default, 7, is below normal
    (learn.microsoft.com/en-us/windows/win32/taskschd/tasksettings-priority)."""


class TaskState(Enum):
    """A scheduled task's state, as Task Scheduler reports it. `WindowsSystem` reads a state it does
    not know, such as Unknown, as `RUNNING`, so the steps that meet the task stop it and check."""

    DISABLED = "Disabled"
    READY = "Ready"
    RUNNING = "Running"


@dataclass(frozen=True)
class Process:
    """A running process and the program it runs."""

    pid: int
    program: PureWindowsPath
    parent: int | None = None
    """The pid of the process that started it. Windows keeps it after that process exits, so a
    later process can hold the same pid."""
    started: int | None = None
    """When it started, in .NET ticks, which tells apart two processes that held one pid."""


class Watch(Protocol):
    """A watch of a folder and every folder in it, from the moment it was made."""

    def wait(self, seconds: float) -> bool:
        """True the moment a file or folder in the folder is made, removed or renamed, a file is
        closed after a write, or the watch's event is set, since the watch began or since the last
        `wait` returned; False once `seconds` pass with none of these. A line appended to a file
        another process holds open raises no notice (test's T157 run, 2026-12-24)."""
        ...


class System(Protocol):
    """Every operation a step does on Windows."""

    def run(
        self,
        command: Sequence[str],
        cwd: PureWindowsPath | None = None,
        *,
        env: Mapping[str, str] | None = None,
        stream: bool = False,
        interactive: bool = False,
        ceiling: float | None = None,
    ) -> Completed:
        """Runs the command and waits for it; `env` adds variables to the environment it
        inherits. With `stream`, the command writes straight to this process's output and errors,
        nothing is captured, and the `Completed` holds the exit code with both outputs empty; a
        streamed command still gets no input, so it is not for a command anyone answers. With
        `interactive`, for a command the person at the console answers, such as
        `claude auth login`, the command reads from and writes to the console itself, whatever
        this process's own input and output are, nothing is captured, and the `Completed` holds the exit code with both outputs
        empty, and the console's modes are put back once it ends. Where the command has not
        finished after `ceiling` seconds, it is ended and TimeoutError is raised, which is an
        OSError: catch it first. Unless it is `interactive`, everything it started that Windows
        still ties to it is ended too, and its output is then read for a few seconds at most, so
        `run` always returns. Of an `interactive` command only the command itself is ended, since
        what it started may be the browser he signs in with."""
        ...

    def env(self, name: str) -> str | None: ...

    def put_first_on_path(self, folder: PureWindowsPath) -> None:
        """Puts `folder` first in his stored user `PATH`, tells open programs the environment
        changed, and puts it first in this process's `PATH` too, so that the commands after it, and
        any window he opens afterwards, find what it holds with no restart and no administrator.
        His user `PATH` still follows the machine's in a new window."""
        ...

    def known_folder(self, folder: KnownFolder) -> PureWindowsPath: ...

    def read_file(self, path: PureWindowsPath) -> str | None:
        """The file's text, or None where there is no such file."""
        ...

    def write_file(self, path: PureWindowsPath, text: str) -> None: ...

    def append_file(self, path: PureWindowsPath, text: str) -> None:
        """Adds the text to the file's end, in UTF-8, making the file where there is none."""
        ...

    def delete_file(self, path: PureWindowsPath) -> None: ...

    def make_folder(self, path: PureWindowsPath) -> None: ...

    def is_folder(self, path: PureWindowsPath) -> bool: ...

    def set_registry(self, key: str, name: str, value: str) -> None:
        """A string value under `HKEY_CURRENT_USER`; `name` "" is the key's default value."""
        ...

    def registry(self, key: str, name: str) -> str | None: ...

    def delete_registry_key(self, key: str) -> None: ...

    def make_shortcut(self, shortcut: Shortcut) -> None: ...

    def shortcut(self, path: PureWindowsPath) -> Shortcut | None: ...

    def register_task(self, task: TaskDefinition) -> None:
        """Registers the task disabled."""
        ...

    def task(self, name: str) -> tuple[TaskDefinition, TaskState] | None: ...

    def enable_task(self, name: str) -> None: ...

    def disable_task(self, name: str) -> None: ...

    def start_task(self, name: str) -> None: ...

    def stop_task(self, name: str) -> None: ...

    def unregister_task(self, name: str) -> None: ...

    def processes(self) -> Sequence[Process]: ...

    def resolve(self, path: PureWindowsPath) -> PureWindowsPath:
        """The path with its junctions and links followed, as `Path.resolve` gives it."""
        ...

    def pipe_free(self, name: str) -> bool: ...

    def wait_exit(self, pids: Sequence[int], seconds: float) -> bool:
        """True once every process named has exited, or False when `seconds` pass first. A pid
        that cannot be opened because the process is already gone counts as exited."""
        ...

    def network_up(self) -> bool:
        """False only where Windows reports no connectivity at all. Raises OSError where Windows
        cannot say."""
        ...

    def wait_network(self, seconds: float) -> None:
        """Returns the moment Windows reports internet access, at once where it does already, or
        once `seconds` have passed. Raises OSError where Windows cannot say."""
        ...

    def watch(self, folder: PureWindowsPath, event: str) -> AbstractContextManager[Watch]:
        """Watches the folder, which exists, and every folder in it, and the named event, made
        unset where it is not set already, until the block ends."""
        ...

    def port_free(self, port: int) -> bool:
        """Whether nothing listens on `port` at 127.0.0.1."""
        ...
