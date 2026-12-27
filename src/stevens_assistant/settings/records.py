"""The `Setting` record, its parts and scopes, and named values (Stevens project,
`docs/areas/settings/design/settings.md`, Data; settings R-99, R-163, R-164, R-166).

Every field is typed, and a scope is built only from the closed set of condition kinds, none of which
takes free text, so a scope only a model could apply has nowhere to go (R-163).
"""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, time
from enum import StrEnum


class Level(StrEnum):
    DONE = "done"
    ASKS = "asks"
    NOT_DONE = "not done"


class Route(StrEnum):
    """The routes by which a setting or named value changes (project spec R-131;
    `docs/design/core.md`, "What no model can change")."""

    DASHBOARD = "dashboard"
    GATE_CONFIRMATION = "gate confirmation"
    GATE_REFUSAL = "gate refusal"
    TIMER = "timer"
    SETUP = "setup"
    UPDATE = "update"


class StartKind(StrEnum):
    UNASKED = "unasked"
    SCHEDULE = "schedule"
    REQUEST = "request"


@dataclass(frozen=True)
class Start:
    """How the work starts: unasked, with the happening that starts it; on a schedule, with its
    times; or on request."""

    kind: StartKind
    happening: str | None = None
    times: tuple[str, ...] = ()


class Reach(StrEnum):
    NEW_ONLY = "new only"
    EXISTING_TOO = "existing too"


class ConditionKind(StrEnum):
    SENDER_ADDRESS = "sender address"
    SENDER_DOMAIN = "sender domain"
    RECIPIENT = "recipient"
    FOLDER = "folder"
    SUBJECT_WORDS = "subject words"
    ITEM_KIND = "item kind"
    TAG = "tag"
    TIME_WINDOW = "time window"
    COUNT = "count"
    DAYS_IN_FOLDER = "days in folder"
    """Days the item has been in its folder; the period of deciding R-184."""


@dataclass(frozen=True)
class TimeWindow:
    """From `start` to `end` in the day; an `end` before `start` runs past midnight."""

    start: time
    end: time

    def holds(self, at: time) -> bool:
        if self.start <= self.end:
            return self.start <= at < self.end
        return at >= self.start or at < self.end


type ConditionValue = str | int | TimeWindow


class ScopeRefused(ValueError):
    """A scope that the closed set of condition kinds cannot carry (R-163)."""


@dataclass(frozen=True)
class ItemFacts:
    """The details of an item that conditions read. `None` or empty is a detail not known."""

    sender: str | None = None
    recipients: tuple[str, ...] = ()
    folder: str | None = None
    subject: str | None = None
    kind: str | None = None
    tags: frozenset[str] | None = None
    at: datetime | None = None
    count: int | None = None
    days_in_folder: int | None = None


_NUMBER_KINDS = frozenset({ConditionKind.COUNT, ConditionKind.DAYS_IN_FOLDER})
_TEXT_KINDS = frozenset(ConditionKind) - {ConditionKind.TIME_WINDOW} - _NUMBER_KINDS


@dataclass(frozen=True)
class Condition:
    """Holds where any one of its values matches the item."""

    kind: ConditionKind
    values: tuple[ConditionValue, ...]

    def __post_init__(self) -> None:
        if not self.values:
            raise ScopeRefused(f"a {self.kind} condition needs at least one value")
        for value in self.values:
            if not _fits(self.kind, value):
                raise ScopeRefused(f"a {self.kind} condition cannot hold {value!r}")

    def matches(self, item: ItemFacts) -> bool | None:
        """Whether the item meets the condition, or `None` where the item lacks the detail."""
        match self.kind:
            case ConditionKind.SENDER_ADDRESS:
                if item.sender is None:
                    return None
                return item.sender.lower() in _lowered(self.values)
            case ConditionKind.SENDER_DOMAIN:
                if item.sender is None:
                    return None
                return item.sender.rpartition("@")[2].lower() in _lowered(self.values)
            case ConditionKind.RECIPIENT:
                if not item.recipients:
                    return None
                return any(r.lower() in _lowered(self.values) for r in item.recipients)
            case ConditionKind.FOLDER:
                if item.folder is None:
                    return None
                return item.folder.lower() in _lowered(self.values)
            case ConditionKind.SUBJECT_WORDS:
                if item.subject is None:
                    return None
                words = _words(item.subject)
                return any(
                    (wanted := _words(str(v))) and wanted <= words for v in self.values
                )
            case ConditionKind.ITEM_KIND:
                if item.kind is None:
                    return None
                return item.kind.lower() in _lowered(self.values)
            case ConditionKind.TAG:
                if item.tags is None:
                    return None
                return bool({t.lower() for t in item.tags} & _lowered(self.values))
            case ConditionKind.TIME_WINDOW:
                if item.at is None:
                    return None
                at = item.at.time()
                return any(isinstance(v, TimeWindow) and v.holds(at) for v in self.values)
            case ConditionKind.COUNT:
                if item.count is None:
                    return None
                count = item.count
                return any(isinstance(v, int) and count >= v for v in self.values)
            case ConditionKind.DAYS_IN_FOLDER:
                if item.days_in_folder is None:
                    return None
                days = item.days_in_folder
                return any(isinstance(v, int) and days >= v for v in self.values)


def _fits(kind: ConditionKind, value: object) -> bool:
    if kind is ConditionKind.TIME_WINDOW:
        return isinstance(value, TimeWindow)
    if kind in _NUMBER_KINDS:
        return isinstance(value, int) and not isinstance(value, bool) and value >= 0
    if kind is ConditionKind.SUBJECT_WORDS:
        # A value of punctuation alone holds no word, and no words are found in every subject.
        return isinstance(value, str) and bool(_words(value))
    return isinstance(value, str) and value.strip() != ""


def fold_words(text: str) -> tuple[str, ...]:
    """The words of `text`, without case, a punctuation mark parting words as a space does: the one
    fold the approvals word matcher reads his words with
    (`docs/areas/approvals/design/word-matcher.md`, Pieces), which the three words' checks and a
    subject-words condition use too."""
    spaced = (" " if unicodedata.category(mark).startswith("P") else mark for mark in text)
    return tuple("".join(spaced).casefold().split())


def _words(text: str) -> frozenset[str]:
    return frozenset(fold_words(text))


def _lowered(values: Sequence[ConditionValue]) -> frozenset[str]:
    return frozenset(str(v).lower() for v in values if isinstance(v, str))


def condition(kind: str, values: Sequence[object]) -> Condition:
    """Builds a condition from untyped input, such as an offer's fields; raises `ScopeRefused` where
    `kind` is none of the closed set or a value does not fit it (R-163)."""
    try:
        typed_kind = ConditionKind(kind)
    except ValueError:
        raise ScopeRefused(f"{kind!r} is no kind of condition") from None
    typed: list[ConditionValue] = []
    for value in values:
        if not _fits(typed_kind, value):
            raise ScopeRefused(f"a {typed_kind} condition cannot hold {value!r}")
        assert isinstance(value, str | int | TimeWindow)
        typed.append(value)
    return Condition(typed_kind, tuple(typed))


class SourceKind(StrEnum):
    FIRST_DEFAULT = "first default"
    UPDATE = "update"
    HIM = "him"


@dataclass(frozen=True)
class Source:
    """Where a value came from: the first default, the update that set it, or him with when (R-164)."""

    kind: SourceKind
    update: str | None = None
    at: datetime | None = None

    def __post_init__(self) -> None:
        if self.kind is SourceKind.UPDATE and not self.update:
            raise ValueError("a value from an update names the update")
        if self.kind is SourceKind.HIM and self.at is None:
            raise ValueError("a value from him carries when he made or confirmed it")


PART_ACTION_ROWS = frozenset({"tagging-a-person", "categorising-an-event-by-a-part"})
"""The rows whose work reads a part's own action: the tag a part for tagging a person puts on
(`settings.tags.find_tag_kinds`) and the category a part for categorising an event puts on
(`calendar.operations.categories.find_category_parts`). On any other row a part's action changes
nothing the work does, so the offer tool refuses one (reviewer-2's list on E9.2 F25)."""


@dataclass(frozen=True)
class Part:
    """A narrowing or split of a setting: within its scope its own level, and where given its own
    start, action, destination and end, hold (R-99)."""

    id: str
    version: int
    source: Source
    scope: tuple[Condition, ...]
    level: Level
    start: Start | None = None
    action: str | None = None
    destination: str | None = None
    end: datetime | None = None
    waiting: bool = False
    """An update made it do gated work without asking, which waits for FR-72's prompt
    (confirmation R-151, R-152)."""

    def covers(self, item: ItemFacts) -> bool | None:
        """True where every condition holds, False where one fails, else `None` (cannot be told)."""
        results = [c.matches(item) for c in self.scope]
        if False in results:
            return False
        if None in results:
            return None
        return True


@dataclass(frozen=True)
class Setting:
    """The setting for one row of the appendix "First defaults" (R-99, R-103), with the IDs of the
    parts he removed (`removed`), which an update does not add back (R-165)."""

    id: str
    version: int
    source: Source
    gated: bool
    start: Start
    action: str
    destination: str | None
    reach: Reach
    level: Level
    alert: bool
    parts: tuple[Part, ...] = field(default=())
    removed: tuple[str, ...] = ()
    """The IDs of the parts he removed, sorted, each once: an update leaves out its part of such an
    ID, until he adds a part of that ID again (R-165; `settings.changes.as_made`,
    `settings.update._merged`). Only his changes add to it. A default holds none, so a return to
    the default brings the update's parts back (R-162)."""
    end: datetime | None = None
    waiting: bool = False
    """As `Part.waiting`, for the setting's own level."""
    ended: bool = False
    """True on a reading that is the first default because the setting's own end is reached, which
    the store gives with the stored version; never stored (R-162; settings design, "An end met by a
    change"). A decision made on it names no version, so it approves nothing (R-101)."""

    def destination_for(self, part_id: str | None) -> str | None:
        """Where the work puts the item: the own destination of the part `deciding` named in its
        `Decision`, else the setting's (R-99). Raises `LookupError` for a part the setting lacks."""
        if part_id is None:
            return self.destination
        for part in self.parts:
            if part.id == part_id:
                return part.destination or self.destination
        raise LookupError(f"setting {self.id} version {self.version} has no part {part_id}")


type NamedValueType = str | int | bool | tuple[str, ...]


@dataclass(frozen=True)
class NamedValue:
    """A value that is no kind of work; it has no level and approves nothing (R-166)."""

    id: str
    version: int
    source: Source
    value: NamedValueType
