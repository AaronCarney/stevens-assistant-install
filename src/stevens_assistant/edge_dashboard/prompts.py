"""The prompts on the screen: the `/prompts` socket and `POST /answer` (Stevens project,
`docs/areas/dashboard/design/dashboard-prompts.md`, "Order of steps" and "When a step fails";
`dashboard-screen-decisions/2026-12-22.md`).

On `/prompts` the edge sends `{"prompts": [...], "list": L, "requests": R}`, every open prompt, oldest
first, each as its `Prompt` value, at the socket's start, at each change the gate reports and on each
request he gives in any chat, R being how many requests he has given; where R has risen, the page moves
him away from the prompts it lists (approvals R-136). The page sends `{"shown": N, "list": L}` or
`{"shown": null, "list": L}`, the prompt it shows in full of list L, which the edge tells the gate's
`Shown` while the socket is open, as the dashboard's prompt in front of him (approvals R-136). At each
change of the open prompts and on each request the edge keeps none, since the page may by then show
another, and L rises, so that a report counts only where it names the newest list; any other counts as
none. A second socket takes over, and
the first closes with `TAKEN_OVER`, as `/terminal` does. However the socket ends, none is kept once it
has.

`POST /answer` takes `{"prompt": N, "approved": bool}` as JSON, with `"choice": C` where he tapped one
of the prompt's approving choices, C its place among them, and answers `{"done": "approved"}`,
`{"done": "refused"}`, or `{"done": "nothing", "reason": ...}` where the gate did nothing, or, with a
500, where it cannot be told whether it did.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from typing import cast

import anyio
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from stevens_assistant.calls import Attachment
from stevens_assistant.edge_dashboard.items import HIGHEST_NUMBER, json_body, malformed
from stevens_assistant.gate import (
    ChoiceNeeded,
    ChoiceNotTaken,
    ChoiceNotYet,
    Gate,
    NoOpenPrompt,
    OpenPrompt,
    Shown,
)
from stevens_assistant.gate.prompts import Text

TAKEN_OVER = 4002
_REFUSED = 1008

_NO_ANSWERS_YET = "the gate takes no answer before the held calls are handed back"
"""The message of the `RuntimeError` with which `Gate.answer` refuses, before it has done anything."""

_CHANGED_NOTE = "This has changed since you were last asked about it."
"""What the full view says first of a prompt that changed while open (project design requests.md:
a waiting answer tells him of any change). The edge sends it so that the page builds no words about
the action (dashboard-prompts design, step 3)."""

_NOT_OPEN = "This prompt is no longer open: it was answered, changed or withdrawn."
_NO_CHOICE = "This choice cannot be taken for this prompt, so nothing was done."
_CHOICE_NEEDED = "To approve this prompt, tap one of its choices. Nothing was done."
_CHOICE_NOT_YET = "This kind of choice cannot be carried out yet, so nothing was done."
_NOT_READY = "The assistant is still starting, so nothing was done. Please tap again in a moment."
_BROKE = (
    "Something went wrong in the assistant. It may have been done, so look at the prompts and at"
    " what you are told before you tap again."
)

_log = logging.getLogger(__name__)


class _Refused(Exception):
    """A message that is not one the page sends."""


class _Socket:
    def __init__(self, loop: asyncio.AbstractEventLoop, scope: anyio.CancelScope) -> None:
        self.loop = loop
        self.scope = scope
        self.changed = asyncio.Event()
        self.taken_over = False


class PromptsView:
    """Made once, with the core's gate and the prompts in front of him, which it tells what the page
    reports, and None at each change of the open prompts and where the page is not open."""

    def __init__(self, gate: Gate, shown: Shown) -> None:
        self._gate = gate
        self._in_front = shown
        self._socket: _Socket | None = None
        # On the thread that changed the gate, so that none is in front of him once it returns.
        gate.on_change(lambda: shown.on_screen(None))
        shown.on_cleared(self._send_again)

    def routes(self) -> list[BaseRoute]:
        return [
            WebSocketRoute("/prompts", self._serve),
            Route("/answer", self._answer, methods=["POST"]),
        ]

    def _send_again(self) -> None:
        """The list's number has risen, so the page is sent the list with the new one."""
        socket = self._socket
        if socket is not None:
            with contextlib.suppress(RuntimeError):  # The loop has closed: the dashboard has stopped.
                socket.loop.call_soon_threadsafe(socket.changed.set)

    async def _serve(self, websocket: WebSocket) -> None:
        await websocket.accept()
        scope = anyio.CancelScope()
        socket = _Socket(asyncio.get_running_loop(), scope)
        with scope:
            self._in_front.on_screen(None)
            earlier, self._socket = self._socket, socket
            try:
                if earlier is not None:
                    earlier.taken_over = True
                    earlier.scope.cancel()
                await self._run(websocket, socket)
            finally:
                # A socket taken over is no longer the current one, and leaves the later one's.
                if self._socket is socket:
                    self._socket = None
                    self._in_front.on_screen(None)
        if socket.taken_over:
            await _close(websocket, TAKEN_OVER)

    async def _run(self, websocket: WebSocket, socket: _Socket) -> None:
        refused = False
        try:
            async with anyio.create_task_group() as tasks:
                tasks.start_soon(self._shown, websocket, socket)
                await self._lists(websocket, socket)
        except* WebSocketDisconnect:
            pass
        except* _Refused:
            refused = True
        if refused:
            if self._socket is socket:
                self._in_front.on_screen(None)
            await _close(websocket, _REFUSED)

    async def _lists(self, websocket: WebSocket, socket: _Socket) -> None:
        """The first list, then one each time the number rises; a rise while a list is read is sent
        after."""
        while True:
            socket.changed.clear()
            # Read first, so that a list read across a change carries a number no longer current.
            number = self._in_front.list_number()
            # After the list's number, so that a request between the two leaves a list that counts no
            # report, and the list after it carries both risen.
            requests = self._in_front.requests()
            prompts = await anyio.to_thread.run_sync(self._gate.open_prompts)
            values = [_value(each) for each in prompts]
            message = json.dumps({"prompts": values, "list": number, "requests": requests})
            await websocket.send_text(message)
            await socket.changed.wait()

    async def _shown(self, websocket: WebSocket, socket: _Socket) -> None:
        while True:
            number, list_number = _report_of(await websocket.receive_text())
            if self._socket is socket:
                self._in_front.reported(number, list_number)

    async def _answer(self, request: Request) -> Response:
        body = await json_body(request)
        if isinstance(body, Response):
            return body
        tap = _tap_of(body.value)
        if tap is None:
            return malformed("not a tap")
        number, approved, choice = tap
        try:
            await anyio.to_thread.run_sync(
                lambda: self._gate.answer(number, approved=approved, choice=choice)
            )
        except NoOpenPrompt:
            return JSONResponse({"done": "nothing", "reason": _NOT_OPEN})
        except ChoiceNeeded:
            return JSONResponse({"done": "nothing", "reason": _CHOICE_NEEDED})
        except ChoiceNotYet:
            return JSONResponse({"done": "nothing", "reason": _CHOICE_NOT_YET})
        except ChoiceNotTaken:
            return JSONResponse({"done": "nothing", "reason": _NO_CHOICE})
        except Exception as error:
            # A `RuntimeError` can also come after the answer is kept, as where the thread of the
            # call cannot start, so only the gate's own refusal says that nothing was done.
            if isinstance(error, RuntimeError) and str(error) == _NO_ANSWERS_YET:
                _log.exception("a tap came before the gate took answers")
                return JSONResponse({"done": "nothing", "reason": _NOT_READY})
            _log.exception("a tap could not be carried out")
            return JSONResponse({"done": "nothing", "reason": _BROKE}, status_code=500)
        return JSONResponse({"done": "approved" if approved else "refused"})


def _value(prompt: OpenPrompt) -> dict[str, object]:
    """A prompt as the page renders it. Every value is text the page sets as text, never as markup.
    A group's prompt carries its approving control's name, null on any other (many-items R-209), and
    each field whether it is a group's line past the number shown, which the page folds into the
    whole list, one tap away (many-items R-208)."""
    group = prompt.prompt.group
    return {
        "number": prompt.number,
        "kind": str(prompt.prompt.kind),
        "changed": prompt.changed,
        "changed_at": prompt.changed_at.isoformat(),
        "fields": [
            {
                "name": field.name,
                "values": [_field_value(value) for value in field.values],
                "in_list": field.in_list,
            }
            for field in prompt.prompt.fields
        ],
        "heads_up": list(prompt.prompt.heads_up),
        "description": prompt.prompt.description,
        "choices": list(prompt.prompt.choices),
        "heading": prompt.prompt.heading,
        "can_put_off": prompt.prompt.can_put_off,
        "changed_note": _CHANGED_NOTE if prompt.changed else None,
        "approve_label": None if group is None else group.approve_label,
    }


def _field_value(value: str | Text | Attachment) -> dict[str, object]:
    match value:
        case Text(words):
            return {"text": words}
        case Attachment(name=name, content=content):
            return {"attachment": name, "bytes": len(content)}
        case str():
            return {"plain": value}


def _report_of(text: str) -> tuple[int | None, int | None]:
    """The prompt and the list a report names, the list None where it names no number. Raises
    `_Refused` for anything but `{"shown": N}` or `{"shown": null}`, each with or without `list`."""
    try:
        given: object = json.loads(text)
    except (ValueError, RecursionError):  # The last, for a message nested past what can be read.
        raise _Refused from None
    if not isinstance(given, dict):
        raise _Refused
    fields = cast(dict[str, object], given)
    if set(fields) - {"list"} != {"shown"}:
        raise _Refused
    number, list_number = fields["shown"], fields.get("list")
    if number is not None and type(number) is not int:
        raise _Refused
    return number, list_number if type(list_number) is int else None


def _tap_of(given: object) -> tuple[int, bool, int | None] | None:
    """The prompt, whether it approves and the choice it names, or None where it is not a tap."""
    if not isinstance(given, dict):
        return None
    fields = cast(dict[str, object], given)
    if set(fields) - {"choice"} != {"prompt", "approved"}:
        return None
    number, approved = fields["prompt"], fields["approved"]
    # A number no prompt can have is no tap: past SQLite's range it would fail as "may have been done".
    if type(number) is not int or not 0 < number <= HIGHEST_NUMBER or type(approved) is not bool:
        return None
    if "choice" not in fields:
        return number, approved, None
    choice = fields["choice"]
    return (number, approved, choice) if type(choice) is int else None


async def _close(websocket: WebSocket, code: int) -> None:
    """The page may have gone already."""
    with contextlib.suppress(RuntimeError, WebSocketDisconnect, OSError):
        await websocket.close(code=code)
