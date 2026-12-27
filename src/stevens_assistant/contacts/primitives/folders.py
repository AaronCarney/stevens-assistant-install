"""The contacts' changes to his contact folders (Stevens project, `docs/areas/assistant/areas/
contacts/design/contacts.md`): K9 to K11.

Each action has a function that builds its `Call`; the primitive hands it to `submit`, which is
`writes.submit` or a chain that ends in it, and returns the `Result`. An answer that names a folder
has a function that reads it.
"""

from __future__ import annotations

from stevens_assistant.calls import (
    Asker,
    Call,
    Command,
    FolderHolds,
    ItemVersion,
    Route,
)
from stevens_assistant.contacts.primitives.shared import (
    Submit,
    checked_id,
    made,
    made_in,
    main_folder_id,
)
from stevens_assistant.m365.errors import NotFoundOrInvalid
from stevens_assistant.writes import Result

_FOLDER = "a contact folder"


def _named(name: str) -> str:
    if not name.strip():
        raise NotFoundOrInvalid("a contact folder needs a name")
    return name


# K9, a new contact folder


def create_folder(
    submit: Submit, parent_id: str | None, name: str, asked_by: Asker
) -> Result:
    """Makes a contact folder named `name` inside the folder with the ID `parent_id`, or at the top
    for None. Where a parent is given, reads his main folder's ID first, which decides softeria's
    tool. `folder_made` gives the new folder's ID from the result."""
    _named(name)  # Refused before the main folder is read.
    main_folder = None
    if parent_id is not None:
        checked_id(parent_id, _FOLDER)
        main_folder = main_folder_id(submit, asked_by)
    return submit(create_folder_call(parent_id, name, main_folder, asked_by))


def create_folder_call(
    parent_id: str | None, name: str, main_folder: str | None, asked_by: Asker
) -> Call:
    """`main_folder` is the ID of his main Contacts folder, which may be None where `parent_id` is.
    A folder inside it is made at the top. Raises `NotFoundOrInvalid` for what cannot be a folder's
    ID, and for a blank name."""
    inputs: dict[str, object] = {"body": {"displayName": _named(name)}}
    tool = "create-contact-folder"
    if parent_id is not None and checked_id(parent_id, _FOLDER) != main_folder:
        tool = "create-contact-child-folder"
        inputs["contactFolderId"] = parent_id
    return Call(Command.of_inputs(Route.SOFTERIA, tool, inputs), asked_by)


def folder_made_in(answer: str) -> ItemVersion:
    """The new folder, as Graph's answer names it. Raises `OutcomeUnknown` where it names none."""
    return made_in(answer, "folder")


def folder_made(result: Result) -> ItemVersion:
    """The new folder, as Graph's answer names it, or the one the same request made before."""
    return made(result, "folder")


def _not_main(folder_id: str, main_folder: str, why: str) -> str:
    """`folder_id`, where it is a folder's ID and not his main Contacts folder, by its ID or by its
    well-known name."""
    if (
        checked_id(folder_id, _FOLDER) == main_folder
        or folder_id.casefold() == "contacts"
    ):
        raise NotFoundOrInvalid(why)
    return folder_id


# K10, a new name for a contact folder


def rename_folder(submit: Submit, folder_id: str, name: str, asked_by: Asker) -> Result:
    """Names the folder with the ID `folder_id` `name`. Reads his main folder's ID first, and
    refuses that folder before any change (contacts spec R-428)."""
    checked_id(folder_id, _FOLDER)
    _named(name)  # Refused before the main folder is read.
    main_folder = main_folder_id(submit, asked_by)
    return submit(rename_folder_call(folder_id, name, main_folder, asked_by))


def rename_folder_call(
    folder_id: str, name: str, main_folder: str, asked_by: Asker
) -> Call:
    """Raises `NotFoundOrInvalid` for his main Contacts folder, whose ID is `main_folder`, because
    Graph refuses to rename it (`action-facts.A39`), for what cannot be a folder's ID, and for a
    blank name."""
    why = "his main Contacts folder cannot be renamed, because Microsoft refuses to rename it"
    inputs = {
        "contactFolderId": _not_main(folder_id, main_folder, why),
        "body": {"displayName": _named(name)},
    }
    return Call(
        Command.of_inputs(Route.SOFTERIA, "update-contact-folder", inputs),
        asked_by,
        items=(ItemVersion(folder_id),),
    )


def folder_renamed_in(answer: str) -> ItemVersion:
    """The renamed folder, as Graph's answer names it. Raises `OutcomeUnknown` where it names
    none."""
    return made_in(answer, "folder")


# K11, the delete of a contact folder


def delete_folder(
    submit: Submit, folder_id: str, asked_by: Asker, *, holds: FolderHolds | None = None
) -> Result:
    """Deletes the folder with the ID `folder_id`, which puts it in Deleted Items with its contacts
    and subfolders (`action-facts.A38`). Reads his main folder's ID first, and refuses that folder
    before any change (contacts spec R-407). `holds` is what `count_folder` counted in it, which
    the approval names; without it the gate builds no prompt, so nothing is deleted."""
    checked_id(folder_id, _FOLDER)
    main_folder = main_folder_id(submit, asked_by)
    return submit(delete_folder_call(folder_id, main_folder, asked_by, holds=holds))


def delete_folder_call(
    folder_id: str,
    main_folder: str,
    asked_by: Asker,
    *,
    holds: FolderHolds | None = None,
) -> Call:
    """Raises `NotFoundOrInvalid` for his main Contacts folder, whose ID is `main_folder`, because
    his mailbox keeps it (contacts spec R-407), and for what cannot be a folder's ID."""
    why = "his main Contacts folder is not deleted, because his mailbox keeps it"
    inputs = {"contactFolderId": _not_main(folder_id, main_folder, why)}
    return Call(
        Command.of_inputs(Route.SOFTERIA, "delete-contact-folder", inputs),
        asked_by,
        items=(ItemVersion(folder_id),),
        folder_holds=holds,
    )
