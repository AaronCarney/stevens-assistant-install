"""The edge's `POST /secrets`: a secret he enters on the page, handed to `core`'s `store_secret`
(Stevens project, `docs/areas/dashboard/design/dashboard-settings.md`, "Interface", "Order on the
page" 5, "Data", "Order of steps" 8 and "When a step fails"; dashboard FR-46, FR-47).

`POST /secrets` takes `{"name", "value"}` and answers `{"stored": true}` or `{"refused": reason}`; a
body that is not a JSON object answers `{"error": reason}` with status 400. The checks run in this
order: a name longer than 64 characters (refused with a reason that does not repeat it), a name
`secrets` would refuse, an empty or non-text value, the stores' key in any case, and a name Windows
keeps for a device. Writing the secrets folder and recording the save are `store`'s. The value goes
to `store` only: no answer, log record or exception of this route holds it, and the request's body
is never logged.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import cast

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route

from stevens_assistant.calls import Hidden
from stevens_assistant.edge_dashboard.items import json_body, malformed

STORE_KEY = "store-key"
"""The stores' key, which the page may not replace."""

LONGEST_NAME = 64
"""The most characters a secret's name may have."""

_NAME = re.compile(r"[A-Za-z0-9_-]+")
"""The names `secrets` accepts: ASCII letters, digits, hyphens and underscores."""

_DEVICE = re.compile(r"(?:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\..*)?", re.IGNORECASE)
"""The names Windows keeps for devices, with or without an extension: a file so named is the
device, not a file."""

_TOO_LONG = f"A secret's name is at most {LONGEST_NAME} characters."
_BAD_NAME = "A secret's name is one or more letters, digits, hyphens and underscores."
_NO_VALUE = "The secret's value is empty or is not text."
_STORE_KEY = (
    "The stores' key cannot be replaced here: replacing it leaves the four stores unreadable."
)
_A_DEVICE = "Windows keeps that name for a device, so it cannot name a secret."


class SavedNotRecorded(Exception):
    """`store` wrote the secret but could not record the save. Carries the secret's name only; the
    record's error is its `__cause__`, which is never shown or logged."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


def _refused(reason: str) -> Response:
    return JSONResponse({"refused": reason})


class SecretEntry:
    """`routes()` gives `POST /secrets`. `store` is `core`'s `store_secret(name, value)`, blocking
    file work that raises where the secret cannot be stored, and `SavedNotRecorded` where it was
    written but its save could not be recorded. He is told only that the named secret
    could not be stored: no error's text is shown, since a whole, partial or escaped value may be in it."""

    def __init__(self, store: Callable[[str, Hidden[str]], None]) -> None:
        self._store = store

    def routes(self) -> list[BaseRoute]:
        return [Route("/secrets", self._save, methods=["POST"])]

    async def _save(self, request: Request) -> Response:
        body = await json_body(request)
        if isinstance(body, Response):
            return body
        given = body.value
        if not isinstance(given, dict):
            return malformed("not a JSON object")
        fields = cast(dict[str, object], given)
        # Out of the body at once, and `Hidden` from here on, so that no traceback shows it.
        name, value = fields.get("name"), _hidden(fields.pop("value", None))
        # Before every other name check, so that no answer ever repeats a long name.
        if isinstance(name, str) and len(name) > LONGEST_NAME:
            return _refused(_TOO_LONG)
        if not isinstance(name, str) or _NAME.fullmatch(name) is None:
            return _refused(_BAD_NAME)
        if value is None:
            return _refused(_NO_VALUE)
        # Windows' disk does not tell case apart: any case of a name is the same file.
        if name.casefold() == STORE_KEY:
            return _refused(_STORE_KEY)
        if _DEVICE.fullmatch(name) is not None:
            return _refused(_A_DEVICE)
        try:
            await run_in_threadpool(self._store, name, value)
        except SavedNotRecorded:
            return _refused(f"{name} was saved, but the save could not be recorded.")
        except Exception:  # Neither logged nor shown: its text may hold the value, or part of it.
            return _refused(f"{name} could not be stored.")
        return JSONResponse({"stored": True})


def _hidden(given: object) -> Hidden[str] | None:
    """The value he entered, or None where it is no text or empty."""
    return Hidden(given) if isinstance(given, str) and given != "" else None
