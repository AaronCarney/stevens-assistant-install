"""Mail's reads for taking in his account (Stevens project,
`docs/areas/records/design/take-in.md`, "Data", "Order of steps" and "Pieces")."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import cast

from stevens_assistant.arrivals import check_sender, from_fields, visible_name
from stevens_assistant.records import IMMUTABLE_ID
from stevens_assistant.chains.take_in_account.types import (
    ChangeFound,
    ItemKind,
    Marks,
    Reads,
    Source,
    SourceRead,
    same_arrival,
)
from stevens_assistant.mail.primitives import Header, ListedMessage, name_of
from stevens_assistant.mail.primitives.changes import FolderListChanges, MessageChange
from stevens_assistant.records.happenings import (
    AddressKind,
    Field,
    Happened,
    Happening,
    Part,
    PersonOnItem,
)
from stevens_assistant.records.lookups import Unreadable

_FOLDER_LIST_READER = "delta:mail:folders"


def _folder_reader(folder: str) -> str:
    """The name of the reader of one folder's messages, under which its mark is kept."""
    return f"delta:mail:folder:{folder}"


def _folders(read: FolderListChanges) -> tuple[str, ...]:
    """The IDs of the folders in a read of the whole list, where a folder's last entry says whether
    it is still there."""
    removed = {change.folder: change.removed for change in read.changes}
    return tuple(folder for folder, gone in removed.items() if not gone)


def read_whole(reads: Reads, found: datetime) -> SourceRead:
    """Every message in all his folders, each as an arrival (records R-69)."""
    folders = reads.folder_list_changes(None)
    where: dict[str, tuple[str, MessageChange]] = {}
    marks = {_FOLDER_LIST_READER: folders.mark}
    whole: dict[str, frozenset[str]] = {}
    for folder in _folders(folders):
        read = reads.folder_changes(folder, None)
        marks[_folder_reader(folder)] = read.mark
        here: dict[str, MessageChange] = {}
        for change in read.changes:
            if change.removed:
                here.pop(change.message, None)
            else:
                here[change.message] = change
        whole[folder] = frozenset(here)
        where.update((message, (folder, change)) for message, change in here.items())
    listed = {message.item.item: message for message in reads.list_messages()}
    sent = reads.sent_items_folder()
    own = _own(reads)
    # A message only Mail 1 gives arrived after its folder was read, so its folder is not known
    # here; the delta from the mark kept for that folder gives it.
    happenings = tuple(
        _listed_happening(listed[message], folder, sent, found, own)
        if message in listed
        else _change_happening(change, folder, sent, found, own)
        for message, (folder, change) in where.items()
    )
    return SourceRead(happenings, marks, whole)


def read_since(reads: Reads, marks: Marks, found: datetime) -> SourceRead:
    """What changed in his mail since each reader's kept mark (records R-70)."""
    changed = reads.folder_list_changes(marks.mark(_FOLDER_LIST_READER))
    # The changes name only the folders that changed, and mail arrives in folders that did not, so
    # the folders to read come from the whole list.
    folders = changed if changed.full else reads.folder_list_changes(None)
    kept = {_FOLDER_LIST_READER: changed.mark}
    there = _folders(folders)
    # A folder that left the list is taken as read whole and empty, so that the chain writes the
    # messages held in it as removed. One deleted while the list's mark was refused is named by
    # neither read, so the whole list is handed on as `every_folder`.
    gone = {change.folder for change in changed.changes if change.removed} - set(there)
    whole: dict[str, frozenset[str]] = dict.fromkeys(gone, frozenset[str]())
    entries: list[tuple[str, bool, MessageChange]] = []
    # A list read whole was given no mark it could use, so what left the folders cannot be dated.
    lost = changed.full
    from_no_mark: set[str] = set()
    for folder in there:
        reader = _folder_reader(folder)
        mark = marks.mark(reader)
        read = reads.folder_changes(folder, mark)
        kept[reader] = read.mark
        if read.full:
            # With no mark the folder is new since the last pass and nothing is lost, unless the
            # records hold items in it, which the chain asks.
            if mark is None:
                from_no_mark.add(folder)
            else:
                lost = True
            whole[folder] = frozenset(
                change.message for change in read.changes if not change.removed
            )
        entries += [(folder, read.full, change) for change in read.changes]
    happenings = _since_happenings(
        entries,
        whole,
        reads.sent_items_folder(),
        found,
        _own(reads),
        reads.arrival_time,
    )
    every_folder = frozenset(there) if changed.full else None
    return SourceRead(
        happenings,
        kept,
        whole,
        every_folder=every_folder,
        lost=lost,
        dated_by=tuple(kept),
        from_no_mark=frozenset(from_no_mark),
        folder_marks=_folder_reader(""),
    )


def from_change(
    reads: Reads, change: ChangeFound, found: datetime
) -> tuple[Happening, ...]:
    """The happening for one entry of the delta query, read in the folder `change` names."""
    entry = cast(MessageChange, change.change)
    folder = cast(str, change.folder)
    if entry.removed:
        return (_removal(entry, folder, found),)
    # The same test as in `read_since`: only an entry for a message new to the folder carries the
    # time received.
    arrived = entry.received is not None
    happened = _new(folder, reads.sent_items_folder()) if arrived else Happened.CHANGED
    if entry.subject is not None and (entry.sender is not None or _names_all(entry)):
        fields = _change_fields(entry)
        people = _entry_people(entry, arrived)
        time = _entry_time(entry, happened)
    else:
        message = reads.read_message(entry.message)
        fields = _fields(
            message.subject,
            message.read,
            message.has_attachments,
            message.internet_message_id,
        )
        # Mail 5 reads the conversation too (records R-67).
        if message.conversation is not None:
            fields["conversation"] = message.conversation
        people = _people(message.sender, message.to + message.cc, message.names)
        # A change has no time of its own here, and Mail 5 does not read `sentDateTime`, so a sent
        # message stands at the time received only where its entry gave no time sent.
        time = message.received if arrived else None
    sender = entry.sender if entry.sender is not None else _read_sender(people)
    unverified, marked = (
        _unverified(happened, entry.headers, sender, _own(reads))
        if arrived
        else (False, False)
    )
    return (
        _happening(
            entry.message,
            happened,
            time,
            found,
            location=folder,
            fields=fields,
            people=people,
            unverified=unverified,
            marked=marked,
        ),
    )


def _read_sender(people: tuple[PersonOnItem, ...]) -> str | None:
    return next((one.address for one in people if one.part is Part.SENDER), None)


def _since_happenings(
    entries: list[tuple[str, bool, MessageChange]],
    whole: dict[str, frozenset[str]],
    sent: str,
    found: datetime,
    own: _Own,
    arrival_time: Callable[[str], datetime | None | Unreadable],
) -> tuple[Happening, ...]:
    """The happenings for the entries of one read, each given with its folder and whether that
    folder was read whole. A removal and an arrival with one internet message ID are one move where
    `arrival_time` gives the removed message the arrival's time received (records Q-193), and
    `whole` gains the first ID where the move is into a folder read whole, so that the chain does
    not take that item as removed. Such a move names no work: the product's move keeps the
    message's immutable ID, so it is never paired across two (records R-161, R-66). Any other
    arrival is written as new and checked."""
    # A moved message gets a new ID, so the move is written on the ID the record already holds.
    left = {
        change.internet_message_id: change.message
        for _, _, change in entries
        if change.removed and change.internet_message_id is not None
    }
    moved: set[str] = set()
    happenings: list[Happening | tuple[str, MessageChange]] = []
    for folder, full, change in entries:
        if change.removed:
            happenings.append((folder, change))
        # An entry for a message new to the folder carries the time received, and one for a known
        # message leaves out what did not change, that time among it.
        elif full or change.received is not None:
            key = change.internet_message_id
            first = None if key is None else left.get(key)
            if first is None or not same_arrival(arrival_time(first), change.received):
                happenings.append(_change_happening(change, folder, sent, found, own))
                continue
            del left[cast(str, key)]
            moved.add(first)
            if folder in whole:
                whole[folder] |= {first}
            happenings.append(
                _happening(
                    first,
                    Happened.MOVED,
                    None,
                    found,
                    location=folder,
                )
            )
        elif fields := _change_fields(change):
            happenings.append(
                _happening(
                    change.message,
                    Happened.CHANGED,
                    None,
                    found,
                    location=folder,
                    fields=fields,
                    people=_entry_people(change, arrived=False),
                )
            )
    # A removal is written only once every arrival has had the chance to pair with it.
    return tuple(
        _removal(one[1], one[0], found) if isinstance(one, tuple) else one
        for one in happenings
        if not (isinstance(one, tuple) and one[1].message in moved)
    )


def _listed_happening(
    message: ListedMessage, folder: str, sent: str, found: datetime, own: _Own
) -> Happening:
    happened = _new(folder, sent)
    unverified, marked = _unverified(happened, message.headers, message.sender, own)
    return _happening(
        message.item.item,
        happened,
        # A sent message's time is when it was sent, where Mail 1 gives it.
        (message.sent or message.received)
        if happened is Happened.SENT
        else message.received,
        found,
        location=folder,
        fields={
            **_fields(
                message.subject,
                message.read,
                message.has_attachments,
                message.internet_message_id,
            ),
            **({} if message.conversation is None else {"conversation": message.conversation}),
        },
        people=_people(message.sender, message.to + message.cc, message.names),
        unverified=unverified,
        marked=marked,
    )


@dataclass(frozen=True)
class _Own:
    """His own domains, for the sender check, and his own addresses, which name his sent copies."""

    domains: tuple[str, ...]
    addresses: frozenset[str]


def _own(reads: Reads) -> _Own:
    return _Own(
        reads.own_domains(), frozenset(address.lower() for address in reads.own_addresses())
    )


def _unverified(
    happened: Happened, headers: tuple[Header, ...] | None, sender: str | None, own: _Own
) -> tuple[bool, bool]:
    """Whether a message new to a folder has a sender R-91's check does not verify (extension 6a;
    arrivals R-119, R-121), and whether it is marked so where it is shown (R-120), as new_mail
    records it: mail from inside his organisation is unverified but not marked. A message read with
    no headers is not verified, and is marked, a draft among them. One in Sent Items is his own and
    is not checked: his sent copies carry no headers (T103), so checking them would mark everything
    he sent. Nor is one with no headers from his own address, his sent copy filed in another folder
    (the reviewer's M3): mail that came in from outside carries headers, so mail forged in his name
    is still checked, and a draft's entry gives no sender (T93), so a draft is still marked. Headers
    of None, from a read that did not ask for them, are a failed check: unverified and marked,
    whatever the sender (the reviewer's low 2 on `lane-f/new-mail-404`)."""
    if happened is Happened.SENT:
        return False, False
    if headers is None:
        return True, True
    if not headers and sender is not None and sender.lower() in own.addresses:
        return False, False
    pairs = [(header.name, header.value) for header in headers]
    check = check_sender(pairs, from_fields(pairs, sender), own.domains)
    return not check.verified, check.marked


def _fields(
    subject: str, read: bool, has_attachments: bool, internet_message_id: str | None
) -> dict[str, Field]:
    """The fields of a message a list or a read of it gives."""
    return {
        "subject": subject,
        "read": read,
        "has_attachments": has_attachments,
        "internet_message_id": internet_message_id,
    }


def _change_happening(
    change: MessageChange, folder: str, sent: str, found: datetime, own: _Own
) -> Happening:
    """The arrival of a message as its delta entry gives it."""
    happened = _new(folder, sent)
    unverified, marked = _unverified(happened, change.headers, change.sender, own)
    return _happening(
        change.message,
        happened,
        _entry_time(change, happened),
        found,
        location=folder,
        fields=_change_fields(change),
        people=_entry_people(change, arrived=True),
        unverified=unverified,
        marked=marked,
    )


def _entry_people(change: MessageChange, arrived: bool) -> tuple[PersonOnItem, ...]:
    """The people a delta entry names: everyone, where it gives both recipient lists, with the
    sender where it gives one; a draft's entry has no `from` (T93). Otherwise an arrival names whom
    the entry gives, and a change to a known message names no one, since an entry may leave out
    what did not change, and the records do not compare a read that names no one with the people
    they hold."""
    if _names_all(change):
        return _people(change.sender, (change.to or ()) + (change.cc or ()), change.names)
    return _people(change.sender, change.to or (), change.names) if arrived else ()


def _names_all(change: MessageChange) -> bool:
    """Whether the entry gives both recipient lists, and so everyone on the message."""
    return change.to is not None and change.cc is not None


def _entry_time(change: MessageChange, happened: Happened) -> datetime | None:
    """A message new to a folder stands at the time sent where it was sent and the entry gives
    that time, and otherwise at the time received."""
    if happened is Happened.SENT and change.sent is not None:
        return change.sent
    return change.received


def _change_fields(change: MessageChange) -> dict[str, Field]:
    """The fields a delta entry carries; Graph may leave out what did not change."""
    fields = {
        "subject": change.subject,
        "read": change.read,
        "internet_message_id": change.internet_message_id,
        "conversation": change.conversation,
    }
    return {name: value for name, value in fields.items() if value is not None}


def _removal(change: MessageChange, folder: str, found: datetime) -> Happening:
    """A message that left `folder`. Graph gives no time for it, so it is written at the time
    found. The folder is named because the message keeps its immutable ID when it moves, so a
    removal from a folder the record no longer holds it in says nothing of it now (records
    R-66)."""
    return _happening(change.message, Happened.REMOVED, None, found, location=folder)


def _new(folder: str, sent: str) -> Happened:
    """What a message new to `folder` is taken in as, where `sent` is his Sent Items folder."""
    return Happened.SENT if folder == sent else Happened.ARRIVED


def _people(
    sender: str | None, recipients: tuple[str, ...], names: tuple[tuple[str, str], ...]
) -> tuple[PersonOnItem, ...]:
    """The sender and recipients, each with the display name the message gave it, where it gave
    one (`PersonOnItem.name`), after the character pass (`visible_name`)."""
    senders = (
        ()
        if sender is None
        else (
            PersonOnItem(
                sender, AddressKind.EMAIL, Part.SENDER, visible_name(name_of(names, sender))
            ),
        )
    )
    return senders + tuple(
        PersonOnItem(
            address, AddressKind.EMAIL, Part.RECIPIENT, visible_name(name_of(names, address))
        )
        for address in recipients
    )


def _happening(
    message: str,
    happened: Happened,
    time: datetime | None,
    found: datetime,
    *,
    location: str | None = None,
    fields: dict[str, Field] | None = None,
    people: tuple[PersonOnItem, ...] = (),
    unverified: bool = False,
    marked: bool = False,
    work: int | None = None,
) -> Happening:
    return Happening(
        kind=ItemKind.MESSAGE,
        identity_type=IMMUTABLE_ID,
        identity=message,
        happened=happened,
        time=time,
        found=found,
        source=Source.MAIL,
        location=location,
        fields=fields or {},
        people=people,
        unverified=unverified,
        marked=marked,
        work=work,
    )
