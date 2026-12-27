"""The three folders, the core's stop and start, the URI scheme, the two shortcuts and the logon
task, and their removal (the design, "Pieces", "Data" and steps 2, 3 and 9 to 13; E9.5 outcome 4).
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import PureWindowsPath

from stevens_setup.plan import APP_USER_MODEL_ID, TASK_NAME, SetupConfig, Step
from stevens_setup.system import (
    QUESTION_CEILING,
    KnownFolder,
    Process,
    Shortcut,
    System,
    TaskDefinition,
    TaskState,
    Watch,
    no_answer,
)

_SCHEME = r"Software\Classes\stevens-assistant"
_SCHEME_COMMAND = _SCHEME + r"\shell\open\command"
_LINK = f"{TASK_NAME}.lnk"
_LINK_FOLDERS = (KnownFolder.DESKTOP, KnownFolder.PROGRAMS)


def _pythonw(config: SetupConfig) -> PureWindowsPath:
    return config.app / ".venv" / "Scripts" / "pythonw.exe"


def _launcher_arguments(config: SetupConfig) -> tuple[str, ...]:
    return ("-m", "stevens_assistant.launcher", str(config.core))


def _launcher_command(config: SetupConfig) -> str:
    """The shortcuts' command as one line, quoted by Windows' rules."""
    return subprocess.list2cmdline([str(_pythonw(config)), *_launcher_arguments(config)])


def make_folders(config: SetupConfig) -> Step:
    folders = (config.app, config.core, config.work)

    def done(system: System) -> bool:
        return all(system.is_folder(folder) for folder in folders)

    def do(system: System) -> None:
        for folder in folders:
            if not system.is_folder(folder):
                system.make_folder(folder)

    commands = tuple(f"make the folder {folder} where missing" for folder in folders)
    return Step("make the assistant's folders", done, do, commands)


def core_pipe(system: System, config: SetupConfig) -> str:
    """The launcher's pipe of the core folder, resolved as the product resolves it."""
    return launcher_pipe(system.resolve(config.core))


def launcher_pipe(core: PureWindowsPath) -> str:
    """`stevens_assistant.sessions.pipe.pipe_name(core, "launcher")` on Windows. It resolves the
    folder first; this takes `core` to be resolved already."""
    folder = hashlib.sha256(str(core).casefold().encode()).hexdigest()[:16]
    return rf"\\.\pipe\stevens-assistant-{folder}-launcher"


def base_python(system: System, venv: PureWindowsPath) -> PureWindowsPath | None:
    """The `home` folder of the venv's `pyvenv.cfg`."""
    text = system.read_file(venv / "pyvenv.cfg")
    for line in (text or "").splitlines():
        key, _, value = line.partition("=")
        if key.strip() == "home" and value.strip():
            return PureWindowsPath(value.strip())
    return None


UPDATE_PIDS = "STEVENS_SETUP_UPDATE_PIDS"
"""The environment variable through which `update` hands the `install` it starts and waits on its
own process and parent, which run on the venv's base Python and are not the core."""


def _update_pids(system: System) -> set[int]:
    """The pids `update` handed on; none where the variable is missing or malformed, so that a bad
    value can only make step 3 stricter."""
    words = (system.env(UPDATE_PIDS) or "").split()
    if not all(word.isdigit() for word in words):
        return set()
    return {int(word) for word in words}


def _child(process: Process, of: Process, held: dict[int, Process]) -> bool:
    """Windows keeps a process's parent pid after the parent exits and gives the pid to a later
    process, so `of` is its parent only where no other listed process holds the pid now and the
    process did not start first."""
    if process.parent != of.pid or held.get(of.pid, of) != of:
        return False
    return process.started is None or of.started is None or process.started >= of.started


def core_tree(
    system: System,
    config: SetupConfig,
    tree: set[Process],
    programs: frozenset[str] = frozenset(),
) -> list[Process]:
    """Adds to `tree` the processes from the `.venv` and, followed down, those whose parent is in it
    and that run from the venv's base Python, or a program named in `programs`, from one listing,
    and gives those of the tree that listing holds, in its order. The venv's `pythonw.exe` is a
    launcher whose child, run from the base Python, is the real interpreter and holds the launcher's
    pipe; a `uvx` tool or another installer on the same Python does not descend from the core.
    Setup's own processes are left out."""
    return _in_tree(_others(list(system.processes()), system, config), system, config, tree, programs)


def _in_tree(
    listed: list[Process],
    system: System,
    config: SetupConfig,
    tree: set[Process],
    programs: frozenset[str],
) -> list[Process]:
    venv = config.app / ".venv"
    base = base_python(system, venv)
    held = {process.pid: process for process in listed}

    def may_join(process: Process) -> bool:
        from_base = base is not None and process.program.is_relative_to(base)
        return from_base or process.program.name.casefold() in programs

    grown = True
    while grown:
        joining = [
            process
            for process in listed
            if process not in tree
            and (
                process.program.is_relative_to(venv)
                or (may_join(process) and any(_child(process, of, held) for of in tree))
            )
        ]
        tree.update(joining)
        grown = bool(joining)
    return [process for process in listed if process in tree]


_CORE_PROGRAM = "pythonw.exe"
"""The core's own program, both as the venv's launcher and as its child on the base Python."""


def _others(listed: list[Process], system: System, config: SetupConfig) -> list[Process]:
    """Every process of `listed` but setup's own: this process, its parent, which in a venv is the
    `python.exe` that started it, in an `install` started by `update` the update's process and its
    parent, and the parents of each of these, up to the core where Claude Code runs setup from
    inside it."""
    held = {process.pid: process for process in listed}
    own = {os.getpid(), os.getppid()} | _update_pids(system)
    venv = config.app / ".venv"
    base = base_python(system, venv)
    for pid in tuple(own):
        process = held.get(pid)
        while process is not None and process.parent is not None:
            parent = held.get(process.parent)
            if parent is None or parent.pid in own or not _child(process, parent, held):
                break
            if parent.program.name.casefold() == _CORE_PROGRAM and any(
                parent.program.is_relative_to(folder) for folder in (venv, base) if folder
            ):
                break
            own.add(parent.pid)
            process = parent
    return [process for process in listed if process.pid not in own]


_CORE_CHILDREN = frozenset({"node.exe", "claude.exe", "powershell.exe"})
"""The programs outside its Python that the core runs: the contacts server, Claude Code and the
Exchange route. Any other program below it, such as the browser a sign-in opens, is his own."""


def _survivors(
    system: System, config: SetupConfig, tree: set[Process] | None = None, *, folder: bool = False
) -> list[Process]:
    """The core's processes and the programs it runs, without setup's own; `tree` carries those
    found by an earlier listing, since a child whose parent has exited cannot be traced to it. With
    `folder`, also each process whose program lies in the assistant's folder, whoever started it. A
    `pythonw.exe` on the base Python whose parent is not running counts too, since it may be the
    core's own interpreter, left without the venv's launcher that started it."""
    everything = list(system.processes())
    held = {process.pid: process for process in everything}
    listed = _others(everything, system, config)
    found = set(_in_tree(listed, system, config, set() if tree is None else tree, _CORE_CHILDREN))
    base = base_python(system, config.app / ".venv")

    def orphaned(process: Process) -> bool:
        return (
            base is not None
            and process.program.is_relative_to(base)
            and process.program.name.casefold() == _CORE_PROGRAM
            and not any(_child(process, of, held) for of in everything)
        )

    return [
        process
        for process in listed
        if process in found
        or (folder and process.program.is_relative_to(config.app.parent))
        or orphaned(process)
    ]


def _why_not_ended(process: Process, config: SetupConfig, tree: set[Process]) -> str | None:
    """Why the stop may not end it, or None where it may: only the core's tree or the assistant's
    folder, and only where its start time tells it from a later process given its pid."""
    if process not in tree and not process.program.is_relative_to(config.app.parent):
        return "setup cannot tell whether it is the assistant's"
    if process.started is None:
        return (
            "Windows gave no start time for it, without which setup could end another program by "
            "mistake"
        )
    return None


def _end(system: System, processes: Sequence[Process]) -> None:
    """Asks Windows to end the processes, each only while the process holding its pid is still the
    one listed. One that is gone already, or goes while it closes, is passed over. One Windows
    refuses to end and still lists raises with Windows' reason, as does a listing that fails."""
    root = system.env("SystemRoot") or r"C:\Windows"
    powershell = PureWindowsPath(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    listed = ";".join(f"{process.pid}={process.started}" for process in processes)
    # Windows also refuses to end a process that is already closing, so a refused one is waited for:
    # `Wait-Process` returns the moment it exits, and its 5 seconds are a ceiling, not a wait. It
    # fails too where no process has the pid any more, so `Get-Process` decides whether it is left.
    # The inner `try` keeps the reason and the rest of the list where `Wait-Process` itself throws.
    # No text is compared, since Windows translates it, and no method but an allowed type's is
    # called, since Constrained Language Mode refuses others.
    script = (
        f"$ErrorActionPreference = 'Stop'; $end = @{{{listed}}}; $code = 0;"
        " try { $found = @(Get-CimInstance Win32_Process"
        " | Where-Object { $end.ContainsKey([int]$_.ProcessId) -and $_.CreationDate"
        " -and $end[[int]$_.ProcessId] -eq $_.CreationDate.Ticks });"
        " foreach ($process in $found) { $id = [int]$process.ProcessId;"
        " try { Stop-Process -Id $id -Force -ErrorAction Stop }"
        " catch { $said = [string]$_;"
        " try { Wait-Process -Id $id -Timeout 5 -ErrorAction SilentlyContinue -ErrorVariable late }"
        " catch { $late = $_ };"
        " if ($late -and (Get-Process -Id $id -ErrorAction SilentlyContinue))"
        " { 'process ' + $id + ': ' + $said; $code = 1 } } } }"
        " catch { [string]$_; exit 1 }; exit $code"
    )
    named = ", ".join(f"{process.program} (process {process.pid})" for process in processes)
    try:
        ended = system.run(
            (str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script),
            ceiling=QUESTION_CEILING,
        )
    except TimeoutError as error:
        raise RuntimeError(
            f"Windows PowerShell, asked to end {named}, {no_answer(QUESTION_CEILING)}"
        ) from error
    if ended.code != 0:
        raise RuntimeError(
            "setup could not confirm that every program of the assistant's has ended. "
            f"It asked Windows to end {named}; "
            f"PowerShell exited {ended.code}: {ended.out.strip() or ended.err.strip()}"
        )


def wait_on(system: System, processes: Sequence[Process], seconds: float) -> bool:
    """`system.wait_exit`, naming in a plain line a process this account may not wait on."""
    try:
        return system.wait_exit([process.pid for process in processes], seconds)
    except PermissionError:
        for process in processes:
            try:
                system.wait_exit([process.pid], 0.0)
            except PermissionError:
                raise RuntimeError(
                    f"the assistant could not watch a process it must wait for: {process.program} (process "
                    f"{process.pid}), perhaps started as administrator; close it and run the command again"
                ) from None
        raise


STOP_WAIT_SECONDS = 60.0
"""How long step 3 waits for the assistant's processes to exit after the stop: Stop-ScheduledTask
returns before Windows has ended them. The same bound as `first-run`'s wait."""


def stop_core(
    config: SetupConfig,
    *,
    clock: Callable[[], float] = time.monotonic,
) -> Step:
    """Step 3, and `update`'s step 0 before the pull."""

    def done(system: System) -> bool:
        task = system.task(TASK_NAME)
        return (
            (task is None or task[1] is TaskState.DISABLED)
            and not _survivors(system, config, folder=True)
            and system.pipe_free(core_pipe(system, config))
        )

    def do(system: System) -> None:
        tree: set[Process] = set()
        _survivors(system, config, tree)  # Before the stop, while each child's parent still runs.
        had_task = system.task(TASK_NAME) is not None
        if had_task:
            system.stop_task(TASK_NAME)
            system.disable_task(TASK_NAME)
        # Ends at once all it may end, since stopping the task already ends the core without its own
        # stop order, then waits on the exit of all that are left, the trigger. It lists them again
        # after each wait, since the core may start a child while it stops; the deadline is a
        # ceiling. Where none is left and the pipe is still taken, no process the step knows holds
        # it: it fails at once.
        deadline = clock() + STOP_WAIT_SECONDS
        exited: set[Process] = set()  # A process Windows still lists while a handle to it is open.
        asked: set[Process] = set()  # Those Windows was asked to end.
        while (
            left := [p for p in _survivors(system, config, tree, folder=True) if p not in exited]
        ) and deadline > clock():
            ending = [p for p in left if p not in asked and _why_not_ended(p, config, tree) is None]
            if ending:
                _end(system, ending)
                asked.update(ending)
            if wait_on(system, left, max(0.0, deadline - clock())):
                exited.update(left)
        still: list[str] = []
        not_ended: list[str] = []  # Never asked to end, so no sign that the assistant did not stop.
        for process in left:
            named = f"{process.program} (process {process.pid})"
            why = _why_not_ended(process, config, tree)
            if why is None:
                still.append(named)
            else:
                not_ended.append(f"{named}, because {why}")
        pipe = core_pipe(system, config)
        if not system.pipe_free(pipe):
            if not left:
                raise RuntimeError(
                    "the assistant did not stop: no process of the assistant is left, "
                    f"but the launcher's pipe {pipe} is still taken"
                )
            still.append(f"the launcher's pipe {pipe}")
        after = "the task was stopped and disabled" if had_task else "the check began"
        after = f"{STOP_WAIT_SECONDS:.0f} seconds after {after}"
        said: list[str] = []
        if still:
            said.append(
                f"the assistant did not stop in time: {after} these still ran or were still "
                f"taken: {', '.join(still)}"
            )
        if not_ended:
            said.append(
                f"{after}, programs that setup did not end still ran: {', '.join(not_ended)}. "
                "The install goes on once they are closed and it is run again."
            )
        if said:
            raise RuntimeError("; ".join(said))

    commands = (
        f'stop and disable the scheduled task "{TASK_NAME}" where it exists',
        "end the assistant, the programs it started and those in its folder that still run",
        f"wait up to {STOP_WAIT_SECONDS:.0f} s until no process runs from {config.app.parent} "
        f"or was started by the assistant, and the launcher's pipe is free",
    )
    return Step("stop the assistant", done, do, commands)


def uri_scheme(config: SetupConfig) -> Step:
    values = (
        (_SCHEME, "URL Protocol", ""),
        # No "%1": the launcher takes the core folder alone and refuses a second argument.
        (_SCHEME_COMMAND, "", _launcher_command(config)),
    )

    def done(system: System) -> bool:
        return all(system.registry(key, name) == value for key, name, value in values)

    def do(system: System) -> None:
        for key, name, value in values:
            system.set_registry(key, name, value)

    commands = tuple(
        f'set HKCU\\{key}, value "{name or "(default)"}", to "{value}"'
        for key, name, value in values
    )
    return Step("register the assistant's web links", done, do, commands)


def _shortcut(system: System, config: SetupConfig, folder: KnownFolder) -> Shortcut:
    return Shortcut(
        path=system.known_folder(folder) / _LINK,
        target=_pythonw(config),
        arguments=_launcher_arguments(config),
        start_in=config.app,
        app_user_model_id=APP_USER_MODEL_ID if folder is KnownFolder.PROGRAMS else None,
    )


def shortcuts(config: SetupConfig) -> Step:
    """The Start menu's shortcut must be made. The Desktop's is tried at each run that finds it
    missing, and one Windows refuses, as Controlled Folder Access does, is told and stops nothing."""

    def in_place(system: System, folder: KnownFolder) -> bool:
        link = _shortcut(system, config, folder)
        return system.shortcut(link.path) == link

    def make(system: System, folder: KnownFolder) -> None:
        if not in_place(system, folder):
            system.make_shortcut(_shortcut(system, config, folder))

    def done(system: System) -> bool:
        if not in_place(system, KnownFolder.PROGRAMS):
            return False
        try:
            return in_place(system, KnownFolder.DESKTOP)
        except Exception:  # noqa: BLE001 - `do` meets it again and tells it
            return False

    def do(system: System) -> str | None:
        make(system, KnownFolder.PROGRAMS)
        try:
            make(system, KnownFolder.DESKTOP)
        except Exception as error:  # noqa: BLE001 - whatever refuses it, the Start menu's works
            return (
                f"The Desktop shortcut was not made, because Windows refused it ({error}). "
                f'"{TASK_NAME}" is in the Start menu and opens the assistant from there.'
            )
        return None

    command = _launcher_command(config)
    commands = (
        f'make "{_LINK}" on the Desktop, and go on where Windows refuses it: {command}, '
        f"started in {config.app}",
        f'make "{_LINK}" in the Start menu\'s Programs: {command}, started in {config.app}, '
        f"AppUserModelID {APP_USER_MODEL_ID}",
    )
    return Step("make the two shortcuts", done, do, commands)


def _account(system: System) -> str:
    parts: list[str] = []
    for name in ("USERDOMAIN", "USERNAME"):
        value = system.env(name)
        if not value:
            raise RuntimeError(
                "the Windows account name could not be read: "
                f"the environment variable {name} is not set"
            )
        parts.append(value)
    return "\\".join(parts)


def _task_definition(system: System, config: SetupConfig) -> TaskDefinition:
    return TaskDefinition(
        name=TASK_NAME,
        user=_account(system),
        program=_pythonw(config),
        arguments=("-m", "stevens_assistant.core", str(config.core)),
        start_in=config.app,
    )


def _same_task(found: TaskDefinition, wanted: TaskDefinition) -> bool:
    """Equal but for the account's case, which Windows ignores and Task Scheduler may change."""
    return replace(found, user=found.user.casefold()) == replace(
        wanted, user=wanted.user.casefold()
    )


def logon_task(config: SetupConfig) -> Step:
    def done(system: System) -> bool:
        task = system.task(TASK_NAME)
        return task is not None and _same_task(task[0], _task_definition(system, config))

    def do(system: System) -> None:
        system.register_task(_task_definition(system, config))

    line = subprocess.list2cmdline(
        [str(_pythonw(config)), "-m", "stevens_assistant.core", str(config.core)]
    )
    commands = (
        f'register the scheduled task "{TASK_NAME}", disabled, at the logon of '
        rf"%USERDOMAIN%\%USERNAME%: {line}, started in {config.app}",
    )
    return Step("set the assistant to start with Windows", done, do, commands)


START_LIMIT_SECONDS = 60.0
"""How long step 13 lets the core take to log that it has started: a limit, not a wait, since the
step goes on the moment the line is written. The same bound as step 3's."""
STARTED = "the core has started"
"""`stevens_assistant.core`'s line once it is up, which setup cannot import."""
_COULD_NOT_START = "the core could not start"


def started_event(core: PureWindowsPath) -> str:
    """`stevens_assistant.core.__main__.started_event_name(core)`: the event the core sets after its
    started line. It takes `core` to be resolved already."""
    key = hashlib.sha256(str(core).casefold().encode()).hexdigest()[:16]
    return rf"Local\stevens-assistant-{key}-started"


def _core_log(config: SetupConfig) -> PureWindowsPath:
    return config.core / "logs" / "core.log"


def _since(log: str, before: str) -> str:
    """What the core has logged since `before` was read: all of it where the log has rolled over
    to a new file since."""
    return log[len(before) :] if log.startswith(before) else log


def _outcome(new: str, log: PureWindowsPath) -> bool:
    """Whether the new lines say the core started; raises at a line that says it could not."""
    for line in new.splitlines():
        if line.endswith(f": {STARTED}"):
            return True
        if f": {_COULD_NOT_START}" in line:
            raise RuntimeError(
                f"the assistant could not start ({line.partition(': ')[2]}); its log is {log}"
            )
    return False


def start(
    config: SetupConfig, *, clock: Callable[[], float] = time.monotonic
) -> Step:
    """Step 13: the task is enabled and started, and the step ends when the core logs that it has
    started. It reads the log on the core's started event, and on the core folder's change notice,
    which a core that could not start raises as it exits and closes its log (rule changes 44 to 47:
    triggers, not a poll)."""
    log = _core_log(config)

    def done(system: System) -> bool:
        return False

    def confirmed(system: System, watch: Watch, before: str) -> None:
        """Ends on the core's started line; raises at its "could not start" line or the limit."""
        deadline = clock() + START_LIMIT_SECONDS
        while True:
            if _outcome(_since(system.read_file(log) or "", before), log):
                return
            left = deadline - clock()
            if left <= 0 or not watch.wait(left):
                break
        if _outcome(_since(system.read_file(log) or "", before), log):
            return
        raise RuntimeError(
            f"the assistant did not start within {START_LIMIT_SECONDS:.0f} s: "
            f'the core had not logged "{STARTED}" in {log} after its task started'
        )

    def started(system: System) -> None:
        """Waits on the core's line, with the watch made before the start, so no line is missed.
        Any failure once the task has started stops it, so no core is left running unconfirmed."""
        with system.watch(config.core, started_event(system.resolve(config.core))) as watch:
            before = system.read_file(log) or ""
            system.start_task(TASK_NAME)
            try:
                confirmed(system, watch, before)
            except BaseException:
                system.stop_task(TASK_NAME)
                raise

    def do(system: System) -> None:
        system.enable_task(TASK_NAME)
        try:
            started(system)
        except BaseException:
            # Disabled again, so a logon does not start a core that would not start now.
            system.disable_task(TASK_NAME)
            raise

    commands = (
        f'enable and start the scheduled task "{TASK_NAME}"',
        f'wait up to {START_LIMIT_SECONDS:.0f} s for the line "{STARTED}" in {log}, '
        "written after the start",
    )
    return Step("start the assistant", done, do, commands)


def _remove_task() -> Step:
    def done(system: System) -> bool:
        return system.task(TASK_NAME) is None

    def do(system: System) -> None:
        task = system.task(TASK_NAME)
        if task is None:
            return
        if task[1] is TaskState.RUNNING:
            system.stop_task(TASK_NAME)
        system.unregister_task(TASK_NAME)

    commands = (f'stop and unregister the scheduled task "{TASK_NAME}"',)
    return Step("remove the logon task", done, do, commands)


def _remove_shortcuts() -> Step:
    def present(system: System) -> list[PureWindowsPath]:
        paths = [system.known_folder(folder) / _LINK for folder in _LINK_FOLDERS]
        return [path for path in paths if system.shortcut(path) is not None]

    def done(system: System) -> bool:
        return not present(system)

    def do(system: System) -> None:
        for path in present(system):
            system.delete_file(path)

    commands = (
        f'delete "{_LINK}" from the Desktop',
        f'delete "{_LINK}" from the Start menu\'s Programs',
    )
    return Step("remove the two shortcuts", done, do, commands)


def _remove_uri_scheme() -> Step:
    def done(system: System) -> bool:
        return (
            system.registry(_SCHEME, "URL Protocol") is None
            and system.registry(_SCHEME_COMMAND, "") is None
        )

    def do(system: System) -> None:
        system.delete_registry_key(_SCHEME)

    commands = (f"delete the key HKCU\\{_SCHEME} and its subkeys",)
    return Step("remove the URI scheme", done, do, commands)


def remove(config: SetupConfig) -> list[Step]:
    """`remove`: the task, both shortcuts and the URI scheme; the folders stay."""
    return [_remove_task(), _remove_shortcuts(), _remove_uri_scheme()]
