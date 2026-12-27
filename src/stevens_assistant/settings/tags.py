"""Finds the kinds of tag he has asked for, from the `tagging-a-person` setting (Stevens project,
`docs/design/chains/tag-people.md`, step 1; settings R-163, R-180)."""

from __future__ import annotations

from stevens_assistant.records.tags import Level as TagLevel
from stevens_assistant.records.tags import TagKind
from stevens_assistant.settings.records import ConditionKind, Level, Part, Setting

_DETAILS = {
    ConditionKind.SENDER_ADDRESS: "address",
    ConditionKind.SENDER_DOMAIN: "domain",
    ConditionKind.TAG: "tag",
}
"""The condition kinds that `records.tags.judge_person_tag` can test on a person, each with the
detail it tests. Any other kind, such as a folder or words in a subject, is a fact of an item, not
of a person."""


def find_tag_kinds(setting: Setting) -> tuple[tuple[TagKind, TagLevel], ...]:
    """Each kind of tag the setting asks for, in its parts' order, with the part's level.

    A part is a kind where its `action` names the tag and every condition of its scope tests a
    person's detail, each detail once; any other part is no kind, since no code could test it on a
    person (R-163). The level is the part's own, as `deciding` gives a covering part's level
    precedence over its setting's; a part waiting for FR-72's prompt, or a reading of an ended
    setting, counts as not done."""
    found: list[tuple[TagKind, TagLevel]] = []
    for part in setting.parts:
        details = _details(part)
        if part.action is None or details is None:
            continue
        kind = TagKind(
            name=part.action, setting=setting.id, version=setting.version, details=details
        )
        level: TagLevel = (
            "not done" if part.waiting or setting.ended else _LEVELS[part.level]
        )
        found.append((kind, level))
    return tuple(found)


def is_tag_kind(part: Part) -> bool:
    """Whether every condition of the part's scope tests a person's detail, each detail once, so
    that `find_tag_kinds` can make a kind of it where it names its tag."""
    return _details(part) is not None


_LEVELS: dict[Level, TagLevel] = {
    Level.DONE: "done",
    Level.ASKS: "asks",
    Level.NOT_DONE: "not done",
}


def _details(part: Part) -> dict[str, tuple[str, ...]] | None:
    """The person details the part's scope tests, or None where it tests none, or something no
    person holds, or one detail twice (which a kind's details cannot hold as both must match)."""
    details: dict[str, tuple[str, ...]] = {}
    for each in part.scope:
        detail = _DETAILS.get(each.kind)
        if detail is None or detail in details:
            return None
        details[detail] = tuple(str(value) for value in each.values)
    return details or None
