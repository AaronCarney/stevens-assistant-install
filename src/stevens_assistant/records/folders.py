"""His mail folders by Graph's well-known names, in a lookup or count (meta's note of 2026-12-24
12:56, from rehearsal run 3). The records hold a message's folder by its Graph ID, so a query that
names a folder as inbox is given the ID before it runs, and an answer shows each ID that has a
well-known name by that name. Both edges that take a query, the tools and the dashboard's lookups
view, use this module, since no edge imports another.

The IDs come from the core, which reads a folder's ID from his account by its name only when a
query names that folder, and keeps it (`core.WellKnownFolders`). An answer shows only the IDs
already held, so a query that names no well-known folder reads nothing of his account and runs on
the records alone (lookups CH-15; reviewer-2's review of 8313a1e2, item 1).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Protocol

from stevens_assistant.records.answers import Folders
from stevens_assistant.records.lookups import Exact, Matching, Query

WELL_KNOWN_FOLDERS = ("inbox", "sentitems", "drafts", "deleteditems", "junkemail", "archive")
"""The well-known names taken for the field folder, in any letter case, as Graph takes them."""

FOLDER_NAMES = (
    "The field folder takes a folder's ID or Graph's well-known name for it:"
    f" {', '.join(WELL_KNOWN_FOLDERS[:-1])} or {WELL_KNOWN_FOLDERS[-1]}."
)
"""What a query's field description tells the model or the form of the names."""


class FolderIds(Protocol):
    """The IDs of his well-known folders, by name."""

    def held(self) -> Mapping[str, str]:
        """The IDs already read, reading nothing."""
        ...

    def read(self, name: str) -> str | None:
        """The folder's ID, read from his account where it is not yet held; None where it could
        not be read."""
        ...


class NoFolderIds:
    """For a caller with no account: it holds no ID and reads none."""

    def held(self) -> Mapping[str, str]:
        return {}

    def read(self, name: str) -> str | None:
        return None


@dataclass(frozen=True)
class FolderUnread:
    """A query named a well-known folder whose ID could not be read, so it was not run: on the name
    it would find nothing, which reads as an empty folder."""

    name: str

    @property
    def why(self) -> str:
        return (
            f"The ID of his folder {self.name} could not be read from his account, so nothing was"
            " looked up. Try again later."
        )


def folders_by_id(query: Query, ids: FolderIds) -> Query | FolderUnread:
    """The query with each folder it names by a well-known name, exactly or as its words, named by
    the folder's ID. Every other filter is left as it is."""
    fields: list[Exact | Matching] = []
    for wanted in query.fields:
        named = wanted.value if isinstance(wanted, Exact) else wanted.text
        name = named.strip().lower() if isinstance(named, str) else None
        if wanted.field != "folder" or name not in WELL_KNOWN_FOLDERS:
            fields.append(wanted)
            continue
        folder = ids.read(name)
        if folder is None:
            return FolderUnread(name)
        fields.append(Exact("folder", folder))
    return replace(query, fields=tuple(fields))


def folder_names(ids: FolderIds) -> Folders:
    """Each held folder's well-known name by its ID, for an answer's text."""
    return {folder: name for name, folder in ids.held().items()}
