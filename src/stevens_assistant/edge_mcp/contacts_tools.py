"""The contacts slice's tools, one for each of its kinds of request (Stevens project,
`docs/design/claude-code-edge.md`, "The product's tools").

As for the calendar's: a tool's name comes from the kind's name, its description from the kind's
docstring, and its fields from the kind's fields and their types, by `calendar_tools`' models of
fields, so that the two slices' tools cannot differ in how a field is read. The record keeps a
tool's name, so a kind that is renamed must keep its tool's old name.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import cast

from pydantic import BaseModel

from stevens_assistant.contacts import requests as kinds
from stevens_assistant.contacts.requests import CARRIED_OUT_BY, ContactsRequest
from stevens_assistant.edge_mcp.calendar_tools import (
    REFUSES_THE_LINE,
    _Models,  # pyright: ignore[reportPrivateUsage]
)


@dataclass(frozen=True)
class ContactsTool[F: BaseModel]:
    name: str
    description: str
    fields: type[F]
    request: Callable[[F], ContactsRequest]
    """Builds the request from the validated fields. Raises the product's error for a value the
    request refuses, such as an empty email address."""


def contacts_tools[F: BaseModel](base: type[F]) -> tuple[ContactsTool[F], ...]:
    """A tool for each kind of request of the contacts slice. Each model of fields is made from
    `base`, whose configuration says what is refused. They are made once for each `base`."""
    return cast("tuple[ContactsTool[F], ...]", _made_from(base))


_READS: frozenset[type] = frozenset(
    {
        kinds.ListContacts,
        kinds.ReadContact,
        kinds.SearchContacts,
        kinds.ListContactFolders,
        kinds.ReadContactFolder,
        # It moves the product's own marks of his last look, no item of his.
        kinds.ReadContactChanges,
    }
)
"""The kinds that change no item of his."""

_CREATES: frozenset[type] = frozenset({kinds.AddContact, kinds.CreateContactFolder})
"""The kinds that make an item, which has no ID until it is made."""

_CHANGES: dict[type, tuple[str, str]] = {
    kinds.ChangeContact: ("contact", "contact"),
    kinds.DeleteContact: ("contact", "contact"),
    kinds.RenameContactFolder: ("folder", "contact-folder"),
    # The folder alone: what it holds is not read before the call (contacts R-407's count, open).
    kinds.DeleteContactFolder: ("folder", "contact-folder"),
}
"""For each kind that changes or removes an item it names: the field that names it, and what kind
of item it is."""

_UNSORTED = sorted(
    kind.__name__
    for kind in CARRIED_OUT_BY
    if [kind in _READS, kind in _CREATES, kind in _CHANGES].count(True) != 1
)
if _UNSORTED:
    # So that a new kind is noticed at the start, and never offered uncounted.
    raise RuntimeError(f"kinds not sorted once into reads, creations and changes: {_UNSORTED}")


def items_changed(request: ContactsRequest) -> frozenset[str]:
    """The items `request` changes, creates or removes, which `Tools` counts against many-items
    R-93's number with every other slice's, named as `calendar_tools.items_changed` names them."""
    kind = type(request)
    if kind in _READS:
        return frozenset()
    if kind in _CREATES:
        return frozenset({f"new:{request!r}"})
    field, item = _CHANGES[kind]
    return frozenset({f"{item}:{getattr(request, field)}"})


@functools.cache
def _made_from(base: type[BaseModel]) -> tuple[ContactsTool[BaseModel], ...]:
    models = _Models(base)
    return tuple(
        ContactsTool(
            "contacts_" + re.sub(r"(?<!^)(?=[A-Z])", "_", kind.__name__).lower(),
            " ".join((kind.__doc__ or "").split()) + ("" if kind in _READS else REFUSES_THE_LINE),
            models.of(kind),
            lambda given: cast(ContactsRequest, models.value(given)),
        )
        for kind in CARRIED_OUT_BY
    )
