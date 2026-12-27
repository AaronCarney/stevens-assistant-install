"""The steps of `move_marketing_out_of_inbox`, which moves new mail that is marketing, a cold pitch
or an automatic notification out of his inbox without asking him first (unasked-work R-55; assistant
R-419; Stevens project, `docs/design/chains/move-marketing-out-of-inbox.md`, "Main path" and
"Extensions"; E4.2 outcomes 5, 6, 7 and 10)."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import cast

from stevens_assistant import deciding, settings
from stevens_assistant.chains import Branch, Case, Chain, Kind, Step
from stevens_assistant.chains.guard_unasked_claude import ClaudeStep, Refused
from stevens_assistant.chains.guard_unasked_claude import Ran as GuardRan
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
from stevens_assistant.mail.operations.triage import (
    MARKETING_ANSWERS,
    MARKETING_FOLDER,
    NOT_AN_EMERGENCY,
    MarketingKind,
    MarketingRun,
    NewMessage,
    Ran,
    Screen,
    TriageSteps,
)
from stevens_assistant.mail.operations.triage_questions import marketing_inputs
from stevens_assistant.records import LeftForHimReason
from stevens_assistant.records.left_items import LeftReason
from stevens_assistant.settings.records import ItemFacts

_SETTING = "moving-marketing-out-of-the-inbox"

_CANNOT_COMPLETE = (OutcomeUnknown, ProgramFailed, Throttled, RepeatRefused)
"""The move's outcome is unknown or its check could not complete (extension 6a)."""

_REFUSED = (NoPermission, NotFoundOrInvalid, PromptNotBuilt)
"""The move cannot be made, so the item is left for him and the batch goes on (assistant R-200)."""


@dataclass(frozen=True)
class _Taken:
    """The new message with what the steps so far found of it."""

    message: NewMessage
    outcome: deciding.Outcome | None = None
    """What the latest `decide_level` gave. None for a flood's item, which it is not asked about, and
    where the level cannot be told until the kind is judged."""
    ran: Ran = Ran.LEFT_IN_INBOX
    said: str = ""
    """What the judgement answered, where the guard ran it."""
    kind: MarketingKind | None = None
    screen: Screen | None = None
    folder: str | None = None
    """The folder's ID where the item was moved, or where he is asked to move it."""
    destination: str = MARKETING_FOLDER
    """The name of the folder the latest `decide_level` named for the item: the covering part's
    own, else the setting's, else `MARKETING_FOLDER` (settings R-99, R-168)."""
    parts_disagree: bool = False
    """The latest `decide_level` left the item for him because its parts disagree (extension 1c)."""


def move_marketing_chain(steps: TriageSteps) -> Chain[NewMessage, MarketingRun]:
    """The chain `triage.move_marketing_out_of_inbox` gives. Its steps and branches are those the
    chain file draws."""

    def decide_level(message: NewMessage) -> _Taken:
        # A flood's item is left as it is by code's part too (unasked-work R-199).
        if message.flood:
            return _Taken(message)
        decision = steps.decide(_moving(message))
        outcome = decision.outcome
        # Not extension 1d yet where only the kind is missing: the judgement gives it.
        if outcome is deciding.Outcome.LEFT_FOR_HIM and decision.kind_unjudged:
            return _Taken(message)
        if outcome in (deciding.Outcome.NOT_DONE, deciding.Outcome.BARRED):
            return _Taken(message, outcome, Ran.NOT_DONE)  # Extension 1a.
        return _Taken(
            message,
            outcome,
            parts_disagree=decision.parts_disagree,
            destination=decision.destination or MARKETING_FOLDER,
        )

    def guard(taken: _Taken) -> _Taken:
        # No ending here is recorded by this chain: the guard has recorded an item it left
        # (`guard_unasked_claude` extension 1a) and run `leave_for_him` on a refused one (2a), and a
        # flood's item is `new_mail`'s.
        if taken.message.flood:
            return replace(taken, ran=Ran.WAITING)
        guarded = steps.guard(_judgement_of(taken.message))
        if isinstance(guarded, GuardRan):
            return replace(taken, said=cast(str, guarded.answer))
        if isinstance(guarded, Refused):
            return replace(taken, ran=Ran.LEFT_FOR_HIM)
        return replace(taken, ran=Ran.WAITING)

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
                "judge_marketing_kind", marketing_inputs(message), go=go
            ),
        )

    def judge(taken: _Taken) -> _Taken:
        said = taken.said
        if said == NO_ANSWER:
            # The check failed, so the item is left as it is and taken up again (assistant R-200);
            # leaving it for him where it fails again is the caller's (`new_mail`, E6.5).
            steps.leave_waiting(taken.message, LeftReason.CHECK, judging.id)
            return replace(taken, ran=Ran.TRY_AGAIN)
        if said not in MARKETING_ANSWERS:  # "other"
            return taken
        kind, screen = MARKETING_ANSWERS[said]
        return replace(taken, kind=kind, screen=screen)

    def leave_unsorted(taken: _Taken) -> _Taken:
        if taken.outcome is not deciding.Outcome.LEFT_FOR_HIM:
            reason = LeftForHimReason.COULD_BE_IMPORTANT  # "other" (leave-for-him 0b).
        elif taken.parts_disagree:
            reason = LeftForHimReason.PARTS_DISAGREE  # Extension 1c (leave-for-him 1c).
        else:
            reason = LeftForHimReason.COVER_CANNOT_TELL  # Extension 1d.
        steps.leave_for_him(taken.message, reason, NOT_AN_EMERGENCY)
        return replace(taken, ran=Ran.LEFT_FOR_HIM)

    def keep(taken: _Taken) -> _Taken:
        assert taken.kind is not None  # `marketing_kind_state` sends only a judged kind here.
        steps.keep_kind(taken.message, taken.kind)
        return taken

    def decide_level_by_kind(taken: _Taken) -> _Taken:
        # A part's scope may name the kind (settings R-163), which only now exists, so this answer
        # and not the first one says what is done with the item (meta's ruling of 2026-12-22).
        decision = steps.decide(_moving(taken.message, taken.kind))
        outcome = decision.outcome
        if outcome in (deciding.Outcome.NOT_DONE, deciding.Outcome.BARRED):
            return replace(taken, outcome=outcome, ran=Ran.NOT_DONE)  # Extension 1a.
        return replace(
            taken,
            outcome=outcome,
            parts_disagree=decision.parts_disagree,
            destination=decision.destination or MARKETING_FOLDER,
        )

    def screen_for_him(taken: _Taken) -> _Taken:
        reason = (
            LeftForHimReason.NOT_QUITE_WITHIN_THE_WORK
            if taken.screen is Screen.NOT_QUITE_WITHIN
            else LeftForHimReason.COULD_BE_IMPORTANT
        )
        steps.leave_for_him(taken.message, reason, NOT_AN_EMERGENCY)
        return replace(taken, ran=Ran.LEFT_FOR_HIM)

    def move(taken: _Taken) -> _Taken:
        # A `SignInNeedsHim` is not caught: it stops the whole batch (unasked-work R-247), which is
        # `new_mail`'s to do.
        try:
            # The folder of the part that covers the item, which the decide with its kind named
            # (settings R-99, R-168); `confirm_group` is given the same one.
            folder = steps.find_folder(taken.destination)
            if taken.outcome is deciding.Outcome.ASKS:
                # Extension 1b. A move is not gated, so the gate would not hold it: `confirm_group`
                # puts it to him and carries it out once he approves.
                steps.confirm_group(taken.message, folder)
                return replace(taken, ran=Ran.ASKED, folder=folder)
            action = _moving(taken.message, taken.kind)  # As step 4b decided it.
            result = steps.move(taken.message.item.item, folder, action)
        except _CANNOT_COMPLETE:
            # The item is taken up at the next run; leaving it for him where that fails too is the
            # caller's (`new_mail`, E6.5), which knows that a run is a retry (assistant R-200).
            steps.leave_waiting(taken.message, LeftReason.CHECK, moving.id)
            return replace(taken, ran=Ran.TRY_AGAIN)
        except _REFUSED:
            steps.leave_for_him(
                taken.message, LeftForHimReason.CHANGE_REFUSED, NOT_AN_EMERGENCY
            )
            return replace(taken, ran=Ran.LEFT_FOR_HIM)
        if isinstance(result, Waiting):
            return replace(taken, ran=Ran.ASKED)
        return replace(taken, ran=Ran.MOVED, folder=folder)

    def report(taken: _Taken) -> MarketingRun:
        run = _run(taken)
        steps.report_run(_SETTING, run)
        return run

    def is_not_done(taken: _Taken) -> bool:
        return taken.ran is Ran.NOT_DONE

    def is_left_by_decide(taken: _Taken) -> bool:
        return taken.outcome is deciding.Outcome.LEFT_FOR_HIM

    def is_waiting(taken: _Taken) -> bool:
        return taken.ran is Ran.WAITING

    def is_refused(taken: _Taken) -> bool:
        return taken.ran is Ran.LEFT_FOR_HIM

    def is_unanswered(taken: _Taken) -> bool:
        return taken.ran is Ran.TRY_AGAIN

    def is_none(taken: _Taken) -> bool:
        return taken.kind is MarketingKind.NONE

    def is_other(taken: _Taken) -> bool:
        return taken.kind is None

    def is_screened(taken: _Taken) -> bool:
        return taken.screen is not Screen.PLAIN

    def otherwise(_: _Taken) -> bool:
        return True

    deciding_level = Step("decide_marketing_level", "decide_level", decide_level, Kind.SUB_CHAIN)
    guarding = Step("guard_marketing_judgement", "guard_unasked_claude", guard, Kind.SUB_CHAIN)
    judging = Step(
        "judge_marketing_kind",
        "judge whether it is marketing, a pitch or a notification",
        judge,
        Kind.CLAUDE,
    )
    leaving = Step("leave_unsorted_message", "leave_for_him", leave_unsorted, Kind.SUB_CHAIN)
    keeping = Step("keep_marketing_kind", "keep the kind on the item in the records", keep)
    screening = Step("screen_marketing_for_him", "leave_for_him", screen_for_him, Kind.SUB_CHAIN)
    deciding_by_kind = Step(
        "decide_marketing_level_by_kind", "decide_level", decide_level_by_kind, Kind.SUB_CHAIN
    )
    moving = Step("move_marketing_message", "submit_call", move, Kind.SUB_CHAIN)
    reporting = Step("report_marketing_run", "report_run", report, Kind.SUB_CHAIN)

    level = Branch(
        "marketing_level_state",
        "level",
        (
            Case("not done", is_not_done, reporting),
            Case("parts disagree or cover cannot be told", is_left_by_decide, leaving),
            Case("done without asking or asks him", otherwise, guarding),
        ),
    )
    guarded = Branch(
        "marketing_guard_state",
        "may a model read it?",
        (
            Case("no", is_waiting, reporting),
            Case("refused for content", is_refused, reporting),
            Case("yes", otherwise, judging),
        ),
    )
    kind = Branch(
        "marketing_kind_state",
        "kind",
        (
            Case("no answer", is_unanswered, reporting),
            Case("none", is_none, reporting),
            Case("other", is_other, leaving),
            Case("marketing, cold pitch or notification", otherwise, keeping),
        ),
    )
    # The level comes first, so that work not done offers him nothing (extension 1a). One branch
    # holds both questions, because a branch of the chain library cannot lead to another.
    importance = Branch(
        "importance_state",
        "level, and could it be important?",
        (
            Case("not done", is_not_done, reporting),
            Case("parts disagree or cover cannot be told", is_left_by_decide, leaving),
            Case("could be important", is_screened, screening),
            Case("done without asking or asks him, not important", otherwise, moving),
        ),
    )
    return Chain(
        "move_marketing_out_of_inbox",
        deciding_level,
        {
            deciding_level: level,
            guarding: guarded,
            judging: kind,
            leaving: reporting,
            keeping: deciding_by_kind,
            deciding_by_kind: importance,
            screening: reporting,
            moving: reporting,
        },
    )


def _run(taken: _Taken) -> MarketingRun:
    return MarketingRun(taken.message.item, taken.ran, taken.kind, taken.screen, taken.folder)


def _moving(message: NewMessage, kind: MarketingKind | None = None) -> deciding.Action:
    """The action `decide_level` decides: moving this item, with its kind once that is judged. The
    marketing kind is one of the item's tags, because a kind a spec names for the product to give an
    item is scoped as a tag, and `ItemFacts.kind` is the kind of item, such as a message (settings
    design, Data; settings R-163). The first default's place is named; the folder the move uses is
    the one the `Decision` names, the covering part's own destination, else the setting's (settings
    R-99, R-168), and `MARKETING_FOLDER` only where neither names one."""
    return deciding.Action(
        row=settings.row(_SETTING),
        effect=deciding.Effect.MOVE,
        item=ItemFacts(
            sender=message.sender,
            recipients=(*message.to, *message.cc),
            subject=message.subject,
            at=message.received,
            tags=None if kind is None else frozenset({kind.value}),
        ),
        asked_by=deciding.Asker.SETTING,
        queued_at=message.received,
        destination=MARKETING_FOLDER,
    )
