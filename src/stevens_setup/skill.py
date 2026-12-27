"""The secretary skill: the help files his own Claude Code reads to explain the secretary and point
him to its window, copied from the app folder's `docs/client/stevens-secretary` to
`%USERPROFILE%\\.claude\\skills\\stevens-secretary`, replacing only that folder (meta, 2026-12-24
23:39, on lane-h's note 2337). No step needs an administrator. A copy that fails does not stop the
install: the assistant runs without it."""

from __future__ import annotations

from pathlib import PureWindowsPath

from stevens_setup.plan import CommandFailed, SetupConfig, Step
from stevens_setup.system import QUESTION_CEILING, System, no_answer

NAME = "add the secretary skill"
_POWERSHELL_PATH = r"System32\WindowsPowerShell\v1.0\powershell.exe"
_PS_OPTIONS = ("-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command")


def _quoted(path: PureWindowsPath) -> str:
    return "'" + str(path).replace("'", "''") + "'"


def copy_script(app: PureWindowsPath) -> str:
    """Windows PowerShell's script: removes his skills folder's `stevens-secretary` where it is
    there, and copies the app's in its place. Each folder name is joined, not written with a
    backslash, so the script also runs under PowerShell 7 off Windows, as its test runs it."""
    source = app / "docs" / "client" / "stevens-secretary"
    return (
        "$ErrorActionPreference = 'Stop'; "
        "$skills = Join-Path (Join-Path $env:USERPROFILE '.claude') 'skills'; "
        "$d = Join-Path $skills 'stevens-secretary'; "
        "if (Test-Path -LiteralPath $d) { Remove-Item -LiteralPath $d -Recurse -Force }; "
        "New-Item -ItemType Directory -Force -Path $skills | Out-Null; "
        f"Copy-Item -LiteralPath {_quoted(source)} -Destination $d -Recurse"
    )


def shown(app: PureWindowsPath) -> str:
    """What a dry run reports."""
    return " ".join((f"%SystemRoot%\\{_POWERSHELL_PATH}", *_PS_OPTIONS, f'"{copy_script(app)}"'))


def secretary_skill(config: SetupConfig) -> Step:
    def done(system: System) -> bool:
        # Always run: the copy replaces the folder whole, so it is safe to repeat, and an install
        # of a new release brings the release's skill.
        return False

    def do(system: System) -> None:
        root = system.env("SystemRoot")
        if not root:
            raise RuntimeError(
                "Windows PowerShell could not be found: "
                "the environment variable SystemRoot is not set"
            )
        command = (str(PureWindowsPath(root, _POWERSHELL_PATH)), *_PS_OPTIONS, copy_script(config.app))
        try:
            result = system.run(command, ceiling=QUESTION_CEILING)
        except TimeoutError as error:
            raise CommandFailed(
                f"the copy of the skill to your skills folder {no_answer(QUESTION_CEILING)}",
                command,
                reason=str(error),
            ) from error
        if result.code != 0:
            said = (result.err.strip() or result.out.strip()).splitlines()
            why = said[0] if said else f"PowerShell exited {result.code} and printed nothing"
            raise CommandFailed(
                f"the skill could not be copied to your skills folder ({why})",
                command,
                result.out,
                result.err,
            )

    return Step(NAME, done, do, (shown(config.app),), stops=False)
