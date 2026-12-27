"""`python -m stevens_assistant.launcher.sign_ins <core folder> needs|wait <name>`: what the
one-command installer runs, with the product's Python, to learn which of his sign-ins need him and
to wait until each is done (lane-d, E9.3). The installer may not import the product, so it takes
this program's exit as its trigger; this program in turn moves on the core's own trigger, the
launcher endpoint's `sign_ins` request, which answers the moment the sign-ins change.

    needs [--ceiling-minutes N]        prints `needs:` and the names that need him, then
                                       `not known: <name>: <reason>` for each sign-in whose try
                                       could not tell; exit 0. `timed out: needs: ...`, exit 4,
                                       where the core's look has not ended by its ceiling
                                       (default 5 minutes)
    wait <name> [--ceiling-minutes N]  `signed in: <name>`, exit 0; `failed: <name>: <reason>`,
                                       exit 3; `timed out: <name>: no sign-in in <N> minutes`,
                                       exit 4; `not known: <name>: <reason>`, exit 5

Where the core answers that it has not ended its look at the sign-ins, either form asks again at
once while its own ceiling has time left: the core holds each ask until the look ends or the ask's
bound comes, so this adds no pause (review fault 2). Where the core does not answer, answers what it
should not, or answers that it is stopping, it prints `sign-ins: <what is wrong>` on standard
error, exit 2; a usage error exits 1 with a usage line on standard error.
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import cast

from stevens_assistant.sessions.pipe import LineTooLong, connect, pipe_name

NAMES = ("mgraphctl", "softeria", "broker")
"""The sign-ins, in the order `needs` prints them: mail and calendar, contacts, Exchange mailbox."""

CEILING_MINUTES = 20
"""How long `wait` waits for his sign-in where no `--ceiling-minutes` is given."""

NEEDS_CEILING_MINUTES = 5
"""How long `needs` waits for the core's first look at the sign-ins where no `--ceiling-minutes` is
given: the look runs three tries that reach his account."""

LOOKING = "has not ended its look at the sign-ins"
"""The core's `not_ready` where its look has not ended by the ask's bound: asked again at once."""

USAGE = (
    "usage: python -m stevens_assistant.launcher.sign_ins <core folder> "
    "needs [--ceiling-minutes N] | wait <mgraphctl|softeria|broker> [--ceiling-minutes N]"
)

_LONGEST_ANSWER = 256 * 1024
"""In bytes. An answer holds at most the sign-ins' kept events, each with a reason of a few
sentences, far less than this."""

_OUTCOMES = ("signed in", "failed")

type Fields = dict[str, object]


class _NotTheCores(Exception):
    """The core did not answer, or answered what it should not; the message says which."""


class _NotReady(_NotTheCores):
    """The core answered that it is stopping."""


class _Looking(_NotTheCores):
    """The core answered that its look at the sign-ins at its start had not ended by the ask's
    bound."""


class _TimedOut(Exception):
    """The wait's ceiling has come."""


class _Answer:
    """A `sign_ins` answer: the counter, the names that need him in `NAMES`'s order, the events,
    the token of the core's start, and the sign-ins not known in `NAMES`'s order, each with its
    reason on one line."""

    def __init__(
        self,
        counter: int,
        needs: list[str],
        events: list[dict[str, str]],
        start: str,
        not_known: dict[str, str],
    ) -> None:
        self.counter, self.needs, self.events, self.start = counter, needs, events, start
        self.not_known = not_known


def main(arguments: list[str], clock: Callable[[], float] = time.monotonic) -> int:
    parsed = _parsed(arguments)
    if parsed is None:
        print(USAGE, file=sys.stderr)
        return 1
    folder, name, ceiling_minutes = parsed
    ask = _asker(folder)
    try:
        if name is None:
            return _needs(ask, ceiling_minutes, clock)
        return _wait(ask, name, ceiling_minutes, clock)
    except _NotTheCores as wrong:
        print(f"sign-ins: {wrong}", file=sys.stderr)
        return 2


def _parsed(arguments: list[str]) -> tuple[Path, str | None, int] | None:
    """The core's folder, the name waited for (None for `needs`) and the ceiling in minutes, or None
    where the arguments are not this program's."""
    if len(arguments) < 2:
        return None
    if arguments[1] == "needs":
        name, rest, ceiling = None, arguments[2:], NEEDS_CEILING_MINUTES
    elif arguments[1] == "wait" and len(arguments) >= 3 and arguments[2] in NAMES:
        name, rest, ceiling = arguments[2], arguments[3:], CEILING_MINUTES
    else:
        return None
    if rest:
        if len(rest) != 2 or rest[0] != "--ceiling-minutes" or not rest[1].isdecimal():
            return None
        ceiling = int(rest[1])
        if ceiling < 1:
            return None
    return Path(arguments[0]), name, ceiling


def _asking(
    ask: Callable[[Fields], object], end: float, clock: Callable[[], float]
) -> Callable[[Fields], _Answer]:
    """Asks with the seconds left before `end` (`within`), which the core waits no longer than
    (review F5), and asks again at once where the core's look at the sign-ins had not ended by
    then (review fault 2): the core held that ask for the whole of its bound, so the loop adds no
    pause. Raises `_TimedOut` at `end`."""

    def asked(request: Fields) -> _Answer:
        while (left := end - clock()) > 0:  # The core refuses a `within` that is not above 0.
            try:
                return _answer(ask(request | {"within": left}))
            except _Looking:
                continue
        raise _TimedOut

    return asked


def _needs(ask: Callable[[Fields], object], ceiling_minutes: int, clock: Callable[[], float]) -> int:
    """Prints the sign-ins that need him, then one line for each not known (review fault 1)."""
    try:
        told = _asking(ask, clock() + ceiling_minutes * 60, clock)({"request": "sign_ins"})
    except _TimedOut:
        print(f"timed out: needs: the assistant {LOOKING} in {ceiling_minutes} minutes")
        return 4
    print(" ".join(["needs:", *told.needs]))
    for name, reason in told.not_known.items():
        print(f"not known: {name}: {reason}")
    return 0


def _wait(
    ask: Callable[[Fields], object], name: str, ceiling_minutes: int, clock: Callable[[], float]
) -> int:
    """Asks for the sign-ins, then for each change after the count it was given, until the named
    sign-in no longer needs him or a renewal of it fails. Where it does not need him and is not
    known, as where its try could not tell, it says so with the reason (review fault 1). Each ask
    after a count is answered by the
    core the moment the sign-ins change, or unchanged at the core's own ceiling, when it asks again
    at once: there is no pause of its own. Each ask carries the seconds left before this ceiling
    (`within`), which the core waits no longer than, so that the time-out comes at this ceiling
    (review F5), and each after a count carries the token of the core's start that gave the count
    (`start`), so that a core started since answers at once (review F3)."""
    end = clock() + ceiling_minutes * 60

    def timed_out() -> int:
        print(f"timed out: {name}: no sign-in in {ceiling_minutes} minutes")
        return 4

    asked = _asking(ask, end, clock)
    try:
        told = asked({"request": "sign_ins"})
        while name in told.needs:
            if clock() >= end:
                return timed_out()
            told = asked({"request": "sign_ins", "after": told.counter, "start": told.start})
            if name in told.needs:
                reasons = [
                    each["reason"]
                    for each in told.events
                    if each["sign_in"] == name and each["outcome"] == "failed"
                ]
                if reasons:
                    print(f"failed: {name}: {reasons[-1]}")
                    return 3
    except _TimedOut:
        return timed_out()
    if name in told.not_known:
        print(f"not known: {name}: {told.not_known[name]}")
        return 5
    print(f"signed in: {name}")
    return 0


def _asker(folder: Path) -> Callable[[Fields], object]:
    """Asks at the launcher's endpoint of the core whose folder is `folder`, one connection a
    request, as the endpoint takes. Raises `_NotTheCores`."""
    name = pipe_name(folder, "launcher")

    def ask(request: Fields) -> object:
        try:
            connection = connect(name)
            try:
                connection.write(json.dumps(request).encode() + b"\n")
                line = connection.read_line(_LONGEST_ANSWER)
            finally:
                connection.close()
        except OSError:
            raise _NotTheCores("the assistant is not running, or it did not answer") from None
        except LineTooLong:
            raise _NotTheCores("the assistant's answer was longer than it can be") from None
        if not line:
            raise _NotTheCores("the assistant gave no answer")
        try:
            return json.loads(line)
        except ValueError:
            raise _NotTheCores("the assistant's answer is not JSON") from None

    return ask


def _answer(given: object) -> _Answer:
    """Raises `_NotTheCores` where the answer is not the core's, `_Looking` where the core says its
    look at the sign-ins has not ended, and `_NotReady` where it says it is stopping."""
    fields = _fields(given, "the assistant's answer is not what it should be")
    not_ready = fields.get("not_ready")
    if not_ready is not None:
        if not isinstance(not_ready, str):
            raise _NotTheCores("the assistant's answer is not what it should be")
        if not_ready == LOOKING:
            raise _Looking(f"the assistant {not_ready}")
        raise _NotReady(f"the assistant {not_ready}")  # At its stop: as the core not answering.
    counter, needs, events = fields.get("counter"), fields.get("needs_him"), fields.get("events")
    start, not_known = fields.get("start"), fields.get("not_known")
    if (
        type(counter) is not int
        or not isinstance(needs, list)
        or not isinstance(events, list)
        or not isinstance(start, str)
        or not isinstance(not_known, list)
    ):
        raise _NotTheCores("the assistant's answer is not what it should be")
    names = cast(list[object], needs)
    if any(each not in NAMES for each in names):
        raise _NotTheCores("the assistant named a sign-in it does not have")
    return _Answer(
        counter,
        [each for each in NAMES if each in names],
        [_event(each) for each in cast(list[object], events)],
        start,
        _not_known(cast(list[object], not_known)),
    )


def _not_known(given: list[object]) -> dict[str, str]:
    """The sign-ins not known, in `NAMES`'s order, each with its reason on one line."""
    wrong = "the assistant's answer holds a sign-in not known that is not what it should be"
    reasons: dict[str, str] = {}
    for each in given:
        fields = _fields(each, wrong)
        sign_in, reason = fields.get("sign_in"), fields.get("reason")
        if sign_in not in NAMES or not isinstance(reason, str):
            raise _NotTheCores(wrong)
        reasons[str(sign_in)] = " ".join(reason.split()) or "no reason was given"
    return {name: reasons[name] for name in NAMES if name in reasons}


def _event(given: object) -> dict[str, str]:
    wrong = "the assistant's answer holds an event that is not what it should be"
    event = _fields(given, wrong)
    sign_in, outcome, reason = event.get("sign_in"), event.get("outcome"), event.get("reason")
    if sign_in not in NAMES or outcome not in _OUTCOMES or not isinstance(reason, str):
        raise _NotTheCores(wrong)
    return {"sign_in": str(sign_in), "outcome": str(outcome), "reason": reason}


def _fields(given: object, wrong: str) -> Fields:
    if not isinstance(given, dict):
        raise _NotTheCores(wrong)
    return cast(Fields, given)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
