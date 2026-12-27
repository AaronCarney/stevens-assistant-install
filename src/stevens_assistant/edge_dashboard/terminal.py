"""The terminal panel's socket, `/terminal` (Stevens project, `docs/areas/dashboard/design/dashboard-screen.md`,
"Order of steps" 2 and "When a step fails"; `dashboard-screen-decisions/2026-12-22.md`).

The page sends JSON: first the panel's size, `{"rows": int, "columns": int}`, then keys, `{"keys": str}`,
or another size. The edge sends the session's screen as text, escape sequences included. The first
size attaches the socket to the waiting session that runs, or starts one at that size. A second socket
takes the session over, and the first closes with `TAKEN_OVER`. When the session ends, the socket closes
with `ENDED` and the exit code as its reason, and the next socket starts another; where it cannot start,
the socket closes with `NOT_STARTED`. A socket that leaves leaves the session running.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import cast

import anyio
from starlette.routing import WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from stevens_assistant.sessions.running import Sessions
from stevens_assistant.sessions.terminal import Terminal

ENDED = 4000
NOT_STARTED = 4001
TAKEN_OVER = 4002
_REFUSED = 1008

_MOST = 1000
"""The most rows or columns a panel may give."""
_KEPT = 1024
"""The most pieces of screen text kept while no socket takes them."""
_LOOK_EVERY = 0.05


class _Refused(Exception):
    """A message that is not one the page sends."""


@dataclass
class _Size:
    rows: int
    columns: int


def _size(given: object) -> _Size | None:
    if not isinstance(given, dict):
        return None
    given = cast(dict[object, object], given)
    if set(given) != {"rows", "columns"}:
        return None
    rows, columns = given["rows"], given["columns"]
    if type(rows) is not int or type(columns) is not int:
        return None
    if not (1 <= rows <= _MOST and 1 <= columns <= _MOST):
        return None
    return _Size(rows, columns)


def _message(text: str) -> _Size | str:
    """A size, or keys. Raises `_Refused` for anything else."""
    try:
        given = json.loads(text)
    except ValueError:
        raise _Refused from None
    if (size := _size(given)) is not None:
        return size
    if isinstance(given, dict):
        keys = cast(dict[object, object], given).get("keys")
        if len(cast(dict[object, object], given)) == 1 and isinstance(keys, str):
            return keys
    raise _Refused


@dataclass
class _Waiting:
    """The waiting session, and what it has shown that no socket has sent yet."""

    session: str
    terminal: Terminal
    shown: deque[str] = field(default_factory=lambda: deque(maxlen=_KEPT))
    exit_code: int | None = None
    ended: bool = False
    more: asyncio.Event = field(default_factory=asyncio.Event)
    """Set when there is more to send; replaced at each attach, so that a socket taken over waits on
    one no longer set."""

    def show(self, text: str) -> None:
        self.shown.append(text)
        self.more.set()

    def end(self, exit_code: int | None) -> None:
        self.exit_code = exit_code
        self.ended = True
        self.more.set()


@dataclass
class _Attached:
    waiting: _Waiting
    scope: anyio.CancelScope
    taken_over: bool = False


class Panel:
    """Made once, with the core's `sessions`; holds the waiting session the panel shows."""

    def __init__(self, sessions: Sessions) -> None:
        self._sessions = sessions
        self._lock = asyncio.Lock()
        self._waiting: _Waiting | None = None
        self._attached: _Attached | None = None

    def route(self) -> WebSocketRoute:
        return WebSocketRoute("/terminal", self._serve)

    async def type_in(self, keys: str) -> bool:
        """Writes `keys` into the waiting session, for the listen control. False
        where none runs, so that nothing typed is lost unseen."""
        async with self._lock:
            waiting = self._waiting
        if waiting is None or waiting.ended:
            return False
        session = waiting.session
        if await anyio.to_thread.run_sync(lambda: self._sessions.waiting_has_ended(session)):
            return False
        try:
            await anyio.to_thread.run_sync(lambda: waiting.terminal.write(keys))
        except OSError:  # It ended after the look.
            return False
        return True

    async def _serve(self, websocket: WebSocket) -> None:
        await websocket.accept()
        try:
            size = _size(json.loads(await websocket.receive_text()))
        except (ValueError, WebSocketDisconnect):
            size = None
        if size is None:
            await _close(websocket, _REFUSED)
            return
        attached: _Attached | None = None
        with anyio.CancelScope() as scope:
            attached = await self._attach(size, scope)
            if attached is None:
                await _close(websocket, NOT_STARTED)
                return
            await self._run(websocket, attached)
        if attached is not None and attached.taken_over:
            await _close(websocket, TAKEN_OVER)

    async def _attach(self, size: _Size, scope: anyio.CancelScope) -> _Attached | None:
        """Takes the session over from any socket that has it; starts one where none runs. None where it
        cannot start."""
        async with self._lock:
            if self._attached is not None:
                self._attached.taken_over = True
                self._attached.scope.cancel()
                self._attached = None
            waiting = self._waiting
            if waiting is None or waiting.ended or self._sessions.waiting_has_ended(waiting.session):
                waiting = await self._start(size)
                if waiting is None:
                    return None
            else:
                waiting.shown.clear()
                waiting.more = asyncio.Event()
                await anyio.to_thread.run_sync(
                    lambda: waiting.terminal.resize(rows=size.rows, columns=size.columns)
                )
            self._waiting = waiting
            self._attached = _Attached(waiting, scope)
            return self._attached

    async def _start(self, size: _Size) -> _Waiting | None:
        try:
            session, terminal = await anyio.to_thread.run_sync(
                lambda: self._sessions.start_waiting(rows=size.rows, columns=size.columns)
            )
        except OSError:
            return None
        waiting = _Waiting(session, terminal)
        loop = asyncio.get_running_loop()
        threading.Thread(target=self._read, args=(waiting, loop), daemon=True).start()
        return waiting

    def _read(self, waiting: _Waiting, loop: asyncio.AbstractEventLoop) -> None:
        """In a thread of its own: the session's screen, then its end, into `waiting` on the loop."""
        try:
            while text := waiting.terminal.read():
                loop.call_soon_threadsafe(waiting.show, text)
            # The terminal can end before `sessions` has seen the program's end.
            while not self._sessions.waiting_has_ended(waiting.session):
                if loop.is_closed():
                    return
                time.sleep(_LOOK_EVERY)
            loop.call_soon_threadsafe(
                waiting.end, self._sessions.waiting_exit_code(waiting.session)
            )
        except RuntimeError:  # The loop has closed: the dashboard has stopped.
            return

    async def _run(self, websocket: WebSocket, attached: _Attached) -> None:
        """Until the session ends, the page leaves or another socket takes over."""
        ended: list[int | None] = []
        refused = False
        try:
            async with anyio.create_task_group() as tasks:
                tasks.start_soon(self._keys, websocket, attached.waiting)
                ended.append(await _screen(websocket, attached.waiting))
                tasks.cancel_scope.cancel()
        except* WebSocketDisconnect:
            pass
        except* _Refused:
            refused = True
        await self._detach(attached)
        if refused:
            await _close(websocket, _REFUSED)
        elif ended:
            [code] = ended
            await _close(websocket, ENDED, "" if code is None else str(code))

    async def _detach(self, attached: _Attached) -> None:
        async with self._lock:
            if self._attached is attached:
                self._attached = None

    async def _keys(self, websocket: WebSocket, waiting: _Waiting) -> None:
        while True:
            given = _message(await websocket.receive_text())
            if isinstance(given, str):
                keys = given
                await anyio.to_thread.run_sync(lambda: waiting.terminal.write(keys))
            else:
                size = given
                await anyio.to_thread.run_sync(
                    lambda: waiting.terminal.resize(rows=size.rows, columns=size.columns)
                )


async def _screen(websocket: WebSocket, waiting: _Waiting) -> int | None:
    """Sends the screen as it comes; returns the exit code once the session has ended."""
    more = waiting.more
    while True:
        await more.wait()
        more.clear()
        while waiting.shown:
            await websocket.send_text(waiting.shown.popleft())
        if waiting.ended:
            return waiting.exit_code


async def _close(websocket: WebSocket, code: int, reason: str = "") -> None:
    """The page may have gone already."""
    with contextlib.suppress(RuntimeError, WebSocketDisconnect, OSError):
        await websocket.close(code=code, reason=reason)
