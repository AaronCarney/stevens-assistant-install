"""stevens_assistant.contacts.requests: see ARCHITECTURE.md, section 2. The contacts slice's kinds
of request, K1 to K12, and what carries out each (Stevens project, `docs/design/requests.md` and
`docs/areas/assistant/areas/contacts/design/contacts.md`). K13, a contact's photo, is deferred to
0.6 and has no kind. A merge's removal of a contact with no second approval (contacts spec R-428)
belongs to `find_duplicate_contacts`, which is not built.

Each build of a change returns the call its action's primitive makes, after the reads that primitive
makes.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from functools import partial
from typing import Any

from stevens_assistant.calls import Asker, Call, FolderHolds
from stevens_assistant.chains.carry_out_request import OnceGiven, OneCall, ReadWhole, Submit
from stevens_assistant.contacts.operations import (
    count_folder,
    folder_tree,
    list_all_contacts,
    search_contacts,
)
from stevens_assistant.contacts.operations.changes import ReaderMarks, look_for_changes
from stevens_assistant.contacts.operations.reading import marked_contact, marked_contacts
from stevens_assistant.contacts.primitives import (
    create_folder,
    rename_folder,
)
from stevens_assistant.contacts.primitives.changes import (
    ContactFields,
    add_contact_call,
    change_contact_call,
    contact_added_in,
    contact_changed_in,
    delete_contact_call,
)
from stevens_assistant.contacts.primitives.folders import (
    delete_folder_call,
    folder_made_in,
)
from stevens_assistant.contacts.primitives.reads import (
    Contact,
    contact_in,
    folder_changes_call,
    folder_in,
    folder_list_changes_call,
    list_contacts_call,
    list_folders_call,
    read_contact_call,
    read_folder_call,
    search_folder_call,
)
from stevens_assistant.contacts.primitives.shared import (
    checked_id,
    main_folder_call,
    main_folder_id,
)
from stevens_assistant.m365.errors import ProgramFailed
from stevens_assistant.writes import Done, Result

__all__ = [
    "CARRIED_OUT_BY",
    "NOT_A_REQUEST",
    "AddContact",
    "ChangeContact",
    "ContactsRequest",
    "CreateContactFolder",
    "DeleteContact",
    "DeleteContactFolder",
    "ListContactFolders",
    "ListContacts",
    "ReadContact",
    "ReadContactChanges",
    "ReadContactFolder",
    "RenameContactFolder",
    "SearchContacts",
    "carried_out_with",
]

NOT_A_REQUEST: frozenset[Callable[..., Call]] = frozenset(
    {
        list_contacts_call,  # K1: one call per folder, run by `list_all_contacts`.
        search_folder_call,  # K3: one call per folder, run by `search_contacts`.
        list_folders_call,  # K7: one call per folder that has folders, run by `folder_tree`.
        folder_changes_call,  # K12: one call per page of each folder, run by `look_for_changes`.
        folder_list_changes_call,  # K12, as above.
    }
)
"""The `*_call` functions of the contacts primitives that no kind of request carries out by one
call; each is run by the operation named."""

_HIM = "him"
"""The one reader of changes all his own requests share (contacts spec R-408)."""


@dataclass(frozen=True)
class ListContacts:
    """All his contacts, from every contact folder, each once with the ID of its folder (K1). Its
    result is a tuple of `Contact`, without the notes, postal addresses and categories; reading one
    contact gives those. Text others wrote comes marked as from others, with text he would not see
    left out."""


@dataclass(frozen=True)
class ReadContact:
    """One contact with every detail: names, email addresses, phone numbers, postal addresses,
    company, job title, categories and notes (K2). Its result is a `Contact`, whose `whole` holds
    every field. Text others wrote comes marked as from others, with text he would not see left
    out."""

    contact: str
    """The contact's Graph ID, as a list or a search gives it."""


@dataclass(frozen=True)
class SearchContacts:
    """His contacts, in every contact folder, found by the start of a first or last name, or by a
    whole email address (K3). Its result is a tuple of `Contact`, without the notes, postal
    addresses and categories. Text others wrote comes marked as from others, with text he would not
    see left out."""

    term: str
    """With an `@` in it, a whole email address; otherwise the start of a first or last name."""


@dataclass(frozen=True)
class AddContact:
    """A new contact with the details given (K4). Its result is the contact made, an
    `ItemVersion`."""

    details: ContactFields
    """What the contact holds; at least one detail."""
    folder: str | None = None
    """The ID of the contact folder it goes in; left out, his main Contacts folder. Where he names
    a folder, its ID is in the list of his contact folders."""


@dataclass(frozen=True)
class ChangeContact:
    """A change of the details given on one contact, leaving the others as they were (K5). A list
    given, such as the email addresses, replaces the whole list, and a postal address given replaces
    the whole address, so read the contact first and give every entry and every part to keep. Its
    result is the contact changed, an `ItemVersion`."""

    contact: str
    """The contact's Graph ID."""
    details: ContactFields
    """The details to change; at least one."""
    version: str | None = None
    """The contact's `changeKey` as last read; recorded only, never checked; may be left out."""


@dataclass(frozen=True)
class DeleteContact:
    """The delete of one contact, which goes to Deleted Items (K6). It is held until he approves it.
    It has no result."""

    contact: str
    """The contact's Graph ID."""
    version: str | None = None
    """The contact's `changeKey` as last read; recorded only, never checked; may be left out."""


@dataclass(frozen=True)
class ListContactFolders:
    """His contact folders at every depth, each inside its parent (K7). Its result is a
    `FolderTree`: `main` is the ID of his main Contacts folder, `main_name` its name, and `folders`
    holds every folder below it."""


@dataclass(frozen=True)
class ReadContactFolder:
    """One contact folder's name and the folder it is in (K8). Its result is a `Folder`."""

    folder: str
    """The folder's Graph ID."""


@dataclass(frozen=True)
class CreateContactFolder:
    """A new contact folder (K9). Its result is the folder made, an `ItemVersion`."""

    name: str
    """The new folder's name."""
    parent: str | None = None
    """The ID of the contact folder it goes inside; left out, it is made at the top level."""


@dataclass(frozen=True)
class RenameContactFolder:
    """A new name for a contact folder (K10). His main Contacts folder cannot be renamed. It has no
    result."""

    folder: str
    """The folder's Graph ID."""
    name: str
    """The folder's new name."""


@dataclass(frozen=True)
class DeleteContactFolder:
    """The delete of a contact folder, with its contacts and subfolders, which go to Deleted Items
    (K11). It is held until he approves it at a prompt that counts them. His main Contacts folder
    is not deleted. It has no result."""

    folder: str
    """The folder's Graph ID."""


@dataclass(frozen=True)
class ReadContactChanges:
    """What changed among his contacts and contact folders since he last asked; the first time,
    every contact and folder (K12). Its result is a `OnceGiven` of a `Changes`, its contacts
    without the notes, postal addresses and categories; his last look moves on only when its `keep`
    runs, once he has been given it. The contact IDs in it are Graph's immutable IDs, which the
    other contacts tools may not take: search for the contact to act on it. Text others wrote comes
    marked as from others, with text he would not see left out."""


type ContactsRequest = (
    ListContacts
    | ReadContact
    | SearchContacts
    | AddContact
    | ChangeContact
    | DeleteContact
    | ListContactFolders
    | ReadContactFolder
    | CreateContactFolder
    | RenameContactFolder
    | DeleteContactFolder
    | ReadContactChanges
)


def _write_of(
    primitive: Callable[[Submit], Result], submit: Submit, asked_by: Asker
) -> Call:
    """The call `primitive` ends in, held back and not made. The primitive runs whole, so the read of
    his main folder and the checks are its own; only that read reaches `submit`, so that nothing
    else can be made here."""
    held: list[Call] = []

    def hold(call: Call) -> Result:
        if call == main_folder_call(asked_by):
            return submit(call)
        held.append(call)
        return Done("", call.items)

    primitive(hold)
    if len(held) != 1:
        raise ProgramFailed("the primitive held back other than one write")
    return held[0]


def _without_whole(contacts: tuple[Contact, ...]) -> tuple[Contact, ...]:
    """Each contact without Graph's every field, so that a list of many stays short enough for one
    answer, and with the text others wrote marked (arrivals R-114)."""
    return marked_contacts([replace(contact, whole={}) for contact in contacts])


def _list(submit: Submit, _: ListContacts, asked_by: Asker) -> object:
    return _without_whole(list_all_contacts(submit, asked_by))


def _search(submit: Submit, request: SearchContacts, asked_by: Asker) -> object:
    return _without_whole(search_contacts(submit, request.term, asked_by))


def _folders(submit: Submit, _: ListContactFolders, asked_by: Asker) -> object:
    return folder_tree(submit, asked_by)


def _changes(
    marks: ReaderMarks, submit: Submit, _: ReadContactChanges, asked_by: Asker
) -> OnceGiven:
    """His last look moves on only once he is given what this one found (meta's review of F1, 1)."""
    changes, keep = look_for_changes(submit, _HIM, marks, asked_by)
    return OnceGiven(replace(changes, contacts=_without_whole(changes.contacts)), keep)


def _no_marks(_: Submit, __: ReadContactChanges, ___: Asker) -> object:
    raise ProgramFailed(
        "what has changed cannot be read: nothing here keeps his last look"
    )


def carried_out_with(marks: ReaderMarks) -> Mapping[type, ReadWhole[Any]]:
    """The entries that need the readers' marks, for `Requests` to put over the table's."""
    return {ReadContactChanges: ReadWhole(partial(_changes, marks))}


def _read_contact(_: Submit, request: ReadContact, asked_by: Asker) -> Call:
    return read_contact_call(request.contact, asked_by)


def _read_folder(_: Submit, request: ReadContactFolder, asked_by: Asker) -> Call:
    return read_folder_call(request.folder, asked_by)


def _add(submit: Submit, request: AddContact, asked_by: Asker) -> Call:
    main = main_folder_id(submit, asked_by)  # It decides softeria's tool.
    folder = main if request.folder is None else request.folder
    return add_contact_call(folder, request.details, main, asked_by)


def _change(_: Submit, request: ChangeContact, asked_by: Asker) -> Call:
    return change_contact_call(
        request.contact, request.details, asked_by, version=request.version
    )


def _delete(_: Submit, request: DeleteContact, asked_by: Asker) -> Call:
    return delete_contact_call(request.contact, asked_by, version=request.version)


def _create_folder(
    submit: Submit, request: CreateContactFolder, asked_by: Asker
) -> Call:
    return _write_of(
        lambda hold: create_folder(hold, request.parent, request.name, asked_by),
        submit,
        asked_by,
    )


def _rename_folder(
    submit: Submit, request: RenameContactFolder, asked_by: Asker
) -> Call:
    return _write_of(
        lambda hold: rename_folder(hold, request.folder, request.name, asked_by),
        submit,
        asked_by,
    )


def _delete_folder(
    submit: Submit, request: DeleteContactFolder, asked_by: Asker
) -> Call:
    """Refuses his main Contacts folder before anything is counted (contacts spec R-407), then
    counts what the folder holds, which its approval names."""
    checked_id(request.folder, "a contact folder")
    main = main_folder_id(submit, asked_by)
    delete_folder_call(request.folder, main, asked_by)  # Raises for his main folder.
    counted = count_folder(submit, request.folder, asked_by)
    if counted.name is None:  # Only his main folder has none, and it was refused above.
        raise ProgramFailed("the folder's count gave no name, so its approval cannot name it")
    holds = FolderHolds(counted.name, counted.contacts, counted.subfolders)
    return delete_folder_call(request.folder, main, asked_by, holds=holds)


def _contact(_: object, answer: str) -> Contact:
    """With the text others wrote marked (arrivals R-114)."""
    return marked_contact(contact_in(answer))


def _folder(_: object, answer: str) -> object:
    return folder_in(answer)


def _added(_: object, answer: str) -> object:
    return contact_added_in(answer)


def _changed(_: object, answer: str) -> object:
    return contact_changed_in(answer)


def _folder_created(_: object, answer: str) -> object:
    return folder_made_in(answer)


def _no_result(_: object, __: str) -> None:
    return None


CARRIED_OUT_BY: Mapping[type, OneCall[Any, Any] | ReadWhole[Any]] = {
    ListContacts: ReadWhole(_list),
    ReadContact: OneCall(_read_contact, _contact),
    SearchContacts: ReadWhole(_search),
    AddContact: OneCall(_add, _added),
    ChangeContact: OneCall(_change, _changed),
    DeleteContact: OneCall(_delete, _no_result),
    ListContactFolders: ReadWhole(_folders),
    ReadContactFolder: OneCall(_read_folder, _folder),
    CreateContactFolder: OneCall(_create_folder, _folder_created),
    RenameContactFolder: OneCall(_rename_folder, _no_result),
    DeleteContactFolder: OneCall(_delete_folder, _no_result),
    ReadContactChanges: ReadWhole(_no_marks),
}
"""The contacts slice's kinds of request, and what carries out each. `ReadContactChanges` needs the
readers' marks: `carried_out_with` gives its entry that has them."""
