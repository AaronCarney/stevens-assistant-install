"""Which session a process belongs to: the one whose Claude Code process its parent chain reaches
(Stevens project, `docs/design/claude-code-edge.md`, "The caller check")."""

from __future__ import annotations

import contextlib
import sys
import threading
from pathlib import Path

import psutil


class SessionProcesses:
    """The Claude Code processes `sessions` started. Safe to use from several threads."""

    def __init__(self) -> None:
        self._started: dict[str, psutil.Process] = {}
        self._below: dict[str, frozenset[psutil.Process]] = {}
        """What `note` has seen below each session's process. Replaced and never changed, so that
        `end` on another thread reads one whole set."""
        self._lock = threading.Lock()
        """Held where a session is removed and where `note` keeps what it saw."""

    def add(self, session: str, pid: int) -> None:
        """`pid` is the process just started; one that has already ended is left out."""
        try:
            self._started[session] = psutil.Process(pid)
        except psutil.NoSuchProcess:
            return

    def remove(self, session: str) -> None:
        with self._lock:
            self._started.pop(session, None)
            self._below.pop(session, None)

    def note(self, session: str) -> None:
        """Keeps what now runs below the session's process, so that `end` can end it after that
        process has ended, when its children can no longer be listed. A program started since the
        last call, by a process that has since ended, is not known. Keeps nothing where the session
        was removed while the look ran."""
        claude = self._started.get(session)
        if claude is None:
            return
        with contextlib.suppress(psutil.Error):
            below = claude.children(recursive=True)
            with self._lock:
                if self._started.get(session) is claude:
                    self._below[session] = self._below.get(session, frozenset()) | frozenset(below)

    def end(self, session: str) -> None:
        """Ends the session's Claude Code process, every process below it and every one `note` saw
        there, with what is below that one, without waiting. psutil does not kill a process that was
        given an ended one's number."""
        claude = self._started.get(session)
        if claude is None:
            return
        seen = (claude, *self._below.get(session, frozenset()))
        found = set(seen)
        for process in seen:
            with contextlib.suppress(psutil.Error):
                found.update(process.children(recursive=True))
        for process in found:
            with contextlib.suppress(psutil.Error):
                process.kill()

    def session_of(self, pid: int) -> str | None:
        """Walks the whole chain, because the venv's launcher and shells stand in it. psutil compares
        start times, so a process that was given an ended one's number is not taken for it."""
        started = list(self._started.items())
        try:
            process: psutil.Process | None = psutil.Process(pid)
            while process is not None:
                for session, claude in started:
                    if process == claude:
                        return session
                process = process.parent()
        except psutil.Error:
            pass
        return None


def is_products_python(pid: int) -> bool:
    try:
        image = Path(psutil.Process(pid).exe())
        return any(image.samefile(python) for python in products_python() if python.exists())
    except (psutil.Error, OSError):
        return False


def products_python() -> tuple[Path, ...]:
    """The interpreter that runs this process, and not the venv's launcher, which starts it."""
    if sys.platform == "win32":
        return tuple(Path(sys.base_prefix, name) for name in ("python.exe", "pythonw.exe"))
    return (Path(sys.executable),)
