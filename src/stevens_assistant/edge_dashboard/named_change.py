"""A named value changed from the dashboard, `POST /settings/named` (Stevens project,
`docs/areas/dashboard/design/dashboard-settings.md`, "Data" and "Order of steps" 4 and 5; dashboard
R-228, approvals R-146).

The page posts `{"id", "version", "value"}`. The edge reads the named value's current version and
answers `{"changed": true}` where the one sent differs; otherwise it builds the new named value from
the current one with only its value replaced, a value of the type the current one holds, and hands
it to `change_setting_on_dashboard`. No model takes part (CH-11). A value the settings store
refuses, one of the three words equal to another, to a word kept as a request, or folding to
nothing (approvals R-147), or one of the three times out of range, is answered as refused with the
store's reason, as the chain's own check answers it: where the store refuses it at the write, a
write by another route came between the check and the write (meta's review of E6.7, 2110 low 4).

The edge may not import `chains` (CH-153, `.importlinter`), so the chain's ends, `Stored`,
`Refused` and the gate's `Waiting`, are told apart here by what they carry.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import replace
from typing import Protocol, cast

import anyio
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route

from stevens_assistant.edge_dashboard.chain_ends import answer_to_end
from stevens_assistant.edge_dashboard.items import failed, json_body, malformed
from stevens_assistant.gate import Waiting
from stevens_assistant.settings import NamedValueRefused
from stevens_assistant.settings.records import NamedValue, NamedValueType

__all__ = ["NamedChange"]

FAILED = "The named value could not be changed"


class _Refused(Protocol):
    """`store_setting_change.Refused`: nothing was stored."""

    @property
    def reason(self) -> str: ...


class _Stored(Protocol):
    """`store_setting_change.Stored`."""

    @property
    def work(self) -> int: ...


type _Ended = _Stored | _Refused | Waiting
"""`store_setting_change.Ended`, as the edge may know it."""


class _Wrong(Exception):
    """A request the edge refuses with 400; its text is the reason."""


class _Unknown(Exception):
    """`read_named` knows no such ID: 400. A `LookupError` from anywhere else answers 503."""


class NamedChange:
    """`routes()` gives `POST /settings/named`. `read_named` gives the current named value by ID and
    raises `LookupError` for an unknown one; `change` is `change_setting_on_dashboard` with
    `Route.DASHBOARD`. `only`, where given, names the named values served; any other answers as
    unknown, as in 0.1.0, where light or dark alone is changed from the dashboard (dashboard
    CH-12)."""

    def __init__(
        self,
        read_named: Callable[[str], NamedValue],
        change: Callable[[NamedValue], _Ended],
        *,
        only: Collection[str] | None = None,
    ) -> None:
        self._read_named = read_named
        self._change = change
        self._only = only

    def routes(self) -> list[BaseRoute]:
        return [Route("/settings/named", self._named, methods=["POST"])]

    async def _named(self, request: Request) -> Response:
        body = await json_body(request)
        if isinstance(body, Response):
            return body
        sent = _sent(body.value)
        if sent is None:
            return malformed("not a named value's change")
        try:
            answer = await anyio.to_thread.run_sync(lambda: self._answer(*sent))
        except _Wrong as wrong:
            return malformed(str(wrong))
        except _Unknown:
            return malformed("no such named value")
        except NamedValueRefused as refused:
            # The chain refuses such a value before it writes, so one the store refuses at the
            # write was made so by another write meanwhile: a refusal, not a malformed request.
            return JSONResponse({"refused": str(refused)})
        except Exception as error:
            return failed(FAILED, error)
        return JSONResponse(answer)

    def _answer(self, value_id: str, version: int, value: object) -> dict[str, object]:
        try:
            if self._only is not None and value_id not in self._only:
                raise LookupError(f"named value {value_id} is not served")
            current = self._read_named(value_id)
        except LookupError as unknown:
            raise _Unknown from unknown
        if version != current.version:
            return {"changed": True}
        return _answer_to(self._change(replace(current, value=_of_kind(current.value, value))))


def _answer_to(ended: object) -> dict[str, object]:
    """The answer to the chain's end; any end that is none of its three raises, which answers 503,
    never `stored`."""
    answer = answer_to_end(ended, NamedValue)
    if answer is None:
        raise TypeError(f"the chain ended with {type(ended).__name__}, none of its ends")
    return answer


def _sent(given: object) -> tuple[str, int, object] | None:
    if not isinstance(given, dict):
        return None
    fields = cast(dict[str, object], given)
    if set(fields) != {"id", "version", "value"}:
        return None
    value_id, version = fields["id"], fields["version"]
    if not isinstance(value_id, str) or type(version) is not int:
        return None
    return value_id, version, fields["value"]


def _of_kind(current: NamedValueType, sent: object) -> NamedValueType:
    """`sent` as a value of the type `current` holds; raises `_Wrong` where it is not one."""
    if isinstance(current, bool):
        if isinstance(sent, bool):
            return sent
    elif isinstance(current, int):
        if type(sent) is int:
            return sent
    elif isinstance(current, str):
        if isinstance(sent, str):
            return _word(sent)
    elif isinstance(sent, list):
        words = cast(list[object], sent)
        if all(isinstance(word, str) for word in words):
            return tuple(_word(word) for word in cast(list[str], words))
    raise _Wrong("not a value of its kind")


def _word(sent: str) -> str:
    if not sent.strip():
        raise _Wrong("an empty word")
    return sent
