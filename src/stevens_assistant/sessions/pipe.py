"""A pipe between the core and the product's other processes: the relay, the hooks and the launcher
(Stevens project, `docs/design/claude-code-edge.md`, "The core's pipe endpoints"). A named pipe on
Windows; a Unix socket elsewhere, where only the tests use it.

It lives here because the core and those processes both use it, and they sit above `sessions`.
"""

from __future__ import annotations

import hashlib
import secrets
import sys
import threading
from pathlib import Path
from typing import Protocol

if sys.platform == "win32":
    from stevens_assistant.sessions import _pipe_windows as _system
else:
    from stevens_assistant.sessions import _pipe_unix as _system

LONGEST_LINE = 16 * 1024 * 1024


class LineTooLong(ValueError):
    """The other end sent more than the limit without ending its line."""


class Stream(Protocol):
    """One end of an open pipe. One thread may read while another writes."""

    def read(self) -> bytes:
        """Waits for bytes; none means that either end has closed."""
        ...

    def write(self, data: bytes) -> None:
        """Sends all of `data`. Raises `OSError` where the other end has closed."""
        ...

    def close(self) -> None:
        """Ends a read that is waiting. What was written can still be read at the other end."""
        ...


class Connection:
    def __init__(self, stream: Stream, client: int) -> None:
        self.client = client
        """The process ID of the pipe's client, as the system gives it."""
        self._stream = stream
        self._read = bytearray()
        self._closing = threading.Lock()
        self._closed = False

    def read_line(self, limit: int = LONGEST_LINE) -> bytes:
        """The next line with its newline, or `b""` once either end has closed; a line the other end
        did not finish is dropped. Raises `LineTooLong`."""
        searched = 0
        while (end := self._read.find(b"\n", searched)) < 0:
            searched = len(self._read)
            if searched > limit:
                raise LineTooLong
            more = self._stream.read()
            if not more:
                return b""
            self._read += more
        if end > limit:
            raise LineTooLong
        line = bytes(self._read[: end + 1])
        del self._read[: end + 1]
        return line

    def write(self, data: bytes) -> None:
        """Raises `OSError` where the other end has closed."""
        self._stream.write(data)

    def close(self) -> None:
        """Closes the stream once, however many times and from however many threads it is called:
        at a stop, `edge_mcp.pipes.serve` closes each connection left while its own thread closes it
        too, and a Windows pipe handle's second close raises (wave 7, the core file)."""
        with self._closing:
            if self._closed:
                return
            self._closed = True
        self._stream.close()


class Listener:
    """Made by `listen`."""

    def __init__(self, listener: _system.Listener) -> None:
        self._listener = listener

    def accept(self) -> Connection | None:
        """Waits for the next client. None once the listener is closed."""
        accepted = self._listener.accept()
        return None if accepted is None else Connection(*accepted)

    def close(self) -> None:
        self._listener.close()


def listen(name: str) -> Listener:
    """Opens the pipe `name` to his account alone. Raises `OSError` where the name is taken."""
    return Listener(_system.Listener(name))


def connect(name: str) -> Connection:
    """Raises `OSError` where nothing listens on `name`."""
    return Connection(*_system.connect(name))


def pipe_name(core_folder: Path, part: str) -> str:
    """The fixed name of the launcher's endpoint, made from the core's folder, so that the launcher
    works out the same name. On Linux, where only the tests run, it is a file in the folder."""
    if sys.platform != "win32":
        return str(core_folder / f"{part}.pipe")
    folder = hashlib.sha256(str(core_folder.resolve()).casefold().encode()).hexdigest()[:16]
    return rf"\\.\pipe\stevens-assistant-{folder}-{part}"


def new_pipe_name(core_folder: Path, part: str) -> str:
    """A name no other program can know before the core takes it, new at each start, for an endpoint
    whose clients present the parts' secret and learn the name from the core. On Linux, where only the
    tests run, it is a file in the folder, kept short for the socket path's limit."""
    if sys.platform != "win32":
        return str(core_folder / f"{part}-{secrets.token_hex(4)}.pipe")
    return rf"\\.\pipe\stevens-assistant-{part}-{secrets.token_hex(16)}"
