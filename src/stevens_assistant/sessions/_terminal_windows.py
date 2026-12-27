"""`terminal` on Windows' pseudo-console, through pywinpty. Its `PtyProcess` is not used, because it passes
the screen's text through a port on this computer, which any program here could connect to first."""

from __future__ import annotations

import contextlib
import subprocess
import sys
import threading
import time

import psutil

from stevens_assistant.sessions.launch import Launch

assert sys.platform == "win32"

from winpty import PTY, Backend, WinptyError  # noqa: E402

_END_WAIT = 5
"""In seconds: how long `end` goes on trying to free a read."""


class Terminal:
    def __init__(self, launch: Launch, *, rows: int, columns: int) -> None:
        program, *options = launch.argv
        self._pty = PTY(columns, rows, backend=Backend.ConPTY)
        try:
            self._pty.spawn(
                program,
                cmdline=" " + subprocess.list2cmdline(options),
                cwd=str(launch.folder),
                env="".join(f"{name}={value}\0" for name, value in launch.env.items()),
            )
        except WinptyError as error:
            raise OSError(f"the terminal's program could not be started: {error}") from error
        pid = self._pty.pid
        if pid is None:
            raise OSError("the terminal's program has no process ID")
        self.pid = pid
        self._process: psutil.Process | None = None
        with contextlib.suppress(psutil.NoSuchProcess):
            self._process = psutil.Process(pid)
        self._reading = False
        self._ended = threading.Event()

    def read(self) -> str:
        # Set before the test of `_ended`, so that `end` sees every read it may have to free.
        self._reading = True
        try:
            while not self._ended.is_set():
                if text := self._pty.read(blocking=True):
                    return text
                time.sleep(0.01)
            return self._pty.read(blocking=False)
        except WinptyError:
            return ""
        finally:
            self._reading = False

    def write(self, keys: str) -> None:
        with contextlib.suppress(WinptyError):
            self._pty.write(keys)

    def resize(self, *, rows: int, columns: int) -> None:
        with contextlib.suppress(WinptyError):
            self._pty.set_size(columns, rows)

    def wait(self, seconds: float) -> bool:
        if self._process is None:
            return True
        try:
            self._process.wait(seconds)
        except psutil.TimeoutExpired:
            return False
        return True

    def exit_code(self) -> int | None:
        with contextlib.suppress(WinptyError):
            return self._pty.get_exitstatus()
        return None

    def end(self) -> None:
        """The pseudo-console outlives its program, so a read would wait for ever."""
        self._ended.set()
        last = time.monotonic() + _END_WAIT
        while self._reading and time.monotonic() < last:
            with contextlib.suppress(WinptyError):
                self._pty.cancel_io()
            time.sleep(0.05)
