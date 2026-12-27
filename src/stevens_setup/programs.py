"""`core.toml`, from which the core configures both programs at each start (the design, "Pieces" and
step 8; E9.5 outcome 3).

The file holds no scope and no secret: the scopes are in the product's code (assistant CH-24).
"""

from __future__ import annotations

import random
import tomllib
from collections.abc import Mapping
from pathlib import PureWindowsPath

from stevens_setup.plan import SetupConfig, Step
from stevens_setup.system import QUESTION_CEILING, System, no_answer

_PORTS = range(49152, 65536)
PROGRAMS = ("claude", "node")
"""The programs found on the `PATH`, by the names `Get-Command` is asked for."""
_GIVEN = ("client_id", "tenant", "address")
"""The values `install` is given, which `core_toml` compares with the file's at a later install."""


def get_command_script(name: str) -> str:
    # UTF-8 with no byte-order mark, so that a path under a name with an accent reads back as it is.
    return (
        "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
        f"(Get-Command -Name {name} -CommandType Application -ErrorAction Stop "
        "| Select-Object -First 1).Source"
    )


# Bypass for this process only: see `artefacts._PS_OPTIONS`.
_OPTIONS = ("-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command")


def _command(powershell: str, name: str) -> tuple[str, ...]:
    return (powershell, *_OPTIONS, get_command_script(name))


def _powershell(root: str) -> str:
    return str(PureWindowsPath(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"))


def _find(system: System, config: SetupConfig) -> dict[str, str]:
    """The paths of the `[programs]` table."""
    root = system.env("SystemRoot")
    if not root:
        raise RuntimeError(
            "Windows PowerShell could not be found: "
            "the environment variable SystemRoot is not set"
        )
    powershell = _powershell(root)
    found: dict[str, str] = {}
    for name in PROGRAMS:
        try:
            completed = system.run(_command(powershell, name), ceiling=QUESTION_CEILING)
        except TimeoutError as error:
            raise RuntimeError(
                f"Windows PowerShell, asked where {name} is, {no_answer(QUESTION_CEILING)}"
            ) from error
        path = completed.out.strip()
        if completed.code != 0 or not path:
            raise RuntimeError(
                "a program the assistant needs was not found: "
                f"Get-Command found no {name} on the PATH: {completed.err.strip()}"
            )
        found[name] = path
    server = config.app / "node_modules" / "@softeria" / "ms-365-mcp-server" / "dist" / "index.js"
    return {
        **found,
        "mgraphctl": str(config.app / ".venv" / "Scripts" / "mgraphctl.exe"),
        "softeria": str(server),
        "powershell": powershell,
    }


def _string(value: str) -> str:
    """`value` as a TOML basic string."""
    escaped = "".join(
        f"\\{c}" if c in '\\"' else f"\\u{ord(c):04x}" if c < " " or c == "\x7f" else c
        for c in value
    )
    return f'"{escaped}"'


def _given(config: SetupConfig) -> dict[str, str]:
    """The values compared with the file's at a later install."""
    return dict(zip(_GIVEN, (config.client_id, config.tenant, config.address), strict=True))


def _render(config: SetupConfig, port: int, programs: Mapping[str, str]) -> str:
    values = {**_given(config), "work_folder": str(config.work)}
    lines = [f"{key} = {_string(value)}" for key, value in values.items()]
    lines += [f"dashboard_port = {port}", "", "[programs]"]
    lines += [f"{key} = {_string(path)}" for key, path in programs.items()]
    return "\n".join(lines) + "\n"


def _differing(held: Mapping[str, object], config: SetupConfig) -> list[str]:
    """The keys whose value is not the one given; an address in another case is the same one."""

    def same(key: str, given: str) -> bool:
        value = held.get(key)
        if key == "address" and isinstance(value, str):
            return value.casefold() == given.casefold()
        return value == given

    return [key for key, given in _given(config).items() if not same(key, given)]


SIGN_IN_FOLDERS = ("broker", "softeria", "mgraphctl")
"""The core folder's folders that hold its Microsoft sign-ins. The core makes `broker` at every
start, before a sign-in can be made. The mail and calendar sign-in is kept in Windows' Credential
Manager and leaves no file, so once a core has started, whether one was made cannot be told from
these folders, and setup takes it that one was."""


def _sign_in_folder(system: System, config: SetupConfig) -> PureWindowsPath | None:
    """The first of the core folder's sign-in folders that is there."""
    folders = (config.core / name for name in SIGN_IN_FOLDERS)
    return next((folder for folder in folders if system.is_folder(folder)), None)


def _refuse_lost_settings(system: System, config: SetupConfig, file: PureWindowsPath) -> None:
    """Raises where `core.toml` is missing beside sign-ins an earlier install may have made: written
    anew for the address given, it would join another person's sign-ins to that address."""
    found = _sign_in_folder(system, config)
    if found is not None:
        raise ValueError(
            f"{file} is missing, but {found} is there: an earlier install's Microsoft sign-ins may "
            "be in it, and whose they are cannot be told without that file"
        )


def _refuse_another_account(
    system: System, config: SetupConfig, held: Mapping[str, object], file: PureWindowsPath
) -> None:
    """Raises where the values given are another account's: another client ID or tenant, or another
    address where a sign-in may have been made, which would join one person's sign-ins to another's
    address."""
    differing = _differing(held, config)
    if not differing:
        return
    why = "the client ID and tenant of an assistant already set up are not changed"
    if differing == ["address"]:
        found = _sign_in_folder(system, config)
        if found is None:
            return
        why = f"a Microsoft sign-in may have been made with the address held, since {found} is there"
    given = _given(config)
    values = ", ".join(
        f'{key} "{held[key]}" where "{given[key]}" was given'
        if key in held
        else f'no {key} where "{given[key]}" was given'
        for key in differing
    )
    raise ValueError(
        f"the assistant is set up for another account: {file} holds {values}; {why}"
    )


def _kept_port(held: Mapping[str, object]) -> int:
    port = held.get("dashboard_port")
    if type(port) is not int:
        raise ValueError(
            "the assistant's settings are damaged: core.toml holds no number for dashboard_port, "
            "so there is no port to keep"
        )
    return port


def _free_port(system: System) -> int:
    for port in random.sample(_PORTS, len(_PORTS)):
        if system.port_free(port):
            return port
    raise RuntimeError(
        "no free port was found for the dashboard: "
        f"no port from {_PORTS[0]} to {_PORTS[-1]} is free"
    )


def _held(system: System, file: PureWindowsPath) -> tuple[str, dict[str, object]] | None:
    """The file's text and what it holds, or None where there is no file."""
    text = system.read_file(file)
    if text is None:
        return None
    return text, tomllib.loads(text)


def held_values(system: System, core: PureWindowsPath) -> tuple[str, str, str]:
    """The client ID, tenant and address the core folder's `core.toml` holds, for `update`'s new
    `install` and for the commands that are given no values."""
    file = core / "core.toml"
    found = _held(system, file)
    if found is None:
        raise RuntimeError(f"there is no {file}: run install first")
    _, held = found
    values: list[str] = []
    for key in _GIVEN:
        value = held.get(key)
        if not isinstance(value, str) or not value:
            raise ValueError(f"{file} holds no {key}")
        values.append(value)
    client_id, tenant, address = values
    return client_id, tenant, address


def core_toml(config: SetupConfig) -> Step:
    """Step 8. At the first install the port is chosen; later the paths are rewritten and the port
    kept. A client ID or tenant that differs from the file's stops the step, and so does an address
    where a sign-in may have been made; a corrected address before that is written. A missing file
    beside a sign-in that may have been made stops it too."""
    file = config.core / "core.toml"
    # What `done` looked up, for the `do` that follows it, so that one run asks `Get-Command` once.
    looked_up: list[dict[str, str]] = []

    def done(system: System) -> bool:
        looked_up.clear()
        found = _held(system, file)
        if found is None:
            return False
        text, held = found
        if _differing(held, config):
            return False  # `do` writes a corrected address, or says which differ
        port = _kept_port(held)
        looked_up.append(_find(system, config))
        return text == _render(config, port, looked_up[0])

    def do(system: System) -> None:
        found = _held(system, file)
        if found is None:
            _refuse_lost_settings(system, config, file)
            port = _free_port(system)
        else:
            _, held = found
            _refuse_another_account(system, config, held, file)
            port = _kept_port(held)
        programs = looked_up.pop() if looked_up else _find(system, config)
        system.write_file(file, _render(config, port, programs))

    powershell = _powershell("%SystemRoot%")
    commands = (
        *(f'{powershell} {" ".join(_OPTIONS)} "{get_command_script(n)}"' for n in PROGRAMS),
        f"write {file}",
    )
    return Step("write the assistant's settings", done, do, commands)
