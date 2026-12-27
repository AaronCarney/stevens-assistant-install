"""`pipe` on a Unix socket, for the tests on Linux."""

from __future__ import annotations

import contextlib
import os
import socket
import struct
import sys

assert sys.platform == "linux"

_CREDENTIALS = struct.Struct("3i")
"""The peer's process, user and group IDs."""


class Stream:
    def __init__(self, end: socket.socket) -> None:
        self._end = end

    def read(self) -> bytes:
        try:
            return self._end.recv(65536)
        except OSError:
            return b""

    def write(self, data: bytes) -> None:
        self._end.sendall(data)

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self._end.shutdown(socket.SHUT_RDWR)
        self._end.close()


class Listener:
    def __init__(self, name: str) -> None:
        self._name = name
        self._socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self._socket.bind(name)
            os.chmod(name, 0o600)
            self._socket.listen()
        except OSError:
            self._socket.close()
            raise

    def accept(self) -> tuple[Stream, int] | None:
        try:
            end, _ = self._socket.accept()
        except OSError:
            return None
        raw = end.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _CREDENTIALS.size)
        return Stream(end), _CREDENTIALS.unpack(raw)[0]

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self._socket.shutdown(socket.SHUT_RDWR)
        self._socket.close()
        # The file outlives the socket, and would keep the name taken from the next listener.
        with contextlib.suppress(OSError):
            os.unlink(self._name)


def connect(name: str) -> tuple[Stream, int]:
    end = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        end.connect(name)
    except OSError:
        end.close()
        raise
    return Stream(end), os.getpid()
