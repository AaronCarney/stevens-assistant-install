"""The settings view's change, `POST /settings/change` (Stevens project,
`docs/areas/dashboard/design/dashboard-settings.md`, "Data", "Order of steps" 2 to 4, "When a step
fails"; dashboard R-225, CH-11).

The edge reads its clock once per request. At that one time it first has the store record an end
reached since the latest stored version, and answers "changed" where it did (settings design, "An
end met by a change"). It then reads the setting's current version at the same time, so that no
end falls between the two, refuses a change made to an earlier one, builds the
new setting from the current one with the one value replaced, and hands it on to
`change_setting_on_dashboard`. No model takes part (CH-11). A setting that does not exist answers
400; an ended one with no first default exists, so it answers 503 as any read that fails (meta's
review of f829df0, items 1 and 2). The source and version of what is stored
are the chain's to set, so the edge leaves them as they are.

The edge may not import `chains` (CH-153, `.importlinter`), so the chain's ends are typed here by
their shape (`edge_dashboard.chain_ends`). Only
`deciding` reads a level (`tests/project/test_imports.py`); the edge builds one from the closed set
to store it, and reads none.

No field is an end: a setting and a part take none (settings R-162).

Adding a part and changing a part's scope wait on lane-d's `Sentence.field`, and are refused here
until then.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol, cast

import anyio
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route

from stevens_assistant.edge_dashboard.chain_ends import answer_to_end
from stevens_assistant.edge_dashboard.items import failed, json_body, malformed
from stevens_assistant.gate import Waiting
from stevens_assistant.settings.records import Level, Part, Reach, Setting, Start, StartKind
from stevens_assistant.settings.store import EndedWithoutDefault

_CHANGE = frozenset({"setting", "version", "part", "field", "value"})
_REMOVE = frozenset({"setting", "version", "remove_part"})
_START = frozenset({"kind", "happening", "times"})


class _Unreadable(ValueError):
    """A request the page should not have sent; its text is the reason given back."""


def _level(value: object) -> Level:
    if isinstance(value, str) and value in {each.value for each in Level}:
        return Level(value)
    raise _Unreadable(f"{value!r} is no level")


def _reach(value: object) -> Reach:
    if isinstance(value, str) and value in {each.value for each in Reach}:
        return Reach(value)
    raise _Unreadable(f"{value!r} is no reach")


def _alert(value: object) -> bool:
    if isinstance(value, bool):
        return value
    raise _Unreadable("whether it alerts him is true or false")


def _destination(value: object) -> str | None:
    if value is None or (isinstance(value, str) and value.strip()):
        return value
    raise _Unreadable("a destination is text or null, never blank")


def _start(value: object) -> Start:
    if isinstance(value, dict):
        fields = cast(dict[str, object], value)
        kind, happening, times = fields.get("kind"), fields.get("happening"), fields.get("times")
        if (
            frozenset(fields) == _START
            and isinstance(kind, str)
            and kind in {each.value for each in StartKind}
            and (happening is None or isinstance(happening, str))
            and isinstance(times, list)
            and all(isinstance(each, str) for each in cast(list[object], times))
        ):
            return Start(StartKind(kind), happening, tuple(cast(list[str], times)))
    raise _Unreadable('a start is {"kind", "happening", "times"}')


_ON_THE_SETTING: dict[str, Callable[[object], object]] = {
    "level": _level,
    "start": _start,
    "destination": _destination,
    "reach": _reach,
    "alert": _alert,
}

_ON_A_PART: dict[str, Callable[[object], object]] = {
    "level": _level,
    "start": _start,
    "destination": _destination,
}


@dataclass(frozen=True)
class _Request:
    setting: str
    version: int
    build: Callable[[Setting], Setting]
    """The new setting from the current one; raises `_Unreadable` for a part it lacks."""


def _read(given: object) -> _Request:
    if not isinstance(given, dict):
        raise _Unreadable("not a change")
    fields = cast(dict[str, object], given)
    setting, version = fields.get("setting"), fields.get("version")
    if not isinstance(setting, str) or type(version) is not int:
        raise _Unreadable("not a change")
    if frozenset(fields) == _REMOVE:
        return _Request(setting, version, _removing(fields["remove_part"]))
    if frozenset(fields) == _CHANGE:
        build = _changing(fields["part"], fields["field"], fields["value"])
        return _Request(setting, version, build)
    if "add_part" in fields:
        raise _Unreadable("a part cannot be added here yet")
    raise _Unreadable("not a change")


def _removing(part_id: object) -> Callable[[Setting], Setting]:
    if not isinstance(part_id, str):
        raise _Unreadable("not a part's ID")

    def build(current: Setting) -> Setting:
        _part(current, part_id)
        return replace(current, parts=tuple(p for p in current.parts if p.id != part_id))

    return build


def _changing(part_id: object, field: object, sent: object) -> Callable[[Setting], Setting]:
    if part_id is not None and not isinstance(part_id, str):
        raise _Unreadable("not a part's ID")
    fields = _ON_THE_SETTING if part_id is None else _ON_A_PART
    if not isinstance(field, str) or field not in fields:
        raise _Unreadable(f"{field!r} is not changed here")
    value = fields[field](sent)

    def build(current: Setting) -> Setting:
        if part_id is None:
            return replace(current, **{field: value})
        changed = replace(_part(current, part_id), **{field: value})
        return replace(
            current, parts=tuple(changed if p.id == part_id else p for p in current.parts)
        )

    return build


def _part(setting: Setting, part_id: str) -> Part:
    for part in setting.parts:
        if part.id == part_id:
            return part
    raise _Unreadable(f"the setting has no part {part_id!r}")


class _Stored(Protocol):
    """The chain's `Stored`, by its shape."""

    @property
    def work(self) -> int: ...


class _Refused(Protocol):
    """The chain's `Refused`, by its shape."""

    @property
    def reason(self) -> str: ...


type Ended = _Stored | _Refused | Waiting
"""What `change_setting_on_dashboard` ends with."""


class SettingChange:
    """`routes()` gives `POST /settings/change`. `read_setting` is `SettingsStore.current_at`: the
    latest version by ID with the ends reached by the time given applied, raising `LookupError` for
    an unknown setting; `change` is `change_setting_on_dashboard` with `Route.DASHBOARD`.
    `record_ends` is `SettingsStore.record_ends`: called before the version check, it stores an end
    reached since the latest version as the next version and says whether it did, so that a change
    made on a page drawn before the end answers "changed" (settings design, "An end met by a
    change"; R-162, R-225). `clock` is read once per request, and both are given that one time.
    Neither `record_ends` nor `clock` has a default: an edge built without the one would take such
    a change, and one with a clock apart from the store's would read at another time."""

    def __init__(
        self,
        *,
        read_setting: Callable[[str, datetime], Setting],
        change: Callable[[Setting], Ended],
        record_ends: Callable[[str, datetime], bool],
        clock: Callable[[], datetime],
    ) -> None:
        self._read_setting = read_setting
        self._change = change
        self._record_ends = record_ends
        self._clock = clock

    def routes(self) -> list[BaseRoute]:
        return [Route("/settings/change", self._post, methods=["POST"])]

    async def _post(self, request: Request) -> Response:
        body = await json_body(request)
        if isinstance(body, Response):
            return body
        try:
            asked = _read(body.value)
        except _Unreadable as unreadable:
            return malformed(str(unreadable))
        at = self._clock()
        try:
            wrote = await anyio.to_thread.run_sync(self._record_ends, asked.setting, at)
            if wrote:
                return JSONResponse({"changed": True})
            current = await anyio.to_thread.run_sync(self._read_setting, asked.setting, at)
        except EndedWithoutDefault as error:
            return failed("Your setting could not be read", error)
        except LookupError:
            return malformed(f"there is no setting {asked.setting!r}")
        except Exception as error:
            return failed("Your setting could not be read", error)
        # A reading at its first default, marked ended: what he was shown no longer holds.
        if current.version != asked.version or current.ended:
            return JSONResponse({"changed": True})
        try:
            new = asked.build(current)
        except _Unreadable as unreadable:
            return malformed(str(unreadable))
        try:
            ended = await anyio.to_thread.run_sync(self._change, new)
        except Exception as error:
            return failed("Your setting could not be changed", error)
        answer = answer_to_end(ended, Setting)
        if answer is None:
            unknown = TypeError(f"the change ended with {type(ended).__name__}, none of its ends")
            return failed("Your setting could not be changed", unknown)
        return JSONResponse(answer)
