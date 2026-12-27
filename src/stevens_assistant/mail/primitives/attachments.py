"""The attachment reads of the mail primitives, Mail 8, 9 and 10 (Stevens project,
`docs/areas/assistant/areas/mail/design/mail.md`; mail spec R-308 to R-310).

Each builds its calls, hands them to `submit` and reads the answers. `download_attachment` has
mgraphctl save the file, only to a free name of the working folder it is given, as C22 does (assistant
CH-17; CH-112; mail decisions of 2026-12-22, part 4).
"""

from __future__ import annotations

import json
import ntpath
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any, Literal

from stevens_assistant.calls import Asker, Call, Command, Route
from stevens_assistant.gate import Waiting
from stevens_assistant.m365.errors import NotFoundOrInvalid, ProgramFailed
from stevens_assistant.mail.primitives import Submit
from stevens_assistant.workfolder import Refused, WorkFolder, safe_characters
from stevens_assistant.writes import AlreadyDone, Done, Result
from stevens_assistant.writes.effects import SAVED_ENDINGS, is_graph_id

type Kind = Literal["file", "item", "link"]

_KINDS: dict[str, Kind] = {
    "#microsoft.graph.fileAttachment": "file",
    "#microsoft.graph.itemAttachment": "item",
    "#microsoft.graph.referenceAttachment": "link",
}

_NOT_AN_ANSWER = (ValueError, LookupError, TypeError, AttributeError, RecursionError)


@dataclass(frozen=True)
class MessageAttachment:
    """One attachment of a message, without its content. A `file` is a file, an `item` an attached
    message or other Outlook item, and a `link` a file kept elsewhere."""

    id: str
    name: str
    kind: Kind
    content_type: str | None
    size: int
    inline: bool


# Mail 8, a message's attachments


def list_attachments(
    submit: Submit, message: str, asked_by: Asker
) -> tuple[MessageAttachment, ...]:
    """Every attachment of the message with the ID `message`, inline images included."""
    return attachments_in(_read(submit, list_attachments_call(message, asked_by)))


def list_attachments_call(message: str, asked_by: Asker) -> Call:
    _checked(message, "a message")
    # mgraphctl takes the ID as an argument of its own, where a leading dash would be an option.
    if message.startswith("-"):
        raise NotFoundOrInvalid("this is not the ID of a message")
    return Call(Command(Route.MGRAPHCTL, "mail attachments", (message, "--json")), asked_by)


def attachments_in(answer: str) -> tuple[MessageAttachment, ...]:
    """Raises `ProgramFailed` where the answer is no list of attachments, or not the whole of one."""
    try:
        listed: Any = json.loads(answer)
        if listed["truncated"]:
            raise ProgramFailed("mgraphctl's list of the attachments is not whole")
        return tuple(_attachment(attachment) for attachment in listed["items"])
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed("mgraphctl's answer is not a list of attachments") from error


# Mail 9, one attachment's details

_DETAILS = "name,contentType,size,isInline"


def get_attachment(
    submit: Submit, message: str, attachment: str, asked_by: Asker
) -> MessageAttachment:
    """The details of one attachment of the message with the ID `message`, and none of its
    content."""
    return attachment_in(_read(submit, get_attachment_call(message, attachment, asked_by)))


def get_attachment_call(message: str, attachment: str, asked_by: Asker) -> Call:
    """By `api`, because `mail attachments` only lists them all. The `$select` leaves the content
    out."""
    path = _path(message, attachment)
    arguments = ("GET", path, "--query", f"$select={_DETAILS}", "--json")
    return Call(Command(Route.MGRAPHCTL, "api", arguments), asked_by)


def attachment_in(answer: str) -> MessageAttachment:
    try:
        return _attachment(json.loads(answer))
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed("mgraphctl's answer is not an attachment") from error


# Mail 10, an attachment saved into the working folder


@dataclass(frozen=True)
class Link:
    """The address of an attachment that is a link, which holds no content to save."""

    url: str


@dataclass(frozen=True)
class SavedBefore:
    """A save of the attachment made before under the same request: the file it wrote, and the write
    module's answer, whose entry says when, as C22's `SavedBefore`."""

    path: Path
    done: AlreadyDone


def download_attachment(
    submit: Submit, message: str, attachment: str, folder: WorkFolder, asked_by: Asker
) -> Path | Link | Waiting | SavedBefore:
    """Saves one attachment of the message with the ID `message` into the working folder and gives
    the file's path, or, for a link, saves nothing and gives its address (R-310).

    A file keeps the last part of the name its sender gave it. An attached item, whose name is its
    subject, keeps the whole of it and takes the ending its kind gives, `.eml` for a message, read
    with the item expanded as C22 reads it. Either name is made safe by `_safe_name` (CH-112), and
    numbered, as `agenda (2).pdf`, where the folder already holds it.

    Only the kinds C22 saves are saved (calendar design, the C22 bullet), because a session's
    programs run in the folder and Windows looks there first for a command. A file whose name, as it
    would be saved, has another ending is refused before the save; an item always takes one of the
    three endings. mgraphctl writes the file, so a save he approves later is made by `submit` with
    the same call. A document that can carry macros is saved only once he approves, so where the
    save is not made, what `submit` gave is returned and nothing is saved. Asked again under the
    same request once it was made, it gives `SavedBefore` with the first path, and nothing is saved
    or asked (effects-and-repeats C-24), as C22 does.

    A refusal does not repeat the attachment's name, which is the sender's text.
    """
    found = get_attachment(submit, message, attachment, asked_by)
    if found.kind == "link":
        return link_in(_read(submit, attachment_link_call(message, attachment, asked_by)))
    if found.kind == "item":
        ending = item_ending_in(_read(submit, item_kind_call(message, attachment, asked_by)))
        name = found.name if found.name.casefold().endswith(ending) else found.name + ending
        # A subject that is empty leaves the ending alone, which is no name.
        name = _safe_name(_NO_NAME + ending if name == ending else name)
    else:
        name = _safe_name(re.split(r"[/\\]", found.name)[-1])
        # Judged on the name the file would be saved under, which `_safe_name` may have changed.
        if PureWindowsPath(name).suffix.casefold() not in SAVED_ENDINGS | _CAN_CARRY_MACROS:
            raise NotFoundOrInvalid(
                "this attachment is not saved, because it is not a document or a picture; open the "
                "message in Outlook to get it"
            )
    if PureWindowsPath(name).suffix.casefold() in _CAN_CARRY_MACROS:
        before = _saved_before(submit, message, attachment, folder, name, asked_by)
        if before is not None:
            return before
    target = _free(folder, name)
    return _given(target, submit(download_attachment_call(message, attachment, target, asked_by)))


def _given(target: Path, result: Result) -> Path | Waiting | SavedBefore:
    """Any other result, such as a dry run's, is passed on as it is."""
    match result:
        case Done():
            return target
        case AlreadyDone():  # The same key covers the same target, though the file may have gone.
            return SavedBefore(target, result)
        case _:
            return result


def _saved_before(
    submit: Submit, message: str, attachment: str, folder: WorkFolder, name: str, asked_by: Asker
) -> Path | Waiting | SavedBefore | None:
    """The save made before under the same request, found as C22's `_saved_before` finds it: by
    submitting the save to each file of the folder named like `name`, in order. `submit` answers
    `AlreadyDone` for the one that save wrote, and refuses any other, whose target is taken, before
    anything reaches Microsoft. Only a save he approved has an entry to be found, so it is asked for
    a document that can carry macros alone. A file gone between the look and the submit is saved or
    held there, and that is given."""
    root = folder.resolve(".")
    for candidate in _named_like(name):
        if not os.path.lexists(root / candidate):
            continue
        try:
            target = folder.resolve(candidate)
            if target != root / candidate:  # A link, whose save would go to another name.
                continue
            result = submit(download_attachment_call(message, attachment, target, asked_by))
        except (Refused, NotFoundOrInvalid):
            continue
        return _given(target, result)
    return None


def _named_like(name: str) -> Iterator[str]:
    """`name`, then `name (2)` and on to `name (999)`, as `_free` numbers them."""
    stem, suffix = PureWindowsPath(name).stem, PureWindowsPath(name).suffix
    yield name
    for number in range(2, 1000):
        yield f"{stem} ({number}){suffix}"



def download_attachment_call(message: str, attachment: str, target: Path, asked_by: Asker) -> Call:
    """mgraphctl's `api GET .../$value --raw --output`, which writes the bytes as they come to
    `target` (`mgraphctl.G28`), as C22's save does. Not mgraphctl's `mail attachments --download`,
    which refuses an attached message, nor softeria, after which the product would write the file,
    which an approved held call never reaches. Its read before it is Mail 9's, from which `writes`
    tells the kind of what is saved. The write module takes it as a read only where `target` is a
    free name of the working folder ending as a document, a picture or a saved item."""
    arguments = (
        "GET",
        f"{_path(message, attachment)}/$value",
        "--raw",
        "--output",
        str(target),
        "--json",
    )
    before = (get_attachment_call(message, attachment, asked_by).command,)
    return Call(Command(Route.MGRAPHCTL, "api", arguments), asked_by, before=before)


def item_kind_call(message: str, attachment: str, asked_by: Asker) -> Call:
    """The attachment with its item expanded, whose `@odata.type` says what kind of item it is, as
    C22 reads it."""
    path = _path(message, attachment)
    arguments = ("GET", path, "--query", "$expand=microsoft.graph.itemattachment/item", "--json")
    return Call(Command(Route.MGRAPHCTL, "api", arguments), asked_by)


ITEM_FILES = {
    "#microsoft.graph.message": ".eml",
    "#microsoft.graph.event": ".ics",
    "#microsoft.graph.contact": ".vcf",
}
"""The file `$value` gives for each kind of attached item: MIME, iCal and vCard (`actions.C22`)."""


def item_ending_in(answer: str) -> str:
    """The ending of the file an attached item is saved as. Raises `ProgramFailed` where the answer
    is no item of the three kinds."""
    try:
        return ITEM_FILES[json.loads(answer)["item"]["@odata.type"]]
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed("mgraphctl's answer is not an item that is saved") from error


def attachment_link_call(message: str, attachment: str, asked_by: Asker) -> Call:
    """The whole attachment, which for a link holds its address and no content. On Graph's beta
    interface, because v1.0's `referenceAttachment` has no `sourceUrl` (Microsoft's resource pages
    for v1.0 and beta, read 2026-12-23; E4.4, wave 14)."""
    arguments = ("GET", _path(message, attachment), "--beta", "--json")
    return Call(Command(Route.MGRAPHCTL, "api", arguments), asked_by)


def link_in(answer: str) -> Link:
    """Raises `ProgramFailed` where the answer gives no address."""
    try:
        url = json.loads(answer).get("sourceUrl")
    except (ValueError, AttributeError, RecursionError) as error:
        raise ProgramFailed("mgraphctl's answer is not an attachment") from error
    if not isinstance(url, str) or not url:
        raise ProgramFailed(
            "this attachment is a link, and Graph gave no address for it; open the message in "
            "Outlook to follow it"
        )
    return Link(url)


_NO_NAME = "attachment"

_CAN_CARRY_MACROS = frozenset({".doc", ".xls", ".ppt", ".odt", ".ods", ".odp"})
"""Documents that can carry macros, saved only once he approves (calendar design, the C22 bullet)."""

_CONTROL_FILES = {"claude.md", "claude.local.md"}
"""CH-112's names, in lower case, of what sets what a session may do; so does every name that
begins with a dot."""

_NAME_BYTES = 150
"""The most a saved name may be, in UTF-8: under the 255 a file system takes, and short enough to
leave the folder's own path room within the 260 characters Windows takes by default."""


def _safe_name(name: str) -> str:
    """`name` as CH-112 allows it in the folder. Each character Windows refuses, and each control or
    formatting character, becomes `_`; trailing dots and spaces are dropped; a long name is cut,
    keeping its ending; and a name Windows reserves, a control file's, or one that begins with a dot
    gets `_` in front."""
    name = _cut(safe_characters(name).rstrip(". ")).rstrip(". ") or _NO_NAME
    if name.startswith(".") or name.casefold() in _CONTROL_FILES or ntpath.isreserved(name):
        return f"_{name}"
    return name


def _cut(name: str) -> str:
    """`name` within `_NAME_BYTES`. An ending too long to be one is cut with the rest."""
    if len(name.encode()) <= _NAME_BYTES:
        return name
    suffix = PureWindowsPath(name).suffix
    if len(suffix.encode()) > 20:
        suffix = ""
    stem = name.removesuffix(suffix).encode()[: _NAME_BYTES - len(suffix.encode())]
    return stem.decode(errors="ignore") + suffix


def _free(folder: WorkFolder, name: str) -> Path:
    """The path in the working folder for `name`, or for the first of `name (2)`, `name (3)` and on
    that nothing holds, as C22 finds its target. A link holds its name, whether or not it leads
    anywhere. Raises `NotFoundOrInvalid` where the folder refuses the name."""
    root = folder.resolve(".")
    for candidate in _named_like(name):
        # Asked before `resolve`, which follows a link and would give the target another name.
        if os.path.lexists(root / candidate):
            continue
        try:
            return folder.resolve(candidate)
        except Refused as error:
            raise NotFoundOrInvalid(
                "the attachment's name is not one the working folder takes"
            ) from error
    raise NotFoundOrInvalid("the working folder holds too many files of the attachment's name")


def _path(message: str, attachment: str) -> str:
    message = _checked(message, "a message")
    return f"/me/messages/{message}/attachments/{_checked(attachment, 'an attachment')}"


def _attachment(attachment: dict[str, Any]) -> MessageAttachment:
    return MessageAttachment(
        id=attachment["id"],
        name=attachment["name"] or "",
        kind=_KINDS[attachment["@odata.type"]],
        content_type=attachment.get("contentType") or None,
        size=int(attachment["size"]),
        inline=bool(attachment["isInline"]),
    )


def _checked(identifier: str, what: str) -> str:
    if not is_graph_id(identifier):
        raise NotFoundOrInvalid(f"this is not the ID of {what}")
    return identifier


def _read(submit: Submit, call: Call) -> str:
    """The answer to a read, which `submit` always makes at once."""
    result = submit(call)
    if not isinstance(result, Done):
        raise TypeError(f"a read was answered with {type(result).__name__}")
    return result.answer
