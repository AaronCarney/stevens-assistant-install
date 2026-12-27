"""`changes_since` (Stevens project, `docs/areas/assistant/areas/contacts/design/contacts.md`,
"Pieces" and "Data"): what has changed among his contacts and contact folders since a reader last
looked (R-408).

A reader has one mark, a delta link, for each folder's contacts and one for the folder list. Where
they are kept is the caller's: it passes a `ReaderMarks`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Protocol

from stevens_assistant.calls import Asker
from stevens_assistant.contacts.operations.folders import folder_tree
from stevens_assistant.contacts.primitives import (
    ChangesExpired,
    Submit,
    folder_changes,
    folder_list_changes,
)
from stevens_assistant.contacts.primitives.reads import (
    Contact,
    Folder,
    RemovedContact,
    RemovedFolder,
)


class ReaderMarks(Protocol):
    """The marks of the readers of changes, the records store's `reader_marks`. A name says whose
    mark it is and over what."""

    def mark(self, name: str) -> str | None:
        """The mark last kept under `name`, or None where none was."""
        ...

    def keep(self, name: str, mark: str) -> None:
        """Keeps `mark` under `name`, in place of the one before."""
        ...


@dataclass(frozen=True)
class Changes:
    """What changed, new items included, and what was removed. `restarted` says that a mark had
    expired, so `contacts` and `folders` are everything he has, and what was removed since the last
    look is not named."""

    contacts: tuple[Contact, ...]
    removed_contacts: tuple[RemovedContact, ...]
    folders: tuple[Folder, ...]
    removed_folders: tuple[RemovedFolder, ...]
    restarted: bool


def changes_since(
    submit: Submit, reader: str, marks: ReaderMarks, asked_by: Asker
) -> Changes:
    """The changes since `reader` last looked: a piece of work, or "him" for all his own requests
    (R-408). With no mark, everything. Where Graph no longer takes a mark, the reader starts again
    from a full read. Marks are kept only once every read has succeeded."""
    changes, keep = look_for_changes(submit, reader, marks, asked_by)
    keep()
    return changes


def look_for_changes(
    submit: Submit, reader: str, marks: ReaderMarks, asked_by: Asker
) -> tuple[Changes, Callable[[], None]]:
    """`changes_since`, but the new marks are kept only when the caller runs the step it returns,
    such as once the changes have been given to him (K12), so that changes he was never given are
    found again by the next look."""
    try:
        return _look(submit, reader, marks, asked_by, restarted=False)
    except ChangesExpired:
        return _look(submit, reader, marks, asked_by, restarted=True)


def _look(
    submit: Submit,
    reader: str,
    marks: ReaderMarks,
    asked_by: Asker,
    *,
    restarted: bool,
) -> tuple[Changes, Callable[[], None]]:
    """One look, and the step that keeps its marks. A restarted one takes no mark."""

    def mark(name: str) -> str | None:
        return None if restarted else marks.mark(name)

    tree = folder_tree(submit, asked_by)
    list_name = f"contacts:{reader}:folders"
    folder_list = folder_list_changes(submit, mark(list_name), asked_by)
    newer = {list_name: folder_list.token}
    contacts: list[Contact] = []
    removed: list[RemovedContact] = []
    for folder in tree.ids:
        name = f"contacts:{reader}:folder:{folder}"
        changed = folder_changes(submit, folder, mark(name), asked_by)
        contacts += changed.changed
        removed += changed.removed
        newer[name] = changed.token
    # A change of a folder may come without its name or parent, which the tree has.
    held = {folder.item: folder for folder in tree.folders}
    changes = Changes(
        tuple(contacts),
        tuple(removed),
        tuple(held.get(folder.item, folder) for folder in folder_list.changed),
        folder_list.removed,
        restarted,
    )
    return changes, partial(_keep, marks, newer)


def _keep(marks: ReaderMarks, newer: dict[str, str]) -> None:
    for name, token in newer.items():
        marks.keep(name, token)
