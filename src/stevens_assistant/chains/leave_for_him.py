"""`leave_for_him`, leaving an item undone, for him (Stevens project,
`docs/design/chains/leave-for-him.md`; assistant FR-77). It calls no model (assistant R-419).

In a run, the items-left alert is one for all the items, so it is made at the run's end by
`items_left_alert_for_run` (many-items reports R-216; group-runs design, "Order of steps", D), and
`leave_for_him` alerts nothing. Work on one item outside a run, its run ID empty, has no end to wait
for, so `leave_for_him` alerts at once (extension 2a; "Order of steps", E). An alert not sent, or
failing, leaves the mark unalerted for the core's start (extension 2b; "When a step fails").
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

from stevens_assistant.chains import Branch, Case, Chain, Kind, Step, run
from stevens_assistant.chains.alert_him import Alert, Dropped, Sent
from stevens_assistant.chains.important import items_left_alert, run_failed_alert
from stevens_assistant.records import ItemShown, LeftForHimReason, LeftMark, Records
from stevens_assistant.settings.records import Setting

if TYPE_CHECKING:
    # For the type only: `runs` uses this module.
    from stevens_assistant.chains.runs import ItemOutcome, NotDoneReason

__all__ = [
    "Leaving",
    "SettingsRead",
    "items_left_alert_for_run",
    "leave_for_him",
    "leave_for_him_chain",
    "outside_run_alert_key",
    "run_alert_key",
    "setting_alert_field",
]

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Leaving:
    """One item a caller has a reason to leave."""

    mark: LeftMark
    named_by_him: bool


class SettingsRead(Protocol):
    def current(self, setting_id: str) -> Setting: ...


def setting_alert_field(settings: SettingsRead, setting_id: str) -> bool:
    """The setting's own alert field, for `leave_for_him`'s `alert_field` from a caller outside a
    run, read as `alert_him` reads it for `SettingAlertOn`: a setting that does not exist counts as
    off. `setting-alerts` is not read: the mark's alert is due where "the setting's alert field" is
    on (group-runs design, Data), and `alert_him` drops the alert while `setting-alerts` is off, so
    the mark stays unalerted and the core's start tries it again ("When a step fails")."""
    try:
        return settings.current(setting_id).alert
    except LookupError:
        return False


def leave_for_him(
    records: Records,
    run_id: str,
    setting_id: str | None,
    item: str,
    shown: ItemShown,
    reason: LeftForHimReason,
    named_by_him: bool,
    *,
    alert_field: bool,
    alert: Callable[[Alert], Sent | Dropped],
    clock: Callable[[], datetime],
    emergency: bool = False,
) -> bool:
    """Marks the item left for him with how it is shown and its reason, and returns True. An item
    he named himself is never left: nothing is marked, and it returns False, for the caller to go on
    with the item.

    The caller decides to leave the item. Where its own model judgement answered that the item is
    within the work, it does not call this (extension 0a, reports R-237); an answer of "other" is
    treated as could be important, and it does (extension 0b, assistant R-200).

    The mark holds whether an alert was due (`alert_due`): a setting did the work and its alert
    field is on (`alert_field`) or the item is an emergency (unasked-work FR-89), in a run and outside
    one. His own request's mark has neither: with no setting (`setting_id` None), `alert_field` or
    `emergency` raises ValueError before anything is marked, so that a caller's mistake is not
    silently dropped. A caller outside a run reads `alert_field` with `setting_alert_field`.

    An empty `run_id` is work on one item outside a run. Where its alert is due, the alert goes at
    once to `alert`, which runs `alert_him`, and the mark is marked alerted only where that returns
    `Sent`, or `Dropped` as past its limit, which means an alert with the same key was sent (reports
    R-216; meta's ruling of 2026-12-22). The same item left again alerts again only for a new reason,
    unless it is an emergency, which has no limit. Where `alert` returns `Dropped` as off or raises,
    the mark stays unalerted for the core's start; the error is logged and does not come out."""
    if setting_id is None and (alert_field or emergency):
        raise ValueError("an alert field or an emergency is a setting's work: name the setting")
    mark = LeftMark(
        run_id,
        item,
        shown,
        reason,
        clock(),
        setting_id,
        emergency=emergency,
        alert_due=alert_field or emergency,
    )
    return run(leave_for_him_chain(records, alert, clock), Leaving(mark, named_by_him))


def leave_for_him_chain(
    records: Records,
    alert: Callable[[Alert], Sent | Dropped],
    clock: Callable[[], datetime],
) -> Chain[Leaving, bool]:
    """The sub-chain's steps. It returns whether the item was left."""

    def take(leaving: Leaving) -> Leaving:
        return leaving

    def keep(_: Leaving) -> bool:
        return False

    def mark_left(leaving: Leaving) -> Leaving:
        records.mark_left(leaving.mark)
        return leaving

    def alert_is_due(leaving: Leaving) -> bool:
        return not leaving.mark.run_id and leaving.mark.alert_due

    def send_alert(leaving: Leaving) -> tuple[LeftMark, bool]:
        """The mark, and whether its alert was sent."""
        mark = leaving.mark
        assert mark.setting_id is not None
        named = {mark.item: _named(mark.shown, mark.reason)}
        made = _alert(
            mark.setting_id, mark.run_id, named, mark.emergency, outside_run_alert_key(mark)
        )
        try:
            result = alert(made)
        except Exception as error:
            # By its kind alone: a message or traceback can carry text a mail wrote (CH-14).
            _log.error("the alert for an item left outside a run failed (%s)", type(error).__name__)
            return mark, False
        # `alert_him` drops as past its limit (3a) only where an alert with the same key was sent,
        # so he was told; a drop as off (2a) leaves the mark unalerted (meta's ruling of 2026-12-22).
        return mark, isinstance(result, Sent) or result == Dropped("3a")

    def send_none(_: Leaving) -> bool:
        return True

    def mark_alerted(tried: tuple[LeftMark, bool]) -> bool:
        records.mark_alerted_outside_run(tried[0], clock())
        return True

    def leave_for_start(_: tuple[LeftMark, bool]) -> bool:
        return True

    take_step = Step("take_item_to_leave", "take the item and the reason to leave it", take)
    keep_step = Step("keep_item_in_work", "keep the item in the work as its test chose", keep)
    mark_step = Step("mark_item_left", "mark the item left for him with its reason", mark_left)
    alert_step = Step("alert_item_left_outside_run", "alert_him", send_alert, Kind.SUB_CHAIN)
    no_alert_step = Step("send_no_item_alert", "send no alert here", send_none)
    alerted_step = Step("mark_item_alerted", "mark the item alerted", mark_alerted)
    start_step = Step(
        "leave_item_alert_for_start",
        "leave the mark unalerted for the core's start",
        leave_for_start,
    )
    named_by_him = Branch(
        "item_named_by_him",
        "did he name the item himself?",
        (
            Case("yes", lambda leaving: leaving.named_by_him, keep_step),
            Case("no", lambda leaving: not leaving.named_by_him, mark_step),
        ),
    )
    due = Branch(
        "item_alert_due_now",
        "left by a setting outside a run, and its alert due?",
        (
            Case("yes", alert_is_due, alert_step),
            Case("no", lambda leaving: not alert_is_due(leaving), no_alert_step),
        ),
    )
    sent = Branch(
        "item_alert_sent",
        "was the alert sent?",
        (
            Case("yes", lambda tried: tried[1], alerted_step),
            Case("no", lambda tried: not tried[1], start_step),
        ),
    )
    then = {take_step: named_by_him, mark_step: due, alert_step: sent}
    return Chain("leave_for_him", take_step, then)


def items_left_alert_for_run(
    records: Records,
    run_id: str,
    setting_id: str | None,
    not_finished: Sequence[ItemOutcome],
    emergency: bool = False,
    *,
    failed: bool = False,
    changed: bool = False,
) -> Alert | None:
    """The one alert that names every item the run left, and every item in `not_finished`, each as
    it is shown, with its reason (reports R-216), for the caller to run through `alert_him`, which
    holds it where the setting's alert field is off and it is no emergency. `not_finished` is the
    `RunEnd`'s items not finished for a reason other than his stop. An item left and not finished is
    named once, by its mark. None for a run of his own request, or a run with no item to name.

    `failed` marks a run an error ended (`RunEnd.failed`), and `changed` one that made a change
    before it: with items to name, the alert also says the run stopped on an error; with none, it
    is `run_failed_alert`, not None (meta's ruling of 2026-12-22 23:07)."""
    if setting_id is None:
        return None
    marks = records.left(run_id)
    named = {mark.item: _named(mark.shown, mark.reason) for mark in marks}
    for outcome in not_finished:
        named.setdefault(outcome.item, _named(outcome.shown, outcome.reason))
    once_key = run_alert_key(setting_id, run_id, marks)
    if not named:
        return run_failed_alert(setting_id, changed, once_key) if failed else None
    return _alert(setting_id, run_id, named, emergency, once_key, failed)


def run_alert_key(setting_id: str, run_id: str, marks: Iterable[LeftMark]) -> str:
    """The limit's key of the one items-left alert for a run's rows: the setting's ID, the run's ID
    and the IDs of the items left with an alert due, in the order of their IDs. The run's end and
    the restart sweep both build it, the sweep from the rows it can still read, so that where the
    run's end's alert was sent and only its marking was lost, `alert_him` 3a drops the sweep's as a
    repeat (group-runs design, "When a step fails"). The items not finished, and those left with no
    alert due, are named in the run's end's text but are not in the key, since the sweep cannot
    read them. IDs, not words, since two items can read the same."""
    due = sorted({mark.item for mark in marks if mark.alert_due})
    return f"{setting_id} {run_id}\n" + "\n".join(due)


def outside_run_alert_key(mark: LeftMark) -> str:
    """The limit's key of the alert for one row of work outside a run: its setting, its item and
    its reason, so that a new reason for the same item alerts once more (extension 2a). The restart
    sweep gives each such row an alert with this key, so that `alert_him` 3a drops it where the
    alert of 2a was sent and only its marking was lost."""
    return f"{mark.setting_id} \n{mark.item}\n{mark.reason}"


def _named(
    shown: ItemShown | None, reason: NotDoneReason | LeftForHimReason | None
) -> str:
    """One item as the alert names it. Its ID says nothing to him, so it is never shown."""
    text = "an item with no details" if shown is None else shown.text()
    return text if reason is None else f"{text} ({reason})"


def _alert(
    setting_id: str,
    run_id: str,
    named: Mapping[str, str],
    emergency: bool,
    once_key: str,
    failed: bool = False,
) -> Alert:
    """`items_left_alert` for `named`, each item's ID with its words, its limit kept by
    `once_key`."""
    alert = items_left_alert(setting_id, run_id, tuple(named.values()), emergency, failed)
    return replace(alert, once_key=once_key)
