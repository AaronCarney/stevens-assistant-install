"""Runs: work on more than one item, which a tap, the stop word or his words can stop (Stevens
project, `docs/areas/assistant/areas/many-items/design/group-runs.md`; many-items R-98, R-212;
chains `confirm_group`, `stop_work` and `leave_for_him`). `Runs.release` waits for E8.3 wave 3b's
next task."""

from __future__ import annotations

import logging
import secrets
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from types import MappingProxyType
from typing import cast

from stevens_assistant import deciding
from stevens_assistant.calls import Asker, Call
from stevens_assistant.chains import run as run_chain
from stevens_assistant.chains.alert_him import Alert, Dropped, Sent
from stevens_assistant.chains.confirm_group import Confirming, confirm_group
from stevens_assistant.chains.leave_for_him import items_left_alert_for_run
from stevens_assistant.chains.stop_work import Halt, Stop, stop_work
from stevens_assistant.gate import approvals
from stevens_assistant.gate import (
    Gate,
    GroupAnswer,
    GroupWaiting,
    Left,
    Line,
    NoGroup,
    PromptNotBuilt,
    RepeatRefused,
    Scope,
    Waiting,
)
from stevens_assistant.m365.errors import M365Error, OutcomeUnknown, SignInNeedsHim
from stevens_assistant.records import ItemShown, LeftForHimReason, LeftMark, Records
from stevens_assistant.writes import AlreadyDone, Barred, Done, Result

_log = logging.getLogger(__name__)


class RunKind(StrEnum):
    REQUEST = "request"
    """One request of his on more than one item."""
    SETTING = "setting"
    """One start of a setting's work on more than one item."""
    RELEASE = "release"
    """An approved group carried out as a run of its own, because the run that put it to him has
    ended, a setting's run at once or any run before a restart (group-runs design, B4)."""


class Stopped(Exception):
    """The run was stopped, so the call was not sent (many-items R-212)."""


class SendBarred(Exception):
    """The send check barred the line's message (unasked-work R-90, R-204 or R-205; R-206): it was
    not sent and he was not asked, and `Writes.bar` has recorded it as not done. Not an
    `M365Error`: CH-119's six are the ways a call to Microsoft fails, and our own check is not one
    (meta's ruling of 2026-12-22 21:25, which replaced that of 20:55). A chain catches it with them
    as `CALL_NOT_MADE`, so that it goes on past a barred line as past any failed call. Its text is
    fixed and names no address, setting or limit (records CH-14)."""

    def __init__(self) -> None:
        super().__init__("not sent: a limit on sending barred it")


CALL_NOT_MADE = (M365Error, SendBarred)
"""What a chain catches for a line's call that failed or was barred, from `Run.submit` or from the
`submit` a run's chain is given, before it goes on to the next line."""


class ItemState(StrEnum):
    DONE = "done"
    WAITING = "waiting for his approval"
    NOT_FINISHED = "not finished"
    NOT_REACHED = "not reached"
    """The work ended before it came to the item (reports R-216, "does not finish or reach")."""
    LEFT = "left for him"


class NotDoneReason(StrEnum):
    """Why an item is not done, apart from being left for him (`LeftForHimReason`): plain words he
    can read (reports R-241, R-242; group-runs design, "Order of steps" and "When a step fails").
    A fixed set, so that no error's type, message or text can reach him or a `RunEnd` (records
    CH-14). An item waiting for his approval has its state and prompt number, and no reason."""

    STOPPED = "stopped by you"
    APPROVED_BEFORE_STOP = (
        "You approved this before you said stop, so it was already being done."
        " The dashboard's history shows how it went."
    )
    """His approval of the item's call was taken by that call before his stop, so the change goes on
    (many-items R-212) and its outcome is in the history (dashboard FR-64), not this report
    (reports R-243). Meta's wording, 2026-12-22 21:00 (E8.3 wave 4, finding 4)."""
    CALL_FAILED = "a change to it failed"
    """The call failed."""
    OUTCOME_UNKNOWN = "whether the change to it was made is not known"
    """The call's outcome is unknown, such as a call the core's stop cut off (approvals R-127)."""
    SIGN_IN_EXPIRED = "your sign-in had expired"
    CHECK_NOT_COMPLETED = "a check on it could not be completed"
    CHANGED = "it changed after you approved it"
    """A maker's check found an item changed after he was shown it (group-runs design, "Order of
    steps", A3)."""
    REPEAT_UNKNOWN = "an earlier try at it has no known outcome"
    """A line `confirm_group` set apart (approvals R-127)."""
    NOT_SHOWN = "it could not be shown to you for approval"
    REFUSED = "you did not approve it"
    EARLIER_NOT_DONE = "a change it depended on was not made"
    """A line marked `needs_earlier` whose earlier lines were not all done (group-runs design,
    "Order of steps", A3)."""
    LAPSED = "your approval lapsed"
    FLOOD_LIMIT = "the limit on one sender was reached"
    ANSWERS_AUTOMATIC_MAIL = "it would answer mail sent automatically"
    """The send check barred it by unasked-work R-90."""
    DAILY_ADDRESS_LIMIT = "today's limit on messages to one address was reached"
    """The send check barred it by unasked-work R-204."""
    THREAD_ADDRESS_LIMIT = "the limit on messages to one address in this thread was reached"
    """The send check barred it by unasked-work R-205."""
    USAGE_LIMIT = "your Claude usage limit was reached"
    ERROR = "the work ended in an error"


@dataclass(frozen=True)
class ItemOutcome:
    item: str
    """The item's ID: for a line, `line.call.items[0].item`, or "" where the call names no item yet
    (group-runs design, Data)."""
    state: ItemState
    reason: NotDoneReason | LeftForHimReason | None = None
    """Why it is not done (reports R-241, R-242), or why it was left for him. None for an item done
    or waiting."""
    counted_as: tuple[str, ...] = ()
    """For a done item, every kind of action it was counted under; an item given two actions is in
    both counts (R-240)."""
    prompt: int | None = None
    """For an item waiting for him, the prompt's number."""
    shown: ItemShown | None = None
    """How the item is shown, from its line or its mark, for the alert and the report."""

    def __post_init__(self) -> None:
        reason = cast(object, self.reason)  # At runtime a caller may pass any text.
        if reason is not None and not isinstance(reason, NotDoneReason | LeftForHimReason):
            raise TypeError("an item's reason is a NotDoneReason or a LeftForHimReason, not text")


@dataclass(frozen=True)
class RunEnd:
    """What a run's end hands `report_run` (group-runs design, Data). `report_run` and the report's
    form are E8.4's."""

    run_id: str
    kind: RunKind
    setting_id: str | None
    stopped: bool
    items: tuple[ItemOutcome, ...]
    asked_by: Asker | None = None
    """For a request's run, the session that asked, which its report goes to."""
    suggestions: tuple[int, ...] = ()
    """For a setting's run, the numbers of the prepared suggestions it made, listed in the day's
    report as one group."""
    failed: bool = False
    """Whether an error other than his stop left the run's `with` (meta's ruling of 2026-12-22
    23:07)."""


class Run:
    """One run in progress. Made only by `Runs.start` or `Runs.release`. The work that starts it
    holds it in a `with`, whose exit calls `end()` on every path, an error included, unless
    `wait_for` handed the run to `Runs` (group-runs design, Interface). On an error other than
    `Stopped`, the items not reached, held lines included, are listed not finished, no group opens,
    and each one's reason is `NotDoneReason.ERROR`, which carries no type, message or text of the
    error, since its message could hold mail content (records CH-14)."""

    id: str
    kind: RunKind
    setting_id: str | None

    def __init__(self, state: _State) -> None:
        self._state = state
        self.id = state.id
        self.kind = state.kind
        self.setting_id = state.setting_id

    def __enter__(self) -> Run:
        return self

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None, trace: object) -> None:
        self._state.exit(error)

    @property
    def stopped(self) -> bool:
        """Whether he stopped the run: the state `submit` reads, under the same lock, so that the
        two never disagree. Work between calls, such as listing his calendars, reads it to end a
        stopped run before its next read (meta's ruling of 2026-12-22 23:07)."""
        with self._state.lock:
            return self._state.stopped

    def submit(self, line: Line) -> Result:
        """The only way a run's call reaches `submit_call`; the line's `counted_as` goes to its
        item's outcome. Raises `Stopped`, sending nothing, once the run is stopped, and the item is
        listed not finished with `NotDoneReason.STOPPED`; a call already handed on before the stop
        finishes. The line's action goes with its call, so that `deciding` can find the setting
        that approves it (finding 8). A message the send check bars is listed not finished with its
        rule's reason, and `SendBarred` is raised."""
        return self._state.submit(line)

    def leave(
        self,
        item: str,
        shown: ItemShown,
        reason: LeftForHimReason,
        named_by_him: bool,
        emergency: bool = False,
    ) -> bool:
        """`leave_for_him`: marks the item left, with how it is shown and its reason, and returns
        True; returns False, leaving nothing, where he named the item himself (assistant FR-77).
        `emergency` marks an item whose alert is an emergency (unasked-work FR-89), which the run's end
        alerts whatever the setting's field. It holds the run's lock, so that a mark comes before
        the run's end, which lists and alerts it, or after; after, it raises RuntimeError and marks
        nothing, since the mark would be in neither the `RunEnd` nor the alert."""
        return self._state.leave(item, shown, reason, named_by_him, emergency)

    def suggest(self, suggestion: int) -> None:
        """A setting's run only: adds the number of a suggestion it prepared, for
        `RunEnd.suggestions` (group-runs design, B5)."""
        self._state.suggest(suggestion)

    def waiting(self, item: str, prompt_number: int) -> None:
        """The item's call waits for his approval; the run goes on (`carry_out_request` 7c)."""
        self._state.check_open()
        self._state.record(ItemOutcome(item, ItemState.WAITING, prompt=prompt_number))

    def not_finished(self, item: str, reason: NotDoneReason, shown: ItemShown | None = None) -> None:
        """The item's call failed or its check could not complete, as `reason` says; the run goes on
        (reports R-242)."""
        self._state.check_open()
        self._state.record(ItemOutcome(item, ItemState.NOT_FINISHED, reason, shown=shown))

    def not_reached(self, item: str, reason: NotDoneReason, shown: ItemShown | None = None) -> None:
        """The work ended before it came to the item, as `reason` says (reports R-216, R-242)."""
        self._state.check_open()
        self._state.record(ItemOutcome(item, ItemState.NOT_REACHED, reason, shown=shown))

    def confirm_group(
        self,
        lines: Sequence[Line],
        scope: Scope | None = None,
        left: Sequence[Left] = (),
        check: str | None = None,
    ) -> NoGroup | GroupWaiting:
        """The only way a run's lines reach `gate.confirm_group`: by a request's work at its step 7,
        and by `end` for a setting's held lines (group-runs design, Interface). It holds the run's
        lock throughout. It raises `Stopped`, opening nothing, where the run is stopped; with groups
        on, makes each line's reads with `Runs`' `read`, listing a line whose read waits or fails
        not finished with `NotDoneReason.CHECK_NOT_COMPLETED`, keeping it off the group and keeping
        a read's prompt for a stop to withdraw (with groups off it makes no reads, since
        `Writes.submit` makes each call's own; finding 6); calls
        `gate.confirm_group` with the run's ID, setting ID and `check`; lists each line set apart
        not finished with `NotDoneReason.REPEAT_UNKNOWN`; and, on `GroupWaiting`, records the
        group's number among the run's prompts and calls `wait_for`, all before the lock is let go,
        so that a stop comes either first, and no group opens, or after, and withdraws it. On
        `NoGroup` it lists each line `not_offered` not finished with `NotDoneReason.NOT_SHOWN`
        (groups are off in 0.1.0, `gate.approvals.GROUPS_ON`), and the caller submits through
        `submit` each line neither set apart nor not offered."""
        return self._state.confirm_group(lines, scope, left, check)[0]

    def hold(self, line: Line) -> None:
        """A setting's run only: puts a line he must be asked about, a gated one no setting approves
        or one with `asks_him`, on the run's group, to be put to him when the run ends, in place of
        submitting it."""
        self._state.hold(line)

    def wait_for(self, group: GroupWaiting) -> None:
        """A request's run only, called by `confirm_group` with what `gate.confirm_group` returned
        (public only for the tests): each line is listed
        waiting on the group's prompt, and `Runs` holds the run, in progress, until the group is
        answered, and then ends it (group-runs design, A2). On a run already stopped, which only a
        call outside `confirm_group` can find, it withdraws the group's prompt through
        `gate.withdraw`, lists each held line not finished with `NotDoneReason.STOPPED`, and raises
        `Stopped`, so that no answer to the group is carried out for a stopped run (many-items
        R-212)."""
        self._state.wait_for(group)

    @property
    def not_taken_back(self) -> tuple[int, ...]:
        """The prompts a stop of the run could not take back, because `gate.withdraw` raised: they
        are still open, their items stay waiting in the `RunEnd`, and the stop's reply says so
        (many-items R-212). Empty for a run not stopped, or whose withdraw succeeded."""
        with self._state.lock:
            return self._state.not_taken_back

    @property
    def under_way(self) -> tuple[str, ...]:
        """Each item still waiting at the stop whose approved call had already taken his approval,
        as a line of text, for the stop's reply (finding 4). Empty for a run not stopped."""
        with self._state.lock:
            state = self._state
            return tuple(
                _text_of(outcome)
                for item, outcome in state.items.items()
                if state.stopped
                and outcome.state is ItemState.WAITING
                and state.under_way(item)
            )

    def end(self) -> RunEnd:
        """The run's end, once on every path, by whoever holds the run (group-runs design, D). A
        setting's run puts its held lines to the group, unless it was stopped, when each is listed
        not finished with `NotDoneReason.STOPPED`; the run's lock is held from the stopped check until
        `confirm_group` returns and the group's number is recorded among the run's prompts. Then, for
        a setting's run, one items-left alert naming the items left and those not finished for a
        reason other than his stop, each as shown with its reason, where the setting's field asks
        for it or an item is an emergency, and its marks are marked alerted; then `report_run`."""
        return self._state.end()


class Runs:
    """The runs in progress. `core` builds it once and gives `stop_all` to the word matcher."""

    def __init__(
        self,
        *,
        submit: Callable[[Call, deciding.Action | None], Result | Barred],
        gate: Gate,
        records: Records,
        alert: Callable[[Alert], Sent | Dropped],
        offer_setting: Callable[[str], None],
        report_run: Callable[[RunEnd], None],
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        checks: Mapping[str, Callable[[tuple[Line, ...]], NotDoneReason | None]] = (
            MappingProxyType({})
        ),
        answered: Mapping[str, Callable[[GroupAnswer, tuple[ItemOutcome, ...]], None]] = (
            MappingProxyType({})
        ),
        read: Callable[[Call], Call | Waiting] = lambda call: call,
        alert_due: Callable[[str], bool] = lambda _: False,
    ) -> None:
        """`submit` runs `submit_call` with a line's call and its action (`core` passes
        `Writes.submit`, with the action where there is one). `alert` runs `alert_him`. `offer_setting` offers, for the
        setting named by its ID, to make it ask him or turn it off (many-items R-212). `checks` are
        the makers' checks by name, which `release` looks up by `GroupAnswer.check`: each takes the
        lines about to be released and returns None where they may be carried out, or the
        `NotDoneReason` they are not, such as `CHANGED` (group-runs design, Interface).

        `answered` are the makers' hooks for a group's outcome, keyed by the same names: `release`
        calls the one `GroupAnswer.check` names once it has finished with the answer, also after a
        restart, with one `ItemOutcome` per line in the group's order; a group withdrawn by a stop
        reaches it with every line not finished, `NotDoneReason.STOPPED`. A hook that raises is
        logged by its kind and changes nothing else. `read` is `Writes.read_before`, which
        `Run.confirm_group` runs on each line (group-approval design, Data, "The group's reads");
        `core` passes it, and the default, which makes no read, is for tests. `alert_due` says
        whether a setting's alert field asks for its alerts, as `alert_him` decides it (the
        setting's field and `setting-alerts`), for a mark's `alert_due`."""
        self._lock = threading.Lock()
        self._states: dict[str, _State] = {}
        self._context = _Context(
            submit=submit,
            gate=gate,
            records=records,
            alert=alert,
            offer_setting=offer_setting,
            report_run=report_run,
            clock=clock,
            checks=checks,
            answered=answered,
            read=read,
            alert_due=alert_due,
            leaving=self._leaving,
        )

    def start(
        self,
        kind: RunKind,
        setting_id: str | None = None,
        scope: Scope | None = None,
        asked_by: Asker | None = None,
    ) -> Run:
        """`scope` is what the group's prompt shows as the run's scope (many-items R-208);
        `asked_by`, a request's `Asker`, names the session its report goes to. Raises ValueError
        for `RunKind.RELEASE`, which only `release` makes."""
        if kind is RunKind.RELEASE:
            raise ValueError("only release makes a release run")
        state = _State(self._context, kind, setting_id, scope, asked_by)
        with self._lock:
            self._states[state.id] = state
        return state.run

    def stop(self, run_id: str) -> Run | None:
        """A tap on the run's stop control, or the stop tool for his words: stops that run alone, with
        no prompt. Under the run's lock, `gate.withdraw` first takes back the run's prompts, a
        release run's group number among them, and only then is the run marked stopped (group-runs
        design, C). None where no such run is in progress, a run whose end came before the stop
        among them, or one an earlier stop stopped. It runs the chain `stop_work`, whose steps each
        run in a thread of their own, which costs two things (meta's ruling of 2026-12-22 on E8.3
        item 10): it must be called outside an event loop, so code inside one calls it from a
        thread; and a thread that holds the run's lock must not call it, since the step that takes
        the lock would wait for that thread forever."""
        state = run_chain(stop_work(self._state_of), Stop(run_id))
        return None if state is None else state.run

    def _state_of(self, run_id: str) -> _State | None:
        with self._lock:
            return self._states.get(run_id)

    def stop_all(self) -> tuple[Run, ...]:
        """The stop word: stops every run in progress, each as `stop` does, and returns those it
        stopped. A stop that raises is logged by its kind and the next run is stopped all the same,
        so that no run goes on sending after his word. With none it returns none. `core` gives the
        word matcher `lambda: (len(s := runs.stop_all()), any(r.not_taken_back for r in s), tuple(i for r in s for i in r.under_way))`: the
        matcher tells him nothing was stopped where the count is 0 (approvals R-140), and that some
        prompts are still open where the flag is set (many-items R-212), and names the items whose
        approved change was already being done (finding 4)."""
        with self._lock:
            states = tuple(self._states.values())
        stopped: list[Run] = []
        for state in states:
            try:
                if state.stop():
                    stopped.append(state.run)
            except Exception as error:
                _log.warning("a run's stop failed: %s", type(error).__name__)
                # A stop can raise before `halt`, as inside an event loop, so the run counts only
                # where `halt` marked it stopped (reviewer's low on E8.3 item 10).
                if state.stopped:
                    stopped.append(state.run)
        return tuple(stopped)

    def in_progress(self) -> tuple[Run, ...]:
        with self._lock:
            return tuple(state.run for state in self._states.values())

    def _leaving(self, run_id: str) -> None:
        """The run has ended, so it is no longer in progress (group-runs design, D2)."""
        with self._lock:
            self._states.pop(run_id, None)

    def release(self, answer: GroupAnswer) -> None:
        """The gate's release callback, given by `core` to `gate.on_release`. On approval it submits
        each line in order through `Run.submit`, so that a stop reaches it: the run that put the
        group to him where it is still in progress, else a new run of kind `RELEASE` with the
        answer's setting ID, which records `answer.number` among its prompts and which `Runs` ends.
        Before each line it checks the lapse time, once lapsed listing the rest not finished with
        `NotDoneReason.LAPSED`, and
        calls `gate.take_line`, submitting no line it refuses. Where the answer names a maker's
        check (`GroupAnswer.check`), it runs that check of `checks` on the answer's lines after the
        first lapse check and before the first `take_line` (group-runs design, "Order of steps",
        A3). Where the check returns a reason, raises, or `checks` holds none of that name, no line
        is taken, `gate.withdraw` drops the held lines, and each item is listed not finished with
        the check's reason, or `NotDoneReason.CHECK_NOT_COMPLETED`, and a run waiting on the group
        ends. A line marked `needs_earlier` is taken only where every earlier line of the group was
        done, and otherwise listed not finished with `NotDoneReason.EARLIER_NOT_DONE`. On his
        refusal it submits nothing, each held line's item is listed not finished with
        `NotDoneReason.REFUSED`, and a run waiting on the group ends. Then it calls the `answered`
        hook the answer's `check` names, where there is one."""
        raise NotImplementedError


_RANK = {
    ItemState.DONE: 1,
    ItemState.WAITING: 2,
    ItemState.NOT_REACHED: 3,
    ItemState.NOT_FINISHED: 4,
    ItemState.LEFT: 5,
}
"""Which state an item keeps when the run records two: the higher (reports R-239, R-242). An item
moved and then not flagged is not finished; one moved and then waiting on a forward is waiting."""


def _no_lookup(_: str) -> None:
    """The stop word gives `stop_work` each run itself, so it looks none up."""
    return None


def _item_of(line: Line) -> str:
    """The item a line acts on, or "" where its call names none yet (group-runs design, Data)."""
    return line.call.items[0].item if line.call.items else ""


_BARRED_BY: Mapping[str | None, NotDoneReason] = {
    "R-90": NotDoneReason.ANSWERS_AUTOMATIC_MAIL,
    "R-204": NotDoneReason.DAILY_ADDRESS_LIMIT,
    "R-205": NotDoneReason.THREAD_ADDRESS_LIMIT,
}
"""The reason a send the send check barred is listed with, by the rule `Barred.limit` names (meta's
ruling on finding 8, 2026-12-22). A limit not listed here, which `deciding` does not give, is listed
as a failed call."""


def _reason_for(error: Exception) -> NotDoneReason:
    """The reason that fits a failed call's kind (group-runs design, "When a step fails"): never its
    message (records CH-14)."""
    match error:
        case OutcomeUnknown():
            return NotDoneReason.OUTCOME_UNKNOWN
        case SignInNeedsHim():
            return NotDoneReason.SIGN_IN_EXPIRED
        case RepeatRefused():
            return NotDoneReason.REPEAT_UNKNOWN
        case PromptNotBuilt():
            return NotDoneReason.NOT_SHOWN
        case _:
            return NotDoneReason.CALL_FAILED


@dataclass(frozen=True)
class _Context:
    """What `Runs` was given, shared by every run it holds."""

    submit: Callable[[Call, deciding.Action | None], Result | Barred]
    gate: Gate
    records: Records
    alert: Callable[[Alert], Sent | Dropped]
    offer_setting: Callable[[str], None]
    report_run: Callable[[RunEnd], None]
    clock: Callable[[], datetime]
    checks: Mapping[str, Callable[[tuple[Line, ...]], NotDoneReason | None]]
    answered: Mapping[str, Callable[[GroupAnswer, tuple[ItemOutcome, ...]], None]]
    read: Callable[[Call], Call | Waiting]
    alert_due: Callable[[str], bool]
    leaving: Callable[[str], None]
    """Takes an ended run out of the runs in progress."""


@dataclass(frozen=True)
class _Group:
    """A group the run opened: its number, its held lines in order, and its maker's check."""

    number: int
    held: tuple[Line, ...]
    check: str | None


class _State:
    """A run's state behind its `Run` (group-runs design, Data). One reentrant lock guards it. It is
    held for the stopped check in `submit` and for what the call's answer records, but never across
    the call itself, nor across the run's end as a whole, so that a stop never waits behind a call
    to Microsoft 365 (up to its time limit) and the stop word stops every run at once (lane-k's
    security read of E8.3 wave 4, findings 1 and 2). A call that passed the stopped check before a
    stop was handed on before it, and finishes; where it comes back waiting for his approval after
    the stop, `submit` withdraws its prompt. It is held throughout `confirm_group`, which makes no
    call to Microsoft 365 while groups are off."""

    def __init__(
        self,
        context: _Context,
        kind: RunKind,
        setting_id: str | None,
        scope: Scope | None,
        asked_by: Asker | None,
    ) -> None:
        self.context = context
        self.id = secrets.token_hex(16)
        self.kind = kind
        self.setting_id = setting_id
        self.scope = scope
        self.asked_by = asked_by
        self.lock = threading.RLock()
        self.stopped = False
        self.failed = False
        """The work raised an error other than `Stopped`."""
        self.handed = False
        """`wait_for` handed the run to `Runs`, which ends it."""
        self.ending = False
        self.ended: RunEnd | None = None
        self.prompts: list[int] = []
        """The number of every prompt it opened, its groups' and each single call's, and a release
        run's `GroupAnswer` number: what a stop withdraws."""
        self.item_prompts: dict[str, list[int]] = {}
        """Each item's prompts, for `_outcomes`: an item stays waiting where any of them is still
        open after a stop."""
        self.groups: list[_Group] = []
        self.held: list[Line] = []
        self.suggestions: list[int] = []
        self.items: dict[str, ItemOutcome] = {}
        self.not_taken_back: tuple[int, ...] = ()
        """The prompts a stop could not withdraw, because `gate.withdraw` raised."""
        self.taken: frozenset[int] = frozenset()
        """The prompts whose approval a call had taken when the stop came (`Withdrawn.taken`)."""
        self.run = Run(self)

    def check_open(self) -> None:
        """Raises where the run has ended: it is in no `RunEnd` and no stop reaches it, so nothing
        may be sent, held or listed for it (finding 5)."""
        with self.lock:
            if self.ended is not None:
                raise RuntimeError("the run has ended")

    def opened(self, item: str, prompt: int) -> None:
        """Keeps a prompt the run opened for `item`, for the stop to withdraw (finding 3)."""
        with self.lock:
            self._opened(item, prompt)

    def _opened(self, item: str, prompt: int) -> None:
        """`opened` for a caller under the run's lock: a chain's step runs in another thread than
        the one that holds it, so it cannot take the lock again."""
        if prompt not in self.prompts:
            self.prompts.append(prompt)
        prompts = self.item_prompts.setdefault(item, [])
        if prompt not in prompts:
            prompts.append(prompt)

    def record(self, outcome: ItemOutcome) -> None:
        with self.lock:
            self._record(outcome)

    def _record(self, outcome: ItemOutcome) -> None:
        """`record` for a caller under the run's lock, as `_opened` is."""
        if outcome.prompt is not None:
            self._opened(outcome.item, outcome.prompt)
        old = self.items.get(outcome.item)
        if old is None:
            self.items[outcome.item] = outcome
            return
        shown = outcome.shown if outcome.shown is not None else old.shown
        if outcome.state is ItemState.DONE and old.state is ItemState.DONE:
            added = tuple(kind for kind in outcome.counted_as if kind not in old.counted_as)
            self.items[outcome.item] = replace(old, counted_as=old.counted_as + added, shown=shown)
        elif _RANK[outcome.state] > _RANK[old.state]:
            self.items[outcome.item] = replace(outcome, shown=shown)
        elif old.shown is None and shown is not None:
            self.items[outcome.item] = replace(old, shown=shown)

    def exit(self, error: BaseException | None) -> None:
        with self.lock:
            if self.handed:
                return
            # His stop wins: an error after it, such as a read in flight at the stop that then
            # fails, ends the run as stopped, not failed (meta's review of 6468dff4, item 2).
            if error is not None and not isinstance(error, Stopped) and not self.stopped:
                self.failed = True
        self.end()

    def submit(self, line: Line) -> Result:
        item = _item_of(line)
        with self.lock:
            if self.stopped:
                if self.ended is None:
                    self._not_finished(line, NotDoneReason.STOPPED)
                raise Stopped
            self.check_open_or_ending()
        # The call goes out with the lock let go, so that a stop never waits behind it.
        try:
            result = self.context.submit(line.call, line.action)
        except Exception as error:
            _log.warning("a run's call failed: %s", type(error).__name__)
            self._not_finished(line, _reason_for(error))
            raise
        with self.lock:
            match result:
                case Done():
                    self.record(
                        ItemOutcome(
                            item, ItemState.DONE, counted_as=(line.counted_as,), shown=line.shown
                        )
                    )
                case AlreadyDone():
                    self.record(ItemOutcome(item, ItemState.DONE, shown=line.shown))
                case Waiting():
                    self.record(
                        ItemOutcome(item, ItemState.WAITING, prompt=result.prompt, shown=line.shown)
                    )
                    if self.stopped:
                        self._withdraw_late(result.prompt)
                case Barred():
                    # `Writes.bar` has recorded it as not done; the run only lists the item.
                    self._not_finished(line, _BARRED_BY.get(result.limit, NotDoneReason.CALL_FAILED))
                    raise SendBarred
            return result

    def check_open_or_ending(self) -> None:
        """`check_open`, except that the run's own end may still send its held lines."""
        if self.ended is not None:
            raise RuntimeError("the run has ended")

    def _withdraw_late(self, prompt: int) -> None:
        """A prompt a call in flight at the stop opened: withdrawn now, since the stop could not
        see it, or, where the withdraw raises, kept among those still open."""
        try:
            self.context.gate.withdraw((prompt,))
        except Exception as error:
            _log.warning("a stopped run's prompts were not withdrawn: %s", type(error).__name__)
            self.not_taken_back = (*self.not_taken_back, prompt)

    def leave(
        self,
        item: str,
        shown: ItemShown,
        reason: LeftForHimReason,
        named_by_him: bool,
        emergency: bool,
    ) -> bool:
        if named_by_him:
            return False
        setting_id = None if self.kind is RunKind.REQUEST else self.setting_id
        with self.lock:
            if self.ended is not None:
                raise RuntimeError("the run has ended")
            if setting_id is None:
                # His own request's mark has neither an alert due nor an emergency (design, Data).
                emergency, alert_due = False, False
            else:
                alert_due = emergency or self.context.alert_due(setting_id)
            mark = LeftMark(
                self.id, item, shown, reason, self.context.clock(), setting_id, emergency, alert_due
            )
            self.context.records.mark_left(mark)
        return True

    def suggest(self, suggestion: int) -> None:
        if self.kind is not RunKind.SETTING:
            raise ValueError("only a setting's run makes suggestions")
        with self.lock:
            self.suggestions.append(suggestion)

    def hold(self, line: Line) -> None:
        if self.kind is not RunKind.SETTING:
            raise ValueError("only a setting's run holds lines")
        with self.lock:
            self.check_open()
            self.held.append(line)

    def confirm_group(
        self,
        lines: Sequence[Line],
        scope: Scope | None,
        left: Sequence[Left],
        check: str | None,
    ) -> tuple[NoGroup | GroupWaiting, tuple[Line, ...]]:
        """`Run.confirm_group`, which also returns the lines that reached the gate, their reads
        made, less those set apart, for `end` to submit on `NoGroup`. It runs the chain
        `confirm_group` under the run's lock, so the chain's steps take no lock."""

        def open_group(confirming: Confirming) -> NoGroup | GroupWaiting:
            return self._open_group(confirming.kept, scope, left, check)

        def hand_over(group: GroupWaiting) -> None:
            self._keep_group(group, check)
            self._hand_over(group)

        def list_waiting(group: GroupWaiting) -> None:
            self._keep_group(group, check)
            self._waiting_on(group)

        with self.lock:
            if self.stopped:
                for line in lines:
                    self._not_finished(line, NotDoneReason.STOPPED)
                raise Stopped
            chain = confirm_group(
                self._read_lines, open_group, self._list_kept_off, hand_over, list_waiting
            )
            request = self.kind is RunKind.REQUEST
            return run_chain(chain, Confirming(lines, scope, left, check, request))

    def _read_lines(self, lines: Sequence[Line]) -> tuple[Line, ...]:
        """Each line with its reads made; one whose read waits or fails is listed not finished.
        While groups are off no group opens and `Writes.submit` makes each call's own reads, so none
        is made here and every line is kept as given (finding 6). `GROUPS_ON` is read at each call,
        as tests set it."""
        if not approvals.GROUPS_ON:
            return tuple(lines)
        kept: list[Line] = []
        for line in lines:
            try:
                read = self.context.read(line.call)
            except Exception as error:
                _log.warning("a line's read failed: %s", type(error).__name__)
                read = None
            if isinstance(read, Call):
                kept.append(replace(line, call=read))
            else:
                if isinstance(read, Waiting):
                    self._opened(_item_of(line), read.prompt)
                self._list_not_finished(line, NotDoneReason.CHECK_NOT_COMPLETED)
        return tuple(kept)

    def _open_group(
        self,
        kept: tuple[Line, ...],
        scope: Scope | None,
        left: Sequence[Left],
        check: str | None,
    ) -> NoGroup | GroupWaiting:
        shown_scope = self.scope if scope is None else scope
        gate = self.context.gate
        lines = list(kept)
        try:
            if check is None:
                return gate.confirm_group(lines, shown_scope, left, self.id, self.setting_id)
            return gate.confirm_group(lines, shown_scope, left, self.id, self.setting_id, check)
        except Exception as error:
            _log.warning("a run's group was not opened: %s", type(error).__name__)
            reason = (
                NotDoneReason.NOT_SHOWN
                if isinstance(error, PromptNotBuilt)
                else NotDoneReason.CALL_FAILED
            )
            for line in kept:
                self._list_not_finished(line, reason)
            raise

    def _list_kept_off(self, result: NoGroup | GroupWaiting) -> None:
        for line in result.set_apart:
            self._list_not_finished(line, NotDoneReason.REPEAT_UNKNOWN)
        for line in result.not_offered if isinstance(result, NoGroup) else ():
            self._list_not_finished(line, NotDoneReason.NOT_SHOWN)

    def _keep_group(self, group: GroupWaiting, check: str | None) -> None:
        self.groups.append(_Group(group.prompt_number, group.held, check))

    def _hand_over(self, group: GroupWaiting) -> None:
        """Lists each held line waiting and hands the run to `Runs`, under the run's lock."""
        self._waiting_on(group)
        self.handed = True

    def wait_for(self, group: GroupWaiting) -> None:
        if self.kind is not RunKind.REQUEST:
            raise ValueError("only a request's run waits on its group")
        with self.lock:
            if self.stopped:
                # Only a call outside `confirm_group` comes here: the group is withdrawn, since no
                # answer to it would be carried out for a stopped run (many-items R-212).
                self.context.gate.withdraw((group.prompt_number,))
                for line in group.held:
                    self._list_not_finished(line, NotDoneReason.STOPPED)
                raise Stopped
            self._hand_over(group)

    def _waiting_on(self, group: GroupWaiting) -> None:
        """Under the run's lock."""
        if group.prompt_number not in self.prompts:
            self.prompts.append(group.prompt_number)
        for line in group.held:
            self._record(
                ItemOutcome(
                    _item_of(line), ItemState.WAITING, prompt=group.prompt_number, shown=line.shown
                )
            )

    def _not_finished(self, line: Line, reason: NotDoneReason) -> None:
        with self.lock:
            self._list_not_finished(line, reason)

    def _list_not_finished(self, line: Line, reason: NotDoneReason) -> None:
        """`_not_finished` for a caller under the run's lock."""
        self._record(ItemOutcome(_item_of(line), ItemState.NOT_FINISHED, reason, shown=line.shown))

    def stop(self) -> bool:
        """`stop_work` for this run, as the stop word takes it ("Order of steps", C): its prompts
        withdrawn under the lock, then the run marked stopped; the offer for a setting's run; the
        hooks of the groups withdrawn; and the end of a run handed to `Runs`. A stop that finds the
        run ended, or already stopped, does nothing and returns False, so that the stop word does
        not count it as work it stopped (approvals R-140; finding 7). A stop while the run's end
        sends its held lines stops the lines not yet sent and withdraws the prompts already opened
        (finding 1). It runs the chain, so it bears `Runs.stop`'s two costs: it is called outside
        an event loop, and never from a thread that holds the run's lock."""
        return run_chain(stop_work(_no_lookup), Stop(None, self)) is not None

    def halt(self) -> Halt:
        """`halt_run`, under the run's lock: withdraws the run's prompts, then marks it stopped. A
        withdraw that raises is logged by its kind and the stop goes on."""
        with self.lock:
            if self.ended is not None or self.stopped:
                return Halt(nothing_to_stop=True)
            waiting = [
                outcome.prompt
                for outcome in self.items.values()
                if outcome.state is ItemState.WAITING and outcome.prompt is not None
            ]
            numbers = tuple(dict.fromkeys([*self.prompts, *waiting]))
            try:
                if numbers:
                    self.taken = self.context.gate.withdraw(numbers).taken
            except Exception as error:
                _log.warning("a stopped run's prompts were not withdrawn: %s", type(error).__name__)
                self.not_taken_back = numbers
            self.stopped = True
            return Halt(
                setting=self.kind is RunKind.SETTING and self.setting_id is not None,
                hand_end=self.handed and self.ended is None and not self.ending,
                groups=tuple(self.groups),
            )

    def offer_narrower(self) -> None:
        """Offers to make the stopped run's setting ask him or turn it off (many-items R-212)."""
        assert self.setting_id is not None
        try:
            self.context.offer_setting(self.setting_id)
        except Exception as error:
            _log.warning("the offer for a stopped setting failed: %s", type(error).__name__)

    def tell_withdrawn_groups(self, halt: Halt) -> None:
        for group in halt.groups:
            self._answer_withdrawn(group)

    def _answer_withdrawn(self, group: _Group) -> None:
        """A group withdrawn by a stop reaches the hook its check names, as refused, each line not
        finished with his stop as the reason (group-runs design, Interface, `answered`); where the
        withdraw raised, the group's prompt is still open, and each line is told waiting on it."""
        hook = None if group.check is None else self.context.answered.get(group.check)
        if hook is None:
            return
        answer = GroupAnswer(
            number=group.number,
            run_id=self.id,
            setting_id=self.setting_id,
            approved=False,
            check=group.check,
        )
        if group.number in self.not_taken_back:
            outcomes = tuple(
                ItemOutcome(_item_of(line), ItemState.WAITING, prompt=group.number, shown=line.shown)
                for line in group.held
            )
        else:
            outcomes = tuple(
                ItemOutcome(
                    _item_of(line), ItemState.NOT_FINISHED, NotDoneReason.STOPPED, shown=line.shown
                )
                for line in group.held
            )
        try:
            hook(answer, outcomes)
        except Exception as error:
            _log.warning("a group's answered hook failed: %s", type(error).__name__)

    def end(self) -> RunEnd:
        """`Run.end` ("Order of steps", D): once on every path. The held lines are put to him with
        the run's lock let go between them, so that a stop reaches the lines not yet sent; the
        `RunEnd` is made under the lock, and from then on a stop finds the run ended. Where anything
        raises, the run is still settled as ended and taken out of the runs in progress, so that no
        later stop counts it (finding 7)."""
        with self.lock:
            if self.ended is not None:
                return self.ended
            if self.ending:
                raise RuntimeError("the run's end is already under way")
            self.ending = True
            held, self.held = tuple(self.held), []
            if held and (self.stopped or self.failed):
                reason = NotDoneReason.STOPPED if self.stopped else NotDoneReason.ERROR
                for line in held:
                    self._not_finished(line, reason)
                held = ()
        try:
            if held:
                self._put_held(held)
            with self.lock:
                marks = self.context.records.left(self.id)
                end = RunEnd(
                    run_id=self.id,
                    kind=self.kind,
                    setting_id=self.setting_id,
                    stopped=self.stopped,
                    items=self._outcomes(marks),
                    asked_by=self.asked_by,
                    suggestions=tuple(self.suggestions),
                    failed=self.failed,
                )
                self.ended = end
            if self.kind is RunKind.SETTING:
                self._alert_left(marks, end)
            try:
                self.context.report_run(end)
            except Exception as error:
                _log.warning("a run's report failed: %s", type(error).__name__)
        finally:
            with self.lock:
                if self.ended is None:
                    self.ended = RunEnd(
                        run_id=self.id,
                        kind=self.kind,
                        setting_id=self.setting_id,
                        stopped=self.stopped,
                        items=self._outcomes(()),
                        asked_by=self.asked_by,
                        suggestions=tuple(self.suggestions),
                        failed=self.failed,
                    )
            self.context.leaving(self.id)
        return end

    def _put_held(self, held: tuple[Line, ...]) -> None:
        """A setting's held lines go to `confirm_group` once, with the items the run left; on
        `NoGroup` each line it kept goes through `submit` ("Order of steps", B3)."""
        left = tuple(
            Left(mark.item, mark.shown, mark.reason) for mark in self.context.records.left(self.id)
        )
        try:
            result, kept = self.confirm_group(held, None, left, None)
        except Exception:
            return  # `confirm_group` listed the lines and logged the error's kind.
        if isinstance(result, GroupWaiting):
            return
        for line in kept:
            try:
                self.submit(line)
            except Exception:
                continue  # `submit` listed the line and logged the error's kind.

    def _outcomes(self, marks: Sequence[LeftMark]) -> tuple[ItemOutcome, ...]:
        """Each item once, in the order the run first recorded it: an item left for him is listed
        only as left (reports R-239), and once he stopped the run an item still waiting is not
        finished, his stop the reason (reports R-241), unless its prompt is one the stop could not
        take back, which is still open, or one whose approval a call had already taken, which is
        reported as approved before his stop (finding 4)."""
        items = dict(self.items)
        if self.stopped:
            for item, outcome in items.items():
                if outcome.state is not ItemState.WAITING:
                    continue
                if self.under_way(item):
                    reason = NotDoneReason.APPROVED_BEFORE_STOP
                elif any(
                    prompt in self.not_taken_back
                    for prompt in self.item_prompts.get(item, [outcome.prompt])
                ):
                    continue
                else:
                    reason = NotDoneReason.STOPPED
                items[item] = ItemOutcome(item, ItemState.NOT_FINISHED, reason, shown=outcome.shown)
        for mark in marks:
            items[mark.item] = ItemOutcome(mark.item, ItemState.LEFT, mark.reason, shown=mark.shown)
        return tuple(items.values())

    def under_way(self, item: str) -> bool:
        """Whether a call took his approval of one of the item's prompts before the stop, so that
        its change goes on (finding 4)."""
        outcome = self.items.get(item)
        fallback = [] if outcome is None or outcome.prompt is None else [outcome.prompt]
        return any(prompt in self.taken for prompt in self.item_prompts.get(item, fallback))

    def _alert_left(self, marks: Sequence[LeftMark], end: RunEnd) -> None:
        """D1: one alert naming the items left and those not finished or not reached for a reason
        other than his stop (`_NAMED_BY_THE_STOP`), or, for a run an error ended with none, that it
        did not run (`RunEnd.failed`); the run's marks marked alerted only where it was `Sent`, or
        dropped as 3a, an alert with the same key already sent (meta's ruling of 2026-12-22
        12:50)."""
        not_finished = tuple(
            outcome
            for outcome in end.items
            if outcome.state in (ItemState.NOT_FINISHED, ItemState.NOT_REACHED)
            and outcome.reason not in _NAMED_BY_THE_STOP
        )
        try:
            alert = items_left_alert_for_run(
                self.context.records,
                self.id,
                self.setting_id,
                not_finished,
                emergency=any(mark.emergency for mark in marks),
                failed=end.failed,
                # A change is shown only by `counted_as` (R-240): `AlreadyDone` is done with none.
                changed=any(outcome.counted_as for outcome in end.items),
            )
            if alert is None:
                return
            sent = self.context.alert(alert)
            if (isinstance(sent, Sent) or sent == Dropped("3a")) and marks:
                items = tuple(mark.item for mark in marks)
                self.context.records.mark_alerted(self.id, items, self.context.clock())
        except Exception as error:
            _log.warning("a run's items-left alert failed: %s", type(error).__name__)


_NAMED_BY_THE_STOP = frozenset({NotDoneReason.STOPPED, NotDoneReason.APPROVED_BEFORE_STOP})
"""The reasons the stop's reply already gives him, so no items-left alert names them again: work
his stop stopped, and work he approved before it (reviewer's low 1 on E8.3 wave 4's finding 4,
meta's note of 2026-12-22 21:28)."""


def _text_of(outcome: ItemOutcome) -> str:
    """An item as he reads it: how it is shown, or, where nothing shows it, a plain stand-in, since
    an item's ID means nothing to him."""
    return "an item with no description" if outcome.shown is None else outcome.shown.text()
