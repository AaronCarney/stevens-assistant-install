"""His own profile and the people he may name (Stevens project,
`docs/areas/assistant/areas/account/design/account.md`, "Pieces"): O1, O2 and O4.

Each action has a function that builds its `Call` and one that reads its answer; the primitive joins
them around `submit`, which is `writes.submit` or a chain that ends in it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from stevens_assistant.calls import Asker, Call, Command, Route
from stevens_assistant.m365.errors import NotFoundOrInvalid, ProgramFailed
from stevens_assistant.other.primitives.shared import Submit, answer_of

_NOT_AN_ANSWER = (ValueError, LookupError, TypeError, AttributeError, RecursionError)
"""What reading an answer that is not the one asked for raises."""

_USER_FIELDS = (
    "id,displayName,userPrincipalName,mail,jobTitle,department,officeLocation"
)
"""Every field `_user` reads; Graph's default set leaves out `department`."""


def _api_get(path: str, asked_by: Asker, *options: str) -> Call:
    return Call(
        Command(Route.MGRAPHCTL, "api", ("GET", path, *options, "--json")), asked_by
    )


@dataclass(frozen=True)
class Profile:
    """His own name and addresses (actions.O2)."""

    name: str
    addresses: tuple[str, ...]
    """Every mail address of his mailbox, its main one first (R-415; action-facts.A44)."""


def _search_call(command: str, term: str, asked_by: Asker) -> Call:
    """mgraphctl's search, with `--all`, because it gives 20 without it."""
    if not term.strip():
        raise NotFoundOrInvalid("a search needs a word to find")
    if term.startswith("-"):  # mgraphctl would read it as an option.
        raise NotFoundOrInvalid(f"{term!r} cannot be searched for")
    # mgraphctl puts the term inside a quoted `$search` without escaping either character.
    if held := next((character for character in '"\\' if character in term), None):
        raise NotFoundOrInvalid(f"the search cannot hold the character {held}")
    return Call(Command(Route.MGRAPHCTL, command, (term, "--all", "--json")), asked_by)


def _found(answer: str) -> list[dict[str, Any]]:
    """The items of mgraphctl's JSON list, each once by its ID. Raises where mgraphctl's cap cut
    the list short."""
    listing: dict[str, Any] = json.loads(answer)
    if listing.get("truncated", False) is not False:
        raise ProgramFailed("mgraphctl's list of those found is not whole")
    return _once(listing["items"])


def _listed(answer: str) -> list[dict[str, Any]]:
    """The items of a whole Graph list, as `api --all` gives it, each once by its ID."""
    listing: dict[str, Any] = json.loads(answer)
    items = _once(listing["value"])
    if "@odata.nextLink" in listing:
        raise ProgramFailed("mgraphctl's list is not whole")
    return items


def _once(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return list({item["id"]: item for item in items}.values())


# O2, his own profile


def read_own_profile(submit: Submit, asked_by: Asker) -> Profile:
    return own_profile_in(answer_of(submit, own_profile_call(asked_by)))


def own_profile_call(asked_by: Asker) -> Call:
    """`api`, because `people user me` leaves out `proxyAddresses` (`mgraphctl.G49`)."""
    return _api_get("/me", asked_by, "--query", "$select=displayName,proxyAddresses")


def own_profile_in(answer: str) -> Profile:
    """Raises `ProgramFailed` where the answer is not his profile with its addresses."""
    try:
        profile: dict[str, Any] = json.loads(answer)
        entries = [str.partition(entry, ":") for entry in profile["proxyAddresses"]]
        # Graph writes the main address's prefix `SMTP` and each other's `smtp`.
        entries.sort(key=lambda entry: entry[0] != "SMTP")
        return Profile(
            name=profile.get("displayName") or "",
            addresses=tuple(
                address for kind, _, address in entries if kind.lower() == "smtp"
            ),
        )
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed("mgraphctl's answer is not his profile") from error


@dataclass(frozen=True)
class User:
    """A user of his tenant (actions.O1)."""

    id: str
    name: str
    user_principal_name: str
    mail: str | None = None
    job_title: str | None = None
    department: str | None = None
    office: str | None = None


# O1, the users of his tenant


def search_users(submit: Submit, term: str, asked_by: Asker) -> tuple[User, ...]:
    """The users whose name or mail address `term` matches (action-facts.A45)."""
    return searched_users_in(answer_of(submit, search_users_call(term, asked_by)))


def search_users_call(term: str, asked_by: Asker) -> Call:
    """Raises `NotFoundOrInvalid` for a term mgraphctl cannot be given."""
    return _search_call("people users", term, asked_by)


def searched_users_in(answer: str) -> tuple[User, ...]:
    """Raises `ProgramFailed` where the answer is no list of users, or not the whole of one."""
    try:
        return tuple(_user(user) for user in _found(answer))
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed("mgraphctl's answer is not a list of users") from error


def list_users(submit: Submit, asked_by: Asker) -> tuple[User, ...]:
    """Every user of his tenant."""
    return listed_users_in(answer_of(submit, list_users_call(asked_by)))


def list_users_call(asked_by: Asker) -> Call:
    """`api`, because `people users` requires a term (`mgraphctl.G48`)."""
    return _api_get("/users", asked_by, "--all", "--query", f"$select={_USER_FIELDS}")


def listed_users_in(answer: str) -> tuple[User, ...]:
    """Raises `ProgramFailed` where the answer is no list of users, or not the whole of one."""
    try:
        return tuple(_user(user) for user in _listed(answer))
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed("mgraphctl's answer is not a list of users") from error


def _user(user: dict[str, Any]) -> User:
    return User(
        id=user["id"],
        name=user.get("displayName") or "",
        user_principal_name=user.get("userPrincipalName") or "",
        mail=user.get("mail") or None,
        job_title=user.get("jobTitle") or None,
        department=user.get("department") or None,
        office=user.get("officeLocation") or None,
    )


@dataclass(frozen=True)
class Person:
    """A person relevant to him (actions.O4)."""

    id: str
    name: str
    addresses: tuple[str, ...]
    """The person's email addresses, in Graph's order."""
    job_title: str | None = None
    department: str | None = None
    company: str | None = None
    kind: str | None = None
    """Graph's class, such as "Person" or "Group"."""
    user_principal_name: str | None = None


# O4, the people relevant to him


def search_people(submit: Submit, term: str, asked_by: Asker) -> tuple[Person, ...]:
    return searched_people_in(answer_of(submit, search_people_call(term, asked_by)))


def search_people_call(term: str, asked_by: Asker) -> Call:
    """Raises `NotFoundOrInvalid` for a term mgraphctl cannot be given."""
    return _search_call("people search", term, asked_by)


def searched_people_in(answer: str) -> tuple[Person, ...]:
    """Raises `ProgramFailed` where the answer is no list of people, or not the whole of one."""
    try:
        return tuple(_person(person) for person in _found(answer))
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed("mgraphctl's answer is not a list of people") from error


def list_people(submit: Submit, asked_by: Asker) -> tuple[Person, ...]:
    """The people relevant to him, as Graph ranks them."""
    return listed_people_in(answer_of(submit, list_people_call(asked_by)))


RANKED_PAGE = 50
"""How many of the people Graph ranks first the list gives: one page, the size mgraphctl's own people
search asks /me/people for (`mgraphctl.G50`)."""


def list_people_call(asked_by: Asker) -> Call:
    """`api`, because `people search` requires a term (`mgraphctl.G50`). One ranked page, not
    `--all`: Graph's next links for /me/people did not end on the PC (test's wave 3, 2026-12-22),
    and mgraphctl's own search of the endpoint stops at 250."""
    return _api_get("/me/people", asked_by, "--query", f"$top={RANKED_PAGE}")


def listed_people_in(answer: str) -> tuple[Person, ...]:
    """The people of one ranked page, its link to more not followed. Raises `ProgramFailed` where
    the answer is no list of people."""
    try:
        listing: dict[str, Any] = json.loads(answer)
        return tuple(_person(person) for person in _once(listing["value"]))
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed("mgraphctl's answer is not a list of people") from error


def _person(person: dict[str, Any]) -> Person:
    kind: dict[str, Any] = person.get("personType") or {}
    scored: list[dict[str, Any]] = person.get("scoredEmailAddresses") or []
    return Person(
        id=person["id"],
        name=person.get("displayName") or "",
        addresses=tuple(one["address"] for one in scored if one.get("address")),
        job_title=person.get("jobTitle") or None,
        department=person.get("department") or None,
        company=person.get("companyName") or None,
        kind=kind.get("class") or None,
        user_principal_name=person.get("userPrincipalName") or None,
    )
