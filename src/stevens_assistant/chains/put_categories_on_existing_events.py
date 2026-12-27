"""Extension S1's start (Stevens project, `docs/design/chains/put-categories-on-events.md`,
extensions S1 and 3b; E8.6 outcome 5): storing a version of the setting for categories on events
that reaches items already on his account starts one run of `put_categories_on_events` over every
event already on his calendars.

The events come from a read of his calendars, not from the records, so no happening is recorded for
them and the run asks for their calls. Each series is listed once, as its master, because Outlook
categorises only a whole series (E8.6, "Which events S1's run reaches"). The whole run is one
setting's run, so the categories that ask him are put to him as one group when it ends (3b).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, time
from typing import Protocol
from zoneinfo import ZoneInfo

from stevens_assistant.arrivals import visible_name
from stevens_assistant.calendar.primitives.calendars import Calendar, list_calendar_groups
from stevens_assistant.calendar.primitives.reads import (
    Event,
    When,
    list_calendar_events_by_immutable_id,
)
from stevens_assistant.calendar.primitives.shared import Submit
from stevens_assistant.calls import Asker
from stevens_assistant.chains import run
from stevens_assistant.chains.put_categories_on_events import (
    ROW,
    CategoryWork,
    EventHappened,
    put_categories_on_events,
)
from stevens_assistant.chains.runs import CALL_NOT_MADE, NotDoneReason, Run, Stopped
from stevens_assistant.chains.store_setting_change import StartRun
from stevens_assistant.chains.take_in_account.types import ItemKind, Source
from stevens_assistant.records import IMMUTABLE_ID
from stevens_assistant.m365.errors import M365Error, ProgramFailed
from stevens_assistant.records import ItemShown, ShownKind
from stevens_assistant.records.happenings import (
    AddressKind,
    Happened,
    Happening,
    Part,
    PersonOnItem,
)
from stevens_assistant.settings.records import Reach, Setting

__all__ = ["StartRun", "StartedRuns", "existing_events_starter"]

_log = logging.getLogger(__name__)



class StartedRuns(Protocol):
    """The marks of the versions of a setting a run was started for."""

    def claim(self, setting_id: str, version: int) -> bool:
        """Marks a run as started for the setting's version, and returns True only where that
        version was not marked before. The check and the mark are one atomic step, so that of two
        starts for one version only one runs. The mark is keyed by setting and version, not by
        approval entry, since a version that needed no prompt, or one started later than the
        version that made its run pending, comes with no entry (`StartRun`, E6.7). The marks
        live in the settings store that numbers the versions, so that they are made fresh with
        it: marks kept past a fresh store would turn away its versions as they are numbered
        again from the start."""
        ...

    def end_claim(self, setting_id: str, version: int) -> None:
        """Keeps that the run this version's claim started has ended, done, failed or stopped. A
        claim with no end at the core's next start is a run a kill or crash cut short, which the
        core alerts him of (medium 2 of the review of 1063da79)."""
        ...


def existing_events_starter(
    *,
    submit: Submit,
    open_run: Callable[[], Run],
    category_work: Callable[[Run, Asker, tuple[str, ...]], Callable[[EventHappened], CategoryWork]],
    own_addresses: Callable[[Asker], tuple[str, ...]],
    started: StartedRuns,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> StartRun:
    """The function that starts extension S1's run.

    `submit` makes the reads that list his calendars and their events. `open_run` opens one
    setting's run; the core gives `lambda: runs.start(RunKind.SETTING, ROW)`. `category_work` is
    given that run, the asker of the run's reads and his addresses, once the run is open, and gives
    the builder of what the chain reads and calls for each event: the core builds its `submit` from
    `Run.submit`, so that his stop reaches each write and the run's end lists it, shown as that
    event, its hold from `Run.hold` and its `leave_for_him` from `Run.leave`. A read it makes
    there, such as his mailbox's zone, whose call is not made (`CALL_NOT_MADE`) ends the run as
    failed, as a failed list of his calendars does. `own_addresses` reads his mailbox's addresses,
    by which a calendar is told to be his own, with the run's asker once the run is open. It raises
    where they cannot be read or are read as none, so that the run ends as failed: with none, no
    calendar would be his, and a run that went on would end as done with nothing, its claim
    keeping it from running again."""

    def start(setting: Setting, entry: int | None) -> None:
        if setting.reach is not Reach.EXISTING_TOO:
            return
        # Claimed before the run begins, so that a run that fails partway is not repeated on its
        # own, and on every start, with or without an entry, since a start is at least once.
        if not started.claim(setting.id, setting.version):
            return
        try:
            _run(setting, entry)
        finally:
            # However the run ended short of a kill, which runs no `finally`.
            try:
                started.end_claim(setting.id, setting.version)
            except Exception as error:
                # The next start then alerts him that it stopped partway, the safe side.
                _log.error("the run's end could not be kept: %s", type(error).__name__)

    def _run(setting: Setting, entry: int | None) -> None:
        named_by = f"version {setting.version}" if entry is None else str(entry)
        run_id = f"{ROW} existing items {named_by}"
        try:
            with open_run() as setting_run:
                asker = Asker(setting=ROW, setting_run=run_id)
                try:
                    addresses = own_addresses(asker)
                    own = frozenset(address.casefold() for address in addresses)
                    work_on = category_work(setting_run, asker, addresses)
                except CALL_NOT_MADE as error:
                    _log.error("the run's reads could not be made: %s", type(error).__name__)
                    # Raised on, so that the run ends as failed.
                    raise
                try:
                    groups = list_calendar_groups(submit, asker)
                except CALL_NOT_MADE as error:
                    _log.error("the calendars could not be listed: %s", type(error).__name__)
                    # Raised on, so that the run ends as failed.
                    raise
                for group in groups:
                    for calendar in group.calendars:
                        if not _his_to_change(calendar, own):
                            continue
                        if setting_run.stopped:
                            raise Stopped
                        _run_calendar(
                            work_on, setting_run, submit, calendar, asker, run_id, clock(), own
                        )
        except Stopped:
            # Caught outside the `with`, so that the run ends as stopped, and not raised on, since
            # the step that called the starter would log a stopped run as a failed start. Raised
            # by the next change the run sends, or by the check of `Run.stopped` before each
            # calendar and each event, so that nothing more is read once he stops it.
            return
        except CALL_NOT_MADE:
            # The run's reads or the list of the calendars could not be made: it is logged, and
            # has ended the run.
            return

    return start


def _his_to_change(calendar: Calendar, own: frozenset[str]) -> bool:
    """Whether the calendar is one of his own that he can change: its owner is one of `own`, his
    addresses casefolded."""
    return calendar.can_edit and calendar.owner is not None and calendar.owner.casefold() in own


def _run_calendar(
    work_on: Callable[[EventHappened], CategoryWork],
    setting_run: Run,
    submit: Submit,
    calendar: Calendar,
    asker: Asker,
    run_id: str,
    found: datetime,
    own: frozenset[str],
) -> None:
    """Runs the chain on each event of `calendar`, with the work `work_on` builds for it; `own` is
    his addresses casefolded."""
    try:
        listed = list_calendar_events_by_immutable_id(submit, calendar.item.item, asker)
    except M365Error as error:
        # The work runs on many items, so it goes on with the other calendars (assistant R-200).
        # The log names the calendar by its ID and the error by its kind, since a name or a
        # message could hold what is his (records CH-14).
        _log.error(
            "the events of the calendar %s could not be listed: %s",
            calendar.item.item,
            type(error).__name__,
        )
        setting_run.not_reached(calendar.item.item, NotDoneReason.CHECK_NOT_COMPLETED)
        return
    for event in listed.events:
        if setting_run.stopped:
            raise Stopped
        try:
            happening = _happening(event, calendar.item.item, found, own)
            happened = EventHappened(happening, None, run=run_id)
            run(put_categories_on_events(work_on(happened)), happened)
        except Stopped:
            raise
        except Exception as error:
            # One event's error does not end the work on the others (assistant R-200). The log
            # holds no message, which could hold what is his (records CH-14).
            _log.error(
                "an event of the calendar %s was not finished: %s: %s",
                calendar.item.item,
                event.item.item,
                type(error).__name__,
            )
            setting_run.not_finished(
                event.item.item, NotDoneReason.CHECK_NOT_COMPLETED, _shown(event)
            )


def _shown(event: Event) -> ItemShown | None:
    """The event as the run's end shows it, its title and its start, or None where its start
    cannot be converted, so that an event the conversion failed on is still recorded. A calendar
    not reached is shown as None, since no `ShownKind` names a calendar."""
    try:
        start = _instant(event.start, event.all_day)
    except Exception:
        return None
    return ItemShown(ShownKind.EVENT, event.subject, start)


def _happening(event: Event, calendar: str, found: datetime, own: frozenset[str]) -> Happening:
    """An event as the list gives it, with the fields take-in records for one. It follows
    `_happening` in `chains/take_in_account/calendar.py`, except that its location is the
    calendar's ID, and it is given as changed, with no time: only an event he organises (`own`, his
    addresses casefolded) is verified, any other is unverified and marked (arrivals R-91, R-120),
    and the organiser's name gets the character pass (`visible_name`, R-86, R-114)."""
    start = _instant(event.start, event.all_day)
    unverified = event.organizer is None or event.organizer.casefold() not in own
    organiser = ()
    if event.organizer is not None:
        organiser = (
            PersonOnItem(
                event.organizer,
                AddressKind.EMAIL,
                Part.ORGANISER,
                visible_name(event.organizer_name),
            ),
        )
    return Happening(
        kind=ItemKind.EVENT,
        identity_type=IMMUTABLE_ID,
        identity=event.item.item,
        happened=Happened.CHANGED,
        time=None,
        found=found,
        source=Source.CALENDAR,
        location=calendar,
        fields={
            "subject": event.subject,
            "start": start,
            "end": _instant(event.end, event.all_day),
            "all_day": event.all_day,
            "type": event.kind,
            "is_cancelled": event.cancelled,
            "show_as": event.show_as,
            "place": event.place,
        },
        people=organiser,
        series=event.series,
        occurrence_start=None if event.series is None else start,
        unverified=unverified,
        marked=unverified,
    )


def _instant(when: When, all_day: bool) -> datetime:
    """The time as an instant, as `_instant` in `chains/take_in_account/calendar.py` gives it: an
    all-day event's dates are kept as midnight UTC."""
    if all_day:
        return datetime.combine(when.at.date(), time(), UTC)
    try:
        zone = ZoneInfo(when.time_zone)
    except (KeyError, ValueError) as error:
        raise ProgramFailed(
            f"an event's time is in a zone that cannot be read: {when.time_zone}"
        ) from error
    return when.at.replace(tzinfo=zone).astimezone(UTC)
