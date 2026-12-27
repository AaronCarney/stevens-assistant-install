"""The listener's app (Stevens project, `docs/areas/dashboard/design/dashboard-edge.md`, "Pieces",
the listener; dashboard R-92, R-219 to R-222).

Every request and WebSocket is refused unless its Host is `127.0.0.1:<port>` and any Origin it
carries is `http://127.0.0.1:<port>`; a request of any method but GET and HEAD must carry that
Origin. Past that, `/open?code=` exchanges a one-use code for the
screen's cookie, and everything else needs the cookie with this run's secret.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path

from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.requests import HTTPConnection, Request
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import BaseRoute, Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from starlette.websockets import WebSocket

from stevens_assistant.edge_dashboard.codes import Codes

COOKIE = "screen"
OPEN = "/open"

_PAGE = Path(__file__).parent / "page"

_log = logging.getLogger(__name__)
_BUILT = {
    # By name alone, so that no path reaches another file.
    "page.js": "text/javascript",
    "keys.js": "text/javascript",
    "listen.js": "text/javascript",
    "prompts.js": "text/javascript",
    "history.js": "text/javascript",
    "contacts.js": "text/javascript",
    "prepared.js": "text/javascript",
    "frame.js": "text/javascript",
    "lookups.js": "text/javascript",
    "reports.js": "text/javascript",
    "times.js": "text/javascript",
    "messages.js": "text/javascript",
    "promptview.js": "text/javascript",
    "settingsview.js": "text/javascript",
    "settingscontrols.js": "text/javascript",
    "signinsview.js": "text/javascript",
    "xterm.mjs": "text/javascript",
    "addon-fit.mjs": "text/javascript",
    "page.css": "text/css",
    "xterm.css": "text/css",
}

_POLICY = "; ".join(
    (
        # No script but the page's own files (R-223), and no connection but to this listener.
        "default-src 'none'",
        "script-src 'self'",
        # xterm.js adds a style element for its colours.
        "style-src 'self' 'unsafe-inline'",
        "connect-src 'self'",
        "img-src 'self'",
        "font-src 'self'",
        # An HTML body's frame, served under its own policy (work-pages.md, "Showing a body").
        "frame-src 'self'",
        "frame-ancestors 'none'",
        "base-uri 'none'",
        "form-action 'none'",
    )
)

_ALWAYS = (
    # No answer is kept by the browser, and no link he opens sends this address on (R-221).
    (b"cache-control", b"no-store"),
    (b"referrer-policy", b"no-referrer"),
    (b"content-security-policy", _POLICY.encode()),
    (b"x-content-type-options", b"nosniff"),
)


def dashboard_app(
    codes: Codes,
    port: int,
    *,
    routes: Sequence[BaseRoute] = (),
    clock: Callable[[], float] = time.monotonic,
    wall: Callable[[], datetime] = lambda: datetime.now().astimezone(),
) -> Starlette:
    """`routes` are the screen's own, behind the cookie. `clock` paces the log of refusals, and
    `wall` gives the time of day its count of the refusals not logged names."""

    async def open_screen(request: Request) -> Response:
        secret = codes.exchange(request.query_params.get("code", ""))
        if secret is None:
            return _refused()
        answer = RedirectResponse("/", status_code=303)
        answer.set_cookie(COOKIE, secret, path="/", httponly=True, samesite="strict")
        return answer

    async def page(_: Request) -> Response:
        return HTMLResponse((_PAGE / "index.html").read_bytes())

    async def built(request: Request) -> Response:
        name = request.path_params["name"]
        if name not in _BUILT:
            return PlainTextResponse("not found", status_code=404)
        return Response((_PAGE / "built" / name).read_bytes(), media_type=_BUILT[name])

    app = Starlette(
        routes=[Route(OPEN, open_screen), Route("/", page), *routes, Route("/{name}", built)]
    )
    app.add_middleware(_Guard, codes=codes, port=port, clock=clock, wall=wall)
    return app


def _refused() -> Response:
    return PlainTextResponse("refused", status_code=403)


class _Guard:
    """The Host, Origin and cookie checks, before any route."""

    def __init__(
        self,
        app: ASGIApp,
        codes: Codes,
        port: int,
        clock: Callable[[], float],
        wall: Callable[[], datetime],
    ) -> None:
        self._app = app
        self._codes = codes
        self._host = f"127.0.0.1:{port}"
        self._origin = f"http://{self._host}"
        self._refusals = _RefusalLog(clock, wall)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = scope["type"]
        if kind not in ("http", "websocket"):
            await self._app(scope, receive, send)
            return
        refusal = self._refusal(scope, kind)
        if refusal is not None:
            self._refusals.log(refusal)
            if kind == "websocket":
                await _refuse_socket(WebSocket(scope, receive, send))
            else:
                await _refused()(scope, receive, _always(send))
            return
        await self._app(scope, receive, _always(send) if kind == "http" else send)

    def _refusal(self, scope: Scope, kind: str) -> str | None:
        """What to log where a check fails, else None. Of the request, only its kind and its path's
        first segment, since a body's path names a capability; of the headers, only a Host or Origin
        that failed, never the cookie."""
        request = f"refused a request ({kind} {_shown(_first_segment(scope['path']))})"
        headers = Headers(scope=scope)
        host = headers.get("host")
        if host != self._host:
            return f"{request}: the host check failed, Host {_shown(host)}"
        origin = headers.get("origin")
        if origin is not None and origin != self._origin:
            return f"{request}: the origin check failed, Origin {_shown(origin)}"
        if origin is None and kind == "http" and scope["method"] not in _SAFE_METHODS:
            # SameSite=Strict lets the cookie go from a page another program serves on
            # 127.0.0.1, the same site; a browser gives Origin with every such request.
            return f"{request}: the origin check failed, Origin missing"
        if kind == "http" and scope["path"] == OPEN:
            return None
        cookie = HTTPConnection(scope).cookies.get(COOKIE)
        if cookie is None or not self._codes.is_screens(cookie):
            return f"{request}: the cookie check failed"
        return None


_SAFE_METHODS = ("GET", "HEAD")
"""The methods that may come without Origin: a link or a frame, which change nothing."""
_LOGGED_PER_MINUTE = 20
_CUT = 200


class _RefusalLog:
    """Logs at most 20 refusals a minute, so that a flood of requests cannot fill the log; the next
    refusal after the minute, which can come hours later, first says how many more were refused
    since the minute began, naming its time of day."""

    def __init__(self, clock: Callable[[], float], wall: Callable[[], datetime]) -> None:
        self._clock = clock
        self._wall = wall
        self._since: float | None = None
        self._began: datetime | None = None
        self._logged = 0
        self._held = 0

    def log(self, line: str) -> None:
        now = self._clock()
        if self._since is None or now - self._since >= 60:
            if self._held and self._began is not None:
                _log.warning(
                    "%d more refusals since %s were not logged",
                    self._held,
                    self._began.strftime("%H:%M:%S"),
                )
            self._since, self._began, self._logged, self._held = now, self._wall(), 0, 0
        if self._logged < _LOGGED_PER_MINUTE:
            self._logged += 1
            _log.warning("%s", line)
        else:
            self._held += 1


def _first_segment(path: str) -> str:
    return "/" + path.split("/")[1] if path.startswith("/") else path.split("/")[0]


def _shown(value: str | None) -> str:
    """`value` as `repr` writes it, cut to 200 characters, so that an escaped value logs no more."""
    return repr(value)[:_CUT]


async def _refuse_socket(websocket: WebSocket) -> None:
    """A 403 where the server can answer the handshake so, else a close before it is accepted."""
    if "websocket.http.response" in websocket.scope.get("extensions", {}):
        await websocket.send_denial_response(_refused())
    else:
        await websocket.close(code=1008)


def _always(send: Send) -> Send:
    """Adds `_ALWAYS` to an answer. One that carries a policy of its own, a body's document, keeps
    it alone: the browser would hold it to the page's as well, which lets nothing frame it."""

    async def sending(message: Message) -> None:
        if message["type"] == "http.response.start":
            headers = list(message.get("headers", []))
            own = any(name == b"content-security-policy" for name, _ in headers)
            added = [
                each for each in _ALWAYS if not (own and each[0] == b"content-security-policy")
            ]
            message = {**message, "headers": [*headers, *added]}
        await send(message)

    return sending
