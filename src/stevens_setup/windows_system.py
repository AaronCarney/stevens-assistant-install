"""`System` on Windows, by the standard library alone (Stevens project,
`docs/design/setup-and-updates.md`, "Interface" and "Pieces").

The registry is reached by `winreg`, the known folders and shortcuts by `ctypes`, and the logon task
and the process list by Windows PowerShell 5.1. What can be checked off Windows is a function of its
own.
"""

from __future__ import annotations

import codecs
import ctypes
import errno
import math
import os
import queue
import re
import signal
import socket
import subprocess
import sys
import time
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path, PureWindowsPath
from typing import Any

from stevens_setup.system import (
    QUESTION_CEILING,
    Completed,
    Watch,
    KnownFolder,
    Process,
    Shortcut,
    TaskDefinition,
    TaskState,
)

if sys.platform == "win32":
    import msvcrt
    import winreg

FOLDER_IDS: dict[KnownFolder, str] = {
    KnownFolder.LOCAL_APP_DATA: "F1B32785-6FBA-4FCF-9D55-7B8E7F157091",
    KnownFolder.DESKTOP: "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
    KnownFolder.PROGRAMS: "A77F5D77-2E2B-44C3-A6A2-ABA601054A51",
}
"""Each known folder's `KNOWNFOLDERID`."""


def guid_bytes(text: str) -> bytes:
    """A GUID's 16 bytes as Windows lays them out."""
    return uuid.UUID(text).bytes_le


# Arguments


def split_arguments(line: str) -> tuple[str, ...]:
    """A command line's arguments, split as Microsoft's C runtime splits them: the inverse of
    `subprocess.list2cmdline`."""
    arguments: list[str] = []
    current: list[str] = []
    started = quoted = False
    at = 0
    while at < len(line):
        char = line[at]
        if char == "\\":
            end = at
            while end < len(line) and line[end] == "\\":
                end += 1
            count = end - at
            # Backslashes are themselves except before a quote, where each pair is one.
            if line[end : end + 1] == '"':
                current.append("\\" * (count // 2))
                if count % 2:
                    current.append('"')
                    end += 1
            else:
                current.append("\\" * count)
            started, at = True, end
            continue
        if char == '"':
            if quoted and line[at + 1 : at + 2] == '"':
                current.append('"')
                at += 1
            else:
                quoted = not quoted
            started = True
        elif char in " \t" and not quoted:
            if started:
                arguments.append("".join(current))
                current, started = [], False
        else:
            current.append(char)
            started = True
        at += 1
    if started:
        arguments.append("".join(current))
    return tuple(arguments)


# PowerShell

_SINGLE_QUOTES = "'\u2018\u2019\u201a\u201b"
"""Every mark PowerShell reads as a single quote."""

OUTPUT_UTF8 = "stevens-setup-output:utf-8"
OUTPUT_OEM = "stevens-setup-output:oem"
"""The script's first line: whether the encoding line took effect. Constrained Language Mode refuses
it, and the output then comes in the console's OEM code page."""

_PREAMBLE = (
    # With every error stopping, a refusal is caught and the script goes on.
    "$ErrorActionPreference = 'Stop'\n"
    "try {\n"
    "    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n"
    f"    '{OUTPUT_UTF8}'\n"
    f"}} catch {{ '{OUTPUT_OEM}' }}\n"
    "$ProgressPreference = 'SilentlyContinue'\n"
)


def _text(data: bytes, encoding: str) -> str:
    return data.decode(encoding, errors="replace").replace("\r\n", "\n").replace("\r", "\n")


def decode_powershell(out: bytes, err: bytes, oem_code_page: int) -> tuple[str, str]:
    """A PowerShell script's output and errors, read in the encoding its first line names, without
    that line. Output with no such line, from a script that never began, is read as UTF-8."""
    first, _, rest = out.partition(b"\n")
    marker = first.strip().decode("ascii", errors="replace")
    if marker == OUTPUT_OEM:
        encoding = f"cp{oem_code_page}"
        try:
            codecs.lookup(encoding)
        except LookupError:
            encoding = "utf-8"
    elif marker == OUTPUT_UTF8:
        encoding = "utf-8"
    else:
        encoding, rest = "utf-8", out
    return _text(rest, encoding), _text(err, encoding)


def quote(value: str) -> str:
    """`value` as a PowerShell single-quoted string, in which nothing is expanded."""
    if "\0" in value:
        raise ValueError("a NUL cannot be passed to PowerShell")
    for mark in _SINGLE_QUOTES:
        value = value.replace(mark, mark * 2)
    return f"'{value}'"


def powershell_command(script: str, system_root: str) -> list[str]:
    """The command that runs `script` in Windows PowerShell 5.1."""
    program = PureWindowsPath(system_root) / r"System32\WindowsPowerShell\v1.0\powershell.exe"
    # Bypass for this process only: see `artefacts._PS_OPTIONS`.
    options = ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command"]
    return [str(program), *options, _PREAMBLE + script]


def _task_name(name: str) -> str:
    """`name` quoted. The cmdlets read `-TaskName` as a pattern, so a name holding one is
    refused, as is one holding a folder."""
    if not name or any(mark in name for mark in "*?[]\\"):
        raise ValueError(f"not a task's name: {name!r}")
    return quote(name)


def _matching(name: str) -> str:
    """The pipeline that finds the task, and gives nothing where there is none."""
    return (
        "Get-ScheduledTask | Where-Object "
        f"{{ $_.TaskPath -eq '\\' -and $_.TaskName -eq {_task_name(name)} }}"
    )


def register_task_script(name: str, xml: str) -> str:
    return (
        f"Register-ScheduledTask -TaskPath '\\' -TaskName {_task_name(name)} -Xml {quote(xml)}"
        " -Force | Out-Null"
    )


STATE_MARK = "stevens-setup-task-state:"
"""Begins the line that holds the task's state, so that a warning printed first is not read as it."""


def find_task_script(name: str) -> str:
    """Prints the task's state after `STATE_MARK` and then its XML, or no such line where there is
    no task."""
    return (
        f"$task = {_matching(name)}\n"
        "if ($task) {\n"
        f"    '{STATE_MARK}' + [string]$task.State\n"
        f"    Export-ScheduledTask -TaskPath '\\' -TaskName {_task_name(name)}\n"
        "}"
    )


def task_action_script(verb: str, name: str) -> str:
    """`verb` is `Enable`, `Disable`, `Start` or `Stop`."""
    return f"{verb}-ScheduledTask -TaskPath '\\' -TaskName {_task_name(name)} | Out-Null"


def unregister_task_script(name: str) -> str:
    return f"{_matching(name)} | Unregister-ScheduledTask -Confirm:$false"


PROCESSES_SCRIPT = (
    "Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath }"
    " | ForEach-Object { '{0}|{1}|{2}|{3}' -f $_.ProcessId, $_.ParentProcessId,"
    " $_.CreationDate.Ticks, $_.ExecutablePath }"
)


# The task's XML

_TASK_NAMESPACE = "http://schemas.microsoft.com/windows/2004/02/mit/task"
_NO_LIMIT = "PT0S"
_DEFAULT_LIMIT = "PT72H"
"""What a task whose XML names no time limit has."""
_DEFAULT_PRIORITY = "7"
"""What a task whose XML names no priority has."""


def _add(parent: ET.Element, tag: str, text: str | None = None) -> ET.Element:
    child = ET.SubElement(parent, tag)
    child.text = text
    return child


def _flag(value: bool) -> str:
    return "true" if value else "false"


def task_xml(task: TaskDefinition) -> str:
    """The task as Task Scheduler's XML, schema 1.2, disabled."""
    root = ET.Element("Task", {"version": "1.2", "xmlns": _TASK_NAMESPACE})

    trigger = _add(_add(root, "Triggers"), "LogonTrigger")
    _add(trigger, "Enabled", "true")
    _add(trigger, "UserId", task.user)

    principal = _add(_add(root, "Principals"), "Principal")
    principal.set("id", "Author")
    _add(principal, "UserId", task.user)
    _add(principal, "LogonType", "InteractiveToken" if task.interactive else "S4U")
    _add(principal, "RunLevel", "HighestAvailable" if task.highest_privileges else "LeastPrivilege")

    settings = _add(root, "Settings")
    _add(settings, "MultipleInstancesPolicy", "Parallel" if task.second_instance else "IgnoreNew")
    _add(settings, "DisallowStartIfOnBatteries", _flag(not task.start_on_batteries))
    _add(settings, "StopIfGoingOnBatteries", _flag(task.stop_on_batteries))
    _add(settings, "Enabled", "false")
    _add(settings, "ExecutionTimeLimit", task.time_limit or _NO_LIMIT)
    # The schema's settings are an `xs:all`, in any order; this is its listed place.
    _add(settings, "Priority", str(task.priority))
    if task.restart_count:
        restart = _add(settings, "RestartOnFailure")
        _add(restart, "Interval", f"PT{task.restart_every_minutes}M")
        _add(restart, "Count", str(task.restart_count))

    actions = _add(root, "Actions")
    actions.set("Context", "Author")
    action = _add(actions, "Exec")
    _add(action, "Command", str(task.program))
    _add(action, "Arguments", subprocess.list2cmdline(task.arguments))
    _add(action, "WorkingDirectory", str(task.start_in))
    return ET.tostring(root, encoding="unicode")


def _minutes(duration: str) -> int:
    match = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", duration)
    if match is None:
        raise ValueError(f"not a duration: {duration!r}")
    days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return days * 1440 + hours * 60 + minutes + seconds // 60


def task_from_xml(name: str, xml: str) -> TaskDefinition:
    """The definition a task's XML holds. What an export leaves out has the schema's default,
    PT72H for the time limit and 7 for the priority."""
    root = ET.fromstring(xml)

    def read(path: str, default: str = "") -> str:
        parts = "/".join(f"{{{_TASK_NAMESPACE}}}{part}" for part in path.split("/"))
        return root.findtext(parts) or default

    limit = read("Settings/ExecutionTimeLimit", _DEFAULT_LIMIT)
    return TaskDefinition(
        name=name,
        # The trigger's, since an export gives the principal's account as its SID.
        user=read("Triggers/LogonTrigger/UserId"),
        program=PureWindowsPath(read("Actions/Exec/Command")),
        arguments=split_arguments(read("Actions/Exec/Arguments")),
        start_in=PureWindowsPath(read("Actions/Exec/WorkingDirectory")),
        interactive=read("Principals/Principal/LogonType") == "InteractiveToken",
        highest_privileges=read("Principals/Principal/RunLevel", "LeastPrivilege")
        != "LeastPrivilege",
        start_on_batteries=read("Settings/DisallowStartIfOnBatteries", "true") == "false",
        stop_on_batteries=read("Settings/StopIfGoingOnBatteries", "true") == "true",
        restart_every_minutes=_minutes(read("Settings/RestartOnFailure/Interval", "PT0M")),
        restart_count=int(read("Settings/RestartOnFailure/Count", "0")),
        second_instance=read("Settings/MultipleInstancesPolicy", "IgnoreNew") != "IgnoreNew",
        time_limit=None if limit == _NO_LIMIT else limit,
        priority=int(read("Settings/Priority", _DEFAULT_PRIORITY)),
    )


_STATES = {
    "Disabled": TaskState.DISABLED,
    "Ready": TaskState.READY,
    "Running": TaskState.RUNNING,
    # Asked to start and not yet started.
    "Queued": TaskState.RUNNING,
}
"""Any other state, Unknown among them, is read as running, so the task is stopped and checked."""


def task_found(found: str) -> tuple[str, str] | None:
    """The state and the XML in the find script's output, or None where it found no task."""
    lines = found.splitlines()
    for at, line in enumerate(lines):
        if line.startswith(STATE_MARK):
            rest = "\n".join(lines[at + 1 :])
            start = min((rest.find(mark) for mark in ("<?xml", "<Task") if mark in rest), default=-1)
            if start < 0:
                raise ValueError(f"no task XML after the state line: {found!r}")
            return line[len(STATE_MARK) :].strip(), rest[start:].strip()
    return None


def find_program(name: str, path: str, separator: str, pathext: str | None) -> str | None:
    """`name`'s absolute path from the folders of `path`, or None. Unlike `shutil.which` on
    Windows, the current folder is not searched, nor is any folder `path` names relatively. A name
    with a folder in it is given back as it is. With `pathext`, Windows', each of its extensions is
    tried unless `name` has one; without, the file must be executable."""
    if os.path.dirname(name):
        return name
    extensions = [ext.lower() for ext in (pathext or "").split(";") if ext]
    names = [name] if not pathext or os.path.splitext(name)[1].lower() in extensions else []
    names += [name + ext for ext in extensions if not names]
    for folder in path.split(separator):
        if not folder or not os.path.isabs(folder):
            continue
        for candidate in names:
            full = os.path.join(folder, candidate)
            if os.path.isfile(full) and (pathext or os.access(full, os.X_OK)):
                return os.path.abspath(full)
    return None


def pipe_listed(name: str, listing: Sequence[str]) -> bool:
    """Whether the pipe `name`, with or without `\\\\.\\pipe\\`, is in the pipe folder's listing."""
    prefix = "\\\\.\\pipe\\"
    if name.casefold().startswith(prefix):
        name = name[len(prefix) :]
    return name.casefold() in (held.casefold() for held in listing)


# COM, for shortcuts: `WScript.Shell` cannot set the AppUserModelID, which the shell's property
# store holds, so the whole file is made and read through `IShellLinkW`. A method is called by its
# place in its interface's table.

CLSID_SHELL_LINK = "00021401-0000-0000-C000-000000000046"
IID_SHELL_LINK = "000214F9-0000-0000-C000-000000000046"
IID_PERSIST_FILE = "0000010B-0000-0000-C000-000000000046"
IID_PROPERTY_STORE = "886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"
PKEY_APP_USER_MODEL_ID = ("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3", 5)
"""The AppUserModelID's `PROPERTYKEY`: its format ID and property ID."""
SHELL_LINK_METHODS = {
    "GetPath": 3,
    "GetWorkingDirectory": 8,
    "SetWorkingDirectory": 9,
    "GetArguments": 10,
    "SetArguments": 11,
    "SetPath": 20,
}
PERSIST_FILE_METHODS = {"Load": 5, "Save": 6}
PROPERTY_STORE_METHODS = {"GetValue": 5, "SetValue": 6, "Commit": 7}
"""Each method's place in its interface's table, IUnknown's three first."""

if sys.platform == "win32":
    _APP_ID_KEY = guid_bytes(PKEY_APP_USER_MODEL_ID[0]) + PKEY_APP_USER_MODEL_ID[1].to_bytes(
        4, "little"
    )
    _VT_LPWSTR = 31
    _LONGEST = 32768

    class _PropVariant(ctypes.Structure):
        _fields_ = [
            ("vt", ctypes.c_ushort),
            ("reserved", ctypes.c_ushort * 3),
            ("pointer", ctypes.c_void_p),
            ("rest", ctypes.c_void_p),
        ]

    def _bytes(data: bytes) -> Any:
        return (ctypes.c_ubyte * len(data)).from_buffer_copy(data)

    def _check(result: int, what: str) -> None:
        if result < 0:
            raise OSError(f"{what} failed with 0x{result & 0xFFFFFFFF:08X}")

    def _method(interface: Any, place: int, *types: Any) -> Callable[..., int]:
        table = ctypes.cast(interface, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        function = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *types)(table[place])
        return lambda *arguments: function(interface, *arguments)

    @contextmanager
    def _released(interface: Any) -> Generator[Any]:
        try:
            yield interface
        finally:
            _method(interface, 2)()

    @contextmanager
    def _queried(interface: Any, iid: str) -> Generator[Any]:
        found = ctypes.c_void_p()
        query = _method(interface, 0, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
        _check(query(_bytes(guid_bytes(iid)), ctypes.byref(found)), "QueryInterface")
        with _released(found):
            yield found

    @contextmanager
    def _shell_link() -> Generator[Any]:
        ole32 = ctypes.WinDLL("ole32")
        # Single-threaded apartment. A thread already set otherwise is used as it is.
        initialised = ole32.CoInitializeEx(None, 2) >= 0
        try:
            link = ctypes.c_void_p()
            _check(
                ole32.CoCreateInstance(
                    _bytes(guid_bytes(CLSID_SHELL_LINK)),
                    None,
                    1,  # CLSCTX_INPROC_SERVER
                    _bytes(guid_bytes(IID_SHELL_LINK)),
                    ctypes.byref(link),
                ),
                "CoCreateInstance",
            )
            with _released(link):
                yield link
        finally:
            if initialised:
                ole32.CoUninitialize()

    def _make_shortcut(shortcut: Shortcut) -> None:
        with _shell_link() as link:
            for place, value in (
                (SHELL_LINK_METHODS["SetPath"], str(shortcut.target)),
                (SHELL_LINK_METHODS["SetArguments"], subprocess.list2cmdline(shortcut.arguments)),
                (SHELL_LINK_METHODS["SetWorkingDirectory"], str(shortcut.start_in)),
            ):
                _check(_method(link, place, ctypes.c_wchar_p)(value), "IShellLinkW")
            if shortcut.app_user_model_id is not None:
                with _queried(link, IID_PROPERTY_STORE) as store:
                    text = ctypes.create_unicode_buffer(shortcut.app_user_model_id)
                    value = _PropVariant(vt=_VT_LPWSTR, pointer=ctypes.addressof(text))
                    set_value = _method(store, PROPERTY_STORE_METHODS["SetValue"], ctypes.c_void_p, ctypes.c_void_p)
                    _check(set_value(_bytes(_APP_ID_KEY), ctypes.byref(value)), "SetValue")
                    _check(_method(store, PROPERTY_STORE_METHODS["Commit"])(), "Commit")
            with _queried(link, IID_PERSIST_FILE) as file:
                save = _method(file, PERSIST_FILE_METHODS["Save"], ctypes.c_wchar_p, ctypes.c_int)
                _check(save(str(shortcut.path), 1), f"saving {shortcut.path}")

    def _read_shortcut(path: PureWindowsPath) -> Shortcut:
        with _shell_link() as link:
            with _queried(link, IID_PERSIST_FILE) as file:
                load = _method(file, PERSIST_FILE_METHODS["Load"], ctypes.c_wchar_p, ctypes.c_ulong)
                _check(load(str(path), 0), f"reading {path}")
            text = ctypes.create_unicode_buffer(_LONGEST)
            get_path = _method(
                link, SHELL_LINK_METHODS["GetPath"], ctypes.c_wchar_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong
            )
            _check(get_path(text, _LONGEST, None, 4), "GetPath")  # SLGP_RAWPATH
            target = text.value
            values: list[str] = []
            for place in (
                SHELL_LINK_METHODS["GetArguments"],
                SHELL_LINK_METHODS["GetWorkingDirectory"],
            ):
                get = _method(link, place, ctypes.c_wchar_p, ctypes.c_int)
                _check(get(text, _LONGEST), "IShellLinkW")
                values.append(text.value)
            with _queried(link, IID_PROPERTY_STORE) as store:
                value = _PropVariant()
                get_value = _method(store, PROPERTY_STORE_METHODS["GetValue"], ctypes.c_void_p, ctypes.c_void_p)
                _check(get_value(_bytes(_APP_ID_KEY), ctypes.byref(value)), "GetValue")
                app_id = ctypes.wstring_at(value.pointer) if value.vt == _VT_LPWSTR else None
                ctypes.WinDLL("ole32").PropVariantClear(ctypes.byref(value))
        return Shortcut(
            path=path,
            target=PureWindowsPath(target),
            arguments=split_arguments(values[0]),
            start_in=PureWindowsPath(values[1]),
            app_user_model_id=app_id,
        )

    def _delete_tree(key: str) -> None:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as held:
                count = winreg.QueryInfoKey(held)[0]
                subkeys = [winreg.EnumKey(held, index) for index in range(count)]
        except FileNotFoundError:
            return
        for subkey in subkeys:
            _delete_tree(f"{key}\\{subkey}")
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)


_NEEDS_WINDOWS = "this operation needs Windows"

_CHANGE_FILTER = 0x1 | 0x2 | 0x8 | 0x10
"""FILE_NOTIFY_CHANGE_FILE_NAME, _DIR_NAME, _SIZE and _LAST_WRITE: a file or folder made, removed
or renamed, or a file written to."""
_WAIT_OBJECT_0 = 0x0
_SYNCHRONIZE = 0x0010_0000
_ERROR_INVALID_PARAMETER = 87
"""What OpenProcess fails with where no process has the pid: it has exited."""
_WAIT_TIMEOUT = 0x102
_INFINITE = 0xFFFF_FFFF
_LEVEL_NONE = 1
"""NetworkConnectivityLevelHintNone, the second member of NL_NETWORK_CONNECTIVITY_LEVEL_HINT after
Unknown = 0 (nldef.h): no connectivity. Every other level, Unknown included, counts as a
connection."""
_LEVEL_INTERNET = 3
"""NetworkConnectivityLevelHintInternetAccess: local and internet access. Of the other levels,
LocalAccess = 2 is what Windows gives where its direct probe failed; behind a proxy, a failed probe
gives None."""


def wait_milliseconds(seconds: float) -> int:
    """A watch's limit for `WaitForSingleObject`: whole milliseconds, rounded up so that a limit is
    never cut short, and below INFINITE, so that a limit always ends."""
    return min(max(0, math.ceil(seconds * 1000)), _INFINITE - 1)


if sys.platform == "win32":

    def _kernel32() -> Any:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.FindFirstChangeNotificationW.argtypes = (ctypes.c_wchar_p, ctypes.c_int, ctypes.c_ulong)
        kernel32.FindFirstChangeNotificationW.restype = ctypes.c_void_p
        kernel32.FindNextChangeNotification.argtypes = (ctypes.c_void_p,)
        kernel32.FindNextChangeNotification.restype = ctypes.c_int
        kernel32.FindCloseChangeNotification.argtypes = (ctypes.c_void_p,)
        kernel32.FindCloseChangeNotification.restype = ctypes.c_int
        kernel32.WaitForMultipleObjects.argtypes = (
            ctypes.c_ulong, ctypes.POINTER(ctypes.c_void_p), ctypes.c_int, ctypes.c_ulong
        )
        kernel32.WaitForMultipleObjects.restype = ctypes.c_ulong
        kernel32.CreateEventW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_wchar_p)
        kernel32.CreateEventW.restype = ctypes.c_void_p
        kernel32.ResetEvent.argtypes = (ctypes.c_void_p,)
        kernel32.ResetEvent.restype = ctypes.c_int
        kernel32.OpenProcess.argtypes = (ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_ulong)
        kernel32.WaitForSingleObject.restype = ctypes.c_ulong
        kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
        kernel32.CloseHandle.restype = ctypes.c_int
        return kernel32

    class _FolderWatch:
        """A change notification handle and an auto-reset event. Windows keeps a change made, or
        the event set, while no `wait` runs, so a `wait` after it returns at once; the change
        handle is re-armed, and the event reset by the wait itself, before `wait` returns."""

        def __init__(self, kernel32: Any, change: int, event: int) -> None:
            self._kernel32 = kernel32
            self._change = change
            self._handles = (ctypes.c_void_p * 2)(change, event)

        def wait(self, seconds: float) -> bool:
            found = self._kernel32.WaitForMultipleObjects(
                2, self._handles, False, wait_milliseconds(seconds)
            )
            if found == _WAIT_TIMEOUT:
                return False
            if found == _WAIT_OBJECT_0 + 1:
                return True
            if found != _WAIT_OBJECT_0:
                raise ctypes.WinError(ctypes.get_last_error())
            if not self._kernel32.FindNextChangeNotification(self._change):
                raise ctypes.WinError(ctypes.get_last_error())
            return True


class _ConnectivityHint(ctypes.Structure):
    """NL_NETWORK_CONNECTIVITY_HINT (nldef.h): two enums, then three BOOLEANs; 12 bytes."""

    _fields_ = (
        ("level", ctypes.c_int),
        ("cost", ctypes.c_int),
        ("approaching_data_limit", ctypes.c_ubyte),
        ("over_data_limit", ctypes.c_ubyte),
        ("roaming", ctypes.c_ubyte),
    )


# PNETWORK_CONNECTIVITY_HINT_CHANGE_CALLBACK (netioapi.h): the caller's context, then the hint by
# value.
if sys.platform == "win32":
    _HINT_CALLBACK = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, _ConnectivityHint)
else:  # So that the tests run the code below off Windows, on a stand-in for the DLL.
    _HINT_CALLBACK = ctypes.CFUNCTYPE(None, ctypes.c_void_p, _ConnectivityHint)

_STILL_REGISTERED: list[Any] = []
"""Each callback whose cancel failed, kept from the garbage collector, since Windows may still call
it. Each holds the queue it puts its notices in, so a late call finds that too."""


def _connectivity_functions(iphlpapi: Any) -> Any:
    """iphlpapi.dll with the connectivity functions declared. Windows has them from Windows 10
    version 2004, so every Windows 11, the install's floor, has them. Where one is missing this
    raises OSError, where ctypes raises AttributeError."""
    try:
        iphlpapi.GetNetworkConnectivityHint.argtypes = (ctypes.POINTER(_ConnectivityHint),)
        iphlpapi.GetNetworkConnectivityHint.restype = ctypes.c_ulong
        iphlpapi.NotifyNetworkConnectivityHintChange.argtypes = (
            _HINT_CALLBACK, ctypes.c_void_p, ctypes.c_ubyte, ctypes.POINTER(ctypes.c_void_p)
        )
        iphlpapi.NotifyNetworkConnectivityHintChange.restype = ctypes.c_ulong
        iphlpapi.CancelMibChangeNotify2.argtypes = (ctypes.c_void_p,)
        iphlpapi.CancelMibChangeNotify2.restype = ctypes.c_ulong
    except AttributeError as error:
        raise OSError(
            f"this Windows cannot report its network connection, which needs version 2004: {error}"
        ) from error
    return iphlpapi


def _windows_error(function: str, status: int) -> OSError:
    return OSError(f"{function} failed with Windows error {status}")


def _connectivity_level(iphlpapi: Any) -> int:
    """The level of Windows' connectivity hint, read now."""
    hint = _ConnectivityHint()
    status = iphlpapi.GetNetworkConnectivityHint(ctypes.byref(hint))
    if status != 0:
        raise _windows_error("GetNetworkConnectivityHint", status)
    return hint.level


@contextmanager
def _connectivity_changes(iphlpapi: Any, notify: Callable[[int], None]) -> Generator[None]:
    """`notify` is given each connectivity level Windows reports, the one at registration included
    (InitialNotification), so that no change between a read and the registration is missed, until
    the block ends. Windows calls it on a thread of its own. CancelMibChangeNotify2 ends it; its
    documentation forbids calling it from the callback's thread, as a deadlock, which is read here
    as its waiting for a callback already running. That callback takes the GIL, which ctypes
    releases for the cancel's call. Where the cancel fails, Windows may still call the callback, so
    it is kept for the process's life with all it holds, and the block's own result stands."""

    def changed(_context: object, hint: Any) -> None:
        notify(hint.level)

    callback = _HINT_CALLBACK(changed)
    handle = ctypes.c_void_p()
    status = iphlpapi.NotifyNetworkConnectivityHintChange(
        callback, None, True, ctypes.byref(handle)
    )
    if status != 0:
        raise _windows_error("NotifyNetworkConnectivityHintChange", status)
    try:
        yield
    finally:
        if iphlpapi.CancelMibChangeNotify2(handle) != 0:
            _STILL_REGISTERED.append(callback)


def network_up(iphlpapi: Any) -> bool:
    """`System.network_up`, on the DLL given."""
    return _connectivity_level(iphlpapi) != _LEVEL_NONE


def wait_network(iphlpapi: Any, seconds: float) -> None:
    """`System.wait_network`, on the DLL given. It has no interval of its own: it waits on Windows'
    notice of each connectivity level, and only internet access ends it, because after a reconnect
    Windows gives that level once its own probe has worked, name look-up included."""
    if _connectivity_level(iphlpapi) == _LEVEL_INTERNET:
        return  # Nothing is registered, so nothing is cancelled.
    notices = queue.SimpleQueue[int]()
    with _connectivity_changes(iphlpapi, notices.put):
        deadline = time.monotonic() + seconds
        while True:
            try:
                # Ctrl+C has no effect until this wait ends, as in `wait_exit`. That is accepted:
                # the wait is at most 120 s, and closing the window ends the install.
                notice = notices.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                return
            if notice == _LEVEL_INTERNET:
                return


_OUTPUT_CEILING = 5.0
"""In seconds: the ceiling on reading a command's output once it was ended at its own ceiling. A
program it started that could not be ended may keep that output open for good."""
_TASKKILL_CEILING = 30.0
"""In seconds: the ceiling on `taskkill` itself."""


def taskkill_command(pid: int, root: str) -> tuple[str, ...]:
    """Ends the process and those it started (learn.microsoft.com,
    `windows-server/administration/windows-commands/taskkill`: `/T` and `/F`)."""
    return (str(PureWindowsPath(root, "System32", "taskkill.exe")), "/PID", str(pid), "/T", "/F")


def _end_tree(process: subprocess.Popen[bytes]) -> None:
    """Ends the process and what it started. On Windows a child is found by its parent, so only
    while the process still runs. Off Windows, where only the tests run, by its process group."""
    if process.poll() is not None:
        return
    if sys.platform == "win32":
        # Where it fails, the process alone is ended below.
        with suppress(OSError, subprocess.SubprocessError):
            subprocess.run(
                taskkill_command(process.pid, os.environ.get("SystemRoot", r"C:\Windows")),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
                check=False,
                timeout=_TASKKILL_CEILING,
            )
    else:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    with suppress(OSError):  # Windows may refuse to end one that is already closing.
        process.kill()


def _still_running(command: Sequence[str], error: subprocess.TimeoutExpired) -> TimeoutError:
    return TimeoutError(
        f"{command[0]} was still running after {error.timeout:g} s, so it was ended"
    )


def _run_whole(
    given: list[str],
    folder: Path | None,
    variables: Mapping[str, str] | None,
    *,
    stream: bool,
    ceiling: float | None,
) -> tuple[int, bytes, bytes]:
    """Runs a command that no one answers, ended with all it started at the ceiling. Not
    `subprocess.run`, which on Windows then reads the output with no end, nor `Popen` as a context
    manager, whose exit would close a pipe that a thread still reads and wait on that thread."""
    process = subprocess.Popen(
        given,
        cwd=folder,
        env=variables,
        # A command that would ask a question ends instead of waiting where no one sees it.
        stdin=subprocess.DEVNULL,
        stdout=None if stream else subprocess.PIPE,
        stderr=None if stream else subprocess.PIPE,
        # A streamed command writes to this process's console, so it must not be given none.
        creationflags=0 if stream else getattr(subprocess, "CREATE_NO_WINDOW", 0),
        start_new_session=sys.platform != "win32",  # The process group `_end_tree` ends.
    )
    try:
        out, err = process.communicate(timeout=ceiling)
    except subprocess.TimeoutExpired:
        ended_itself = process.poll() is not None
        _end_tree(process)
        with suppress(subprocess.TimeoutExpired):
            process.communicate(timeout=_OUTPUT_CEILING)
        if ended_itself:
            raise TimeoutError(
                f"{given[0]} ended, but a program it started still kept its output open after "
                f"{ceiling:g} s"
            ) from None
        raise
    except BaseException:  # Ctrl+C among them, as `subprocess.run` does.
        process.kill()
        raise
    return process.returncode, out or b"", err or b""


def _console_mode(console: int) -> int | None:
    """The mode of the console buffer this file descriptor is open on, or None where it cannot be
    read (learn.microsoft.com, `windows/console/getconsolemode`)."""
    if sys.platform != "win32":
        return None
    mode = ctypes.c_ulong()
    try:
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(console))
        read = ctypes.WinDLL("kernel32").GetConsoleMode(handle, ctypes.byref(mode))
    except OSError:
        return None
    return mode.value if read else None


def _set_console_mode(console: int, mode: int) -> None:
    """Puts a mode back; one Windows refuses stops nothing (`windows/console/setconsolemode`)."""
    if sys.platform != "win32":
        return
    with suppress(OSError):
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(console))
        ctypes.WinDLL("kernel32").SetConsoleMode(handle, ctypes.c_ulong(mode))


class WindowsSystem:
    """Implements `stevens_setup.system.System`. An operation that fails raises, except `run`,
    which returns the command's exit code."""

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
        try:
            code, out, err = self.run_bytes(
                command, cwd, env=env, stream=stream, interactive=interactive, ceiling=ceiling
            )
        except subprocess.TimeoutExpired as error:
            raise _still_running(command, error) from error
        return Completed(code, _text(out, "utf-8"), _text(err, "utf-8"))

    def run_bytes(
        self,
        command: Sequence[str],
        cwd: PureWindowsPath | None = None,
        *,
        env: Mapping[str, str] | None = None,
        stream: bool = False,
        interactive: bool = False,
        ceiling: float | None = None,
    ) -> tuple[int, bytes, bytes]:
        """`run`, with the output as the command wrote it; `env` adds to the inherited
        environment. With `stream` the command inherits this process's output, errors and console
        but gets no input, so it is not for a command anyone answers, and both outputs returned are
        empty. With `interactive`, for a command the person at the console answers, it reads from
        and writes to the console itself, whatever this process's own input and output are, and
        both outputs returned are empty; the console's modes, which it may set, are put back once it
        ends. A command still running after `ceiling` seconds is ended, and
        subprocess.TimeoutExpired is raised: with everything it started, by `taskkill /T`, unless
        it is `interactive`, when only the command itself is ended. Where it had ended by itself
        and a program it started keeps its output open, that program can no longer be found by its
        parent: it is left, and TimeoutError is raised."""
        given = list(command)
        # `npm` is `npm.cmd`, which Windows finds by name only once the `PATH` has been searched.
        found = find_program(
            given[0], os.environ.get("PATH", ""), os.pathsep, os.environ.get("PATHEXT")
        )
        if found is None:
            # Not handed on by name, since Windows would then search the current folder itself.
            raise FileNotFoundError(errno.ENOENT, "no such program in the PATH", given[0])
        given[0] = found
        folder = None if cwd is None else Path(cwd)
        variables = None if env is None else {**os.environ, **env}
        if interactive:
            # The console itself, not this process's handles: install.ps1 pipes the installer's
            # output, which would hide the command's prompt. Read-write, since a command that sets
            # the console's mode needs both.
            console_in = os.open("CONIN$", os.O_RDWR)
            try:
                console_out = os.open("CONOUT$", os.O_RDWR)
                try:
                    modes = [(each, _console_mode(each)) for each in (console_in, console_out)]
                    try:
                        done = subprocess.run(
                            given,
                            cwd=folder,
                            env=variables,
                            stdin=console_in,
                            stdout=console_out,
                            stderr=console_out,
                            creationflags=0,
                            check=False,
                            timeout=ceiling,
                        )
                    finally:
                        for console, mode in modes:
                            if mode is not None:
                                _set_console_mode(console, mode)
                finally:
                    os.close(console_out)
            finally:
                os.close(console_in)
            return done.returncode, b"", b""
        return _run_whole(given, folder, variables, stream=stream, ceiling=ceiling)

    def oem_code_page(self) -> int:
        """The console's OEM code page, in which PowerShell writes where it cannot write UTF-8."""
        if sys.platform != "win32":
            raise OSError(_NEEDS_WINDOWS)
        return int(ctypes.windll.kernel32.GetOEMCP())

    def env(self, name: str) -> str | None:
        return os.environ.get(name)

    def put_first_on_path(self, folder: PureWindowsPath) -> None:
        if sys.platform != "win32":
            raise OSError(_NEEDS_WINDOWS)
        access = winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, "Environment", 0, access) as held:
            try:
                value, kind = winreg.QueryValueEx(held, "Path")
            except FileNotFoundError:
                value, kind = "", winreg.REG_EXPAND_SZ
            stored = value if isinstance(value, str) else ""
            # Read as stored, variables unexpanded, and written back as the same kind, so that an
            # entry such as `%USERPROFILE%\.local\bin` keeps working.
            if kind not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
                kind = winreg.REG_EXPAND_SZ
            updated = path_first(str(folder), stored)
            if updated != stored:
                winreg.SetValueEx(held, "Path", 0, kind, updated)
        # Explorer reads the stored environment again on this broadcast, so a window he opens from
        # the Start menu afterwards finds the folder with no sign-out. The 5000 ms is a ceiling per
        # top-level window, not a wait: Windows sends to each window in turn and goes on as soon as
        # it answers, so the call can take 5000 ms for each window that is slow but not hung, and
        # SMTO_ABORTIFHUNG skips a hung one at once. A window that does not answer only misses the
        # change.
        send = ctypes.WinDLL("user32").SendMessageTimeoutW
        send.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_size_t,
            ctypes.c_wchar_p,
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        answer = ctypes.c_size_t()
        send(
            _HWND_BROADCAST,
            _WM_SETTINGCHANGE,
            0,
            "Environment",
            _SMTO_ABORTIFHUNG,
            5000,
            ctypes.byref(answer),
        )
        os.environ["PATH"] = path_first(str(folder), os.environ.get("PATH", ""))

    def known_folder(self, folder: KnownFolder) -> PureWindowsPath:
        if sys.platform != "win32":
            raise OSError(_NEEDS_WINDOWS)
        find = ctypes.WinDLL("shell32").SHGetKnownFolderPath
        find.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        free = ctypes.WinDLL("ole32").CoTaskMemFree
        free.argtypes = [ctypes.c_void_p]
        found = ctypes.c_void_p()
        try:
            result = find(_bytes(guid_bytes(FOLDER_IDS[folder])), 0, None, ctypes.byref(found))
            _check(result, f"finding the {folder.value} folder")
            return PureWindowsPath(ctypes.wstring_at(found))
        finally:
            free(found)

    def read_file(self, path: PureWindowsPath) -> str | None:
        try:
            return Path(path).read_text(encoding="utf-8-sig", newline="")
        except FileNotFoundError:
            return None

    def write_file(self, path: PureWindowsPath, text: str) -> None:
        Path(path).write_text(text, encoding="utf-8", newline="")

    def append_file(self, path: PureWindowsPath, text: str) -> None:
        with Path(path).open("a", encoding="utf-8", newline="") as file:
            file.write(text)

    def delete_file(self, path: PureWindowsPath) -> None:
        Path(path).unlink(missing_ok=True)

    def make_folder(self, path: PureWindowsPath) -> None:
        Path(path).mkdir(parents=True, exist_ok=True)

    def is_folder(self, path: PureWindowsPath) -> bool:
        return Path(path).is_dir()

    def set_registry(self, key: str, name: str, value: str) -> None:
        if sys.platform != "win32":
            raise OSError(_NEEDS_WINDOWS)
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key) as held:
            winreg.SetValueEx(held, name, 0, winreg.REG_SZ, value)

    def registry(self, key: str, name: str) -> str | None:
        if sys.platform != "win32":
            raise OSError(_NEEDS_WINDOWS)
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as held:
                value, _ = winreg.QueryValueEx(held, name)
        except FileNotFoundError:
            return None
        return value if isinstance(value, str) else None

    def delete_registry_key(self, key: str) -> None:
        if not key.strip("\\"):
            raise ValueError("refusing to delete the whole of HKEY_CURRENT_USER")
        if sys.platform != "win32":
            raise OSError(_NEEDS_WINDOWS)
        _delete_tree(key)

    def make_shortcut(self, shortcut: Shortcut) -> None:
        if sys.platform != "win32":
            raise OSError(_NEEDS_WINDOWS)
        _make_shortcut(shortcut)

    def shortcut(self, path: PureWindowsPath) -> Shortcut | None:
        if sys.platform != "win32":
            raise OSError(_NEEDS_WINDOWS)
        return _read_shortcut(path) if Path(path).is_file() else None

    def _powershell(self, script: str) -> str:
        command = powershell_command(script, self.env("SystemRoot") or r"C:\Windows")
        try:
            code, raw_out, raw_err = self.run_bytes(command, ceiling=QUESTION_CEILING)
        except subprocess.TimeoutExpired as error:
            raise _still_running(command, error) from error
        if raw_out.startswith(OUTPUT_OEM.encode()):
            out, err = decode_powershell(raw_out, raw_err, self.oem_code_page())
        else:
            # No code page is needed where the output is UTF-8.
            out, err = decode_powershell(raw_out, raw_err, 0)
        if code != 0:
            raise RuntimeError(f"PowerShell exited {code}: {err.strip()}")
        return out

    def register_task(self, task: TaskDefinition) -> None:
        self._powershell(register_task_script(task.name, task_xml(task)))

    def task(self, name: str) -> tuple[TaskDefinition, TaskState] | None:
        found = task_found(self._powershell(find_task_script(name)))
        if found is None:
            return None
        state, xml = found
        return task_from_xml(name, xml), _STATES.get(state, TaskState.RUNNING)

    def enable_task(self, name: str) -> None:
        self._powershell(task_action_script("Enable", name))

    def disable_task(self, name: str) -> None:
        self._powershell(task_action_script("Disable", name))

    def start_task(self, name: str) -> None:
        self._powershell(task_action_script("Start", name))

    def stop_task(self, name: str) -> None:
        self._powershell(task_action_script("Stop", name))

    def unregister_task(self, name: str) -> None:
        self._powershell(unregister_task_script(name))

    def processes(self) -> Sequence[Process]:
        """The processes whose program Windows tells this account. The path comes last on each
        line, since only it could hold a `|`."""
        lines = self._powershell(PROCESSES_SCRIPT).splitlines()
        return tuple(
            Process(int(pid), PureWindowsPath(program), int(parent), int(started) if started else None)
            for pid, parent, started, program in (line.split("|", 3) for line in lines if line)
        )

    def resolve(self, path: PureWindowsPath) -> PureWindowsPath:
        return PureWindowsPath(Path(path).resolve())

    def pipe_free(self, name: str) -> bool:
        if sys.platform != "win32":
            raise OSError(_NEEDS_WINDOWS)
        # Listed and not opened, since opening a pipe takes one of its server's connections.
        return not pipe_listed(name, os.listdir("\\\\.\\pipe\\"))

    def wait_exit(self, pids: Sequence[int], seconds: float) -> bool:
        """Each process's handle, opened with SYNCHRONIZE, is signalled at its exit: the trigger,
        with no interval of its own. The handles are waited on one at a time against one deadline,
        which WaitForMultipleObjects' limit of 64 handles does not bound (OpenProcess,
        WaitForSingleObject)."""
        if sys.platform != "win32":
            raise OSError(_NEEDS_WINDOWS)
        kernel32 = _kernel32()
        handles: list[int] = []
        try:
            for pid in pids:
                handle = kernel32.OpenProcess(_SYNCHRONIZE, False, pid)
                if handle:
                    handles.append(handle)
                elif ctypes.get_last_error() != _ERROR_INVALID_PARAMETER:
                    raise ctypes.WinError(ctypes.get_last_error())
            deadline = time.monotonic() + seconds
            for handle in handles:
                found = kernel32.WaitForSingleObject(
                    handle, wait_milliseconds(deadline - time.monotonic())
                )
                if found == _WAIT_TIMEOUT:
                    return False
                if found != _WAIT_OBJECT_0:
                    raise ctypes.WinError(ctypes.get_last_error())
            return True
        finally:
            for handle in handles:
                kernel32.CloseHandle(handle)

    def network_up(self) -> bool:
        """By Windows' connectivity hint (`network_up`, above)."""
        if sys.platform != "win32":
            raise OSError(_NEEDS_WINDOWS)
        return network_up(_connectivity_functions(ctypes.WinDLL("iphlpapi")))

    def wait_network(self, seconds: float) -> None:
        """By Windows' notices of its connectivity hint (`wait_network`, above)."""
        if sys.platform != "win32":
            raise OSError(_NEEDS_WINDOWS)
        wait_network(_connectivity_functions(ctypes.WinDLL("iphlpapi")), seconds)

    @contextmanager
    def watch(self, folder: PureWindowsPath, event: str) -> Generator[Watch]:
        """Windows' change notification on the folder and every folder in it, and the named event,
        auto-reset as the core makes it: the triggers setup waits on, with no interval of their
        own (FindFirstChangeNotificationW, CreateEventW)."""
        if sys.platform != "win32":
            raise OSError(_NEEDS_WINDOWS)
        kernel32 = _kernel32()
        signal = kernel32.CreateEventW(None, False, False, event)
        if not signal:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            # Unset, where an earlier core set it and no wait took it.
            if not kernel32.ResetEvent(signal):
                raise ctypes.WinError(ctypes.get_last_error())
            change = kernel32.FindFirstChangeNotificationW(str(folder), True, _CHANGE_FILTER)
            if change is None or change == ctypes.c_void_p(-1).value:
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                yield _FolderWatch(kernel32, change, signal)
            finally:
                kernel32.FindCloseChangeNotification(change)
        finally:
            kernel32.CloseHandle(signal)

    def port_free(self, port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            if sys.platform == "win32":
                # Without it Windows can bind 127.0.0.1 beside a listener on every address.
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                return False
        return True


_HWND_BROADCAST = 0xFFFF
_WM_SETTINGCHANGE = 0x001A
_SMTO_ABORTIFHUNG = 0x0002


def _same(entry: str) -> str:
    """A PATH entry as Windows compares it: in any case, with or without its closing backslash."""
    return entry.rstrip("\\").casefold()


def path_first(folder: str, path: str) -> str:
    """`path` with `folder` first and no other entry naming it; the rest keep their order and any
    unexpanded variable, and no entry is empty."""
    rest = [entry for entry in path.split(";") if entry and _same(entry) != _same(folder)]
    return ";".join([folder, *rest])
