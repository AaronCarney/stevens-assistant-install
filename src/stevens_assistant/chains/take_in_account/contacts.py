"""The contacts part of `take_in_account`: reads his contacts and turns what a read gives into
happenings (Stevens project, `docs/areas/records/design/take-in.md`, "Data" and "Order of
steps")."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from stevens_assistant.chains.take_in_account.types import (
    ChangeFound,
    ItemKind,
    Marks,
    Reads,
    Source,
    SourceRead,
)
from stevens_assistant.contacts.primitives.reads import Contact, RemovedContact
from stevens_assistant.records import IMMUTABLE_ID
from stevens_assistant.records.happenings import (
    EMAIL_ADDRESSES,
    Field,
    Happened,
    Happening,
)

_FOLDER_MARK = "contacts:delta:folder:"
"""How the name of a folder's mark for the reader `delta` starts, before the folder's ID."""


class _Recorded:
    """The marks a read is given: it reads each from `held`, where there is one, and records what
    it is asked to keep, so that the chain keeps it only once the happenings are written."""

    def __init__(self, held: Marks | None) -> None:
        self._held = held
        self.kept: dict[str, str] = {}

    def mark(self, name: str) -> str | None:
        return None if self._held is None else self._held.mark(name)

    def keep(self, name: str, mark: str) -> None:
        self.kept[name] = mark


def read_whole(reads: Reads, found: datetime) -> SourceRead:
    """Every contact he has, each as created (records R-69)."""
    marks = _Recorded(None)
    answer = reads.contact_changes(marks)
    happenings = tuple(
        _happening(contact, Happened.CREATED, found) for contact in answer.contacts
    )
    return SourceRead(happenings, marks.kept, _whole(answer.contacts, marks.kept))


def read_since(reads: Reads, marks: Marks, found: datetime) -> SourceRead:
    """What changed in his contacts since the marks kept (records R-70). A removal names the folder
    it was removed from, so that the chain can tell a move from it."""
    recorded = _Recorded(marks)
    answer = reads.contact_changes(recorded)
    happenings = (
        *(_removal(gone, found) for gone in answer.removed_contacts),
        *(_happening(each, Happened.CHANGED, found) for each in answer.contacts),
    )
    whole = _whole(answer.contacts, recorded.kept) if answer.restarted else {}
    # A folder deleted while the link was expired is named by nothing, so a restarted read hands on
    # every folder it read.
    every_folder = frozenset(whole) if answer.restarted else None
    # A removed folder is taken as read whole and empty, so that the chain writes the contacts
    # held in it as removed.
    for folder in answer.removed_folders:
        whole.setdefault(folder.item, frozenset())
    return SourceRead(
        happenings,
        recorded.kept,
        whole,
        every_folder=every_folder,
        lost=answer.restarted,
        dated_by=tuple(recorded.kept),
        folder_marks=_FOLDER_MARK,
    )


def from_change(
    reads: Reads, found_change: ChangeFound, found: datetime
) -> tuple[Happening, ...]:
    """The happening for one entry the delta query gave, which holds all it needs, so nothing is
    read."""
    change = found_change.change
    match change:
        case Contact():
            return (_happening(change, Happened.CHANGED, found),)
        case RemovedContact():
            return (_removal(change, found),)
        case _:
            raise TypeError(f"not an entry of contacts' delta: {type(change).__name__}")


def _removal(gone: RemovedContact, found: datetime) -> Happening:
    return Happening(
        kind=ItemKind.CONTACT,
        identity_type=IMMUTABLE_ID,
        identity=gone.item,
        happened=Happened.REMOVED,
        time=None,
        found=found,
        source=Source.CONTACTS,
        location=gone.folder,
    )


def _whole(
    contacts: tuple[Contact, ...], kept: Mapping[str, str]
) -> dict[str, frozenset[str]]:
    """The identities a read from no mark found in each folder. The read keeps a mark for each
    folder it reads, so a folder that now holds no contact is listed too."""
    found: dict[str, set[str]] = {
        name.removeprefix(_FOLDER_MARK): set()
        for name in kept
        if name.startswith(_FOLDER_MARK)
    }
    for contact in contacts:
        found.setdefault(contact.folder, set()).add(contact.item.item)
    return {folder: frozenset(identities) for folder, identities in found.items()}


def _happening(contact: Contact, happened: Happened, found: datetime) -> Happening:
    """A contact's happening holds its name, firm and email addresses and nothing else of it, so
    that no note reaches the records (CH-14). The records give the addresses to the contact's
    person (lookups R-73). A change holds only those of the three that Graph gave with it, so that
    one left out is not recorded as emptied; `whole` is looked at for which were given."""
    values: dict[str, tuple[str, Field]] = {
        "displayName": ("display_name", contact.display_name or None),
        "companyName": ("firm", contact.company),
        "emailAddresses": (
            EMAIL_ADDRESSES,
            tuple(email.address for email in contact.emails),
        ),
    }
    fields = {
        name: value
        for given, (name, value) in values.items()
        if happened is Happened.CREATED or given in contact.whole
    }
    return Happening(
        kind=ItemKind.CONTACT,
        identity_type=IMMUTABLE_ID,
        identity=contact.item.item,
        happened=happened,
        time=None,
        found=found,
        source=Source.CONTACTS,
        location=contact.folder,
        fields=fields,
    )
