"""`own_addresses` and `find_person` (Stevens project,
`docs/areas/assistant/areas/account/design/account.md`, "Interface")."""

from __future__ import annotations

from dataclasses import dataclass, replace

from stevens_assistant.calls import Asker
from stevens_assistant.other.primitives import (
    Submit,
    read_own_profile,
    search_people,
    search_users,
)
from stevens_assistant.other.primitives.people import Person, User


def own_addresses(submit: Submit, asked_by: Asker) -> tuple[str, ...]:
    """Every mail address of his mailbox, its main one first, each once whatever its case (account
    spec R-415)."""
    once: dict[str, str] = {}
    for address in read_own_profile(submit, asked_by).addresses:
        once.setdefault(address.casefold(), address)
    return tuple(once.values())


@dataclass(frozen=True)
class Found:
    """One address a term matched, with what was found under it."""

    address: str
    name: str
    user: User | None = None
    """The user of his tenant with this address (actions.O1)."""
    person: Person | None = None
    """The person relevant to him with this address (actions.O4)."""


def find_person(submit: Submit, term: str, asked_by: Asker) -> tuple[Found, ...]:
    """The users and the relevant people matching `term`, joined by address whatever its case: one
    entry for each address, the users first, each list in Graph's order (assistant spec R-185). One
    with no mail address is left out, since nothing can be sent or invited to them."""
    found: dict[str, Found] = {}
    for user in search_users(submit, term, asked_by):
        if user.mail:
            found.setdefault(
                user.mail.casefold(), Found(user.mail, user.name, user=user)
            )
    for person in search_people(submit, term, asked_by):
        for address in person.addresses:
            key = address.casefold()
            one = found.setdefault(key, Found(address, person.name, person=person))
            if one.person is None:
                found[key] = replace(one, person=person)
    return tuple(found.values())
