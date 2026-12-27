"""`carry_out_request`, the chain that carries out what he asks for (Stevens project,
`docs/design/chains/carry-out-request.md`). Thin: a request on one item."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise
from typing import Any

from stevens_assistant.calls import Asker, Call
from stevens_assistant.chains import Chain, Kind, Step
from stevens_assistant.m365.errors import M365Error
from stevens_assistant.writes import Result

type Submit = Callable[[Call], Result]


@dataclass(frozen=True)
class OneCall[Request, Answer]:
    """How one kind of request is carried out by one call: the two halves of its primitive. Each
    slice's requests have a table of these and of `ReadWhole`."""

    build: Callable[[Submit, Request, Asker], Call]
    """Makes any read the call needs through `Submit`."""
    read: Callable[[Request, str], object]
    """Turns the route's answer into the kind's result. It is given the request too, for a result that
    depends on what he asked. A call that was held for his approval has no request left, so it is
    given None, and a kind whose calls can be held reads the answer alone."""
    refused: Callable[[M365Error], Answer | None] | None = None
    """The kind's own answer where the call fails, or None to leave the generic one. A read that
    `build` makes is not the call. It is never given `OutcomeUnknown`. The answers rank above
    `chains`, so their type is a parameter."""


@dataclass(frozen=True)
class ReadWhole[Request, Answer = Any]:
    """How a kind of request that needs more than one call is carried out: run whole, as one
    function. Its calls are reads, but for at most one, which may be held for his approval and is its
    last (C22's save of a file that can carry macros)."""

    run: Callable[[Submit, Request, Asker], object]
    """Makes every call through `Submit`, so that each is judged and recorded on its own, and returns
    the kind's result, a `OnceGiven` of it, what `Submit` gave for the call that was held or made
    before, or a `GivenBefore` where the kind can say what that work gave."""
    held: Callable[[Call, str], object] | None = None
    """Turns the answer to its call that was held, once he approved it and it was made, into the
    kind's result. It is given the call, because a held call has no request left. None for a kind
    none of whose calls can be held."""
    refused: Callable[[M365Error], Answer | None] | None = None
    """The kind's own answer where its held call fails once he approved it, or None to leave the
    generic one, as `OneCall.refused`. A call made at once raises through `run`, which gives any
    words of the kind's own there."""


@dataclass(frozen=True)
class GivenBefore:
    """A `ReadWhole`'s result for work done before under the same request: what that work gave, such
    as the path of a file C22 saved, and when it was done, None where the records do not say."""

    result: object
    when: datetime | None


@dataclass(frozen=True)
class OnceGiven:
    """A `ReadWhole`'s result with a step that is run only once the result has been given to him
    whole, such as keeping a look's new marks (K12): an answer that cannot be given leaves the marks
    where they were, so the next look finds the same changes (meta's review of E9.2 F1, 1)."""

    result: object
    keep: Callable[[], None]


def carry_out_request[Request, Filled, Picked, Built, Submitted, Answer](
    *,
    fill: Callable[[Request], Filled],
    pick: Callable[[Filled], Picked],
    build: Callable[[Picked], Built],
    submit: Callable[[Built], Submitted],
    answer: Callable[[Submitted], Answer],
) -> Chain[Request, Answer]:
    """The steps are functions of `requests`, which ranks above `chains`. `submit` runs the chain
    `submit_call`."""
    steps = (
        Step("apply_inputs_and_preferences", "apply his inputs and stated preferences", fill),
        Step("pick_request_chain", "pick the operation that carries out the request", pick),
        Step("build_request_calls", "build the call the request needs", build),
        Step("confirm_and_submit_request", "submit_call", submit, Kind.SUB_CHAIN),
        Step("tell_request_result", "give the answer he is told", answer),
    )
    return Chain("carry_out_request", steps[0], dict(pairwise(steps)))
