"""The lookups view's requests (Stevens project, `docs/areas/dashboard/design/work-pages.md`, "Data",
"The lookups view" and "When a step fails").

`POST /lookups` takes the fields of the `records_look_up` tool that a form can fill without matching
his words to a person, and `POST /lookups/count` those with `records_count`'s span and its
breakdown by kind. Each answers `{"lines": [...]}`, the records' own text, or
`{"refused": reason}`; any other body answers `{"error": reason}` with status 400, and
records that cannot be read, with 503.

Each field is that of `edge_mcp/tools.py`, defined again because no edge imports another; a test
holds each equal to the tools' field of its name.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import replace
from typing import Annotated, Literal

import anyio
from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
)
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route

from stevens_assistant.edge_dashboard.items import (
    failed,
    json_body,
    malformed,
    unavailable,
)
from stevens_assistant.records.folders import (
    FOLDER_NAMES,
    FolderIds,
    FolderUnread,
    NoFolderIds,
    folder_names,
    folders_by_id,
)
from stevens_assistant.records import (
    FIELDS,
    Address,
    AddressKind,
    ByKind,
    Count,
    Matching,
    Period,
    Query,
    Records,
    Refusal,
    Unit,
    Unreadable,
)


class _Fields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


type _Name = Annotated[str, Field(min_length=1)]


_NAMES = ", ".join(FIELDS)
_TIMES = ", ".join(name for name, declared in FIELDS.items() if declared.time)
type _Lax[T] = Annotated[T, Field(strict=False)]
"""A value JSON carries as text, such as one of a fixed set of words, read from that text."""


_ISO_TIME = re.compile(r"\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}")


def _iso_text_only(given: object) -> object:
    if not isinstance(given, str) or not _ISO_TIME.match(given):
        raise ValueError("a time is given as ISO 8601 text, with its time zone")
    return given


type _Time = Annotated[AwareDatetime, Field(strict=False), BeforeValidator(_iso_text_only)]
"""A time as ISO 8601 text with its zone. A number, or digits as text, which pydantic would read as
seconds in UTC, is refused, as it names no zone."""


class _ContainingField(_Fields):
    field: str = Field(description=f"One of the fields a query may name: {_NAMES}. {FOLDER_NAMES}")
    text: _Name = Field(description="Words the field's text holds, in capitals or not.")


class _AddressField(_Fields):
    address: _Name
    kind: _Lax[AddressKind]


class _PeriodFields(_Fields):
    since: _Time | None = Field(
        default=None, description="The period's start, taken in, with its time zone."
    )
    until: _Time | None = Field(
        default=None, description="The period's end, left out, with its time zone."
    )
    on: str | None = Field(
        default=None,
        description=f"A time the item holds that the period is set on: {_TIMES}. Leave it out for"
        " when the happening took place.",
    )


class _QueryFields(_Fields):
    kinds: list[_Name] = Field(
        default_factory=list[str], description="Kinds of item, such as message or event; any of them."
    )
    fields_containing: list[_ContainingField] = Field(
        default_factory=list[_ContainingField], description="Fields whose text holds words; all of them."
    )
    addresses: list[_AddressField] = Field(default_factory=list[_AddressField])
    period: _PeriodFields | None = None

    def query(self) -> Query:
        period = self.period
        return Query(
            kinds=tuple(self.kinds),
            fields=tuple(Matching(each.field, each.text) for each in self.fields_containing),
            addresses=tuple(Address(each.address, each.kind) for each in self.addresses),
            period=None if period is None else Period(period.since, period.until, period.on),
        )


class _BreakdownFields(_Fields):
    by: Literal["kind"]


class _CountFields(_Fields):
    query: _QueryFields
    breakdown: _BreakdownFields | None = None
    span: _Lax[Unit] | None = Field(default=None, description="The span of time each part covers.")

    def count(self) -> Count:
        by = None if self.breakdown is None else ByKind()
        return Count(self.query.query(), by, self.span)


class LookupsView:
    """Made once, with the core's records."""

    def __init__(self, records: Records, *, well_known_folders: FolderIds | None = None) -> None:
        """`well_known_folders` gives the IDs of his well-known folders, as it does the tools, so
        that the form finds a folder by that name and a message's folder is shown by it."""
        self._records = records
        self._folders = NoFolderIds() if well_known_folders is None else well_known_folders

    def routes(self) -> list[BaseRoute]:
        return [
            Route("/lookups", self._look_up, methods=["POST"]),
            Route("/lookups/count", self._count, methods=["POST"]),
        ]

    async def _look_up(self, request: Request) -> Response:
        return await _answer(request, _QueryFields, self._found)

    async def _count(self, request: Request) -> Response:
        return await _answer(request, _CountFields, self._counted)

    def _found(self, given: _QueryFields) -> Response:
        query = folders_by_id(given.query(), self._folders)
        if isinstance(query, FolderUnread):
            return JSONResponse({"refused": query.why})
        found = self._records.look_up(query)
        if isinstance(found, Refusal | Unreadable):
            return _unanswered(found)
        return _lines(self._records.describe(found, folder_names(self._folders)))

    def _counted(self, given: _CountFields) -> Response:
        count = given.count()
        query = folders_by_id(count.query, self._folders)
        if isinstance(query, FolderUnread):
            return JSONResponse({"refused": query.why})
        count = replace(count, query=query)
        counted = self._records.count(count)
        if isinstance(counted, Refusal | Unreadable):
            return _unanswered(counted)
        return _lines(
            self._records.describe_count(count, counted, folder_names(self._folders))
        )


async def _answer[F: _Fields](
    request: Request, fields: type[F], run: Callable[[F], Response]
) -> Response:
    body = await json_body(request)
    if isinstance(body, Response):
        return body
    try:
        given = fields.model_validate(body.value)
    except ValidationError as error:
        faults = error.errors(include_url=False, include_input=False)
        return malformed(
            "; ".join(f"{'.'.join(map(str, each['loc']))}: {each['msg']}" for each in faults)
        )
    try:
        return await anyio.to_thread.run_sync(run, given)
    except Exception as error:
        return failed("The records could not be searched", error)


def _unanswered(result: Refusal | Unreadable) -> Response:
    match result:
        case Refusal(why=why):
            return JSONResponse({"refused": why})
        case Unreadable(why=why):
            return unavailable(why)


def _lines(text: str | Unreadable) -> Response:
    if isinstance(text, Unreadable):
        return unavailable(text.why)
    # At newlines alone: the records write every other line break in a value as its code.
    return JSONResponse({"lines": text.split("\n")})
