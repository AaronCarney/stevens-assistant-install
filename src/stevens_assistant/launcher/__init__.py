"""The launcher behind his shortcut: it asks the core for a one-use code and opens the dashboard with
the code in an Edge app window (Stevens project, `docs/spec/choices.md`, CH-111;
`docs/design/claude-code-edge.md`, "The launcher's request"). It starts no Claude Code and asks the
core to start none, so no console window opens: he types in the dashboard's terminal panel.
`__main__.py` passes in Edge and the message box.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import cast

from stevens_assistant.sessions.pipe import connect, pipe_name

NOT_RUNNING = "The assistant is not running, or it did not answer. Nothing was opened."
NOT_OPENED = "Edge could not be started, so the dashboard could not be opened."

_LONGEST_ANSWER = 4096
"""In bytes. The answer is far shorter."""

_CODE = re.compile(r"[A-Za-z0-9_-]+")
"""The characters of a code, which go into the address unquoted."""

type Ask = Callable[[dict[str, object]], object]
"""Sends one request and gives the answer read from JSON. Raises `OSError` where the core is not
there or gave no answer, and `ValueError` where the answer is not one line of JSON."""


def asker(core_folder: Path) -> Ask:
    """Asks at the launcher's endpoint of the core whose folder is `core_folder`, one connection a
    request, as the endpoint takes."""
    name = pipe_name(core_folder, "launcher")

    def ask(request: dict[str, object]) -> object:
        connection = connect(name)
        try:
            connection.write(json.dumps(request).encode() + b"\n")
            line = connection.read_line(_LONGEST_ANSWER)
        finally:
            connection.close()
        if not line:
            raise OSError("the core gave no answer")
        return json.loads(line)

    return ask


def launch(ask: Ask, open_window: Callable[[str], None], tell: Callable[[str], None]) -> int:
    """Asks for the code and opens the dashboard; gives 0 where all went well, else 1."""
    try:
        address = _address(ask({"request": "code"}))
    except (OSError, ValueError):
        address = None
    if address is None:
        tell(NOT_RUNNING)
        return 1
    try:
        open_window(address)
    except OSError:
        tell(NOT_OPENED)
        return 1
    return 0


def _address(answer: object) -> str | None:
    """The dashboard's address, its host fixed, or None where the answer is not the core's."""
    fields = _fields(answer) or {}
    code, port = fields.get("code"), fields.get("port")
    if not isinstance(code, str) or not _CODE.fullmatch(code):
        return None
    if type(port) is not int or not 0 < port < 65536:
        return None
    return f"http://127.0.0.1:{port}/open?code={code}"


def _fields(answer: object) -> dict[str, object] | None:
    return cast(dict[str, object], answer) if isinstance(answer, dict) else None
