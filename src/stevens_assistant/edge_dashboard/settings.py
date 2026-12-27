"""The settings view's read, `GET /settings` (Stevens project,
`docs/areas/dashboard/design/dashboard-settings.md`, "Order on the page" and "Data"; dashboard
R-104, R-225, R-226, R-228, R-230, R-231, R-233).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

import anyio
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route

from stevens_assistant.edge_dashboard.items import failed
from stevens_assistant.settings.named_words import name_of, shown_of
from stevens_assistant.settings.records import NamedValue, Setting, SourceKind
from stevens_assistant.settings.sentences import Mark, Sentence, Sentences
from stevens_assistant.settings.store import UNTIL_CONFIRMED_LATER


def _line(line: Sentence) -> dict[str, object]:
    return {
        "text": line.text,
        "part": line.part_id,
        "field": None if line.field is None else str(line.field),
        "marks": sorted(mark.value for mark in line.marks),
    }


_CONFIRMED_BY_HIM = frozenset({"set-word-approves-delete-warning"})
"""The named values that take effect only once he confirms them (approvals R-142)."""


def _named(value: NamedValue) -> dict[str, object]:
    """A named value as the page shows it. One of `_CONFIRMED_BY_HIM` waits for his confirmation
    until he has set it himself, by confirming it or by having it off (R-231). One of
    `UNTIL_CONFIRMED_LATER` waits whatever is stored, and is not `changeable`: this version gives
    him no way to confirm it, and the store refuses a change of his to it (approvals R-142; meta's
    review of 1d99ee6b, ruling 4). `name` and `shown` are its name and value in his words
    (`named_words`), for the page to show; `value` is for its control."""
    later = value.id in UNTIL_CONFIRMED_LATER
    waiting = later or (value.id in _CONFIRMED_BY_HIM and value.source.kind is not SourceKind.HIM)
    return {
        "id": value.id,
        "version": value.version,
        "value": value.value,
        "name": name_of(value.id),
        "shown": shown_of(value.id, value.value),
        "marks": [Mark.WAITING.value] if waiting else [],
        "changeable": not later,
    }


def _place_in(order: Sequence[str]) -> Callable[[str], tuple[int, str]]:
    """Sorts IDs as `order` has them, and any not in it after those, by ID."""
    places = {each: at for at, each in enumerate(order)}
    return lambda each: (places.get(each, len(order)), each)


def _no_preferences() -> list[dict[str, object]]:
    return []


class SettingsView:
    """`routes()` gives `GET /settings`, read at each request. `sentences` is
    `settings.sentences.sentences`; `setting_order` and `named_order` are the IDs in the order of
    the appendix "First defaults". `named_changes` names the named values whose tap the edge serves
    whatever `changes_served` says: light or dark in 0.1.0 (dashboard CH-12).
    `changes_served` says whether the edge serves the taps' routes,
    `/settings/change` and `/settings/named`; the page shows no control to tap unless it does
    (release 0.1.7, `docs/todo.md`, "Later")."""

    def __init__(
        self,
        *,
        read_settings: Callable[[], Sequence[Setting]],
        read_named: Callable[[], Sequence[NamedValue]],
        sentences: Callable[[Setting], Sentences],
        setting_order: Sequence[str],
        named_order: Sequence[str],
        preferences: Callable[[], list[dict[str, object]]] = _no_preferences,
        changes_served: bool = False,
        named_changes: Sequence[str] = (),
    ) -> None:
        self._read_settings = read_settings
        self._read_named = read_named
        self._sentences = sentences
        self._setting_order = tuple(setting_order)
        self._named_order = tuple(named_order)
        self._preferences = preferences
        self._changes_served = changes_served
        self._named_changes = list(named_changes)

    def routes(self) -> list[BaseRoute]:
        return [Route("/settings", self._settings)]

    async def _settings(self, _: Request) -> Response:
        try:
            answer = await anyio.to_thread.run_sync(self._answer)
        except Exception as error:
            return failed("Your settings could not be read", error)
        return JSONResponse(answer)

    def _answer(self) -> dict[str, object]:
        built = [(each, self._sentences(each)) for each in self._read_settings()]
        setting_place = _place_in(self._setting_order)
        built.sort(key=lambda pair: (not pair[1].approves_ahead, setting_place(pair[0].id)))
        named_place = _place_in(self._named_order)
        named = sorted(self._read_named(), key=lambda value: named_place(value.id))
        return {
            "settings": [
                {
                    "id": each.id,
                    "version": each.version,
                    "approves_ahead": said.approves_ahead,
                    "lines": [_line(line) for line in said.lines],
                }
                for each, said in built
            ],
            "named": [_named(value) for value in named],
            "preferences": self._preferences(),
            "changes": self._changes_served,
            "named_changes": self._named_changes,
        }
