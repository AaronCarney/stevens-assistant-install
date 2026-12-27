"""What every calendar primitive shares (Stevens project, E5.1)."""

from __future__ import annotations

from collections.abc import Callable

from stevens_assistant.calls import Call
from stevens_assistant.m365.errors import NotFoundOrInvalid
from stevens_assistant.writes import Done, Result
from stevens_assistant.writes.effects import ZONE

type Submit = Callable[[Call], Result]
"""`writes.submit`, or a chain that ends in it."""


def answer_of(submit: Submit, call: Call) -> str:
    """The answer to a read, which `submit` always makes at once."""
    result = submit(call)
    if not isinstance(result, Done):
        raise TypeError(f"a read was answered with {type(result).__name__}")
    return result.answer


def check_time_zone(time_zone: str) -> None:
    """Refuses a zone that is not of the write module's form (`writes.effects.ZONE`), so that no
    call is built with it, and one with a leading dash, which mgraphctl would read as an option."""
    if time_zone.startswith("-") or not ZONE.fullmatch(time_zone):
        raise not_a_time_zone(time_zone)


def not_a_time_zone(time_zone: str) -> NotFoundOrInvalid:
    return NotFoundOrInvalid(
        f"The time zone must be an IANA name such as Europe/London; {time_zone} is not one."
    )
