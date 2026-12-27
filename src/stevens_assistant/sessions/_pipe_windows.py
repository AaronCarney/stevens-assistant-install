"""`pipe` on a Windows named pipe.

Every handle is overlapped, because Windows makes a write wait for a read that is waiting on the same
handle where it is not.
"""

from __future__ import annotations

import os
import sys
import time

assert sys.platform == "win32"

import pywintypes
import win32api
import win32con
import win32event
import win32file
import win32pipe
import win32security
import winerror

_BUFFER = 65536
_BUSY_FOR = 10.0
"""How many seconds a client waits for the core to take the clients before it."""


class Stream:
    def __init__(self, handle: pywintypes.HANDLEType) -> None:
        self._handle = handle

    def read(self) -> bytes:
        waiting = _overlapped()
        buffer = win32file.AllocateReadBuffer(_BUFFER)
        try:
            win32file.ReadFile(self._handle, buffer, waiting)
            size = win32file.GetOverlappedResult(self._handle, waiting, True)
        except pywintypes.error:
            return b""
        return bytes(buffer[:size])

    def write(self, data: bytes) -> None:
        waiting = _overlapped()
        try:
            win32file.WriteFile(self._handle, data, waiting)
            win32file.GetOverlappedResult(self._handle, waiting, True)
        except pywintypes.error as error:
            raise _os_error(error) from error

    def close(self) -> None:
        # DisconnectNamedPipe would throw away what the other end has not read yet.
        self._handle.Close()


class Listener:
    def __init__(self, name: str) -> None:
        self._name = name
        self._closed = win32event.CreateEvent(None, True, False, None)
        self._security = _his_account_alone()
        # The flag refuses a name on which another program already listens.
        self._next = self._instance(win32pipe.FILE_FLAG_FIRST_PIPE_INSTANCE)

    def accept(self) -> tuple[Stream, int] | None:
        while True:
            waiting = _overlapped()
            taken = self._next
            try:
                if win32pipe.ConnectNamedPipe(taken, waiting) != winerror.ERROR_PIPE_CONNECTED:
                    events = (self._closed, waiting.hEvent)
                    first = win32event.WaitForMultipleObjects(events, False, win32event.INFINITE)
                    if first == win32event.WAIT_OBJECT_0:
                        taken.Close()
                        return None
                    win32file.GetOverlappedResult(taken, waiting, True)
                client = win32pipe.GetNamedPipeClientProcessId(taken)
            except pywintypes.error:
                # The client left before it was taken.
                self._next = self._instance()
                taken.Close()
                continue
            # Made before the client is served, so that the name is never free for another program.
            self._next = self._instance()
            return Stream(taken), client

    def close(self) -> None:
        win32event.SetEvent(self._closed)

    def _instance(self, first: int = 0) -> pywintypes.HANDLEType:
        try:
            return win32pipe.CreateNamedPipe(
                self._name,
                win32pipe.PIPE_ACCESS_DUPLEX | win32file.FILE_FLAG_OVERLAPPED | first,
                win32pipe.PIPE_TYPE_BYTE | win32pipe.PIPE_REJECT_REMOTE_CLIENTS,
                win32pipe.PIPE_UNLIMITED_INSTANCES,
                _BUFFER,
                _BUFFER,
                0,
                self._security,
            )
        except pywintypes.error as error:
            raise _os_error(error) from error


def connect(name: str) -> tuple[Stream, int]:
    until = time.monotonic() + _BUSY_FOR
    while True:
        try:
            handle = win32file.CreateFile(
                name,
                win32con.GENERIC_READ | win32con.GENERIC_WRITE,
                0,
                None,
                win32con.OPEN_EXISTING,
                # A program that took the name before the core cannot act as him with what it is sent.
                win32file.FILE_FLAG_OVERLAPPED
                | win32con.SECURITY_SQOS_PRESENT
                | win32file.SECURITY_ANONYMOUS,
                None,
            )
        except pywintypes.error as error:
            if error.winerror != winerror.ERROR_PIPE_BUSY or time.monotonic() > until:
                raise _os_error(error) from error
            time.sleep(0.05)
        else:
            return Stream(handle), os.getpid()


def _overlapped() -> pywintypes.OVERLAPPED:
    overlapped = pywintypes.OVERLAPPED()
    overlapped.hEvent = win32event.CreateEvent(None, True, False, None)
    return overlapped


def _his_account_alone() -> win32security.SECURITY_ATTRIBUTES:
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32security.TOKEN_QUERY)
    account, _ = win32security.GetTokenInformation(token, win32security.TokenUser)
    attributes = win32security.SECURITY_ATTRIBUTES()
    attributes.SECURITY_DESCRIPTOR = (
        win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            f"D:P(A;;GA;;;{win32security.ConvertSidToStringSid(account)})",
            win32security.SDDL_REVISION_1,
        )
    )
    return attributes


def _os_error(error: pywintypes.error) -> OSError:
    return OSError(None, error.strerror, None, error.winerror)
