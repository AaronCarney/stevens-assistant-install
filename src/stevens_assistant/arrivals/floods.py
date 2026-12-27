"""The flood count (Stevens project, arrivals design, The flood count; unasked-work R-198)."""

from __future__ import annotations

from datetime import datetime, timedelta
from string import ascii_lowercase, ascii_uppercase

from stevens_assistant.arrivals._types import FloodCounts

WINDOW = timedelta(minutes=60)
_ASCII_LOWER = str.maketrans(ascii_uppercase, ascii_lowercase)


class MemoryFloodCounts:
    """`FloodCounts` held in memory, for tests and until the records-backed one lands."""

    def __init__(self) -> None:
        self._counted: list[tuple[str, bool, datetime]] = []

    def add(self, address: str, verified: bool, at: datetime) -> None:
        self._counted.append((address, verified, at))

    def since(self, address: str, verified: bool, start: datetime) -> int:
        return sum(
            counted == address and state == verified and at >= start
            for counted, state, at in self._counted
        )


def is_flood(counts: FloodCounts, address: str, verified: bool, at: datetime, limit: int) -> bool:
    """Counts the item and says whether more than `limit` items from `address`, of the same verified
    state, fall in the sixty minutes up to and including `at`. The item that makes the count `limit`
    is not a flood item: R-198 takes mail "beyond" the number."""
    address = address.strip().translate(_ASCII_LOWER)
    counts.add(address, verified, at)
    # `since` has no end, so what is timed after `at` is taken off.
    after = counts.since(address, verified, at + datetime.resolution)
    return counts.since(address, verified, at - WINDOW) - after > limit
