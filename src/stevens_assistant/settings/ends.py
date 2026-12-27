"""Which stored settings have reached an end, and the changes that apply each (Stevens project,
`docs/design/chains/setting-changes.md`, `end_reached`; settings R-162). Named values have no end.

A part with no end of its own takes the setting's end (`Part`, R-99), so it ends with the setting.
"""

from __future__ import annotations

from datetime import datetime

from stevens_assistant.settings.changes import needs_prompt
from stevens_assistant.settings.records import Setting
from stevens_assistant.settings.store import SettingsStore, lapse, parts_lapsed

__all__ = ["ends_reached", "setting_ends_reached"]


def ends_reached(store: SettingsStore, now: datetime) -> tuple[Setting, ...]:
    """The changes for each stored setting with an end at or before `now`, to be stored in order.

    First the setting with each ended part lapsed whose lapse needs no prompt
    (`settings.store.parts_lapsed`, as every read applies it). Then, where the setting's own end is
    reached, its default with no end, keeping his parts whose own end is still ahead; else the
    setting with the held parts lapsed too, as `settings.store.lapse` lapses them. Where the setting's own end is reached and its return needs
    no prompt, the return alone is the change. The last change is the one that can wait on FR-72's
    prompt (confirmation R-151), so a part that ended and does work without asking is removed at
    once and does not wait on his answer about another. Every version is read in one transaction,
    so that a version stored meanwhile is not read beside older ones."""
    changes: list[Setting] = []
    with store.together():
        for setting in store.all_stored():  # As written: a read applies the ends it looks for.
            changes += _ends_of(store, setting, now)
    return tuple(changes)


def setting_ends_reached(store: SettingsStore, setting_id: str, now: datetime) -> tuple[Setting, ...]:
    """`ends_reached` for the one setting `setting_id`: the changes the timer would make for it at
    `now`, from the same site, so that a held return put to him again agrees with the timer's
    (`chains.store_setting_change.setting_answered`)."""
    with store.together():
        for setting in store.all_stored():
            if setting.id == setting_id:
                return _ends_of(store, setting, now)
    return ()


def _ends_of(store: SettingsStore, setting: Setting, now: datetime) -> tuple[Setting, ...]:
    """The changes for `setting`, its latest version as stored, as `ends_reached` gives them."""
    restore = store.restorer(setting, now)
    narrowed, held = parts_lapsed(setting, now, needs_prompt, restore)
    if setting.end is not None and setting.end <= now:
        returned = store.returned(setting, now)
        if narrowed != setting and needs_prompt(narrowed, returned):
            return (narrowed, returned)
        return (returned,)
    changes: list[Setting] = []
    if narrowed != setting:
        changes.append(narrowed)
    if held:
        changes.append(lapse(narrowed, set(held), restore))
    return tuple(changes)
