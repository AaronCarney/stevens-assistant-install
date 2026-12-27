"""`alert_left_unalerted`, the step of `start_core` that alerts him of items left whose alert did not
go (Stevens project, `docs/areas/assistant/areas/many-items/design/group-runs.md`, "When a step
fails"; many-items reports R-216).

A run's rows are unalerted either because a stop cut the run off before its end, or because its
end's alert was dropped (`alert_him` 2a) or failed, and the rows do not tell which. A run does not
outlive the core, so each run's rows get one alert now, naming them as left for him by the
setting's run and not told, without saying that the run was cut off. A row of work outside a run had
its alert tried when the item was left (`leave-for-him.md`, 2a); where that alert was dropped, as by
`setting-alerts` being off, or failed, the row is still unalerted. The rows of one setting outside a
run get one alert, naming each as left, so that forty rows left while alerts were off are not forty
notifications; a row whose own alert went, which the work record shows by a DONE entry under that
alert's limit key, counts as told and is marked alerted without being named again. A run's alert
has the key the run's end gave its alert, so that where that alert was sent and only its marking was
lost, `alert_him` 3a drops the repeat. That holds for an alert that is not an emergency: an
emergency goes past every limit and counts toward none (unasked-work FR-89), so `alert_him` keeps no
key for it, and an emergency whose first alert went but was not marked is sent again, which is the
safe side. `alert_him` drops each alert again while its rule still holds, and a row stays unalerted
until an alert for it is `Sent`, so every start tries it again.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime

from stevens_assistant.chains.alert_him import Alert, Dropped, Sent, SettingAlertOn, limit_key
from stevens_assistant.chains.important import items_left_alert
from stevens_assistant.chains.leave_for_him import outside_run_alert_key, run_alert_key
from stevens_assistant.records import LeftMark, Records

__all__ = ["alert_left_unalerted"]

_log = logging.getLogger(__name__)

def alert_left_unalerted(
    records: Records,
    alert: Callable[[Alert], Sent | Dropped],
    when: datetime,
) -> None:
    """Alerts him, through `alert` (which runs `alert_him`), of the rows of `records.unalerted()`
    whose alert was due when they were left (`alert_due`; never the setting's field as it is now).

    The rows of one run get one alert, naming them as left by the setting's run and not told, keyed
    as the run's end keyed its alert (`run_alert_key`), so that `alert_him` 3a drops it where the
    run's end's alert was sent but never marked. That holds for an alert that is not an emergency;
    an emergency's alert keeps no limit key (unasked-work FR-89), so an emergency whose first alert
    went but was not marked is sent again.

    The rows of one setting outside a run get one alert. A row whose own alert, keyed as
    `leave_for_him` keyed it (`outside_run_alert_key`), has a DONE entry under its limit key was
    told: it is marked alerted at `when` and left out of the alert. An emergency row has no such
    key, so it always stays in. The rest get one alert naming each as left, keyed by the setting
    and the set of those rows (`_outside_run_key`), so that a later start with the same rows makes
    the same key.

    An alert is an emergency where one of its rows is (FR-89), as the run's-end alert is for a run.
    No alert names a place where the items are listed: the dashboard's Reports page is always empty
    in 0.1.0 (fifth cut; meta's capability list of 0.1.0, fix 2).

    A group's rows are marked alerted, at `when`, only where its alert returned `Sent`, or
    `Dropped` as past its limit, which `alert_him` does only where an alert with the same key was
    sent, so he was told (meta's ruling of 2026-12-22 12:50, `leave-for-him.md` 2a). A drop as off
    or an error leaves them unalerted for the next start. An alert, a check of the record, or a
    marking, that raises is logged by its kind and the sweep goes on to the next group."""
    runs: dict[tuple[str, str], list[LeftMark]] = {}
    outside: dict[str, list[LeftMark]] = {}
    for mark in records.unalerted():
        # `mark_left` and the table's CHECK keep an alert due to a setting's rows.
        if not mark.alert_due or mark.setting_id is None:
            continue
        if mark.run_id:
            runs.setdefault((mark.run_id, mark.setting_id), []).append(mark)
        else:
            outside.setdefault(mark.setting_id, []).append(mark)

    for (run_id, setting_id), marks in runs.items():
        _send(
            _run_alert(run_id, setting_id, marks),
            alert,
            lambda marks=marks, run_id=run_id: records.mark_alerted(
                run_id, [mark.item for mark in marks], when
            ),
            "a run",
        )
    for setting_id, marks in outside.items():
        untold = [mark for mark in marks if not _told(records, mark, when)]
        if not untold:
            continue
        _send(
            _outside_alert(setting_id, untold),
            alert,
            lambda untold=untold: _mark_outside(records, untold, when),
            "work outside a run",
        )


def _told(records: Records, mark: LeftMark, when: datetime) -> bool:
    """Whether the row's own alert went: a DONE entry under the limit key of the alert
    `leave_for_him` made for it. Where so, the row is marked alerted at `when`. An emergency has no
    such key, so it is never told here. A check or a marking that raises is logged by its kind, and
    the row stays in its setting's alert, since telling him twice is the safe side."""
    key = limit_key(_left_alert(mark))
    if key is None:
        return False
    try:
        if records.done_work(key) is None:
            return False
        records.mark_alerted_outside_run(mark, when)
    except Exception as error:
        _log.error(
            "whether an item left outside a run was told could not be read or kept (%s); it is"
            " alerted again",
            type(error).__name__,
        )
        return False
    return True


def _mark_outside(records: Records, marks: Sequence[LeftMark], when: datetime) -> None:
    for mark in marks:
        records.mark_alerted_outside_run(mark, when)


def _send(
    made: Alert,
    alert: Callable[[Alert], Sent | Dropped],
    mark_alerted: Callable[[], None],
    whose: str,
) -> None:
    try:
        result = alert(made)
    except Exception as error:
        _log.error(
            "the alert for items %s left could not be sent (%s); the next start tries again",
            whose, type(error).__name__,
        )
        return
    if not (isinstance(result, Sent) or result == Dropped("3a")):
        _log.info("the alert for items %s left was dropped as off; kept for the next start", whose)
        return
    try:
        mark_alerted()
    except Exception as error:
        _log.error(
            "the items %s left could not be marked alerted (%s); the next start tries again",
            whose, type(error).__name__,
        )


def _named(mark: LeftMark) -> str:
    """One item as the alert names it, as `leave_for_him` names it; its ID is never shown."""
    return f"{mark.shown.text()} ({mark.reason})"


def _run_alert(run_id: str, setting_id: str, marks: list[LeftMark]) -> Alert:
    """The alert for a run's rows. It says only what the rows tell: a run of the setting left them
    for him and he was not told; not whether the run was cut off or ended and its alert did not
    go. Its key is the one the run's end gave its alert (`run_alert_key`), so that a run's-end alert
    that went before its rows were marked is not sent again."""
    items = "; ".join(_named(mark) for mark in marks)
    text = (
        f"A run of {setting_id} left these for you, and you were not told of them. Waiting for you:"
        f" {items}"
    )
    once_key = run_alert_key(setting_id, run_id, marks)
    # "items-left" is the kind of every items-left alert, `leave_for_him`'s and the run's end's
    # included, so that the limit `alert_him` keeps by kind and key is one for all of them. It is
    # written here as text so that tests/notify/test_callers.py can read it.
    return Alert(
        "items-left",
        text,
        SettingAlertOn(setting_id),
        once_key,
        any(mark.emergency for mark in marks),
    )


def _left_alert(mark: LeftMark) -> Alert:
    """The alert `leave_for_him` made for one row outside a run, worded and keyed as its was
    (`outside_run_alert_key`), whose limit key tells whether it went."""
    assert mark.setting_id is not None
    made = items_left_alert(mark.setting_id, "", (_named(mark),), mark.emergency)
    return replace(made, once_key=outside_run_alert_key(mark))


def _outside_alert(setting_id: str, marks: Sequence[LeftMark]) -> Alert:
    """The one alert for a setting's rows outside a run not yet told, worded as `leave_for_him`'s,
    naming each row; an emergency where any row is (FR-89)."""
    named = tuple(_named(mark) for mark in marks)
    emergency = any(mark.emergency for mark in marks)
    made = items_left_alert(setting_id, "", named, emergency)
    return replace(made, once_key=_outside_run_key(setting_id, marks))


def _outside_run_key(setting_id: str, marks: Sequence[LeftMark]) -> str:
    """The limit's key of a setting's alert for rows outside a run, built as `run_alert_key` builds a
    run's: the setting, then each row, as its item's ID and its reason, which together tell a row
    outside a run (`mark_alerted_outside_run`), in sorted order and once each, so that a later
    start with the same rows makes the same key. The words "outside a run" keep it apart from a
    run's key and from one row's own key (`outside_run_alert_key`)."""
    rows = sorted({f"{mark.item}\t{mark.reason}" for mark in marks})
    return f"{setting_id} outside a run\n" + "\n".join(rows)
