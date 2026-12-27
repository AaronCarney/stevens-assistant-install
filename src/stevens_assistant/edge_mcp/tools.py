"""The product's tools: what each takes, and what carries it out (Stevens project,
`docs/design/claude-code-edge.md`, "The product's tools"). Each answer is one JSON text.

A tool's fields are a model that takes no other field, so what a session adds, such as an approval,
is refused.
"""

from __future__ import annotations

import functools
import json
import logging
import re
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, time
from typing import Annotated, Any, Literal, Protocol, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_core import to_jsonable_python

from stevens_assistant.calls import Asker
from stevens_assistant.edge_mcp import account_tools as account
from stevens_assistant.edge_mcp import calendar_tools as calendar
from stevens_assistant.edge_mcp import contacts_tools as contacts
from stevens_assistant.edge_mcp import mail_tools as mail
from stevens_assistant.edge_mcp.account_tools import AccountTool, account_tools
from stevens_assistant.edge_mcp.calendar_tools import CalendarTool, calendar_tools
from stevens_assistant.edge_mcp.chat_text import setting_text
from stevens_assistant.edge_mcp.contacts_tools import ContactsTool, contacts_tools
from stevens_assistant.edge_mcp.mail_tools import (
    FirstDefaults,
    MailTool,
    NamedValues,
    at_once,
    mail_tools,
)
from stevens_assistant.mail.requests import (
    ArchivedRead,
    ArchivePlace,
    BlockSender,
    Conversation,
    ListFolder,
    Listed,
    ListedMessage,
    MailRequest,
    MessageChange,
    MessagesChanged,
    ReadMessage,
    Searched,
    SendDraft,
)
from stevens_assistant.records import (
    FIELDS,
    NONE_NEEDED,
    Address,
    AddressKind,
    ByDetail,
    ByField,
    ByKind,
    ByPerson,
    Count,
    Exact,
    Happened,
    Matching,
    Part,
    Period,
    PersonDetail,
    Query,
    Records,
    Refusal,
    Unit,
    Unreadable,
    Work,
    WorkEntry,
    names_a_word,
)
from stevens_assistant.records import Answer as Found
from stevens_assistant.records.folders import (
    FOLDER_NAMES,
    FolderIds,
    FolderUnread,
    NoFolderIds,
    folder_names,
    folders_by_id,
)
from stevens_assistant.records.lookups import Span
from stevens_assistant.requests import (
    AlreadyDone,
    Answer,
    Done,
    MayHaveHappened,
    NotDone,
    OnceGiven,
    Reason,
    Request,
    Requests,
    Waiting,
)
from stevens_assistant.requests.answers import PRODUCT_ERRORS, answer_to
from stevens_assistant.sessions.jobs import (
    WHY_NEVER_STARTED,
    WHY_REFUSED,
    ChainJob,
    Job,
    Jobs,
    JobState,
    RequestJob,
)
from stevens_assistant.settings.first_defaults import load_named_values, load_settings
from stevens_assistant.settings.records import (
    PART_ACTION_ROWS,
    Condition,
    Level,
    NamedValue,
    NamedValueType,
    Reach,
    ScopeRefused,
    Setting,
    Source,
    SourceKind,
    Start,
    StartKind,
    TimeWindow,
    condition,
)
from stevens_assistant.settings.records import Part as SettingPart
from stevens_assistant.settings.sentences import sentences
from stevens_assistant.workfolder import Refused, WorkFolder

LONGEST_ANSWER = 500_000
"""In UTF-16 units, as JavaScript counts characters: the most Claude Code gives a session of one
answer. It saves a longer one to a file, which no session could open (Stevens project,
`docs/reference/claude-code/sessions.json`, C14)."""

_log = logging.getLogger(__name__)


class _Fields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


type _Name = Annotated[str, Field(min_length=1)]


class _ListFolderFields(_Fields):
    folder: _Name = Field(
        description="The folder's ID, or Graph's well-known name for it, such as inbox or sentitems."
        " Never the name he sees."
    )


class _SendDraftFields(_Fields):
    draft: _Name = Field(description="The ID of a draft in his Drafts folder.")


class _NoFields(_Fields):
    pass


class _Person(_Fields):
    name: _Name = Field(description="The name as his words give it.")
    address: _Name = Field(description="The person's one email address, with no name.")


type AnsweredKind = Literal["reply", "reply_all", "forward"]


class _DraftWriteFields(_Fields):
    """The people his words name, standing for the chain's step 1, `match_his_words`, until it is
    built; and, for a reply, a reply to all or a forward, the message and the kind."""

    people: list[_Person] = Field(
        description="Each person his words name, with the address to write to."
    )
    message: _Name | None = Field(
        default=None,
        description="For a reply, a reply to all or a forward: the ID of the message it answers or"
        " carries. Left out for a new message.",
    )
    kind: AnsweredKind | None = Field(
        default=None, description="With a message: reply, reply_all or forward."
    )

    @model_validator(mode="after")
    def _both_or_neither(self) -> Self:
        if (self.message is None) != (self.kind is None):
            raise ValueError("a message is given with its kind, and a kind with its message")
        return self


class _EntryFields(_Fields):
    entry: int = Field(
        description="The draft's number in his prepared work, as draft_list gives it."
    )


class _DraftReviseFields(_EntryFields):
    """The people his change names, as the write tool's, so that a revision may copy someone he
    names (reviewer's review of lane-e/e4.3b, medium 1), or move someone it names, though his words
    give them only by role (its round-3 review, medium 4); and, in a field of its own, each person
    it takes off, who may only be dropped (its round-4 review, medium 3)."""

    people: list[_Person] = Field(
        description="Each person the change adds or moves between To, Cc and Bcc, with their"
        ' address, including one his words give only by role, such as "the sender". Empty where'
        " the change adds and moves no one."
    )
    removes: list[_Name] = Field(
        default_factory=list,
        description="The address of each person the change takes off the draft, including one his"
        ' words give only by role, such as "the blind copy". Empty where it takes no one off.',
    )


class _PathFields(_Fields):
    path: _Name = Field(description="The file, relative to the working folder.")


class _WriteFields(_Fields):
    path: _Name = Field(
        description="The file, relative to the working folder. Its name ends in .md, .txt or .csv."
    )
    text: str = Field(description="The file's whole new text.")


class _FolderFields(_Fields):
    path: _Name = Field(default=".", description="The folder, relative to the working folder.")


class _SearchFields(_Fields):
    text: _Name = Field(description="The text to find, in capitals or not.")


_NAMES = ", ".join(FIELDS)
_TIMES = ", ".join(name for name, declared in FIELDS.items() if declared.time)
type _Lax[T] = Annotated[T, Field(strict=False)]
"""A value JSON carries as text, such as one of a fixed set of words, read from that text."""


_ISO_TIME = re.compile(r"\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}")


def _iso_text_only(given: object) -> object:
    if not isinstance(given, str) or not _ISO_TIME.match(given):
        raise ValueError("a time is given as ISO 8601 text, with its time zone")
    return given


type _Time = Annotated[AwareDatetime, Field(strict=False), BeforeValidator(_iso_text_only)]
"""A time as ISO 8601 text with its zone. A number, or digits as text, which pydantic would read as
seconds in UTC, is refused, as it names no zone."""


type _PersonID = Annotated[int, Field(ge=1, lt=2**63)]
"""A person's ID as the records give it. The store numbers people from 1, and a larger ID than its
signed 64 bits overflows in the query, which is no fault of the records."""


class _SummariseFields(_Fields):
    """The mail his words name (chain `summarise_mail`, step 2)."""

    folder: _Name | None = Field(
        default=None,
        description="The folder's ID, or Graph's well-known name for it, such as inbox or sentitems."
        " Never the name he sees.",
    )
    people: list[_PersonID] | None = Field(
        default=None,
        min_length=1,
        description="The people whose mail is named, by the IDs records_find_person gave; each"
        " widened to every address they held. Mail from any of them.",
    )
    after: _Time | None = Field(
        default=None, description="Mail received at or after this time, with its time zone."
    )
    before: _Time | None = Field(
        default=None, description="Mail received at or before this time, with its time zone."
    )

    @model_validator(mode="after")
    def _named(self) -> Self:
        if all(each is None for each in (self.folder, self.people, self.after, self.before)):
            raise ValueError("no mail is named: give a folder, people or a period")
        return self


_FIELD = (
    f"One of the fields a query may name: {_NAMES}. {FOLDER_NAMES} For another folder, the ID"
    " mail_list_folders or mail_list_subfolders gives, as the records hold folders by ID."
)


class _ExactField(_Fields):
    field: str = Field(description=_FIELD)
    value: str | int | bool = Field(description="The value the field holds, exactly.")


class _ContainingField(_Fields):
    field: str = Field(description=_FIELD)
    text: _Name = Field(
        description="Words the field's text holds, in capitals or not. Give every word his words give"
        " for it, such as Henderson lease: each must be in the text, in any order."
    )


class _AddressField(_Fields):
    address: _Name
    kind: _Lax[AddressKind]


class _DetailField(_Fields):
    detail: _Name = Field(description="A detail held on a person, such as firm.")
    value: _Name


class _PeriodFields(_Fields):
    since: _Time | None = Field(
        default=None, description="The period's start, taken in, with its time zone."
    )
    until: _Time | None = Field(
        default=None, description="The period's end, left out, with its time zone."
    )
    on: str | None = Field(
        default=None,
        description=f"A time the item holds that the period is set on: {_TIMES}. Set it on start"
        " where his words ask when events take place, such as meetings this month. Leave it out for"
        " when an item arrived, was sent, created, changed, removed or moved.",
    )


class _QueryFields(_Fields):
    kinds: list[_Name] = Field(
        default_factory=list[str],
        description="Kinds of item, such as message (his mail), event or contact; any of them. Leave"
        " it out to take every kind, as a breakdown by kind needs. The records hold no calls: name"
        " call where his words ask about calls, and the answer says calls are not recorded."
    )
    fields_equal: list[_ExactField] = Field(
        default_factory=list[_ExactField], description="Fields that hold a value exactly; all of them."
    )
    fields_containing: list[_ContainingField] = Field(
        default_factory=list[_ContainingField], description="Fields whose text holds words; all of them."
    )
    happened: list[_Lax[Happened]] = Field(
        default_factory=list[Happened],
        description="What happened to the item; any of them: arrived (mail came to him), sent (he sent"
        " it), created (an event or contact was first found), changed, removed (it left a folder and"
        " was not found arriving in another) or moved (it left one folder and arrived in another,"
        " written once, on the folder it went to). Mail with someone both ways is arrived and sent."
    )
    people: list[int] = Field(
        default_factory=list[int],
        description="People, by the IDs records_find_person gave or the context gives; each widened"
        " to every address they held. Any of the people or addresses named.",
    )
    addresses: list[_AddressField] = Field(
        default_factory=list[_AddressField],
        description="Each email address or phone number his words give, passed as he wrote it, with"
        " its kind. A happening matches where it concerns any of the people or addresses named.",
    )
    details: list[_DetailField] = Field(
        default_factory=list[_DetailField],
        description="Details the people held at the time, such as their firm; all of them.",
    )
    part: _Lax[Part] | None = Field(
        default=None,
        description="The part the people or addresses had in the happening. Leave it out where his"
        " words name no part, as for mail both ways."
    )
    period: _PeriodFields | None = None

    def query(self) -> Query:
        period = self.period
        return Query(
            kinds=tuple(self.kinds),
            fields=(
                *(Exact(each.field, each.value) for each in self.fields_equal),
                *(Matching(each.field, each.text) for each in self.fields_containing),
            ),
            happened=tuple(self.happened),
            people=tuple(self.people),
            addresses=tuple(Address(each.address, each.kind) for each in self.addresses),
            details=tuple(PersonDetail(each.detail, each.value) for each in self.details),
            part=self.part,
            period=None if period is None else Period(period.since, period.until, period.on),
        )


_NOT_HELD = (
    " Where his words ask for something no field, kind, happening or detail here holds, such as"
    " attachments, make no call and tell him the records do not hold it."
)
"""The records tools' rule for what the query cannot name, which spans their fields."""


class _BreakdownFields(_Fields):
    by: Literal["field", "person", "detail", "kind"]
    name: str | None = Field(
        default=None, description="The field's or detail's name, for a breakdown by field or detail."
    )

    @model_validator(mode="after")
    def _named(self) -> Self:
        if (self.by in ("field", "detail")) != (self.name is not None):
            raise ValueError("a breakdown by field or detail names one, and no other breakdown does")
        return self


class _CountFields(_Fields):
    query: _QueryFields
    breakdown: _BreakdownFields | None = None
    span: _Lax[Unit] | None = Field(default=None, description="The span of time each part covers.")

    def count(self) -> Count:
        match self.breakdown:
            case None:
                by = None
            case _BreakdownFields(by="field", name=str(name)):
                by = ByField(name)
            case _BreakdownFields(by="detail", name=str(name)):
                by = ByDetail(name)
            case _BreakdownFields(by="person"):
                by = ByPerson()
            case _BreakdownFields():
                by = ByKind()
        return Count(self.query.query(), by, self.span)


class _StartFields(_Fields):
    kind: _Lax[StartKind]
    happening: str | None = Field(
        default=None, description="For work that starts unasked, the happening that starts it."
    )
    times: list[_Name] = Field(
        default_factory=list[str],
        description="For work on a schedule, its times, each one of: every <n> days; every day at"
        " HH:MM; every <weekday> at HH:MM. A schedule takes no last date.",
    )

    def start(self) -> Start:
        return Start(self.kind, self.happening, tuple(self.times))


class _WindowFields(_Fields):
    start: _Lax[time] = Field(description="The window's start in the day, as HH:MM.")
    end: _Lax[time] = Field(
        description="The window's end in the day, as HH:MM; before its start, it runs past midnight."
    )


class _ConditionFields(_Fields):
    kind: _Name = Field(
        description="One of: sender address, sender domain, recipient, folder, subject words, item"
        " kind, tag, time window, count, days in folder."
    )
    values: list[str | int | _WindowFields] = Field(
        min_length=1, description="Any of them matches. A time window's values are windows."
    )

    def condition(self) -> Condition:
        values: list[object] = [
            TimeWindow(v.start, v.end) if isinstance(v, _WindowFields) else v for v in self.values
        ]
        return condition(self.kind, values)


class _PartFields(_Fields):
    id: _Name = Field(description="The part's ID. A part of the setting with this ID is replaced.")
    scope: list[_ConditionFields] = Field(
        min_length=1, description="The items the part covers: all its conditions hold."
    )
    level: _Lax[Level]
    start: _StartFields | None = Field(default=None, description="Left out, the setting's.")
    action: _Name | None = Field(
        default=None,
        description="Only for tagging a person, the tag's name, or for categorising an event,"
        " the category's name. Any other setting refuses it.",
    )
    destination: _Name | None = Field(default=None, description="Left out, the setting's.")

    def part(self, source: Source) -> SettingPart:
        return SettingPart(
            id=self.id,
            version=1,
            source=source,
            scope=tuple(each.condition() for each in self.scope),
            level=self.level,
            start=None if self.start is None else self.start.start(),
            action=self.action,
            destination=self.destination,
        )


class _OfferFields(_Fields):
    setting: _Name = Field(description="The setting's ID, the kind of work it is for.")
    start: _StartFields | None = None
    destination: _Name | None = None
    reach: _Lax[Reach] | None = Field(
        default=None, description="New items only, or items already on his account too."
    )
    level: _Lax[Level] | None = None
    alert: bool | None = Field(default=None, description="Whether the work alerts him.")
    parts: list[_PartFields] = Field(
        default_factory=list[_PartFields],
        description="Parts to add, each replacing the setting's part of the same ID.",
    )
    remove_parts: list[_Name] = Field(
        default_factory=list[str], description="The IDs of the setting's parts to remove."
    )


_NO_END = (
    " No change takes an end. Where his words give one, such as a date or a number of items after"
    " which the change should stop, make no offer in that answer: tell him that you cannot end the"
    " change by itself and that it would hold until he changes it, and ask whether he wants it"
    " without the end. Offer it only once he says he does. The dates of an action itself, such as when"
    " his automatic replies run, are no such end."
)
"""What the offer tools say of an end (settings R-162)."""


class _SettingReadFields(_Fields):
    setting: _Name = Field(description="The setting's ID, the kind of work it is for.")


class _NamedOfferFields(_Fields):
    named_value: _Name = Field(description="The named value's ID.")
    value: str | int | bool | list[str] = Field(
        description="Its new value, of the kind it holds: a word, a whole number of seconds or a"
        " count, true or false, or a list of text."
    )


@dataclass(frozen=True)
class OfferMade:
    """The offer is put to him at this prompt."""

    prompt: int


@dataclass(frozen=True)
class OfferRefused:
    """No offer is made, and nothing was asked or stored (`offer_setting` extension 2a)."""

    reason: str


class SettingOffers(Protocol):
    """What the offer tools need of the settings, which the core gives them: the setting or the
    named value as it stands, or None where it was never stored, and `offer_setting`, run on the
    change."""

    def current(self, setting_id: str) -> Setting | None: ...

    def named(self, value_id: str) -> NamedValue | None: ...

    def offer(self, change: Setting | NamedValue) -> OfferMade | OfferRefused: ...


class _FindPersonFields(_Fields):
    """The person his words name (chain `tell_who_someone_is`, step 2)."""

    words: str = Field(
        min_length=1,
        max_length=500,
        pattern=r"\S",
        description="A bare name, email address or phone number, with nothing else.",
    )
    """Blank words would find no one and be told as matching no one; 500 characters bound the call
    and the words echoed in the answer (meta's review of E7.1c outcome 3, medium 2 and low 3)."""

    @field_validator("words")
    @classmethod
    def _a_word(cls, words: str) -> str:
        """Words with no letter or digit, which `pattern` lets through, are refused as blank ones
        are (meta's review of 2bc44a7, low 1)."""
        if not names_a_word(words):
            raise ValueError("the words hold no letter or digit to match")
        return words


class _WhoIsFields(_Fields):
    person: int = Field(
        ge=1,
        lt=2**63,
        description="The person, by the ID records_find_person gave.",
    )
    """The store numbers people from 1, and a larger ID than its signed 64 bits overflows in the
    query, which is no fault of the records."""


def read_records_call(name: str, arguments: Mapping[str, object]) -> Query | Count:
    """What `records_look_up` or `records_count` makes of a call's arguments, read as the tool
    reads them, for the look_up_and_count evals. Raises `ValueError`, pydantic's
    `ValidationError` among them, where the tool would refuse the arguments."""
    if name == "records_look_up":
        return _QueryFields.model_validate(arguments).query()
    if name == "records_count":
        return _CountFields.model_validate(arguments).count()
    raise ValueError(f"{name!r} is no records tool")


def read_offer_call(
    arguments: Mapping[str, object],
    current: Callable[[str], Setting | None],
    at: datetime,
) -> Setting | ScopeRefused:
    """The change `settings_offer` would build from a call's arguments and hand to `offer_setting`,
    for the offer eval (`session_proposes_setting`); `ScopeRefused` where the tool answers "not
    offered" because no condition kind carries a part's scope (settings R-163), or because a part
    names an action on a row whose work does not read one (`PART_ACTION_ROWS`). `current` gives the
    setting as it stands, None where it was never stored, as `SettingOffers.current` does; `at` is
    when he made it. Raises `ValueError`, pydantic's `ValidationError` among them, where the tool
    would refuse the arguments."""
    given = _OfferFields.model_validate(arguments)
    standing = current(given.setting)
    if standing is None:
        standing = next((s for s in load_settings() if s.id == given.setting), None)
    if standing is None:
        raise ValueError(f"no setting {given.setting}")
    return _offer_change(given, standing, at)


class _NoPart(ValueError):
    """A part to remove that the setting lacks. Its message is what the session is told."""


def _offer_change(given: _OfferFields, current: Setting, at: datetime) -> Setting | ScopeRefused:
    """The change built from the setting as it stands and the fields given (settings R-168): each
    field given replaces the one standing, a part replaces the standing part of its ID, and a part
    named to remove is gone."""
    him = Source(SourceKind.HIM, at=at)
    try:
        added = [each.part(him) for each in given.parts]
    except ScopeRefused as refused:
        return refused
    if current.id not in PART_ACTION_ROWS:
        for part in added:
            if part.action is not None:
                return ScopeRefused(
                    f"Part {part.id} cannot name what it does: only a part for tagging a person"
                    " or for categorising an event names its tag or category."
                )
    missing = [p for p in given.remove_parts if p not in {q.id for q in current.parts}]
    if missing:
        raise _NoPart(f"The setting has no part {', '.join(missing)}.")
    replaced = {part.id for part in added} | set(given.remove_parts)
    return replace(
        current,
        source=him,
        start=current.start if given.start is None else given.start.start(),
        destination=current.destination if given.destination is None else given.destination,
        reach=given.reach or current.reach,
        level=given.level or current.level,
        alert=current.alert if given.alert is None else given.alert,
        parts=(*(p for p in current.parts if p.id not in replaced), *added),
    )


@functools.cache
def _schema_text(fields: type[BaseModel]) -> str:
    """A model's JSON schema, made once. Kept as text, so that each reader gets its own."""
    return json.dumps(fields.model_json_schema())


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    schema: dict[str, Any]


@dataclass(frozen=True)
class ToolAnswer:
    text: str
    failed: bool
    """The call was refused or broke. A request that ends in any of its five answers did not fail,
    "not done" included, because Claude Code runs the hook that shows him code's text only then."""


class _Failed(Exception):
    """Its message is what the session is told."""


class _Attempt(_Failed):
    """A call the product refuses and records (project R-132). `why` holds nothing the session sent."""

    def __init__(self, told: str, why: str) -> None:
        super().__init__(told)
        self.why = why


class SummaryNotMade(Protocol):
    """`mail.operations.summarise.NotMade`, which no edge imports, with the reason the core adds."""

    @property
    def reason(self) -> Reason:
        """Why it was not made."""
        ...

    @property
    def text(self) -> str:
        """What tells him why."""
        ...


class SummariseMail(Protocol):
    """The chain `summarise_mail` as the core assembles it, with the mail named as its fields,
    because no edge imports a slice's operations (Stevens project, `docs/spec/choices.md`, CH-153).
    It reads the mail and starts the background session that writes the summary.

    A sender is given as people's IDs from `records_find_person`, never as an address the session
    writes, and a name that fits more than one person, or none, is asked about before the tool is
    called (chain step 2 and extension 2a). The tools widen each ID to every address that person
    held, by the records' own widening, and `senders` holds each of those addresses with each time
    the records make that person its one holder (`records.lookups.Widened.holds`): mail from any
    of them within its time is named, and none is named where it is empty (meta's review of
    `lane-k/e65-read-arrival` at 04f50d55, item 1).

    Of each message read, the session is given only the sender's address and the time received,
    which code reads, and the text `read_arrival` returned: the subject and the visible body,
    marked as from others. No raw subject or display name reaches it, and a message whose hidden
    text cannot be checked is left out and counted (arrivals R-114)."""

    def __call__(
        self,
        *,
        words: str,
        asked_by: Asker,
        folder: str | None,
        senders: tuple[Span, ...],
        after: datetime | None,
        before: datetime | None,
    ) -> Job | SummaryNotMade: ...


class DraftNotMade(Exception):
    """A draft that was not written or revised. Its text tells him why, in plain words."""


@dataclass(frozen=True)
class Unfilled:
    """The send was refused, with no prompt opened and no call made, because the draft holds marked
    places he has not filled (chain extension 4a; suggestions spec R-24)."""

    labels: tuple[str, ...]


@dataclass(frozen=True)
class KeptDraft:
    """One of his kept drafts as `draft_list` gives it (meta's ruling B, 2026-12-23): its number in
    his prepared work, whether it can be sent, and how it answers a message, if it does. `marked`
    is its subject, To, Cc and Bcc and the words of each place he has not filled, each marked as
    from others, since a reply's subject repeats the sender's and a place's words may echo the
    message (arrivals R-86)."""

    entry: int
    ready: bool
    kind: AnsweredKind | None
    marked: str


class DraftRuns(Protocol):
    """The chain `draft_message`'s three parts as the core assembles them, one per draft tool, with
    their fields as plain values, because no edge imports `chains` (CH-153). Each runs in the
    caller's thread."""

    def write(
        self,
        *,
        words: str,
        asked_by: Asker,
        names: tuple[tuple[str, str], ...],
        message: str | None,
        kind: AnsweredKind | None,
    ) -> None:
        """Reads the message answered, where there is one, then steps 2 to 4. Raises
        `DraftNotMade`."""
        ...

    def revise(
        self,
        *,
        number: int,
        words: str,
        asked_by: Asker,
        names: tuple[tuple[str, str], ...],
        removes: tuple[str, ...],
    ) -> None:
        """Extension 5a, then steps 3 and 4, on the entry `number`, with each name his change
        gives and its address, and the address of each person it takes off. Raises
        `DraftNotMade`."""
        ...

    def send(self, *, number: int, asked_by: Asker) -> Answer | Unfilled:
        """Steps 6 and 7 on the entry `number`."""
        ...

    def kept(self) -> tuple[KeptDraft, ...]:
        """His kept drafts, oldest first; no other kind of prepared entry."""
        ...


@dataclass(frozen=True)
class Drafting:
    """What the draft tools need of the core: the parts, the core's channel for telling him in plain
    words what failed once the tool has answered (its `Telling`), and the start of a thread of the
    core's, which answers False once the core's stop has begun."""

    runs: DraftRuns
    tell_him: Callable[[str], None]
    start: Callable[[Callable[[], None]], bool]


_NOT_FORESEEN_DRAFT = "The draft could not be made: it failed in a way that was not foreseen."
_STOPPING = NotDone(Reason.FAILED, "The assistant is stopping, so no draft was started.")


@dataclass(frozen=True)
class _Offer[F: _Fields]:
    """`changes` is required, so that no tool is offered without saying which of his items a call
    of it changes, which `Tools.call` counts against many-items R-93's number before carrying it
    out (meta's review of fix round FD, item 2). A tool that changes none of his items gives
    `_CHANGES_NONE`."""

    description: str
    fields: type[F]
    carry_out: Callable[[Asker, F], object]
    """Returns what the answer's JSON is made of."""
    changes: Callable[[F], frozenset[str]]
    """The items of his a call with these fields changes, creates, sends or removes, each named as
    its kind and ID, such as `message:` and the message's ID."""


def _CHANGES_NONE(_: object) -> frozenset[str]:  # noqa: N802 - named as the constant it stands for.
    """For a tool that changes none of his items: it reads, or works only in the working folder or
    on the core's own work."""
    return frozenset()


_RUNS_COUNTED = 64
"""How many of the latest settings' runs keep their count of the items changed under them. Nothing
tells `Tools` that a run has ended, since a run's end (`chains.runs.Run.end`) is not yet joined to
it, so an older run is taken to be long over by the time 64 newer ones have counted. A request's
count is kept instead until no call can come under it (`Tools._let_go_ended`)."""

_LIVE = frozenset({JobState.QUEUED, JobState.RUNNING, JobState.HELD})
"""The states of a job whose session may still call a tool, a held one once it is queued again."""


@dataclass(frozen=True)
class _Counted:
    """What the calls under one request or one setting's run have named to change."""

    items: frozenset[str]
    """Each named as its kind and ID, such as `message:` and the message's ID."""


_NONE_COUNTED = _Counted(frozenset())


_NO_TIME = Period(datetime(2000, 1, 1, tzinfo=UTC), datetime(2000, 1, 1, tzinfo=UTC))
"""A period from a time up to that same time, left out, which holds no time, so that a look-up
given it finds no entry but still says whom it covered (`Tools._addresses`)."""

_IS_SUCH_WORK = NotDone(Reason.NO_PERMISSION, "This session is itself such work, and hands none on.")
_NO_WORDS_TO_HAND_ON = NotDone(
    Reason.NO_WORDS, "There are no words of his in this session to hand on."
)


class Tools:
    """Made once, at the core's start. Safe to use from several threads."""

    def __init__(
        self,
        *,
        requests: Requests,
        files: WorkFolder,
        jobs: Jobs,
        records: Records,
        summarise: SummariseMail | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        settings: SettingOffers | None = None,
        settings_read: NamedValues | None = None,
        drafting: Drafting | None = None,
        mailbox: str = "",
        well_known_folders: FolderIds | None = None,
    ) -> None:
        """Without `settings` the offer tools, `settings_offer` and `settings_offer_named`, and the
        read tool, `settings_read`, are not offered. `settings_read` is the core's settings
        reader, from which many-items R-93's number is read; with none, its first default is.
        `mailbox` is his own address, whose junk mail settings `mail_block_sender` changes; with
        none, that tool answers that no sender was blocked."""
        self._requests = requests
        self._mailbox = mailbox
        self._settings_read = FirstDefaults() if settings_read is None else settings_read
        self._counts: OrderedDict[tuple[str, str], _Counted] = OrderedDict()
        """For each request a call can still come under, and each of the latest settings' runs,
        what its calls have named to change, the one counted last at the end."""
        self._counts_lock = threading.Lock()
        self._files = files
        self._jobs = jobs
        self._records = records
        self._clock = clock
        self._settings = settings
        self._folders = NoFolderIds() if well_known_folders is None else well_known_folders
        self._offers: dict[str, _Offer[Any]] = {
            "mail_list_folder": _Offer(
                "Lists the messages in one of his mail folders, the newest first: at most the newest 100, or"
                " fewer where they would not fit one answer. `more` counts the older ones left out;"
                " find those with mail_search_messages and `before`." + mail.FROM_OTHERS,
                _ListFolderFields,
                lambda asker, given: self._request(ListFolder(given.folder), asker),
                _CHANGES_NONE,
            ),
            "mail_send_draft": _Offer(
                "Sends one of the drafts in his mailbox's Drafts folder, never one of his kept"
                " drafts, which draft_send sends. It is held until he approves it at a prompt code"
                " shows him.",
                _SendDraftFields,
                lambda asker, given: self._request(SendDraft(given.draft), asker),
                # A send counts as the message it sends (R-93's "change, create, send or remove").
                lambda given: frozenset({f"message:{given.draft}"}),
            ),
            "work_start": _Offer(
                "Hands the work his latest message asks for to a background session, which gets his"
                " own words. Use it for work that needs more than an answer.",
                _NoFields,
                lambda asker, _: self._start_work(asker),
                _CHANGES_NONE,
            ),
            "work_status": _Offer(
                "Tells how each piece of work handed to a background session stands.",
                _NoFields,
                lambda _asker, _: self._work_status(),
                _CHANGES_NONE,
            ),
            "files_read": _Offer(
                "Reads a text file of the working folder.",
                _PathFields,
                lambda _, given: {"text": self._files.read(given.path)},
                _CHANGES_NONE,
            ),
            "files_write": _Offer(
                "Writes a text file in the working folder, in place of any there is.",
                _WriteFields,
                lambda _, given: self._write(given),
                _CHANGES_NONE,
            ),
            "files_list": _Offer(
                "Lists the names in one folder of the working folder, a folder's with a slash.",
                _FolderFields,
                lambda _, given: {"names": self._files.list(given.path)},
                _CHANGES_NONE,
            ),
            "files_search": _Offer(
                "Finds the lines that hold a text, in every text file of the working folder.",
                _SearchFields,
                lambda _, given: {"found": self._files.search(given.text)},
                _CHANGES_NONE,
            ),
            **{tool.name: self._calendar_offer(tool) for tool in calendar_tools(_Fields)},
            **{tool.name: self._contacts_offer(tool) for tool in contacts_tools(_Fields)},
            **{tool.name: self._account_offer(tool) for tool in account_tools(_Fields)},
            **{
                tool.name: self._mail_offer(tool)
                for tool in mail_tools(_Fields)
            },
            "records_look_up": _Offer(
                "Finds what his records hold that matches: items with their happenings and people,"
                " and what the search covered and what the records do not hold. Tell him every"
                " entry it gives." + _NOT_HELD,
                _QueryFields,
                lambda _, given: self._look_up(given),
                _CHANGES_NONE,
            ),
            "records_count": _Offer(
                "Counts the distinct items his records hold that match, in each part of a breakdown"
                " by a field, person, detail or kind and by span of time. Tell him every number it"
                " gives, with what the count covered." + _NOT_HELD,
                _CountFields,
                lambda _, given: self._count(given),
                _CHANGES_NONE,
            ),
            "records_find_person": _Offer(
                "Finds the people his records hold that a name, an email address or a phone number"
                " names, each with an ID. Pass a bare name, email address or phone number, with"
                " nothing else: every word of a name must match. Where it finds one, give that ID"
                " to records_who_is; where several, ask him which he means. Where none, no person"
                " held matches the words as they were read, which the answer gives: where they"
                " carried more than a bare name, address or number, try again with the bare name;"
                " else tell him no person held matches them, and how they were read.",
                _FindPersonFields,
                lambda _, given: self._find_person(given),
                _CHANGES_NONE,
            ),
            "records_who_is": _Offer(
                "Tells what his mail, calendar and contacts show of one person: the contact card,"
                " the details held, the first and last mail, the last contact and the meetings, each"
                " with what was searched. Mail and meetings from unverified senders are left out."
                " Tell him every entry it gives.",
                _WhoIsFields,
                lambda _, given: self._who_is(given),
                _CHANGES_NONE,
            ),
            **({} if summarise is None else {"mail_summarise": self._summary_offer(summarise)}),
            **({} if drafting is None else self._draft_offers(drafting)),
        }
        if settings is not None:
            self._offers["settings_offer"] = _Offer(
                "Offers him a setting for how a kind of work is done, built from what he said of"
                " later work. It changes nothing: he confirms or refuses it at a prompt. Give only"
                " what his words carry; a field left out stays as the setting stands. Where no"
                " field carries what he said, offer nothing." + _NO_END,
                _OfferFields,
                lambda _, given: self._offer_setting(settings, given),
                _CHANGES_NONE,  # It opens a prompt; none of his items change until he confirms.
            )
            self._offers["settings_offer_named"] = _Offer(
                "Offers him a new value for one of his named values, such as the set word, the"
                " refusing word or a time, from what he said. It changes nothing: he confirms or"
                " refuses it at a prompt. Give the value his words carry, of the kind the named"
                " value holds; where his words carry none, offer nothing." + _NO_END,
                _NamedOfferFields,
                lambda _, given: self._offer_named(settings, given),
                _CHANGES_NONE,  # As `settings_offer`'s.
            )
            self._offers["settings_read"] = _Offer(
                "Tells what one of his settings says, in the sentences his dashboard shows, which"
                " he is shown under this call word for word. Use it whenever he asks what a setting"
                " does; your own words may stand beside those sentences, never in their place.",
                _SettingReadFields,
                lambda _, given: self._read_setting(settings, given),
                _CHANGES_NONE,
            )
        self.offered = tuple(
            Tool(name, offer.description, json.loads(_schema_text(offer.fields)))
            for name, offer in self._offers.items()
        )

    def call(self, session: str, name: str, arguments: Mapping[str, object]) -> ToolAnswer:
        """Never raises, because a session must be told whether a change may have been made."""
        asker = self._asker(session)
        offer = self._offers.get(name)
        try:
            if offer is None:
                raise _Attempt("There is no such tool.", "It named a tool the product does not have.")
            given = _read(offer.fields, arguments)
            self._count_changed(asker, offer.changes(given))
            answer = offer.carry_out(asker, given)
            once_given = answer.keep if isinstance(answer, _Given) else None
            text = _text(answer.answer if isinstance(answer, _Given) else answer)
            if len(text.encode("utf-16-le", "surrogatepass")) // 2 > LONGEST_ANSWER:
                raise _Failed("It was carried out, but its answer is too long to give here.")
        except _Failed as failed:
            if isinstance(failed, _Attempt):
                self._record(asker, "a tool" if offer is None else f"the tool {name}", failed.why)
            return _failure(str(failed))
        except Refused as refused:
            self._record(asker, f"the tool {name}", "The working folder refuses the path it gave.")
            return _failure(str(refused))
        except UnicodeError:
            return _failure("The file is not text.")
        except OSError as error:
            # Not the error's own text, which names where the working folder is.
            return _failure(f"The file or folder cannot be used: {error.strerror}.")
        except Exception:
            _log.exception("the tool %s failed in a way that was not foreseen", name)
            return _failure(
                "It failed in a way that was not foreseen. It may have happened, so do not try it again."
            )
        if once_given is not None:
            try:
                once_given()
            except Exception:  # The next look gives the same changes again, which loses nothing.
                _log.exception("the tool %s gave its answer but could not keep what follows it", name)
        return ToolAnswer(text, failed=False)

    def _asker(self, session: str) -> Asker:
        """A background session acts for the words or the setting's run its job is bound to, any other
        on his latest words in it."""
        work = self._jobs.work_of(session)
        if isinstance(work, ChainJob):
            return Asker(setting=work.setting, setting_run=work.setting_run, session=session)
        if isinstance(work, RequestJob):
            return Asker(request=work.request, session=session)
        return Asker(request=self._requests.latest_request(session), session=session)

    def _request(self, request: Request, asker: Asker) -> object:
        return _told(self._requests.carry_out(request, asker))

    def _calendar_offer(self, tool: CalendarTool[_Fields]) -> _Offer[_Fields]:
        return _Offer(
            tool.description,
            tool.fields,
            lambda asker, given: self._request(tool.request(given), asker),
            lambda given: calendar.items_changed(tool.request(given)),
        )

    def _mail_offer(self, tool: MailTool[_Fields]) -> _Offer[_Fields]:
        return _Offer(
            tool.description,
            tool.fields,
            lambda asker, given: self._request(self._with_mailbox(tool.request(given)), asker),
            lambda given: mail.items_changed(tool.name, given),
        )

    def _with_mailbox(self, request: MailRequest) -> MailRequest:
        """A block of a sender changes the junk mail settings of his own mailbox, which no model
        names."""
        if isinstance(request, BlockSender):
            return replace(request, mailbox=self._mailbox)
        return request

    def _count_changed(self, asker: Asker, items: frozenset[str]) -> None:
        """Many-items R-93 across one request's calls (meta's ruling of 2026-12-22, and its review
        of that day, items 1, 8 and 9): a call of any tool that changes, creates, sends or removes
        items of his, in whatever part of his account it acts, that would bring the items his
        request's calls have named past its number is refused, since `confirm_group` cannot yet
        ask his one confirmation. A setting's run is counted in the same way, by its ID, as `confirm_group`
        takes a run's ID. An item counts once it is named, whatever the call's answer, so a call
        cut short cannot reopen room.

        One message named under two forms of its ID counts as two items: the mail tools give
        Graph's ordinary IDs and the records' lookup gives immutable ones, and nothing here can
        tell that two IDs name one message. That refuses sooner, never later."""
        if asker.request:
            counted = ("request", asker.request)
        elif asker.setting_run:
            counted = ("run", asker.setting_run)
        else:
            return
        if not items:
            return
        most = at_once(self._settings_read)
        with self._counts_lock:
            self._let_go_ended()
            before = self._counts.pop(counted, _NONE_COUNTED)
            named = before.items | items
            if len(named) > most:
                if before.items:
                    self._counts[counted] = before
                raise _Failed(_too_many(most, counted[0], len(before.items)))
            self._counts[counted] = _Counted(named)
            runs = [key for key in self._counts if key[0] == "run"]
            for key in runs[: max(0, len(runs) - _RUNS_COUNTED)]:
                del self._counts[key]

    def _let_go_ended(self) -> None:
        """Drops the count of each request no call can come under any more: one that is no
        session's latest words of his, whether or not that session made a counted call, and that no
        job still queued, running or held is bound to. A foreground session acts on its latest
        words, and a background one on its job's (`_asker`), so neither can act on it again (meta's
        review of fix round FD, item 1). Called holding `_counts_lock`."""
        live = {job.request for job in self._jobs.all() if job.state in _LIVE}
        for key in list(self._counts):
            kind, request = key
            if kind == "request" and request not in live and not self._requests.is_latest(request):
                del self._counts[key]

    def _contacts_offer(self, tool: ContactsTool[_Fields]) -> _Offer[_Fields]:
        def carry_out(asker: Asker, given: _Fields) -> object:
            try:
                request = tool.request(given)
            except PRODUCT_ERRORS as error:
                return _told(answer_to(error))
            return self._request(request, asker)

        def changes(given: _Fields) -> frozenset[str]:
            try:
                return contacts.items_changed(tool.request(given))
            except PRODUCT_ERRORS:
                return frozenset()  # `carry_out` answers with the fault and changes nothing.

        return _Offer(tool.description, tool.fields, carry_out, changes)

    def _account_offer(self, tool: AccountTool[_Fields]) -> _Offer[_Fields]:
        return _Offer(
            tool.description,
            tool.fields,
            lambda asker, given: self._request(tool.request(given), asker),
            lambda given: account.items_changed(tool.request(given)),
        )

    def _start_work(self, asker: Asker) -> object:
        if asker.session is not None and self._jobs.work_of(asker.session) is not None:
            return _told(_IS_SUCH_WORK)
        words = None if asker.request is None else self._requests.words_of(asker.request)
        if asker.request is None or words is None:
            return _told(_NO_WORDS_TO_HAND_ON)
        return _job(self._jobs.start(RequestJob(asker.request, words)))

    def _work_status(self) -> object:
        """What the last stop ended or dropped comes first, then every job since the core's start."""
        return [
            *(_left(work) for work in self._jobs.ended_by_last_stop()),
            *(_job(job) for job in self._jobs.all()),
        ]

    def _summary_offer(self, summarise: SummariseMail) -> _Offer[_SummariseFields]:
        return _Offer(
            "Hands a summary of the mail his latest message names to a background session, which"
            " gets his own words and the mail. Name the mail by folder, sender, period or several of"
            " these. Give a sender as people, by the IDs records_find_person gave, never as an"
            " address: find each person his words name first, by name, address or number. Where a"
            " name fits more than one person, ask him which he means; where it fits none, tell him"
            " so. Do not call this tool until each is settled.",
            _SummariseFields,
            lambda asker, given: self._start_summary(summarise, asker, given),
            _CHANGES_NONE,
        )

    def _start_summary(
        self, summarise: SummariseMail, asker: Asker, given: _SummariseFields
    ) -> object:
        if asker.session is not None and self._jobs.work_of(asker.session) is not None:
            return _told(_IS_SUCH_WORK)
        words = None if asker.request is None else self._requests.words_of(asker.request)
        if words is None:
            return _told(_NO_WORDS_TO_HAND_ON)
        # A request has one job, so where it has one already no mail is read for another. A chain
        # step's own job, such as a draft's, is never that job.
        for job in self._jobs.all():
            if job.request == asker.request and not _own_job(job):
                return _job(job)
        senders = () if given.people is None else self._addresses(given.people)
        try:
            made = summarise(
                words=words,
                asked_by=asker,
                folder=given.folder,
                senders=senders,
                after=given.after,
                before=given.before,
            )
        except PRODUCT_ERRORS as error:
            return _told(answer_to(error))
        if isinstance(made, Job):
            return _job(made)
        return _told(NotDone(made.reason, made.text))

    def _draft_offers(self, drafting: Drafting) -> dict[str, _Offer[Any]]:
        """Chain `draft_message`, step 5: the write and revise tools start their part in a thread of
        the core's and answer at once, so the waiting session stays free for him (dashboard CH-9);
        the send tool answers with what the send answered."""
        runs = drafting.runs

        def write(asker: Asker, given: _DraftWriteFields) -> object:
            names = tuple((each.name, each.address) for each in given.people)
            return self._start_draft(
                drafting,
                asker,
                "draft_write",
                lambda words: runs.write(
                    words=words,
                    asked_by=asker,
                    names=names,
                    message=given.message,
                    kind=given.kind,
                ),
            )

        def revise(asker: Asker, given: _DraftReviseFields) -> object:
            names = tuple((each.name, each.address) for each in given.people)
            removes = tuple(given.removes)
            return self._start_draft(
                drafting,
                asker,
                "draft_revise",
                lambda words: runs.revise(
                    number=given.entry,
                    words=words,
                    asked_by=asker,
                    names=names,
                    removes=removes,
                ),
            )

        return {
            "draft_write": _Offer(
                "Hands the draft his latest message asks for to a background session, which gets"
                " his own words, and answers at once. Give each person his words name with their"
                " address, and, for a reply, a reply to all or a forward, the message and the kind."
                " The draft shows in his prepared work when it is written, and draft_list then"
                " gives its number.",
                _DraftWriteFields,
                write,
                _CHANGES_NONE,  # The draft is kept in his prepared work, not in his mailbox.
            ),
            "draft_revise": _Offer(
                "Hands a change his latest message directs to one of his drafts, by its number in"
                " his prepared work, which draft_list gives, to a background session, and answers"
                " at once. Words that give what one of its unfilled places asks for are such a"
                " change, whether or not he says to put them in. In people, give each person the"
                " change adds or moves between To, Cc and"
                " Bcc, with their address; in removes, the address of each person it takes off;"
                " each including one his"
                ' words give only by role, such as "the blind copy" or "the sender". A revision'
                " that drops or moves a recipient given in neither, drops one given in people or"
                " keeps one given in removes is refused, as is a change whose removes gives an"
                " address that is not on the draft.",
                _DraftReviseFields,
                revise,
                _CHANGES_NONE,
            ),
            "draft_list": _Offer(
                "Lists his kept drafts, oldest first, each with its number in his prepared work,"
                " whether it is ready to send or has places he has not filled, and its subject and"
                " recipients; for a draft with places he has not filled, the words of each such"
                " place. Use it to find the number of the draft his words name, such as the one"
                " just written; where they fit more than one, ask him which he means. His kept"
                " drafts are in his prepared work, not in his mailbox: mail_list_folder,"
                " mail_search_messages and mail_send_draft do not reach them.",
                _NoFields,
                lambda _asker, _: [_kept(each) for each in runs.kept()],
                _CHANGES_NONE,
            ),
            "draft_send": _Offer(
                "Sends one of his drafts, by its number in his prepared work, which draft_list"
                " gives. It is held until he approves it at a prompt code shows him; a draft with a"
                " place he has not filled is refused.",
                _EntryFields,
                lambda asker, given: self._send_draft(runs, asker, given.entry),
                # A send counts as the message it sends (R-93), named by the prepared entry, since
                # the message has no ID of his until the send makes it.
                lambda given: frozenset({f"prepared:{given.entry}"}),
            ),
        }

    def _start_draft(
        self, drafting: Drafting, asker: Asker, tool: str, run: Callable[[str], None]
    ) -> object:
        """Refuses as `work.start` does, since the part starts a background session."""
        if asker.session is not None and self._jobs.work_of(asker.session) is not None:
            return _told(_IS_SUCH_WORK)
        words = None if asker.request is None else self._requests.words_of(asker.request)
        if words is None:
            return _told(_NO_WORDS_TO_HAND_ON)

        def part() -> None:
            try:
                run(words)
            except DraftNotMade as not_made:
                _tell(drafting, str(not_made))
            except Exception:
                _log.exception("the tool %s's part failed in a way that was not foreseen", tool)
                _tell(drafting, _NOT_FORESEEN_DRAFT)

        if not drafting.start(part):
            return _told(_STOPPING)
        return {
            "started": tool,
            "text": "A background session is at work on the draft. It shows in his prepared work"
            " once done; if it cannot be done, he is told why.",
        }

    def _send_draft(self, runs: DraftRuns, asker: Asker, number: int) -> object:
        if asker.request is None:
            return _told(NotDone(Reason.NO_WORDS, "No words of his ask for this, so it was not done."))
        answer = runs.send(number=number, asked_by=asker)
        if isinstance(answer, Unfilled):
            labels = "; ".join(answer.labels)
            return _told(
                NotDone(
                    Reason.NOT_FOUND_OR_INVALID,
                    f"The draft has places he has not filled: {labels}. Nothing was sent and no"
                    " approval was offered; each place is filled first, on the dashboard or by his"
                    " words through draft_revise.",
                )
            )
        return _told(answer)

    def _addresses(self, people: list[int]) -> tuple[Span, ...]:
        """Every email address each person held, each with the times the records make that person
        its one holder, by the records' own widening, the one a records look-up makes of its people
        (lookups R-73; meta's review of `lane-k/e65-read-arrival` at 04f50d55, item 1). The records
        give it only as what a look-up covered, so the look-up is given a period that holds no time
        and finds no entry. A person the records hold no email address for, as for an ID they do
        not hold, is refused, and so is one who held each address only while another person did,
        and no mail is read (chain extension 2a)."""
        found = self._records.look_up(Query(people=tuple(people), period=_NO_TIME))
        if not isinstance(found, Found):
            raise _Failed(_unanswered(found))
        covered = {person.person: person for person in found.covered.people}
        widened: dict[int, tuple[Span, ...]] = {}
        for person in people:
            each = covered.get(person)
            if each is None or not any(span.kind is AddressKind.EMAIL for span in each.held):
                raise _Failed(
                    f"The records hold no person {person} with an email address, so no mail was"
                    " read. Find each person his words name with records_find_person, and where it"
                    " finds none, tell him so."
                )
            widened[person] = tuple(span for span in each.holds if span.kind is AddressKind.EMAIL)
            if not widened[person]:
                raise _Failed(
                    f"The records give person {person} no email address as their own at any time:"
                    " each they held was another person's then. So no mail was read. Tell him so."
                )
        return tuple(span for person in people for span in widened[person])

    def _look_up(self, given: _QueryFields) -> object:
        query = folders_by_id(given.query(), self._folders)
        if isinstance(query, FolderUnread):
            raise _Failed(query.why)
        found = self._records.look_up(query)
        if not isinstance(found, Found):
            raise _Failed(_unanswered(found))
        names = folder_names(self._folders)
        return {"answer": _described(self._records.describe(found, names))}

    def _count(self, given: _CountFields) -> object:
        count = given.count()
        query = folders_by_id(count.query, self._folders)
        if isinstance(query, FolderUnread):
            raise _Failed(query.why)
        count = replace(count, query=query)
        counted = self._records.count(count)
        if isinstance(counted, Refusal | Unreadable):
            raise _Failed(_unanswered(counted))
        names = folder_names(self._folders)
        return {"answer": _described(self._records.describe_count(count, counted, names))}

    def _offer_setting(self, settings: SettingOffers, given: _OfferFields) -> object:
        """Builds the change from the setting as it stands and the fields given, and hands it to
        `offer_setting` (settings R-168). The setting's action and whether it is gated name the
        kind of work, so they are the row's and no field of the tool."""
        current = settings.current(given.setting) or _first_default(given.setting)
        try:
            change = _offer_change(given, current, self._clock())
        except _NoPart as missing:
            raise _Failed(str(missing)) from None
        if isinstance(change, ScopeRefused):
            return {"answer": "not offered", "reason": str(change)}
        match settings.offer(change):
            case OfferMade(prompt=prompt):
                return {"answer": "offered", "prompt": prompt}
            case OfferRefused(reason=reason):
                return {"answer": "not offered", "reason": reason}

    def _read_setting(self, settings: SettingOffers, given: _SettingReadFields) -> object:
        """The setting as it stands, the stored one or else its first default, in the sentences
        `settings.sentences` builds, with no model, as the dashboard shows them; the `PostToolUse`
        hook shows him `sentences` word for word (dashboard R-234; `dashboard-edge.md`, "Code's
        text in the chat"). An unknown ID fails with the settings named."""
        current = settings.current(given.setting) or _first_default(given.setting)
        said = setting_text(sentences(current))
        return {"answer": "setting", "setting": current.id, "sentences": said}

    def _offer_named(self, settings: SettingOffers, given: _NamedOfferFields) -> object:
        """Builds the change from the named value as it stands, the stored one or else its first
        default, with only its value changed, and hands it to `offer_setting`. An unknown ID, or a
        value of a kind the named value does not hold, is not offered, with why."""
        current = settings.named(given.named_value) or _first_named(given.named_value)
        if current is None:
            ids = ", ".join(each.id for each in load_named_values())
            reason = f"There is no named value {given.named_value}. The named values are: {ids}."
            return {"answer": "not offered", "reason": reason}
        value: NamedValueType = (
            tuple(given.value) if isinstance(given.value, list) else given.value
        )
        if type(value) is not type(current.value):
            reason = (
                f"{current.id} holds {_KINDS[type(current.value)]}, so"
                f" {_KINDS[type(value)]} cannot be offered for it."
            )
            return {"answer": "not offered", "reason": reason}
        unheld = _unheld(value)
        if unheld is not None:
            return {"answer": "not offered", "reason": unheld}
        if settings.named(given.named_value) is None and value == current.value:
            # Its first default stands, so the offer would change nothing (the review of W12 T1,
            # fault 2); `offer_setting` checks this only against a stored value.
            return {"answer": "not offered", "reason": "the setting already stands so"}
        change = replace(current, source=Source(SourceKind.HIM, at=self._clock()), value=value)
        match settings.offer(change):
            case OfferMade(prompt=prompt):
                return {"answer": "offered", "prompt": prompt}
            case OfferRefused(reason=reason):
                return {"answer": "not offered", "reason": reason}

    def _find_person(self, given: _FindPersonFields) -> object:
        """Step 4, `person_state`: one person, several or none, with the IDs and the text the
        session words its answer or its question to him from (extension 4a)."""
        found = self._records.find_people(given.words)
        if isinstance(found, Unreadable):
            raise _Failed(found.why)
        state = {0: "none", 1: "one"}.get(len(found), "several")
        return {
            "state": state,
            "people": [each.person for each in found],
            "answer": self._records.describe_people(given.words, found),
        }

    def _who_is(self, given: _WhoIsFields) -> object:
        who = self._records.who_is(given.person, self._clock())
        if who is None:
            raise _Failed(f"The records hold no person {given.person}.")
        if isinstance(who, Refusal | Unreadable):
            raise _Failed(_unanswered(who))
        return {"answer": _described(self._records.describe_who(who))}

    def _write(self, given: _WriteFields) -> object:
        self._files.write(given.path, given.text)
        return {"written": True}

    def _record(self, asker: Asker, action: str, why: str) -> None:
        entry = WorkEntry(
            time=self._clock(),
            action=action,
            approved_by=NONE_NEEDED,
            request=asker.request,
            session=asker.session,
        )
        self._records.add_not_done(entry, why)


def _first_default(setting_id: str) -> Setting:
    for first in load_settings():
        if first.id == setting_id:
            return first
    ids = ", ".join(first.id for first in load_settings())
    raise _Failed(f"There is no setting {setting_id}. The settings are: {ids}.")


def _first_named(value_id: str) -> NamedValue | None:
    return next((each for each in load_named_values() if each.id == value_id), None)


def _unheld(value: NamedValueType) -> str | None:
    """Why no named value holds `value`, or None: each whole number is a count, a time in seconds
    or a percent, so none is negative, and no word or list item is blank, as the dashboard's
    `named_change._word` refuses (the review of W12 T1, fault 1)."""
    if type(value) is int and value < 0:
        return "A named value's number cannot be negative."
    words = value if isinstance(value, tuple) else (value,) if isinstance(value, str) else ()
    if any(not word.strip() for word in words):
        return "A named value's word cannot be empty."
    return None


_KINDS: Mapping[type, str] = {
    str: "text",
    int: "a whole number",
    bool: "true or false",
    tuple: "a list of text",
}
"""How the named value offer tool names the kinds a named value holds (`NamedValueType`)."""


def _too_many(most: int, under: str, earlier: int) -> str:
    """What the session is told where a call would bring the items changed under a request or a
    run past many-items R-93's number, with how many items its earlier calls asked to change, so
    that he is told it. Those calls may have been refused, held or failed, so it says nothing of
    what became of the items (meta's review of fix round FD, item 3)."""
    whose = "his request" if under == "request" else "this setting's run"
    if earlier == 0:
        done = f"No earlier call under {whose} has asked to change any item."
    else:
        items = "1 item" if earlier == 1 else f"{earlier} items"
        done = (
            f"Earlier calls under {whose} have asked to change {items}; their answers said what became"
            " of each, and this undoes none of it."
        )
    limit = "1 item" if most == 1 else f"{most} items"
    return (
        f"This would change more than {limit} under {whose}, which needs his one"
        f" confirmation, and that cannot be asked for yet, so it was not done. {done} Tell him so,"
        " and do not change the rest in parts."
    )


def _read[F: _Fields](fields: type[F], arguments: Mapping[str, object]) -> F:
    try:
        return fields.model_validate(arguments)
    except ValidationError as error:
        faults = error.errors(include_url=False, include_input=False)
    told = "; ".join(f"{'.'.join(map(str, fault['loc']))}: {fault['msg']}" for fault in faults)
    if any(fault["type"] == "extra_forbidden" for fault in faults):
        raise _Attempt(told, "It gave a field the tool does not have.")
    raise _Failed(told)


@dataclass(frozen=True)
class _Given:
    """A tool's answer with the step that runs only once the answer has been given whole."""

    answer: object
    keep: Callable[[], None]


def _told(answer: Answer) -> object:
    """An answer's note, such as the messages a filing left in Deleted Items, is told as `"text"`
    beside the rest, as E4.3 tells an already-done answer's; an answer with no note has none."""
    match answer:
        case Done(result=OnceGiven(result=result, keep=keep), note=note):
            return _Given(_with_note({"answer": "done", "result": _shown(result)}, note), keep)
        case Done(result=result, note=note):
            return _with_note({"answer": "done", "result": _shown(result)}, note)
        case AlreadyDone(when=when, result=None, note=note):
            return _with_note({"answer": "already done", "when": when}, note)
        case AlreadyDone(when=when, result=result, note=note):
            # What the work gave, such as the path of the file C22 saved (E9.2 F11).
            told = {"answer": "already done", "when": when, "result": _shown(result)}
            return _with_note(told, note)
        case Waiting(prompt=prompt, changed=changed, note=note):
            return _with_note({"answer": "waiting", "prompt": prompt, "changed": changed}, note)
        case NotDone(reason=reason, text=text):
            return {"answer": "not done", "reason": reason, "text": text}
        case MayHaveHappened(text=text):
            return {"answer": "outcome unknown", "text": text}


def _shown(result: object) -> object:
    """A list's messages without `headers`: no tool's read asks for them (`ListFolder`'s,
    `SearchMessages`', `ListMessages`' and `GetConversation`'s calls take no `with_headers`, nor do
    the change reads' and the archive read's, whose messages are left without them too), and an
    empty list would read as a message that has none, where an absent key says none was read (FJ).
    A tool whose read asks for headers must give them here, an empty list included, for a message
    that has none (T103)."""
    if isinstance(result, Listed | Searched | Conversation):
        messages = [_unread(message) for message in result.messages]
        return {**to_jsonable_python(result), "messages": messages}
    if isinstance(result, MessagesChanged):
        changes = [_unread(change) for change in result.changes]
        return {**to_jsonable_python(result), "changes": changes}
    if isinstance(result, ArchivePlace):
        messages = [_unread(message) for message in result.messages]
        return {**to_jsonable_python(result), "messages": messages}
    if isinstance(result, ArchivedRead):
        return {**to_jsonable_python(result), "message": _unread(result.message)}
    if isinstance(result, ReadMessage):
        shown: dict[str, object] = to_jsonable_python(result)
        del shown["names"]
        return shown
    return result


def _unread(message: ListedMessage | MessageChange) -> dict[str, object]:
    """The message without `headers` (`_shown`) and without `names`, the display names, which the
    session is not given (`reading.seen_listed`)."""
    shown: dict[str, object] = to_jsonable_python(message)
    del shown["headers"]
    del shown["names"]
    return shown


def _with_note(told: dict[str, object], note: str | None) -> dict[str, object]:
    return told if note is None else {**told, "text": note}


def _unanswered(result: Refusal | Unreadable) -> str:
    """What the session tells him where the records give no answer (chain extension 4a)."""
    match result:
        case Refusal(why=why):
            # Not the name, which may be a kind as the session sent it; the why names it quoted.
            return f"The records cannot answer this query: {why}."
        case Unreadable(why=why):
            return why


def _described(text: str | Unreadable) -> str:
    if isinstance(text, Unreadable):
        raise _Failed(text.why)
    return text


def _job(job: Job) -> object:
    """A chain's job holds no words of his, and is named by its chain."""
    if isinstance(job.work, ChainJob):
        return {
            "job": job.number,
            "chain": job.work.chain,
            "words": None,
            "state": job.state,
            "said": job.said,
        }
    return {"job": job.number, "words": job.words, "state": job.state, "said": job.said}


_LEFT_STATES = {WHY_NEVER_STARTED: JobState.DROPPED, WHY_REFUSED: JobState.REFUSED}


def _left(work: Work) -> object:
    """A job a stop ended or dropped, as its work entry holds it. It has no job number, since the
    numbers begin again at each start, and none of his words, since the records hold no text."""
    return {
        "before_restart": True,
        "action": work.entry.action,
        "words": None,
        "request": work.entry.request,
        "state": _LEFT_STATES.get(work.why or "", JobState.FAILED),
        "why": work.why,
        "at": work.entry.time,
    }


def _text(answer: object) -> str:
    return json.dumps(to_jsonable_python(answer), ensure_ascii=False)


def _failure(told: str) -> ToolAnswer:
    return ToolAnswer(_text({"text": told}), failed=True)


def _kept(draft: KeptDraft) -> dict[str, object]:
    return {
        "entry": draft.entry,
        "state": "ready" if draft.ready else "needs_filling",
        "kind": draft.kind or "new",
        "text": draft.marked,
    }


def _tell(drafting: Drafting, told: str) -> None:
    """A channel that fails is logged, since the part has ended either way."""
    try:
        drafting.tell_him(told)
    except Exception:
        _log.exception("he could not be told that a draft was not made")


def _own_job(job: Job) -> bool:
    """Whether a chain step started the job as one of its own (`RequestJob.own_job`)."""
    return isinstance(job.work, RequestJob) and job.work.own_job
