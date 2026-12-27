"""The filing primitives, Mail 19, 21 and 22 (Stevens project,
`docs/areas/assistant/areas/mail/areas/filing/design/mail-filing.md`, "Interface" and "Pieces"):
one function per action, each with a function that builds its `Call`, with the program and command
its row of "Pieces" gives. The primitive hands that call to `submit` and reads the moved message's
new ID from the answer. None decides whether he is asked, which `writes` and `gate` do; a move by a
folder's ID carries the reads of Deleted Items', Junk Email's, the Outbox's and msgfolderroot's IDs
before it, and of each folder from the destination up, from which `writes` tells whether the
destination sits under msgfolderroot through none of the first three (`writes.md`, "Pieces", the
effect table); a message moved to the Outbox may be sent, so a move into or under it stays gated. `read_place`
finds those folders by the same reads, for the builder of the call.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, replace

from stevens_assistant.calls import Asker, Call, ItemVersion
from stevens_assistant.m365.errors import NotFoundOrInvalid, OutcomeUnknown, ProgramFailed
from stevens_assistant.mail.primitives import Submit
from stevens_assistant.writes import Done, Result
from stevens_assistant.writes.effects import (
    FOLDER_READS,
    MOST_FOLDERS_UP,
    WELL_KNOWN_FOLDERS,
    is_folder_id,
    is_graph_id,
    move_command,
    move_reads,
    place_read,
)

_NOT_MOVES_DESTINATION = frozenset({"deleteditems", "junkemail"})
"""Deleted Items and Junk Email by their well-known names, which mgraphctl takes in any case. A move
into either is an action of its own, Mail 22 or Mail 54."""

# Mail 19, a move to a folder


def move(submit: Submit, message_id: str, folder_id: str, asked_by: Asker) -> Result:
    """Moves the message with the ID `message_id` to the folder with the ID `folder_id`. For a
    folder's ID, the folders above it are read first (`read_place`), so that the call carries the
    reads `writes` judges it by."""
    call = move_call(message_id, folder_id, asked_by)  # Refuses what is no ID before any read.
    if is_folder_id(folder_id):
        above = read_place(submit, folder_id, asked_by).above
        call = move_call(message_id, folder_id, asked_by, above)
    return _with_new_id(submit(call))


def move_call(
    message_id: str, folder_id: str, asked_by: Asker, above: Sequence[str] = ()
) -> Call:
    """Raises `NotFoundOrInvalid` for Deleted Items and Junk Email by their well-known names, and
    for a folder in `above` that is not an ID. A move by a folder's ID reads before it the four
    folders' IDs and where the folder and each folder in `above` sit (`writes.effects.move_reads`),
    since the folder may be Deleted Items, Junk Email or the Outbox, or under one of them; `above` is the folders
    over it, its parent first, as `read_place` found them. A call built without them is gated unless
    the folder is straight under msgfolderroot."""
    _check_folder(folder_id)
    if folder_id.lower() in _NOT_MOVES_DESTINATION:
        raise NotFoundOrInvalid("a move does not put a message in Deleted Items or Junk Email")
    if any(not is_graph_id(folder) or folder.startswith("-") for folder in above):
        raise NotFoundOrInvalid("this is not the ID of a folder")
    call = _mail_move(message_id, folder_id, asked_by)
    if not is_folder_id(folder_id):
        if above:
            raise NotFoundOrInvalid("a folder named by Graph's well-known name has no folders read")
        return call
    return replace(call, before=move_reads(folder_id, above))


# Where a folder sits, for a move by its ID

DELETED_ITEMS = "deleteditems"
JUNK_EMAIL = "junkemail"
MSGFOLDERROOT = "msgfolderroot"
"""Graph's well-known names, as `FolderPlace.within` gives them."""


@dataclass(frozen=True)
class FolderPlace:
    """Where a folder sits, as the reads before a move to it answered them (`move_reads`)."""

    deleted_items: str
    junk_email: str
    """Deleted Items' and Junk Email's IDs, as Graph gives them without `Prefer:`."""
    above: tuple[str, ...]
    """The IDs of the folders over it that were read, its parent first."""
    within: str | None
    """`DELETED_ITEMS` or `JUNK_EMAIL` where the folder is that folder or under it,
    `MSGFOLDERROOT` where its chain reaches msgfolderroot through neither, the Outbox or a folder
    under it included, which `writes` gates by the same reads, and None where the chain
    reaches no folder of these within `MOST_FOLDERS_UP` folders, as Recoverable Items' does."""
    answers: tuple[str, ...]
    """The answer to each read of `move_reads(folder, above)`, in order."""


def read_place(submit: Submit, folder_id: str, asked_by: Asker) -> FolderPlace:
    """Reads, through `submit`, the four folders' IDs of `FOLDER_READS` and then the folder with the ID `folder_id`
    and each folder above it, until one is Deleted Items or Junk Email, one's parent is
    msgfolderroot, one has no parent other than itself, or `MOST_FOLDERS_UP` are read. Raises the
    read's error where a read fails, and `ProgramFailed` where an answer is not the folder Graph
    documents, since an empty ID would match no folder and so let a move into either through."""
    answers = [_read(submit, Call(command, asked_by)) for command in FOLDER_READS]
    deleted_items, junk_email, _, root = (_folder_id_in(answer) for answer in answers)
    barred = {deleted_items.casefold(): DELETED_ITEMS, junk_email.casefold(): JUNK_EMAIL}
    above: list[str] = []
    within: str | None = None
    folder = folder_id
    while True:
        answer = _read(submit, Call(place_read(folder), asked_by))
        answers.append(answer)
        identity, parent = _place_in(answer)
        if identity.casefold() in barred:
            within = barred[identity.casefold()]
            break
        if parent == root:
            within = MSGFOLDERROOT
            break
        if not parent or parent == identity or len(above) + 1 >= MOST_FOLDERS_UP:
            break
        if not is_graph_id(parent) or parent.startswith("-"):
            raise ProgramFailed("mgraphctl's answer gives the folder's parent no ID")
        above.append(parent)
        folder = parent
    return FolderPlace(deleted_items, junk_email, tuple(above), within, tuple(answers))


def _read(submit: Submit, call: Call) -> str:
    """The answer to a read, which `submit` always makes at once."""
    result = submit(call)
    if not isinstance(result, Done):
        raise TypeError(f"a read was answered with {type(result).__name__}")
    return result.answer


def _folder_id_in(answer: str) -> str:
    try:
        folder = json.loads(answer)
    except (ValueError, RecursionError):
        folder = None
    match folder:
        case {"id": str(identity)} if identity:
            return identity
        case _:
            raise ProgramFailed("mgraphctl's answer does not give the folder's ID")


def _place_in(answer: str) -> tuple[str, str]:
    """The folder's ID and its parent's; a parent missing or null is given as empty, as the top of
    the mailbox may answer."""
    try:
        folder = json.loads(answer)
    except (ValueError, RecursionError):
        folder = None
    match folder:
        case {"id": str(identity)} if identity:
            parent = folder.get("parentFolderId")
            if parent is None:
                return identity, ""
            if not isinstance(parent, str):
                raise ProgramFailed("mgraphctl's answer gives the folder's parent no ID")
            return identity, parent
        case _:
            raise ProgramFailed("mgraphctl's answer does not give the folder's ID")


# Mail 21, archive


def archive(submit: Submit, message_id: str, asked_by: Asker) -> Result:
    """Moves the message with the ID `message_id` to his Archive folder, which is not his archive
    mailbox."""
    return _with_new_id(submit(archive_call(message_id, asked_by)))


def archive_call(message_id: str, asked_by: Asker) -> Call:
    return _mail_move(message_id, "archive", asked_by)


# Mail 22, delete


def delete(submit: Submit, message_id: str, asked_by: Asker) -> Result:
    """Moves the message with the ID `message_id`, one that is not a draft, to Deleted Items, so
    that it stays restorable (approvals spec R-96). It does not check that it is no draft."""
    return _with_new_id(submit(delete_call(message_id, asked_by)))


def delete_call(message_id: str, asked_by: Asker) -> Call:
    return _mail_move(message_id, "deleteditems", asked_by)


# What the moves share


def moved_message_in(answer: str) -> ItemVersion:
    """The moved message by the ID the answer to the move gives, its immutable ID, from the message
    as Graph answered the move. Raises `OutcomeUnknown` where the answer names none, as `draft_made`
    does for a draft, because the move has likely been made and the message is then under an ID no
    one was told."""
    try:
        message = json.loads(answer)
    except (ValueError, RecursionError):
        message = None
    match message:
        case {"id": str(item), "changeKey": str(version)} if item:
            return ItemVersion(item, version)
        case {"id": str(item)} if item and "changeKey" not in message:
            return ItemVersion(item)
        case _:
            raise OutcomeUnknown("mgraphctl did not say which message it moved")


def _with_new_id(result: Result) -> Result:
    """The result of a move that was made, naming the moved message; any other result as it is."""
    if not isinstance(result, Done):
        return result
    return replace(result, items=(moved_message_in(result.answer),))


def _check_folder(folder: str) -> None:
    """Refuses what cannot be a folder's ID before any call. A leading dash is refused too, because
    mgraphctl would read such an argument as one of its options, and so is a value mgraphctl would
    look up as a display name, under 40 characters and no well-known name (`mgraphctl.G19`), since
    the filing primitives take IDs, never display names."""
    if not is_folder_id(folder) and folder.lower() not in WELL_KNOWN_FOLDERS:
        raise NotFoundOrInvalid("this is not the ID of a folder")


def _mail_move(message: str, folder: str, asked_by: Asker) -> Call:
    """The move by `api` with the header that asks for immutable IDs (`move_command`), so that the
    answer names the moved message as the take-in reads it (records R-66, R-161)."""
    if not is_graph_id(message) or message.startswith("-"):
        raise NotFoundOrInvalid("this is not the ID of a message")
    return Call(
        move_command(message, folder),
        asked_by,
        items=(ItemVersion(message),),
    )
