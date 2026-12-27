"""The sign-ins that need him, `GET /signins` and `POST /signins/renew` (Stevens project,
`docs/areas/dashboard/design/dashboard-settings.md`, "Interface", "Data", "Order of steps" 6 and 7,
and "When a step fails"; assistant R-245, R-246).

`GET /signins` answers `{"needs_him": [{"sign_in", "message"}, ...]}`, the marked sign-ins among
`mgraphctl`, `softeria` and `broker` in that order, each with R-245's message from `core`, or
`{"error": reason}` with status 503 where the marks cannot be read.
`POST /signins/renew` takes `{"sign_in": <name>}` and answers `{"done": true}` or
`{"failed": reason}`; any other body answers `{"error": reason}` with status 400.

CH-153 lets an edge call neither the route modules nor `m365.signins`, so `core` hands the view
both what reads the marks and what runs a route's `sign_in()`. The renewal waits on him in his
browser or on Windows, so it runs on a worker thread, and one sign-in is renewed once at a time:
a second renewal of a sign-in still open stops the first, where it can be stopped, and starts once
the first has ended; the first's request then answers as its renewal ended, as a rule `failed`.
"""

from __future__ import annotations

import asyncio
import contextlib
import enum
from collections.abc import Callable, Sequence
from typing import cast

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route

from stevens_assistant.edge_dashboard.items import failed, failure, json_body, malformed

SIGN_INS = ("mgraphctl", "softeria", "broker")
"""The sign-ins that can need him, in the order the page lists them."""

_ALREADY_OPEN = "This sign-in is already open in your browser or on Windows."


class Stopping(enum.Enum):
    """What `stop` answers for a sign-in still being renewed."""

    STOPPED = "stopped"
    """Its sign-in was running and is stopped, so its renewal soon ends."""
    NOT_RUNNING = "not running"
    """No sign-in of it was running: the renewal has not reached its route yet, or has left it.
    The edge asks again until the renewal has ended."""
    CANNOT = "cannot"
    """It cannot be stopped, as the broker's window, which ends its renewal when he closes it."""


RETRY = 0.05
"""Seconds between stops asked of a renewal that has not reached its route yet."""


class SignInsView:
    """`routes()` gives `GET /signins` and `POST /signins/renew`. `needs_him` gives each sign-in
    marked as needing him, by name with R-245's message for it; `renew` runs that sign-in's own sign-in, blocking until he
    finishes, and raises `ReadFailed`, with a reason written for him, where it fails or he closes the
    window; any other error he is told only that something went wrong. `stop` ends that sign-in's
    renewal while it runs, so that its `renew` soon returns or raises, and answers as `Stopping`
    sets: a browser sign-in cannot tell that he closed its page and would wait out its time limit,
    so a second tap stops it and starts the sign-in again; the broker's window ends its renewal
    when he closes it, so it is not stopped and the second tap is refused."""

    def __init__(
        self,
        *,
        needs_him: Callable[[], Sequence[tuple[str, str]]],
        renew: Callable[[str], None],
        stop: Callable[[str], Stopping],
    ) -> None:
        self._needs_him = needs_him
        self._renew = renew
        self._stop = stop
        self._open: dict[str, asyncio.Event] = {}

    def routes(self) -> list[BaseRoute]:
        return [
            Route("/signins", self._list),
            Route("/signins/renew", self._renew_one, methods=["POST"]),
        ]

    async def _list(self, _: Request) -> Response:
        try:
            marked = dict(await run_in_threadpool(self._needs_him))
        except Exception as error:
            return failed("The sign-ins that need you could not be read", error)
        listed = [{"sign_in": each, "message": marked[each]} for each in SIGN_INS if each in marked]
        return JSONResponse({"needs_him": listed})

    async def _renew_one(self, request: Request) -> Response:
        body = await json_body(request)
        if isinstance(body, Response):
            return body
        name = _sign_in(body.value)
        if name is None:
            return malformed("not one of the sign-ins mgraphctl, softeria or broker")
        # A renewal still open is stopped, and waited for, before this one starts, so that two
        # sign-ins never run at once on one token store; the last tap wins. Every handler runs on
        # the event loop, so `_open` changes only between awaits. A stop asked before the first
        # renewal reached its route finds nothing to stop, as on a double-click, so it is asked
        # again until it stops it or the first has ended.
        while (running := self._open.get(name)) is not None:
            answer = await run_in_threadpool(self._stop, name)
            if answer is Stopping.CANNOT:
                return JSONResponse({"failed": _ALREADY_OPEN})
            if answer is Stopping.STOPPED:
                await running.wait()
            else:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(running.wait(), RETRY)
        ended = asyncio.Event()
        self._open[name] = ended
        try:
            await run_in_threadpool(self._renew, name)
        except Exception as error:
            # Only `ReadFailed` carries text written for him; any other error's text is logged.
            return JSONResponse({"failed": failure("The sign-in could not be renewed", error)})
        finally:
            del self._open[name]
            ended.set()
        return JSONResponse({"done": True})


def _sign_in(given: object) -> str | None:
    """The sign-in a body `{"sign_in": <name>}` and nothing else names, where it is one of the
    three."""
    if not isinstance(given, dict):
        return None
    fields = cast(dict[str, object], given)
    name = fields.get("sign_in")
    if set(fields) != {"sign_in"} or not isinstance(name, str) or name not in SIGN_INS:
        return None
    return name
