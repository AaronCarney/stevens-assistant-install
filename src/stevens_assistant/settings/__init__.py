"""His settings (Stevens project, `docs/areas/settings/design/settings.md`): the records, the versioned
store, `propose` for every change, and the first defaults read from the installed package.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from typing import Any

from stevens_assistant.settings.current import Current as Current
from stevens_assistant.settings.changes import propose as propose
from stevens_assistant.settings.first_defaults import (
    load_named_values as load_named_values,
)
from stevens_assistant.settings.first_defaults import load_settings as load_settings
from stevens_assistant.settings.records import Level as Level
from stevens_assistant.settings.records import NamedValue as NamedValue
from stevens_assistant.settings.records import Part as Part
from stevens_assistant.settings.records import Route as Route
from stevens_assistant.settings.records import Setting as Setting
from stevens_assistant.settings.store import NamedValueRefused as NamedValueRefused
from stevens_assistant.settings.store import SettingsStore as SettingsStore
from stevens_assistant.settings.store import fold_words as fold_words
from stevens_assistant.settings.store import UnknownSetting as UnknownSetting


@dataclass(frozen=True)
class Row:
    """One kind of work of the appendix "First defaults"."""

    name: str
    gated: bool
    level: Level


def row(name: str) -> Row:
    """Raises `LookupError` where the appendix has no such row."""
    rows = _first_defaults()["rows"]
    if name not in rows:
        raise LookupError(f"the first defaults have no row {name}")
    return Row(name, gated=rows[name]["gated"], level=Level(rows[name]["level"]))


def confirm_once_above_count() -> int:
    """The count of items above which a request on many items is confirmed once (many-items R-93)."""
    return int(_first_defaults()["named-values"]["confirm-once-above-count"])


def prompt_items_shown() -> int:
    """How many items a prompt shows before the whole list (many-items R-208; approvals R-157)."""
    return int(_first_defaults()["named-values"]["prompt-items-shown"])


@cache
def _first_defaults() -> dict[str, Any]:
    return tomllib.loads(
        files(__name__).joinpath("first_defaults.toml").read_text(encoding="utf-8")
    )
