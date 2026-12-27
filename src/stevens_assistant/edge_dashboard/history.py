"""The history view's requests (Stevens project,
`docs/areas/dashboard/design/dashboard-screen.md`, "Data", "The history view" and "When a step
fails").

`GET /history[?before=N][&since=T][&until=T]` answers `{"entries": [...], "more": bool}`, newest
first, read through the records' work lookup alone. A value that cannot be run, and a lookup the
records refuse, answer `{"error": reason}` with status 400.

`POST /history/reverse` takes `{"number": N}` and answers `{"done": M}`, the number of the
reversal's entry, or `{"refused": reason}`. Only a tag is reversed, through the core's `reverse`,
so the edge writes nothing to the records itself (`docs/design/chains/reverse-from-history.md`,
steps 1 and 2 and extension 2a; CH-153).

`POST /history/open` takes `{"number": N}` and answers as `bodies` sets out, with `unverified`
beside it, or `{"refused": reason}`.

Where the records or his account cannot be read, each answers `{"error": reason}` with status 503.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime

import anyio
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route

from stevens_assistant.edge_dashboard.bodies import Bodies
from stevens_assistant.edge_dashboard.items import (
    HIGHEST_NUMBER,
    Item,
    NotOpened,
    OpenItem,
    failed,
    number_body,
    unavailable,
)
from stevens_assistant.records import (
    HISTORY_ROWS,
    HistoryEntry,
    NotRemoved,
    Period,
    Records,
    Refusal,
    Removed,
    Unreadable,
    WorkLookup,
)

PAGE_SIZE = 50

_NO_ENTRY = "There is no such entry in the history."
_NO_ITEM = "This entry names no item on your account."
_NOT_BUILT = "Items cannot be opened yet: this part of the assistant is not built."
_NOT_READ = "The history could not be read"


class _Bad(Exception):
    """A value of the query that cannot be run."""


class HistoryView:
    """Made once. `reverse` is the core's reversal of a tag, by its work entry's number;
    `open_item` reads an item from his account, and until it exists, nothing is opened."""

    def __init__(
        self,
        records: Records,
        reverse: Callable[[int], Removed | NotRemoved],
        bodies: Bodies,
        *,
        open_item: OpenItem | None = None,
    ) -> None:
        self._records = records
        self._reverse_tag = reverse
        self._bodies = bodies
        self._open_item = open_item

    def routes(self) -> list[BaseRoute]:
        return [
            Route("/history", self._history),
            Route("/history/reverse", self._reverse, methods=["POST"]),
            Route("/history/open", self._open, methods=["POST"]),
        ]

    async def _history(self, request: Request) -> Response:
        try:
            before = _before_of(request)
            since, until = _time_of(request, "since"), _time_of(request, "until")
        except _Bad as bad:
            return JSONResponse({"error": str(bad)}, status_code=400)
        period = None if since is None and until is None else Period(since, until)
        # One more than a page, which says whether older entries remain.
        lookup = WorkLookup(HISTORY_ROWS, before=before, limit=PAGE_SIZE + 1, period=period)
        try:
            found = await anyio.to_thread.run_sync(self._records.look_up_work, lookup)
        except Exception as error:
            return failed(_NOT_READ, error)
        match found:
            case Refusal(why=why):
                return JSONResponse({"error": why}, status_code=400)
            case Unreadable(why=why):
                return unavailable(why)
            case entries:
                try:
                    values = [_value(each) for each in entries[:PAGE_SIZE]]
                except Exception as error:
                    return failed(_NOT_READ, error)
                return JSONResponse({"entries": values, "more": len(entries) > PAGE_SIZE})

    async def _reverse(self, request: Request) -> Response:
        """`reverse_tapped`. A tag is all that is reversed, and the records refuse any other
        entry."""
        number = await number_body(request)
        if isinstance(number, Response):
            return number
        try:
            removed = await anyio.to_thread.run_sync(self._reverse_tag, number)
        except Exception as error:
            return failed("Whether the tag was taken off is not known", error)
        if isinstance(removed, NotRemoved):
            return JSONResponse({"refused": removed.reason})
        return JSONResponse({"done": removed.entry})

    async def _open(self, request: Request) -> Response:
        number = await number_body(request)
        if isinstance(number, Response):
            return number
        try:
            return await anyio.to_thread.run_sync(self._opened, number)
        except Exception as error:
            return failed("The item could not be opened", error)

    def _opened(self, number: int) -> Response:
        # The newest entry below the next number is this one, where it is in the history at all.
        below = None if number == HIGHEST_NUMBER else number + 1
        found = self._records.look_up_work(WorkLookup(HISTORY_ROWS, before=below, limit=1))
        match found:
            case Refusal(why=why) | Unreadable(why=why):
                return unavailable(why)
            case (entry,) if entry.number == number:
                pass
            case _:
                return JSONResponse({"refused": _NO_ENTRY})
        if entry.item is None:
            return JSONResponse({"refused": _NO_ITEM})
        if self._open_item is None:
            return JSONResponse({"refused": _NOT_BUILT})
        item = Item(entry.item.kind, entry.item.identity_type, entry.item.identity)
        opened = self._open_item(item)
        if isinstance(opened, NotOpened):
            return JSONResponse({"refused": opened.reason})
        return self._bodies.answer(opened, unverified=entry.item.unverified)


def _value(entry: HistoryEntry) -> dict[str, object]:
    if entry.time.utcoffset() is None:
        # `astimezone` would take it for the machine's own time.
        raise ValueError(f"entry {entry.number}: its time has no zone")
    return {
        "number": entry.number,
        "time": entry.time.astimezone(UTC).isoformat(),
        "kind": entry.row,
        "action": entry.action,
        "level": entry.level,
        "subject": entry.subject,
        "outcome": entry.outcome,
        "reversed_by": entry.reversed_by,
        "reversible": entry.reversible,
        "openable": entry.item is not None,
        # Arrivals R-120: the history marks an item from an unverified sender.
        "unverified": entry.item is not None and entry.item.unverified,
    }


def _one(request: Request, name: str) -> str | None:
    values = request.query_params.getlist(name)
    if len(values) > 1:
        raise _Bad(f"{name} is given more than once")
    return values[0] if values else None


def _before_of(request: Request) -> int | None:
    given = _one(request, "before")
    if given is None:
        return None
    # Bounded in length, since `int` refuses very long text; the lookup refuses a number too high.
    if not re.fullmatch(r"-?[0-9]{1,30}", given):
        raise _Bad(f"before must be a whole number, not {given[:40]!r}")
    return int(given)


def _time_of(request: Request, name: str) -> datetime | None:
    given = _one(request, name)
    if given is None:
        return None
    bad = _Bad(f"{name} must be an ISO 8601 time with an offset, not {given[:40]!r}")
    # `fromisoformat` takes any character between the date and the time, where ISO 8601 has T.
    if given[10:11] != "T" and given[8:9] != "T":
        raise bad
    try:
        time = datetime.fromisoformat(given)
    except ValueError:
        raise bad from None
    if time.utcoffset() is None:
        raise bad
    return time
