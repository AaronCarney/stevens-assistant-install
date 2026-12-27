"""`python -m stevens_setup install | update | first-run | remove | stop` (the design, "Interface").

Each command prints its `Report`, each step's name and outcome with its error, and exits 0 where no
step failed and 1 otherwise; `install-all` exits 3 where it finished but a step that went on had a
real failure. Each command but a dry run also appends what it printed, after the time
and the command's name, to `setup\\setup.log` in the core folder (the design, "When a step
fails"), with the command and the end of the output of each step whose command failed. The three folders are the design's, under `%LOCALAPPDATA%` ("Data"), found through the
known-folder lookup.
"""

from __future__ import annotations

import argparse
import io
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from pathlib import PureWindowsPath

from stevens_setup import marks, programs, update, windows
from stevens_setup.plan import (
    CommandFailed,
    Report,
    SetupConfig,
    Step,
    StepResult,
    install_all_steps,
    run,
    steps,
)
from stevens_setup.report import (
    FAILURE_NAME,
    FailureFile,
    InstallReport,
    command_text,
    report_path,
)
from stevens_setup.system import KnownFolder, System

PRODUCT_FOLDER = "StevensAssistant"
LOG = "setup.log"
WENT_ON_AFTER_A_FAILURE = 3
"""`install-all`'s exit code where it finished and a step that went on failed. Not 2, which argparse
and uv use."""
LONGEST_PROBLEM = 200
"""In characters: the most of an error the window shows."""


def now() -> datetime:
    """The local time with its offset, which each `setup.log` entry starts with."""
    return datetime.now().astimezone()


def parser() -> argparse.ArgumentParser:
    parse = argparse.ArgumentParser(prog="stevens_setup")
    commands = parse.add_subparsers(dest="command", required=True)
    install = commands.add_parser("install")
    install.add_argument("--client-id", required=True)
    install.add_argument("--tenant", required=True)
    install.add_argument("--address", required=True)
    install.add_argument("--dry-run", action="store_true")
    install_all = commands.add_parser("install-all")
    install_all.add_argument("--client-id", required=True)
    install_all.add_argument("--tenant", required=True)
    install_all.add_argument("--address", required=True)
    update = commands.add_parser("update")
    update.add_argument("--dry-run", action="store_true")
    commands.add_parser("first-run")
    commands.add_parser("remove")
    commands.add_parser("stop")
    return parse


def folders(system: System) -> tuple[PureWindowsPath, PureWindowsPath, PureWindowsPath]:
    """The laptop repository, the core folder and the working folder: `app`, `core` and `work` in
    `%LOCALAPPDATA%\\StevensAssistant` (the design, "Data")."""
    root = system.known_folder(KnownFolder.LOCAL_APP_DATA) / PRODUCT_FOLDER
    return root / "app", root / "core", root / "work"


def _config(system: System, values: tuple[str, str, str]) -> SetupConfig:
    app, core, work = folders(system)
    client_id, tenant, address = values
    return SetupConfig(app, core, work, client_id, tenant, address)


def _held(system: System) -> SetupConfig:
    """The folders, with the values `core.toml` holds."""
    _, core, _ = folders(system)
    return _config(system, programs.held_values(system, core))


def format_report(report: Report, *, logged: bool = False) -> str:
    """Each step's name and outcome with its error; for `setup.log`, also a failed command and the
    end of what it printed."""
    lines: list[str] = []
    for result in report.results:
        lines.append(f"{result.name}: {result.outcome}")
        if result.outcome in ("would run", "failed"):
            lines += [f"    {command}" for command in result.commands]
        if result.error is not None:
            lines.append(f"    error: {result.error}")
        if logged and isinstance(result.exception, CommandFailed):
            lines += [f"    {line}" for line in command_text(result.exception).splitlines()]
    lines += [f"report error: {error}" for error in report.report_errors]
    return "\n".join(lines)


def _log(system: System, config: SetupConfig, command: str, text: str) -> None:
    """Appends the time, the command and the text to `setup.log`. A log that cannot be written is
    said and changes nothing else."""
    folder = marks.marks_folder(config)
    entry = f"{now().isoformat(timespec='seconds')} {command}\n{text}\n\n"
    try:
        system.make_folder(folder)
        system.append_file(folder / LOG, entry)
    except Exception as error:  # noqa: BLE001 - the log is a copy of the output, which was printed
        print(f"{command}: could not write {folder / LOG}: {error}", file=sys.stderr, flush=True)


def _reported(
    system: System, config: SetupConfig, command: str, report: Report, *, dry_run: bool
) -> int:
    """Prints the report, logs it unless it is a dry run's, and gives the exit code."""
    print(format_report(report), flush=True)
    if not dry_run:
        _log(system, config, command, format_report(report, logged=True))
    return 0 if report.ok else 1


_DRY_RUN_INSTALL = (
    "install --dry-run, as a new process, from the current commit before any pull: the steps shown "
    "are the current commit's, and the pulled commit's may differ:"
)


def _problem(error: str | None) -> str:
    """An error's first line, cut for the window; `install-failure.txt` holds the whole."""
    first = next(iter((error or "").strip().splitlines()), "it gave no reason")
    return first if len(first) <= LONGEST_PROBLEM else first[: LONGEST_PROBLEM - 3] + "..."


def window_line(result: StepResult) -> str:
    """The one plain line the install window shows for a step as it ends. install.ps1 reads
    `<step>: failed: <problem>`."""
    match result.outcome:
        case "failed":
            return f"{result.name}: failed: {_problem(result.error)}"
        case "went on":
            return f"{result.name}: not finished, the install went on: {_problem(result.error)}"
        case outcome:
            return f"{result.name}: {outcome}"


def _kept(part: str, write: Callable[[], None]) -> tuple[str, ...]:
    """Runs a write whose failure stops nothing, and gives that failure as a report error."""
    try:
        write()
    except Exception as error:  # noqa: BLE001 - the report's failure is not the install's
        return (f"{part}: {error}",)
    return ()


def _install_all(system: System, values: tuple[str, str, str]) -> int:
    """`_run_install_all`, with an error raised outside its steps kept in `install-failure.txt` too.
    The earlier run's file goes first, so that none is ever read as this run's."""
    app, _, _ = folders(system)
    failures = FailureFile(system, app.parent / FAILURE_NAME, now)
    cleared = _kept(f"an earlier {FAILURE_NAME}", failures.clear)
    try:
        return _run_install_all(system, values, failures, cleared)
    except Exception as error:
        _kept(FAILURE_NAME, lambda: failures.add_unstepped(error))
        raise


def _run_install_all(
    system: System, values: tuple[str, str, str], failures: FailureFile, cleared: tuple[str, ...]
) -> int:
    """Runs every part in order, shows a line as each step starts its work and as it ends, writes lane-e's report and
    `install-failure.txt` as the install goes, and ends with one line: done or stopped, what is not
    finished and the report's path. A report or failure file that cannot be written stops nothing:
    each error is written to `setup.log`, and the last line says so where the report lacks
    something."""
    config = _config(system, values)
    path = report_path(config)
    install_report = InstallReport(system, path, now)
    failure_errors = list(cleared)

    def ended(result: StepResult) -> None:
        failure_errors.extend(
            _kept(f"{result.name}: {FAILURE_NAME}", lambda: failures.add(result))
        )
        print(window_line(result), flush=True)
        install_report.add(result)

    def started(step: Step) -> None:
        print(f"{step.name}: started", flush=True)

    began = _kept("the report's start", install_report.start)
    report = run(
        install_all_steps(config), system, dry_run=False, on_result=ended, on_start=started
    )
    ended_report = _kept("the report's end", lambda: install_report.finish(report))
    report_errors = (*began, *report.report_errors, *ended_report)
    went_on = [result for result in report.results if result.outcome == "went on"]
    failed = [result.name for result in went_on if not result.still_to_make]
    to_make = [result.name for result in went_on if result.still_to_make]
    if not report.ok:
        said = [
            f'The install stopped: "{report.results[-1].name}" failed. Nothing more was changed.'
        ]
    else:
        said = ["The install is done."]
        if failed:
            said.append(f"These steps failed: {', '.join(failed)}.")
        if to_make:
            said.append(f"Still to do: {', '.join(to_make)}.")
    if report_errors:
        said.append(
            f"The report at {path} could not be fully written; "
            f"what is missing is in {marks.marks_folder(config) / LOG}"
        )
    else:
        said.append(f"The report is at {path}")
    print(" ".join(said), flush=True)
    logged = replace(report, report_errors=(*report_errors, *failure_errors))
    _log(system, config, "install-all", format_report(logged, logged=True))
    if not report.ok:
        return 1
    return WENT_ON_AFTER_A_FAILURE if failed else 0


def _update(system: System, *, dry_run: bool) -> int:
    config = _held(system)
    step_0 = run(update.stop_and_pull(config), system, dry_run=dry_run)
    if _reported(system, config, "update", step_0, dry_run=dry_run):
        return 1
    print(_DRY_RUN_INSTALL if dry_run else "install, as a new process:", flush=True)
    try:
        done = update.start_install(system, config, dry_run=dry_run)
    except Exception as error:  # noqa: BLE001 - said with what step 0 left, not raised bare
        said = f"install, as a new process, did not start: {error}"
        if not dry_run:
            said += "; the task is disabled, and running install enables it again"
            _log(system, config, "update", said)
        print(f"update: {said}", file=sys.stderr, flush=True)
        return 1
    if not dry_run:
        _log(system, config, "update", f"install, as a new process: exited {done.code}")
    return 0 if done.code == 0 else 1


def _command(arguments: argparse.Namespace, system: System) -> int:
    match arguments.command:
        case "install":
            values = (arguments.client_id, arguments.tenant, arguments.address)
            config = _config(system, values)
            report = run(steps(config), system, dry_run=arguments.dry_run)
            return _reported(system, config, "install", report, dry_run=arguments.dry_run)
        case "install-all":
            return _install_all(system, (arguments.client_id, arguments.tenant, arguments.address))
        case "update":
            return _update(system, dry_run=arguments.dry_run)
        case "first-run":
            config = _held(system)
            report = run(marks.first_run(config), system, dry_run=False)
            return _reported(system, config, "first-run", report, dry_run=False)
        case "remove":
            # Its steps use the folders alone, and a failed install may have left no core.toml.
            config = _config(system, ("", "", ""))
            report = run(windows.remove(config), system, dry_run=False)
            return _reported(system, config, "remove", report, dry_run=False)
        case "stop":
            # For install.ps1, before it changes the assistant's files. The next `install-all`
            # turns the task on again. It uses the folders alone, as `remove` does.
            config = _config(system, ("", "", ""))
            report = run([windows.stop_core(config)], system, dry_run=False)
            return _reported(system, config, "stop", report, dry_run=False)
        case other:
            raise ValueError(f"no command {other}")


def main(argv: list[str], system: System | None = None) -> int:
    arguments = parser().parse_args(argv)
    if system is None:
        from stevens_setup.windows_system import WindowsSystem

        system = WindowsSystem()
        # The new install writes UTF-8 (PYTHONUTF8), so this process does too: one encoding.
        for stream in (sys.stdout, sys.stderr):
            if isinstance(stream, io.TextIOWrapper):
                stream.reconfigure(encoding="utf-8")
    try:
        return _command(arguments, system)
    except Exception as error:  # noqa: BLE001 - what fails before any step runs is said, not raised
        print(f"{arguments.command}: {error}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
