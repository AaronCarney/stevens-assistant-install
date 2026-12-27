"""The contacts view's request, `GET /contacts` (Stevens project,
`docs/areas/dashboard/design/dashboard-screen.md`, "Data" and "The contacts view").

It answers `{"contacts": [{"id", "name", "details": [[field, value], ...]}]}`, read at each request,
or `{"error": reason}` with status 503. Until setup's first run has ended well it reads nothing and
says when his contacts are read, since nothing reads his account before then (INSTALL.md, step 15, as at d9bd6ffd).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

import anyio
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route

from stevens_assistant.edge_dashboard.items import failed, unavailable

_NOT_BUILT = "This part of the assistant is not built yet."
_BEFORE_FIRST_RUN = "They are read only once the assistant's first run on your account has ended."


@dataclass(frozen=True)
class Contact:
    id: str
    name: str
    details: tuple[tuple[str, str], ...]
    """Each stored detail, as its field's name and value."""


type ListContacts = Callable[[], Sequence[Contact]]
"""Every contact of his account, each once. Raises `ReadFailed` where they cannot be read."""


class ContactsView:
    """`list_contacts` is None until `contacts.operations.list_all_contacts` is built.
    `set_up_ended` says whether setup's first run has ended well, asked at each request so that the
    view reads from the first request after that run."""

    def __init__(
        self, list_contacts: ListContacts | None, *, set_up_ended: Callable[[], bool]
    ) -> None:
        self._list = list_contacts
        self._set_up_ended = set_up_ended

    def routes(self) -> list[BaseRoute]:
        return [Route("/contacts", self._contacts)]

    async def _contacts(self, _: Request) -> Response:
        if self._list is None:
            return unavailable(_NOT_BUILT)
        if not self._set_up_ended():
            return unavailable(_BEFORE_FIRST_RUN)
        try:
            contacts = await anyio.to_thread.run_sync(self._list)
        except Exception as error:
            return failed("Your contacts could not be read", error)
        return JSONResponse(
            {
                "contacts": [
                    {"id": each.id, "name": each.name, "details": each.details}
                    for each in contacts
                ]
            }
        )
