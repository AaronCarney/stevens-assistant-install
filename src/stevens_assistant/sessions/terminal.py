"""The terminal the waiting session runs in, whose screen the dashboard's panel shows (Stevens project,
`docs/design/sessions.md`). A pseudo-console on Windows; a pseudo-terminal elsewhere, where only the
tests use it.
"""

from __future__ import annotations

import sys
from typing import Protocol

from stevens_assistant.sessions.launch import Launch

if sys.platform == "win32":
    from stevens_assistant.sessions import _terminal_windows as _system
else:
    from stevens_assistant.sessions import _terminal_unix as _system


class Terminal(Protocol):
    """One thread may read while others write and resize."""

    def read(self) -> str:
        """Waits for what the session shows next, escape sequences included; "" once it has ended."""
        ...

    def write(self, keys: str) -> None:
        """Types `keys` into the session. Does nothing once it has ended."""
        ...

    def resize(self, *, rows: int, columns: int) -> None:
        """Does nothing once the session has ended."""
        ...


class Started(Terminal, Protocol):
    """The terminal as `sessions` itself holds it."""

    @property
    def pid(self) -> int: ...

    def wait(self, seconds: float) -> bool:
        """Waits so long at most for the session's end, and tells whether it has ended."""
        ...

    def end(self) -> None:
        """Called once the session has ended: ends a read that is waiting."""
        ...

    def exit_code(self) -> int | None:
        """The program's exit code once it has ended, where the system gives one."""
        ...


def start(launch: Launch, *, rows: int, columns: int) -> Started:
    """Raises `OSError` where the program cannot be started."""
    return _system.Terminal(launch, rows=rows, columns=columns)
