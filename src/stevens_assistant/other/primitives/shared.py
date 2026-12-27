"""What every primitive of the `other` slice shares (Stevens project, E5.2;
`docs/areas/assistant/areas/account/design/account.md`). A slice imports no other slice, so this
repeats the calendar's `Submit` and `answer_of`."""

from __future__ import annotations

from collections.abc import Callable

from stevens_assistant.calls import Call
from stevens_assistant.writes import Done, Result

type Submit = Callable[[Call], Result]
"""`writes.submit`, or a chain that ends in it."""


def answer_of(submit: Submit, call: Call) -> str:
    """The answer to a read, which `submit` always makes at once."""
    result = submit(call)
    if not isinstance(result, Done):
        raise TypeError(f"a read was answered with {type(result).__name__}")
    return result.answer
