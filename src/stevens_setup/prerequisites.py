"""The check before install that puts Claude Code right where it is older than `CLAUDE_CODE_MINIMUM`
(the Stevens project's setup design, `docs/design/setup-and-updates.md`). Git, Node and uv are not
here: `install.ps1` installs them before the clone. "Check the machine", which runs after this,
checks them and Windows PowerShell 5.1.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PureWindowsPath

from stevens_setup.artefacts import CLAUDE_CODE_MINIMUM, run_retried
from stevens_setup.plan import CommandFailed, SetupConfig, Step
from stevens_setup.system import QUESTION_CEILING, Completed, System, no_answer

# `where` prints every match on the PATH in the order Windows takes them, `claude.exe` from the
# native installer and `claude.cmd` from npm alike; the first is the one a new window starts.
_WHERE = ("cmd", "/c", "where", "claude")
_OPEN_WINDOW = "; an open Claude Code window may have kept it from updating"
UPDATE_CEILING = 10 * 60.0
"""In seconds: the ceiling of `claude update`, each run of it."""


def _version(printed: str) -> tuple[int, ...] | None:
    found = re.match(r"(\d+)\.(\d+)\.(\d+)", printed.strip())
    return tuple(int(part) for part in found.groups()) if found else None


_MINIMUM = _version(CLAUDE_CODE_MINIMUM)


def _one_line(text: str) -> str:
    return " ".join(text.split())[-300:]


def _ask(system: System, name: str, command: Sequence[str]) -> Completed:
    """A quick question's answer. One not given in time fails the step, naming what was asked, so
    that a program that is there is never said to be missing, nor asked again."""
    try:
        return system.run(command, ceiling=QUESTION_CEILING)
    except TimeoutError as error:
        raise CommandFailed(
            f"{name} {no_answer(QUESTION_CEILING)}", command, reason=str(error)
        ) from error


def _native(system: System) -> PureWindowsPath | None:
    """Where Claude Code's native install puts its file, `%USERPROFILE%\\.local\\bin\\claude.exe`."""
    home = system.env("USERPROFILE")
    return PureWindowsPath(home, ".local", "bin", "claude.exe") if home else None


def _native_there(system: System, native: PureWindowsPath) -> bool:
    """Whether the native file exists where `where claude` did not list it. `where`'s `dir:pattern`
    form exits 0 and prints the file's path only where it is there; the folder is one argument, so
    a profile path with spaces stays whole. Unproven on Windows until the live check."""
    try:
        found = _ask(
            system,
            "the search for Claude Code",
            ("cmd", "/c", "where", f"{native.parent}:claude.exe"),
        )
    except OSError:
        return False
    return found.code == 0 and any(
        PureWindowsPath(line.strip()) == native for line in found.out.splitlines() if line.strip()
    )


@dataclass(frozen=True)
class _Found:
    """The Claude Code the step uses, the version it reports (None: unreadable), the other copies
    found, and whether its folder must be put first on his PATH, because `where` lists another copy
    first or does not list it at all."""

    path: str
    version: tuple[int, ...] | None
    others: tuple[str, ...] = ()
    repair: bool = False


def _claude_path(system: System) -> _Found:
    """The first copy `where` finds is used where it is the native file, or where there is no native
    file. Otherwise, where the native file exists but is not on the PATH or another copy comes
    before it, such as old Claude Desktop's `Claude.exe` or an npm copy, the native file is used,
    whether or not it reports its version, and the other copies found are named (plan, "Retries and
    repairs inside the steps"). Nothing is changed here; `do` puts its folder first."""
    try:
        found = _ask(system, "the search for Claude Code", _WHERE)
    except OSError as error:
        looked: OSError | None = error
        lines: list[str] = []
    else:
        looked = None
        lines = [line.strip() for line in found.out.splitlines() if line.strip()] if found.code == 0 else []
    native = _native(system)
    if native is not None and (not lines or PureWindowsPath(lines[0]) != native):
        listed = any(PureWindowsPath(line) == native for line in lines)
        if listed or _native_there(system, native):
            version = _read(system, str(native))
            others = tuple(line for line in lines if PureWindowsPath(line) != native)
            return _Found(str(native), version, others, repair=True)
    if looked is not None:
        raise RuntimeError(f"Claude Code could not be looked for ({looked})") from looked
    if not lines:
        raise RuntimeError("Claude Code is not installed on this laptop")
    return _Found(lines[0], _read(system, lines[0]))


def _also(others: tuple[str, ...]) -> str:
    """The clause a message ends with where the other copies found of Claude Code were not used."""
    if not others:
        return ""
    return f"; other copies of Claude Code were also found, which setup did not use: {', '.join(others)}"


def _read(system: System, claude: str) -> tuple[int, ...] | None:
    """The version the file at `claude` reports, read from the file and not from any running copy,
    so that an update shows with no restart. A file Windows will not run reads as None."""
    try:
        result = _ask(system, "Claude Code", ("cmd", "/c", claude, "--version"))
    except OSError:
        return None
    return _version(result.out) if result.code == 0 else None


def _new_enough(version: tuple[int, ...] | None) -> bool:
    return version is not None and _MINIMUM is not None and version >= _MINIMUM


def _shown(version: tuple[int, ...] | None) -> str:
    return ".".join(map(str, version)) if version else "unreadable"


def update_claude_code(config: SetupConfig) -> Step:
    del config  # Claude Code is found on the PATH or in its native folder, not in setup's folders.

    def done(system: System) -> bool:
        # Changes nothing: where the native folder must be put first, that repair is not yet in
        # place, so `do` runs.
        found = _claude_path(system)
        return not found.repair and _new_enough(found.version)

    def do(system: System) -> str | None:
        found = _claude_path(system)
        claude, others = found.path, found.others
        note = None
        if found.repair:
            folder = PureWindowsPath(claude).parent
            try:
                system.put_first_on_path(folder)
            except OSError as error:
                raise RuntimeError(
                    f"Setup could not make Windows use the Claude Code in {folder}"
                    f" ({error}){_also(others)}"
                ) from error
            note = f"Setup made Windows use the Claude Code in {folder}{_also(others)}"
        if _new_enough(found.version):
            return note
        update = ("cmd", "/c", claude, "update")
        try:
            updated = run_retried(system, update, ceiling=UPDATE_CEILING)
        except TimeoutError as error:
            raise CommandFailed(
                f"Claude Code's update {no_answer(UPDATE_CEILING)}{_also(others)}{_OPEN_WINDOW}",
                update,
                reason=str(error),
            ) from error
        except OSError as error:
            updated = Completed(1, "", str(error))
        if updated.code != 0:
            said = _one_line(updated.err or updated.out)
            raise CommandFailed(
                f"Claude Code {_shown(found.version)} could not update to {CLAUDE_CODE_MINIMUM} or later"
                f" ({said}){_also(others)}{_OPEN_WINDOW}",
                update,
                updated.out,
                updated.err,
            )
        after = _read(system, claude)
        if not _new_enough(after):
            raise RuntimeError(
                f"Claude Code is still {_shown(after)} after its update, older than"
                f" {CLAUDE_CODE_MINIMUM}{_also(others)}{_OPEN_WINDOW}"
            )
        return note

    commands: Sequence[str] = (
        " ".join(_WHERE),
        "where the first path found is not %USERPROFILE%\\.local\\bin\\claude.exe: that file used"
        " where cmd /c where claude lists it or"
        " cmd /c where %USERPROFILE%\\.local\\bin:claude.exe finds it, its folder put first on the"
        " user PATH and this process's, and the copies found named in the install report and in a"
        " failure",
        f"cmd /c <the file used> --version, which must read {CLAUDE_CODE_MINIMUM} or later",
        "cmd /c <the file used> update, where it does not, run once more where it fails on the network",
    )
    return Step("update Claude Code", done, do, tuple(commands))


def steps(config: SetupConfig) -> list[Step]:
    """The part `install-all` runs first, before "check the machine"."""
    return [update_claude_code(config)]
