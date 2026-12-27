"""The contacts' changes to his contacts (Stevens project, `docs/areas/assistant/areas/contacts/
design/contacts.md`): K4 to K6.

Each action has a function that builds its `Call`; the primitive hands it to `submit`, which is
`writes.submit` or a chain that ends in it, and returns the `Result`. An answer that names an item
has a function that reads it.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import date
from typing import cast

from stevens_assistant.calls import Asker, Call, Command, ItemVersion, Route
from stevens_assistant.contacts.primitives.shared import (
    Submit,
    checked_id,
    made,
    made_in,
    main_folder_id,
)
from stevens_assistant.m365.errors import NotFoundOrInvalid
from stevens_assistant.writes import Result


@dataclass(frozen=True)
class EmailAddress:
    """One email address of a contact."""

    address: str
    name: str | None = None
    """The name shown with the address."""

    def __post_init__(self) -> None:
        if not self.address.strip():
            raise NotFoundOrInvalid("an email address in a contact's details is empty")


@dataclass(frozen=True)
class PostalAddress:
    """One postal address of a contact. A change that gives one replaces the whole address, since
    Graph does: a part left None is cleared (E5.2's live run, wave 1)."""

    street: str | None = None
    city: str | None = None
    state: str | None = None
    postal_code: str | None = None
    country_or_region: str | None = None


@dataclass(frozen=True)
class ContactFields:
    """The details of a contact; None leaves a detail out. Each list, and each postal address, is
    the whole of it after the write. `surname`, `job_title`, `mobile_phone` and `personal_notes` are
    outside the schema softeria advertises, and are sent through its loose body (`softeria.F61` to
    `F63`; whether Graph applies them is `softeria.F81`)."""

    display_name: str | None = None
    given_name: str | None = None
    """The first name."""
    surname: str | None = None
    """The last name."""
    initials: str | None = None
    generation: str | None = None
    """The name's suffix, such as "Jr."."""
    title: str | None = None
    """The name's title, such as "Dr.", not a job title."""
    file_as: str | None = None
    company_name: str | None = None
    job_title: str | None = None
    department: str | None = None
    assistant_name: str | None = None
    business_home_page: str | None = None
    birthday: date | None = None
    email_addresses: tuple[EmailAddress, ...] | None = None
    business_phones: tuple[str, ...] | None = None
    home_phones: tuple[str, ...] | None = None
    mobile_phone: str | None = None
    im_addresses: tuple[str, ...] | None = None
    children: tuple[str, ...] | None = None
    categories: tuple[str, ...] | None = None
    business_address: PostalAddress | None = None
    home_address: PostalAddress | None = None
    personal_notes: str | None = None
    """The note on the contact, in place of any it has."""


def _graph_name(name: str) -> str:
    first, *rest = name.split("_")
    return first + "".join(word.capitalize() for word in rest)


def _graph_value(value: object) -> object:
    match value:
        case date():
            # A day, with no zone to convert from; a `datetime` given keeps its own day.
            return date.isoformat(value) + "T00:00:00Z"
        case EmailAddress() | PostalAddress():
            return _graph_object(value)
        case tuple():
            return [_graph_value(one) for one in cast(tuple[object, ...], value)]
        case _:
            return value


def _graph_object(
    given: ContactFields | EmailAddress | PostalAddress,
) -> dict[str, object]:
    """Each detail that is given, under Graph's name for it."""
    return {
        _graph_name(field.name): _graph_value(value)
        for field in fields(given)
        if (value := getattr(given, field.name)) is not None
    }


def _body(details: ContactFields) -> dict[str, object]:
    """What a write sends. Raises `NotFoundOrInvalid` where `details` gives nothing."""
    body = _graph_object(details)
    if not body:
        raise NotFoundOrInvalid(
            "a contact needs at least one detail, and none is given"
        )
    return body


# K4, a new contact


def add_contact(
    submit: Submit, folder_id: str, details: ContactFields, asked_by: Asker
) -> Result:
    """Adds a contact to the folder with the ID `folder_id`. Reads his main folder's ID first, which
    decides softeria's tool. `contact_added` gives the contact's ID from the result."""
    checked_id(folder_id, "a contact folder")
    _body(details)  # Refused before the main folder is read.
    main_folder = main_folder_id(submit, asked_by)
    return submit(add_contact_call(folder_id, details, main_folder, asked_by))


def add_contact_call(
    folder_id: str, details: ContactFields, main_folder: str, asked_by: Asker
) -> Call:
    """`main_folder` is the ID of his main Contacts folder. Raises `NotFoundOrInvalid` for what
    cannot be a folder's ID, and for a contact with no detail."""
    checked_id(folder_id, "a contact folder")
    inputs: dict[str, object] = {"body": _body(details)}
    tool = "create-outlook-contact"
    if folder_id != main_folder:
        tool = "create-contact-in-folder"
        inputs["contactFolderId"] = folder_id
    return Call(Command.of_inputs(Route.SOFTERIA, tool, inputs), asked_by)


def contact_added_in(answer: str) -> ItemVersion:
    """The new contact, as Graph's answer names it. Raises `OutcomeUnknown` where it names none."""
    return made_in(answer, "contact")


def contact_added(result: Result) -> ItemVersion:
    """The new contact, as Graph's answer names it, or the one the same request made before."""
    return made(result, "contact")


# K5, a change of a contact


def change_contact(
    submit: Submit,
    contact_id: str,
    details: ContactFields,
    asked_by: Asker,
    *,
    version: str | None = None,
) -> Result:
    """Changes the details given on the contact with the ID `contact_id`, leaving the others as they
    were. A list or a postal address given replaces the whole of it. `version` is the version marker
    the caller last saw on it."""
    return submit(change_contact_call(contact_id, details, asked_by, version=version))


def change_contact_call(
    contact_id: str,
    details: ContactFields,
    asked_by: Asker,
    *,
    version: str | None = None,
) -> Call:
    """Raises `NotFoundOrInvalid` for what cannot be a contact's ID, and for a change that gives
    no detail."""
    inputs = {
        "contactId": checked_id(contact_id, "a contact"),
        "body": _body(details),
    }
    return Call(
        Command.of_inputs(Route.SOFTERIA, "update-outlook-contact", inputs),
        asked_by,
        items=(ItemVersion(contact_id, version),),
    )


def contact_changed_in(answer: str) -> ItemVersion:
    """The changed contact, as Graph's answer names it. Raises `OutcomeUnknown` where it names
    none."""
    return made_in(answer, "contact")


# K6, the delete of a contact


def delete_contact(
    submit: Submit, contact_id: str, asked_by: Asker, *, version: str | None = None
) -> Result:
    """Deletes the contact with the ID `contact_id`, which puts it in Deleted Items
    (`action-facts.A38`). `version` is the version marker the caller last saw on it."""
    return submit(delete_contact_call(contact_id, asked_by, version=version))


def delete_contact_call(
    contact_id: str, asked_by: Asker, *, version: str | None = None
) -> Call:
    """Raises `NotFoundOrInvalid` for what cannot be a contact's ID."""
    inputs = {"contactId": checked_id(contact_id, "a contact")}
    return Call(
        Command.of_inputs(Route.SOFTERIA, "delete-outlook-contact", inputs),
        asked_by,
        items=(ItemVersion(contact_id, version),),
    )
