"""The update step: at the core's first start after an update of the product, defaults move to the
update's values and values from him stay (Stevens project, `docs/areas/settings/design/settings.md`,
Order of steps; settings R-165; confirmation R-151 to R-153).

The whole step is one transaction of the store (the settings design's Q-129).
"""

from __future__ import annotations

import json
from collections.abc import Collection
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from stevens_assistant.settings.changes import held_to_asks, needs_prompt, widenings
from stevens_assistant.settings.names import kind_name, level_name
from stevens_assistant.settings.records import (
    Level,
    NamedValue,
    Part,
    Route,
    Setting,
    Source,
    SourceKind,
)
from stevens_assistant.settings.store import (
    EndedWithoutDefault,
    SettingsStore,
    UnknownSetting,
    fields_digest,
    value_from_body,
    value_to_body,
)


@dataclass(frozen=True)
class Update:
    """An update's values from the appendix data: each setting it changes or adds, as the update
    sets it (source naming the update), and each named value it changes."""

    id: str
    settings: tuple[Setting, ...]
    named_values: tuple[NamedValue, ...] = ()


@dataclass(frozen=True)
class Member:
    """A setting's own level (`part_id` None) or one of its parts, waiting for FR-72's prompt; or,
    in a prompt that carries `named`, the named value of that ID."""

    setting_id: str
    part_id: str | None


@dataclass(frozen=True)
class UpdatePrompt:
    """One FR-72 prompt the update brings, shown the first time a member would act: the members
    whose action, place and people are unchanged together (`differences` empty), or one changed
    member alone with how it differs (R-153)."""

    update_id: str
    members: tuple[Member, ...]
    differences: tuple[str, ...]
    shown: tuple[str, ...] = ()
    """For each member in turn, the value the prompt shows, as `_shown` writes it. His answer
    reaches a member only while it still stands so; a member a later update changed again waits
    for that update's prompt (R-150, R-152). Empty: answered whatever the member now holds."""
    named: NamedValue | None = None
    """A named value that limits gated work done without asking, which the update raises: stored
    only on his confirmation, since a named value carries no waiting mark (R-151, R-154)."""
    removes: bool = False
    """The one member is a part held stricter than "done" that the update leaves out, kept until
    he confirms its removal, since removing it lets work be done without asking (R-151, R-155)."""


@dataclass(frozen=True)
class UpdateAsk:
    """An `UpdatePrompt` as the gate keeps it until he answers: with each member's setting as the
    update left it, so that the prompt is built from fields alone, after a restart too (R-148,
    R-151)."""

    prompt: UpdatePrompt
    settings: tuple[Setting, ...]
    """Each setting a member belongs to, once, in the order of the members."""
    named: NamedValue | None = None
    """For a raised named value's prompt, the value as it stands until he confirms the raise; None
    where none is stored."""


def update_ask(store: SettingsStore, prompt: UpdatePrompt) -> UpdateAsk:
    """The prompt with its members' settings as they now stand, read just after the update step."""
    if prompt.named is not None:
        try:
            standing: NamedValue | None = store.named(prompt.named.id)
        except UnknownSetting:
            standing = None
        return UpdateAsk(prompt, (), standing)
    ids = dict.fromkeys(m.setting_id for m in prompt.members)
    return UpdateAsk(prompt, tuple(store.current(i) for i in ids))


def ask_to_text(ask: UpdateAsk) -> str:
    """An `UpdateAsk` as text, which the gate keeps until he answers."""
    prompt = ask.prompt
    return json.dumps(
        {
            "update": prompt.update_id,
            "members": [[m.setting_id, m.part_id] for m in prompt.members],
            "differences": list(prompt.differences),
            "shown": list(prompt.shown),
            "named": None if prompt.named is None else value_to_body(prompt.named),
            "removes": prompt.removes,
            "settings": [value_to_body(s) for s in ask.settings],
            "standing": None if ask.named is None else value_to_body(ask.named),
        },
        sort_keys=True,
    )


def ask_from_text(text: str) -> UpdateAsk:
    """The inverse of `ask_to_text`."""
    body: dict[str, Any] = json.loads(text)
    prompt = UpdatePrompt(
        update_id=str(body["update"]),
        members=tuple(Member(str(s), None if p is None else str(p)) for s, p in body["members"]),
        differences=tuple(map(str, body["differences"])),
        shown=tuple(map(str, body["shown"])),
        named=None if body["named"] is None else _named_value(body["named"]),
        removes=bool(body["removes"]),
    )
    settings: list[Setting] = []
    for setting_body in body["settings"]:
        setting = value_from_body(setting_body)
        assert isinstance(setting, Setting)
        settings.append(setting)
    standing = None if body["standing"] is None else _named_value(body["standing"])
    return UpdateAsk(prompt, tuple(settings), standing)


def _named_value(body: dict[str, Any]) -> NamedValue:
    value = value_from_body(body)
    assert isinstance(value, NamedValue)
    return value


def apply_update(
    store: SettingsStore, update: Update, at: datetime
) -> tuple[UpdatePrompt, ...]:
    """Moves each default to the update's value and leaves each value from him (R-165). A value
    that would approve gated work ahead of time, or changes what a gated kind does to an item, where
    it puts it or whom it reaches, or makes a kind gated, is stored marked `waiting` (R-151, R-152),
    and the prompts that will confirm the waiting members are returned (R-153): the members whose
    action and place are unchanged in one prompt, first, and each changed member in a prompt of its
    own. A member still waiting from before is marked and asked again, so that running the step a
    second time loses no mark.

    Where the setting or a part of it is his, or it names a part he removed, his value stays, and
    the update's default is kept in the store as the step would have left the setting, with its waiting marks, had no value of his
    been given, where it differs from the default the setting returns to now: so that his end
    returns to it and his part's lapse gives the update's part, or none where the update removed
    it (`SettingsStore.keep_update_default`; R-162, R-165; Q-187, Q-189). It brings no prompt now: the return or lapse that brings it back is put
    to him then, where it needs his prompt."""
    together: list[tuple[Member, str]] = []
    alone: list[UpdatePrompt] = []
    with store.together():
        for new in update.settings:
            current = _current(store, new.id)
            merged, unchanged, own = _merged(update.id, current, new)
            store.write(merged, Route.UPDATE, at)
            if current is not None and _holds_his(current):
                base = _default_without_his(store, current)
                store.keep_update_default(_merged(update.id, base, new)[0], at)
            together += unchanged
            alone += own
        for value in update.named_values:
            alone += _named(store, update.id, value, at)
    group = (
        [UpdatePrompt(update.id, tuple(m for m, _ in together), (), tuple(s for _, s in together))]
        if together
        else []
    )
    return (*group, *alone)


def _named(
    store: SettingsStore, update_id: str, value: NamedValue, at: datetime
) -> list[UpdatePrompt]:
    try:
        current: NamedValue | None = store.named(value.id)
    except UnknownSetting:
        current = None
    if current is not None and current.source.kind is SourceKind.HIM:
        return []
    if needs_prompt(current, value):
        shown = repr(None if current is None else current.value)
        member = Member(value.id, None)
        return [UpdatePrompt(update_id, (member,), widenings(current, value), (shown,), named=value)]
    store.write_named(value, Route.UPDATE, at)
    return []


def answer_update_prompt(
    store: SettingsStore, prompt: UpdatePrompt, *, approved: bool, at: datetime
) -> frozenset[Member]:
    """His answer. On confirmation each member's waiting mark is cleared, a raised named value is
    stored and a part the update leaves out is removed. On refusal each member asks him from then
    on, as a value of his that a later update keeps (R-153, R-165): a setting's own level no looser
    than "asks", and no looser than it was before the update (R-151). Only the level changes, so
    what he changed while the prompt waited stays. A member no longer as the prompt showed it is
    left for the later prompt that shows it as it stands.

    Returns the members his answer reached: those still as the prompt showed them."""
    route = Route.GATE_CONFIRMATION if approved else Route.GATE_REFUSAL
    his = Source(SourceKind.HIM, at=at)
    reached: set[Member] = set()
    with store.together():
        if prompt.named is not None:
            if _answer_named(store, prompt, prompt.named, approved, at):
                reached.update(prompt.members)
            return frozenset(reached)
        shown = dict(zip(prompt.members, prompt.shown, strict=False))
        for setting_id in dict.fromkeys(m.setting_id for m in prompt.members):
            current = store.current(setting_id)
            named = {
                m.part_id
                for m in prompt.members
                if m.setting_id == setting_id
                and (m not in shown or _shown(current, m.part_id) == shown[m])
            }
            if not named:
                continue
            reached.update(
                m for m in prompt.members if m.setting_id == setting_id and m.part_id in named
            )
            if prompt.removes:
                # Confirmed, the part goes; refused, it stays as his, which a later update keeps.
                parts = (
                    tuple(p for p in current.parts if p.id not in named)
                    if approved
                    else tuple(replace(p, source=his) if p.id in named else p for p in current.parts)
                )
                store.write(replace(current, parts=parts), route, at)
                continue
            parts = tuple(
                _answered_part(p, approved, his) if p.id in named else p for p in current.parts
            )
            answered = replace(current, parts=parts)
            if None in named:
                answered = (
                    replace(answered, waiting=False)
                    if approved
                    else replace(
                        answered,
                        waiting=False,
                        level=_refused_level(store, current),
                        source=his,
                    )
                )
            store.write(answered, route, at)
    return frozenset(reached)


def _answer_named(
    store: SettingsStore, prompt: UpdatePrompt, value: NamedValue, approved: bool, at: datetime
) -> bool:
    """Whether his answer reached the value: it stands as the prompt showed it."""
    try:
        stands = repr(store.named(value.id).value)
    except UnknownSetting:
        stands = repr(None)
    if prompt.shown and prompt.shown[0] != stands:
        return False
    if approved:
        store.write_named(value, Route.GATE_CONFIRMATION, at)
    return True


def _holds_his(setting: Setting) -> bool:
    """Whether the setting, or a part of it, is his, or it names a part he removed: a value an
    update leaves (R-165)."""
    return (
        setting.source.kind is SourceKind.HIM
        or bool(setting.removed)
        or any(p.source.kind is SourceKind.HIM for p in setting.parts)
    )


def _default_without_his(store: SettingsStore, setting: Setting) -> Setting | None:
    """The setting as it would stand had no value of his been given, with every kept default
    counted (`SettingsStore.default_without_his`), or None where it has no default."""
    try:
        return store.default_without_his(setting)
    except EndedWithoutDefault:
        return None


def _current(store: SettingsStore, setting_id: str) -> Setting | None:
    try:
        return store.current(setting_id)
    except UnknownSetting:
        return None


def _shown(setting: Setting, part_id: str | None) -> str:
    """A member as a prompt shows it, its waiting mark aside: what it does, where, to whom, when
    and at what level. Empty for a part the setting no longer holds."""
    if part_id is None:
        return repr(
            (setting.level, setting.gated, setting.start, setting.action,
             setting.destination, setting.reach, setting.end)
        )
    part = next((p for p in setting.parts if p.id == part_id), None)
    if part is None:
        return ""
    return repr(
        (part.level, part.scope, part.start or setting.start, part.action or setting.action,
         part.destination or setting.destination, part.end or setting.end)
    )


def _merged(
    update_id: str, current: Setting | None, new: Setting
) -> tuple[Setting, list[tuple[Member, str]], list[UpdatePrompt]]:
    """The setting as the update leaves it, with its waiting marks, and the members that wait:
    those whose action and place are unchanged, each with how it is shown, and a prompt of its own
    for each changed member and each stricter part the update would remove. A setting of his keeps
    its own fields but `gated`, each part of his stays in place of the update's part of the
    same ID, and the update's part of an ID he removed (`current.removed`) is left out, the merged
    setting keeping `current.removed` whether its base is his setting or the update's (R-165);
    what they keep out is kept by `apply_update`, not here."""
    if current is None:
        base, his_parts, removed = new, (), ()
    else:
        # `gated` is the product's, never his (R-152, R-165).
        base = replace(current, gated=new.gated) if current.source.kind is SourceKind.HIM else new
        his_parts = tuple(p for p in current.parts if p.source.kind is SourceKind.HIM)
        removed = current.removed
    left_out = {p.id for p in his_parts} | set(removed)
    parts = (*his_parts, *(p for p in new.parts if p.id not in left_out))
    merged = replace(base, parts=parts, removed=removed)
    alone: list[UpdatePrompt] = []
    if current is not None:
        # A stricter default the update leaves out stays until he confirms its removal, where
        # removing it would let work be done without asking (R-151, R-155).
        kept = {p.id for p in merged.parts}
        for dropped in current.parts:
            if dropped.id in kept or dropped.level is Level.DONE:
                continue
            with_it = replace(merged, parts=(*merged.parts, dropped))
            if needs_prompt(with_it, merged):
                merged = with_it
                member = Member(merged.id, dropped.id)
                # No number: the prompt's "Removed" field counts it as shown, where this would go
                # stale once an earlier part leaves the setting.
                why = (f"Removed: a part that held its items to {level_name(dropped.level)}",)
                alone.append(
                    UpdatePrompt(update_id, (member,), why, (_shown(merged, dropped.id),), removes=True)
                )
    unchanged: list[tuple[Member, str]] = []
    if not merged.gated:
        return merged, unchanged, alone
    kind_changed = current is not None and _kind_changed(current, merged)
    # Work `deciding` holds wholly to asks never acts, so no call opens FR-72's prompt for it: a
    # mark or a prompt there could never be answered (N1; run 3 of the rehearsal).
    if (
        merged.level is Level.DONE
        and not held_to_asks(merged.id, ())
        and (current is None or current.level is not Level.DONE or current.waiting or kind_changed)
    ):
        merged = replace(merged, waiting=True)
        member = Member(merged.id, None)
        alone.insert(
            0,
            UpdatePrompt(
                update_id, (member,), _setting_differences(current, merged), (_shown(merged, None),)
            ),
        )
    marked: list[Part] = []
    changed: list[tuple[Member, tuple[str, ...]]] = []
    for part in merged.parts:
        before = (
            None
            if current is None
            else next((p for p in current.parts if p.id == part.id), None)
        )
        # A part still waiting has not been confirmed, so it is as new as one not done before.
        unconfirmed = before is None or before.level is not Level.DONE or before.waiting
        why = () if current is None else _part_differences(current, merged, part)
        if (
            part.level is not Level.DONE
            or held_to_asks(merged.id, part.scope)
            or not (kind_changed or unconfirmed or why)
        ):
            marked.append(part)
            continue
        marked.append(replace(part, waiting=True))
        member = Member(merged.id, part.id)
        if why:
            changed.append((member, why))
        else:
            unchanged.append((member, ""))
    merged = replace(merged, parts=tuple(marked))
    unchanged = [(m, _shown(merged, m.part_id)) for m, _ in unchanged]
    alone += [
        UpdatePrompt(update_id, (m,), why, (_shown(merged, m.part_id),)) for m, why in changed
    ]
    return merged, unchanged, alone


def _kind_changed(current: Setting, merged: Setting) -> bool:
    """What the kind does, where it puts an item, or that it is gated, changed (R-152)."""
    return (
        not current.gated
        or current.action != merged.action
        or current.destination != merged.destination
    )


def _setting_differences(current: Setting | None, merged: Setting) -> tuple[str, ...]:
    if current is None:
        return (f"New: {kind_name(merged.id)}, {level_name(Level.DONE)}",)
    lines: list[str] = []
    if current.level is not merged.level:
        lines.append(
            f"Level: {level_name(current.level)} before, {level_name(merged.level)} now"
        )
    if not current.gated:
        lines.append(
            "Gated: not before, now asks his approval unless a setting approves it"
        )
    if current.action != merged.action:
        lines.append(f"What it does: {current.action} before, {merged.action} now")
    if current.destination != merged.destination:
        lines.append(
            f"Where items go: {current.destination} before, {merged.destination} now"
        )
    return tuple(lines)


def _part_differences(current: Setting, merged: Setting, part: Part) -> tuple[str, ...]:
    """How the part's action, place and people, its own or else the setting's, differ after the
    update (R-152, R-153)."""
    before = next((p for p in current.parts if p.id == part.id), part)
    old_action, new_action = (
        before.action or current.action,
        part.action or merged.action,
    )
    old_place = before.destination or current.destination
    new_place = part.destination or merged.destination
    lines: list[str] = []
    if old_action != new_action:
        lines.append(f"What it does: {old_action} before, {new_action} now")
    if old_place != new_place:
        lines.append(f"Where items go: {old_place} before, {new_place} now")
    if before.scope != part.scope:
        lines.append("Whom and what it covers: changed by the update")
    return tuple(lines)


def _answered_part(part: Part, approved: bool, his: Source) -> Part:
    if approved:
        return replace(part, waiting=False)
    return replace(part, level=Level.ASKS, waiting=False, source=his)


def _refused_level(store: SettingsStore, current: Setting) -> Level:
    """The level a refused setting takes: as it was before the update marked it, but no looser
    than "asks" (R-151, R-153)."""
    for version in range(current.version - 1, 0, -1):
        earlier = store.at_version(current.id, version)
        if not earlier.waiting:
            return Level.NOT_DONE if earlier.level is Level.NOT_DONE else Level.ASKS
    return Level.ASKS



def update_from_package(
    store: SettingsStore,
    update_id: str,
    settings: list[Setting],
    named_values: list[NamedValue],
    *,
    removals_asked: Collection[Member] = frozenset(),
) -> Update:
    """The update `update_id`'s values: each packaged default (`settings`, `named_values`, the
    updated product's appendix data) that differs from the stored value, or that the store lacks,
    with the update as its source (settings decisions 2026-12-22-2). A new store holds every first
    default, so a value it lacks is one the update adds.

    A setting from him goes in where what is the product's and not his differs: its `gated` mark,
    which `apply_update` takes (R-152, R-165), or the default his setting returns to, where the
    default `apply_update` would keep differs from it (`_keeps_new_default`; Q-187). A setting not
    his that holds a part of his, or names a part he removed, goes in where the package, as
    packaged, differs from the default it returns to, his parts replaced (`SettingsStore.default`;
    `_differs_from_default`), so that a stricter part the package drops brings its removal prompt.
    A setting not his is compared as packaged (`_as_packaged`): its parts without their version,
    source or waiting mark.

    A waiting mark alone is no difference, since the earlier update's prompt still stands for it.
    Nor is a stricter part the package leaves out whose removal prompt the gate still keeps
    (`removals_asked`, each such prompt's member), since that prompt still stands for it; one no
    kept prompt asks about is a difference, so that its removal is put to him, as after his end
    returns to a kept update default holding it (Q-187, Q-194). Run again once `apply_update` has
    stored the result and the gate kept its prompts, for the same update or a later one carrying
    the same package, it gives nothing, whatever versions were stored between, and so nothing is
    written or asked again (Q-194)."""
    source = Source(SourceKind.UPDATE, update=update_id)
    stored = {each.id: each for each in store.all_stored()}
    changed: list[Setting] = []
    for default in settings:
        held = stored.get(default.id)
        if held is None:
            differs = True
        elif held.source.kind is SourceKind.HIM:
            differs = held.gated != default.gated or _keeps_new_default(
                store, update_id, held, default
            )
        elif _holds_his(held):
            differs = _differs_from_default(store, held, default, removals_asked)
        else:
            differs = _as_packaged(_unasked(held, default, removals_asked)) != _as_packaged(default)
        if differs:
            changed.append(replace(default, source=source))
    named: list[NamedValue] = []
    for value in named_values:
        try:
            current: NamedValue | None = store.named(value.id)
        except UnknownSetting:
            current = None
        if current is None or (
            current.source.kind is not SourceKind.HIM and current.value != value.value
        ):
            named.append(replace(value, source=source))
    return Update(id=update_id, settings=tuple(changed), named_values=tuple(named))


def _keeps_new_default(
    store: SettingsStore, update_id: str, held: Setting, packaged: Setting
) -> bool:
    """Whether the packaged default, merged as the step merges it into the default `held`
    returns to now (`SettingsStore.default_without_his`, which holds no part of his), differs from
    that default in its fields, waiting marks among them: so that a mark the step gives again or a
    stricter part it keeps for a removal prompt is no difference, and a default it has kept once
    is not kept again. `held` is his setting."""
    returns_to = _default_without_his(store, held)
    if returns_to is None:
        return True
    source = Source(SourceKind.UPDATE, update=update_id)
    kept = _merged(update_id, returns_to, replace(packaged, source=source))[0]
    return fields_digest(kept) != fields_digest(returns_to)


def _differs_from_default(
    store: SettingsStore, held: Setting, packaged: Setting, asked: Collection[Member]
) -> bool:
    """Whether the packaged default, as packaged and not merged, differs from the default `held`,
    a setting not his that holds a part of his, returns to now (`SettingsStore.default_without_his`,
    which holds no part of his): in its own fields, or in its parts, each compared without its
    version, source or waiting mark. So a stricter part the package drops is a difference, and
    `apply_update` gives its removal prompt, as for a setting with no part of his (R-151, R-155),
    unless a kept prompt already asks for it (`_unasked`)."""
    returns_to = _default_without_his(store, held)
    if returns_to is None:
        return True
    return _as_packaged(_unasked(returns_to, packaged, asked)) != _as_packaged(packaged)


def _unasked(setting: Setting, packaged: Setting, asked: Collection[Member]) -> Setting:
    """The setting without each part the package leaves out whose removal a kept prompt asks him
    about (Q-194)."""
    packaged_ids = {p.id for p in packaged.parts}
    return replace(
        setting,
        parts=tuple(
            p
            for p in setting.parts
            if p.id in packaged_ids or Member(setting.id, p.id) not in asked
        ),
    )


def _as_packaged(setting: Setting) -> tuple[object, ...]:
    """What a setting does as a package compares it: its own fields, and its parts by ID, each
    without its version, source or waiting mark."""
    label = Source(SourceKind.FIRST_DEFAULT)
    parts = sorted(
        (replace(p, version=0, source=label, waiting=False) for p in setting.parts),
        key=lambda p: p.id,
    )
    return (
        setting.gated, setting.start, setting.action, setting.destination, setting.reach,
        setting.level, setting.alert, setting.end, tuple(parts),
    )
