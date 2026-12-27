"""`take_up_left_items`, which takes up the items unasked work left while that work was stopped, and
the items whose check could not complete, once the work can start again (Stevens project,
`docs/design/chains/take-up-left-items.md`, "Main path" and "Extensions"; unasked-work R-199, R-202,
R-247; assistant spec R-200; E6.3 outcome 6). Every step is code. The items are the records'
`left_items` (`docs/areas/records/design/records-store.md`, "Data").

One run of the chain takes every item its event can take up. The choices where the chain file and
the lead's decisions leave them open are (E6.3):
- The chain library refuses a branch with one target, so `resumed_check_state` has a "no" case too,
  leading to `end_item_take_up`, which returns what the run did. "yes" holds where some item's check
  failed again.
- `start` returns nothing, so it says that an item's check could not complete by raising
  `CheckCouldNotComplete`. The core's `start` for an item left for its check must therefore return
  only once that check has its answer.
- An item's row is taken up just before its work starts, not after. The started work can leave the
  same item again (the guard's `leave_waiting` reaches `Records.leave_item`, which keeps a row that is
  still open), and a take-up after it would remove what the work just left; taken up first, the work
  makes a fresh open row of its own. The cost is that a process that dies while the work runs loses
  the item, which is rarer than a stop coming back. Where the start raises, the item is left again:
  with reason `CHECK` where its check could not complete for the first time (R-200), with its own
  reason for any other error. The kind, identity and `left_by` are the row's.
- An item whose check fails again was taken up before its start, so before `leave_for_him`, which is
  given the item's identity and the step `resume_item_work`. Where `leave_for_him` raises, the item
  is left again with reason `CHECK`.
- Two events can list the same rows. Where the take-up raises `ValueError` and the row is no longer
  open, another run has the item: it is skipped, nothing starts, and it is in no field of `TakenUp`.
- An error for one item, in `resume_item_work` or `leave_resumed_item`, is kept in `TakenUp.errors`
  (with the item left again as above, and any error leaving it again kept too) and the other items go
  on, so that `leave_resumed_item` and `end_item_take_up` still run for them. The last step, either
  `leave_resumed_item` or `end_item_take_up`, raises an `ExceptionGroup` of the kept errors once its
  own work is done: it is the one place every item has come to its end, and `run` passes a step's
  error out as raised, so the starter sees each error. `TakenUp` is lost then; each error's item is
  left again or already handled. Only `Exception` is caught: an interrupt ends the run.
- An error in `list_left_items` or `guard_resumed_item` ends the run before any row is taken up.
- `TakenUp.unchecked` holds the rows as they were listed, not the rows left again.
- The started work may leave its item for its check itself (its own `leave_waiting` with `CHECK`),
  whether it then returns or raises `CheckCouldNotComplete`. Either way that is a failed check: after
  the start, the chain looks for an open `CHECK` row of the same item made since its take-up. For an
  item taken up for its check, that is its second failure, so that row is taken up too and the item
  goes to him once; without this the next run took it up, started it and left it again for ever
  (lane-b's finding, routed by meta, 2026-12-22). For an item taken up after a stop or a sign-in, it
  is the first failure, and the row the work left stands for the setting's next run.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol

from stevens_assistant.chains import Branch, Case, Chain, Kind, Step
from stevens_assistant.chains.find_changes import NewMail
from stevens_assistant.m365.errors import SignIn
from stevens_assistant.records import LeftItem, LeftReason
from stevens_assistant.sessions.limits import StopNow

type Resumed = SignIn | StopNow | str
"""What started the chain: a sign-in that renewed (it lists the `SIGN_IN` rows), a stop that ended (the
`WARNING` and `LIMIT` rows), or a `str` that names whose next run it is, the setting's ID or the
chain's name (`"new_mail"` for new mail), which lists the `CHECK` rows whose `left_by` equals it (the
records keep the setting's ID or chain's name, not a run's). `SignIn` is a `str` too, so test for it
first."""

NEW_MAIL = "new_mail"
"""The `left_by` of an item new mail left, and the chain that starts it again."""


class CheckCouldNotComplete(Exception):
    """Raised by `start` where the check of the item's work could not complete (R-200)."""


class LeftItems(Protocol):
    """The three methods of `Records` the chain calls."""

    def leave_item(
        self, kind: str, identity: str, reason: LeftReason, left_by: str, time: datetime
    ) -> int: ...

    def left_items(self) -> list[LeftItem]: ...

    def take_up_left_item(self, number: int, time: datetime) -> None: ...


@dataclass(frozen=True)
class TakenUp:
    """What a run did with each item its event listed."""

    started: tuple[LeftItem, ...] = ()
    refused: tuple[LeftItem, ...] = ()
    """The guard did not let them start (extension 3a); they stay left."""
    unchecked: tuple[LeftItem, ...] = ()
    """Their check could not complete for the first time; left again for their setting's next run."""
    for_him: tuple[LeftItem, ...] = ()
    """Their check could not complete again (extension 4a)."""
    errors: tuple[tuple[LeftItem, Exception], ...] = ()
    """Each item whose start, `leave_for_him` or leaving again raised, with the error, in the order
    raised. The chain's last step raises them as an `ExceptionGroup`."""


@dataclass(frozen=True)
class _Listed:
    """The items on their way through the guard's path."""

    items: tuple[LeftItem, ...]
    done: TakenUp = TakenUp()


def _takes(because: Resumed, item: LeftItem) -> bool:
    """Whether the event takes the item up (the lead's decision 2)."""
    if isinstance(because, SignIn):
        return item.reason is LeftReason.SIGN_IN
    if isinstance(because, StopNow):
        # Once a try has passed no stop is in force, so either stop's items are taken up.
        return item.reason in (LeftReason.WARNING, LeftReason.LIMIT)
    return item.reason is LeftReason.CHECK and item.left_by == because


def take_up_left_items(
    records: LeftItems,
    guard: Callable[[LeftItem], bool],
    start: Callable[[str, object], None],
    leave_for_him: Callable[[str, str, str], None],
    clock: Callable[[], datetime],
) -> Chain[Resumed, TakenUp]:
    """`guard` is `guard_unasked_claude`, true where the item's work may start. `start` starts a chain
    by name (the core's `StartChain`). `leave_for_him` is given the item's identity, its kind and
    the step's ID."""

    def receive(because: Resumed) -> Resumed:
        return because

    def list_left(because: Resumed) -> _Listed:
        return _Listed(tuple(item for item in records.left_items() if _takes(because, item)))

    def guard_items(listed: _Listed) -> _Listed:
        allowed = tuple(item for item in listed.items if guard(item))
        refused = tuple(item for item in listed.items if item not in allowed)
        return _Listed(allowed, TakenUp(refused=refused))

    def take_up(item: LeftItem) -> bool:
        """Takes the item's row up; false where another run already took it up."""
        try:
            records.take_up_left_item(item.number, clock())
        except ValueError:
            if item.number in {open_.number for open_ in records.left_items()}:
                raise
            return False
        return True

    def leave_again(
        item: LeftItem, reason: LeftReason, errors: list[tuple[LeftItem, Exception]]
    ) -> None:
        try:
            records.leave_item(item.kind, item.identity, reason, item.left_by, clock())
        except Exception as error:
            errors.append((item, error))

    def left_checked_again(item: LeftItem) -> LeftItem | None:
        """The open row the item's own work left for its check after it was taken up, if any.

        Only a row left under the item's own `left_by` counts. A chain in `WORK` that the run
        started and that fails leaves a row under its own name, which waits for that chain's run
        (R-200). The triage operations, `sort_by_need` and `move_marketing_out_of_inbox`, leave
        theirs under `new_mail`, so on new_mail's taken-up run their failure counts as the item's
        check failing again, as R-200 wants."""
        for open_ in records.left_items():
            if (
                (open_.kind, open_.identity) == (item.kind, item.identity)
                and open_.number != item.number
                and open_.reason is LeftReason.CHECK
                and open_.left_by == item.left_by
            ):
                return open_
        return None

    def resume(listed: _Listed) -> TakenUp:
        started: list[LeftItem] = []
        unchecked: list[LeftItem] = []
        failed_again: list[LeftItem] = []
        errors: list[tuple[LeftItem, Exception]] = []
        for item in listed.items:
            try:
                if not take_up(item):
                    continue
            except (ValueError, LookupError) as error:
                errors.append((item, error))
                continue
            could_not_check = False
            try:
                if item.left_by == NEW_MAIL:
                    start(NEW_MAIL, NewMail(item.identity))
                else:
                    start(item.left_by, item.identity)
            except CheckCouldNotComplete:
                could_not_check = True
            except Exception as error:
                errors.append((item, error))
                leave_again(item, item.reason, errors)
                continue
            checked_again = left_checked_again(item)
            if not could_not_check and checked_again is None:
                started.append(item)
            elif item.reason is LeftReason.CHECK:
                # Its second failed check: the row its work left is taken up, so that the next run
                # does not start it again, and the item goes to him once (R-200).
                if checked_again is not None:
                    try:
                        take_up(checked_again)
                    except (ValueError, LookupError) as error:
                        errors.append((item, error))
                        continue
                failed_again.append(item)
            else:
                unchecked.append(item)
                if checked_again is None:
                    leave_again(item, LeftReason.CHECK, errors)
        return replace(
            listed.done,
            started=tuple(started),
            unchecked=tuple(unchecked),
            for_him=tuple(failed_again),
            errors=tuple(errors),
        )

    def raise_kept(taken: TakenUp) -> TakenUp:
        """Ends the run: the chain's last step calls it once its own work is done."""
        if taken.errors:
            raise ExceptionGroup(
                f"take_up_left_items: {len(taken.errors)} item(s) failed",
                [error for _, error in taken.errors],
            )
        return taken

    def leave(taken: TakenUp) -> TakenUp:
        errors = list(taken.errors)
        for item in taken.for_him:
            try:
                leave_for_him(item.identity, item.kind, resuming.id)
            except Exception as error:
                errors.append((item, error))
                leave_again(item, LeftReason.CHECK, errors)
        return raise_kept(replace(taken, errors=tuple(errors)))

    def end(taken: TakenUp) -> TakenUp:
        return raise_kept(taken)

    receiving = Step(
        "receive_resume_event", "receive the event that lets left work start again", receive
    )
    listing = Step("list_left_items", "list the items left, with why each was left", list_left)
    guarding = Step("guard_resumed_item", "guard_unasked_claude", guard_items, Kind.SUB_CHAIN)
    resuming = Step(
        "resume_item_work", "start the item's work again from where it was left", resume
    )
    leaving = Step("leave_resumed_item", "leave_for_him", leave, Kind.SUB_CHAIN)
    ending = Step("end_item_take_up", "end the run with what each item came to", end)

    checked = Branch(
        "resumed_check_state",
        "its check failed again?",
        (
            Case("yes", lambda taken: bool(taken.for_him), leaving),
            Case("no", lambda taken: not taken.for_him, ending),
        ),
    )
    return Chain(
        "take_up_left_items",
        receiving,
        {receiving: listing, listing: guarding, guarding: resuming, resuming: checked},
    )
