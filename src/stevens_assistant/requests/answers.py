"""The five answers to a request, and the answer each error of the product's becomes (Stevens project,
`docs/design/requests.md`)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from stevens_assistant.gate import PromptNotBuilt, RepeatRefused
from stevens_assistant.m365.errors import (
    M365Error,
    NoPermission,
    NotFoundOrInvalid,
    OutcomeUnknown,
    SignInNeedsHim,
    Throttled,
)


class Reason(StrEnum):
    """Why a request was not done."""

    SIGN_IN = "a sign-in needs him"
    NO_PERMISSION = "no permission"
    NOT_FOUND_OR_INVALID = "not found or not valid"
    BUSY = "Microsoft is busy"
    NOT_SHOWN = "the action cannot be shown to him for approval"
    NO_WORDS = "no words of his"
    NOT_AVAILABLE = "not available yet"
    FAILED = "failed"


@dataclass(frozen=True)
class Done:
    result: object
    """As the kind of request gives it; None where it has none, and for a held call whose answer could
    not be read by its kind."""
    note: str | None = None
    """What else he is told of the work, in fixed words, such as that the prepared draft was already
    gone or messages left where they were; None where there is nothing more."""


@dataclass(frozen=True)
class AlreadyDone:
    when: datetime | None
    """None where the records do not say."""
    result: object = None
    """What the work gave when it was done, where the kind can say, such as the path of a file C22
    saved; None otherwise."""
    note: str | None = None
    """As `Done.note`."""


@dataclass(frozen=True)
class Waiting:
    """The call is held until he answers the prompt."""

    prompt: int
    changed: bool
    """The action has changed since he was last asked, which he is to be told."""
    note: str | None = None
    """As `Done.note`."""


@dataclass(frozen=True)
class NotDone:
    reason: Reason
    text: str


@dataclass(frozen=True)
class MayHaveHappened:
    """The outcome is unknown, and the action is not tried again (project R-127)."""

    text: str


type Answer = Done | AlreadyDone | Waiting | NotDone | MayHaveHappened

type ProductError = M365Error | PromptNotBuilt | RepeatRefused

PRODUCT_ERRORS = (M365Error, PromptNotBuilt, RepeatRefused)


def answer_to(error: ProductError) -> NotDone | MayHaveHappened | AlreadyDone:
    text = str(error)
    match error:
        case OutcomeUnknown():
            return MayHaveHappened(text)
        case RepeatRefused(went=True):
            return AlreadyDone(error.when, note=text)
        case RepeatRefused(told=True):
            return MayHaveHappened(text)
        case RepeatRefused():
            return MayHaveHappened(
                "It is the earlier try of this action whose outcome is unknown: it may have"
                " happened, so it is not tried again."
            )
        case PromptNotBuilt():
            return NotDone(Reason.NOT_SHOWN, f"The action cannot be shown for approval: {text}")
        case SignInNeedsHim():
            return NotDone(Reason.SIGN_IN, text)
        case NoPermission():
            return NotDone(Reason.NO_PERMISSION, text)
        case NotFoundOrInvalid():
            return NotDone(Reason.NOT_FOUND_OR_INVALID, text)
        case Throttled():
            return NotDone(Reason.BUSY, text)
        case M365Error():
            return NotDone(Reason.FAILED, text)
