"""`check_scheduling_request`, steps 1 to 10 and their extensions (Stevens project,
`docs/design/chains/check-scheduling-request.md`; E5.3 outcomes 1 and 10). It finds a scheduling
request in a new item and raises it to him, kept in prepared work for his approval. Steps 11 on, his
approval and the booking, are E5.4's, which extends this module.

Each step is its own module in `calendar.operations`, and `SchedulingSteps` holds each bound to what
it needs, so that the chain's tests give stand-ins and `scheduling_steps` gives the real steps. The
chain sits in `calendar.operations`, not `chains`, because `chains` ranks below the slices'
operations (CH-153): the plan's wave-1 changes.

The lead's choices, wave 3 (recorded in the plan):
- Step 6 decides only for an invitation, on the first defaults' row "answering-an-invitation". An
  invitation's answer under a setting is code's, `accept`, so extension 6a can carry it out before
  steps 7 to 9. A proposed meeting or an event notice is carried out by booking it and sending a
  drafted reply, which are E5.4's steps 15 and 16, so until E5.4 extends step 6 they are raised to
  him.
- Extension 6a accepts only where the request's own event is named by its immutable ID, which Graph
  takes as the event's ID; an invitation whose event is named otherwise is raised to him.
- A step that could not complete, a model's no answer or records that cannot be read, leaves the item
  waiting with the reason `CHECK`, so that the work's next run takes it up; where it fails again,
  `take_up_left_items` leaves it for him (its extension 4a), which is extension 2c's second failure.
  A step that cannot use what it got (`StepFailed.for_him`) leaves the item for him at once.
- A stop of the limits on Claude use at step 5 or 9, as at step 2, leaves the item waiting with the
  stop's reason (unasked-work R-199): `judgement` asks the limits for each unasked call.

lane-b's choices, the join into the core (E9.2 batch 1, finding 1):
- The chain gives `leave_for_him` the records' `LeftForHimReason` itself, never a step's ID, because
  the core cannot tell a reason from a string, nor see `Decision.parts_disagree` (E9.6c, the join's
  reasons): a decide left for him gives `PARTS_DISAGREE` where the parts disagree (deciding R-170)
  and `COVER_CANNOT_TELL` otherwise; a refused response `CHANGE_REFUSED`; `leave_unclear`
  `COULD_BE_IMPORTANT`; a step Anthropic refused `REFUSED_FOR_CONTENT` (unasked-work R-201). The plan
  names no reason for a step whose answer code cannot use (`StepFailed.for_him` for any other cause),
  so it gives `COULD_BE_IMPORTANT`, the reason the core gave such a why before.
- Steps 5, 8, 9 and 10 read his mailbox's zone where the core gives it as a reader, and step 8 reads
  his calendar. A read that cannot complete (`OutcomeUnknown`, `ProgramFailed`, `Throttled`) leaves
  the item waiting with the reason `CHECK`, as a model's no answer does, rather than ending the chain
  with an error that leaves nothing waiting (assistant R-200).
- The real steps leave a durable trace of how the check ended, read by the core's
  `scheduling_check_ended` at `new_mail`'s take-up: the keep step records a done work entry
  `RAISED_WORK`, and `leave_for_him` one `LEFT_WORK`, each holding the message. Prepared work alone
  did not do: its entry goes once he answers, uses or withdraws the request, after which a take-up
  raised it again (meta's finding on the join). The design names the prepared-work record only, and
  says a removed entry's history is in the records (prepared-work design, "Order of steps").
- A read of his account refused (`NoPermission`, `NotFoundOrInvalid`), step 8's of his calendar or
  the zone's at steps 5, 8, 9 and 10, is handled the same way: the design names no handling for a refused read apart from one that cannot complete
  (extension 2c), so the item waits with the reason `CHECK`, and a second refusal at the take-up
  leaves it for him (`take_up_left_items` extension 4a). Before, the error ended the chain and
  `new_mail`'s step 12 only logged it, so the request was lost (lane-b, E9.2 batch 1 follow-ups).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from stevens_assistant import deciding, settings
from stevens_assistant.calendar.operations.answering import prepare_expected_answer
from stevens_assistant.calendar.operations.clashes import find_request_clashes
from stevens_assistant.calendar.operations.free_times import Preferences, WorkingHours
from stevens_assistant.calendar.operations.judging import judge_scheduling_request
from stevens_assistant.calendar.operations.keeping import keep_raised_request
from stevens_assistant.calendar.operations.people import find_request_people
from stevens_assistant.calendar.operations.proposing import RequestProposal, propose_request_time
from stevens_assistant.calendar.operations.scheduling import (
    RAISED_KINDS,
    RequestItem,
    RequestKind,
    RequestWording,
    StepFailed,
)
from stevens_assistant.calendar.operations.wording import word_scheduling_request
from stevens_assistant.calendar.primitives import Submit
from stevens_assistant.calendar.primitives.responding import accept
from stevens_assistant.calls import Asker, ItemVersion
from stevens_assistant.chains import Branch, Case, Chain, Kind, Step
from stevens_assistant.gate import PromptNotBuilt, RepeatRefused, Waiting
from stevens_assistant.judgement import Judgement
from stevens_assistant.m365.errors import (
    NoPermission,
    NotFoundOrInvalid,
    OutcomeUnknown,
    ProgramFailed,
    Throttled,
)
from stevens_assistant.prepared import InvitationAnswer, Prepared, ReplyAnswer, ShownClash
from stevens_assistant.judgement import WHY_REFUSED
from stevens_assistant.records import (
    IMMUTABLE_ID,
    NONE_NEEDED,
    LeftForHimReason,
    Outcome,
    Records,
    Unreadable,
    WorkEntry,
)
from stevens_assistant.records.left_items import LeftReason
from stevens_assistant.sessions.limits import ClaudeStopped, Stop
from stevens_assistant.settings.records import ItemFacts
from stevens_assistant.writes import Result

__all__ = [
    "INVITATION_ROW",
    "LEFT_WORK",
    "RAISED_WORK",
    "Ran",
    "SchedulingRun",
    "SchedulingSteps",
    "check_scheduling_request",
    "scheduling_steps",
]

INVITATION_ROW = "answering-an-invitation"
"""The first defaults' row step 6 decides an invitation's answer on."""

RAISED_WORK = "raise a scheduling request"
LEFT_WORK = "leave a scheduling request for him"
"""The actions of the work entries the real steps record, holding the message, where the check
raises its request (step 10) or leaves it for him after its judgement: the check's durable trace,
which stays once prepared work no longer holds the request (the module's choices)."""

_CANNOT_COMPLETE = (OutcomeUnknown, ProgramFailed, Throttled, RepeatRefused)
"""Extension 6a's response has an unknown outcome or its check could not complete (R-200)."""

_READ_CANNOT_COMPLETE = (OutcomeUnknown, ProgramFailed, Throttled)
"""A read of his account at steps 5 and 8 to 10 that cannot complete (R-200; the module's
choices)."""

_REFUSED = (NoPermission, NotFoundOrInvalid, PromptNotBuilt)
"""Extension 6a's response cannot be made, so the item is left for him."""

_READ_REFUSED = (NoPermission, NotFoundOrInvalid)
"""A read of his account refused: step 8's read of his calendar, or the read of his mailbox's zone
at steps 5, 8, 9 and 10. The design names no handling for a refused read apart from one that cannot
complete, so it is handled as `_READ_CANNOT_COMPLETE` is (the module's choices)."""

_READ_FAILED = (*_READ_CANNOT_COMPLETE, *_READ_REFUSED)
"""A read of his account that leaves the item waiting with the reason `CHECK` (extension 2c)."""

_LEFT_BY_STOP = {
    Stop.WARNING: LeftReason.WARNING,
    Stop.USAGE_LIMIT: LeftReason.LIMIT,
    Stop.ON_HOLD: LeftReason.LIMIT,
}
"""The reason an item is left with where the limits on Claude use stop a model's step."""


class Ran(StrEnum):
    """How a check of one item ended."""

    RAISED = "raised to him"
    CLOSED = "closed with nothing raised"
    LEFT_FOR_HIM = "left for him"
    WAITING = "left waiting"
    """The guard, a flood or the limits on Claude use stopped it; the item is taken up again."""
    TRY_AGAIN = "check could not complete"
    """A step could not complete; the work's next run takes the item up (assistant R-200)."""
    CARRIED_OUT = "carried out by a setting"
    ASKED = "held by the gate for him"
    """Extension 6a's response reached the gate, which holds it for his approval."""
    NOT_DONE = "not done"
    """`decide_level` gave not done or barred: nothing is raised or sent."""


@dataclass(frozen=True)
class SchedulingRun:
    item: ItemVersion
    ran: Ran
    kind: RequestKind | None = None
    entry: int | None = None
    """The prepared-work entry of the raised request."""
    why: str | None = None
    """Why a step failed, where one did."""


@dataclass(frozen=True)
class SchedulingSteps:
    """Each step bound to what it needs; `scheduling_steps` builds the real ones."""

    guard: Callable[[RequestItem], bool]
    """`guard_unasked_claude` (E6.3): whether a model may read the item now. The guard's own chain
    records a refusal (its extension 1a)."""
    judge: Callable[[RequestItem], RequestKind | StepFailed]
    people: Callable[[RequestItem], tuple[str, ...]]
    word: Callable[[RequestItem], RequestWording | StepFailed]
    decide: Callable[[deciding.Action], deciding.Decision]
    """`decide_level` run on one action."""
    respond: Callable[[str, InvitationAnswer], Result]
    """Extension 6a's `submit_call`: answers the invitation of the event ID given, as a setting's
    work."""
    clashes: Callable[[RequestItem, RequestWording], tuple[ShownClash, ...] | Unreadable]
    propose: Callable[[RequestItem, RequestWording, tuple[str, ...]], RequestProposal]
    answer: Callable[
        [RequestItem, RequestKind, RequestWording, RequestProposal, tuple[ShownClash, ...]],
        InvitationAnswer | ReplyAnswer | StepFailed | None,
    ]
    keep: Callable[
        [
            RequestItem,
            RequestKind,
            RequestWording,
            tuple[str, ...],
            tuple[ShownClash, ...],
            RequestProposal,
            InvitationAnswer | ReplyAnswer | None,
        ],
        int | StepFailed,
    ]
    leave_for_him: Callable[[RequestItem, LeftForHimReason], None]
    """`leave_for_him` (E8.3), given the records' reason the item is left for him with (the module's
    choices)."""
    leave_waiting: Callable[[RequestItem, LeftReason, str], None]
    """Records that the chain left the item as it is, for the reason given, by the step of the given
    ID, so that the work's next run takes it up (built from `Records.leave_item`, as triage's)."""


def scheduling_steps(
    *,
    judgement: Judgement,
    records: Records,
    prepared: Prepared,
    submit: Submit,
    asked_by: Asker,
    his_address: str,
    time_zone: str | Callable[[], str],
    now: Callable[[], datetime],
    guard: Callable[[RequestItem], bool],
    decide: Callable[[deciding.Action], deciding.Decision],
    leave_for_him: Callable[[RequestItem, LeftForHimReason], None],
    leave_waiting: Callable[[RequestItem, LeftReason, str], None],
    hard: Preferences = Preferences(),
    soft: Preferences = Preferences(),
    hard_in_words: tuple[str, ...] = (),
    soft_in_words: tuple[str, ...] = (),
    working_hours: WorkingHours | None = None,
    named_by_him: tuple[str, ...] = (),
) -> SchedulingSteps:
    """The real steps. `time_zone` is his mailbox's IANA zone (`mailbox_zone`, which the caller
    reads, as `calendar.operations` may not import `other.operations`), or a reader of it, read at
    each step that needs it, as the core reads the zone for each piece of work; `named_by_him` are the
    addresses of anyone he names, resolved by the caller for the same reason. `now` gives the time
    step 8 proposes from, and the time of the check's trace. The preferences are his, as
    `propose_request_time` takes them.

    The keep step, once the request is kept, and `leave_for_him`, once the item is left, each record
    in `records` a done work entry holding the message (`RAISED_WORK`, `LEFT_WORK`), so that
    `new_mail`'s take-up can tell that the check ended after prepared work no longer holds the
    request (R-63; the module's choices)."""
    def zone() -> str:
        return time_zone if isinstance(time_zone, str) else time_zone()

    def own_event_id(item: RequestItem) -> str | None:
        return item.event[1] if item.event and item.event[0] == IMMUTABLE_ID else None

    def trace(item: RequestItem, action: str) -> None:
        """The check's durable trace: a done work entry of the action, holding the message."""
        number = records.start_work(
            WorkEntry(time=now(), action=action, approved_by=NONE_NEEDED)
        )
        records.finish_work(number, Outcome.DONE, now(), (item.item,))

    def keep(
        item: RequestItem,
        kind: RequestKind,
        wording: RequestWording,
        people: tuple[str, ...],
        clashes: tuple[ShownClash, ...],
        proposal: RequestProposal,
        answer: InvitationAnswer | ReplyAnswer | None,
    ) -> int | StepFailed:
        # Kept first, then traced: a stop between the two leaves the request in prepared work,
        # which `new_mail`'s take-up also reads, and no unfinished work entry.
        entry = keep_raised_request(
            prepared,
            item=item,
            kind=kind,
            wording=wording,
            people=people,
            clashes=clashes,
            proposal=proposal,
            answer=answer,
            zone=zone(),
        )
        if not isinstance(entry, StepFailed):
            trace(item, RAISED_WORK)
        return entry

    def left_for_him(item: RequestItem, why: LeftForHimReason) -> None:
        leave_for_him(item, why)
        trace(item, LEFT_WORK)

    return SchedulingSteps(
        guard=guard,
        judge=lambda item: judge_scheduling_request(item, judgement),
        people=lambda item: find_request_people(item, his_address, named_by_him),
        word=lambda item: word_scheduling_request(
            item, judgement, time_zone=zone(), hard=hard, soft=soft
        ),
        decide=decide,
        respond=lambda event, answer: accept(submit, event, zone(), asked_by, comment=answer.comment),
        clashes=lambda item, wording: find_request_clashes(records, wording, item.event),
        propose=lambda item, wording, people: propose_request_time(
            submit,
            asked_by,
            wording,
            time_zone=zone(),
            now=now(),
            hard=hard,
            soft=soft,
            soft_in_words=soft_in_words,
            hard_in_words=hard_in_words,
            working_hours=working_hours,
            people=people,
            own_event=own_event_id(item),
        ),
        answer=lambda item, kind, wording, proposal, clashes: prepare_expected_answer(
            item,
            kind,
            wording,
            proposal,
            clashes,
            judgement,
            time_zone=zone(),
            soft_in_words=soft_in_words,
            hard_in_words=hard_in_words,
        ),
        keep=keep,
        leave_for_him=left_for_him,
        leave_waiting=leave_waiting,
    )


@dataclass(frozen=True)
class _Taken:
    """The item with what the steps so far found of it."""

    item: RequestItem
    ran: Ran | None = None
    """Set once the check has ended, by the step that ended it."""
    kind: RequestKind | None = None
    people: tuple[str, ...] = ()
    wording: RequestWording | None = None
    decision: deciding.Decision | None = None
    clashes: tuple[ShownClash, ...] = ()
    proposal: RequestProposal | None = None
    answer: InvitationAnswer | ReplyAnswer | None = None
    entry: int | None = None
    why: str | None = None


def check_scheduling_request(steps: SchedulingSteps) -> Chain[RequestItem, SchedulingRun]:
    """The chain's steps 1 to 10 and their branches, as the chain file draws them, step 4 apart
    (deferred to 0.6, E5.3's outcome 3)."""

    def guarded(item: RequestItem) -> _Taken:
        # A flood's item is left entirely as it is, and recorded by `new_mail`, not here (extension
        # 1a; unasked-work R-199); a refusal is recorded by the guard's own chain.
        if item.flood or not steps.guard(item):
            return _Taken(item, Ran.WAITING)
        return _Taken(item)

    def stopped(taken: _Taken, error: ClaudeStopped, step: Step) -> _Taken:
        steps.leave_waiting(taken.item, _LEFT_BY_STOP[error.stopped.stop], step.id)
        return replace(taken, ran=Ran.WAITING)

    def failed(taken: _Taken, failure: StepFailed, step: Step) -> _Taken:
        """Extension 2c's ending, for any step: for him where the step cannot use what it got, else
        left waiting for the work's next run (assistant R-200)."""
        if failure.for_him:
            refused = failure.why == WHY_REFUSED
            why = (
                LeftForHimReason.REFUSED_FOR_CONTENT
                if refused
                else LeftForHimReason.COULD_BE_IMPORTANT
            )
            steps.leave_for_him(taken.item, why)
            return replace(taken, ran=Ran.LEFT_FOR_HIM, why=failure.why)
        steps.leave_waiting(taken.item, LeftReason.CHECK, step.id)
        return replace(taken, ran=Ran.TRY_AGAIN, why=failure.why)

    def cannot_complete(taken: _Taken, error: Exception, step: Step) -> _Taken:
        """A read of his account that cannot complete, his mailbox's zone or his calendar: the item
        waits for the work's next run (assistant R-200; the module's choices)."""
        return failed(taken, StepFailed(type(error).__name__), step)

    def judge(taken: _Taken) -> _Taken:
        try:
            kind = steps.judge(taken.item)
        except ClaudeStopped as error:
            return stopped(taken, error, judging)
        if isinstance(kind, StepFailed):
            return failed(taken, kind, judging)
        return replace(taken, kind=kind)

    def close(taken: _Taken) -> _Taken:
        return replace(taken, ran=Ran.CLOSED)

    def leave_unclear(taken: _Taken) -> _Taken:
        if taken.ran is not None:  # A step's failure already left it.
            return taken
        steps.leave_for_him(taken.item, LeftForHimReason.COULD_BE_IMPORTANT)
        return replace(taken, ran=Ran.LEFT_FOR_HIM)

    def find_people(taken: _Taken) -> _Taken:
        return replace(taken, people=steps.people(taken.item))

    def word(taken: _Taken) -> _Taken:
        try:
            wording = steps.word(taken.item)
        except ClaudeStopped as error:
            return stopped(taken, error, wording_step)
        except _READ_FAILED as error:
            return cannot_complete(taken, error, wording_step)
        if isinstance(wording, StepFailed):
            return failed(taken, wording, wording_step)
        return replace(taken, wording=wording)

    def decide(taken: _Taken) -> _Taken:
        if taken.kind is not RequestKind.INVITATION:
            return taken  # Raised to him until E5.4 extends step 6 (the module's choices).
        decision = steps.decide(_answering(taken.item))
        if decision.outcome in (deciding.Outcome.NOT_DONE, deciding.Outcome.BARRED):
            return replace(taken, decision=decision, ran=Ran.NOT_DONE)
        if decision.outcome is deciding.Outcome.LEFT_FOR_HIM:
            reason = (
                LeftForHimReason.PARTS_DISAGREE
                if decision.parts_disagree
                else LeftForHimReason.COVER_CANNOT_TELL
            )
            steps.leave_for_him(taken.item, reason)
            return replace(taken, decision=decision, ran=Ran.LEFT_FOR_HIM)
        return replace(taken, decision=decision)

    def carry_out(taken: _Taken) -> _Taken:
        event = taken.item.event
        assert event is not None and event[0] == IMMUTABLE_ID  # `by_setting` sends only these.
        try:
            result = steps.respond(event[1], InvitationAnswer("accept"))
        except _CANNOT_COMPLETE as error:
            steps.leave_waiting(taken.item, LeftReason.CHECK, carrying.id)
            return replace(taken, ran=Ran.TRY_AGAIN, why=type(error).__name__)
        except _REFUSED as error:
            steps.leave_for_him(taken.item, LeftForHimReason.CHANGE_REFUSED)
            return replace(taken, ran=Ran.LEFT_FOR_HIM, why=type(error).__name__)
        if isinstance(result, Waiting):
            return replace(taken, ran=Ran.ASKED)
        return replace(taken, answer=InvitationAnswer("accept"), ran=Ran.CARRIED_OUT)

    def find_clashes(taken: _Taken) -> _Taken:
        assert taken.wording is not None
        found = steps.clashes(taken.item, taken.wording)
        if isinstance(found, Unreadable):
            # Shown with no clashes it would read as clash-free (assistant R-65), so the check
            # cannot complete (R-200).
            return failed(taken, StepFailed(found.why), clashing)
        return replace(taken, clashes=found)

    def propose(taken: _Taken) -> _Taken:
        assert taken.wording is not None
        try:
            proposal = steps.propose(taken.item, taken.wording, taken.people)
        except _READ_FAILED as error:
            return cannot_complete(taken, error, proposing)
        return replace(taken, proposal=proposal)

    def prepare(taken: _Taken) -> _Taken:
        if taken.ran is not None:  # Step 8's read could not complete and left it waiting.
            return taken
        assert taken.kind is not None and taken.wording and taken.proposal
        try:
            answer = steps.answer(
                taken.item, taken.kind, taken.wording, taken.proposal, taken.clashes
            )
        except ClaudeStopped as error:
            return stopped(taken, error, preparing)
        except _READ_FAILED as error:
            return cannot_complete(taken, error, preparing)
        if isinstance(answer, StepFailed):
            return failed(taken, answer, preparing)
        return replace(taken, answer=answer)

    def keep(taken: _Taken) -> _Taken:
        assert taken.kind is not None and taken.wording and taken.proposal
        try:
            entry = steps.keep(
                taken.item,
                taken.kind,
                taken.wording,
                taken.people,
                taken.clashes,
                taken.proposal,
                taken.answer,
            )
        except _READ_FAILED as error:
            return cannot_complete(taken, error, keeping)
        if isinstance(entry, StepFailed):
            return failed(taken, entry, keeping)
        return replace(taken, entry=entry, ran=Ran.RAISED)

    def end(taken: _Taken) -> SchedulingRun:
        assert taken.ran is not None
        return SchedulingRun(taken.item.item, taken.ran, taken.kind, taken.entry, taken.why)

    def has_ended(taken: _Taken) -> bool:
        return taken.ran is not None

    def otherwise(_: _Taken) -> bool:
        return True

    def is_closed_kind(taken: _Taken) -> bool:
        return taken.kind in (RequestKind.NONE, RequestKind.MARKETING_DATE)

    def is_raised_kind(taken: _Taken) -> bool:
        return taken.kind in RAISED_KINDS

    def left_for_him(taken: _Taken) -> bool:
        return taken.ran is Ran.LEFT_FOR_HIM

    def by_setting(taken: _Taken) -> bool:
        event = taken.item.event
        return (
            taken.decision is not None
            and taken.decision.outcome is deciding.Outcome.DONE
            and event is not None
            and event[0] == IMMUTABLE_ID
        )

    guarding = Step(
        "guard_scheduling_judgement", "guard_unasked_claude", guarded, Kind.SUB_CHAIN
    )
    judging = Step(
        "judge_scheduling_request",
        "judge what the item holds for his calendar",
        judge,
        Kind.CLAUDE,
    )
    closing = Step("close_without_raising", "close the check with nothing raised", close)
    leaving = Step("leave_unclear_request", "leave_for_him", leave_unclear, Kind.SUB_CHAIN)
    finding_people = Step(
        "find_request_people", "take the people from the address fields", find_people
    )
    wording_step = Step(
        "word_scheduling_request", "word the request and read its times", word, Kind.CLAUDE
    )
    deciding_step = Step("decide_scheduling_level", "decide_level", decide, Kind.SUB_CHAIN)
    carrying = Step("carry_out_by_setting", "submit_call", carry_out, Kind.SUB_CHAIN)
    clashing = Step(
        "find_request_clashes", "look_up_records", find_clashes, Kind.SUB_CHAIN
    )
    proposing = Step(
        "propose_free_time", "propose a free time within what is left open", propose
    )
    preparing = Step(
        "prepare_expected_answer",
        "prepare the answer the sender expects",
        prepare,
        Kind.CLAUDE,
    )
    keeping = Step(
        "keep_raised_request", "keep the raised request in prepared work", keep
    )
    ending = Step("end_scheduling_check", "end the check", end)

    guard_state = Branch(
        "scheduling_guard_state",
        "may a model read it?",
        (Case("no", has_ended, ending), Case("yes", otherwise, judging)),
    )
    scheduling_state = Branch(
        "scheduling_state",
        "value",
        (
            Case("left for him by a failure", left_for_him, ending),
            Case("stopped or no answer", has_ended, ending),
            Case("none or marketing date", is_closed_kind, closing),
            Case("invitation, proposed meeting or event notice", is_raised_kind, finding_people),
            Case("other", otherwise, leaving),
        ),
    )
    worded_state = Branch(
        "scheduling_wording_state",
        "worded?",
        (Case("no", has_ended, ending), Case("yes", otherwise, deciding_step)),
    )
    level_state = Branch(
        "scheduling_level_state",
        "a setting carries it out?",
        (
            Case("not done or left for him", has_ended, ending),
            Case("yes", by_setting, carrying),
            Case("no", otherwise, clashing),
        ),
    )
    clashes_state = Branch(
        "scheduling_clashes_state",
        "records read?",
        (Case("no", has_ended, ending), Case("yes", otherwise, proposing)),
    )
    answer_state = Branch(
        "scheduling_answer_state",
        "answer prepared?",
        (Case("no", has_ended, ending), Case("yes", otherwise, keeping)),
    )
    return Chain(
        "check_scheduling_request",
        guarding,
        {
            guarding: guard_state,
            judging: scheduling_state,
            closing: ending,
            leaving: ending,
            finding_people: wording_step,
            wording_step: worded_state,
            deciding_step: level_state,
            carrying: ending,
            clashing: clashes_state,
            proposing: preparing,
            preparing: answer_state,
            keeping: ending,
        },
    )


def _answering(item: RequestItem) -> deciding.Action:
    """Step 6's action: answering the invitation, which sends its response to its organiser, as a
    setting's work."""
    sender = () if item.sender is None else (item.sender,)
    return deciding.Action(
        row=settings.row(INVITATION_ROW),
        effect=deciding.Effect.SEND,
        item=ItemFacts(
            sender=item.sender,
            recipients=(*item.to, *item.cc),
            subject=item.subject,
            at=item.received,
        ),
        asked_by=deciding.Asker.SETTING,
        queued_at=item.received,
        recipients=sender,
    )
