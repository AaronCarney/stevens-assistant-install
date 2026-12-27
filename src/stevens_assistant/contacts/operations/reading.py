"""What a model reads of his contact cards: each text others wrote marked as from others, with the
text he would not see left out (arrivals R-86, R-114), for the contacts reads the waiting session
asks for.

A card is text from others: R-86 names a contact card's name, and a card is often made from what a
sender wrote, a card sent in a message or a signature. Every field of a card is plain text in Graph,
its notes included (Stevens project,
`docs/research/2026-12-18-prd-research/i-security/report-3-graph-body.md`), so the step that applies
is `mark_from_others`, whose character pass takes out invisible characters and encoded runs; no
field is HTML, so none is left out as unchecked.

The card's IDs, times, categories and phone numbers are given as they are: the IDs and times are
Graph's, the categories his own, and a number is what the other tools take, to search by and to
write back, so a mark around it would be carried into them. An email address is what they take too,
so it is not marked either, but it is given the mark's character pass, since a quoted local part
can carry text he does not see (meta's review of the R-114 branch, medium 4)."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any, cast

from stevens_assistant.arrivals import mark_from_others, visible_text
from stevens_assistant.contacts.primitives.reads import Contact, Email

_NOT_FROM_OTHERS = frozenset(
    {
        "id",
        "changeKey",
        "parentFolderId",
        "createdDateTime",
        "lastModifiedDateTime",
        "birthday",
        "categories",
        "mobilePhone",
        "businessPhones",
        "homePhones",
    }
)
"""The keys of Graph's contact whose values are not text others wrote; every other text in the
card is marked, so that a field Graph adds is marked until it is named here. An email address, under
`address`, is given the character pass alone (`_ADDRESS`)."""

_ADDRESS = "address"
"""The key of an email address, inside `emailAddresses` and `primaryEmailAddress`."""


def marked_contacts(contacts: Sequence[Contact]) -> tuple[Contact, ...]:
    return tuple(marked_contact(contact) for contact in contacts)


def marked_contact(contact: Contact) -> Contact:
    """The card with its names, its email addresses' names, its company and job title, and every
    text of `whole` but those of `_NOT_FROM_OTHERS`, each marked, and each email address given the
    character pass; an empty or missing text stays as it is."""
    return replace(
        contact,
        display_name=_marked("display-name", contact.display_name) or "",
        given_name=_marked("given-name", contact.given_name),
        surname=_marked("surname", contact.surname),
        emails=tuple(
            Email(visible_text(email.address), _marked("email-name", email.name))
            for email in contact.emails
        ),
        company=_marked("company", contact.company),
        job_title=_marked("job-title", contact.job_title),
        whole=cast("Mapping[str, Any]", _whole_marked(contact.whole, "")),
    )


def _marked(field: str, text: str | None) -> str | None:
    if not text:
        return text
    return mark_from_others([(field, text)])


def _whole_marked(value: object, key: str) -> object:
    """`value`, found under `key`, with each text in it marked under its key's name."""
    if key in _NOT_FROM_OTHERS or key.startswith("@odata."):
        return value
    if key == _ADDRESS and isinstance(value, str):
        return visible_text(value)
    match value:
        case str():
            return _marked(_field_name(key), value)
        case Mapping():
            given = cast("Mapping[str, object]", value)
            return {name: _whole_marked(each, name) for name, each in given.items()}
        case list():
            return [_whole_marked(each, key) for each in cast("list[object]", value)]
        case _:
            return value


def _field_name(key: str) -> str:
    """Graph's camelCase key as a mark's field name: `personalNotes` as `personal-notes`."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", key).lower()
    return re.sub(r"[^a-z0-9-]+", "-", spaced).strip("-") or "text"
