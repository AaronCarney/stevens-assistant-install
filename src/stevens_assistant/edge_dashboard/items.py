"""An item on his account as the screen opens it, and what the screen's reading requests share
(Stevens project, `docs/areas/dashboard/design/dashboard-screen.md`, "The history view", step 4, and
"Data").

Opening takes the item's identity and no history entry, so that what opens an entry's item also
opens a found item (`docs/design/chains/look-up-and-count.md`, extension 5a). The edge may import
neither a slice's operations nor `m365` (CH-153), so what reads his account is given to it, and says
that a read failed by raising `ReadFailed`.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import cast

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

_log = logging.getLogger(__name__)

HIGHEST_NUMBER = 2**63 - 1
"""The highest number a work entry or a prepared entry can have."""


@dataclass(frozen=True)
class Item:
    kind: str
    identity_type: str
    identity: str


@dataclass(frozen=True)
class Opened:
    title: str
    body: str
    """The item's HTML, which the page shows in a sandboxed frame."""


@dataclass(frozen=True)
class NotOpened:
    reason: str


type OpenItem = Callable[[Item], Opened | NotOpened]
"""Reads the item from his account. Raises `ReadFailed` where it cannot."""


class ReadFailed(Exception):
    """A read of his account failed. Its text is a reason written for him."""


def unavailable(reason: str) -> Response:
    """The answer the edge could not give."""
    return JSONResponse({"error": reason}, status_code=503)


def failed(what: str, error: Exception) -> Response:
    """The answer where a read or a write raised."""
    return unavailable(failure(what, error))


def failure(what: str, error: Exception) -> str:
    """The reason he is given where a read or a write raised. Only `ReadFailed` carries text for
    him; any other error's text is for the log."""
    if isinstance(error, ReadFailed):
        return str(error)
    _log.error("%s", what, exc_info=error)
    return f"{what}. Something went wrong in the assistant."


@dataclass(frozen=True)
class Body:
    value: object
    """What the request's JSON holds, not yet checked."""


async def json_body(request: Request) -> Body | Response:
    """What a request posts, or the answer that refuses it."""
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        return malformed("not JSON", status=415)
    try:
        return Body(json.loads(await request.body()))
    except (ValueError, RecursionError):  # The last, for a body nested past what can be read.
        return malformed("not JSON")


async def number_body(request: Request) -> int | Response:
    """The entry's number a request posts as `{"number": N}` and nothing else, or the answer that
    refuses it."""
    body = await json_body(request)
    if isinstance(body, Response):
        return body
    given = body.value
    if isinstance(given, dict):
        fields = cast(dict[str, object], given)
        number = fields.get("number")
        if set(fields) == {"number"} and type(number) is int and 0 < number <= HIGHEST_NUMBER:
            return number
    return malformed("not an entry's number")


def malformed(reason: str, *, status: int = 400) -> Response:
    """The answer to a request that cannot be run."""
    return JSONResponse({"error": reason}, status_code=status)
