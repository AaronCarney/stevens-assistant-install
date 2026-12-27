"""The listen control: `POST /listen` (Stevens project, `docs/areas/dashboard/design/dashboard-screen.md`,
"Order of steps" 5; `voice.md`).

`POST /listen` takes `{}` and writes the voice key into the waiting session's pseudo-console;
`{"action": "stop"}` writes an edit that stops listening and keeps his words unsent, and
`{"action": "send"}` writes Enter (Aaron, 2026-12-24: "the send button needs to be separated from the
listen and then stop listening button"). Each is answered `{"done": "sent"}`, or
`{"done": "not_sent", "told": ...}` where no waiting session runs. It leaves the prompt in front of him. The dashboard has no request box: he types in the terminal panel,
whose chat's hook takes his words to the word matcher (dashboard CH-10).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route

from stevens_assistant.edge_dashboard.items import json_body, malformed

VOICE_KEY = " "
"""Claude Code's voice key in tap mode, which starts dictation where the prompt is empty
(`docs/reference/claude-code/terminal.json`, K3)."""

KEYS = {
    # Any edit of the prompt stops a tap recording and keeps its words unsent, where Esc would discard
    # them (Claude Code's voice-dictation.md, "dictation stopped: the prompt changed"): a character
    # typed and rubbed out at once leaves the words as they were.
    "stop": ".\x7f",
    "send": "\r",
}
"""The keys `{"action": ...}` writes."""

NOT_RUNNING = (
    "The assistant's session in the panel is not running. Start it again in the panel, then press the"
    " button once more."
)


class Listen:
    """Made once, with `type_in`, which writes into the waiting session's pseudo-console and says
    False where none runs."""

    def __init__(self, type_in: Callable[[str], Awaitable[bool]]) -> None:
        self._type_in = type_in

    def routes(self) -> list[BaseRoute]:
        return [Route("/listen", self._listen, methods=["POST"])]

    async def _listen(self, request: Request) -> Response:
        body = await json_body(request)
        if isinstance(body, Response):
            return body
        action = body.value.get("action") if isinstance(body.value, dict) and len(body.value) == 1 else None
        key = VOICE_KEY if body.value == {} else KEYS.get(action) if isinstance(action, str) else None
        if key is None:
            return malformed("not a tap")
        if await self._type_in(key):
            return JSONResponse({"done": "sent"})
        return JSONResponse({"done": "not_sent", "told": NOT_RUNNING})
