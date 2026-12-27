"""The one reader of his settings and named values (Stevens project,
`docs/areas/dashboard/design/dashboard-settings.md`, "Data"). Each is the store's, or its first
default where the store holds none: the core fills a new store with every first default
(`SettingsStore.fill_if_new`), so only a row an update adds is missing until settings' update step
stores it. `core` makes one `Current`
at start and hands it to every part that reads a value, the gate and the dashboard alike, so that
what the page shows is what the gate applies."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Protocol

from stevens_assistant.settings.first_defaults import load_named_values, load_settings
from stevens_assistant.settings.records import NamedValue, NamedValueType, Route, Setting
from stevens_assistant.settings.store import (
    WORD_NAMES,
    UnknownSetting,
    time_refusal,
    words_in_use,
)

_log = logging.getLogger(__name__)


class StoredValues(Protocol):
    """The store's reads that `Current` needs: `SettingsStore`, or a test's stand-in. Each raises
    `UnknownSetting` where nothing is stored under the ID."""

    def current(self, setting_id: str) -> Setting: ...

    def in_force(self, setting_id: str, at: datetime) -> Setting: ...

    def in_force_as_now(self, setting_id: str, queued_at: datetime) -> Setting: ...

    def stored(self, setting_id: str, version: int) -> tuple[Route, datetime]: ...

    def named(self, value_id: str) -> NamedValue: ...


class Current:
    """Reads the store at each call, so that a change he makes after the reader was made is read."""

    def __init__(self, store: StoredValues) -> None:
        self._store = store
        self._settings = {each.id: each for each in load_settings()}
        self._named = {each.id: each for each in load_named_values()}
        self._logged: set[tuple[str, NamedValueType]] = set()

    @classmethod
    def first_defaults(cls) -> Current:
        """A reader over a store that holds nothing, so that it gives every first default: for a
        part built with no reader given, as `edge_mcp.tools.Tools` falls back to first defaults."""
        return cls(_NothingStored())

    def settings(self) -> list[Setting]:
        """Every setting, in the order of the appendix "First defaults"."""
        return [self.setting(each) for each in self._settings]

    def named(self) -> list[NamedValue]:
        """Every named value, in the order of the appendix "First defaults"."""
        return [self.named_value(each) for each in self._named]

    def setting(self, setting_id: str) -> Setting:
        """Raises `LookupError` for an ID with no first default."""
        default = self._settings.get(setting_id)
        if default is None:
            raise UnknownSetting(f"no setting {setting_id}")
        try:
            return self._store.current(setting_id)
        except UnknownSetting:
            return default

    def current(self, setting_id: str) -> Setting:
        """`deciding.SettingsSource`: the setting as `setting` gives it."""
        return self.setting(setting_id)

    def in_force(self, setting_id: str, at: datetime) -> Setting:
        """`deciding.SettingsSource`: the version the store held at `at`, or the first default where
        the store held none then, as for a row an update adds before settings' update step stores it;
        a widening reaches only work queued after it (deciding R-177)."""
        default = self._settings.get(setting_id)
        if default is None:
            raise UnknownSetting(f"no setting {setting_id}")
        try:
            held = self._store.in_force(setting_id, at)
        except UnknownSetting:
            return default
        _, stored_at = self._store.stored(setting_id, held.version)
        return default if stored_at > at else held

    def in_force_as_now(self, setting_id: str, queued_at: datetime) -> Setting:
        """`deciding.SettingsSource`: the version the store held at `queued_at`, with the ends
        reached by now applied (deciding R-177, settings R-162), or the first default where the
        store held none then, as `in_force` gives it."""
        default = self._settings.get(setting_id)
        if default is None:
            raise UnknownSetting(f"no setting {setting_id}")
        try:
            return self._store.in_force_as_now(setting_id, queued_at)
        except UnknownSetting:
            return default

    def named_value(self, value_id: str) -> NamedValue:
        """Raises `LookupError` for an ID with no first default. A time `write_named` would refuse,
        or a word `words_in_use` leaves out, from a store damaged or written before it checked,
        reads as its first default, source and all, so that the page shows what the gate applies and
        does not credit him with a value he did not set. The three words read always differ
        (approvals R-147)."""
        if value_id in WORD_NAMES:
            held = {each: self._held(each) for each in WORD_NAMES}
            stored = {each: value.value for each, value in held.items() if value is not None}
            defaults = {each: self._named[each].value for each in WORD_NAMES}
            own = held[value_id]
            if own is not None and value_id in words_in_use(stored, defaults):
                return own
            return self._named[value_id]
        stored_value = self._stored(value_id)
        refused = time_refusal(value_id, stored_value.value)
        if refused is not None:
            # Logged once for each value, since the times are read on every call the gate judges
            # (meta's ruling of 2026-12-23 0345, ask 4, as `flood_limit` logs a bad value).
            seen = (value_id, stored_value.value)
            if seen not in self._logged:
                self._logged.add(seen)
                _log.warning(
                    "the named value %s holds %r: %s The first default is used",
                    value_id,
                    stored_value.value,
                    refused,
                )
            return self._named[value_id]
        return stored_value

    def _stored(self, value_id: str) -> NamedValue:
        """The store's value, or the first default where it holds none, unchecked."""
        return self._held(value_id) or self._named[value_id]

    def _held(self, value_id: str) -> NamedValue | None:
        """The store's value, unchecked, or None where it holds none."""
        if value_id not in self._named:
            raise UnknownSetting(f"no named value {value_id}")
        try:
            return self._store.named(value_id)
        except UnknownSetting:
            return None

    def setting_order(self) -> list[str]:
        return list(self._settings)

    def named_order(self) -> list[str]:
        return list(self._named)

    def approval_stays_good(self) -> timedelta:
        """The time an unused approval stays good (project R-126)."""
        return timedelta(seconds=self._number("approval-stays-good-seconds"))

    def changed_prompt_wait(self) -> timedelta:
        """The time in which a prompt that changed is not approved by the word (approvals R-138)."""
        return timedelta(seconds=self._number("changed-prompt-wait-seconds"))

    def check_wait(self) -> timedelta:
        """The wait time of a check (assistant R-200)."""
        return timedelta(seconds=self._number("check-wait-seconds"))

    def set_word(self) -> str:
        """The word that approves the open prompt (approvals R-146)."""
        return self._text("set-word")

    def refusing_word(self) -> str:
        """The word that refuses the open prompt (approvals R-146)."""
        return self._text("refusing-word")

    def stop_word(self) -> str:
        """The word that stops all work on more than one item (many-items R-98)."""
        return self._text("stop-word")

    def confirm_once_above_count(self) -> int:
        """The count of items above which a request on many items is confirmed once (many-items
        R-93)."""
        return self._number("confirm-once-above-count")

    def prompt_items_shown(self) -> int:
        """How many items a prompt shows before the whole list (many-items R-208; approvals
        R-157)."""
        return self._number("prompt-items-shown")

    def heads_up_on(self, name: str) -> bool:
        """Whether the prompt gives the heads-up `name` (project R-248). Raises `LookupError` where
        the appendix has no such heads-up."""
        key = f"heads-up-{name}"
        if key not in self._named:
            raise LookupError(f"the first defaults have no heads-up {name}")
        value = self._value(key)
        if not isinstance(value, bool):
            raise TypeError(f"{key} holds {value!r}, not true or false")
        return value

    def _value(self, value_id: str) -> NamedValueType:
        return self.named_value(value_id).value

    def _number(self, value_id: str) -> int:
        value = self._value(value_id)
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"{value_id} holds {value!r}, not a whole number")
        return value

    def _text(self, value_id: str) -> str:
        value = self._value(value_id)
        if not isinstance(value, str):
            raise TypeError(f"{value_id} holds {value!r}, not text")
        return value


class _NothingStored:
    """A store that holds no setting and no named value."""

    def current(self, setting_id: str) -> Setting:
        raise UnknownSetting(f"nothing stored for setting {setting_id}")

    def in_force(self, setting_id: str, at: datetime) -> Setting:
        raise UnknownSetting(f"nothing stored for setting {setting_id}")

    def in_force_as_now(self, setting_id: str, queued_at: datetime) -> Setting:
        raise UnknownSetting(f"nothing stored for setting {setting_id}")

    def stored(self, setting_id: str, version: int) -> tuple[Route, datetime]:
        raise UnknownSetting(f"nothing stored for setting {setting_id}")

    def named(self, value_id: str) -> NamedValue:
        raise UnknownSetting(f"nothing stored for named value {value_id}")
