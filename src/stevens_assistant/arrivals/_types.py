"""The types `arrivals` gives and takes (Stevens project, arrivals design, Interface)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


class HiddenTextUnchecked(Exception):
    """The hidden-text check could not complete, such as on HTML that cannot be parsed, so the item
    reaches no model (assistant spec R-200; arrivals design, When a step fails)."""


@dataclass(frozen=True)
class SenderCheck:
    """What the sender check found of one item (arrivals R-91, R-119, R-120)."""

    verified: bool
    """Whether an authentication result his own mail system added passed for the domain of the
    item's one From address (R-91)."""
    marked: bool
    """Whether the item is marked unverified wherever it is shown: unverified, unless it is from
    inside his organisation and carries no result the check takes (R-120)."""


class FloodCounts(Protocol):
    """Where the counts of mail per address are kept, `records` in the running product (unasked-work
    R-198)."""

    def add(self, address: str, verified: bool, at: datetime) -> None:
        """Counts one item from `address` at `at`, verified mail apart from unverified."""
        ...

    def since(self, address: str, verified: bool, start: datetime) -> int:
        """How many items from `address`, of the same verified state, were counted from `start`."""
        ...
