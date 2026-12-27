"""The sets of contacts `find_duplicate_contacts` put to him, waiting or answered (Stevens project,
`docs/areas/records/design/records-store.md`, "Data", the `contact_sets` bullet;
`docs/design/chains/find-duplicate-contacts.md`, steps 4 and 5 and extensions 5a, 7a and 7b)."""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class ContactSetAnswer(StrEnum):
    """How a set left waiting, in fixed words that hold no content."""

    APPROVED = "approved"
    TURNED_DOWN = "turned down"
    LAPSED = "lapsed"
    """The set could not be put to him; the next finding puts it again (extension 5a)."""
    FAILED = "failed"
    """Its copy could not be saved, or he approved it and not every change was done; the next
    finding puts it again."""


class ContactSetAlreadyAnswered(ValueError):
    """The set of this run has left waiting already, so it is not answered again."""


@dataclass(frozen=True)
class KnownContactSets:
    """The sets waiting for his approval and those he turned down, each as its contacts' ordinary
    Graph IDs, sorted, the sets in the order put. Its methods are what `contacts.operations`'
    `KnownSets` asks for."""

    waiting_sets: tuple[tuple[str, ...], ...]
    turned_down_sets: tuple[tuple[str, ...], ...]

    def waiting(self) -> tuple[tuple[str, ...], ...]:
        return self.waiting_sets

    def turned_down(self) -> tuple[tuple[str, ...], ...]:
        return self.turned_down_sets


def lines_of(sets: Iterable[tuple[str, str]], contact_id: str) -> tuple[str, ...] | None:
    """The lines of the set among `sets` that holds the contact, or None where none does. Each set
    is its contacts and its lines, as the table's two columns hold them."""
    for contacts, lines in sets:
        if contact_id in json.loads(contacts):
            return tuple(json.loads(lines))
    return None


def time_refusal(time: datetime) -> str | None:
    """Why `time` cannot be recorded, or None where it can."""
    if time.utcoffset() is None:
        return "a contact set's time needs an offset"
    return None


def refusal(
    contact_ids: Collection[str], run_id: str, time: datetime, line_ids: Collection[str]
) -> str | None:
    """Why the set cannot be put, or None where it can."""
    if not run_id.strip():
        return "a contact set is put by a run with an ID"
    if any(not item.strip() for item in contact_ids):
        return "a contact set holds an empty contact ID"
    if len(set(contact_ids)) < 2:
        return "a contact set holds two contacts or more, each once"
    if not line_ids or not set(line_ids) <= set(contact_ids):
        return "a contact set's lines name contacts of the set, and one at least"
    return time_refusal(time)
