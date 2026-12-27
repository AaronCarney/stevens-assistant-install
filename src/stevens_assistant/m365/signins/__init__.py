"""The state of the three sign-ins on his account (Stevens project,
`docs/areas/assistant/design/sign-ins.md`): which need him, the one message that tells him, and the
pace of silent renewal (assistant R-245, R-246; unasked-work R-247). In memory only: at each start
the core tries each sign-in once (`look`), and a sign-in that needs him is found again then.
"""

from __future__ import annotations

import secrets
import threading
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from stevens_assistant.m365.errors import M365Error, SignIn, SignInNeedsHim

# The least time between two silent renewals of a sign-in that needs him (assistant R-246).
RENEWAL_INTERVAL = timedelta(minutes=15)

EVENTS_KEPT = 16
"""The most recent sign-ins and failed renewals kept for a waiter (`changes`): far more than the
three sign-ins bring between two of a waiter's asks."""

SIGNED_IN = "signed in"
FAILED = "failed"


@dataclass(frozen=True)
class SignInEvent:
    """He signed in again (`SIGNED_IN`, no reason), or a renewal he started failed (`FAILED`, with
    the words he was shown); `counter` is the change's number."""

    sign_in: SignIn
    outcome: str
    reason: str
    counter: int


@dataclass(frozen=True)
class Changes:
    """What `changes` answers: the number of the last change, the sign-ins that need him in the
    order of `SignIn`, the events after the count asked about, and whether `release` has been
    called, after which each ask answers at once."""

    counter: int
    needs_him: tuple[SignIn, ...]
    events: tuple[SignInEvent, ...]
    released: bool = False
    start: str = ""
    """The token of this start of the sign-ins (`SignIns.start`)."""
    not_known: tuple[tuple[SignIn, str], ...] = ()
    """The sign-ins whose last try could not tell whether they work, in the order of `SignIn`,
    each with the try's reason (review fault 1, lane-d E9.3)."""


_NAMES = {
    SignIn.MGRAPHCTL: "your mail and calendar sign-in",
    SignIn.SOFTERIA: "your contacts sign-in",
    SignIn.BROKER: "your Exchange mailbox sign-in",
}


def _now() -> datetime:
    return datetime.now(UTC)


class SignIns:
    """Made once, at the core's start.

    `renewals` holds, for each sign-in, one cheap read or silent token request that reaches Microsoft
    through that sign-in, on the calling thread; it raises where that fails. `tell_him` sends him a
    message that unasked work brought.
    """

    def __init__(
        self,
        renewals: Mapping[SignIn, Callable[[], None]],
        tell_him: Callable[[str], None],
        clock: Callable[[], datetime] = _now,
        interval: timedelta = RENEWAL_INTERVAL,
    ) -> None:
        self._renewals = renewals
        self._tell_him = tell_him
        self._clock = clock
        self._interval = interval
        self._last_tried: dict[SignIn, datetime] = {}
        """Holds the sign-ins that need him, and no other."""
        self._untold: set[SignIn] = set()
        """Those of them that no message has named yet."""
        self._not_known: dict[SignIn, str] = {}
        """The sign-ins not marked whose last try in `look` or `_try_the_others` could not tell
        whether they work, with its reason; a mark, his sign-in or a try that tells ends it."""
        self._state = threading.Lock()
        self._changed = threading.Condition(self._state)
        """Told at each change: a new mark, his sign-in of a marked sign-in, a failed renewal."""
        self._counter = 0
        self._events: deque[SignInEvent] = deque(maxlen=EVENTS_KEPT)
        self._released = False
        self.start = secrets.token_hex(8)
        """Made at each start of the core, so that a waiter that asks after a count of an earlier
        start, which may equal this start's count, is answered at once (`changes`)."""
        self._finding = threading.Lock()
        self._this_thread = _Renewing()

    def needs_him(self, sign_in: SignIn) -> bool:
        """What unasked work asks before a run (unasked-work R-247)."""
        with self._state:
            return sign_in in self._last_tried

    def check(self, sign_in: SignIn) -> None:
        """Called by a route before each call. Raises `SignInNeedsHim` through a sign-in that needs
        him, unless the call is this module's own renewal of it."""
        if self._this_thread.sign_in is not sign_in and self.needs_him(sign_in):
            raise SignInNeedsHim(sign_in, self._message(sign_in))

    def mark(self, sign_in: SignIn) -> None:
        """Called by a route that finds a sign-in needs him, before it lets its next call start, so
        that no call goes through that sign-in after this one (R-246). It calls nothing, so the
        route may hold its own locks; the route then releases them and calls `found`."""
        if self._this_thread.sign_in is sign_in:
            self._this_thread.needs_him = True
            return
        with self._state:
            if sign_in not in self._last_tried:
                self._last_tried[sign_in] = self._clock()
                self._untold.add(sign_in)
                self._not_known.pop(sign_in, None)
                self._change()

    def found(self, sign_in: SignIn, *, unasked: bool) -> SignInNeedsHim:
        """Called after `mark`, while the route holds no lock of its own, because this tries the
        other sign-ins through their routes. Returns the error for the route to raise; its message
        is what tells the request that found it. Where `unasked` work found it, he is told through
        `tell_him`, once."""
        self.mark(sign_in)
        if self._this_thread.sign_in is sign_in:
            return SignInNeedsHim(sign_in, self._message(sign_in))
        with self._finding:
            with self._state:
                new = sign_in in self._untold
            if new:
                self._try_the_others()
                with self._state:
                    self._untold.clear()  # Before the message, which names every one cleared.
            error = SignInNeedsHim(sign_in, self._message(sign_in))
            if new and unasked:
                self._tell_him(str(error))
        return error

    def look(self) -> None:
        """Called by the core once, at its start: tries each sign-in not marked once, as `found`
        tries the others, because the marks are not kept across a restart, and before his first
        sign-in after an install each sign-in needs him while no work has used one yet. So each that
        needs him is marked before any work uses it, and the dashboard lists it at once. One whose
        try fails another way, such as with no network, is not marked, and is found at its first
        use; it is kept as not known, with the try's reason (`changes`). Where it marks any, he is
        told once, in one message naming every marked sign-in, as where unasked work found it."""
        with self._finding:
            self._try_the_others()
            with self._state:
                new = bool(self._untold)
                self._untold.clear()
                names = [_NAMES[s] for s in SignIn if s in self._last_tried]
            if new:
                self._tell_him(_worded(names))

    def renewed(self, sign_in: SignIn) -> None:
        """Called once he has signed in again."""
        with self._state:
            self._untold.discard(sign_in)
            was_marked = self._last_tried.pop(sign_in, None) is not None
            was_not_known = self._not_known.pop(sign_in, None) is not None
            if was_marked or was_not_known:
                self._change(SignInEvent(sign_in, SIGNED_IN, "", self._counter + 1))

    def failed(self, sign_in: SignIn, reason: str) -> None:
        """Called where a renewal he started from the dashboard failed, with the words he was shown;
        the mark is left as it is."""
        with self._state:
            self._change(SignInEvent(sign_in, FAILED, reason, self._counter + 1))

    def changes(
        self, after: int | None = None, ceiling: float = 0.0, *, start: str | None = None
    ) -> Changes:
        """With no `after`, the state at once, with no events. With it, blocks until the change
        counter differs from `after` (one ahead of the counter, as from a core started since, ends
        it at once too), `release` is called, or `ceiling` seconds pass, which answers unchanged;
        the events are those kept with a number past `after`. A `start` that is not this start's
        token (`start`), as from a waiter that last asked an earlier core, answers at once, with no
        events, since its count is of another start; with no `start` the count is taken as this
        start's."""
        with self._changed:
            other_start = start is not None and start != self.start
            if after is not None and not other_start:
                self._changed.wait_for(
                    lambda: self._released or self._counter != after, timeout=ceiling
                )
            events = (
                ()
                if after is None or other_start
                else tuple(event for event in self._events if event.counter > after)
            )
            needing = tuple(s for s in SignIn if s in self._last_tried)
            not_known = tuple((s, self._not_known[s]) for s in SignIn if s in self._not_known)
            return Changes(self._counter, needing, events, self._released, self.start, not_known)

    def release(self) -> None:
        """Called at the core's stop: ends each wait in `changes`, and each one asked later answers
        at once, so that no waiter holds up the stop."""
        with self._changed:
            self._released = True
            self._changed.notify_all()

    def _change(self, event: SignInEvent | None = None) -> None:
        """Counts one change and tells each waiter. The state lock must be held."""
        self._counter += 1
        if event is not None:
            self._events.append(event)
        self._changed.notify_all()

    def renew_due(self) -> None:
        """Called by the core once a minute: tries a silent renewal of each sign-in that needs him,
        where the last try is an interval old."""
        now = self._clock()
        with self._state:
            due = [s for s, tried in self._last_tried.items() if now - tried >= self._interval]
            for sign_in in due:
                self._last_tried[sign_in] = now
        for sign_in in due:
            if self._renew(sign_in) is True:
                self.renewed(sign_in)

    def _try_the_others(self) -> None:
        """What ends one sign-in, such as a changed password, often ends all three, and he is told
        of all of them in one message (R-245).
        A try that cannot tell is kept as not known, with its reason, and one that tells ends it."""
        for sign_in in self._renewals:
            if self.needs_him(sign_in):
                continue
            works = self._renew(sign_in)
            if works is False:
                self.mark(sign_in)
                continue
            with self._state:
                if works is None and sign_in not in self._last_tried:
                    reason = self._this_thread.reason
                    if self._not_known.get(sign_in) != reason:
                        self._not_known[sign_in] = reason
                        self._change()
                elif works and self._not_known.pop(sign_in, None) is not None:
                    self._change()

    def _renew(self, sign_in: SignIn) -> bool | None:
        """True where the sign-in works, False where it needs him, None where the try cannot tell,
        its reason then left in this thread's `reason`, on one line."""
        thread = self._this_thread
        thread.sign_in, thread.needs_him = sign_in, False
        try:
            self._renewals[sign_in]()
        except SignInNeedsHim:
            return False
        except M365Error as failure:
            if thread.needs_him:
                return False
            thread.reason = " ".join(str(failure).split()) or type(failure).__name__
            return None
        finally:
            thread.sign_in = None
        return not thread.needs_him

    def message(self, sign_in: SignIn) -> str:
        """R-245's message for this one sign-in alone, as the dashboard shows it on its line."""
        return _worded([_NAMES[sign_in]])

    def _message(self, found: SignIn) -> str:
        with self._state:
            names = [_NAMES[s] for s in SignIn if s is found or s in self._last_tried]
        return _worded(names)


class _Renewing(threading.local):
    """The sign-in this thread is renewing, and whether its route found that it needs him."""

    sign_in: SignIn | None = None
    needs_him: bool = False
    reason: str = ""
    """Why its last try could not tell (`SignIns._renew`)."""


def _worded(names: list[str]) -> str:
    return (
        f"Microsoft needs you to sign in again. Open the dashboard and renew "
        f"{_listed(names)}. Work that needs {'it' if len(names) == 1 else 'them'} waits until "
        f"you do."
    )


def _listed(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
