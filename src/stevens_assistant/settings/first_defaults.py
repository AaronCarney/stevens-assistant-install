"""The appendix "First defaults" as typed records (settings R-103, R-164, R-166)."""

from __future__ import annotations

import tomllib
from importlib.resources import files
from typing import Any, cast

from stevens_assistant.settings.records import (
    Level,
    NamedValue,
    Reach,
    Setting,
    Source,
    SourceKind,
    Start,
    StartKind,
)


def load_settings() -> list[Setting]:
    """One setting for each kind-of-work row of the appendix."""
    return [
        Setting(
            id=name,
            version=1,
            source=Source(SourceKind.FIRST_DEFAULT),
            gated=row["gated"],
            start=Start(
                StartKind(row["start"]),
                row.get("happening"),
                tuple(row.get("times", ())),
            ),
            action=row["action"],
            destination=row.get("destination"),
            reach=Reach(row["reach"]),
            level=Level(row["level"]),
            alert=row["alert"],
        )
        for name, row in _document()["rows"].items()
    ]


def load_named_values() -> list[NamedValue]:
    """One named value for each key of the appendix's named values."""
    return [
        NamedValue(
            id=name,
            version=1,
            source=Source(SourceKind.FIRST_DEFAULT),
            value=tuple(cast("list[str]", value)) if isinstance(value, list) else value,
        )
        for name, value in _document()["named-values"].items()
    ]


def _document() -> dict[str, Any]:
    source = files("stevens_assistant.settings").joinpath("first_defaults.toml")
    return tomllib.loads(source.read_text(encoding="utf-8"))
