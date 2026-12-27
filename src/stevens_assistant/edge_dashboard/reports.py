"""The reports view's requests (Stevens project, `docs/areas/dashboard/design/work-pages.md`, "Data",
"Reports").

`GET /reports` answers `{"reports": [...]}`, newest first; `POST /reports/open` takes `{"id": ID}`,
an ID being text or a whole number, and answers as "Showing a body" sets, or `{"refused": reason}`.
Any other body answers `{"error": reason}` with status 400.

No report is kept before E8.4, which decides the store (Q-175), so the list is empty and every open
is refused as naming no report; E8.4 gives this view its store.
"""

from __future__ import annotations

from typing import cast

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route

from stevens_assistant.edge_dashboard.items import json_body, malformed

_NO_REPORT = "There is no such report."


class ReportsView:
    """Made once by the core."""

    def routes(self) -> list[BaseRoute]:
        return [
            Route("/reports", self._list, methods=["GET"]),
            Route("/reports/open", self._open, methods=["POST"]),
        ]

    async def _list(self, _: Request) -> Response:
        return JSONResponse({"reports": []})

    async def _open(self, request: Request) -> Response:
        body = await json_body(request)
        if isinstance(body, Response):
            return body
        if not _names_a_report(body.value):
            return malformed("not a report's ID")
        return JSONResponse({"refused": _NO_REPORT})


def _names_a_report(given: object) -> bool:
    """Whether a body is `{"id": ID}` and nothing else, as the page's `openRequest` sends it."""
    if not isinstance(given, dict):
        return False
    fields = cast(dict[str, object], given)
    report = fields.get("id")
    return set(fields) == {"id"} and (isinstance(report, str) or type(report) is int)
