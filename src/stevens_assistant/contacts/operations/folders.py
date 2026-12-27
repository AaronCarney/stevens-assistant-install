"""The contacts operations that walk his contact folders (Stevens project,
`docs/areas/assistant/areas/contacts/design/contacts.md`, "Pieces"): `folder_tree`,
`list_all_contacts`, `search_contacts` and `count_folder`.

Graph gives one folder per call, so each reads the tree and then each folder. His main Contacts
folder is in no list of folders (`action-facts.A41`), so the tree names it apart.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace

from stevens_assistant.calls import Asker
from stevens_assistant.contacts.primitives import (
    Submit,
    list_contacts,
    list_folders,
    main_folder,
    search_folder,
)
from stevens_assistant.contacts.primitives.reads import Contact, Folder
from stevens_assistant.contacts.primitives.shared import checked_id
from stevens_assistant.m365.errors import NotFoundOrInvalid


@dataclass(frozen=True)
class FolderTree:
    """His contact folders. `main` is the ID of his main Contacts folder, the root; `folders` holds
    every folder below it, each after its parent; `main_name` is his main folder's name, as Graph
    gives it in his language (contacts R-397, E9.2 F14)."""

    main: str
    folders: tuple[Folder, ...]
    main_name: str

    @property
    def ids(self) -> tuple[str, ...]:
        """The ID of every folder that can hold contacts, his main folder first."""
        return (self.main, *(folder.item for folder in self.folders))


@dataclass(frozen=True)
class FolderCount:
    """What a folder holds, through every level. `folder` is its ID. `parent` and `name` are None
    for his main Contacts folder."""

    folder: str
    parent: str | None
    name: str | None
    contacts: int
    subfolders: int


def folder_tree(submit: Submit, asked_by: Asker) -> FolderTree:
    """Every contact folder at every depth, each inside its parent (R-397)."""
    main, main_name = main_folder(submit, asked_by)
    found: dict[str, Folder] = {}
    level: list[str | None] = [None]
    while level:
        below: list[str | None] = []
        for parent in level:
            for folder in list_folders(submit, parent, asked_by):
                if folder.item != main and folder.item not in found:
                    found[folder.item] = replace(folder, parent=parent or main)
                    below.append(folder.item)
        level = below
    return FolderTree(main, tuple(found.values()), main_name)


def list_all_contacts(submit: Submit, asked_by: Asker) -> tuple[Contact, ...]:
    """Every contact of every folder, once each, with its folder (R-397)."""
    tree = folder_tree(submit, asked_by)
    return _contacts_of(submit, tree.ids, tree.main, asked_by)


def _contacts_of(
    submit: Submit, folders: Iterable[str], main: str, asked_by: Asker
) -> tuple[Contact, ...]:
    return _once(
        contact
        for folder in folders
        for contact in list_contacts(submit, folder, asked_by, main_folder=main)
    )


def _once(contacts: Iterable[Contact]) -> tuple[Contact, ...]:
    """Each contact once by its ID, as it was first given."""
    seen: dict[str, Contact] = {}
    for contact in contacts:
        seen.setdefault(contact.item.item, contact)
    return tuple(seen.values())


def search_contacts(submit: Submit, term: str, asked_by: Asker) -> tuple[Contact, ...]:
    """The contacts of every folder that match `term`: with an `@` in it, those with that email
    address, and otherwise those whose first or last name starts with it."""
    term = term.strip()
    if not term:
        raise NotFoundOrInvalid(
            "a search takes an email address or the start of a name"
        )
    address, name_start = (term, None) if "@" in term else (None, term)
    tree = folder_tree(submit, asked_by)
    return _once(
        contact
        for folder in tree.ids
        for contact in search_folder(
            submit,
            folder,
            asked_by,
            address=address,
            name_start=name_start,
            main_folder=tree.main,
        )
    )


def count_folder(submit: Submit, folder_id: str, asked_by: Asker) -> FolderCount:
    """The contacts and subfolders the folder with the ID `folder_id` holds, through every level,
    for K11's approval (R-407). Raises `NotFoundOrInvalid` for a folder the tree does not hold."""
    checked_id(folder_id, "a contact folder")
    tree = folder_tree(submit, asked_by)
    if folder_id not in tree.ids:
        raise NotFoundOrInvalid("there is no contact folder with this ID")
    held = [folder_id]
    for folder in tree.folders:  # Each comes after its parent.
        if folder.parent in held:
            held.append(folder.item)
    itself = next((each for each in tree.folders if each.item == folder_id), None)
    return FolderCount(
        folder_id,
        itself.parent if itself else None,
        itself.name if itself else None,
        contacts=len(_contacts_of(submit, held, tree.main, asked_by)),
        subfolders=len(held) - 1,
    )
