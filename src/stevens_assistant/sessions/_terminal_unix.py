"""`terminal` on a pseudo-terminal, for the tests on Linux."""

from __future__ import annotations

import codecs
import contextlib
import os
import subprocess
import sys
import termios

from stevens_assistant.sessions.launch import Launch

assert sys.platform == "linux"


class Terminal:
    def __init__(self, launch: Launch, *, rows: int, columns: int) -> None:
        ours, theirs = os.openpty()
        self._screen = open(ours, "r+b", buffering=0)
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        try:
            self.resize(rows=rows, columns=columns)
            self._process = subprocess.Popen(
                launch.argv,
                cwd=launch.folder,
                env=launch.env,
                stdin=theirs,
                stdout=theirs,
                stderr=theirs,
                start_new_session=True,
            )
        except OSError:
            self._screen.close()
            raise
        finally:
            os.close(theirs)
        self.pid = self._process.pid

    def read(self) -> str:
        while True:
            try:
                shown = self._screen.read(65536)
            except OSError:  # Linux's answer once the session holds the terminal no longer.
                return ""
            if not shown:
                return ""
            if text := self._decoder.decode(shown):
                return text

    def write(self, keys: str) -> None:
        with contextlib.suppress(OSError):
            self._screen.write(keys.encode())

    def resize(self, *, rows: int, columns: int) -> None:
        with contextlib.suppress(termios.error):
            termios.tcsetwinsize(self._screen, (rows, columns))

    def wait(self, seconds: float) -> bool:
        try:
            self._process.wait(seconds)
        except subprocess.TimeoutExpired:
            return False
        return True

    def exit_code(self) -> int | None:
        return self._process.returncode

    def end(self) -> None:
        """The session's end has already ended a read here."""
