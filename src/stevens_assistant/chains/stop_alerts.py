"""The alerts other entries set, each sent once through `alert_him` (Stevens project,
`docs/areas/assistant/areas/unasked-work/design/alerts.md`, "Order of steps"): a flooding sender
once a day per sender, verified mail apart from unverified, so up to two a day for one address
(unasked-work spec R-198), and a held account or a reached usage limit once per stop (R-202). Their callers are the flood count (E6.5) and the guard on Claude use (E6.3).
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from string import ascii_lowercase, ascii_uppercase

from stevens_assistant.chains.alert_him import Alert, NamedValueOn

__all__ = ["Stop", "flood_alert", "stop_alert"]

_ASCII_LOWER = str.maketrans(ascii_uppercase, ascii_lowercase)
"""ASCII letters alone, as the flood count and the named senders compare an address: Unicode
rules would turn the Kelvin sign into `k`, an address the count did not count."""


class Stop(StrEnum):
    """What Anthropic answered that stops unasked work that needs Claude (R-202)."""

    ON_HOLD = "on hold"
    USAGE_LIMIT = "usage limit"


def flood_alert(sender: str, day: date, left: int, *, verified: bool, marked: bool) -> Alert:
    """R-198: once a day for `sender` and its verified state, saying how many of its messages were
    left unread by any model when the alert is given. `left` is the items past the number in the
    sixty minutes up to the item, as the caller counts them. R-198 counts mail whose sender R-91
    verifies apart from mail it does not, so the verified state is in the once key: forged mail
    flooding in a sender's name first does not use up that day's alert for the sender's own mail.
    The text shows the mark, `marked`: a colleague's mail is unverified but not marked (arrivals
    R-120), so its alert does not call the sender unverified."""
    address = sender.strip().translate(_ASCII_LOWER)
    # The state comes before the address, which the sender chooses: a toast cuts a long text
    # short, and no address may push the state out of view.
    source = f"an unverified sender, {address}," if marked else address
    count = f"{left} message from it" if left == 1 else f"{left} messages from it"
    was = "was" if left == 1 else "were"
    return Alert(
        "sender-flood",
        f"Mail from {source} is arriving too fast: {count} in the last sixty minutes {was}"
        " left for you, unread by Claude.",
        NamedValueOn("alert-on-sender-flood"),
        f"{address} {'verified' if verified else 'unverified'} {day.isoformat()}",
    )


_STOPPED = {
    Stop.ON_HOLD: "Anthropic says your account is on hold",
    Stop.USAGE_LIMIT: "your Claude plan's usage limit is reached",
}


def stop_alert(stop: Stop, stop_id: str) -> Alert:
    """R-202: once for the stop `stop_id`, which the caller names once when the stop begins."""
    return Alert(
        "claude-stopped",
        f"The assistant's unasked work that needs Claude has stopped: {_STOPPED[stop]}. It starts"
        " again once that clears.",
        NamedValueOn("alert-on-account-held-or-limit"),
        stop_id,
    )
