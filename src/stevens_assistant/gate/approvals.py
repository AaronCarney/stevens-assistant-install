"""His approvals: each gated call is matched to one, or put to him in a prompt (Stevens project,
`docs/areas/approvals/design/gate.md`).

Every change is committed to the gate's store before the step that depends on it, so that a restart
finds where each call stood.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from base64 import b64decode, b64encode
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Literal, Protocol, Self, SupportsIndex, cast, overload

from stevens_assistant import deciding, settings
from stevens_assistant.calls import Attachment, Call, Effect, Hidden, Route
from stevens_assistant.gate import held
from stevens_assistant.gate.digest import approval_digest, digest
from stevens_assistant.gate.groups import (
    GroupAnswer,
    GroupWaiting,
    Left,
    Line,
    NoGroup,
    Numbers,
    Scope,
    build_group_prompt,
    count_items,
    group_from_text,
    group_needed,
    group_to_text,
    line_from_text,
    line_to_text,
)
from stevens_assistant.gate.prompts import (
    Field,
    HeadsUp,
    Prompt,
    PromptKind,
    PromptNotBuilt,
    Text,
    build_prompt,
    build_setting_prompt,
    build_update_prompt,
    group_fields,
    heads_up_name,
    heads_ups_turned_off,
    may_forward_a_lone_event,
    shown_fields,
)
from stevens_assistant.gate.reached import (
    CALENDAR,
    Untold,
    calendar_reached,
    moves_one_message,
    removes_access,
)
from stevens_assistant.gate.rows import is_gated, row_of
from stevens_assistant.m365.errors import NoPermission
from stevens_assistant.records import (
    NONE_NEEDED,
    ApprovalEntry,
    Outcome,
    Records,
    Unreadable,
    WorkEntry,
    approval,
)
from stevens_assistant.settings import Current
from stevens_assistant.settings.changes import (
    NeedsConfirmation,
    marked_from_text,
    marked_to_text,
)
from stevens_assistant.settings.records import NamedValue, Setting
from stevens_assistant.settings.records import Route as SettingRoute
from stevens_assistant.settings.update import (
    Member,
    UpdateAsk,
    ask_from_text,
    ask_to_text,
)
from stevens_assistant.store import Change, Row, Store, StoreName, open_store

_log = logging.getLogger(__name__)

GROUPS_ON = False
"""Whether `Gate.confirm_group` may open a group's prompt. Off in 0.1.0: Aaron moved group
confirmation to 0.2 (Stevens project, `docs/plans/overview.md`, the tenth cut of 2026-12-22, and
meta's record of option A beside it). While it is False, `confirm_group` returns `NoGroup` for any
count, so each line goes through `Run.submit` as a single prompt; this is the only place the switch
is read.

The group code behind it (`confirm_group`'s count and prompt, `take_line`, the group's answer
through `on_release`, `hand_back`'s groups and `Runs.release`) is dormant and not accepted by review.
0.2 reviews it in full before turning this on.

A line that asks him though its action is not gated (`Line.asks_him`) is not offered while groups are
off: only the group asks him about such a line, since the single path passes only the call, which
the gate would carry out without asking him (an ungated call with no action) or refuse with
`NoPermission` (one with an action no setting approves). Asking him one item at a time would add an
approval path for ungated calls to `writes` and the gate, the matching 0.2's design gives the group,
and so unreviewed approval code to 0.1.0. Such lines come back in `NoGroup.not_offered`, and the run
lists each not finished, `NotDoneReason.NOT_SHOWN`."""

SCHEMA_VERSION = 6
"""1 before groups (E8.3); lane-d's branch raised it to 3 for the prompts' `shown` column and the
`answers` table (E6.7), and main's to 2 for groups and 3 for the approvals' `prompt` column (E8.3
wave 4, finding 4), apart, so the store that holds all of them is 5. 6: the approvals'
`ended_unknown` column (reviewer's round-8 medium 2 on E4.3b), which a store kept at 5 lacks. A
store of another version is refused when it opens, since old gate stores are remade before 0.1.0
and no migration is written."""

SCHEMA = (
    # Every open prompt, a call's or a group's, so that a group's number comes from the one
    # sequence and `open_prompts` lists it as any prompt. A group's row holds no call: its digest,
    # asker, effect, items and call are null, and the group is in `groups`.
    #
    # A call's prompt is one asker's: the same call asked by another gets a prompt of its own
    # (`_asker`). The `asker` columns of both tables, and the prompts' UNIQUE on digest and asker in
    # place of digest alone, have no migration, as the records store's `fields` column has none: no
    # gate store made before 0.1.0 must survive, because those stores are deleted and the store is
    # built fresh. A store from before groups is refused by its version (`SCHEMA_VERSION`). The
    # approvals' `run` column, added on the same terms, binds an approval to a setting's run where
    # its write is keyed by the run (`_run`). The approvals' `held_by` column, added on the same
    # terms, keeps who asked for the held call an approval of his holds, after that call is dropped
    # (`taken_approval`, `holds_approved`). A call's `shown` is its prompt as it was built when it
    # opened, which is what `open_prompts` lists and an answer records (meta's review of E6.7,
    # faults 10 and 11); a group's is in `groups`. `heads_ups_off` keeps the heads-ups turned off
    # when it opened, which that prompt was built without.
    """CREATE TABLE prompts (
        number INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL DEFAULT 'call' CHECK (kind IN ('call', 'group')),
        digest TEXT,
        asker TEXT,
        effect TEXT,
        items TEXT,
        changed_at TEXT NOT NULL,
        changed INTEGER NOT NULL,
        call TEXT,
        heads_ups_off TEXT,
        shown TEXT,
        UNIQUE (digest, asker),
        CHECK (kind = 'group' OR (digest IS NOT NULL AND asker IS NOT NULL
            AND effect IS NOT NULL AND items IS NOT NULL AND call IS NOT NULL
            AND shown IS NOT NULL)),
        CHECK (kind = 'call' OR (digest IS NULL AND asker IS NULL AND effect IS NULL
            AND items IS NULL AND call IS NULL AND shown IS NULL))
    ) STRICT""",
    # A group, by its prompt's number, kept after its prompt is answered, so that its held lines can
    # be handed back after a restart (group-approval design, Data). `shown` is the prompt in parts
    # as he was shown it, kept only while it is open: once he answers it the records hold it, and
    # the store keeps no words of his items (the lead's review of task A, item 4). `state` is one
    # of `GroupState`; `lapses` and `approved_by` are set when he approves it.
    """CREATE TABLE groups (
        number INTEGER PRIMARY KEY,
        run_id TEXT NOT NULL,
        setting_id TEXT,
        check_name TEXT,
        shown TEXT,
        state TEXT NOT NULL,
        lapses TEXT,
        approved_by TEXT,
        CHECK ((state = 'open') = (shown IS NOT NULL))
    ) STRICT""",
    # Each line held on a group, whole, in the group's order, with its digest with reads, by which
    # `authorise` and `take_line` find it, and its digest without, for the block on a repeat.
    # `state` is one of `LineState`: held until the line is taken or dropped. `line` is kept only
    # while the line may be handed back: it goes when the line is taken or dropped, or its group
    # lapses.
    """CREATE TABLE group_lines (
        group_number INTEGER NOT NULL REFERENCES groups (number),
        place INTEGER NOT NULL,
        digest TEXT NOT NULL,
        call_digest TEXT NOT NULL,
        effect TEXT NOT NULL,
        line TEXT,
        state TEXT NOT NULL,
        CHECK (state = 'held' OR line IS NULL),
        PRIMARY KEY (group_number, place)
    ) STRICT""",
    "CREATE INDEX group_lines_by_digest ON group_lines (digest)",
    """CREATE TABLE approvals (
        number INTEGER PRIMARY KEY AUTOINCREMENT,
        digest TEXT NOT NULL,
        effect TEXT NOT NULL,
        items TEXT NOT NULL,
        approved_by TEXT NOT NULL,
        state TEXT NOT NULL,
        lapses TEXT,
        call TEXT,
        wording TEXT,
        asker TEXT NOT NULL,
        run TEXT,
        held_by TEXT,
        group_number INTEGER REFERENCES groups (number),
        place INTEGER,
        prompt INTEGER,
        ended_unknown INTEGER NOT NULL DEFAULT 0,
        CHECK ((group_number IS NULL) = (place IS NULL))
    ) STRICT""",
    # `ended_unknown` is 1 on an approval in use of a send whose outcome turned unknown in the run
    # that kept it, where `writes` left it in use because the records could not end its work and
    # the prepared store could not keep that it ended unknown, so that the next start does not tell
    # it as cut off (`record_send_unknown`; reviewer's round-8 medium 2 on E4.3b).
    # `prompt` is the number of the single call's prompt his approval answered, so that a stop that
    # names it lapses the approval before a call takes it (many-items R-212; finding 4). NULL for a
    # setting's approval and a group's line, which a stop reaches through the group.
    # A group's approval holds one row here for each gated line, by the group's number and the
    # line's place, with no held call, so that `hand_back` gives it to `release` and not to
    # `carry_out`; `authorise` matches it only once `take_line` has taken its line.
    "CREATE INDEX approvals_by_digest ON approvals (digest)",
    # FR-72's prompts an update brings, each kept until he answers it; `prompt` is its number among
    # the open prompts once it opens, and NULL while no member has yet acted (R-151, R-152).
    """CREATE TABLE update_prompts (
        number INTEGER PRIMARY KEY AUTOINCREMENT,
        digest TEXT NOT NULL UNIQUE,
        ask TEXT NOT NULL,
        prompt INTEGER UNIQUE
    ) STRICT""",
    # Each call held for a kept update prompt, with the member that held it (R-151).
    """CREATE TABLE held_calls (
        number INTEGER PRIMARY KEY AUTOINCREMENT,
        kept INTEGER NOT NULL,
        digest TEXT NOT NULL,
        effect TEXT NOT NULL,
        setting_id TEXT NOT NULL,
        part_id TEXT,
        call TEXT NOT NULL,
        action TEXT NOT NULL,
        UNIQUE (kept, digest)
    ) STRICT""",
    # Each FR-72 prompt he has answered whose answer is not yet finished: his answer is recorded
    # and kept here, with its approval entry, until the handler has run on it and the prompt is
    # removed. A prompt here is no longer open, and is not answered again.
    """CREATE TABLE answers (
        prompt INTEGER PRIMARY KEY,
        effect TEXT NOT NULL,
        items TEXT NOT NULL,
        call TEXT NOT NULL,
        approved INTEGER NOT NULL,
        entry INTEGER NOT NULL
    ) STRICT""",
)
"""`prompts.heads_ups_off` holds the heads-ups turned off when the prompt opened, as a JSON list of
the names his settings give them; NULL reads as none turned off, the first defaults (project
R-248). No store holds a row from before the column: a store made before groups, which is the only
kind that could, is refused by its version (`SCHEMA_VERSION`)."""


class State(StrEnum):
    UNUSED = "unused"
    IN_USE = "in use"
    USED = "used"
    UNKNOWN = "unknown"
    LAPSED = "lapsed"
    WITHDRAWN = "withdrawn"
    """His approval, unused when his stop named its prompt: never handed back, and the held call it
    was handed over on is refused with `WithdrawnByStop` rather than put to him again. It turns
    lapsed once that call has come or ended, at the next start or when the approval would have
    lapsed."""


class GroupState(StrEnum):
    """Where a group stands (group-approval design, Data)."""

    OPEN = "open"
    """Its prompt is open: he has not answered it."""
    APPROVED = "approved"
    """He approved it, it has not lapsed, and some line is still held, for `release` to take."""
    USED = "used"
    """He approved it, and every line was taken or dropped: nothing of it is handed back."""
    REFUSED = "refused"
    """He refused it: every line dropped, none carried out (many-items R-93)."""
    WITHDRAWN = "withdrawn"
    """Withdrawn while its prompt was open, by a stop: every line dropped (many-items R-212)."""
    LAPSED = "lapsed"
    """He approved it, and its approval lapsed with a line still held: nothing more is taken."""


class LineState(StrEnum):
    """Where a line held on a group stands."""

    HELD = "held"
    """Neither taken nor dropped."""
    TAKEN = "taken"
    """`release` took it to submit: it is never handed back, and its call, where gated, may pass
    `authorise` once on the group's approval."""
    DROPPED = "dropped"
    """Dropped by a refusal or a withdrawal: never taken, handed back or authorised."""


_FINISHED = {
    Outcome.DONE: State.USED,
    Outcome.FAILED: State.UNUSED,
    Outcome.UNKNOWN: State.UNKNOWN,
}
"""The state `Gate.finish` leaves an approval in, by its work's outcome: a setting's approval left
unused lapses instead, because it has no lapse time."""


_OUTCOMES = {
    State.USED: Outcome.DONE,
    State.UNUSED: Outcome.FAILED,
    State.LAPSED: Outcome.FAILED,
    State.WITHDRAWN: Outcome.FAILED,
}
"""How work ended, by the state its approval was left in. Any other state leaves it unknown."""


class NoOpenPrompt(LookupError):
    """The prompt was answered or replaced, or never opened."""


class ChoiceNotTaken(ValueError):
    """An approval's choice does not fit the prompt, by one of the kinds below; nothing is changed."""


class ChoiceNeeded(ChoiceNotTaken):
    """An approval names no choice, and the prompt offers more than one."""


class ChoiceNotOffered(ChoiceNotTaken):
    """An approval names a choice the prompt does not offer."""


class ChoiceNotYet(ChoiceNotTaken):
    """An approval names a choice the gate cannot yet carry out: no kind gives it a call for each
    choice until E4.4 and E5.4."""


class RepeatRefused(Exception):
    """This call was made before and its outcome is unknown, so it is never made again (project
    R-127); or it sends a draft whose send is done under another request or unknown under any, so
    the draft is not sent again (meta's merge review of E4.3, writes item 1).

    `told` marks a text written as the full sentence he is told, as `writes` gives for a send;
    `went` marks a draft that went or is set to go, and `when` the time its send was done, where
    the records say. The gate's own refusal sets none of them (meta's review of E4.3's fix round,
    fault 5)."""

    def __init__(
        self, text: str, *, told: bool = False, went: bool = False, when: datetime | None = None
    ) -> None:
        super().__init__(text)
        self.told = told or went
        self.went = went
        self.when = when


UNVERIFIED_MARK = "The message this replies to or forwards is from an unverified sender."
"""The line a send's prompt carries where the message it is made from is marked unverified, or the
records cannot be read for it (arrivals R-120). Fixed, not a heads-up he can turn off: R-120 has
every place the item is shown carry the mark."""


class WithdrawnByStop(Exception):
    """His stop withdrew the approval this held call was handed over on before the call took it, so
    it is not made and he is not asked again (many-items R-212; E8.3 wave 4, finding 4)."""


class HeldCall(tuple[int | None, Call]):
    """One of `Gate.held_calls`: the pair of the prompt's number and the call, and whether its row
    is his approval of the call (`approved`), not an open prompt's, as the start read it, so that
    what is told of it later needs no second read of the open prompts (reviewer's round-13 medium
    2 on E4.3b)."""

    approved: bool

    def __new__(cls, prompt: int | None, call: Call, *, approved: bool) -> Self:
        held = super().__new__(cls, (prompt, call))
        held.approved = approved
        return held

    @overload
    def __getitem__(self, key: Literal[0], /) -> int | None: ...
    @overload
    def __getitem__(self, key: Literal[1], /) -> Call: ...
    @overload
    def __getitem__(self, key: SupportsIndex, /) -> int | None | Call: ...
    @overload
    def __getitem__(self, key: slice, /) -> tuple[int | None | Call, ...]: ...
    # The ignore: pyright wants the tuple's two overloads first, which would hide the two typed
    # by place; each of these is the tuple's own, narrowed, so none breaks the base's.
    def __getitem__(  # pyright: ignore[reportIncompatibleMethodOverride]
        self, key: SupportsIndex | slice, /
    ) -> int | None | Call | tuple[int | None | Call, ...]:
        """The tuple's own, typed by place, so that `requests`' `HeldCall`, which reads the prompt
        at 0 and the call at 1, takes this and no pair of other types or length (reviewer's
        round-15 low 3 on E4.3b)."""
        return super().__getitem__(key)

    def __getnewargs_ex__(self) -> tuple[tuple[int | None, Call], dict[str, bool]]:
        """So that `copy`, `deepcopy` and `pickle` from protocol 2 can make it again: the tuple's
        own arguments would not fit `__new__` (reviewer's round-14 low 1 on E4.3b). The `approved`
        passed here only fills `__new__`'s keyword, which needs one; what the copy keeps is the
        `approved` of its `__dict__`, which `__reduce_ex__` carries and sets after `__new__`, as it
        does at protocols 0 and 1, which do not call this (reviewer's round-15 low 2)."""
        return (self[0], self[1]), {"approved": self.approved}


@dataclass(frozen=True)
class Withdrawn:
    """What `Gate.withdraw` found among the numbers it was given."""

    taken: frozenset[int] = frozenset()
    """Each single call's prompt he approved whose approval a call had already taken when the stop
    came: that call goes on (R-212, "a change already sent finishes"), and the run reports it so."""


@dataclass(frozen=True)
class BarredSend:
    """The call is a message a setting would send without asking that the send check bars (R-90,
    R-204 or R-205): it is not made and he is not asked (unasked-work R-206; lane-h's security
    review, fault 2). `writes` records it as work not done."""

    decision: deciding.Decision
    """The decision, which names the setting, its version, the part and the limit that barred it."""


@dataclass(frozen=True)
class Authorised:
    """The call may be carried out."""

    approved_by: str
    """As its work entry names it: his approval, a setting, or `NONE_NEEDED`."""
    row: str | None
    approval: int | None
    """What `Gate.finish` takes with the outcome; None where the call is not gated."""


@dataclass(frozen=True)
class Waiting:
    """The call is held until he answers the prompt."""

    prompt: int
    changed: bool
    """He was asked for this action before, and it has changed since, which he is to be told."""


@dataclass(frozen=True)
class OpenPrompt:
    number: int
    prompt: Prompt
    changed_at: datetime
    """When it last changed, for the word's wait (approvals R-138)."""
    changed: bool


@dataclass(frozen=True)
class UnknownOutcome:
    """A call that a restart cut off, which he is to be told of (project R-127)."""

    effect: Effect
    items: tuple[str, ...]
    approved_by: str
    went: bool = False
    """True where the core's start found a send's copy in Sent Items, so that he is told it went;
    False for any other call, and for a send not found or where Sent Items cannot tell, which he is
    told is of unknown outcome (`docs/areas/approvals/design/gate.md`, "When a step fails")."""


@dataclass(frozen=True)
class Preview:
    """What `Gate.authorise` would find of a call that has no approval yet."""

    row: str | None
    gated: bool
    prompt: Prompt | None
    """None where the call is not gated, a setting approves it, or the send check bars it."""
    held: bool = False
    """The call would be held on a kept update prompt, which `prompt` is (R-151, R-152)."""
    barred: str | None = None
    """The limit by which the send check bars the call, such as "R-90" or "R-204", where `deciding`
    bars it; None where it is not barred. It tells a barred send apart from one a setting approves,
    which also brings no prompt (lane-h's re-review of E6.4's security fixes, finding 3)."""


_ACTION_EFFECTS = {
    Effect.WRITING_A_DRAFT: frozenset({deciding.Effect.DRAFT}),
    Effect.SENDING: frozenset({deciding.Effect.SEND, deciding.Effect.FORWARD}),
    # `_replies_or_forwarding` says which of these a given call carries: automatic replies send.
    Effect.SETTING_REPLIES_OR_FORWARDING: frozenset(
        {
            deciding.Effect.SEND,
            deciding.Effect.MAILBOX_FORWARDING,
            deciding.Effect.INBOX_RULE_FORWARD,
            deciding.Effect.OTHER,
        }
    ),
    Effect.DELETING_FOR_GOOD: frozenset({deciding.Effect.DELETE_FOR_GOOD}),
    Effect.MARKING_A_MESSAGE: frozenset({deciding.Effect.MARK}),
    Effect.CHANGING_HOW_MAIL_IS_SORTED: frozenset({deciding.Effect.OTHER}),
    Effect.CHANGING_A_MESSAGE: frozenset({deciding.Effect.OTHER}),
    Effect.DELETING_A_FOLDER_OR_ITEM: frozenset({deciding.Effect.DELETE}),
    Effect.MOVING_A_MESSAGE: frozenset({deciding.Effect.MOVE}),
    Effect.MOVING_TO_DELETED_ITEMS_OR_JUNK: frozenset({deciding.Effect.MOVE}),
    # The calendar's rows: no calendar primitive gives an action yet, so these bind only the phases
    # that build one (E5.4 answers invitations). DELETE and OTHER are for their calls that send and
    # grant nothing; `_calendar_effects` says which of a row's effects a given call carries out.
    Effect.MEETING: frozenset(
        {
            deciding.Effect.SEND,
            deciding.Effect.FORWARD,
            deciding.Effect.DELETE,
            deciding.Effect.OTHER,
        }
    ),
    Effect.ANSWERING: frozenset(
        {deciding.Effect.SEND, deciding.Effect.DELETE, deciding.Effect.OTHER}
    ),
    Effect.DELETING_AN_EVENT: frozenset({deciding.Effect.SEND, deciding.Effect.DELETE}),
    Effect.SHARING_HIS_CALENDAR: frozenset(
        {deciding.Effect.GRANT_ACCESS, deciding.Effect.DELETE, deciding.Effect.OTHER}
    ),
    # The ungated rows not above, for work a setting's run asks for, which a setting must approve.
    Effect.EVENT_WITHOUT_A_MESSAGE: frozenset({deciding.Effect.OTHER}),
    Effect.ADDING_OR_EDITING_A_CONTACT: frozenset({deciding.Effect.OTHER}),
    Effect.CREATING_OR_RENAMING_A_FOLDER: frozenset({deciding.Effect.OTHER}),
}
"""The effects `deciding` names that each effect of a call a setting may approve can carry out."""


_SENDING = frozenset({deciding.Effect.SEND, deciding.Effect.FORWARD})


class GateValues(Protocol):
    """What the gate reads of core's settings reader, `settings.Current`, besides what `deciding`
    reads: how long an unused approval stays good (project R-126) and which heads-ups his prompts
    give (project R-248)."""

    def approval_stays_good(self) -> timedelta: ...

    def heads_up_on(self, name: str) -> bool: ...


class Gate:
    def __init__(
        self,
        store: Store,
        records: Records,
        clock: Callable[[], datetime],
        start: Callable[[Callable[[], None]], None],
        settings: deciding.SettingsSource | None = None,
        own_addresses: Callable[[], Sequence[str]] = tuple,
        contacts: Callable[[str], str | None] = lambda _: None,
        named_values: GateValues | None = None,
        effect_of: Callable[[Call], Effect] | None = None,
        numbers: Numbers | None = None,
    ) -> None:
        """`contacts` gives the name his contacts give an address, or None, for the group's prompt
        (many-items R-208; group-approval design, Data). `effect_of` is what `core` gives,
        `lambda call: writes.effects.effect_of(call.command, work_folder)`, the effect
        `Writes.submit` computes, which `gate`, ranked below `writes`, cannot import (CH-153);
        `confirm_group` checks each line's effect with it, and a gate given none opens no group
        (group-approval design, Interface). `numbers` gives the two named values a group reads,
        the number above which a group is needed and how many lines its prompt shows, from his
        settings store: `core` gives its `settings.Current`; with none, the first defaults."""
        self._effect_of = effect_of
        self._numbers = numbers
        self._settings = settings
        self._named_values = Current.first_defaults() if named_values is None else named_values
        self._own_addresses = own_addresses
        self._contacts = contacts
        self._store = store
        self._records = records
        self._clock = clock
        self._start = start
        self._cut_off_marked = False
        self._carry_out: Callable[[Call], None] | None = None
        self._under_way: set[int] = set()
        """The approvals whose held call `_hand_over` has given out and not yet seen end. Read and
        changed only inside a store transaction, whose lock keeps it in step with the rows."""
        self._release: Callable[[GroupAnswer], None] | None = None
        self._watchers: list[Callable[[], None]] = []
        self._unmade: list[Callable[[int, Call | None], None]] = []
        self._asked_anew: list[Callable[[int, Call], None]] = []
        self._approved: list[Callable[[int, Call], None]] = []
        self._setting_answered: (
            Callable[[NeedsConfirmation[Setting] | NeedsConfirmation[NamedValue], bool, int], None]
            | None
        ) = None
        self._update_answered: Callable[[UpdateAsk, bool, int], frozenset[Member]] | None = None
        self._finishing: set[int] = set()
        """The answers a thread is finishing now, so that no other runs the handler on one too."""
        self._finishing_lock = threading.Lock()

    @classmethod
    def open(
        cls,
        folder: Path,
        key: Hidden[bytes] | bytes,
        records: Records,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        start: Callable[[Callable[[], None]], None] = (
            lambda work: threading.Thread(target=work).start()
        ),
        *,
        settings: deciding.SettingsSource | None = None,
        own_addresses: Callable[[], Sequence[str]] = tuple,
        contacts: Callable[[str], str | None] = lambda _: None,
        named_values: GateValues | None = None,
        effect_of: Callable[[Call], Effect] | None = None,
        numbers: Numbers | None = None,
    ) -> Self:
        """`start` begins the call he approves and does not wait for it, because he and the chat's
        hook wait for `answer`. The thread is no daemon, so that a stop lets a call under way end.

        `settings` is what `deciding` reads of his settings; with none, no setting approves a call.
        `own_addresses` gives his mailbox's addresses for deciding R-182's test, read at each call.
        `contacts` gives the name his contacts give an address, for the group's prompt.
        `named_values` is core's settings reader, read at each answer and each prompt built, so that
        a value he changes on the dashboard holds at once; with none, the first defaults are read.
        `effect_of` computes a call's effect,
        the effect `Writes.submit` computes, which `gate` cannot import: for a call carrying its
        reads, `writes.effects.effect_after_read(call, effect_of(call.command, work_folder))`, else
        `effect_of(call.command, work_folder)` (group-approval design, Interface). With none, no
        group opens.
        `numbers` gives the group's two named values as he set them; with none, the first defaults.
        """
        store = open_store(folder, StoreName.GATE, key, SCHEMA, version=SCHEMA_VERSION)
        return cls(
            store,
            records,
            clock,
            start,
            settings,
            own_addresses,
            contacts,
            named_values,
            effect_of,
            numbers,
        )

    def close(self) -> None:
        self._store.close()

    def _prompt(
        self, call: Call, effect: Effect, turned_off: frozenset[HeadsUp] | None = None
    ) -> Prompt:
        """The call's prompt, without the heads-ups in `turned_off`: those kept on its row, or with
        none given, those his settings turn off now (project R-248)."""
        if turned_off is None:
            turned_off = heads_ups_turned_off(self._named_values)
        prompt = build_prompt(call, effect, turned_off)
        if not self._made_from_marked(call):
            return prompt
        return replace(prompt, heads_up=(*prompt.heads_up, UNVERIFIED_MARK))

    def _made_from_marked(self, call: Call) -> bool:
        """Whether the message the call's send is made from is marked unverified in the records,
        or they cannot be read for it, since a sender not known to be verified is unverified
        (arrivals R-91, R-120). A message the records do not hold is not marked."""
        if call.made_from is None:
            return False
        concern = self._records.find_item_concern(call.made_from)
        return isinstance(concern, Unreadable) or (concern is not None and concern.unverified)

    def on_change(self, callback: Callable[[], None]) -> None:
        """`callback` is called after each change to the open prompts is kept: a prompt opened,
        replaced or answered. It is called on the thread that made the change, so it hands any work
        on and returns at once."""
        self._watchers.append(callback)

    def on_unmade(self, callback: Callable[[int, Call | None], None]) -> None:
        """`callback` is called after a prompt holding one call is closed with that call neither
        carried out nor held any more: he refused it, a stop withdrew it, or it could not be read
        or shown again, so that nothing waits for it (reviewer's high 2 on E4.3b, its follow-up).
        It is given the prompt's number and the call, or None where the call cannot be read. A
        call he approved is never told here: `hand_back`'s `carry_out` gets it, made or not. Called
        once the change is kept, on the thread that made it, so it returns at once; what it raises
        is logged."""
        self._unmade.append(callback)

    def on_asked_anew(self, callback: Callable[[int, Call], None]) -> None:
        """`callback` is called after the sweep withdraws a prompt holding one call and asks that
        call anew, with the number of the prompt it now waits at and the call, so that what waits on
        the call moves there (reviewer's round-2 low 1 on E4.3b). Called once the change is kept,
        on the thread that made it, so it returns at once; what it raises is logged."""
        self._asked_anew.append(callback)

    def on_approved(self, callback: Callable[[int, Call], None]) -> None:
        """`callback` is called after he approves a prompt holding one call that is then handed
        over to be carried out, with the prompt's number and the call: once his approval is kept,
        on the thread that answered, before the hand-over starts, so that what waits on the call
        knows he approved it before the call is carried out on another thread (reviewer's round-14
        medium 1 on E4.3b). It returns at once; what it raises is logged."""
        self._approved.append(callback)

    def held_calls(self) -> list[HeldCall]:
        """The calls held for him, oldest first: each open call prompt's call, with the prompt's
        number, and each call he approved that is not yet carried out and has not lapsed, which
        `hand_back` hands back, with the number of the prompt he approved it at (None where none is
        kept), each pair marked by whether it is such an approval (`HeldCall.approved`). For a start, before any call is made, so that what waits on each can be held again
        (reviewer's round-2 high 1 on E4.3b). A call that no longer parses is left out; a setting's
        change, an update's prompt and a group's lines are not calls held here."""
        now = _text(self._clock())
        rows = [
            *(
                (number, text, False)
                for number, text in self._store.rows(
                    "SELECT number, call FROM prompts WHERE kind = 'call' AND effect NOT IN (?, ?)"
                    " ORDER BY number",
                    (SETTING_CHANGE, _UPDATE_CONFIRMATION),
                )
            ),
            *(
                (number, text, True)
                for number, text in self._store.rows(
                    "SELECT prompt, call FROM approvals WHERE state = ? AND call IS NOT NULL"
                    " AND (lapses IS NULL OR lapses > ?) ORDER BY number",
                    (State.UNUSED, now),
                )
            ),
        ]
        calls: list[HeldCall] = []
        for number, text, approved in rows:
            call = _call_or_none(number, text)
            if call is not None:
                prompt = None if number is None else int(str(number))
                calls.append(HeldCall(prompt, call, approved=approved))
        return calls

    def approved_at(self, prompt: int) -> bool:
        """Whether he approved the single call that prompt `prompt` held: whether an approval's
        row names that prompt, in any state, used, withdrawn or lapsed included. Committed with
        his answer, so that it is true from the moment his approval is kept, before
        `on_approved`'s callbacks run (reviewer's round-15 medium 1 on E4.3b). A read."""
        return bool(
            self._store.rows(
                "SELECT 1 FROM approvals WHERE prompt = ? AND group_number IS NULL LIMIT 1",
                (prompt,),
            )
        )

    def draft_send_ended(self, draft: str) -> bool | None:
        """How his approval of the send of `draft` ended, for a start, once `mark_cut_off` has run:
        True where one was used, so that the send was carried out; False where one's outcome is
        unknown, as one a stop cut off; None where none was either, such as one still unused, or
        none at all (reviewer's round-3 medium 2 on E4.3b). A draft is sent once at most, so no
        approval of its send is used after one of unknown outcome."""
        states = {
            str(state)
            for (state,) in self._store.rows(
                "SELECT state FROM approvals WHERE effect = ? AND items = ?",
                (Effect.SENDING, json.dumps([draft])),
            )
        }
        if State.USED in states:
            return True
        if State.UNKNOWN in states:
            return False
        return None

    def draft_send_unknown(self, draft: str) -> UnknownOutcome | None:
        """His last approval of the send of `draft` whose outcome is unknown, as `mark_cut_off`
        gives one, for a start to read Sent Items for its copy where its prepared entry's mark was
        lost (reviewer's round-4 medium 2 on E4.3b); None where there is none. A read."""
        rows = self._store.rows(
            "SELECT number, effect, items, approved_by FROM approvals"
            " WHERE effect = ? AND items = ? AND state = ? ORDER BY number DESC LIMIT 1",
            (Effect.SENDING, json.dumps([draft]), State.UNKNOWN),
        )
        if not rows:
            return None
        number, effect, items, approved_by = rows[0]
        return _cut_off(number, effect, items, approved_by)

    def record_send_unknown(self, draft: str) -> None:
        """Keeps on his approval in use of the send of `draft` that the send ended with its outcome
        unknown in this run, for the next start (`send_recorded_unknown`), where `writes` left it
        in use because the records could not end its work and the prepared store could not keep
        it (reviewer's round-8 medium 2 on E4.3b). Raises the store's error where it cannot be
        kept, and `LookupError` where no approval of that send is in use."""
        with self._store.transaction() as change:
            if not change(
                "UPDATE approvals SET ended_unknown = 1 WHERE effect = ? AND items = ?"
                " AND state = ? RETURNING number",
                (Effect.SENDING, json.dumps([draft]), State.IN_USE),
            ):
                raise LookupError(f"no approval of the send of {draft} is in use")

    def send_recorded_unknown(self, draft: str) -> bool:
        """Whether an approval of the send of `draft` was kept as ended unknown in the run that
        used it (`record_send_unknown`), for a start, once `mark_cut_off` has run: such a send was
        no send a restart cut off. A read."""
        return bool(
            self._store.rows(
                "SELECT 1 FROM approvals WHERE effect = ? AND items = ? AND ended_unknown = 1"
                " LIMIT 1",
                (Effect.SENDING, json.dumps([draft])),
            )
        )

    def _tell_asked_anew(self, asked: Sequence[tuple[int, Call]]) -> None:
        for number, call in asked:
            for callback in self._asked_anew:
                try:
                    callback(number, call)
                except Exception:
                    _log.exception("a watcher of the calls asked anew failed")

    def _tell_approved(self, number: int, call: Call) -> None:
        for callback in self._approved:
            try:
                callback(number, call)
            except Exception:
                _log.exception("a watcher of the calls approved failed")

    def _tell_unmade(self, closed: Sequence[tuple[int, Call | None]]) -> None:
        for number, call in closed:
            for callback in self._unmade:
                try:
                    callback(number, call)
                except Exception:
                    _log.exception("a watcher of the calls not made failed")

    def mark_cut_off(self) -> tuple[UnknownOutcome, ...]:
        """The first half of a start, before any call is made: turns each call the last stop cut off
        into one of unknown outcome, for good, and returns them. A row whose stored effect or items
        can no longer be read is marked and returned all the same, with what could be read, so that
        it stops no other and he is told of each (R-127).

        An approval in use whose work the records hold as ended was not cut off: `Writes` ended the
        work but the gate could not end the approval, as where its store was locked. It is ended
        here from that work's outcome, as `finish` would have ended it, and not returned, so that he
        is not told of it again (reviewer's round-10 high 1 on E4.3b; `_ended_work`). Only where it
        is the only approval with its `approved_by`: where others share it, as a setting's approvals
        and a group's lines do, the work of one cannot be told from another's, so it is marked and
        returned as cut off, though after such a gate failure that tells a cut-off untrue, because
        marking used an approval whose action never ran is the greater harm (lane-e's ruling)."""
        if self._cut_off_marked:  # Again, it would take a call under way now for one cut off.
            raise RuntimeError("the calls the stop cut off are marked once")
        try:
            with self._store.transaction() as change:
                for number, effect, items, approved_by in change(
                    "SELECT number, effect, items, approved_by FROM approvals WHERE state = ?",
                    (State.IN_USE,),
                ):
                    shared = change(
                        "SELECT count(*) FROM approvals WHERE approved_by = ?", (approved_by,)
                    )
                    if int(str(shared[0][0])) > 1:
                        # A setting's approvals, or a group's lines, share it, so its work cannot
                        # be told from theirs: told as cut off, as before (lane-e's ruling).
                        continue
                    ended = self._ended_work(effect, items, str(approved_by))
                    if ended is None:
                        continue
                    _log.warning(
                        "approval %s was left in use though its work ended; ended %s", number, ended
                    )
                    change(
                        "UPDATE approvals SET state = CASE WHEN ?1 = ?2 AND lapses IS NULL THEN ?3"
                        " ELSE ?1 END WHERE number = ?4",
                        (_FINISHED[ended], State.UNUSED, State.LAPSED, number),
                    )
                cut_off = tuple(
                    _cut_off(number, effect, items, approved_by)
                    for number, effect, items, approved_by in change(
                        "UPDATE approvals SET state = ? WHERE state = ?"
                        " RETURNING number, effect, items, approved_by",
                        (State.UNKNOWN, State.IN_USE),
                    )
                )
                # The held call such an approval was handed over on went with the last process.
                change(
                    "UPDATE approvals SET state = ? WHERE state = ?",
                    (State.LAPSED, State.WITHDRAWN),
                )
                # Only once every row is handled, and kept only if the change commits: a start
                # that failed before it may be run again and finds the same rows "in use".
                self._cut_off_marked = True
        except BaseException:
            self._cut_off_marked = False
            raise
        self._mend_records()
        return cut_off

    def _ended_work(self, effect: object, items: object, approved_by: str) -> Outcome | None:
        """How the work of an approval left in use ended, where the records hold it as ended: the
        outcome of the newest work entry under `approved_by` whose action begins with the
        approval's effect, where it has one and none under it is still open. None where the
        approval was cut off: no such work entry, one still open (which
        `_mend_records` then ends unknown), a send of one draft whose work ended unknown, whose
        approval `Writes` leaves in use on a stop so that the next start reads Sent Items for it
        and tells him (a gate that could not end such an approval is told apart by the record of
        its unknown end, `record_send_unknown`), a newest outcome `finish` gives no state for (as
        `Outcome.NOT_DONE`), or a row or records that cannot be read, logged."""
        try:
            read_effect = Effect(str(effect))
            listed = json.loads(str(items))
        except (ValueError, RecursionError):
            return None  # `_cut_off` logs it, and he is told of it with what can be read.
        try:
            works = self._records.work_approved_by(approved_by)
        except Exception:
            _log.exception("the work of an approval left in use could not be read")
            return None
        if not works or any(work.outcome is None for work in works):
            return None
        # Only the work of this approval's call: `Writes` records its effect first in the entry's
        # action. Other work under the same answer, as the "setting changed" his update answer
        # records beside the held call it carries, does not end it (lane-e's round-12 task G).
        own = [work for work in works if work.entry.action.split("; ")[0] == read_effect.value]
        if not own:
            return None
        outcome = own[0].outcome
        if outcome not in _FINISHED:
            # As a held call his update answer dropped, recorded not done under the same answer
            # (`_remove_answered`): `finish` gives no state for it, so it is cut off, as before
            # round 11 (reviewer's round-11 medium 1 on E4.3b).
            return None
        one_draft = isinstance(listed, list) and len(cast("list[object]", listed)) == 1
        if outcome is Outcome.UNKNOWN and read_effect is Effect.SENDING and one_draft:
            return None
        return outcome

    def hand_back(self, carry_out: Callable[[Call], None]) -> None:
        """The second half of a start: gives `carry_out` each call he approved before the stop that
        was not made and has not lapsed. Each approved, unlapsed group's lines not yet taken go
        instead to the `release` given by `on_release`, as one `GroupAnswer` in the group's order
        (group-approval design, Interface); a taken or dropped line never does, and a refused,
        withdrawn, used or lapsed group is not handed back. Raises `RuntimeError` where such a group
        waits and no `release` was given.

        `carry_out` also gets each call he approves later. It handles its own failures.
        """
        if not self._cut_off_marked:
            raise RuntimeError("the calls the stop cut off are marked first")
        if self._carry_out is not None:
            raise RuntimeError("the held calls are handed back once")
        self.sweep()
        approved = self._store.rows(
            "SELECT number, call, effect, approved_by FROM approvals"
            " WHERE state = ? AND call IS NOT NULL ORDER BY number",
            (State.UNUSED,),
        )
        groups = [
            self._held_answer(int(str(number)))
            for (number,) in self._store.rows(
                "SELECT number FROM groups WHERE state = ? ORDER BY number",
                (GroupState.APPROVED,),
            )
        ]
        release = self._release
        if groups and release is None:
            raise RuntimeError("an approved group is handed back only to the release given first")
        for number, text, effect, approved_by in approved:
            handed = int(str(number))
            try:
                call = held.from_text(str(text))
            except Exception:
                self._drop_approved(handed, str(effect), str(approved_by))
                continue
            with self._store.transaction() as change:
                # A stop since the rows were read has lapsed it: its call is not handed over.
                if not change(
                    "SELECT 1 FROM approvals WHERE number = ? AND state = ?",
                    (handed, State.UNUSED),
                ):
                    continue
                self._under_way.add(handed)
            self._hand_over(carry_out, call, handed)
        for answer in groups:
            if release is not None and answer.lines:
                release(answer)
        # Only now, because an answer taken any earlier could have its call handed over twice.
        self._carry_out = carry_out
        self._finish_answers()  # An update's answer releases its held calls only from now.

    def _drop_approved(self, number: int, effect: str, approved_by: str) -> None:
        """Lapses an approved call whose held text no longer parses, and drops that text, so that
        it is logged once and holds no other call back; it is not carried out, and is recorded as
        work not done under the approval that approved it, once though a start runs again. Where
        that approval's own text is spoilt too, no record can name it, and the log alone tells."""
        _log.exception("the call approval %s holds no longer parses; it is not made", number)
        entry = WorkEntry(
            self._clock(),
            effect,
            approved_by,
            key=f"{_NOT_DONE_KEY}{approved_by}, approval {number}",
        )
        try:
            self._record_not_done(entry, _CALL_NOT_READ)
        except ValueError:
            _log.exception("approval %s names no approver the records know", number)
        with self._store.transaction() as change:
            change(
                "UPDATE approvals SET state = ?, call = NULL WHERE number = ? AND state = ?",
                (State.LAPSED, number, State.UNUSED),
            )

    def _hand_over(self, carry_out: Callable[[Call], None], call: Call, number: int) -> None:
        """Gives `carry_out` the held call that approval `number` stands for, its number already in
        `_under_way`, then takes it out and lapses the approval if a stop withdrew it while the call
        was under way. `authorise` lapses it where the call reaches it; this covers a call that
        ended before, as when `writes` could not read its fields, so that the next identical call is
        put to him and not refused for this one's stop (reviewer's low 2 on E8.3 wave 4's finding
        4). A stop that comes after the call has ended lapses the approval itself (`withdraw`)."""
        try:
            carry_out(call)
        finally:
            with self._store.transaction() as change:
                self._under_way.discard(number)
                change(
                    "UPDATE approvals SET state = ? WHERE number = ? AND state = ?",
                    (State.LAPSED, number, State.WITHDRAWN),
                )

    def preview(
        self, call: Call, effect: Effect, action: deciding.Action | None = None
    ) -> Preview:
        """For a dry run: opens no prompt and changes no store. A call `authorise` would hold on a
        kept update prompt is shown with that prompt, as he would see it."""
        row = row_of(effect)
        row_name = None if row is None else row.name
        gated = is_gated(effect)
        if not gated:
            return Preview(row_name, gated, None)
        decision = self._decision(call, effect, action)
        barred = _barred_send(decision)
        if barred is not None:  # A barred send opens no prompt, as in `authorise`.
            return Preview(row_name, gated, None, barred=barred.decision.limit)
        if _approved_by(decision) is not None:
            return Preview(row_name, gated, None)
        member = self._held_member(decision, action)
        found = None if member is None else self._kept_for(self._store.rows(_KEPT), member)
        prompt = self._prompt(call, effect)  # As in `authorise`: a held call must be showable.
        if found is None:
            return Preview(row_name, gated, prompt)
        _, ask, number = found
        if number is not None:
            shown = self._store.rows("SELECT shown FROM prompts WHERE number = ?", (number,))
            kept = _readable_prompt(number, str(shown[0][0])) if shown else None
            if kept is not None:
                return Preview(row_name, gated, kept, held=True)
        # Not yet open, or open with fields that cannot be read, which `authorise` opens anew.
        return Preview(row_name, gated, build_update_prompt(ask), held=True)

    @overload
    def authorise(self, call: Call, effect: Effect) -> Authorised | Waiting: ...

    @overload
    def authorise(
        self, call: Call, effect: Effect, action: deciding.Action | None
    ) -> Authorised | Waiting | BarredSend: ...

    def authorise(
        self, call: Call, effect: Effect, action: deciding.Action | None = None
    ) -> Authorised | Waiting | BarredSend:
        """Finds what allows `call`, and marks an approval it matches "in use"; else asks him.

        `action` is the action the call carries out, as the part of the product that built the call
        gave it to `deciding`; with it, `deciding` is asked whether a setting approves the call
        ahead of time (submit-call.md, step 6). A call with none, such as a held call handed back,
        is approved only by him. Where `deciding` bars it, a message the send check stops, the gate
        answers `BarredSend`: it opens no prompt and stores no approval (unasked-work R-206).

        An ungated write that a setting's run asks for, with its action, has no words of his behind
        it: only a setting approves it, and it is named as the approval (records spec R-101). Only a
        gated call is put to him, so one no setting approves is refused. Such a write with no action
        is one a chain decided itself and needs none here.

        Raises `RepeatRefused` for a call whose earlier outcome is unknown, `PromptNotBuilt` where
        no prompt can show it, `NoPermission` for an ungated unasked write no setting approves, and
        `ValueError` where `action` is not the action the call carries out.
        """
        row = row_of(effect)
        row_name = None if row is None else row.name
        if not is_gated(effect):
            if effect is Effect.READING or action is None or not _unasked(call):
                return Authorised(NONE_NEEDED, row_name, None)
            decision = self._decision(call, effect, action)
            barred = _barred_send(decision)
            if barred is not None:
                return barred
            setting = _approved_by(decision)
            if setting is None:
                raise NoPermission(
                    "No setting approves this for work that runs unasked, so it was not done."
                )
            return Authorised(setting, row_name, None)
        call_digest = digest(call)  # Without the read, which the write itself would change.
        with self._store.transaction() as change:
            self._lapse(change)
            if change(
                "SELECT 1 FROM approvals WHERE digest = ? AND state = ?",
                (call_digest, State.UNKNOWN),
            ):
                raise RepeatRefused(f"the outcome of this call is unknown: {effect}")
            decision = self._decision(call, effect, action)
            barred = _barred_send(decision)
            if barred is not None:
                return barred
            setting = _approved_by(decision)
            if setting is not None:
                matched = change(
                    "INSERT INTO approvals (digest, effect, items, approved_by, state, asker, run)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING number, approved_by",
                    (
                        call_digest,
                        effect,
                        _items(call),
                        setting,
                        State.IN_USE,
                        _asker(call),
                        _run(call),
                    ),
                )
            else:
                # The effect too, because the digest leaves out `Call.event`, on which an event's
                # effect also turns: an approval holds only for the row it was given under. And the
                # asker, because he approved the call of the asker whose prompt he answered, with
                # what it found (fault 8, round 2). And the run, where the write is keyed by it
                # (`_run`; meta's second-round review of E6.4, item 2).
                # A group's line only once `take_line` has taken it, so that only `release` uses
                # the group's approval, and never for a deletion for good (approvals R-156).
                matched = change(
                    "UPDATE approvals SET state = ?, call = NULL WHERE number ="
                    " (SELECT min(a.number) FROM approvals a"
                    " WHERE a.digest = ? AND a.effect = ? AND a.state = ? AND a.wording = ?"
                    " AND a.asker = ? AND a.run IS ?"
                    " AND (a.group_number IS NULL OR (a.effect != ? AND EXISTS"
                    " (SELECT 1 FROM group_lines l WHERE l.group_number = a.group_number"
                    " AND l.place = a.place AND l.state = ? AND l.digest = ?))))"
                    " RETURNING number, approved_by",
                    (
                        State.IN_USE,
                        call_digest,
                        effect,
                        State.UNUSED,
                        _bound(call),
                        _asker(call),
                        _run(call),
                        Effect.DELETING_FOR_GOOD,
                        LineState.TAKEN,
                        approval_digest(call),
                    ),
                )
            if matched:
                number, approved_by = matched[0]
                return Authorised(str(approved_by), row_name, int(str(number)))
            # Raised once the transaction has committed the lapse, so that the call is refused once.
            # Only a call with no action meets a withdrawn approval, and only one with an action is
            # held for a setting, so the two never meet.
            stopped = action is None and self._spend_withdrawn(change, call, effect)
            if stopped:
                asked = None
            else:
                member = self._held_member(decision, action)
                kept = (
                    None
                    if member is None
                    else self._hold(change, call, effect, call_digest, member, action)
                )
                asked = kept if kept is not None else self._ask(change, call, effect)
        if asked is None:
            raise WithdrawnByStop("his stop withdrew the approval of this call before it was made")
        waiting, opened = asked
        if opened:
            self._changed()
        return waiting

    def holds_approved(self, call: Call) -> bool:
        """Whether an unused approval of his holds a call of `call`'s digest kept with `call`'s
        asker, its fields included: so it is, or stands for, a held call the gate hands back after
        his approval, the one call of a setting's run that comes to `writes` with no action. A
        setting's own approval is stored in use, never unused, so only his are found.

        The held call is matched by who asked for it as `held_by` keeps it, and not by the held call
        the approval keeps, which a match drops: a later run that takes the approval and whose
        write fails leaves it unused with no held call, and the held call he approved must still
        find it and take it itself, and not be put to him again with no fields under its run's key,
        where its write would be made a second time (the reviewer's fourth-round review of E6.4,
        item 1)."""
        rows = self._store.rows(
            "SELECT 1 FROM approvals WHERE digest = ? AND state = ? AND asker = ? AND held_by = ?",
            (digest(call), State.UNUSED, _asker(call), _held_by(call)),
        )
        return bool(rows)

    def taken_approval(self, call: Call) -> str | None:
        """What names the approval of his that held `call`, a call of its digest kept with its
        asker, its fields, run and session included, where another call has taken that approval
        since, as `WorkEntry.approved_by` names it; None where there is none. A later run of the
        setting, with fields, takes his approval before the held call it approved starts, and
        writes under the setting's key with its own fields; the held call, handed back with the
        fields it kept, finds by this that its approval made that write, though the setting was
        edited between and the fields differ (meta's third-round review of E6.4, item 2)."""
        rows = self._store.rows(
            "SELECT approved_by FROM approvals WHERE digest = ? AND asker = ? AND held_by = ?"
            " AND state IN (?, ?, ?) ORDER BY number DESC LIMIT 1",
            (
                digest(call),
                _asker(call),
                _held_by(call),
                State.IN_USE,
                State.USED,
                State.UNKNOWN,
            ),
        )
        return str(rows[0][0]) if rows else None

    def _spend_withdrawn(self, change: Change, call: Call, effect: Effect) -> bool:
        """Lapses one approval his stop withdrew that matches `call` as `authorise` matches an
        unused one, and says whether there was one: the held call that approval was handed over on
        is then refused, once, and a later identical call is put to him (finding 4)."""
        return bool(
            change(
                "UPDATE approvals SET state = ? WHERE number ="
                " (SELECT min(number) FROM approvals WHERE digest = ? AND effect = ? AND state = ?"
                " AND wording = ? AND asker = ? AND run IS ? AND group_number IS NULL)"
                " RETURNING number",
                (
                    State.LAPSED,
                    digest(call),
                    effect,
                    State.WITHDRAWN,
                    _bound(call),
                    _asker(call),
                    _run(call),
                ),
            )
        )

    def spend(self, call: Call, effect: Effect) -> None:
        """Ends, as lapsed, each unused approval `authorise` would match `call` with, so that neither
        `hand_back` nor the same call asked again uses it: `writes` refuses the call for what it
        found, and a retry asks him again (lane-a, 2026-12-22)."""
        with self._store.transaction() as change:
            change(
                "UPDATE approvals SET state = ?, call = NULL WHERE digest = ? AND effect = ?"
                " AND state = ? AND wording = ? AND asker = ? AND run IS ?",
                (
                    State.LAPSED,
                    digest(call),
                    effect,
                    State.UNUSED,
                    _bound(call),
                    _asker(call),
                    _run(call),
                ),
            )

    def _asks_him(self, call: Call, effect: Effect, action: deciding.Action | None) -> bool:
        """Whether the call is gated and no setting approves it ahead of time or bars it, so that he
        is asked: `preview`'s decision, which `confirm_group` counts by (many-items R-207). Opens
        nothing."""
        if not is_gated(effect):
            return False
        decision = self._decision(call, effect, action)
        return _approved_by(decision) is None and _barred_send(decision) is None

    def _decision(
        self, call: Call, effect: Effect, action: deciding.Action | None
    ) -> deciding.Decision | None:
        """How `deciding` rules the call, or None where he is asked: `_approved_by` reads what
        approves it ahead of time, and `_barred_send` whether the send check bars it. Only a gated
        row's call is put to `deciding`: an effect no row covers is gated because it is not known
        (project R-130). A check that errs counts as not passed (assistant spec R-200)."""
        if action is None or self._settings is None or row_of(effect) is None:
            return None
        try:
            _check_action(call, effect, action)
        except Untold:  # The call is not the action maker's fault: it goes on as with no action.
            _log.warning(
                "no setting could be checked for a gated call that has an action; he is asked: %s",
                effect,
            )
            return None
        try:
            return deciding.decide(action, self._settings, self._own_addresses())
        except Exception:
            _log.exception("deciding could not check a setting for a gated call; he is asked")
            return None

    def _held_member(
        self, decision: deciding.Decision | None, action: deciding.Action | None
    ) -> Member | None:
        """The waiting setting or part a call is held for (R-151, R-152), or None where he is asked
        alone. A call is held only where his confirmation would let that member do it without
        asking: one a constraint still puts to him, such as deciding R-172 or R-181, asks him alone
        now, since releasing it on his confirmation would carry it out unseen."""
        if (
            decision is None
            or not decision.held
            or decision.setting_id is None
            or action is None
            or self._settings is None
        ):
            return None
        member = Member(decision.setting_id, decision.part_id)
        try:
            confirmed = deciding.decide(
                action, _confirmed(self._settings, member), self._own_addresses()
            )
        except Exception:
            _log.exception("deciding could not check a held call; he is asked")
            return None
        return member if confirmed.outcome is deciding.Outcome.DONE else None

    def _hold(
        self,
        change: Change,
        call: Call,
        effect: Effect,
        call_digest: str,
        member: Member,
        action: deciding.Action | None,
    ) -> tuple[Waiting, bool] | None:
        """Holds the call on the kept update prompt whose members include `member`, the latest
        where more than one does, opening it where no member has yet acted (R-151, R-152). Returns
        the prompt it waits on and whether it opened now; None where no kept prompt covers the
        member, and he is asked alone. The action is kept with the call, so that the call is ruled
        again when it is released."""
        found = None if action is None else self._kept_for(change(_KEPT), member)
        if found is None or action is None:
            return None
        kept, _, number = found
        self._prompt(call, effect)  # Asked alone if refused, so it must be showable.
        prompt, opened = self._seen_update(change, kept, number)
        change(
            "INSERT INTO held_calls (kept, digest, effect, setting_id, part_id, call, action)"
            " VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (kept, digest) DO NOTHING",
            (
                kept,
                call_digest,
                effect,
                member.setting_id,
                member.part_id,
                held.to_text(call),
                held.action_to_text(action),
            ),
        )
        return Waiting(prompt, False), opened

    def _kept_for(
        self, kept_prompts: list[Row], member: Member
    ) -> tuple[int, UpdateAsk, int | None] | None:
        """Of the rows `_KEPT` reads, the latest kept update prompt whose members include
        `member`: its number, the prompt it keeps and its number among the open prompts, if it is
        open. A row whose text no longer parses is logged and passed over, so that it holds no
        other call back."""
        for kept, text, number in kept_prompts:
            try:
                ask = ask_from_text(str(text))
            except Exception:
                _log.exception("a kept update prompt no longer parses; it holds no call")
                continue
            if member in ask.prompt.members:
                return int(str(kept)), ask, None if number is None else int(str(number))
        return None

    def _seen_update(self, change: Change, kept: int, number: int | None) -> tuple[int, bool]:
        """The number among the open prompts of kept update prompt `kept`, open at `number` or
        not yet open, and whether it opened now. One open with fields that cannot be read is hidden
        from `open_prompts`, so it is withdrawn and opened anew, and nothing waits on a prompt he
        never sees (meta's second review of E6.7, B5)."""
        if number is not None:
            shown = change("SELECT shown FROM prompts WHERE number = ?", (number,))
            if shown and _readable_prompt(number, str(shown[0][0])) is not None:
                return number, False
            change("DELETE FROM prompts WHERE number = ?", (number,))
        return self._open_update(change, kept), True

    def _open_update(self, change: Change, kept: int) -> int:
        """Opens a kept update prompt among the open prompts, and returns its number there."""
        key, text = change("SELECT digest, ask FROM update_prompts WHERE number = ?", (kept,))[0]
        ask = ask_from_text(str(text))
        shown = _prompt_to_text(build_update_prompt(ask))
        rows = change(
            "INSERT INTO prompts (digest, asker, effect, items, changed_at, changed, call, shown)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING number",
            (
                key,
                _NO_CALL,
                _UPDATE_CONFIRMATION,
                ask.prompt.update_id,
                _text(self._clock()),
                0,
                text,
                shown,
            ),
        )
        number = int(str(rows[0][0]))
        change("UPDATE update_prompts SET prompt = ? WHERE number = ?", (number, kept))
        return number

    def keep_update_prompt(self, ask: UpdateAsk) -> Waiting | None:
        """Keeps FR-72's prompt an update brings until he answers it (confirmation R-148, R-151 to
        R-153). One whose members can act opens the first time one of them would act, in
        `authorise`, and None is returned; a removal's and a raised limit's open at once, since no
        member of theirs acts, and the prompt they wait on is returned. The same prompt kept again
        is the same prompt. It has no lapse."""
        build_update_prompt(ask)  # A prompt that cannot be shown is refused here, not kept.
        text = ask_to_text(ask)
        key = _UPDATE_CONFIRMATION + ":" + hashlib.sha256(text.encode()).hexdigest()
        at_once = ask.prompt.removes or ask.prompt.named is not None
        with self._store.transaction() as change:
            found = change("SELECT number, prompt FROM update_prompts WHERE digest = ?", (key,))
            if found:
                kept, number = int(str(found[0][0])), found[0][1]
                if number is not None:
                    number, opened = self._seen_update(change, kept, int(str(number)))
                    if not opened:
                        return Waiting(number, False)
                elif not at_once:
                    return None
                else:
                    number = self._open_update(change, kept)
            else:
                kept = int(
                    str(
                        change(
                            "INSERT INTO update_prompts (digest, ask) VALUES (?, ?)"
                            " RETURNING number",
                            (key, text),
                        )[0][0]
                    )
                )
                if not at_once:
                    return None
                number = self._open_update(change, kept)
        self._changed()
        return Waiting(number, False)

    def on_update_answer(
        self, handler: Callable[[UpdateAsk, bool, int], frozenset[Member]]
    ) -> None:
        """Gives the step that runs when he answers an update's prompt: with the kept prompt,
        whether he confirmed it, and the number of his answer's approval entry. It returns the
        members his answer reached, for which the held calls are ruled again on his confirmation.
        It runs outside the gate's transactions, and may run again with the same entry where a
        run raised or the process stopped, so it must be safe to run twice. Each answer to such a
        prompt left unfinished is finished now."""
        self._update_answered = handler
        self._finish_answers()

    def finish(self, approval_number: int, outcome: Outcome) -> None:
        """Takes the outcome of an authorised call, before its work entry is finished.

        Raises `LookupError` where the approval is not in use.
        """
        state = _FINISHED[outcome]
        with self._store.transaction() as change:
            # A setting's approval has no lapse time. It is never left unused, because the next
            # call must ask the setting again.
            if not change(
                "UPDATE approvals SET state = CASE WHEN ?1 = ?2 AND lapses IS NULL THEN ?3"
                " ELSE ?1 END WHERE number = ?4 AND state = ?5 RETURNING number",
                (state, State.UNUSED, State.LAPSED, approval_number, State.IN_USE),
            ):
                raise LookupError(f"no approval in use has the number {approval_number}")

    def kept_removals(self) -> frozenset[Member]:
        """The members of each removal prompt an update brought that is still kept, answered or
        not, until his answer is carried out: so that the update step, run again, does not ask him
        again what a kept prompt already asks (settings Q-194). A row that cannot be read is logged
        and left out, so that the step asks again rather than not at all."""
        kept: set[Member] = set()
        for number, text in self._store.rows("SELECT number, ask FROM update_prompts"):
            try:
                ask = ask_from_text(str(text))
            except Exception:
                _log.exception("the fields kept for update prompt %s cannot be read", number)
                continue
            if ask.prompt.removes:
                kept.update(ask.prompt.members)
        return frozenset(kept)

    def open_prompts(self) -> list[OpenPrompt]:
        """The prompts he has not answered, oldest first, each as it was built when it opened, a
        group's among them as a `Prompt` of kind `GROUP`. A row whose kept fields cannot be read is
        logged and left out, so that it hides no other."""
        listed: list[OpenPrompt] = []
        for number, shown, group_shown, changed_at, changed in self._store.rows(
            "SELECT p.number, p.shown, g.shown, p.changed_at, p.changed FROM prompts p"
            " LEFT JOIN groups g ON p.kind = 'group' AND g.number = p.number"
            " ORDER BY p.number"
        ):
            try:
                prompt = (
                    _group_prompt(str(group_shown))
                    if group_shown is not None
                    else _prompt_from_text(str(shown))
                )
                changed_since = datetime.fromisoformat(str(changed_at))
            except Exception:
                _log.exception("the fields kept for open prompt %s cannot be read", number)
                continue
            listed.append(
                OpenPrompt(
                    number=int(str(number)),
                    prompt=prompt,
                    changed_at=changed_since,
                    changed=bool(changed),
                )
            )
        return listed

    def answer(self, number: int, *, approved: bool, choice: int | None = None) -> None:
        """His answer to an open prompt: the only way an approval of his reaches the gate. Returns
        once the answer is kept; the call it approves is then only begun. `choice` is the place, in
        the prompt's `choices`, of the control he tapped to approve. An approval that names none takes
        a lone choice; a refusal is taken whatever choice it names, since he can always refuse.

        A group's prompt (group-approval design, Interface): its approval entry, holding the whole
        list, is recorded first; then on approval the group keeps its lapse time and who approved
        it, and on a refusal its lines are dropped, none carried out (many-items R-93); either way
        the `release` given by `on_release` is begun with the `GroupAnswer`. His answer to one
        prompt answers no other (R-207).

        Raises `NoOpenPrompt` where the prompt is no longer open, or where its kept fields can no
        longer be read, so that it was never listed, and a `ChoiceNotTaken` where the choice does not
        fit the prompt. No kind yet gives the gate a call for each choice (E4.4 and E5.4 do), so an
        approval of one raises `ChoiceNotYet`. A call he approves that can no longer be read back is
        not carried out, and is recorded as work not done. Raises `RuntimeError` before
        `hand_back`, and for a group's prompt before `on_release`, keeping nothing.
        """
        kinds = self._store.rows("SELECT effect FROM prompts WHERE number = ?", (number,))
        if kinds and str(kinds[0][0]) in (SETTING_CHANGE, _UPDATE_CONFIRMATION):
            self._answer_fr72(number, approved, str(kinds[0][0]))
            return
        carry_out = self._carry_out
        if carry_out is None:
            raise RuntimeError("the gate takes no answer before the held calls are handed back")
        now = self._clock()
        lapses = now + self._named_values.approval_stays_good() if approved else None
        call: Call | None = None
        approval_number: int | None = None
        group_answer: GroupAnswer | None = None
        unmade: list[tuple[int, Call | None]] = []
        with self._store.transaction() as change:
            taken = change(
                "DELETE FROM prompts WHERE number = ?"
                " RETURNING kind, digest, effect, items, call, shown",
                (number,),
            )
            if not taken:
                raise NoOpenPrompt(f"no open prompt has the number {number}")
            kind, shown_digest, effect, items, text, shown = taken[0]
            if kind == "group":
                group_answer = self._answer_group(change, number, now, lapses, choice)
            else:
                prompt = _readable_prompt(number, str(shown))
                if prompt is None:
                    # Never listed, so never one he was shown: the prompt stays for the sweep to
                    # withdraw and ask anew, and his answer takes nothing.
                    raise NoOpenPrompt(f"no open prompt he can see has the number {number}")
                taken_choice = _choice_taken(prompt, approved=approved, choice=choice)
                # Committed before the gate's own change, so that no approval lacks its record.
                entry = self._records.add_approval(
                    ApprovalEntry(
                        time=now,
                        approved=approved,
                        shown=shown_fields(prompt),
                        digests=(str(shown_digest),),
                        heads_up=prompt.heads_up,
                        lapses=lapses,
                        choice=None if taken_choice is None else prompt.choices[taken_choice],
                        choice_place=taken_choice,
                    )
                )
                try:
                    call = held.from_text(str(text))
                except Exception:
                    # His answer is recorded and the prompt closed; a call that cannot be read
                    # back is not carried out.
                    _log.exception(
                        "the call held by prompt %s no longer parses; it is not made", number
                    )
                    if approved:
                        self._record_not_done(
                            WorkEntry(
                                now,
                                str(effect),
                                approval(entry),
                                key=f"{_NOT_DONE_KEY}prompt {number}, {approval(entry)}",
                            ),
                            _CALL_NOT_READ,
                        )
                if lapses is not None and call is not None:
                    inserted = change(
                        "INSERT INTO approvals (digest, effect, items, approved_by, state, lapses,"
                        " call, wording, asker, run, held_by, prompt)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING number",
                        (
                            digest(call),
                            effect,
                            items,
                            approval(entry),
                            State.UNUSED,
                            _text(lapses),
                            text,
                            _bound(call),
                            _asker(call),
                            _run(call),
                            _held_by(call),
                            number,
                        ),
                    )
                    approval_number = int(str(inserted[0][0]))
                    if approved:  # Before the commit, so that no stop finds it not under way.
                        self._under_way.add(approval_number)
                if not approved or call is None:
                    unmade.append((number, call))
        if approved and call is not None and approval_number is not None:
            # Told first, before the watchers and before any call closed unmade, so that what
            # waits on the call knows he approved it as soon as can be (reviewer's round-15
            # medium 1 on E4.3b); `approved_at` covers the moment since the commit.
            self._tell_approved(number, call)
        self._changed()
        self._tell_unmade(unmade)
        if group_answer is not None:
            release = self._release
            if release is not None:  # `_answer_group` refused the answer otherwise.
                answer = group_answer
                self._start(lambda: release(answer))
        elif approved and call is not None and approval_number is not None:
            approved_call, handed = call, approval_number
            self._start(lambda: self._hand_over(carry_out, approved_call, handed))

    def ask_setting(
        self, marked: NeedsConfirmation[Setting] | NeedsConfirmation[NamedValue]
    ) -> Waiting:
        """Opens FR-72's prompt for a change `settings.propose` marked, kept in the gate's store
        until he answers it (confirmation R-148, R-150). The change is stored only by the handler
        `on_setting_answer` gives, once he answers. The same change asked again is the same prompt.
        Kept in the prompts table, so that its number is one of the open prompts' and a restart
        keeps it; it has no lapse, so it stays until he answers (R-148).

        Every other open prompt for the same setting or named value is withdrawn, so that one
        prompt stands for it (approvals R-138); one already answered is not. An offer's prompt,
        the one marked by the route "gate confirmation", which only `offer_setting` marks, withdraws
        only the open prompts that are themselves offers (`_setting_asker`): so that a planted
        instruction cannot have a session offer a harmless change and so clear a prompt of the
        dashboard's or the timer's he has not answered (the lead's settlement of W12 T1, item 2).
        Both then stand, and the set word approves neither (R-138). The new prompt is marked
        changed where it replaced one, or where an answer for the same setting is being finished,
        as for the re-ask after a version change: he is told the action changed since he answered
        (`gate.md`, "Order of steps")."""
        prompt = build_setting_prompt(marked)  # A change no prompt can show is refused here.
        text = marked_to_text(marked)
        key = SETTING_CHANGE + ":" + hashlib.sha256(text.encode()).hexdigest()
        items = marked.change.id
        asker = _setting_asker(marked)
        with self._store.transaction() as change:
            found = change("SELECT number, changed, shown FROM prompts WHERE digest = ?", (key,))
            if found:
                number, changed, shown = found[0]
                if _readable_prompt(number, str(shown)) is not None:
                    return Waiting(int(str(number)), bool(changed))
                # Hidden from `open_prompts`, so withdrawn and opened anew (B5).
                change("DELETE FROM prompts WHERE number = ?", (number,))
            if asker == _OFFER:
                withdrawn = change(
                    "DELETE FROM prompts WHERE effect = ? AND items = ? AND asker = ?"
                    " RETURNING number",
                    (SETTING_CHANGE, items, _OFFER),
                )
            else:
                withdrawn = change(
                    "DELETE FROM prompts WHERE effect = ? AND items = ? RETURNING number",
                    (SETTING_CHANGE, items),
                )
            reasked = change(
                "SELECT 1 FROM answers WHERE effect = ? AND items = ?", (SETTING_CHANGE, items)
            )
            is_changed = bool(withdrawn or reasked)
            rows = change(
                "INSERT INTO prompts"
                " (digest, asker, effect, items, changed_at, changed, call, shown)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING number",
                (
                    key,
                    asker,
                    SETTING_CHANGE,
                    items,
                    _text(self._clock()),
                    int(is_changed),
                    text,
                    _prompt_to_text(prompt),
                ),
            )
        self._changed()
        return Waiting(int(str(rows[0][0])), is_changed)

    def preview_setting(
        self, marked: NeedsConfirmation[Setting] | NeedsConfirmation[NamedValue]
    ) -> Prompt:
        """The prompt `ask_setting` would open, opening nothing (the dry run)."""
        return build_setting_prompt(marked)

    def on_setting_answer(
        self,
        handler: Callable[
            [NeedsConfirmation[Setting] | NeedsConfirmation[NamedValue], bool, int], None
        ],
    ) -> None:
        """Gives the step that runs when he answers FR-72's prompt: with the marked change, whether
        he confirmed it, and the number of his answer's approval entry. `answer` takes his answer
        to such a prompt as to any other. The step runs outside the gate's transactions, and may
        run again with the same entry where a run raised or the process stopped, so it must be
        safe to run twice. Each answer to such a prompt left unfinished is finished now."""
        self._setting_answered = handler
        self._finish_answers()

    def _answer_fr72(self, number: int, approved: bool, kind: str) -> None:
        """His answer to FR-72's prompt, for a setting change or an update, in three steps
        (`gate.md`, "Order of steps"; R-148, R-150, R-151). Step 1, here, in one transaction:
        his answer is recorded with the fields he was shown, and the prompt is marked answered,
        with his answer and its entry, so that it is not answered again. Steps 2 and 3, in
        `_finish`, hand the answer to the handler outside any transaction, then remove the prompt
        and release an update's held calls. Where step 2 raises or the process stops, the answer
        is finished later from its mark: when the handler is given and on each sweep. The gate
        keeps no approval of the prompt itself, since the change, not a call, is what he
        approved."""
        handler = (
            self._setting_answered if kind == SETTING_CHANGE else self._update_answered
        )
        if handler is None:
            raise RuntimeError(f"the gate takes no answer to a {kind} prompt before its handler")
        with self._store.transaction() as change:
            if kind == _UPDATE_CONFIRMATION and self._carry_out is None and change(
                "SELECT 1 FROM held_calls JOIN update_prompts ON held_calls.kept ="
                " update_prompts.number WHERE update_prompts.prompt = ?",
                (number,),
            ):
                raise RuntimeError("the gate takes no answer before the held calls are handed back")
            taken = change(
                "DELETE FROM prompts WHERE number = ? AND effect = ?"
                " RETURNING digest, items, call, shown",
                (number, kind),
            )
            if not taken:
                raise NoOpenPrompt(f"no open prompt has the number {number}")
            key, items, text, shown = taken[0]
            prompt = _readable_prompt(number, str(shown))
            if prompt is None:  # As in `answer`: left for the sweep to withdraw and ask anew.
                raise NoOpenPrompt(f"no open prompt he can see has the number {number}")
            entry = self._records.add_approval(
                ApprovalEntry(
                    time=self._clock(),
                    approved=approved,
                    shown=shown_fields(prompt),
                    digests=(str(key),),
                    heads_up=prompt.heads_up,
                    lapses=None,
                )
            )
            change(
                "INSERT INTO answers (prompt, effect, items, call, approved, entry)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (number, kind, items, text, int(approved), entry),
            )
        self._changed()  # It has left the open prompts.
        self._finish(number)

    def _finish_answers(self) -> None:
        """Finishes each answer step 1 kept and no step 3 removed, oldest first. One that fails is
        logged and left for the next sweep, so that it holds no later answer back (B2)."""
        for (number,) in self._store.rows("SELECT prompt FROM answers ORDER BY prompt"):
            try:
                self._finish(int(str(number)))
            except Exception:
                _log.exception("the answer to FR-72's prompt %s is not yet finished", number)

    def _finish(self, number: int) -> None:
        """Steps 2 and 3 of an answer to FR-72's prompt. Left for later, and logged where the
        handler raises, where its handler is not yet given, or where an update's held calls cannot
        yet be handed back. An answer whose kept change or update can no longer be read is not
        carried out: it is logged once, recorded as work not done and removed, and an update's held
        calls each ask him alone (B4)."""
        with self._finishing_lock:
            if number in self._finishing:
                return
            self._finishing.add(number)
        try:
            found = self._store.rows(
                "SELECT effect, call, approved, entry FROM answers WHERE prompt = ?", (number,)
            )
            if not found:
                return
            kind, text, approved, entry = found[0]
            approved, entry = bool(approved), int(str(entry))
            reached: frozenset[Member] = frozenset()
            if str(kind) == SETTING_CHANGE:
                setting_handler = self._setting_answered
                if setting_handler is None:
                    return
                try:
                    marked = marked_from_text(str(text))
                except Exception:
                    self._not_carried_out(number, approved, entry, str(kind))
                    return
                try:
                    setting_handler(marked, approved, entry)
                except Exception:
                    _log.exception("the answer to FR-72's prompt %s is not yet finished", number)
                    return
            else:
                update_handler = self._update_answered
                if update_handler is None:
                    return
                if self._carry_out is None and self._store.rows(
                    "SELECT 1 FROM held_calls JOIN update_prompts ON held_calls.kept ="
                    " update_prompts.number WHERE update_prompts.prompt = ?",
                    (number,),
                ):
                    return
                try:
                    ask = ask_from_text(str(text))
                except Exception:
                    self._not_carried_out(number, approved, entry, str(kind))
                    return
                try:
                    reached = update_handler(ask, approved, entry)
                except Exception:
                    _log.exception("the answer to update prompt %s is not yet finished", number)
                    return
            self._remove_answered(number, approved, entry, reached)
        finally:
            with self._finishing_lock:
                self._finishing.discard(number)

    def _not_carried_out(self, number: int, approved: bool, entry: int, kind: str) -> None:
        """Ends an answer whose kept change or update no longer parses: it is logged, recorded as
        work not done under his answer's entry, and removed by step 3 with nothing reached."""
        _log.exception(
            "the %s kept with the answer to prompt %s can no longer be read; it is not carried out",
            "change" if kind == SETTING_CHANGE else "update",
            number,
        )
        self._remove_answered(
            number,
            approved,
            entry,
            frozenset(),
            not_done=WorkEntry(
                self._clock(),
                kind,
                approval(entry),
                key=f"{_NOT_DONE_KEY}prompt {number}, {approval(entry)}",
            ),
        )

    def _remove_answered(
        self,
        number: int,
        approved: bool,
        entry: int,
        reached: frozenset[Member],
        not_done: WorkEntry | None = None,
    ) -> None:
        """Step 3: removes the answered prompt and its mark in one transaction and, for an
        update's prompt, releases each call held on it (R-151, step 5). Each held call is ruled
        again on the settings as his answer left them: where his confirmation reached its member
        and that member now does it without asking, it is approved by his answer's entry and
        carried out, as an approved call is; any other is put to him in a prompt of its own. A held
        call whose stored row can no longer be read is logged and dropped with the rest, and not
        carried out (B2). `not_done`, for an answer that could not be carried out, is recorded as
        work not done by the thread that removes the answer, before the removal commits. A held call
        dropped here is recorded as not done in the same way. Each such record is written once
        though step 3 runs again after a rollback, since the records store commits apart."""
        carried: list[Call] = []
        carry_out = self._carry_out
        lapses = self._clock() + self._named_values.approval_stays_good()
        with self._store.transaction() as change:
            if not change("DELETE FROM answers WHERE prompt = ? RETURNING prompt", (number,)):
                return  # Another thread finished it.
            if not_done is not None:
                self._record_not_done(not_done, _NOT_CARRIED_OUT)
            kept = change(
                "DELETE FROM update_prompts WHERE prompt = ? RETURNING number", (number,)
            )
            held_calls = (
                change(
                    "DELETE FROM held_calls WHERE kept = ?"
                    " RETURNING number, digest, effect, setting_id, part_id, call, action",
                    (kept[0][0],),
                )
                if kept
                else []
            )
            for held_number, call_digest, effect, setting_id, part_id, call_text, action in sorted(
                held_calls, key=lambda row: int(str(row[0]))
            ):
                dropped = WorkEntry(
                    self._clock(),
                    str(effect),
                    approval(entry),
                    key=f"{_NOT_DONE_KEY}prompt {number}, {approval(entry)}, held call {held_number}",
                )
                try:  # The parse alone: any other error behaves as it would for a readable call.
                    call = held.from_text(str(call_text))
                    call_effect = Effect(str(effect))
                except Exception:
                    _log.exception(
                        "held call %s of prompt %s can no longer be read; it is not made",
                        held_number,
                        number,
                    )
                    self._record_not_done(dropped, _CALL_NOT_READ)
                    continue
                member = Member(str(setting_id), None if part_id is None else str(part_id))
                if approved and member in reached and self._still_done(member, str(action)):
                    change(
                        "INSERT INTO approvals (digest, effect, items, approved_by, state,"
                        " lapses, call, wording, asker, run, held_by)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            call_digest,
                            effect,
                            _items(call),
                            approval(entry),
                            State.UNUSED,
                            _text(lapses),
                            call_text,
                            _bound(call),
                            _asker(call),
                            _run(call),
                            _held_by(call),
                        ),
                    )
                    carried.append(call)
                    continue
                # The held items ask him (R-151). One no prompt can show is refused, as `authorise`
                # refuses it, and he is told it was not done.
                try:
                    self._prompt(call, call_effect)
                except PromptNotBuilt:
                    _log.exception(
                        "no prompt can show held call %s of prompt %s; it is not made",
                        held_number,
                        number,
                    )
                    self._record_not_done(dropped, _NOT_SHOWABLE)
                    continue
                self._ask(change, call, call_effect)
        self._changed()
        if carry_out is not None:
            for call in carried:
                self._start(lambda call=call: carry_out(call))

    def _record_not_done(self, entry: WorkEntry, why: str) -> None:
        """Records work not done, unless an earlier run of the same step already recorded it under
        the same key: the records store commits apart from the gate's transaction, so a step the
        gate rolls back and runs again must find its record (`gate.md`, step 3)."""
        assert entry.key is not None
        if self._records.not_done_work(entry.key) is None:
            self._records.add_not_done(entry, why)

    def _still_done(self, member: Member, action_text: str) -> bool:
        """Whether `deciding`, on his settings as they stand, has `member` do the held action
        without asking. A check that errs counts as not passed (assistant spec R-200)."""
        if self._settings is None:
            return False
        try:
            decision = deciding.decide(
                held.action_from_text(action_text), self._settings, self._own_addresses()
            )
        except Exception:
            _log.exception("deciding could not rule a held call again; he is asked")
            return False
        return (
            decision.outcome is deciding.Outcome.DONE
            and Member(str(decision.setting_id), decision.part_id) == member
        )

    def confirm_group(
        self,
        lines: Sequence[Line],
        scope: Scope | None,
        left: Sequence[Left],
        run_id: str,
        setting_id: str | None = None,
        check: str | None = None,
    ) -> NoGroup | GroupWaiting:
        """`confirm_group`'s steps 1 to 6 (group-approval design, Interface). Submits nothing.

        `check` names the maker's check, which `release` runs before it takes the first line
        (group-runs design, "Order of steps", A3), such as E8.5's check that no duplicate contact
        changed after he was shown it. It is kept with the held lines, with `run_id` and
        `setting_id`, and comes back in the `GroupAnswer`, also as `hand_back` gives it after a
        restart: a name and not a function, since a function does not survive a restart.

        It passes the gate's `effect_of` to `build_group_prompt`, which refuses a line whose effect
        is not its call's as one that cannot be shown. A gate given no `effect_of` opens no group:
        it raises `PromptNotBuilt` where a group is needed.

        A line whose call repeats one with an unknown outcome (approvals R-127) is kept off the count
        and the group and returned in `set_apart`. Where a group is needed, every other line is held
        in the gate's store with `run_id` and `setting_id`, and the group's prompt opens; all of it
        is committed before `GroupWaiting` returns. No deletion for good is offered in 0.1.0 (cut B,
        E8.3 outcome 4), so a line deleting for good is refused as one that cannot be shown. Raises
        `PromptNotBuilt` where any line's call cannot be shown, and `ValueError` for a line whose
        action is not its call's, and then opens and holds nothing.

        The group's prompt takes its number from the prompts' one sequence, and `open_prompts` lists
        it; the group (`groups`) and each held line (`group_lines`) are kept by that number.

        Switched off in 0.1.0 (`GROUPS_ON`, the tenth cut): while groups are off it returns
        `NoGroup` for any count, before any store access and before any of the checks above, with
        every line that asks him though its action is not gated in `not_offered`, since 0.1.0
        cannot put such a line to him. Every other line goes through `Run.submit`, and the gate's
        single path handles each call, a repeat of an unknown outcome included (`authorise` raises
        `RepeatRefused`). Everything below the switch is dormant and not accepted by review; 0.2
        reviews it in full before turning it on."""
        if not GROUPS_ON:
            return NoGroup(not_offered=tuple(line for line in lines if line.asks_him))
        for line in lines:
            _check_line_action(line)
        if self._effect_of is not None:
            _check_line_effects(lines, self._effect_of)
        with self._store.transaction() as change:
            unknown = {
                str(found)
                for (found,) in change(
                    "SELECT digest FROM approvals WHERE state = ?", (State.UNKNOWN,)
                )
            }
            set_apart = tuple(line for line in lines if digest(line.call) in unknown)
            kept = [line for line in lines if digest(line.call) not in unknown]
            gated = sum(
                1
                for line in kept
                if line.asks_him
                or (
                    line.effect is not Effect.DELETING_FOR_GOOD
                    and self._asks_him(line.call, line.effect, line.action)
                )
            )
            numbers = self._numbers
            above = None if numbers is None else numbers.confirm_once_above_count()
            if not group_needed(
                count_items(kept), gated, any(line.asks_him for line in kept), above
            ):
                return NoGroup(set_apart)
            if self._effect_of is None:
                raise PromptNotBuilt("a gate given no effect_of opens no group")
            if any(line.effect is Effect.DELETING_FOR_GOOD for line in kept):
                # 0.1.0 offers no deletion for good (cut B, E8.3 outcome 4), so none is held behind
                # a group for its own warning.
                raise PromptNotBuilt("a deletion for good is not put with a group in this version")
            own = self._own_addresses()
            prompt = build_group_prompt(
                kept,
                scope,
                left,
                lambda address: deciding.is_outside(address, own),
                self._contacts,
                self._effect_of,
                None if numbers is None else numbers.prompt_items_shown(),
            )
            group = prompt.group
            if group is None:  # A group's prompt always holds its group (`Prompt`'s check).
                raise PromptNotBuilt("a group's prompt was built without its group")
            (number,) = change(
                "INSERT INTO prompts (kind, changed_at, changed) VALUES ('group', ?, 0)"
                " RETURNING number",
                (_text(self._clock()),),
            )[0]
            change(
                "INSERT INTO groups (number, run_id, setting_id, check_name, shown, state)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (number, run_id, setting_id, check, group_to_text(group), GroupState.OPEN),
            )
            for place, line in enumerate(kept):
                change(
                    "INSERT INTO group_lines"
                    " (group_number, place, digest, call_digest, effect, line, state)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        number,
                        place,
                        approval_digest(line.call),
                        digest(line.call),
                        line.effect,
                        line_to_text(line),
                        LineState.HELD,
                    ),
                )
        self._changed()
        return GroupWaiting(int(str(number)), tuple(kept), 0, set_apart)

    def on_release(self, release: Callable[[GroupAnswer], None]) -> None:
        """Gives the gate what carries out a group's answer: `release(answer)`, which `chains` runs so
        that a stop reaches it (CH-153). `core` calls it once at its start, before `hand_back`. The
        gate calls it whenever a group is answered: with the held lines on approval, with none on a
        refusal, so that a run waiting on the group ends. Raises `RuntimeError` when given again, as
        `hand_back` refuses a second `carry_out`."""
        if self._release is not None:
            raise RuntimeError("the release is given once")
        self._release = release

    def withdraw(self, numbers: Sequence[int]) -> Withdrawn:
        """Withdraws each open prompt named, a group's prompt and its held warnings included, and
        drops their held calls. For an approved group it drops the lines not yet taken, so that
        no restart hands them back after his stop (many-items R-212); a line already taken stays
        taken, since its call may be on its way. For a single call he approved it lapses the
        approval where no call has taken it yet, so that neither the held call handed over on it nor
        a restart carries it out (finding 4); where a call has taken it, that call goes on and the
        number is returned in `Withdrawn.taken`. A number refused or never opened is passed over.
        It commits before it returns, and calls no `release`: `Runs` ends a stopped
        run waiting on its group (group-runs design, "Order of steps", C3). No deletion for good
        is held behind a group in 0.1.0, so no warning is withdrawn with one."""
        withdrawn = False
        taken: set[int] = set()
        unmade: list[tuple[int, Call | None]] = []
        with self._store.transaction() as change:
            self._lapse(change)
            for number in numbers:
                prompt = change(
                    "DELETE FROM prompts WHERE number = ? RETURNING kind, effect, call", (number,)
                )
                if prompt:
                    withdrawn = True
                    kind, effect, text = prompt[0]
                    if kind == "call" and str(effect) not in (SETTING_CHANGE, _UPDATE_CONFIRMATION):
                        unmade.append((number, _call_or_none(number, text)))
                    if kind == "group":
                        change(
                            "UPDATE groups SET state = ?, shown = NULL WHERE number = ?",
                            (GroupState.WITHDRAWN, number),
                        )
                        _drop_held(change, number)
                    continue
                if change(
                    "SELECT 1 FROM groups WHERE number = ? AND state = ?",
                    (number, GroupState.APPROVED),
                ):
                    _drop_held(change, number)
                    change(
                        "UPDATE approvals SET state = ? WHERE group_number = ? AND state = ?"
                        " AND place IN (SELECT place FROM group_lines"
                        " WHERE group_number = ? AND state = ?)",
                        (State.LAPSED, number, State.UNUSED, number, LineState.DROPPED),
                    )
                    _mark_used(change, number)
                    continue
                # A single call he approved: one conditional change on the unused state, as
                # `authorise`'s take is, so that exactly one of the two wins (finding 4).
                # Withdrawn only where its held call is under way, to be refused once when it comes;
                # with none left to come, lapsed, so no later identical call is refused for it.
                stopped = change(
                    "UPDATE approvals SET state = ?, call = NULL"
                    " WHERE prompt = ? AND group_number IS NULL AND state = ? RETURNING number",
                    (State.WITHDRAWN, number, State.UNUSED),
                )
                for (approval_number,) in stopped:
                    if int(str(approval_number)) not in self._under_way:
                        change(
                            "UPDATE approvals SET state = ? WHERE number = ?",
                            (State.LAPSED, approval_number),
                        )
                if not stopped and change(
                    "SELECT 1 FROM approvals WHERE prompt = ? AND group_number IS NULL"
                    " AND state IN (?, ?, ?)",
                    (number, State.IN_USE, State.USED, State.UNKNOWN),
                ):
                    taken.add(number)
        if withdrawn:
            self._changed()
        self._tell_unmade(unmade)
        return Withdrawn(frozenset(taken))

    def take_line(self, number: int, line: Line) -> bool:
        """`release` calls it before it submits each line of an approved group, gated or `asks_him`
        alike (group-approval design, Interface). Finds group `number`'s held line by the line's
        digest with reads, marks it taken in the store, committed before it returns, and returns
        True; returns False for a line dropped by `withdraw`, already taken or not held on that
        group, or of a group still open or whose approval has lapsed. Once every line of the group
        is taken or dropped, the group is marked used. `hand_back` never hands back a taken line,
        and only a taken line's call passes `authorise` on the group's approval."""
        with self._store.transaction() as change:
            self._lapse(change)
            if not change(
                "SELECT 1 FROM groups WHERE number = ? AND state = ? AND lapses > ?",
                (number, GroupState.APPROVED, _text(self._clock())),
            ):
                return False
            taken = change(
                "UPDATE group_lines SET state = ?, line = NULL WHERE group_number = ? AND place ="
                " (SELECT min(place) FROM group_lines"
                " WHERE group_number = ? AND digest = ? AND state = ?)"
                " RETURNING place",
                (
                    LineState.TAKEN,
                    number,
                    number,
                    approval_digest(line.call),
                    LineState.HELD,
                ),
            )
            if not taken:
                return False
            _mark_used(change, number)
        return True

    def sweep(self) -> None:
        """Lapses each approval left unused too long, and finishes each answer to FR-72's prompt
        left unfinished. Withdraws each open prompt that `open_prompts` hides, its kept fields
        unreadable, and asks anew what it held. The core calls it once a minute."""
        with self._store.transaction() as change:
            self._lapse(change)
        unmade: list[tuple[int, Call | None]] = []
        asked: list[tuple[int, Call]] = []
        if self._withdraw_hidden(unmade, asked):
            self._changed()
        self._tell_unmade(unmade)
        self._tell_asked_anew(asked)
        self._finish_answers()

    def _withdraw_hidden(
        self, unmade: list[tuple[int, Call | None]], asked: list[tuple[int, Call]]
    ) -> bool:
        """Withdraws each open prompt whose kept fields cannot be read, logged once, so that
        nothing waits on a prompt he never sees (the review of E6.7's spoilt rows, finding 7). What
        it held is put to him in a new prompt he can see: a call prompt's call and a setting
        change are asked anew, and each call held on an update's prompt is asked alone, as B4 does
        for an answer that cannot be read. The kept update prompt stays, to open again when a
        member next acts, or to open again now where no member acts on it, as for a removal or a
        raised limit. Returns whether any prompt was withdrawn; each call prompt's call that
        could not be asked anew is put in `unmade`, with its prompt's number, and each that was in
        `asked`, with the number of the prompt it now waits at."""
        withdrawn = False
        with self._store.transaction() as change:
            for number, effect, text, shown, changed_at, changed in change(
                "SELECT number, effect, call, shown, changed_at, changed FROM prompts"
                " WHERE kind = 'call' ORDER BY number"
            ):
                if not _hidden(number, str(shown), str(changed_at)):
                    continue
                withdrawn = True
                change("DELETE FROM prompts WHERE number = ?", (number,))
                if str(effect) == _UPDATE_CONFIRMATION:
                    self._ask_held_alone(change, int(str(number)))
                elif str(effect) == SETTING_CHANGE:
                    self._ask_setting_anew(change, number, str(text), bool(changed))
                else:
                    waiting, call = self._ask_anew(change, number, str(effect), str(text))
                    if waiting is not None and call is not None:
                        asked.append((waiting.prompt, call))
                    else:
                        unmade.append((int(str(number)), call))
        return withdrawn

    def _ask_held_alone(self, change: Change, number: int) -> None:
        """Puts each call held on withdrawn update prompt `number` to him alone. One that cannot
        be read, or that no prompt can show, is dropped as `_ask_anew` drops it. A
        kept prompt that opens at once, a removal's or a raised limit's, is opened again now, since
        no member acts to open it; one that cannot be read or shown is logged and stays closed."""
        kept = change(
            "UPDATE update_prompts SET prompt = NULL WHERE prompt = ? RETURNING number, ask",
            (number,),
        )
        if not kept:
            return
        self._reopen_at_once(change, int(str(kept[0][0])), str(kept[0][1]))
        for held_number, effect, call_text in sorted(
            change(
                "DELETE FROM held_calls WHERE kept = ? RETURNING number, effect, call",
                (kept[0][0],),
            ),
            key=lambda row: int(str(row[0])),
        ):
            self._ask_anew(change, f"{number}, held call {held_number}", str(effect), str(call_text))

    def _reopen_at_once(self, change: Change, kept: int, text: str) -> None:
        """Opens kept update prompt `kept` again where it opens at once, as `keep_update_prompt`
        opens it (meta's review of E6.7 round 2, open item 1)."""
        try:
            ask = ask_from_text(text)
        except Exception:
            _log.exception("kept update prompt %s no longer parses; it stays closed", kept)
            return
        if not (ask.prompt.removes or ask.prompt.named is not None):
            return
        # Any error building the prompt leaves it closed, as `PromptNotBuilt` does, so that one
        # kept prompt does not roll back the whole sweep each minute (meta's review of e6.7-after,
        # low 5). It is built before `_open_update`, whose store errors still raise.
        try:
            build_update_prompt(ask)
        except Exception:
            _log.exception("no prompt can show kept update prompt %s; it stays closed", kept)
            return
        self._open_update(change, kept)

    def _ask_anew(
        self, change: Change, source: object, effect: str, text: str
    ) -> tuple[Waiting | None, Call | None]:
        """Asks him for a call a withdrawn prompt held, in a prompt of its own. One that cannot be
        read, or that no prompt can show, is logged, dropped and recorded as work not done, which
        nothing approved, once though the sweep runs again: prompt and held-call numbers are never
        used twice, so the record's key, which names them, finds the first run's record. Returns
        the prompt it now waits at, None where it was not asked, and the call where it could be
        read."""
        dropped = WorkEntry(
            self._clock(), effect, NONE_NEEDED, key=f"{_NOT_DONE_KEY}prompt {source}"
        )
        try:
            call = held.from_text(text)
            call_effect = Effect(effect)
        except Exception:
            _log.exception("the call held by prompt %s no longer parses; it is not made", source)
            self._record_not_done(dropped, _CALL_NOT_READ)
            return None, None
        # His settings are read outside the catch, so that a passing store error raises and the
        # sweep rolls back with the call kept; only building the prompt drops it (meta's review of
        # e6.7-after, low 5, and round 2, medium 2).
        turned_off = heads_ups_turned_off(self._named_values)
        try:
            self._prompt(call, call_effect, turned_off)
        except Exception:  # Any error building it, as `PromptNotBuilt`.
            _log.exception("no prompt can show the call held by prompt %s; it is not made", source)
            self._record_not_done(dropped, _NOT_SHOWABLE)
            return None, call
        waiting, _ = self._ask(change, call, call_effect)
        return waiting, call

    def _ask_setting_anew(self, change: Change, number: object, text: str, changed: bool) -> None:
        """Opens anew, as `ask_setting` built it, a setting change whose prompt was withdrawn. One
        that cannot be read or shown is logged, dropped and recorded as work not done, once though
        the sweep runs again, as `_ask_anew` records a call."""
        try:
            marked = marked_from_text(text)
            prompt = build_setting_prompt(marked)
        except Exception:
            _log.exception("the change held by prompt %s no longer parses; it is not asked", number)
            self._record_not_done(
                WorkEntry(
                    self._clock(),
                    SETTING_CHANGE,
                    NONE_NEEDED,
                    key=f"{_NOT_DONE_KEY}prompt {number}",
                ),
                _CHANGE_NOT_READ,
            )
            return
        change(
            "INSERT INTO prompts (digest, asker, effect, items, changed_at, changed, call, shown)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                SETTING_CHANGE + ":" + hashlib.sha256(text.encode()).hexdigest(),
                _setting_asker(marked),
                SETTING_CHANGE,
                marked.change.id,
                _text(self._clock()),
                int(changed),
                text,
                _prompt_to_text(prompt),
            ),
        )

    def _changed(self) -> None:
        for watcher in self._watchers:
            try:
                watcher()
            except Exception:
                _log.exception("a watcher of the open prompts failed")

    def _ask(self, change: Change, call: Call, effect: Effect) -> tuple[Waiting, bool]:
        """The prompt he is asked on, and whether it was opened now."""
        shown_digest = approval_digest(call)
        asker = _asker(call)
        already_open = change(
            "SELECT number, changed, call, shown FROM prompts WHERE digest = ? AND asker = ?",
            (shown_digest, asker),
        )
        reworded = False
        if already_open:
            number, changed, text, shown = already_open[0]
            if _readable_prompt(number, str(shown)) is None:
                # Hidden from `open_prompts`, so withdrawn and opened anew: nothing waits on a
                # prompt he never sees (B5). He saw none, so he is not told it changed.
                change("DELETE FROM prompts WHERE number = ?", (number,))
            elif _open_wording(int(str(number)), str(text)) == _wording(call):
                stored = held.from_text(str(text))  # It parses: `_open_wording` read it.
                # The same asker, his request or the setting (`_asker`): the newest run, session and
                # fields are kept in the stored call, so that the call his answer hands over, after
                # a restart too, holds what was found last, the item fields a setting's write is
                # judged by (E6.4). The rest stays the first ask's: the digest and wording leave out
                # the description he is shown and the event the effect is chosen from, so the newest
                # call's might be text he never saw. Another asker never gets here (lane-h's
                # security review of E6.4, fault 8 and its round 2). A joiner that brings no fields,
                # such as a background session's call, which has no action, leaves the held call's
                # fields, run and session as they are: else the write his approval makes would be
                # kept with no fields, a later run with the first fields would not find it, and he
                # would be asked again and the write made twice (meta's review of E6.4's changes to
                # other lanes' modules, item 4).
                newest = (
                    stored
                    if call.asked_by.fields is None
                    else replace(
                        stored,
                        asked_by=replace(
                            stored.asked_by,
                            setting_run=call.asked_by.setting_run,
                            session=call.asked_by.session,
                            fields=call.asked_by.fields,
                        ),
                    )
                )
                change(
                    "UPDATE prompts SET call = ? WHERE number = ?", (held.to_text(newest), number)
                )
                return Waiting(int(str(number)), bool(changed)), False
            else:
                # The digest leaves the kind and the line out, but he is told the line, and the
                # kind decides how the call's end is told. So the prompt that holds another of
                # either is withdrawn, and a tap on it approves nothing.
                change("DELETE FROM prompts WHERE number = ?", (number,))
                reworded = True
        # Kept on the row, so that a switch he changes later leaves this prompt's wording as it is.
        turned_off = heads_ups_turned_off(self._named_values)
        # A call no prompt can show is refused here, not held.
        prompt = self._prompt(call, effect, turned_off)
        items = _items(call)
        is_changed = reworded
        # Without an item, or with an effect that is not known, two calls may be two actions. Only
        # the same asker's prompt is replaced, because another's stays apart (fault 8).
        if call.items and effect is not Effect.UNKNOWN:
            replaced = change(
                "DELETE FROM prompts WHERE effect = ? AND items = ? AND asker = ?"
                " RETURNING number",
                (effect, items, asker),
            )
            approved = change(
                "SELECT 1 FROM approvals WHERE effect = ? AND items = ? AND state = ?"
                " AND asker = ?",
                (effect, items, State.UNUSED, asker),
            )
            is_changed = bool(reworded or replaced or approved)
        rows = change(
            "INSERT INTO prompts"
            " (digest, asker, effect, items, changed_at, changed, call, shown, heads_ups_off)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING number",
            (
                shown_digest,
                asker,
                effect,
                items,
                _text(self._clock()),
                int(is_changed),
                held.to_text(call),
                _prompt_to_text(prompt),
                _heads_ups_text(turned_off),
            ),
        )
        return Waiting(int(str(rows[0][0])), is_changed), True

    def _lapse(self, change: Change) -> None:
        now = _text(self._clock())
        change(
            "UPDATE approvals SET state = ?, call = NULL WHERE state IN (?, ?) AND lapses <= ?",
            (State.LAPSED, State.UNUSED, State.WITHDRAWN, now),
        )
        lapsed = change(
            "UPDATE groups SET state = ? WHERE state = ? AND lapses <= ? RETURNING number",
            (GroupState.LAPSED, GroupState.APPROVED, now),
        )
        for (number,) in lapsed:  # Never handed back now, so no words of them are kept.
            change(
                "UPDATE group_lines SET line = NULL WHERE group_number = ? AND state = ?",
                (number, LineState.HELD),
            )

    def _answer_group(
        self,
        change: Change,
        number: int,
        now: datetime,
        lapses: datetime | None,
        choice: int | None,
    ) -> GroupAnswer:
        """His answer to group `number`'s prompt, already taken out of the open prompts, inside
        `answer`'s transaction (group-approval design, Interface). The approval entry is added to
        the records first, with the group's whole list as he was shown it; then, on approval, the
        group keeps its lapse time and who approved it, and each gated line gets its row of the
        group's approval, matched only once the line is taken; on a refusal every line is dropped.
        Returns what `release` is given. Raises `RuntimeError` where no `release` was given, and a
        `ChoiceNotTaken` where the choice does not fit, before anything is kept."""
        if self._release is None:
            raise RuntimeError("the gate takes no group's answer before the release is given")
        approved = lapses is not None
        ((run_id, setting_id, check, shown),) = change(
            "SELECT run_id, setting_id, check_name, shown FROM groups WHERE number = ?",
            (number,),
        )
        held_lines = change(
            "SELECT place, digest, line FROM group_lines WHERE group_number = ? AND state = ?"
            " ORDER BY place",
            (number, LineState.HELD),
        )
        prompt = _group_prompt(str(shown))
        taken_choice = _choice_taken(prompt, approved=approved, choice=choice)
        entry = self._records.add_approval(
            ApprovalEntry(
                time=now,
                approved=approved,
                shown=shown_fields(prompt),
                digests=tuple(str(shown_digest) for _, shown_digest, _ in held_lines),
                heads_up=prompt.heads_up,
                lapses=lapses,
                choice=None if taken_choice is None else prompt.choices[taken_choice],
                choice_place=taken_choice,
            )
        )
        run = str(run_id)
        setting = None if setting_id is None else str(setting_id)
        check_name = None if check is None else str(check)
        if lapses is None:
            change(
                "UPDATE groups SET state = ?, shown = NULL WHERE number = ?",
                (GroupState.REFUSED, number),
            )
            _drop_held(change, number)
            return GroupAnswer(number, run, setting, False, check=check_name)
        approved_by = approval(entry)
        change(
            "UPDATE groups SET state = ?, shown = NULL, lapses = ?, approved_by = ?"
            " WHERE number = ?",
            (GroupState.APPROVED, _text(lapses), approved_by, number),
        )
        lines: list[Line] = []
        for place, _, text in held_lines:
            line = line_from_text(str(text))
            lines.append(line)
            if is_gated(line.effect) and line.effect is not Effect.DELETING_FOR_GOOD:
                change(
                    "INSERT INTO approvals (digest, effect, items, approved_by, state, lapses,"
                    " wording, asker, run, held_by, group_number, place)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        digest(line.call),
                        line.effect,
                        _items(line.call),
                        approved_by,
                        State.UNUSED,
                        _text(lapses),
                        _bound(line.call),
                        _asker(line.call),
                        _run(line.call),
                        _held_by(line.call),
                        number,
                        place,
                    ),
                )
        if not lines:
            _mark_used(change, number)
        return GroupAnswer(number, run, setting, True, tuple(lines), lapses, check_name)

    def _held_answer(self, number: int) -> GroupAnswer:
        """An approved group's lines not yet taken, as `hand_back` gives them to `release`."""
        ((run_id, setting_id, check, lapses),) = self._store.rows(
            "SELECT run_id, setting_id, check_name, lapses FROM groups WHERE number = ?",
            (number,),
        )
        lines = tuple(
            line_from_text(str(text))
            for (text,) in self._store.rows(
                "SELECT line FROM group_lines WHERE group_number = ? AND state = ?"
                " ORDER BY place",
                (number, LineState.HELD),
            )
        )
        return GroupAnswer(
            number,
            str(run_id),
            None if setting_id is None else str(setting_id),
            True,
            lines,
            datetime.fromisoformat(str(lapses)),
            None if check is None else str(check),
        )

    def _mend_records(self) -> None:
        """Ends each work entry the last run left open, from the state of its approval. A work entry
        ended failed drops its pending read of a sent copy in the same transaction, because a stop
        between `Writes._finish`'s two steps would otherwise leave that read to be made for a send
        that failed (meta's review of E4.3's fix round, fault 4). Work ended unknown keeps its
        pending read, because the send may have gone."""
        for work in self._records.unfinished_work():
            states = {
                _state(state)
                for (state,) in self._store.rows(
                    "SELECT state FROM approvals WHERE approved_by = ?", (work.entry.approved_by,)
                )
            }
            outcomes = {
                Outcome.UNKNOWN if state is None else _OUTCOMES.get(state, Outcome.UNKNOWN)
                for state in states
            }
            outcome = outcomes.pop() if len(outcomes) == 1 else Outcome.UNKNOWN
            self._records.finish_work(
                work.number, outcome, self._clock(), ends_pending=outcome is Outcome.FAILED
            )


_NOT_CARRIED_OUT = (
    "His answer to the prompt was recorded, but what it answered can no longer be read back, so it"
    " was not carried out."
)
"""Why an answer whose kept change or update no longer parses is recorded as work not done (B4)."""


_CALL_NOT_READ = (
    "The call was approved or held for his answer, but it can no longer be read back, so it was"
    " not carried out."
)
"""Why a call he approved, or one held on his answer, that no longer parses is recorded as work not
done (the review of E6.7's spoilt rows, finding 2)."""


_NOT_SHOWABLE = "No prompt can show the held call now, so it was not put to him and not carried out."
"""Why a held call step 3 would put to him alone, which no prompt can show, is recorded as work not
done (finding 4)."""


_CHANGE_NOT_READ = (
    "A setting change waited for his answer, but it can no longer be read back, so it was not put"
    " to him again and not made."
)
"""Why a setting change on a prompt the sweep withdrew, which cannot be read or shown, is recorded
as work not done (meta's review of e6.7-after, low 6)."""

_NOT_DONE_KEY = "gate not done: "
"""The start of the idempotency key of each "not done" record the gate writes, which names the
prompt and answer, so that a step run twice finds the record of the first run (finding 3)."""


SETTING_CHANGE = "FR-72 setting change"
"""The prompts table's mark for FR-72's prompt, in place of a call's effect; its call column holds
the marked change as text."""


_UPDATE_CONFIRMATION = "FR-72 update confirmation"
"""The prompts table's mark for FR-72's prompt an update brings; its call column holds the kept
prompt as text (`settings.update.ask_to_text`)."""

_NO_CALL = ""
"""The prompts table's asker for FR-72's prompts, which hold no call and so no asker (`_asker`):
each is told apart by its digest, and its effect column is a mark no call's effect is. An offer's
prompt has `_OFFER` in its place."""

_OFFER = "offer"
"""The prompts table's asker for FR-72's prompt that an offer opened (`Gate.ask_setting`). No call's
asker is this, since `_asker` gives a JSON list."""


def _setting_asker(
    marked: NeedsConfirmation[Setting] | NeedsConfirmation[NamedValue],
) -> str:
    """The prompts table's asker for a setting change's prompt: `_OFFER` for an offer, which
    `offer_setting` alone marks by the route "gate confirmation", the route it is stored by once he
    confirms it; `_NO_CALL` for a change by any other route."""
    return _OFFER if marked.route is SettingRoute.GATE_CONFIRMATION else _NO_CALL


class _Confirmed:
    """His settings as `deciding` reads them, with one waiting member taken as confirmed: what his
    confirmation would let it do."""

    def __init__(self, source: deciding.SettingsSource, member: Member) -> None:
        self._source = source
        self._member = member

    def current(self, setting_id: str) -> Setting:
        setting = self._source.current(setting_id)
        if setting_id != self._member.setting_id:
            return setting
        if self._member.part_id is None:
            return replace(setting, waiting=False)
        parts = tuple(
            replace(p, waiting=False) if p.id == self._member.part_id else p
            for p in setting.parts
        )
        return replace(setting, parts=parts)

    def in_force(self, setting_id: str, at: datetime) -> Setting:
        return self._source.in_force(setting_id, at)

    def in_force_as_now(self, setting_id: str, queued_at: datetime) -> Setting:
        return self._source.in_force_as_now(setting_id, queued_at)


class _ConfirmedNamed(_Confirmed):
    """`_Confirmed` over a source that gives his named values, which it passes on, so that the send
    check's numbers he stored hold for a held call as for any other (`deciding.send_limits`)."""

    def __init__(self, source: deciding.SettingsSource, member: Member) -> None:
        super().__init__(source, member)
        self._named = cast(deciding.NamedValues, source)

    def named_value(self, value_id: str) -> NamedValue:
        return self._named.named_value(value_id)


def _confirmed(source: deciding.SettingsSource, member: Member) -> _Confirmed:
    """His settings with `member` taken as confirmed, giving his named values where `source` does:
    a source that gives none leaves the first defaults (`deciding.NamedValues`)."""
    if isinstance(source, deciding.NamedValues):
        return _ConfirmedNamed(source, member)
    return _Confirmed(source, member)


def _approved_by(decision: deciding.Decision | None) -> str | None:
    """What approves the call ahead of time, as its work entry names it, or None where he must be
    asked: as `deciding.approval_of` names it, from the one decision the gate also reads for a held
    call and a barred send. Only a stored setting approves, by the version that decided (records
    R-101)."""
    return None if decision is None else deciding.approval_of(decision)


def _barred_send(decision: deciding.Decision | None) -> BarredSend | None:
    """`BarredSend` where `deciding` bars the call, a message the send check stops (unasked-work
    R-206), else None."""
    if decision is None or decision.outcome is not deciding.Outcome.BARRED:
        return None
    return BarredSend(decision)


_KEPT = (
    "SELECT number, ask, prompt FROM update_prompts"
    " WHERE prompt IS NULL OR prompt NOT IN (SELECT prompt FROM answers) ORDER BY number DESC"
)
"""The kept update prompts a call may be held on, latest first: one he has answered takes no more."""


def _cut_off(number: object, effect: object, items: object, approved_by: object) -> UnknownOutcome:
    """A call a stop cut off, as he is told of it. Where its stored effect or items can no longer
    be read, it is logged and told with what could be read: the effect as not known, no items."""
    try:
        read_effect = Effect(str(effect))
    except ValueError:
        _log.exception("the effect of cut-off approval %s cannot be read; told as unknown", number)
        read_effect = Effect.UNKNOWN
    try:
        listed = json.loads(str(items))
        if not isinstance(listed, list):
            raise ValueError(f"not a list of items: {type(listed).__name__}")
        read_items = tuple(str(item) for item in cast("list[object]", listed))
    except (ValueError, RecursionError):
        _log.exception("the items of cut-off approval %s cannot be read; told without", number)
        read_items = ()
    return UnknownOutcome(read_effect, read_items, str(approved_by))


def _state(text: object) -> State | None:
    """An approval's stored state, or None, logged, where it can no longer be read."""
    try:
        return State(str(text))
    except ValueError:
        _log.exception("an approval's state %r cannot be read; its work ends as unknown", text)
        return None


def _open_wording(number: int, text: str) -> str | None:
    """The wording of the call an open prompt holds, or None where it no longer parses, so that a
    new call withdraws that prompt rather than every call being refused on it."""
    try:
        return _wording(held.from_text(text))
    except Exception:
        _log.exception("the call held by prompt %s no longer parses; it is withdrawn", number)
        return None


def _hidden(number: object, shown: str, changed_at: str) -> bool:
    """Whether `open_prompts` leaves an open prompt out, its kept fields unreadable; logged."""
    try:
        _prompt_from_text(shown)
        datetime.fromisoformat(changed_at)
    except Exception:
        _log.exception("the fields kept for open prompt %s cannot be read; it is withdrawn", number)
        return True
    return False


def _readable_prompt(number: object, shown: str) -> Prompt | None:
    """The fields kept for an open prompt, or None, logged, where they cannot be read: such a
    prompt is left out of `open_prompts`, so he never sees it."""
    try:
        return _prompt_from_text(shown)
    except Exception:
        _log.exception("the fields kept for open prompt %s cannot be read", number)
        return None


def _prompt_to_text(prompt: Prompt) -> str:
    """A prompt as it was built, kept with it in the gate's store so that what he was shown is what
    is listed and recorded (meta's review of E6.7, faults 10 and 11)."""
    return json.dumps(
        {
            "kind": prompt.kind.value,
            "fields": [[f.name, [_value_to_body(v) for v in f.values]] for f in prompt.fields],
            "heads_up": list(prompt.heads_up),
            "description": prompt.description,
            "choices": list(prompt.choices),
            "heading": prompt.heading,
            "can_put_off": prompt.can_put_off,
        },
        ensure_ascii=False,
    )


def _prompt_from_text(text: str) -> Prompt:
    """The inverse of `_prompt_to_text`."""
    body = json.loads(text)
    return Prompt(
        kind=PromptKind(body["kind"]),
        fields=tuple(
            Field(str(name), tuple(_value_from_body(v) for v in values))
            for name, values in body["fields"]
        ),
        heads_up=tuple(map(str, body["heads_up"])),
        description=body["description"],
        choices=tuple(map(str, body["choices"])),
        heading=body["heading"],
        can_put_off=bool(body["can_put_off"]),
    )


def _value_to_body(value: str | Text | Attachment) -> str | dict[str, str]:
    if isinstance(value, Text):
        return {"text": value.words}
    if isinstance(value, Attachment):
        return {"attachment": value.name, "content": b64encode(value.content).decode("ascii")}
    return value


def _value_from_body(body: str | dict[str, str]) -> str | Text | Attachment:
    if isinstance(body, str):
        return body
    if "text" in body:
        return Text(body["text"])
    return Attachment(body["attachment"], b64decode(body["content"]))


def _drop_held(change: Change, number: int) -> None:
    """Drops each line still held on group `number`."""
    change(
        "UPDATE group_lines SET state = ?, line = NULL WHERE group_number = ? AND state = ?",
        (LineState.DROPPED, number, LineState.HELD),
    )


def _mark_used(change: Change, number: int) -> None:
    """Marks approved group `number` used once no line of it is held."""
    change(
        "UPDATE groups SET state = ? WHERE number = ? AND state = ? AND NOT EXISTS"
        " (SELECT 1 FROM group_lines WHERE group_number = ? AND state = ?)",
        (GroupState.USED, number, GroupState.APPROVED, number, LineState.HELD),
    )


def _group_prompt(shown: str) -> Prompt:
    group = group_from_text(shown)
    return Prompt(PromptKind.GROUP, group_fields(group), group=group)


def _check_line_effects(lines: Sequence[Line], effect_of: Callable[[Call], Effect]) -> None:
    """Refuses, with `PromptNotBuilt`, a line whose effect is not the one `effect_of` computes for
    its call, before the lines are counted, so that a gated line its maker calls ungated is not
    counted as ungated and kept off the group (many-items R-207; group-approval design,
    Interface)."""
    for line in lines:
        try:
            computed = effect_of(line.call)
        except Exception as error:
            raise PromptNotBuilt(
                "a line whose effect cannot be computed is not put on a group"
            ) from error
        if computed != line.effect:
            raise PromptNotBuilt(
                "a line whose effect is not its call's is not put on a group, since the count and"
                " the prompt go by its effect (group-approval design, Interface)"
            )


def _check_line_action(line: Line) -> None:
    """Refuses a line whose action is not its call's, with `ValueError`, as `authorise` refuses one
    before a setting is asked. A call that does not say enough to check is not the maker's fault:
    as in `authorise`, it goes on as one no setting approves."""
    if line.action is None or row_of(line.effect) is None:
        return
    try:
        _check_action(line.call, line.effect, line.action)
    except Untold:
        pass


def _heads_ups_text(turned_off: frozenset[HeadsUp]) -> str:
    return json.dumps(sorted(heads_up_name(kind) for kind in turned_off))


def _wording(call: Call) -> str:
    """The words an approval of his is for: the request's kind and the line on what is done
    instead."""
    return json.dumps([call.kind, call.instead_of])


def _asker(call: Call) -> str:
    """Who asked, as an open prompt and an approval of his are told apart by beside the digest: his
    request's ID, or the setting's ID. The run, the session and the fields found are left out,
    because a later run of the same setting, or a later session under the same request, asks for the
    same work and finds them afresh: it joins the open prompt, and his approval holds for it
    (lane-h's security review of E6.4, fault 8, round 2), save where `_run` binds the approval to
    the run whose write is keyed by it. `writes.submit` refuses a call that names both."""
    asked_by = call.asked_by
    return json.dumps([asked_by.request, asked_by.setting])


def _run(call: Call) -> str | None:
    """The setting's run an approval of his holds only for, beside its asker; None where it holds
    for every run of the asker. That is the call's run where the call is a setting's run's, not
    his request's, and comes with no item fields: `writes._key` keys such a write by its run, so a
    later run that took the approval would write under its own key, where the held call he approved
    does not look, and the held call would ask him again and make the write twice (meta's
    second-round review of E6.4, item 2). A call with fields is keyed by its setting, and a later
    run with fields may take the approval, since the held call then finds its write
    (`Writes.submit`'s first look under the setting's key). A call with fields never takes an
    approval bound to a run, nor one with none an approval that is not: each would write under
    another key than the held call's.

    `writes.submit` gives the gate each call with the fields it keeps or with none, so the fields
    say how its write is keyed; the held call his answer stores is the one his approval is bound
    by."""
    asked_by = call.asked_by
    return asked_by.setting_run if _unasked(call) and asked_by.fields is None else None


def _held_by(call: Call) -> str:
    """Who asked for a held call, its run, session and fields included, as `taken_approval` matches
    it: kept with his approval after the held call itself is dropped. The fields are the hashes a
    work entry keeps, and no content of the call."""
    asked_by = call.asked_by
    return json.dumps(
        [
            asked_by.request,
            asked_by.setting_run,
            asked_by.session,
            asked_by.setting,
            asked_by.fields,
        ]
    )


def _bound(call: Call) -> str:
    """What an approval of his is matched by beside the call's digest: its wording and, for a call
    that reads its item first, the digest with what it showed of the read. A hash, because it is
    kept after the held call and its content are dropped. A call with no read hashes its wording
    alone, so that an approval already stored still matches."""
    bound = _wording(call)
    if call.before:
        bound += approval_digest(call)
    return hashlib.sha256(bound.encode("utf-8")).hexdigest()


def _items(call: Call) -> str:
    return json.dumps([item.item for item in call.items])


def _text(time: datetime) -> str:
    """In one form throughout, because the store compares these texts."""
    return time.astimezone(UTC).isoformat(timespec="microseconds")


def _unasked(call: Call) -> bool:
    """Work a setting's run asks for, with no request of his behind it (`Writes.submit_unasked`)."""
    return call.asked_by.setting_run is not None and call.asked_by.request is None


def _check_action(call: Call, effect: Effect, action: deciding.Action) -> None:
    """Refuses an action that is not the one the call carries out, because a setting approves a call
    only as `deciding` decided it (project R-125): the row, whose setting decides, the effect and,
    for a message or a calendar call, its recipients. Who asked is checked by `writes.submit`, the
    only caller of `authorise` and `preview`, before either is reached (lane-h's security review of
    E6.4, fault 9)."""
    row = row_of(effect)
    if action.category is not None and action.row.name != CATEGORISING_ROW:
        # Only the categorising row is narrowed by a category: on another row it would be a way
        # past a part he set (meta's review of db9102b8, item 1).
        raise ValueError(f"not the action of this call: a category on the row {action.row.name}")
    # The whole row, its gating and level too, so that no maker passes a gated row as ungated or
    # at another level under its name (the lead's review of task A, item 1).
    allowed = () if row is None else (row, *map(settings.row, _setting_rows(call, effect, action)))
    if action.row not in allowed:
        raise ValueError(f"not the action of this call: the row {action.row.name} for {effect}")
    if action.effect not in _ACTION_EFFECTS.get(effect, frozenset()):
        raise ValueError(f"not the action of this call: {action.effect} for {effect}")
    if action.row.name == MARKETING_ROW and effect is not Effect.MOVING_A_MESSAGE:
        raise Untold  # Into Deleted Items or Junk Email: only he approves it, so he is asked.
    if call.content is not None:
        sent_to = {a.lower() for a in (*call.content.to, *call.content.cc, *call.content.bcc)}
    elif effect in CALENDAR:
        sent_to = {a.lower() for a in calendar_reached(call, effect)}
        if action.effect not in _calendar_effects(call, effect, sent_to):
            raise ValueError(f"not the action of this call: {action.effect} for this call")
    elif effect is Effect.SETTING_REPLIES_OR_FORWARDING:
        carried, sent_to = _replies_or_forwarding(call)
        if action.effect is not carried:
            raise ValueError(f"not the action of this call: {action.effect} for this call")
    else:
        return
    if sent_to != {a.lower() for a in action.recipients}:
        raise ValueError("not the action of this call: other recipients")
    if may_forward_a_lone_event(call):  # Only a prompt tells him what such a forward loses.
        raise Untold


def _replies_or_forwarding(call: Call) -> tuple[deciding.Effect | None, set[str]]:
    """The one effect of its row a call of "setting automatic replies or forwarding" carries, by
    its command, and whom it reaches. Automatic replies are a send to whoever writes to him, so to
    no one known, and `deciding` asks for them (R-181). The mailbox's forwarding reaches the
    address it sets, none where it clears it or keeps the one already set. Any other call is
    None, so that every effect is refused for it (fail closed): no call of the row forwards by an
    inbox rule yet, since `writes` leaves a rule that forwards unknown."""
    command = call.command
    if (command.route, command.name) == (Route.MGRAPHCTL, "mailbox oof set"):
        return deciding.Effect.SEND, set()
    if (command.route, command.name) == (Route.EXCHANGE, "Set-Mailbox"):
        address = command.inputs().get("ForwardingSmtpAddress")
        if address is None:
            return deciding.Effect.MAILBOX_FORWARDING, set()
        if not isinstance(address, str):
            return None, set()
        bare = address.removeprefix("smtp:").removeprefix("SMTP:").strip().lower()
        return deciding.Effect.MAILBOX_FORWARDING, {bare} if bare else set()
    return None, set()


CATEGORISING_ROW = deciding.CATEGORISING_ROW
"""A setting's row whose calls' effect has a row of its own: putting a category on an event by a part
he sets (unasked-work R-235), whose call changes the event's categories alone and so has the effect
of an event changed with no message (E8.6 outcome 3)."""

MARKETING_ROW = "moving-marketing-out-of-the-inbox"
"""A setting's row whose calls' effect has a row of its own: moving a message that is marketing, a
cold pitch or an automatic notification out of his inbox, which is a move of one message."""

_MOVES = frozenset({Effect.MOVING_A_MESSAGE, Effect.MOVING_TO_DELETED_ITEMS_OR_JUNK})


def _setting_rows(call: Call, effect: Effect, action: deciding.Action) -> tuple[str, ...]:
    """The rows besides its effect's whose setting may decide the call. The marketing row, for a
    move of one message and no other call of the moves' effects, such as one that makes a folder.
    The gate cannot check that the message is the one the setting decided, since the action carries
    no ID. The categorising row, for
    softeria's update-calendar-event whose body is the event's categories and nothing else
    (`EventChange(categories=...)`, C10), as a list of texts that holds the category the action
    carries, the one its setting decided (meta's review of b1c9b811, items 1 and 2). The rest of the
    list is the categories the event had, which the gate cannot check: so an empty list, which
    would take them all off, a list without the category and an action that carries none are
    refused, and the route is checked with the name."""
    command = call.command
    if effect in _MOVES:
        return (MARKETING_ROW,) if moves_one_message(command) else ()
    if (
        effect is not Effect.EVENT_WITHOUT_A_MESSAGE
        or command.route is not Route.SOFTERIA
        or command.name != "update-calendar-event"
        or action.category is None
    ):
        return ()
    body = command.inputs().get("body")
    if not isinstance(body, dict) or body.keys() != {"categories"}:
        return ()
    categories = cast(dict[str, object], body)["categories"]
    if not isinstance(categories, list):
        return ()
    listed = cast(list[object], categories)
    if not all(isinstance(each, str) for each in listed) or action.category not in listed:
        return ()
    return (CATEGORISING_ROW,)


def _calendar_effects(
    call: Call, effect: Effect, reached: set[str]
) -> frozenset[deciding.Effect]:
    """Which of its row's effects a calendar call carries out, by whom it reaches: a call that sends
    or grants is never taken as one that does not, because `deciding` tests recipients and access
    only under the effects that name them (deciding spec R-181)."""
    row = _ACTION_EFFECTS[effect]
    if effect is Effect.SHARING_HIS_CALENDAR:
        grant = frozenset({deciding.Effect.GRANT_ACCESS})
        return row - grant if removes_access(call) else grant
    if not reached:
        return row - _SENDING
    if call.command.name == "forward-calendar-event":
        return frozenset({deciding.Effect.FORWARD})  # Only it tests a forward outside (R-181).
    return row & _SENDING


def _choice_taken(prompt: Prompt, *, approved: bool, choice: int | None) -> int | None:
    """The place of the choice an answer takes, or None for a refusal or a prompt without choices.
    Raises a `ChoiceNotTaken` inside the answer's transaction, so that nothing is kept."""
    if not approved or not prompt.choices:
        if approved and choice is not None:
            raise ChoiceNotOffered(f"this prompt offers no choice {choice}")
        return None
    if choice is None:
        if len(prompt.choices) > 1:
            raise ChoiceNeeded("this prompt is approved only by one of its choices")
        choice = 0
    if not 0 <= choice < len(prompt.choices):
        raise ChoiceNotOffered(f"this prompt offers no choice {choice}")
    raise ChoiceNotYet("the gate cannot yet carry out a chosen alternative")


def _call_or_none(number: object, text: object) -> Call | None:
    """The call a prompt's row holds, or None where it no longer parses."""
    try:
        return held.from_text(str(text))
    except Exception:
        _log.exception("the call held by prompt %s no longer parses", number)
        return None
