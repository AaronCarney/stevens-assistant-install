"""The timers of unasked work (Stevens project, `docs/areas/assistant/areas/unasked-work/design/triggers.md`,
"Pieces"): each kind whose start is a `Schedule` is started when it falls due.

A timer's last run is kept through `LastRuns`, which the core backs with the records store's
`reader_marks`, under the reader name `timer:<kind name>`, so that a run survives a stop of the core.
A timer that fell due while the core was not running, once or many times, runs once at the next look.
So does one that has never run: its first-made time, kept under `timer-made:<kind name>` at the first
look of the first core that knew it, is what its first time is counted from.

A timer whose chain goes through a sign-in that needs him is held: it is not started and no last run is
kept, so it stays due and starts once, at the first look after the sign-in renews (unasked-work
R-247). A renewal also starts the take-up chain.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, time, timedelta, tzinfo
from typing import Protocol

from stevens_assistant.edge_triggers import Kind, Schedule, StartChain
from stevens_assistant.m365.signins import SignIn
from stevens_assistant.records import Records

LOOK_EVERY_SECONDS = 30
"""How often the timers look whether one is due."""

CHAIN_SIGN_INS: dict[str, frozenset[SignIn]] = {
    "compare_sent_weekly": frozenset({SignIn.MGRAPHCTL}),
    "make_synopsis": frozenset({SignIn.MGRAPHCTL}),
    "find_duplicate_contacts": frozenset({SignIn.SOFTERIA}),
}
"""The sign-ins each timer's chain goes through, by the sign-ins design, "Pieces": mgraphctl's for
mail and calendar, softeria's for contacts. A chain not named here goes through none, as `report_day`
does, which reads the records."""

_TAKE_UP_CHAIN = "take_up_left_items"

_log = logging.getLogger(__name__)


class LastRuns(Protocol):
    def last_run(self, kind: str) -> datetime | None:
        """When the kind's timer last started its chain; None where it never has."""
        ...

    def keep_last_run(self, kind: str, at: datetime) -> None: ...

    def first_made(self, kind: str) -> datetime | None:
        """When a core first had the kind's timer; None where none has yet."""
        ...

    def keep_first_made(self, kind: str, at: datetime) -> None: ...


class Timers:
    """Made once, at the core's start, with every kind whose start is a schedule; kinds whose start is
    a happening are ignored here."""

    def __init__(
        self,
        kinds: Sequence[Kind],
        start: StartChain,
        last_runs: LastRuns,
        *,
        clock: Callable[[], datetime],
        zone: tzinfo,
        needs_him: Callable[[SignIn], bool] = lambda _: False,
    ) -> None:
        self._kinds = tuple(kinds)
        self._start = start
        self._last_runs = last_runs
        self._clock = clock
        self._zone = zone
        self._needs_him = needs_him
        # Both in memory only, as the sign-ins' state is.
        self._marked: frozenset[SignIn] = frozenset()
        """The sign-ins that needed him at the last look."""
        self._held: set[str] = set()
        """The kinds held at the last look, so that a hold is logged once and not at every look."""
        # Held in UTC, as every time compared here is: two times of one zone compare and subtract by
        # their wall clock, which is wrong across a clock change.
        self._made = clock().astimezone(UTC)

    def due(self) -> tuple[Kind, ...]:
        """The kinds due now, by the clock, in the order they were given."""
        return tuple(kind for kind, _ in self._due())

    def run_due(self) -> None:
        """Starts the take-up chain for each sign-in renewed since the last look, then the chain of
        each kind due now, given the time it fell due, and keeps that time as its last run. A kind
        whose chain goes through a sign-in that needs him is left due. A chain that raises is logged
        and does not stop the others."""
        marked = frozenset(sign_in for sign_in in SignIn if self._needs_him(sign_in))
        self._take_up_renewed(marked)
        held: set[str] = set()
        for kind, due_time in self._due():
            if CHAIN_SIGN_INS.get(kind.chain, frozenset()) & marked:
                held.add(kind.name)
                if kind.name not in self._held:
                    _log.info("timer %s is held: a sign-in of its run needs him", kind.name)
                continue
            try:
                self._start(kind.chain, due_time)
                self._last_runs.keep_last_run(kind.name, due_time)
            except Exception:  # noqa: BLE001 - one timer's failure must not stop the others
                _log.exception("the run of timer %s failed", kind.name)
        self._held = held

    def run(self, stop: threading.Event) -> None:
        """Calls `run_due` every `LOOK_EVERY_SECONDS` until `stop` is set; for the core's thread."""
        while not stop.is_set():
            try:
                self.run_due()
            except Exception:  # noqa: BLE001 - the thread must outlive one failed look
                # The thread lives on: a store that fails once would otherwise end every timer.
                _log.exception("the timers could not look")
            stop.wait(LOOK_EVERY_SECONDS)

    def _take_up_renewed(self, marked: frozenset[SignIn]) -> None:
        """Starts the take-up chain, given the sign-in, for each that needed him at the last look and
        no longer does. One whose start raises counts as still marked, so the next look tries it
        again, as a timer's failed run is."""
        failed: set[SignIn] = set()
        for sign_in in SignIn:
            if sign_in in self._marked and sign_in not in marked:
                try:
                    self._start(_TAKE_UP_CHAIN, sign_in)
                except Exception:  # noqa: BLE001 - the timers due at this look must still start
                    _log.exception("the take-up after a renewed sign-in failed")
                    failed.add(sign_in)
        self._marked = marked | failed

    def _due(self) -> list[tuple[Kind, datetime]]:
        """Each kind due now with the time it fell due, in his zone."""
        now = self._clock().astimezone(UTC)
        due: list[tuple[Kind, datetime]] = []
        for kind in self._kinds:
            if not isinstance(kind.starts, Schedule):
                continue
            last = self._last_runs.last_run(kind.name)
            made = self._made if last is not None else self._first_made(kind.name)
            fell_due = self._fell_due(kind.starts, last, made, now)
            if fell_due is not None:
                due.append((kind, fell_due.astimezone(self._zone)))
        return due

    def _first_made(self, kind: str) -> datetime:
        """The kept time a core first had the kind's timer, kept now where none is."""
        made = self._last_runs.first_made(kind)
        if made is None:
            self._last_runs.keep_first_made(kind, self._made)
            return self._made
        return made.astimezone(UTC)

    def _fell_due(
        self, schedule: Schedule, last: datetime | None, made: datetime, now: datetime
    ) -> datetime | None:
        """The latest time the schedule fell due and was not run, or None. One time only, however
        many were missed. `made` is when the timer was first had, for one that has never run."""
        if last is None:
            if schedule.at_setup:
                return self._made
            if schedule.at is not None:
                # A fresh product does not run yesterday's report. Counted from the first core that
                # had the timer, not this one, so that a time the laptop is always off at still runs
                # at the next start. `every` counts from a last run, so beside `at` it waits for the
                # first one.
                latest = self._latest(schedule.at, schedule.weekday, now)
                return latest if latest > made else None
            # `every` alone is due at once: counted from the core's start instead, it would never
            # run on a laptop restarted more often than the interval.
            return self._made if schedule.every is not None else None
        last = last.astimezone(UTC)
        # Where a schedule has both `every` and `at`, either makes it due.
        fell: list[datetime] = []
        if schedule.every is not None and (passed := (now - last) // schedule.every) >= 1:
            # The latest whole interval since the last run, so the timer keeps its time of day.
            fell.append(last + passed * schedule.every)
        if schedule.at is not None:
            latest = self._latest(schedule.at, schedule.weekday, now)
            if latest > last:
                fell.append(latest)
        return max(fell, default=None)

    def _latest(self, at: time, weekday: int | None, now: datetime) -> datetime:
        """The latest `at` in his zone, on `weekday` where given, at or before `now`, in UTC. A time
        the clocks skip or repeat counts once, by the offset in force before the change."""
        today = now.astimezone(self._zone).date()
        for back in range(8):
            day = today - timedelta(days=back)
            if weekday is None or day.weekday() == weekday:
                moment = datetime.combine(day, at, self._zone).astimezone(UTC)
                if moment <= now:
                    return moment
        raise ValueError(f"no weekday is numbered {weekday}")


class RecordsLastRuns:
    """`LastRuns` in the records store's `reader_marks`, the time kept as ISO 8601 text."""

    def __init__(self, records: Records) -> None:
        self._records = records

    def last_run(self, kind: str) -> datetime | None:
        mark = self._records.reader_mark(f"timer:{kind}")
        return None if mark is None else datetime.fromisoformat(mark)

    def keep_last_run(self, kind: str, at: datetime) -> None:
        self._records.keep_reader_mark(f"timer:{kind}", at.isoformat(), at)

    def first_made(self, kind: str) -> datetime | None:
        mark = self._records.reader_mark(f"timer-made:{kind}")
        return None if mark is None else datetime.fromisoformat(mark)

    def keep_first_made(self, kind: str, at: datetime) -> None:
        self._records.keep_reader_mark(f"timer-made:{kind}", at.isoformat(), at)
