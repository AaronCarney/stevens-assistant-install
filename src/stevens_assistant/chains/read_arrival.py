"""Sub-chain `read_arrival`: what a model may read of a message from others (Stevens project,
`docs/design/chains/read-arrival.md`, steps 3 to 5; arrivals R-86, R-114, R-116).

The sender check of steps 1 and 2 is left to the caller, `new_mail`, which runs it at its step 3.
`HiddenTextUnchecked` passes up to the caller, which leaves the item for him."""

from __future__ import annotations

from collections.abc import Callable

from stevens_assistant.arrivals import HiddenTextUnchecked, mark_from_others, visible_html_text
from stevens_assistant.mail.primitives.message import HtmlMessage

__all__ = ["ReadArrival", "read_arrival"]

type ReadArrival = Callable[[HtmlMessage], str]


def read_arrival(message: HtmlMessage) -> str:
    """The message's subject and the body text he would see on opening it, hidden text left out,
    marked as from others. Raises `HiddenTextUnchecked` where the body is not HTML, which only a
    message built otherwise than by `get_html` can be, or where the body cannot be checked."""
    read = message.message
    if read.body_type != "html":
        raise HiddenTextUnchecked("the body is not HTML, so its hidden text cannot be found")
    return mark_from_others([("subject", read.subject), ("body", visible_html_text(read.body))])
