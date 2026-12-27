"""His stated preferences as the `"preferences"` list of the `GET /settings` answer (Stevens
project, `docs/areas/dashboard/design/dashboard-settings.md`, "Data"; dashboard R-229, assistant
FR-82).

It gives `[{"text", "stated"}, ...]`, apart from the settings. Each text is given unchanged: the
page puts it in as text, never as markup (dashboard R-223, R-224).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum


class Stated(StrEnum):
    """Where he stated a preference."""

    CHAT = "chat"
    DASHBOARD = "dashboard"


@dataclass(frozen=True)
class StatedPreference:
    text: str
    """The preference in words code built from its fields; E8.2 decides how."""
    stated: Stated


type ListPreferences = Callable[[], Sequence[StatedPreference]]
"""Each preference he has stated. E8.2's `preferences` supplies it; until then `core` passes
none."""


def preferences_answer(
    list_preferences: ListPreferences | None,
) -> Callable[[], list[dict[str, object]]]:
    """Returns the function the settings route calls for its `"preferences"` list, in the reader's
    order. With no reader the list is empty. A reader that raises lets the error through, so that
    the route answers 503."""

    def answer() -> list[dict[str, object]]:
        if list_preferences is None:
            return []
        return [{"text": each.text, "stated": each.stated.value} for each in list_preferences()]

    return answer
