"""The steps of the chain `sort_by_need`, which marks each new message by what it needs from him
(Stevens project, `docs/design/chains/sort-by-need.md`; unasked-work R-54; E4.2 outcomes 1, 4 and
10). `triage.sort_by_need` gives the chain to `new_mail`."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import cast

from stevens_assistant.chains import Branch, Case, Chain, Kind, Step
from stevens_assistant.chains.guard_unasked_claude import ClaudeStep, Refused
from stevens_assistant.chains.guard_unasked_claude import Ran as GuardRan
from stevens_assistant.deciding import Action, Asker, Effect, Outcome
from stevens_assistant.gate import PromptNotBuilt, RepeatRefused, Waiting
from stevens_assistant.judgement import NO_ANSWER
from stevens_assistant.m365.errors import (
    NoPermission,
    NotFoundOrInvalid,
    OutcomeUnknown,
    ProgramFailed,
    SignIn,
    Throttled,
)
from stevens_assistant.mail.operations import put_new_category
from stevens_assistant.mail.operations.triage import (
    NEED_CATEGORIES,
    NOT_AN_EMERGENCY,
    MarketingKind,
    Need,
    NeedRun,
    NewMessage,
    Ran,
    TriageSteps,
)
from stevens_assistant.mail.operations.triage_questions import NEED_ANSWERS, need_inputs
from stevens_assistant.mail.primitives.message import get
from stevens_assistant.records import LeftForHimReason
from stevens_assistant.records.left_items import LeftReason
from stevens_assistant import settings
from stevens_assistant.settings import Row
from stevens_assistant.settings.records import ItemFacts

__all__ = ["need_chain"]

_MARKING = "marking-new-mail-by-need"
_SUGGESTING = "preparing-suggestions-unasked"
"""The settings appendix rows of this work (settings first defaults; unasked-work R-54, suggestions
R-57)."""

_COLOURS = {"Action": "preset0", "FYI": "preset7"}
"""The colour each mark's category is added to his list in: red for "Action" and blue for "FYI"."""

_CANNOT_COMPLETE = (OutcomeUnknown, ProgramFailed, Throttled, RepeatRefused)
"""The errors of step 4's calls after which the mark's check has not completed (extension 4a): a
write that may or may not have been made, a program that failed or ran out of time, Graph still
answering to slow down, and a write that the gate will not make again because its earlier outcome is
unknown."""

_CANNOT_BE_MADE = (NoPermission, NotFoundOrInvalid, PromptNotBuilt)
"""The errors of step 4's calls after which the item is left for him at once: no permission or route,
a message or category that is not there or not valid, and a call no prompt can show. The batch goes
on and its report lists the item (assistant R-200, last bullet).

`SignInNeedsHim` is in neither set and comes out of the chain, because a sign-in that needs him stops
the whole batch and not one item (unasked-work R-247), which is `new_mail`'s to do."""

_JUDGE_TEXT = "judge what the message needs from him"


@dataclass(frozen=True)
class _Sorting:
    """What one step passes to the next."""

    message: NewMessage
    ran: Ran | None = None
    """How the run ends for the item, once a step has settled it."""
    said: str = ""
    """What the judgement answered, where the guard ran it."""
    need: Need | None = None
    suggest: bool = False
    """Preparing suggestions unasked was decided done for the item (step 5)."""
    suggestions_started: bool = False


def need_chain(steps: TriageSteps) -> Chain[NewMessage, NeedRun]:
    def decide_need_sort_level(message: NewMessage) -> _Sorting:
        if message.flood:  # Step 2 ends the run, and a flood's item is not even decided on.
            return _Sorting(message)
        kind = steps.kept_kind(message)
        decision = steps.decide(_action(settings.row(_MARKING), Effect.MARK, message, kind))
        # The chain file draws done and not done only, so any other answer also changes nothing.
        return _Sorting(message, None if decision.outcome is Outcome.DONE else Ran.NOT_DONE)

    def guard_need_judgement(sorting: _Sorting) -> _Sorting:
        # No ending here is recorded by this chain: the guard has recorded an item it left (guard
        # extension 1a) and run `leave_for_him` on a refused one (2a), and a flood's item is
        # `new_mail`'s.
        if sorting.message.flood:
            return replace(sorting, ran=Ran.WAITING)
        guarded = steps.guard(_judgement_of(sorting.message))
        if isinstance(guarded, GuardRan):
            return replace(sorting, said=cast(str, guarded.answer))
        if isinstance(guarded, Refused):
            return replace(sorting, ran=Ran.LEFT_FOR_HIM)
        return replace(sorting, ran=Ran.WAITING)

    def _judgement_of(message: NewMessage) -> ClaudeStep:
        """Step 3's judgement as the guard runs it. It names mgraphctl's sign-in, through which the
        chain's later reads and writes go, so that a sign-in that needs him leaves the item waiting
        before any model reads it (unasked-work R-247; lane-k's ruling, 2026-12-22); and it cannot be
        the limits' try, being a judgement."""
        return ClaudeStep(
            item=message.item.item,
            kind="message",  # `items.kind` of a message, as `take_in_account` writes it.
            # `new_mail` starts this chain for a message, and take-up can start only it again
            # with the message (take-up chain, extension 4c).
            left_by="new_mail",
            sign_ins=frozenset({SignIn.MGRAPHCTL}),
            run=lambda go: steps.judgement.ask(
                "judge_need_from_him", need_inputs(message, steps.mailbox), go=go
            ),
        )

    def judge_need_from_him(sorting: _Sorting) -> _Sorting:
        answer = sorting.said
        if answer == NO_ANSWER:
            # The check could not complete, so the item stays as it is for the next run. Leaving
            # it for him when that run fails too is the caller's, as at step 4 (assistant R-200).
            steps.leave_waiting(sorting.message, LeftReason.CHECK, "judge_need_from_him")
            return replace(sorting, ran=Ran.TRY_AGAIN)
        need = Need(answer) if answer in NEED_ANSWERS else Need.OTHER
        return replace(sorting, need=need)

    def mark_need_on_message(sorting: _Sorting) -> _Sorting:
        need = sorting.need
        assert need is not None and need is not Need.OTHER  # `need_state` sends no other here.
        # Decided again as the mark is made, because he may narrow the setting while the judgement
        # runs (deciding spec R-176); any answer but done makes no mark, as at step 1.
        kind = steps.kept_kind(sorting.message)
        again = steps.decide(_action(settings.row(_MARKING), Effect.MARK, sorting.message, kind))
        if again.outcome is not Outcome.DONE:
            return replace(sorting, ran=Ran.NOT_DONE)
        category = NEED_CATEGORIES[need]
        other_marks = {name.casefold() for name in NEED_CATEGORIES.values() if name != category}
        try:
            # The write sends the message's whole list, so it is read again here: the judgement may
            # take a while, and a category he adds meanwhile would be lost with the list read before.
            read = get(steps.submit, sorting.message.item.item, steps.asked_by)
            held = tuple(c for c in read.categories if c.casefold() not in other_marks)
            result = put_new_category(
                steps.submit,
                sorting.message.item.item,
                category,
                held,
                steps.asked_by,
                colour=_COLOURS[category],
            )
        except _CANNOT_COMPLETE:
            # Extension 4a. A run does not know whether it is a retry, so leaving the item for him
            # when it fails again is the caller's (`new_mail`, E6.5; assistant R-200).
            steps.leave_waiting(sorting.message, LeftReason.CHECK, "mark_need_on_message")
            return replace(sorting, ran=Ran.TRY_AGAIN)
        except _CANNOT_BE_MADE:
            steps.leave_for_him(
                sorting.message, LeftForHimReason.CHANGE_REFUSED, NOT_AN_EMERGENCY
            )
            return replace(sorting, ran=Ran.LEFT_FOR_HIM)
        # A setting of his may hold a category call for his approval; no mark is made yet then.
        return replace(sorting, ran=Ran.ASKED if isinstance(result, Waiting) else Ran.MARKED)

    def leave_unsorted_need(sorting: _Sorting) -> _Sorting:
        steps.leave_for_him(
            sorting.message, LeftForHimReason.COULD_BE_IMPORTANT, NOT_AN_EMERGENCY
        )
        return replace(sorting, ran=Ran.LEFT_FOR_HIM)

    def decide_suggestion_level(sorting: _Sorting) -> _Sorting:
        kind = steps.kept_kind(sorting.message)
        suggesting = _action(settings.row(_SUGGESTING), Effect.OTHER, sorting.message, kind)
        decision = steps.decide(suggesting)
        return replace(sorting, suggest=decision.outcome is Outcome.DONE)

    def prepare_reply_suggestions(sorting: _Sorting) -> _Sorting:
        steps.prepare_suggestions(sorting.message)
        return replace(sorting, suggestions_started=True)

    def report_need_run(sorting: _Sorting) -> NeedRun:
        assert sorting.ran is not None  # Every path to the last step has settled it.
        run = NeedRun(
            sorting.message.item, sorting.ran, sorting.need, sorting.suggestions_started
        )
        # A waiting item is listed too, while it waits (`guard_unasked_claude` extension 1a).
        steps.report_run(_MARKING, run)
        return run

    decide = Step("decide_need_sort_level", "decide_level", decide_need_sort_level, Kind.SUB_CHAIN)
    report = Step("report_need_run", "report_run", report_need_run, Kind.SUB_CHAIN)
    guard = Step(
        "guard_need_judgement", "guard_unasked_claude", guard_need_judgement, Kind.SUB_CHAIN
    )
    judge = Step("judge_need_from_him", _JUDGE_TEXT, judge_need_from_him, Kind.CLAUDE)
    mark = Step("mark_need_on_message", "submit_call", mark_need_on_message, Kind.SUB_CHAIN)
    leave = Step("leave_unsorted_need", "leave_for_him", leave_unsorted_need, Kind.SUB_CHAIN)
    suggestion = Step(
        "decide_suggestion_level", "decide_level", decide_suggestion_level, Kind.SUB_CHAIN
    )
    prepare = Step(
        "prepare_reply_suggestions",
        "prepare_suggestions",
        prepare_reply_suggestions,
        Kind.SUB_CHAIN,
    )
    level = Branch(
        "need_level_state",
        "level",
        (
            Case("not done", lambda s: s.ran is Ran.NOT_DONE, report),
            Case("done", lambda s: True, guard),
        ),
    )
    guarded = Branch(
        "need_guard_state",
        "guard",
        (
            Case("waiting", lambda s: s.ran is Ran.WAITING, report),
            Case("refused for content", lambda s: s.ran is Ran.LEFT_FOR_HIM, report),
            Case("passes", lambda s: True, judge),
        ),
    )
    value = Branch(
        "need_state",
        "value",
        (
            Case("no answer", lambda s: s.ran is Ran.TRY_AGAIN, report),
            Case("other", lambda s: s.need is Need.OTHER, leave),
            Case("needs his reply, needs something else, information only", lambda s: True, mark),
        ),
    )
    after_mark = Branch(
        "need_mark_state",
        "mark",
        (
            Case(
                "not marked",
                lambda s: s.ran in (Ran.TRY_AGAIN, Ran.LEFT_FOR_HIM, Ran.NOT_DONE),
                report,
            ),
            Case("marked or waiting for him", lambda s: True, suggestion),
        ),
    )
    suggestion_level = Branch(
        "suggestion_level_state",
        "level",
        (
            Case("done and needs his reply", lambda s: s.suggest and s.need is Need.REPLY, prepare),
            Case("not done or no reply needed", lambda s: True, report),
        ),
    )
    then: dict[Step, Step | Branch] = {
        decide: level,
        guard: guarded,
        judge: value,
        leave: report,
        mark: after_mark,
        suggestion: suggestion_level,
        prepare: report,
    }
    return Chain("sort_by_need", decide, then)


def _action(row: Row, effect: Effect, message: NewMessage, kind: MarketingKind | None) -> Action:
    """The action `decide_level` is asked about. New mail is queued when it arrives, so the time it
    was received stands for the time the work was queued. The kept marketing kind is one of the
    item's tags, because a kind a spec names for the product to give an item is scoped as a tag and
    `ItemFacts.kind` is the kind of item, such as a message (settings design, Data; settings
    R-163)."""
    facts = ItemFacts(
        sender=message.sender,
        recipients=(*message.to, *message.cc),
        subject=message.subject,
        tags=None if kind is None else frozenset({kind.value}),
        at=message.received,
    )
    return Action(row, effect, facts, Asker.SETTING, message.received)
