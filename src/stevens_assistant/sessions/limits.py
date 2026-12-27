"""The limits on Claude use: whether unasked Claude work may start (Stevens project, limits design,
`docs/areas/assistant/areas/unasked-work/design/budget.md`, "Interface"; E6.3).

The limits have no module of their own (limits design, "Pieces"); they live in `sessions`, which every
caller ranks above, so the alert and the take-up chain's start are passed in as callables.

A stop is in force while the last `rate_limit_event` status the core saw from a `stream-json` run is
`allowed_warning` (CH-130) or `rejected` (R-202), or after an error of category `account_on_hold`
(R-202), on an assistant message or a `system/api_retry` line. While a stop is in force, one start at a
time is let through as the try (`Go(is_try=True)`); every other start is refused until that run has
ended. Under a reached limit or a hold the next try may start as soon as the last one ends; under the
warning it waits `WARNING_TRY_EVERY` from the stop's start or the end of the last try that ran.

The try's run ends the stop where its last status is `allowed` and it shows no `account_on_hold`.
Where its last status is `allowed_warning` and it shows no hold, a reached limit or a hold gives way to
the warning, from the try's end. A run that shows no status leaves the status as it was; where it is
a try that printed any line, the try counts as having run, so that under the warning the wait
restarts. Another run's line, another job's, a leftover program's or another judgement's, does not
count it as run.

A line that would worsen the stop in force, by showing a worse one, always applies, whatever its
read time; it does not undo a try's `allowed` read after it. Any other line read before the last
change of state (a stop begun, turned into the warning, or ended) is stale and changes nothing: it
lifts, eases and clears nothing, and begins no stop where none is in force.
A line counts toward a try only where it was read at or after the try's start. Both go by each
line's read time, not its run's start, so that every line read live counts, from whatever run.
A try's last status is the one read latest, whatever order its lines were fed in, and where two were
read at one time, the one that stops more. So a line that would lift a stop counts only where it was
read after every status that stops more.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Final, Protocol, cast


class Stop(StrEnum):
    """Why unasked Claude work is stopped."""

    WARNING = "warning"
    """The last `rate_limit_event` status was `allowed_warning` (CH-130; `usage.U4`)."""
    USAGE_LIMIT = "usage limit"
    """The last status was `rejected` (R-202; `usage.U4`)."""
    ON_HOLD = "on hold"
    """An error of category `account_on_hold` (R-202; `usage.U5`)."""


@dataclass(frozen=True)
class StopNow:
    """The stop in force."""

    stop: Stop
    since: datetime
    """When this stop began. `since.isoformat()` is the stop's ID, the once key `stop_alert` takes,
    so that every caller that alerts for one stop sends one alert (R-202). No two stops of one
    `ClaudeLimits` share a `since`, even where the clock has not moved between them."""


@dataclass(frozen=True)
class Go:
    """A start the limits allow."""

    is_try: bool
    """True where this start is the try that may end the stop in force (R-202; E6.3 check 7)."""


class ClaudeStopped(Exception):
    """Raised by a caller asked to start unasked Claude work while the limits refuse it."""

    def __init__(self, stopped: StopNow) -> None:
        super().__init__(f"unasked Claude work is stopped: {stopped.stop}")
        self.stopped = stopped


def shown(line: bytes) -> tuple[object, bool]:
    """What one `stream-json` line shows of the plan: the status of a `rate_limit_event`, or None,
    and whether it is an `account_on_hold` error. Read as `running.py`'s `_entry` reads a line."""
    try:
        read: object = json.loads(line)
    except (ValueError, RecursionError):
        return None, False
    if not isinstance(read, dict):
        return None, False
    entry = cast(dict[str, Any], read)
    status: object = None
    if entry.get("type") == "rate_limit_event":
        info = entry.get("rate_limit_info")
        if isinstance(info, dict):
            status = cast(dict[str, Any], info).get("status")
    # The error categories appear on the assistant message and on the `system/api_retry` line
    # (t1 findings, section 6); the design names no line, so a hold on either stops starts.
    held = entry.get("error") == "account_on_hold" and (
        entry.get("type") == "assistant"
        or (entry.get("type") == "system" and entry.get("subtype") == "api_retry")
    )
    return status, held


class Limits(Protocol):
    """Asked once for each start of unasked Claude work. Safe to use from several threads.

    The one who asks passes the `Go` on to the step it starts (`Judgement.ask(..., go=)`,
    `Sessions.start(job, go=)`), which asks only where it was given none, and calls `ended(go)` once
    that run has ended."""

    def may_start(self, *, can_try: bool = True) -> Go | StopNow:
        """A `Go`, or the stop in force. While a stop is in force, the `Go` given is the try, where no
        other try runs and, under the warning, its wait is over (`WARNING_TRY_EVERY`). `can_try=False`
        for a start that is never to be the try, so it is refused while a stop is in force: one that
        runs nothing, which could not show the status that ends the stop. A judgement is a run that
        may be the try."""
        ...

    def saw(self, line: bytes, *, read_at: datetime | None, run_go: Go | None = None) -> None:
        """One line a `stream-json` run printed, any background run's, his own jobs' too (limits
        design, "Data": the last status the core saw). `read_at` is None for a line just read from
        the run, which the limits then time inside their own lock, so that such read times and the
        changes of state are ordered alike; a run whose lines are handed on later gives each one's,
        by the clock the limits read. `run_go` is the `Go` the printing run holds, a job's or a
        judgement's, or one that is no try's where the run holds none; None where it is not known,
        and such a line may be the try's.

        A line that would worsen the stop in force always applies. Worse is by the order of the
        warning, the reached limit and the hold (`_worse`). It does not undo a try's `allowed` read
        after it, so that the try's end still clears the stop it put in force. Any other line read
        before the last change of state (a stop begun, lifted or cleared) is stale and changes
        nothing, so that with no stop in force it begins none; one read at that very time is not
        (meta's rulings on its reviews of 176b866, 6312592 and f15ab5c). Every line read live so
        counts, from whatever run."""
        ...

    def ended(self, go: Go) -> None:
        """The run that `go` allowed has ended; where it was the try, the next start may try. Ending
        the same `go` again does nothing."""
        ...

    def current(self) -> StopNow | None:
        """The stop in force, if any."""
        ...


class AlwaysAllow:
    """The stand-in of E6.2b check 8: allows every start, never as a try, and sees nothing. Named in
    the tests that use it; `ClaudeLimits` takes its place in the core at E6.3's wave 3."""

    def may_start(self, *, can_try: bool = True) -> Go | StopNow:
        return Go(is_try=False)

    def saw(self, line: bytes, *, read_at: datetime | None, run_go: Go | None = None) -> None:
        return None

    def ended(self, go: Go) -> None:
        return None

    def current(self) -> StopNow | None:
        return None


ALWAYS_ALLOW: Final = AlwaysAllow()


WARNING_TRY_EVERY: Final = timedelta(minutes=30)
"""Under Anthropic's warning, how long a try waits from the stop's start or the end of the last try
that ran. A run under the warning is a whole session that spends the budget the stop exists to save,
so tries are not made back to back. Under a reached limit or a hold a try that is refused costs
nothing, and R-202 makes each start the try; one whose last status is the warning puts the warning
and its wait in force (lane-f's decision, 2026-12-22, on lane-j's finding through meta; meta's
review of 2ca0843, B1)."""


def _rank(stop: Stop | None) -> int:
    """How much a status stops: `allowed`, which is None, the least."""
    return (None, Stop.WARNING, Stop.USAGE_LIMIT, Stop.ON_HOLD).index(stop)


def _worse(stop: Stop, than: Stop) -> bool:
    return _rank(stop) > _rank(than)


class ClaudeLimits:
    """The limits, kept from the lines of each run the core saw.

    `on_stop` is called when a stop begins of a kind it was not called for since the last `on_clear`
    (the core passes the alert, R-202; none for `Stop.WARNING`, since CH-130 sets none). So he is
    alerted once for each kind of stop until an `allowed` ends it, and a stop of a kind he has not
    been told of since the last `allowed` alerts: a limit met again after a try showed the warning
    begins a new stop, with its own `since`, and calls nothing, while the first limit after a hold
    calls it (meta's rulings on its reviews of 2ca0843..48210d6 and b49dc6f). `on_clear` is called
    once when a try ends a stop (the core starts the take-up chain, E6.3 check 7). Both are called
    outside the limits' lock."""

    def __init__(
        self,
        *,
        on_stop: Callable[[StopNow], None],
        on_clear: Callable[[StopNow], None],
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._on_stop = on_stop
        self._on_clear = on_clear
        self._clock = clock
        self._lock = threading.Lock()
        self._stopped: StopNow | None = None
        self._try: Go | None = None
        """The `Go` of the try that runs, told apart from every other `Go` by identity."""
        self._try_began: datetime | None = None
        """When that try was handed out. A line read before this counts toward no try."""
        self._try_read: dict[Stop | None, datetime] = {}
        """The latest read time of each status seen since the try began, `allowed` as None and an
        `account_on_hold` as `Stop.ON_HOLD`. A line fed later never lowers or removes one, so the
        order lines are fed in does not tell which status is the last."""
        self._try_ran = False
        """Whether any line that may be the try's run's, read since the try began, was seen, stale
        ones aside. A try during which none was never ran (a `Go` handed back unused, a launch that
        failed) and spent nothing, so it restarts no wait."""
        self._told: set[Stop] = set()
        """The kinds of stop `on_stop` was called for since the last `on_clear`."""
        self._changed: datetime | None = None
        """When the state last changed: the read time of the line that began or worsened the stop, or
        the clock's time for a change no line made (a try's end). It never moves back, so a line
        read before it that worsens the stop keeps the later time. A line read before this that
        would not worsen the stop in force is stale; one read at this very time is not."""
        self._last_since: datetime | None = None
        """The `since` of the last stop, kept across stops so that the next one's is later."""
        self._try_ended: datetime | None = None
        """When the last try that ran under the stop in force ended, from which the warning's next try
        waits."""

    def may_start(self, *, can_try: bool = True) -> Go | StopNow:
        with self._lock:
            if self._stopped is None:
                return Go(is_try=False)
            if not can_try or self._try is not None:
                return self._stopped
            if self._stopped.stop is Stop.WARNING:
                waited_from = self._try_ended or self._stopped.since
                if self._clock() < waited_from + WARNING_TRY_EVERY:
                    return self._stopped
            self._try = Go(is_try=True)
            self._try_began = self._clock()
            self._try_read = {}
            self._try_ran = False
            return self._try

    def saw(self, line: bytes, *, read_at: datetime | None, run_go: Go | None = None) -> None:
        """`Limits.saw`. A line of a run that is not the try, a job's or a judgement's, does not
        count the try as having run (meta's ruling on its review of 2aa03e50)."""
        status, held = shown(line)
        if held:
            stop = Stop.ON_HOLD
        elif status == "rejected":
            stop = Stop.USAGE_LIMIT
        elif status == "allowed_warning":
            stop = Stop.WARNING
        else:
            stop = None

        with self._lock:
            if read_at is None:
                read_at = self._clock()
            # A stop gives way only to a worse one.
            worse = stop is not None and (
                self._stopped is None or _worse(stop, self._stopped.stop)
            )
            # A line read before the last change of state may say what was so before it, so it is
            # heeded only where it would worsen the stop in force.
            stale = self._changed is not None and read_at < self._changed
            if stale and not (worse and self._stopped is not None):
                return
            if self._try_began is not None and self._try is not None and read_at >= self._try_began:
                # A leftover program's line, another job's or another judgement's is not the try's
                # run's, so it does not restart the warning's wait. One of the try's run that shows
                # nothing does.
                if run_go is None or run_go is self._try:
                    self._try_ran = True
                # A worse line's too, so that no status read at or before it lifts its stop.
                if stop is not None or status == "allowed":
                    self._try_read[stop] = max(read_at, self._try_read.get(stop, read_at))
            if stop is None or not worse:
                return
            began = self._begin(stop, at=read_at)
            if stop in self._told:
                return
            self._told.add(stop)
        self._on_stop(began)

    def _begin(self, stop: Stop, *, at: datetime) -> StopNow:
        """Called with the lock held: puts `stop` in force, changed `at` that time, under a `since`
        later than the last stop's. `since` is the once key of the stop's alert, so it is moved on
        where the clock has not moved; `_changed` is `at` itself, so that a line read in that same
        tick is not stale, unless an earlier change was later: a line read before the last change
        may still worsen the stop, and must not make what was read before that change fresh."""
        self._changed = at if self._changed is None else max(self._changed, at)
        since = self._clock()
        if self._last_since is not None:
            since = max(since, self._last_since + timedelta(microseconds=1))
        self._last_since = since
        began = self._stopped = StopNow(stop, since)
        self._try_ended = None
        return began

    def ended(self, go: Go) -> None:
        # The try is judged here and not at its `allowed` line, because the same run may still show
        # `account_on_hold`, which must neither start the work again nor alert him a second time.
        with self._lock:
            if go is not self._try:
                return
            self._try = None
            if not self._try_ran:
                return
            read = self._try_read
            held = Stop.ON_HOLD in read
            # The status read latest, a tie going to the one that stops more; empty where none was.
            last = sorted(read, key=lambda stop: (read[stop], _rank(stop)))[-1:]
            lifted = self._stopped is not None and self._stopped.stop is not Stop.WARNING
            if last == [Stop.WARNING] and not held and lifted:
                # A reached limit or a hold the try found lifted to the warning: from now the
                # warning's wait holds back the next try, counted from this try's end (`since`).
                # `on_stop` is not called: the warning alerts nothing (CH-130).
                self._begin(Stop.WARNING, at=self._clock())
                return
            self._try_ended = self._clock()
            if last != [None] or held:  # Its last status is not `allowed`, or it showed none.
                return
            over, self._stopped = self._stopped, None
            self._changed = self._try_ended
            self._told.clear()
        if over is not None:
            self._on_clear(over)

    def current(self) -> StopNow | None:
        with self._lock:
            return self._stopped
