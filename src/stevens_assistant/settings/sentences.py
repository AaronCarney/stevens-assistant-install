"""Each setting in plain sentences, built by code from its fields with no model (Stevens project,
`docs/areas/settings/design/sentences.md`; dashboard R-104, R-226, R-227, R-231 to R-233).
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from functools import cache
from importlib.resources import files

from stevens_assistant.settings.names import HAPPENING_WORDS, kind_name, level_name
from stevens_assistant.settings.records import (
    Condition,
    ConditionKind,
    ConditionValue,
    Level,
    Part,
    Reach,
    Setting,
    Source,
    SourceKind,
    Start,
    StartKind,
    TimeWindow,
)

_REACH = {
    Reach.NEW_ONLY: "Applies to new items only.",
    Reach.EXISTING_TOO: "Applies to new items and to items already on your account.",
}
_LOOSENESS = {Level.DONE: 2, Level.ASKS: 1, Level.NOT_DONE: 0}
_BY_SENDER = (ConditionKind.SENDER_ADDRESS, ConditionKind.SENDER_DOMAIN)
_PEOPLE = (
    (ConditionKind.RECIPIENT, "recipients"),
    (ConditionKind.SENDER_ADDRESS, "senders"),
    (ConditionKind.SENDER_DOMAIN, "senders at"),
)


class Mark(StrEnum):
    DEFAULT = "default"
    """The value came from a default, first or from an update (R-226)."""
    HELD_STRICTER = "held stricter"
    """Actions a constraint holds to a stricter level than the setting gives (R-227)."""
    WAITING = "waiting for his confirmation"
    """Not in force until he confirms it on FR-72's prompt (R-231)."""


class Field(StrEnum):
    """The value of a setting or a part that a sentence states, which he changes by tapping it
    (dashboard R-225); the page picks the value's control from it. Each is the key by which the
    dashboard's edge changes that value (`edge_dashboard.setting_change`) and the page names its
    control (`settingscontrols.ts`); a test holds every field a sentence names to the edge's keys.
    A value neither changes yet, the action's words and a part's scope, has no field."""

    START = "start"
    DESTINATION = "destination"
    REACH = "reach"
    LEVEL = "level"
    ALERTS = "alert"


@dataclass(frozen=True)
class Sentence:
    text: str
    part_id: str | None
    """The part the sentence is about, or None for the setting itself."""
    marks: frozenset[Mark] = frozenset()
    field: Field | None = None
    """The value the sentence states, or None where it states none he may change: the kind of
    work, the people its parts name, which come from the parts' scopes, a level a constraint
    holds (deciding R-100), and the action's words and a part's scope, which neither the edge nor
    the page changes yet (settings design, Data)."""


@dataclass(frozen=True)
class Sentences:
    lines: tuple[Sentence, ...]
    approves_ahead: bool
    """The setting is of a gated kind and it or a part is done without asking, or will be once he
    confirms it; E7.5 lists such settings first (R-230)."""


@dataclass(frozen=True)
class _Constraint:
    """One entry of `constraints.toml`."""

    action: str
    level: Level
    spec: str
    rows: tuple[str, ...]
    warning: bool
    by_sender: bool
    row_words: dict[str, str]
    """The constraint in a row's own words, by the row's name, where the general words would say
    less than the row does."""


@cache
def _constraints() -> tuple[_Constraint, ...]:
    source = files("stevens_assistant.settings").joinpath("constraints.toml")
    return tuple(
        _Constraint(
            action=entry["action"],
            level=Level(entry["level"]),
            spec=entry["spec"],
            rows=tuple(entry["rows"]),
            warning=entry.get("warning", False),
            by_sender=entry.get("by_sender", False),
            row_words=dict(entry.get("row_words", {})),
        )
        for entry in tomllib.loads(source.read_text(encoding="utf-8"))["constraints"]
    )


def sentences(setting: Setting) -> Sentences:
    lines = _setting_lines(setting)
    for number, part in enumerate(setting.parts, start=1):
        lines += _part_lines(setting, part, number)
    lines += _held_lines(setting)
    warning = partly_in_effect(setting)
    if warning is not None:
        lines.append(Sentence(warning, None))
    levels = (setting.level, *(p.level for p in setting.parts))
    return Sentences(tuple(lines), approves_ahead=setting.gated and Level.DONE in levels)


ALL_WORK_IN_PARTS = frozenset({"tagging-a-person", "categorising-an-event-by-a-part"})
"""Rows whose every piece of work is a part: each kind of tag, or each category, is a part, and its
chain acts on the parts' levels alone (`settings.tags.find_tag_kinds`; `deciding`, where a covering
part's level holds). The setting's own level stops none of it."""


def partly_in_effect(setting: Setting) -> str | None:
    """The warning that a setting of `ALL_WORK_IN_PARTS` set to not done is only partly in effect,
    naming the parts in force that are not, or None where there are none (Aaron, 2026-12-26: "I just
    want there to be a warning that this is a partially implemented action"). On other rows the
    setting's level decides the items no part covers, so a part left on is an exception he made."""
    if setting.id not in ALL_WORK_IN_PARTS or setting.level is not Level.NOT_DONE:
        return None
    on = [
        number
        for number, part in enumerate(setting.parts, start=1)
        if part.level is not Level.NOT_DONE and not part.waiting
    ]
    if not on:
        return None
    if len(on) == 1:
        named, verb, whose = f"part {on[0]}", "is", "its"
    else:
        numbers = f"{', '.join(map(str, on[:-1]))} and {on[-1]}"
        named, verb, whose = f"parts {numbers}", "are", "their"
    return (
        f"Warning: this is only partly in effect. The setting is set to not done, but {named} {verb}"
        f" not, so {whose} work goes on. Ask for {named} to be set to not done too to stop it."
    )


def _setting_lines(setting: Setting) -> list[Sentence]:
    marks = _source_marks(setting.source)

    def line(text: str, field: Field | None) -> Sentence:
        return Sentence(text, None, marks, field)

    lines = [
        line(f"{kind_name(setting.id)}.", None),
        line(f"What it does: {setting.action}.", None),
    ]
    if setting.destination is not None:
        lines.append(line(f"Where it puts items: {setting.destination}.", Field.DESTINATION))
    people = _people(setting.parts)
    if people:
        lines.append(line(f"The people its parts name: {people}.", None))
    lines += [
        line(f"Starts {_start(setting.start)}.", Field.START),
        line(_REACH[setting.reach], Field.REACH),
        _level_line(f"Set to {level_name(setting.level)}.", setting.waiting, None, marks),
        line("Alerts are on." if setting.alert else "Alerts are off.", Field.ALERTS),
    ]
    return lines


def _part_lines(setting: Setting, part: Part, number: int) -> list[Sentence]:
    marks = _source_marks(part.source)

    def line(text: str, field: Field | None) -> Sentence:
        return Sentence(text, part.id, marks, field)

    name = f"Part {number}"
    if part.scope:
        scope = "; and ".join(_condition(c) for c in part.scope)
        lines = [line(f"{name} covers items where {scope}.", None)]
    else:
        lines = [line(f"{name} covers every item of this kind of work.", None)]
    lines.append(
        _level_line(f"{name} is set to {level_name(part.level)}.", part.waiting, part.id, marks)
    )
    if part.start is not None and part.start != setting.start:
        lines.append(line(f"{name} starts {_start(part.start)}.", Field.START))
    if part.action is not None and part.action != setting.action:
        lines.append(line(f"What part {number} does: {part.action}.", None))
    if part.destination is not None and part.destination != setting.destination:
        lines.append(
            line(f"Where part {number} puts items: {part.destination}.", Field.DESTINATION)
        )
    return lines


def _held_lines(setting: Setting) -> list[Sentence]:
    """One sentence for each constraint on the setting's row that a level it gives is looser than,
    in the row's own words where it has them; for a constraint by sender, one for each such part
    that is scoped by sender, saying which looser parts with no sender condition end its hold
    (R-227; deciding R-172: `deciding._capped` does the item under any part holding it that is
    not by sender)."""
    lines: list[Sentence] = []
    for held in _constraints():
        if setting.id not in held.rows:
            continue
        warning = ", with a warning" if held.warning else ""
        text = held.row_words.get(
            setting.id, f"{held.action} stays at {level_name(held.level)}{warning}."
        )
        looser = [
            (number, part)
            for number, part in enumerate(setting.parts, start=1)
            if _LOOSENESS[part.level] > _LOOSENESS[held.level]
        ]
        if held.by_sender:
            ending = [n for n, p in looser if not by_sender(p)]
            lines += [
                _held_line(f"in part {number}, {held_by_sender(text, ending)}", part.id, part.source)
                for number, part in looser
                if by_sender(part)
            ]
        elif looser or _LOOSENESS[setting.level] > _LOOSENESS[held.level]:
            lines.append(_held_line(text, None, setting.source))
    return lines


def by_sender(part: Part) -> bool:
    """Whether the part's scope has a condition by sender address or domain (deciding R-172)."""
    return any(c.kind in _BY_SENDER for c in part.scope)


def held_by_sender(text: str, ending: list[int]) -> str:
    """R-172's words for a part by sender, `text`, with the numbers of the parts done without
    asking that have no sender condition, under which an item they also cover is done whatever
    its sender (deciding R-172). FR-72's prompt words its line by the same function."""
    if not ending:
        return text
    if len(ending) == 1:
        which = f"part {ending[0]}, which names no sender, also covers"
    else:
        numbers = f"{', '.join(map(str, ending[:-1]))} or {ending[-1]}"
        which = f"parts {numbers}, which name no sender, also cover"
    return f"{text.removesuffix('.')}; that hold ends where {which} the item."


def _held_line(text: str, part_id: str | None, source: Source) -> Sentence:
    marks = _source_marks(source) | {Mark.HELD_STRICTER}
    return Sentence(f"{HELD_PREFIX}{text}", part_id, marks)


HELD_PREFIX = "Whatever it is set to, "
"""The words before each constraint's (R-227); FR-72's prompt opens its held lines with them too."""


def _level_line(
    text: str, waiting: bool, part_id: str | None, marks: frozenset[Mark]
) -> Sentence:
    if waiting:
        text = f"Waiting for your confirmation, not in force. {text}"
        marks = marks | {Mark.WAITING}
    return Sentence(text, part_id, marks, Field.LEVEL)


def _source_marks(source: Source) -> frozenset[Mark]:
    if source.kind in (SourceKind.FIRST_DEFAULT, SourceKind.UPDATE):
        return frozenset({Mark.DEFAULT})
    return frozenset()


def _people(parts: tuple[Part, ...]) -> str:
    groups: list[str] = []
    for kind, label in _PEOPLE:
        # A dict, to name each person once in the order the parts give them.
        values = dict.fromkeys(
            str(v) for p in parts for c in p.scope if c.kind is kind for v in c.values
        )
        if values:
            groups.append(f"{label} {', '.join(values)}")
    return "; ".join(groups)


def _start(start: Start) -> str:
    match start.kind:
        case StartKind.UNASKED:
            if start.happening is None:
                return "without your asking"
            happening = HAPPENING_WORDS.get(start.happening, start.happening)
            return f"without your asking, when {happening}"
        case StartKind.SCHEDULE:
            return f"on a schedule: {', '.join(start.times)}" if start.times else "on a schedule"
        case StartKind.REQUEST:
            return "when you ask"


def condition_text(condition: Condition) -> str:
    """One condition of a scope in plain words, as the sentences give it (FR-72's prompt uses it)."""
    return _condition(condition)


def _condition(condition: Condition) -> str:
    values = [_value(v) for v in condition.values]
    either = " or ".join(values)
    match condition.kind:
        case ConditionKind.SENDER_ADDRESS:
            return f"the sender is {either}"
        case ConditionKind.SENDER_DOMAIN:
            return f"the sender's domain is {either}"
        case ConditionKind.RECIPIENT:
            return f"a recipient is {either}"
        case ConditionKind.FOLDER:
            return f"the folder is {either}"
        case ConditionKind.SUBJECT_WORDS:
            quoted = " or ".join(f'"{v}"' for v in values)
            return f"the subject has all the words of {quoted}"
        case ConditionKind.ITEM_KIND:
            return f"the item is of the kind {either}"
        case ConditionKind.TAG:
            return f"the item is tagged {either}"
        case ConditionKind.TIME_WINDOW:
            return f"the time is {either}"
        case ConditionKind.COUNT:
            return f"the count is {' or '.join(f'at least {v}' for v in values)}"
        case ConditionKind.DAYS_IN_FOLDER:
            days = " or ".join(f"at least {v} days" for v in values)
            return f"it has been in its folder for {days}"


def _value(value: ConditionValue) -> str:
    if isinstance(value, TimeWindow):
        overnight = " the next day" if value.end < value.start else ""
        return f"from {value.start:%H:%M} to {value.end:%H:%M}{overnight}"
    return str(value)


def moment(at: datetime) -> str:
    """A time in words, as `store_setting_change` tells him one, such as "22 December 2026 at 11:01 UTC"."""
    zone = f" {at.tzname()}" if at.tzinfo else ""
    return f"{at.day} {at:%B %Y} at {at:%H:%M}{zone}"
