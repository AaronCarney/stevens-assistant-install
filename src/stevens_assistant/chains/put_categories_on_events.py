"""`put_categories_on_events`, the categories his parts put on his events (Stevens project,
`docs/design/chains/put-categories-on-events.md`; unasked-work R-235, deciding R-169 and R-170,
settings R-99; E8.6).

`take_in_account` starts it, as its follow-on, once it has recorded that an event came onto a
calendar of his own that he can change, or changed (E7.6, `FollowOns.put_categories_on_events`,
which is given the happening and its number).

E8.6 builds steps 1 to 3, 5 and 6 and extensions 1a, 2a, 3a, 3b, 5a and 5b. Step 4, whether he took
the category off before, is not built (E8.6 outcome 1), so a category is put on whenever an event a
part covers changes without it. Where the call's check cannot complete (5b), the event is left
waiting with reason `CHECK`, by the setting's ID, so that `take_up_left_items` runs the chain on it
again at the setting's next run and leaves it for him if the check fails again (assistant R-200).

Step 3 decides each category apart: the action given to `check_level` carries the category
(`deciding.Action.category`), so `deciding` reads only the parts that name it, because a part covers
only putting on its own category (R-235), and parts naming different categories neither disagree nor
make each other stricter (R-169, R-170). The write goes to `writes` with the same action, so `writes`
and the gate decide it as step 3 did (meta's review of b1c9b811, item 1).

What the core wires is given in `CategoryWork` as a function: the check against the work's own
write (E6.4), the group put to him when the run ends (E8.3's `confirm_group`), leaving an event for
him (E8.3's `leave_for_him`), leaving it waiting (`Records.leave_item`) and the day's report (E8.4's
`report_run`).

A category whose level check answers R-200's limit, or whose read or change raises a product error,
cannot complete its check (5b): the event is left waiting once, by the first step that could not
complete. A category `deciding` leaves for him (R-173: a part naming it whose cover cannot be told)
leaves the event for him once, as it is shown, with reason `COVER_CANNOT_TELL`; parts naming one
category cannot disagree (R-170), so no other reason arises. An asking part's call is built on a read
of the event as it stands and handed to `hold_for_group` as a `Line` with `asks_him`, since the row is
not gated and no other prompt would ask him (group-approval design, Data); `report` still gets the
`Put`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from stevens_assistant.calendar.primitives.changing import (
    add_event_category_call,
    read_standing,
)
from stevens_assistant.calls import Asker, Call
from stevens_assistant.chains import Branch, Case, Chain, Kind, Step
from stevens_assistant.chains.decide_level import LevelSettings, check_level
from stevens_assistant.chains.runs import CALL_NOT_MADE
from stevens_assistant.deciding import Action, Effect, Outcome
from stevens_assistant.deciding import Asker as Asked
from stevens_assistant.gate import Line, PromptNotBuilt, RepeatRefused, Waiting
from stevens_assistant.records import ItemShown, LeftForHimReason, ShownKind
from stevens_assistant.records.happenings import Happening
from stevens_assistant.records.left_items import LeftReason
from stevens_assistant.settings import row
from stevens_assistant.settings.records import ItemFacts, Part, Setting
from stevens_assistant.writes import AlreadyDone, Result
from stevens_assistant.writes.effects import effect_after_read, effect_of

__all__ = [
    "CategoryPart",
    "CategoryWork",
    "Covered",
    "EventHappened",
    "Levelled",
    "Put",
    "SkipReason",
    "Skipped",
    "put_categories_on_events",
    "shown",
]

_NOT_COMPLETED = (*CALL_NOT_MADE, RepeatRefused)
"""The errors of step 4's write after which its check has not completed, so the event waits for the
work's next run (extension 5b): a call that failed or was barred, and a write the gate will not make
again because its earlier outcome is unknown, as `mail/operations/sort_by_need.py` sorts it."""


@dataclass(frozen=True)
class CategoryPart:
    """A part of the setting that covers an event, with the one category it puts on (R-235: each part
    names one category from his category list). The category is the part's own `action`."""

    part: Part
    category: str


class SkipReason(StrEnum):
    """Why a run put no category on the event."""

    OWN_CHANGE = "this work made the change"
    """Extension 1a: the change was this work's own write, which brings no second run."""
    NO_PART = "no part covers the event"
    """Extension 2a, which also holds where the setting has no part or cannot be read."""
    NOT_DONE = "each covering part is not done"
    """Extension 3a, for every part that covers the event."""


@dataclass(frozen=True)
class Skipped:
    """The run ended for the event with no category put on and none put to him."""

    happening: int | None
    """The happening's number, as `record_happening` returned it, or None for an event extension
    S1 listed."""
    reason: SkipReason


@dataclass(frozen=True)
class EventHappened:
    """The chain's input: what `take_in_account` gives its follow-on, or an event extension S1
    listed from his calendar."""

    happening: Happening
    number: int | None
    """The happening's number, as `record_happening` returned it, or None for an event S1 listed,
    for which no happening was recorded."""
    run: str | None = None
    """The run S1 started over the events already on his calendar, which asks for the calls; None
    for a run started on a happening, which `run_asker` names by the happening's number."""

    def __post_init__(self) -> None:
        if (self.number is None) == (self.run is None):
            raise ValueError("an event carries either its happening's number or the run that listed it")


@dataclass(frozen=True)
class Covered:
    """Step 2's answer: the parts that cover the event, at least one."""

    event: EventHappened
    parts: tuple[CategoryPart, ...]


@dataclass(frozen=True)
class Levelled:
    """Step 3's answer: the covering parts by their own level, each deciding its own category alone
    (R-169), those not done left out (3a)."""

    event: EventHappened
    done: tuple[CategoryPart, ...]
    """Parts done without asking: their categories are put on (step 5)."""
    asks: tuple[CategoryPart, ...]
    """Parts that ask him: their categories go to him as one group when the run ends (3b)."""
    left: tuple[CategoryPart, ...] = ()
    """Parts `deciding` left for him: the event is left for him with their categories."""
    waiting: tuple[CategoryPart, ...] = ()
    """Parts whose level check could not complete (5b): the event waits for the next run."""


@dataclass(frozen=True)
class Put:
    """Step 5's answer, which step 6 reports: what became of each category."""

    event: EventHappened
    added: tuple[str, ...]
    """Categories put on, or already on (5a)."""
    held: tuple[str, ...]
    """Categories held for his answer in the run's group (3b)."""
    left: tuple[str, ...]
    """Categories `deciding` left for him, the event left for him."""
    waiting: tuple[str, ...] = ()
    """Categories whose check could not complete, the event left for the next run (5b)."""
    already_done: tuple[str, ...] = ()
    """Categories whose write `writes` answered `AlreadyDone`, so nothing was written: the same
    write, under the setting's key with the same fields its parts read, was made before, as where he
    took the category off without changing what the parts read (meta's review of b1c9b811, item
    3)."""


@dataclass(frozen=True)
class CategoryWork:
    """What the chain reads and calls."""

    settings: LevelSettings
    """His settings, from which the chain reads the row `categorising-an-event-by-a-part` for step 2
    and through which `check_level` decides each category in step 3, within the check wait they
    give."""
    own_addresses: tuple[str, ...]
    """His mailbox's addresses, as `check_level` takes them."""
    find_parts: Callable[[Setting | None, Happening], tuple[CategoryPart, ...]]
    """Step 2: `calendar.operations.find_category_parts`."""
    skip: Callable[[int | None, SkipReason], Skipped]
    """Extensions 1a, 2a and 3a: `calendar.operations.skip_event_category`."""
    own_write: Callable[[Happening], bool]
    """Step 1: whether the change is this work's own write (E6.4; `docs/design/writes.md`, Pieces)."""
    submit: Callable[[Call, Action | None], Result]
    """`submit_call`'s run on `writes.submit(call, action=action)`: C10's category write comes with
    the action step 3 decided, which `writes` requires of a setting's write and by which the gate
    names the part that approved it (records R-101); the standing read comes with none."""
    time_zone: str
    """His mailbox's zone, which C10's call takes."""
    hold_for_group: Callable[[Line], None]
    """3b: the setting's run's `Run.hold`, which keeps the line for the group its end puts to him
    through `gate.confirm_group` (E8.3)."""
    leave_for_him: Callable[[EventHappened, ItemShown, LeftForHimReason], None]
    """Leaves the event for him, as it is shown and with the reason (E8.3's `leave_for_him`)."""
    leave_waiting: Callable[[EventHappened, LeftReason, str], None]
    """5b: records that the chain left the event as it is, for the reason given, by the step of the
    given ID, as `check_scheduling_request`'s. The core records it through `Records.leave_item` with
    `left_by` the setting's ID, `ROW`, so that `take_up_left_items` started with that ID runs the
    chain on the event again."""
    report: Callable[[Put], None]
    """Step 6: adds the event to the day's report of this setting's work (E8.4's `report_run`)."""


ROW = "categorising-an-event-by-a-part"
"""The setting's ID, which is its appendix row's name."""


def put_categories_on_events(work: CategoryWork) -> Chain[EventHappened, Put | Skipped]:
    def reads(call: Call) -> Result:
        return work.submit(call, None)

    def check_own(event: EventHappened) -> EventHappened | Skipped:
        if work.own_write(event.happening):
            return work.skip(event.number, SkipReason.OWN_CHANGE)
        return event

    def find_parts(event: EventHappened) -> Covered | Skipped:
        try:
            setting: Setting | None = work.settings.current(ROW)
        except LookupError:
            setting = None
        parts = work.find_parts(setting, event.happening)
        if not parts:
            return work.skip(event.number, SkipReason.NO_PART)
        return Covered(event, parts)

    def decide_levels(covered: Covered) -> Levelled | Skipped:
        done: list[CategoryPart] = []
        asks: list[CategoryPart] = []
        left: list[CategoryPart] = []
        waiting: list[CategoryPart] = []
        for category, naming in _by_category(covered.parts).items():
            decision = check_level(
                _action(covered.event.happening, category),
                work.settings,
                work.own_addresses,
            )
            first = naming[0]
            if decision.limit == "R-200":
                waiting.append(first)
            elif decision.outcome is Outcome.LEFT_FOR_HIM:
                left.append(first)
            elif decision.outcome is Outcome.DONE:
                done.append(first)
            elif decision.outcome is Outcome.ASKS:
                asks.append(first)
        if not (done or asks or left or waiting):
            return work.skip(covered.event.number, SkipReason.NOT_DONE)
        return Levelled(covered.event, tuple(done), tuple(asks), tuple(left), tuple(waiting))

    def add(levelled: Levelled) -> Put:
        event = levelled.event
        identity = event.happening.identity
        asker = _event_asker(event)
        added: list[str] = []
        already_done: list[str] = []
        held: list[str] = []
        refused: list[str] = []
        left = [p.category for p in levelled.left]
        waiting = [p.category for p in levelled.waiting]
        # The first step whose check could not complete, which leaves the event waiting.
        waited_at = levels.id if waiting else None
        for done in levelled.done:
            try:
                standing = read_standing(reads, identity, work.time_zone, asker)
                call = add_event_category_call(
                    identity, done.category, work.time_zone, standing, asker
                )
                result = work.submit(call, _action(event.happening, done.category))
            except _NOT_COMPLETED:
                waiting.append(done.category)
                waited_at = waited_at or add_step.id
                continue
            except PromptNotBuilt:
                # It would fail again on every try, so it goes to him at once, as `sort_by_need`
                # leaves its item (assistant R-200).
                refused.append(done.category)
                continue
            if isinstance(result, Waiting):
                held.append(done.category)
            elif isinstance(result, AlreadyDone):
                already_done.append(done.category)
            else:
                added.append(done.category)
        for asking in levelled.asks:
            try:
                standing = read_standing(reads, identity, work.time_zone, asker)
            except CALL_NOT_MADE:
                waiting.append(asking.category)
                waited_at = waited_at or add_step.id
                continue
            call = add_event_category_call(
                identity, asking.category, work.time_zone, standing, asker
            )
            work.hold_for_group(_line(call, asking.category, event.happening))
            held.append(asking.category)
        # Once per event: a run marks an item left for him once, and an item has one open left row.
        # A cover that cannot tell is named over a refused change where both leave it.
        if left:
            work.leave_for_him(event, shown(event.happening), LeftForHimReason.COVER_CANNOT_TELL)
        elif refused:
            work.leave_for_him(event, shown(event.happening), LeftForHimReason.CHANGE_REFUSED)
        left.extend(refused)
        if waited_at is not None:
            work.leave_waiting(event, LeftReason.CHECK, waited_at)
        return Put(
            event, tuple(added), tuple(held), tuple(left), tuple(waiting), tuple(already_done)
        )

    def report(put: Put) -> Put:
        work.report(put)
        return put

    def ended(skipped: Skipped) -> Skipped:
        """The steps before answer `Skipped` through `work.skip`, so the run ends with it as it is."""
        return skipped

    check = Step("check_change_by_this_work", "check whether this work made the change", check_own)
    find = Step("find_category_parts", "find each part whose scope covers the event", find_parts)
    levels = Step(
        "decide_category_level", "decide each part's level", decide_levels, Kind.SUB_CHAIN
    )
    add_step = Step("add_event_category", "add the categories", add, Kind.SUB_CHAIN)
    report_step = Step("report_category_run", "report the run", report, Kind.SUB_CHAIN)
    skip = Step("skip_event_category", "leave the categories off the event", ended)
    return Chain(
        "put_categories_on_events",
        check,
        {
            check: _either("own_change_state", "made by this work?", EventHappened, find, skip),
            find: _either("parts_state", "any part covers it?", Covered, levels, skip),
            levels: _either("category_level_state", "any part done or asking?", Levelled, add_step, skip),
            add_step: report_step,
        },
    )


def run_asker(happening: int) -> Asker:
    """Who asks for the calls of the run started on the happening of that number: the setting, whose
    ID keys its writes (E6.4; `docs/design/writes.md`, Data), and that run, since nothing on main
    gives the chain a `Run`. The run ID decides no write: a write with an action is keyed by the
    setting and the fields its parts read, not by the run, so a second run over a changed event is a
    new write because the event's fields differ; this row stores no gate approval, and the asker and
    `WorkEntry` leave the run out. Only the gate's `_held_by` reads it, for group lines in 0.2. Two
    starts on the same happening share it, and `writes` serialises their writes, so the second is
    `AlreadyDone` (meta's review of b1c9b811, ask 2)."""
    return _asker(f"{ROW} happening {happening}")


def _event_asker(event: EventHappened) -> Asker:
    """The asker of S1's run for an event it listed, else of the run its happening started; an
    event carries one of the two (`EventHappened.__post_init__`)."""
    match event:
        case EventHappened(run=str(run)):
            return _asker(run)
        case EventHappened(number=int(number)):
            return run_asker(number)
        case _:
            raise ValueError("an event carries either its happening's number or the run that listed it")


def _asker(run: str) -> Asker:
    return Asker(setting=ROW, setting_run=run)


def _either(branch: str, text: str, going_on: type, then: Step, skip: Step) -> Branch:
    """A branch that goes on where the step answered `going_on`, and ends the run where it skipped."""

    def goes_on(answer: object) -> bool:
        return isinstance(answer, going_on)

    def skipped(answer: object) -> bool:
        return isinstance(answer, Skipped)

    return Branch(branch, text, (Case("go on", goes_on, then), Case("skip", skipped, skip)))


def _by_category(parts: tuple[CategoryPart, ...]) -> dict[str, tuple[CategoryPart, ...]]:
    """The covering parts by the category each names, in the order each category first comes."""
    grouped: dict[str, list[CategoryPart]] = {}
    for found in parts:
        grouped.setdefault(found.category, []).append(found)
    return {category: tuple(naming) for category, naming in grouped.items()}


def _line(call: Call, category: str, event: Happening) -> Line:
    """The asking category's line for the run's group: counted by its category (R-240), with its
    undo (R-208), the effect `writes` finds for the call after its read, and the action `deciding`
    was given."""
    return Line(
        call=call,
        effect=effect_after_read(call, effect_of(call.command)),
        counted_as=f"category {category} put on",
        undo=f"the category {category} can be taken off the event",
        action=_action(event, category),
        asks_him=True,
        shown=shown(event),
    )


def shown(event: Happening) -> ItemShown:
    """The event as he is shown it: its title and its start, which `take_in_account` records in the
    field "start", or, where none was recorded, when it changed or was found."""
    subject = event.fields.get("subject")
    start = event.fields.get("start")
    when = start if isinstance(start, datetime) else event.time or event.found
    return ItemShown(ShownKind.EVENT, title=subject if isinstance(subject, str) else "", when=when)


def _action(event: Happening, category: str) -> Action:
    """Putting `category` on the event, as `deciding` reads it: the subject alone (E8.6 outcome 1),
    and the category, by whose parts alone it is decided."""
    subject = event.fields.get("subject")
    return Action(
        row=row(ROW),
        effect=Effect.OTHER,
        item=ItemFacts(subject=subject if isinstance(subject, str) else None),
        asked_by=Asked.SETTING,
        queued_at=event.time or event.found,
        category=category,
    )
