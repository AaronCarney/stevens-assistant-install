"""The pinned artefacts: the machine's check, `uv sync`, `npm ci`, PowerShellGet and
ExchangeOnlineManagement (the design, "Pieces" and steps 1 and 4 to 7; E9.5 outcome 2).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PureWindowsPath

from stevens_setup.plan import CommandFailed, SetupConfig, Step
from stevens_setup.system import QUESTION_CEILING, Completed, System, no_answer

LOCK_FILE = Path(__file__).with_name("windows-packages.lock.json")
"""The versions of the packages setup installs in Windows PowerShell 5.1, each with
the SHA-256 of its file, which `scripts/audit.sh` checks (choices CH-46)."""


@dataclass(frozen=True)
class WindowsPackage:
    name: str
    kind: str
    """`provider` for the NuGet provider, `module` for a Gallery module."""
    version: str
    url: str
    sha256: str


def windows_packages(lock: Path = LOCK_FILE) -> tuple[WindowsPackage, ...]:
    return tuple(
        WindowsPackage(p["name"], p["kind"], p["version"], p["url"], p["sha256"])
        for p in json.loads(lock.read_text(encoding="utf-8"))["packages"]
    )


def _package(name: str) -> WindowsPackage:
    return next(p for p in windows_packages() if p.name == name)


MGRAPHCTL_VERSION = "0.6.0"
"""Also the `programs` group's pin in `pyproject.toml`, which is what installs it."""
_MODULES = (_package("PowerShellGet"), _package("ExchangeOnlineManagement"))
"""What the Exchange step installs, in this order: Microsoft asks for PowerShellGet first."""

WINDOWS_11_BUILD = 22000
CLAUDE_CODE_MINIMUM = "2.1.354"
"""The lowest Claude Code step 1 accepts: the last of the changelog's fixes of races in which sessions
sharing one sign-in, as the core's do, sign each other out or lose `.claude.json` on Windows (Stevens
project, `docs/research/2026-12-23-r1-87-config-dir-sign-in/findings.md`, sections 5 and 7). A
floor and not a pin, because Claude Code updates itself."""
NODE_MAJOR = 20
UV_MINIMUM = "0.13.0"
"""The lowest uv step 1 accepts: the floor of `[build-system]`'s `uv_build`, the backend uv releases
under its own version numbers, so the project names one uv line in one place. The lock was written
by uv 0.13.6 and the Windows test ran 0.14.0 (the Stevens project's `windows-results.md`)."""

_UV_SYNC = ("uv", "sync", "--frozen", "--no-dev", "--group", "programs")
# Node installs npm as `npm.cmd`, and Windows finds a `.cmd` only where the name says so.
_NPM_CI = ("npm.cmd", "ci", "--omit=dev", "--install-links")
# Node trusts the Windows certificate store, as uv and Git do, so that antivirus or a proxy that
# inspects TLS does not fail `npm ci` with UNABLE_TO_GET_ISSUER_CERT_LOCALLY. Node at its pin reads
# it.
_NPM_ENV = {"NODE_USE_SYSTEM_CA": "1"}
_MGRAPHCTL = PureWindowsPath(".venv", "Scripts", "mgraphctl.exe")

_WINDOWS = ("cmd", "/c", "ver")
_UV = ("uv", "--version")
_GIT = ("git", "--version")
# Prints the way up to the checkout's top folder: an empty line at the top itself.
_CHECKOUT = ("git", "rev-parse", "--show-cdup")
_NODE = ("node", "--version")
# Through `cmd`, which finds `claude.exe` and an npm install's `claude.cmd` alike.
_CLAUDE = ("cmd", "/c", "claude", "--version")

_POWERSHELL_PATH = r"System32\WindowsPowerShell\v1.0\powershell.exe"
# Bypass for this process only, as the core's Exchange route has it: under Windows' default
# `Restricted` policy, 5.1 cannot load a script module such as PowerShellGet, and the setup sets no
# policy that outlives it (E9.5 rehearsal, 2026-12-23). A Group Policy setting still wins over it.
_PS_OPTIONS = ("-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command")

# 5.1's own module path for all users (learn.microsoft.com, about_PSModulePath for 5.1): Program
# Files and `$PSHOME`, read at run time. His Documents, 5.1's third place, is left out, because
# OneDrive can back it up and a copy there is not the one setup installs. A 5.1 started under PowerShell 7 through another process
# inherits 7's folders ahead of its own, and then loads 7's modules, which 5.1 cannot run.
_RESET_MODULE_PATH = (
    "$env:PSModulePath = @("
    "(Join-Path $env:ProgramFiles 'WindowsPowerShell\\Modules'), "
    "(Join-Path $PSHOME 'Modules')) -join ';'"
)

# Microsoft's steps for PowerShellGet on 5.1 (learn.microsoft.com/powershell/gallery/powershellget/
# install-powershellget): the gallery needs TLS 1.2, and 5.1's PowerShellGet 1.0.0.1 needs the NuGet
# provider, which it would otherwise ask for at a prompt a `-NonInteractive` run cannot answer.
_TLS12 = (
    "[Net.ServicePointManager]::SecurityProtocol = "
    "[Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12"
)


def _quoted(text: str) -> str:
    """A PowerShell string that holds `text` as it is."""
    return "'" + text.replace("'", "''") + "'"


def powershell_51(system: System, script: str) -> tuple[str, ...]:
    """The command that runs `script` in Windows PowerShell 5.1, found by `SystemRoot`."""
    powershell = _powershell(system)
    if powershell is None:
        raise RuntimeError(
            "Windows PowerShell could not be found: "
            "the environment variable SystemRoot is not set"
        )
    return (powershell, *_PS_OPTIONS, script)


def _in_51(script: str) -> str:
    """A script for Windows PowerShell 5.1, on 5.1's own module path."""
    return f"{_RESET_MODULE_PATH}; {script}"


_ERROR_FILE = "ERRORFILE"
"""Stands in the elevated script for the path of the file its error goes to."""


def _as_administrator(script: str) -> str:
    """`script` run by Windows PowerShell 5.1 as administrator, after Windows' own permission prompt.
    An elevated process's output cannot be read from outside it, so `script` writes its error to a
    file, which is thrown here."""
    return (
        "$ErrorActionPreference = 'Stop'; "
        "$e = Join-Path $env:TEMP 'stevens-install-error.txt'; "
        "if (Test-Path -LiteralPath $e) { Remove-Item -Force -LiteralPath $e }; "
        f"$c = {_quoted(script)}.Replace('{_ERROR_FILE}', $e.Replace(\"'\", \"''\")); "
        "Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') -Verb RunAs -Wait "
        f"-WindowStyle Hidden -ArgumentList ('{' '.join(_PS_OPTIONS)} \"' + $c + '\"'); "
        "if (Test-Path -LiteralPath $e) { throw [IO.File]::ReadAllText($e) }"
    )


def _install_script() -> str:
    # Progress is off because 5.1 draws it so often that a large file takes minutes longer.
    # PowerShellGet 2.2.5 needs PackageManagement 1.4.4 or later, so that goes in first, at its pin.
    modules = "; ".join(
        f"Install-Module -Name {p.name} -RequiredVersion {p.version} -Repository PSGallery "
        "-Scope AllUsers -Force -AllowClobber"
        for p in (_package("PackageManagement"), *_MODULES)
    )
    return _in_51(
        "$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'; "
        f"try {{ {_TLS12}; Install-PackageProvider -Name NuGet "
        f"-RequiredVersion {_package('NuGet').version} -Scope AllUsers -Force; {modules} }} "
        f"catch {{ [IO.File]::WriteAllText('{_ERROR_FILE}', [string]$_) }}"
    )


_PS_VERSION = _in_51("$PSVersionTable.PSVersion.ToString()")

# Finding nothing is an answer, not a failure, so the script ends with `exit 0`.
_GET_MODULES = _in_51(
    f"Get-Module -ListAvailable -Name {', '.join(p.name for p in _MODULES)} | "
    'ForEach-Object { "$($_.Name) $($_.Version)" }; exit 0'
)


def _shown(command: Sequence[str], cwd: PureWindowsPath | None = None) -> str:
    line = " ".join(command)
    return f"in {cwd}: {line}" if cwd else line


def _shown_powershell(script: str) -> str:
    return _shown((f"%SystemRoot%\\{_POWERSHELL_PATH}", *_PS_OPTIONS, f'"{script}"'))


PACKAGES_CEILING = 20 * 60.0
"""In seconds: the ceiling of `uv sync` and of `npm ci`, each run of it."""
MODULE_CEILING = 15 * 60.0
"""In seconds: the ceiling of the install of the PowerShell modules, each run of it, the wait for
his answer to Windows' permission prompt included."""

NETWORK_WAIT_SECONDS = 120.0
"""The ceiling on the wait for Windows to report internet access before a step's one retry. A
ceiling and not a wait: `System.wait_network` returns the moment Windows reports it. The retry runs
at the ceiling too, since Windows reports no connection where its own probe fails through a proxy
(Microsoft's NCSI FAQ, "Reasons for network probe failure"), though the connection works."""

# What a program prints when it fails on the network, matched in its output and errors. Only a
# failure that matches one is run again. Each phrase matches with case ignored and any run of
# spaces or line breaks between its words, since Windows PowerShell 5.1 wraps an error record at
# the console's width.
_NETWORK_PHRASES = (
    # Windows PowerShell 5.1's Invoke-WebRequest: .NET Framework's WebException messages, one per
    # WebExceptionStatus (name resolution, connect, closed or reset connection, time-out, trust,
    # secure channel: the last as `The request was aborted: Could not create SSL/TLS secure
    # channel.`, net_requestaborted and net_webstatus_SecureChannelFailure in the .NET Framework
    # reference source, System/System.txt), the SocketException ones they wrap, and PowerShell 7's
    # HttpRequestException.
    "The remote name could not be resolved",
    "The proxy name could not be resolved",
    "Unable to connect to the remote server",
    "The underlying connection was closed",
    "An existing connection was forcibly closed",
    "No connection could be made because the target machine actively refused",
    "A connection attempt failed",
    "The operation has timed out",
    "Could not establish trust relationship",
    "Could not create SSL/TLS secure channel",
    "No such host is known",
    "An error occurred while sending the request",
    # PowerShellGet and PackageManagement, which say no more than this where the Gallery or the
    # provider feed cannot be reached; the versions asked for are pinned, so they are there to find.
    "Unable to resolve package source",
    "No match was found for the specified search criteria",
    # uv: its own `Failed to fetch` and `Failed to download distribution due to network timeout`
    # (in uv 0.13.6's binary), and the lines of the Rust HTTP client it builds on, reqwest
    # (`error sending request`, `dns error`, `tcp connect error`) and the system's below it.
    "Failed to fetch",
    "network timeout",
    "error sending request",
    "dns error",
    "tcp connect error",
    "connection reset",
    "connection refused",
    "timed out",
    # npm 11.19.1's minipass-fetch 5.0.2, on a request past its time-out: `network timeout at:
    # <url>` (lib/index.js), matched by `network timeout` above.
)
_NETWORK_ERRORS = (
    *(re.compile(r"\s+".join(map(re.escape, p.split())), re.IGNORECASE) for p in _NETWORK_PHRASES),
    # npm: Node's system error codes for the network (nodejs.org/api/errors.html, "Common system
    # errors", and getaddrinfo's EAI_AGAIN), and Node's ERR_SOCKET_TIMEOUT, which npm 11.19.1's
    # lib/utils/error-message.js counts as a network error, printed as `npm error code ...`; case
    # kept.
    re.compile(r"\b(ECONNRESET|ETIMEDOUT|ENOTFOUND|EAI_AGAIN|ECONNREFUSED|ERR_SOCKET_TIMEOUT)\b"),
)


def _matches(patterns: Sequence[re.Pattern[str]], result: Completed) -> bool:
    return any(pattern.search(text) for pattern in patterns for text in (result.err, result.out))


RETRIED = (
    "run once more where it fails on the network, at once or, where Windows reports no internet "
    f"connection, once it reports one or {NETWORK_WAIT_SECONDS:.0f} s have passed"
)
"""What a dry run's line adds for a command `run_retried` runs."""


NETWORK_LOST_LINE = (
    "Windows reports no internet connection. "
    "Please check the Wi-Fi. The install will carry on by itself."
)
"""What Stevens is told before the wait for the network, where Windows reports none."""
_STILL_NO_NETWORK = "Windows also reported no internet connection."
"""What the error of a retry that fails after that wait ends with, where Windows still reports
none."""
_NOT_KNOWN = (OSError, RuntimeError, ValueError)
"""What a check of the network raises where it cannot say, ValueError
for a file that is not UTF-8 among them. The program's own error counts for more than the check's,
so the one retry then runs."""


def _say(line: str) -> None:
    """A line to Stevens in the window mid-step, as `signins` prints his."""
    print(line, flush=True)


def _no_network(system: System) -> bool:
    """Whether Windows reports no internet connection; False where it cannot say."""
    try:
        return not system.network_up()
    except _NOT_KNOWN:
        return False


def _await_network(system: System) -> None:
    _say(NETWORK_LOST_LINE)
    try:
        system.wait_network(NETWORK_WAIT_SECONDS)
    except _NOT_KNOWN:
        pass


def run_retried(
    system: System,
    command: Sequence[str],
    cwd: PureWindowsPath | None = None,
    *,
    ceiling: float,
    env: Mapping[str, str] | None = None,
) -> Completed:
    """The command's result. One that reaches `ceiling`, in seconds, raises TimeoutError and is not
    run again. Where it fails with a network error, it runs the command once more:
    at once, or, where Windows reports no internet connection, after telling Stevens and waiting up
    to `NETWORK_WAIT_SECONDS` for it, whatever Windows reports by then. Where that run fails too and
    Windows still reports none, the result's errors end by saying so.
    Where the network's state cannot be read, it runs the command once more at once, so that the
    program's own error is the one shown."""
    result = system.run(command, cwd, env=env, ceiling=ceiling)
    if result.code == 0:
        return result
    if _matches(_NETWORK_ERRORS, result):
        offline = _no_network(system)
        if offline:
            _await_network(system)
        result = system.run(command, cwd, env=env, ceiling=ceiling)
        if offline and result.code != 0 and _no_network(system):
            said = result.err.strip() or result.out.strip()
            result = replace(result, err=f"{said}\n{_STILL_NO_NETWORK}")
        return result
    return result


def _checked(
    system: System,
    command: Sequence[str],
    cwd: PureWindowsPath | None = None,
    *,
    ceiling: float = QUESTION_CEILING,
    retry: bool = False,
    env: Mapping[str, str] | None = None,
) -> str:
    """The command's output; raises where it does not exit 0. With `retry`, a download, it is run
    by `run_retried`; else once, by `system.run`."""
    try:
        if retry:
            result = run_retried(system, command, cwd, ceiling=ceiling, env=env)
        else:
            result = system.run(command, cwd, env=env, ceiling=ceiling)
    except TimeoutError as error:
        raise CommandFailed(
            f"a program the step runs {no_answer(ceiling)}", command, reason=str(error)
        ) from error
    if result.code != 0:
        said = (result.err.strip() or result.out.strip())[-2000:]
        raise CommandFailed(
            f"a program the step runs failed: `{_shown(command)}` exited {result.code}: {said}",
            command,
            result.out,
            result.err,
        )
    return result.out


def _answer(
    system: System, command: Sequence[str], cwd: PureWindowsPath | None = None
) -> Completed | None:
    """The command's result, or None where its program is not there or it fails. Raises TimeoutError
    where it gives no answer in time."""
    try:
        result = system.run(command, cwd, ceiling=QUESTION_CEILING)
    except TimeoutError:
        raise
    except OSError:
        return None
    return result if result.code == 0 else None


def _powershell(system: System) -> str | None:
    root = system.env("SystemRoot")
    return str(PureWindowsPath(root, _POWERSHELL_PATH)) if root else None


def _version(parts: Sequence[str]) -> tuple[int, ...]:
    return tuple(int(part) for part in parts)


def _missing(system: System, config: SetupConfig) -> tuple[list[str], list[str]]:
    """What is missing, and the programs that were found but gave no answer in time."""
    missing: list[str] = []
    silent: list[str] = []

    def ask(
        name: str, command: Sequence[str], cwd: PureWindowsPath | None = None
    ) -> Completed | None:
        try:
            return _answer(system, command, cwd)
        except TimeoutError:
            silent.append(name)
            return None

    ver = ask("Windows", _WINDOWS)
    build = re.search(r"\b10\.0\.(\d+)", ver.out) if ver else None
    if "Windows" not in silent and (build is None or int(build[1]) < WINDOWS_11_BUILD):
        missing.append(f"Windows 11")

    uv = ask("uv", _UV)
    uv_version = re.match(r"uv (\d+)\.(\d+)\.(\d+)", uv.out.strip()) if uv else None
    if uv is None and "uv" not in silent:
        missing.append(f"uv")
    elif uv is not None and (uv_version is None or _version(uv_version.groups()) < _version(UV_MINIMUM.split("."))):
        found = ".".join(uv_version.groups()) if uv_version else repr(uv.out.strip())
        missing.append(f"uv {UV_MINIMUM} or later (found {found})")

    git = ask("Git", _GIT) is not None
    if not git and "Git" not in silent:
        missing.append(f"Git")
    if not system.is_folder(config.app):
        missing.append(f"a git checkout at {config.app} (there is no such folder)")
    elif git:
        top = ask("Git", _CHECKOUT, config.app)
        if "Git" not in silent and (top is None or top.out.strip()):
            missing.append(f"a git checkout at {config.app}")

    node = ask("Node", _NODE)
    major = re.match(r"v(\d+)\.", node.out.strip()) if node else None
    if "Node" not in silent and (major is None or int(major[1]) < NODE_MAJOR):
        missing.append(f"Node {NODE_MAJOR} or later")

    powershell = _powershell(system)
    version = ask("Windows PowerShell", (powershell, *_PS_OPTIONS, _PS_VERSION)) if powershell else None
    if "Windows PowerShell" not in silent and (
        version is None or not version.out.strip().startswith("5.1.")
    ):
        missing.append(f"Windows PowerShell 5.1")

    claude = ask("Claude Code", _CLAUDE)
    claude_version = re.match(r"(\d+)\.(\d+)\.(\d+)", claude.out.strip()) if claude else None
    if claude is None and "Claude Code" not in silent:
        missing.append(f"Claude Code")
    elif claude is not None and (
        claude_version is None
        or _version(claude_version.groups()) < _version(CLAUDE_CODE_MINIMUM.split("."))
    ):
        found = ".".join(claude_version.groups()) if claude_version else repr(claude.out.strip())
        missing.append(f"Claude Code {CLAUDE_CODE_MINIMUM} or later (found {found})")

    return missing, silent


def check_machine(config: SetupConfig) -> Step:
    def done(system: System) -> bool:
        return False  # A check puts nothing in place, so every install runs it.

    def do(system: System) -> None:
        missing, silent = _missing(system, config)
        said = [f"missing on this machine: {'; '.join(missing)}"] if missing else []
        if silent:
            said.append(f"{', '.join(silent)} {no_answer(QUESTION_CEILING)}")
        if said:
            raise RuntimeError("; ".join(said))

    commands = (
        _shown(_WINDOWS),
        f"{_shown(_UV)}, which must read {UV_MINIMUM} or later",
        _shown(_GIT),
        _shown(_CHECKOUT, config.app),
        f"{_shown(_NODE)}, which must read v{NODE_MAJOR} or later",
        _shown_powershell(_PS_VERSION),
        f"{_shown(_CLAUDE)}, which must read {CLAUDE_CODE_MINIMUM} or later",
    )
    return Step("check the machine", done, do, commands)


def uv_sync(config: SetupConfig) -> Step:
    mgraphctl = str(config.app / _MGRAPHCTL)

    def done(system: System) -> bool:
        # Always run: an update can change the lock while mgraphctl's version stays, and a sync of
        # an environment already in step changes nothing.
        return False

    def do(system: System) -> None:
        _checked(system, _UV_SYNC, config.app, ceiling=PACKAGES_CEILING, retry=True)
        try:
            printed = _checked(system, (mgraphctl, "--version"), config.app).strip()
        except OSError as error:
            raise RuntimeError(
                f"the mail and calendar program did not start: mgraphctl: {error}"
            ) from error
        found = re.search(r"mgraphctl (\d[\w.+-]*)", printed)
        if found is None or found[1] != MGRAPHCTL_VERSION:
            read = found[1] if found else repr(printed)
            raise RuntimeError(
                "the mail and calendar program is the wrong version: "
                f"mgraphctl is {read}, not {MGRAPHCTL_VERSION}"
            )

    commands = (
        f"{_shown(_UV_SYNC, config.app)}, {RETRIED}",
        f"{_shown((mgraphctl, '--version'), config.app)}, which must read {MGRAPHCTL_VERSION}",
    )
    return Step("install the Python packages", done, do, commands)


def npm_ci(config: SetupConfig) -> Step:
    def done(system: System) -> bool:
        # Always run: `npm ci` rebuilds `node_modules` from the lockfile, so it is safe to repeat,
        # and only it knows that an update's lockfile has been installed.
        return False

    def do(system: System) -> None:
        _checked(
            system, _NPM_CI, config.app, ceiling=PACKAGES_CEILING, retry=True, env=_NPM_ENV
        )

    shown = (
        f"{_shown(_NPM_CI, config.app)}, "
        f"with {' '.join(f'{k}={v}' for k, v in _NPM_ENV.items())}, {RETRIED}"
    )
    return Step("install the Node packages", done, do, (shown,))


ADMINISTRATOR_LINE = (
    "Windows will ask whether to allow Windows PowerShell to make changes. Please choose Yes."
)
"""What Stevens is told before Windows' permission prompt."""


def exchange_module(config: SetupConfig) -> Step:
    """PowerShellGet and ExchangeOnlineManagement at their pins, for all users, in 5.1's own folder
    under Program Files, which OneDrive does not touch. That takes an administrator, so both go in
    behind one permission prompt."""
    install = _install_script()
    pins = [f"{p.name} {p.version}" for p in _MODULES]

    def run_script(system: System, script: str, retry: bool = False) -> str:
        ceiling = MODULE_CEILING if retry else QUESTION_CEILING
        return _checked(system, powershell_51(system, script), ceiling=ceiling, retry=retry)

    def missing(system: System) -> list[str]:
        found = {line.strip() for line in run_script(system, _GET_MODULES).splitlines()}
        return [pin for pin in pins if pin not in found]

    def done(system: System) -> bool:
        return not missing(system)

    def do(system: System) -> None:
        _say(ADMINISTRATOR_LINE)
        run_script(system, _as_administrator(install), retry=True)
        if left := missing(system):
            raise RuntimeError(
                f"the install did not take: {', '.join(left)} still not there after the install"
            )

    commands = (
        _shown_powershell(_GET_MODULES),
        f"as administrator, after Windows' permission prompt: {_shown_powershell(install)}, "
        f"{RETRIED}",
    )
    return Step("install the Exchange tools", done, do, commands)
