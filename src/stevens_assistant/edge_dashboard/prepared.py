"""The prepared-work view's requests (Stevens project,
`docs/areas/dashboard/design/work-pages.md`, "Data", "The prepared-work view" and "When a step
fails").

On `/prepared` the edge sends the whole list, `{"list": N, "entries": [...]}`, when the socket opens
and at each call of `changed`, N rising each time, or `{"error": reason}` where the list cannot be
given. The page sends nothing, and a socket that does is closed.

`POST /prepared/open` takes `{"number": N}`, an entry's number, and answers as `bodies` sets out, or
`{"refused": reason}`, or `{"error": reason}` with status 503. Only the item the entry names is
opened.

`prepared` holds neither an entry's state nor when it was made, and the gate names no prompt's
entry, so each is read by what `core` passes in; `concerns_in` makes the concerned item's reader
from the records', and `subjects_in` the reader of a clashing event's subject. A reader that cannot
read raises `ReadFailed`.

A raised request keeps neither what its clashes are with nor a note, so both are filled here as the
list is read (`work-pages-decisions/2026-12-22-2.md`, "Where a clash's `what` and a raised request's
`note` come from").
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import anyio
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from stevens_assistant.edge_dashboard.bodies import Bodies
from stevens_assistant.edge_dashboard.items import (
    Item,
    NotOpened,
    OpenItem,
    ReadFailed,
    failed,
    failure,
    number_body,
)
from stevens_assistant.prepared import (
    Draft,
    InvitationAnswer,
    NotPrepared,
    Place,
    Prepared,
    PreparedEntry,
    RaisedRequest,
    ReplyAnswer,
    ShownClash,
)
from stevens_assistant.records import ItemConcern, Unreadable

_REFUSED = 1008

_NO_ENTRY = "There is no such prepared work: it was used or withdrawn."
_NO_ITEM = "This entry names no item on your account."
_CANNOT_OPEN = "Items cannot be opened yet: this part of the assistant is not built."
_NOT_BUILT = "This part of the assistant is not built yet."
_NOT_READ = "The prepared work could not be read"
_NOT_HELD = "This item is not in the records, so it cannot be opened."
_NOT_HELD_SENDER = "Not in the records"
_NO_SENDER = "No sender in the records"
_NO_SUBJECT = "The records hold no subject for this event."
_NO_FREE_TIME = (
    "No free time is left once your hard preferences are kept, so only an answer that keeps to them"
    " is prepared."
)

# `RaisedRequest.kind` holds the chain's `RequestKind` value, which an edge may not import
# (CH-153), so each raised kind's value is written here beside the page's name for it.
_REQUEST_KINDS = {
    "an invitation": "invitation",
    "a proposed meeting": "proposed meeting",
    "a notice of an event its sender holds for him": "event notice",
}
# The calendar primitives' responses by the page's names.
_RESPONSES = {"accept": "accept", "tentativelyAccept": "tentative", "decline": "decline"}
# The calendar's `show_as` values by the page's names; any other is shown as unknown.
_SHOWS = {
    "busy": "busy",
    "oof": "oof",
    "tentative": "tentative",
    "free": "free",
    "workingElsewhere": "working elsewhere",
    "unknown": "unknown",
}


@dataclass(frozen=True)
class Stamp:
    """What an entry's line shows of the entry itself."""

    state: str
    made: datetime
    """With its time zone."""


@dataclass(frozen=True)
class Concern:
    """The item an entry concerns."""

    item: Item | None
    """None where the records hold no one item by the entry's ID."""
    sender: str
    """Its sender's name and address, as text."""
    unverified: bool
    """The records' mark on the item (arrivals R-120)."""


type StampOf = Callable[[PreparedEntry], Stamp]
type ConcernOf = Callable[[str], Concern]
"""Reads the concerned item by the ID the entry holds."""


def concerns_in(find: Callable[[str], ItemConcern | None | Unreadable]) -> ConcernOf:
    """The concerned item's reader over the records' `find_item_concern`. An item the records do not
    hold as one item is still listed, marked unverified, since its mark cannot be read and one
    such entry should not hide the rest of the list; it cannot be opened."""

    def concern_of(identity: str) -> Concern:
        match find(identity):
            case Unreadable(why=why):
                raise ReadFailed(why)
            case None:
                return Concern(None, _NOT_HELD_SENDER, True)
            case ItemConcern() as held:
                item = Item(held.kind, held.identity_type, held.identity)
                if held.sender is None:
                    return Concern(item, _NO_SENDER, held.unverified)
                address = held.sender.address
                sender = address if held.sender.name is None else f"{held.sender.name} <{address}>"
                return Concern(item, sender, held.unverified)

    return concern_of


type SubjectOf = Callable[[str, str], str | None]
"""Reads an event's subject by the identity type and identity a clash holds; None where none is
held."""


def subjects_in(find: Callable[[str, str], str | None | Unreadable]) -> SubjectOf:
    """An event subject's reader over the records' `find_item_subject`."""

    def subject_of(identity_type: str, identity: str) -> str | None:
        match find(identity_type, identity):
            case Unreadable(why=why):
                raise ReadFailed(why)
            case subject:
                return subject

    return subject_of


type PromptsOf = Callable[[], Mapping[int, int]]
"""The open prompt that carries out each entry that has one, by the entry's number."""


@dataclass(frozen=True)
class _Named:
    """What a clash is with, and its two marks."""

    what: str
    unanswered: bool
    unverified: bool


type _NameOf = Callable[[ShownClash], _Named | None]
"""None where the clash is left out."""


@dataclass(frozen=True)
class _Socket:
    loop: asyncio.AbstractEventLoop
    changed: asyncio.Event


class PreparedView:
    """Made once, with the core's `prepared`. Until the readers exist, no list that holds an entry
    can be given, no entry names a prompt and no item is opened."""

    def __init__(
        self,
        prepared: Prepared,
        bodies: Bodies,
        *,
        stamp_of: StampOf | None = None,
        concern_of: ConcernOf | None = None,
        subject_of: SubjectOf | None = None,
        prompts_of: PromptsOf | None = None,
        open_item: OpenItem | None = None,
    ) -> None:
        self._prepared = prepared
        self._bodies = bodies
        self._stamp_of = stamp_of
        self._concern_of = concern_of
        self._subject_of = subject_of
        self._prompts_of = prompts_of
        self._open_item = open_item
        self._numbers = itertools.count(1)
        self._sockets: set[_Socket] = set()

    def routes(self) -> list[BaseRoute]:
        return [
            WebSocketRoute("/prepared", self._serve),
            Route("/prepared/open", self._open, methods=["POST"]),
        ]

    def changed(self) -> None:
        """Sends each open socket the list again. Called from any thread."""
        for socket in tuple(self._sockets):
            with contextlib.suppress(RuntimeError):  # The loop has closed: the dashboard has stopped.
                socket.loop.call_soon_threadsafe(socket.changed.set)

    async def _serve(self, websocket: WebSocket) -> None:
        await websocket.accept()
        socket = _Socket(asyncio.get_running_loop(), asyncio.Event())
        self._sockets.add(socket)
        refused = False
        try:
            async with anyio.create_task_group() as tasks:

                async def send() -> None:
                    with contextlib.suppress(WebSocketDisconnect):
                        await self._lists(websocket, socket)
                    tasks.cancel_scope.cancel()

                tasks.start_soon(send)
                refused = (await websocket.receive())["type"] != "websocket.disconnect"
                tasks.cancel_scope.cancel()
        finally:
            self._sockets.discard(socket)
        if refused:
            with contextlib.suppress(RuntimeError, WebSocketDisconnect, OSError):
                await websocket.close(code=_REFUSED)

    async def _lists(self, websocket: WebSocket, socket: _Socket) -> None:
        """The first list, then one at each change; a change while a list is read is sent after."""
        while True:
            socket.changed.clear()
            # Taken before the read, so that a higher number never carries an older list.
            number = next(self._numbers)
            await websocket.send_text(json.dumps(await self._message(number)))
            await socket.changed.wait()

    async def _message(self, number: int) -> dict[str, object]:
        try:
            entries = await anyio.to_thread.run_sync(self._entries)
        except Exception as error:
            return {"error": failure(_NOT_READ, error)}
        return {"list": number, "entries": entries}

    def _entries(self) -> list[dict[str, object]]:
        entries = self._prepared.list()
        prompts: Mapping[int, int] = {} if self._prompts_of is None else self._prompts_of()
        return [self._value(each, prompts.get(each.number)) for each in entries]

    def _value(self, entry: PreparedEntry, prompt: int | None) -> dict[str, object]:
        if self._stamp_of is None:
            raise ReadFailed(_NOT_BUILT)
        stamp = self._stamp_of(entry)
        if stamp.made.utcoffset() is None:
            # `astimezone` would take it for the machine's own time.
            raise ValueError(f"entry {entry.number}: the time it was made has no zone")
        kind, content = _content(entry, self._named)
        concerns = None
        if entry.concerns is not None:
            # Never given as concerning nothing, which would drop an unverified sender's mark.
            if self._concern_of is None:
                raise ReadFailed(_NOT_BUILT)
            concern = self._concern_of(entry.concerns)
            concerns = {
                "item": entry.concerns,
                "sender": concern.sender,
                "unverified": concern.unverified,
            }
        return {
            "number": entry.number,
            "kind": kind,
            "state": stamp.state,
            "made": stamp.made.astimezone(UTC).isoformat(),
            "concerns": concerns,
            "prompt": prompt,
            "content": content,
        }

    def _named(self, clash: ShownClash) -> _Named | None:
        """What a clash is with: another raised request, by its wording, or an event, by its
        subject."""
        if clash.request is not None:
            try:
                entry = self._prepared.get(clash.request)
            except NotPrepared:
                return None
            if not isinstance(entry.content, RaisedRequest):
                raise ValueError(f"entry {entry.number}, named by a clash, is not a raised request")
            unverified = False
            if entry.concerns is not None:
                if self._concern_of is None:
                    raise ReadFailed(_NOT_BUILT)
                unverified = self._concern_of(entry.concerns).unverified
            return _Named(entry.content.wording, unanswered=True, unverified=unverified)
        if self._subject_of is None:
            raise ReadFailed(_NOT_BUILT)
        subject = self._subject_of(clash.identity_type, clash.identity)
        # A subject with no letter or digit names nothing, and the page refuses a clash whose `what`
        # names nothing (prepared.ts, `isName`), which would hide the whole request.
        names = subject is not None and any(each.isalnum() for each in subject)
        what = subject if subject is not None and names else _NO_SUBJECT
        return _Named(what, unanswered=False, unverified=False)

    async def _open(self, request: Request) -> Response:
        number = await number_body(request)
        if isinstance(number, Response):
            return number
        try:
            return await anyio.to_thread.run_sync(self._opened, number)
        except Exception as error:
            return failed("The item could not be opened", error)

    def _opened(self, number: int) -> Response:
        try:
            entry = self._prepared.get(number)
        except NotPrepared:
            return JSONResponse({"refused": _NO_ENTRY})
        if entry.concerns is None:
            return JSONResponse({"refused": _NO_ITEM})
        if self._concern_of is None:
            return JSONResponse({"refused": _CANNOT_OPEN})
        item = self._concern_of(entry.concerns).item
        if item is None:
            return JSONResponse({"refused": _NOT_HELD})
        if self._open_item is None:
            return JSONResponse({"refused": _CANNOT_OPEN})
        opened = self._open_item(item)
        if isinstance(opened, NotOpened):
            return JSONResponse({"refused": opened.reason})
        return self._bodies.answer(opened)


def _content(entry: PreparedEntry, name_of: _NameOf) -> tuple[str, dict[str, object]]:
    """The entry's kind, by name, and its content as the page renders it."""
    match entry.content:
        case Draft() as draft:
            return "draft", {
                "to": draft.to,
                "cc": draft.cc,
                "bcc": draft.bcc,
                "subject": draft.subject,
                "body": draft.text,
                # Each place he has not filled, which the page shows marked (R-24).
                "places": _places(draft.unfilled()),
            }
        case RaisedRequest() as request:
            return "scheduling_request", _request(request, name_of)


def _request(request: RaisedRequest, name_of: _NameOf) -> dict[str, object]:
    """A raised request's content (work-pages "Data", `scheduling_request`), every time in his
    mailbox's zone."""
    kind = _REQUEST_KINDS[request.kind]
    # The chain keeps no answer only for an event notice (`calendar.operations.answering`), and the
    # page refuses any other request with none, so another is a fault of the store.
    if request.answer is None and kind != "event notice":
        raise ValueError(f"a raised {kind} that expects an answer holds none")
    zone = ZoneInfo(request.zone)
    # The request leaves its time open, none is proposed and none is free (extension 8a).
    no_time_left = bool(request.open_within) and request.proposed is None and not request.free
    return {
        "zone": request.zone,
        "request": {
            "kind": kind,
            "wording": request.wording,
            "people": request.people,
            "named": _spans(request.named, zone),
            "open_within": _spans(request.open_within, zone),
            "length": None if request.length is None else request.length // timedelta(minutes=1),
        },
        "clashes": [
            _clash(each, named, zone)
            for each in request.clashes
            if (named := name_of(each)) is not None
        ],
        "proposed": None if request.proposed is None else _span(request.proposed, zone),
        "free": _spans(request.free, zone),
        "free_for_all": _spans(request.free_for_all, zone),
        "unread": request.unread,
        "answer": None if request.answer is None else _answer(request.answer),
        "note": _NO_FREE_TIME if no_time_left else None,
    }


def _answer(answer: InvitationAnswer | ReplyAnswer) -> dict[str, object]:
    match answer:
        case InvitationAnswer(response=response, comment=comment):
            return {"kind": "response", "as": _RESPONSES[response], "body": comment, "places": []}
        case ReplyAnswer() as reply:
            return {"kind": "reply", "body": reply.text, "places": _places(reply.unfilled())}


def _places(places: tuple[Place, ...]) -> list[dict[str, object]]:
    """Each place he has not filled, by its offsets into the body, which the page shows marked
    (R-24); a filled place is shown as the body's text alone."""
    return [{"start": place.start, "end": place.end, "label": place.label} for place in places]


def _clash(clash: ShownClash, named: _Named, zone: ZoneInfo) -> dict[str, object]:
    return {
        "what": named.what,
        **_span((clash.start, clash.end), zone),
        "shows": _SHOWS.get(clash.show_as, "unknown"),
        "unanswered": named.unanswered,
        "unverified": named.unverified,
    }


def _spans(spans: tuple[tuple[datetime, datetime], ...], zone: ZoneInfo) -> list[dict[str, str]]:
    return [_span(each, zone) for each in spans]


def _span(span: tuple[datetime, datetime], zone: ZoneInfo) -> dict[str, str]:
    start, end = span
    return {"start": _local(start, zone), "end": _local(end, zone)}


def _local(time: datetime, zone: ZoneInfo) -> str:
    if time.utcoffset() is None:
        # `astimezone` would take it for the machine's own time.
        raise ValueError("a raised request's time has no zone")
    return time.astimezone(zone).isoformat()
