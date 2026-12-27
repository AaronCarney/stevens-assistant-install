"""The calendar slice's tools, one for each of its kinds of request (Stevens project,
`docs/design/claude-code-edge.md`, "The product's tools").

Nothing here is written for one kind. A tool's name comes from the kind's name, its description from
the kind's docstring, and its fields from the kind's fields and their types, so the request is built
from the validated fields. The record keeps a tool's name, so a kind that is renamed must keep its
tool's old name.
"""

from __future__ import annotations

import ast
import functools
import inspect
import re
import textwrap
from collections.abc import Callable
from dataclasses import MISSING, dataclass, fields, is_dataclass
from datetime import date, datetime, timedelta
from types import NoneType, UnionType
from typing import (
    Annotated,
    Any,
    Literal,
    TypeAliasType,
    Union,
    cast,
    get_args,
    get_origin,
    get_type_hints,
)

from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    Field,
    NaiveDatetime,
    WithJsonSchema,
    create_model,
)

from stevens_assistant.calendar import requests as kinds
from stevens_assistant.calendar.requests import CARRIED_OUT_BY, AttachFile, CalendarRequest
from stevens_assistant.calendar.requests.zone import filled_by_requests

_WALL_CLOCK = frozenset(
    {"ProposeTime.start", "ProposeTime.end", "EventChange.start", "EventChange.end"}
)
"""The times given as his wall-clock time, which the calendar refuses with an offset. Every other
time is refused here without one, because it would not say which moment is meant."""


@dataclass(frozen=True)
class CalendarTool[F: BaseModel]:
    name: str
    description: str
    fields: type[F]
    request: Callable[[F], CalendarRequest]
    """Builds the request from the validated fields."""


def calendar_tools[F: BaseModel](base: type[F]) -> tuple[CalendarTool[F], ...]:
    """A tool for each kind of request of the calendar slice. Each model of fields is made from
    `base`, whose configuration says what is refused. They are made once for each `base`.
    Many-items R-93 is checked by `Tools`, which counts across calls (`items_changed`)."""
    return cast("tuple[CalendarTool[F], ...]", _made_from(base))


REFUSES_THE_LINE = (
    " A change that holds the line saying text was left out because it could not be checked is"
    " refused, since it would write that line over text never read."
)
"""The sentence that ends the description of each tool that changes his account: `writes` refuses
a write holding the line a read tool gives in place of text it could not check (arrivals R-114)."""

_READS: frozenset[type] = frozenset(
    {
        kinds.ListEvents,
        kinds.ReadEvent,
        kinds.ListCalendarEvents,
        kinds.SearchEvents,
        kinds.FindMeetingTimes,
        kinds.ListEventAttachments,
        kinds.ReadCalendar,
        kinds.ListSharing,
        kinds.ListOccurrences,
        kinds.SeeRange,
        kinds.FreeBusy,
        kinds.UpcomingReminders,
        kinds.ListCalendarGroups,
        kinds.SaveAttachment,
    }
)
"""The kinds that change no item of his. `SaveAttachment` writes a file into the working folder,
which is not his account's."""

_CREATES: frozenset[type] = frozenset(
    {
        kinds.CreateCalendar,
        kinds.CreateEvent,
        kinds.CreateEventIn,
        kinds.CreateSeries,
        kinds.CreateTeamsMeeting,
        kinds.ShareCalendar,
    }
)
"""The kinds that make an item, which has no ID until it is made: an event, a series, a calendar,
a Teams meeting, or a share's permission."""

_CHANGES: dict[type, tuple[str, str]] = {
    **{
        kind: ("event", "event")
        for kind in (
            kinds.Accept,
            kinds.AcceptTentatively,
            kinds.Decline,
            kinds.ProposeTime,
            kinds.DeleteEvent,
            kinds.CancelMeeting,
            kinds.ChangeEvent,
            kinds.AddAttendees,
            kinds.AddEventCategory,
            kinds.ForwardEvent,
            kinds.RemoveAttachment,
            kinds.SetReminder,
            kinds.SnoozeReminder,
            kinds.DismissReminder,
            kinds.AddTeamsLink,
            AttachFile,
        )
    },
    # A series is an event, its master, so a change to it and to the event is one item.
    kinds.ChangeSeries: ("series", "event"),
    kinds.RenameCalendar: ("calendar", "calendar"),
    kinds.DeleteCalendar: ("calendar", "calendar"),
    kinds.ChangeAccess: ("permission", "permission"),
    kinds.RemoveAccess: ("permission", "permission"),
}
"""For each kind that changes, sends or removes an item it names: the field that names it, and what
kind of item it is."""

_NOT_OFFERED: frozenset[type] = frozenset({kinds.FindRooms, kinds.FindRoomLists})
"""The kinds carried out that no tool is made for. The rooms and room lists need Place.Read.All,
which his sign-in does not ask for (`m365/config.py`), so every call would answer that consent is
missing; 0.2 takes rooms up (meta's capability list of 0.1.0, 2026-12-26)."""

_OFFERED: tuple[type, ...] = (
    *(kind for kind in CARRIED_OUT_BY if kind not in _NOT_OFFERED),
    AttachFile,
    kinds.SaveAttachment,
)
"""The kinds a tool is made for. `AttachFile` and `SaveAttachment` need the working folder, so the
table that needs none does not hold them."""

_UNSORTED = sorted(
    kind.__name__
    for kind in _OFFERED
    if [kind in _READS, kind in _CREATES, kind in _CHANGES].count(True) != 1
)
if _UNSORTED:
    # So that a new kind is noticed at the start, and never offered uncounted.
    raise RuntimeError(f"kinds not sorted once into reads, creations and changes: {_UNSORTED}")


def items_changed(request: CalendarRequest) -> frozenset[str]:
    """The items `request` changes, creates, sends or removes, which `Tools` counts against
    many-items R-93's number across one request's or run's calls, with the mail tools' (meta's
    review of 2026-12-22, item 1); none for a read. An item is named as its kind and ID, such as
    `event:` and the event's ID. An item to be made has no ID yet, so it is named by the request
    that makes it: the same request again under the same words is answered as already done by
    `writes`, and makes no second item."""
    kind = type(request)
    if kind in _READS:
        return frozenset()
    if kind in _CREATES:
        return frozenset({f"new:{request!r}"})
    field, item = _CHANGES[kind]
    return frozenset({f"{item}:{getattr(request, field)}"})


@functools.cache
def _made_from(base: type[BaseModel]) -> tuple[CalendarTool[BaseModel], ...]:
    models = _Models(base)
    return tuple(
        CalendarTool(
            "calendar_" + re.sub(r"(?<!^)(?=[A-Z])", "_", kind.__name__).lower(),
            " ".join((kind.__doc__ or "").split()) + ("" if kind in _READS else REFUSES_THE_LINE),
            models.of(kind),
            lambda given: cast(CalendarRequest, models.value(given)),
        )
        for kind in _OFFERED
    )


def _text_as[T](read: Callable[[str], T], wanted: str) -> BeforeValidator:
    """A strict model takes no text for a date or a time, and a lax one would take a number."""

    def convert(given: object) -> T:
        if not isinstance(given, str):
            raise ValueError(f"give {wanted}, as text")
        return read(given)

    return BeforeValidator(convert)


def _date_and_time(text: str) -> datetime:
    if "T" not in text:
        raise ValueError("give a date and a time, with T between them")
    return datetime.fromisoformat(text)


_MOMENT = Annotated[
    AwareDatetime,
    _text_as(_date_and_time, "a date and time"),
    Field(description="A date and time with its offset, such as 2026-01-05T09:00:00+00:00."),
]

_WALL_TIME = Annotated[
    NaiveDatetime,
    _text_as(_date_and_time, "a date and time"),
    WithJsonSchema(
        {
            "type": "string",
            "pattern": r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?$",
            "description": "His wall-clock date and time, without an offset, such as"
            " 2026-01-05T09:00:00.",
        }
    ),
]

_WALL_TIME_OR_MOMENT = Annotated[
    datetime,
    _text_as(_date_and_time, "a date and time"),
    WithJsonSchema(
        {
            "type": "string",
            "pattern": r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})?$",
            "description": "A date and time in his mailbox's time zone, without an offset, such as"
            " 2026-01-05T09:00:00. Give an offset only where he names another zone.",
        }
    ),
]
"""A time whose offset is an option (`_Models`' `offset_optional`), as the account's are (account
spec R-412)."""

_DATE = Annotated[date, _text_as(date.fromisoformat, "a date, such as 2026-01-05")]


class _Models[F: BaseModel]:
    """The models of fields made so far, and the type whose value each one's fields make.
    `offset_optional` makes every time's offset an option, for the account's kinds; `not_empty`
    names the text fields, as `Kind.field`, that take no empty text."""

    def __init__(
        self,
        base: type[F],
        *,
        offset_optional: bool = False,
        not_empty: frozenset[str] = frozenset(),
    ) -> None:
        self._base = base
        self._offset_optional = offset_optional
        self._not_empty = not_empty
        self._models: dict[type, type[F]] = {}
        self._made_by: dict[type[BaseModel], type] = {}

    def of(self, made: type, *, nested: bool = False) -> type[F]:
        """The model of a dataclass's fields. `nested` is for one that is a field's value, which is
        described by its own docstring."""
        if made not in self._models:
            hints = get_type_hints(made)
            docs = _field_docs(made)
            definitions: dict[str, Any] = {}
            for field in fields(cast(Any, made)):
                if filled_by_requests(field):
                    # `Requests` fills it, the calendar kinds' zone from his mailbox settings.
                    continue
                described = docs.get(field.name)
                default: Any = ... if field.default is MISSING else field.default
                if isinstance(default, tuple):
                    default = list(cast(tuple[object, ...], default))
                definitions[field.name] = (
                    self._annotation(hints[field.name], f"{made.__name__}.{field.name}"),
                    # A description of None would hide the one the field's type gives.
                    Field(default)
                    if described is None
                    else Field(default, description=described),
                )
            self._keep(
                made,
                create_model(
                    made.__name__,
                    __base__=self._base,
                    __doc__=inspect.cleandoc(made.__doc__ or "") if nested else None,
                    **definitions,
                ),
            )
        return self._models[made]

    def value(self, given: object) -> object:
        """What validated fields stand for: a model's dataclass or length, and a list's tuple."""
        match given:
            case BaseModel():
                made = self._made_by[type(given)]
                return made(
                    **{name: self.value(getattr(given, name)) for name in type(given).model_fields}
                )
            case list():
                return tuple(self.value(each) for each in cast(list[object], given))
            case _:
                return given

    def _keep(self, made: type, model: type[F]) -> None:
        self._models[made] = model
        self._made_by[model] = made

    def _length(self) -> type[F]:
        """A length of time is given in minutes, a year at most, so that the time it ends can
        always be worked out."""
        if timedelta not in self._models:
            minutes = Field(ge=1, le=366 * 24 * 60, description="The length in minutes, from now.")
            self._keep(
                timedelta,
                create_model("Length", __base__=self._base, minutes=(int, minutes)),
            )
        return self._models[timedelta]

    def _annotation(self, hint: Any, where: str) -> Any:
        """The type a model checks for a field of the type `hint`. `where` names the field. Raises
        `TypeError` for a type that has none here, so that a new one is noticed at the start."""
        if isinstance(hint, TypeAliasType):
            hint = hint.__value__
        origin, inner = get_origin(hint), get_args(hint)
        if origin in (Union, UnionType):
            return Union[tuple(self._annotation(each, where) for each in inner)]  # noqa: UP007
        if origin is tuple and len(inner) == 2 and inner[1] is Ellipsis:
            return list[self._annotation(inner[0], where)]
        if hint is str and where in self._not_empty:
            return Annotated[str, Field(min_length=1)]
        if origin is Literal or hint in (str, int, bool, NoneType):
            return hint
        if hint is datetime:
            if self._offset_optional:
                return _WALL_TIME_OR_MOMENT
            return _WALL_TIME if where in _WALL_CLOCK else _MOMENT
        if hint is date:
            return _DATE
        if hint is timedelta:
            return self._length()
        if isinstance(hint, type) and is_dataclass(hint):
            return self.of(hint, nested=True)
        raise TypeError(f"{where} has a type no tool can take: {hint}")


def _field_docs(made: type) -> dict[str, str]:
    """The docstring written under each field, which Python keeps only in the source."""
    [node] = ast.parse(textwrap.dedent(inspect.getsource(made))).body
    body = cast(ast.ClassDef, node).body
    docs: dict[str, str] = {}
    for field, after in zip(body, body[1:]):
        match field, after:
            case (
                ast.AnnAssign(target=ast.Name(id=name)),
                ast.Expr(value=ast.Constant(value=str(text))),
            ):
                docs[name] = " ".join(text.split())
            case _:
                pass
    return docs
