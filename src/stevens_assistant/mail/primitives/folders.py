"""The folder reads of the mail primitives, Mail 25, 26, 27 and 57 (Stevens project,
`docs/areas/assistant/areas/mail/design/mail.md`): one function per action.

Each builds its calls, hands them to `submit` and reads the answers.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from typing import Any, cast

from stevens_assistant.calls import Asker, Call, Command, Route
from stevens_assistant.m365.errors import (
    M365Error,
    NoPermission,
    NotFoundOrInvalid,
    ProgramFailed,
)
from stevens_assistant.mail.primitives import ListedMessage, Submit, folder_messages_in
from stevens_assistant.writes import Done
from stevens_assistant.writes.effects import is_graph_id

_FOLDER_FIELDS = "id,displayName,parentFolderId,childFolderCount,unreadItemCount,totalItemCount"
_LISTED_FIELDS = (
    "id,changeKey,internetMessageId,subject,from,toRecipients,receivedDateTime,isRead,"
    "hasAttachments,bodyPreview"
)
_BETA = "https://graph.microsoft.com/beta"
_MAILBOX_ID = re.compile(r"MBX:[A-Za-z0-9-]+@[A-Za-z0-9-]+")
_NEXT_PAGE = re.compile(r"/users[/(][^\s#]*")


@dataclass(frozen=True)
class Folder:
    """A mail folder with its counts. `subfolders` holds those a listing went down to."""

    id: str
    name: str
    unread: int
    total: int
    subfolders: tuple[Folder, ...] = ()


# Mail 25, the top-level folders


def list_folders(submit: Submit, asked_by: Asker) -> tuple[Folder, ...]:
    """His folders at the top level, those Outlook hides left out."""
    return folders_in(_read(submit, list_folders_call(asked_by)))


def list_folders_call(asked_by: Asker) -> Call:
    # mgraphctl goes two levels deep unless told otherwise.
    return _tree_call(1, asked_by)


def make_top_folder_call(name: str, asked_by: Asker) -> Call:
    """A mail folder of that name at the top level of his mailbox, beside the Inbox: the install's
    newsletter folder, which the core makes (meta, 2026-12-24 about 22:08; project R-122)."""
    body = json.dumps({"displayName": name})
    arguments = ("POST", "/me/mailFolders", "--body", body, "--json")
    return Call(Command(Route.MGRAPHCTL, "api", arguments), asked_by)


# Mail 26, a folder's subfolders

# Deeper than any folder tree. mgraphctl stops where no folder has subfolders.
_EVERY_DEPTH = 1000


def list_subfolders(
    submit: Submit, folder: str, asked_by: Asker, *, depth: int | None = None
) -> tuple[Folder, ...]:
    """The folders under the folder with the ID `folder`, `depth` levels down, or all of them."""
    if not is_graph_id(folder):
        raise NotFoundOrInvalid("this is not the ID of a folder")
    if depth is not None and depth < 1:
        raise NotFoundOrInvalid("a depth is at least one level")
    tree = folders_in(_read(submit, list_subfolders_call(asked_by)))
    return subfolders_of(tree, folder, depth)


def list_subfolders_call(asked_by: Asker) -> Call:
    """The whole tree, because `mail folders` takes no folder to start from."""
    return _tree_call(_EVERY_DEPTH, asked_by)


def subfolders_of(
    tree: tuple[Folder, ...], folder: str, depth: int | None
) -> tuple[Folder, ...]:
    """Raises `NotFoundOrInvalid` where `tree` holds no folder with the ID `folder`."""
    left = list(tree)
    while left:
        found = left.pop()
        if found.id == folder:
            return _cut(found.subfolders, depth)
        left += found.subfolders
    raise NotFoundOrInvalid("there is no folder with this ID")


def _cut(folders: tuple[Folder, ...], depth: int | None) -> tuple[Folder, ...]:
    if depth is None:
        return folders
    if depth == 0:
        return ()
    return tuple(replace(f, subfolders=_cut(f.subfolders, depth - 1)) for f in folders)


# Mail 27, one folder


def get_folder(submit: Submit, folder: str, asked_by: Asker) -> Folder:
    """The name and counts of the folder with the ID `folder`."""
    return folder_in(_read(submit, get_folder_call(folder, asked_by)))


def get_folder_call(folder: str, asked_by: Asker) -> Call:
    if not is_graph_id(folder):
        raise NotFoundOrInvalid("this is not the ID of a folder")
    path = f"/me/mailFolders/{folder}"
    return _api_call(path, asked_by, query=("$select=displayName,unreadItemCount,totalItemCount",))


def folder_in(answer: str) -> Folder:
    """Raises `ProgramFailed` where the answer is no folder."""
    try:
        return _folder(json.loads(answer))
    except (ValueError, LookupError, TypeError, AttributeError, RecursionError) as error:
        raise ProgramFailed("mgraphctl's answer is not a folder") from error


def _api_call(
    path: str,
    asked_by: Asker,
    *,
    query: tuple[str, ...] = (),
    beta: bool = False,
    prefer: str | None = None,
) -> Call:
    """A GET of `path` by mgraphctl's `api`, on Graph's beta interface where `beta`."""
    arguments = (
        *("GET", path),
        *(("--beta",) if beta else ()),
        *(part for text in query for part in ("--query", text)),
        *(("--header", f"Prefer: {prefer}") if prefer else ()),
        "--json",
    )
    return Call(Command(Route.MGRAPHCTL, "api", arguments), asked_by)


# Mail 57, his archive mailbox


@dataclass(frozen=True)
class ArchiveContents:
    """What one place of the archive holds: the folders under it, and its messages."""

    folders: tuple[Folder, ...]
    messages: tuple[ListedMessage, ...]


@dataclass(frozen=True)
class ArchivedMessage:
    """One message of the archive, with its whole text as HTML, the only form in which its hidden
    text can be found (arrivals R-114)."""

    message: ListedMessage
    cc: tuple[str, ...]
    text: str | None
    """None where Graph gave the body in another form than HTML, in which its hidden text cannot
    be found (meta's review of the R-114 branch, low 7)."""


def read_archive(
    submit: Submit, asked_by: Asker, *, folder: str | None = None, item: str | None = None
) -> ArchiveContents | ArchivedMessage:
    """With no ID, the folders at the top of his archive mailbox; with a folder's ID, its
    subfolders and messages; with a message's ID, that message.

    Where he has no archive mailbox it raises `NotFoundOrInvalid`, and where the consent is missing
    or Graph refuses the beta interface, `NoPermission`, each with a text saying which (R-314).
    """
    if folder is not None and item is not None:
        raise ValueError("the archive is read by a folder's ID or an item's, not both")
    for given in (folder, item):
        if given is not None and not is_graph_id(given):
            raise NotFoundOrInvalid("this is not an ID in the archive")
    settings = _archive_read(submit, archive_settings_call(asked_by), by_his_id=False)
    mailbox = archive_mailbox_in(settings)
    if item is not None:
        call = archive_message_call(mailbox, item, asked_by)
        return archived_message_in(_archive_read(submit, call, by_his_id=True))
    call = archive_folders_call(mailbox, folder, asked_by)
    listed = _every_page(submit, call, by_his_id=folder is not None)
    folders = archive_folders_in(listed)
    if folder is None:
        return ArchiveContents(folders, messages=())
    call = archive_messages_call(mailbox, folder, asked_by)
    listed = _every_page(submit, call, by_his_id=True)
    return ArchiveContents(folders, folder_messages_in(json.dumps({"value": listed})))


def archive_settings_call(asked_by: Asker) -> Call:
    """His Exchange settings, which name his archive mailbox."""
    return _api_call("/me/settings/exchange", asked_by, beta=True)


def archive_folders_call(mailbox: str, folder: str | None, asked_by: Asker) -> Call:
    """The folders at the top of the archive, or under `folder`."""
    path = f"/users/{mailbox}/mailFolders"
    if folder is not None:
        path += f"/{folder}/childFolders"
    return _api_call(path, asked_by, beta=True, query=(f"$select={_FOLDER_FIELDS}", "$top=100"))


def archive_messages_call(mailbox: str, folder: str, asked_by: Asker) -> Call:
    query = (f"$select={_LISTED_FIELDS}", "$orderby=receivedDateTime desc", "$top=500")
    path = f"/users/{mailbox}/mailFolders/{folder}/messages"
    return _api_call(path, asked_by, beta=True, query=query)


def archive_message_call(mailbox: str, item: str, asked_by: Asker) -> Call:
    return _api_call(
        f"/users/{mailbox}/messages/{item}",
        asked_by,
        beta=True,
        query=(f"$select={_LISTED_FIELDS},ccRecipients,body",),
        prefer='outlook.body-content-type="html"',
    )


def archive_next_page_call(link: str, asked_by: Asker) -> Call:
    """Raises `ProgramFailed` for a link that leads anywhere but to a mailbox on Graph's beta
    interface, because the call carries his token."""
    path = link.removeprefix(_BETA)
    if path == link or not _NEXT_PAGE.fullmatch(path):
        raise ProgramFailed("Graph's link to the next page of the archive is not one to follow")
    return _api_call(path, asked_by, beta=True)


def archive_mailbox_in(answer: str) -> str:
    """The ID of the archive mailbox. Raises `NotFoundOrInvalid` where he has none."""
    settings = _archive_answer(answer)
    # Graph names the primary mailbox in every answer, so its absence is not "no archive".
    if "primaryMailboxId" not in settings:
        raise ProgramFailed("mgraphctl's answer is not the Exchange settings")
    mailbox = settings.get("inPlaceArchiveMailboxId")
    if mailbox is None:
        raise NotFoundOrInvalid("there is no archive mailbox on this account")
    if not isinstance(mailbox, str) or not _MAILBOX_ID.fullmatch(mailbox):
        raise ProgramFailed("Graph's ID of the archive mailbox is not one")
    return mailbox


def archive_folders_in(listed: list[Any]) -> tuple[Folder, ...]:
    """The folders that the pages of a listing hold."""
    try:
        return tuple(_folder(folder) for folder in listed)
    except (LookupError, TypeError, AttributeError) as error:
        raise ProgramFailed("mgraphctl's answer is not a list of folders") from error


def archived_message_in(answer: str) -> ArchivedMessage:
    message = _archive_answer(answer)
    (listed,) = folder_messages_in(json.dumps({"value": [message]}))
    try:
        cc = tuple(person["emailAddress"]["address"] for person in message["ccRecipients"])
        body = message["body"]
        html = str(body["contentType"]).lower() == "html"
        return ArchivedMessage(listed, cc, body["content"] if html else None)
    except (LookupError, TypeError) as error:
        raise ProgramFailed("mgraphctl's answer is not a whole message") from error


def _archive_answer(answer: str) -> dict[str, Any]:
    try:
        parsed: Any = json.loads(answer)
    except (ValueError, RecursionError) as error:
        raise ProgramFailed("mgraphctl's answer is not JSON") from error
    # What mgraphctl prints for an empty body, which is how Graph redirects to an auxiliary archive.
    if parsed == {"status": "ok"}:
        raise ProgramFailed(
            "Graph gave no data: this may be in an auxiliary archive, which cannot be read"
        )
    if not isinstance(parsed, dict):
        raise ProgramFailed("mgraphctl's answer is not an object")
    return cast("dict[str, Any]", parsed)


def _every_page(submit: Submit, call: Call, *, by_his_id: bool) -> list[Any]:
    """The items of every page. It follows the links itself, because `api --all` takes a redirect
    for an empty list."""
    listed: list[Any] = []
    while True:
        page = _archive_answer(_archive_read(submit, call, by_his_id=by_his_id))
        if not isinstance(page.get("value"), list):
            raise ProgramFailed("mgraphctl's answer is not a list")
        listed += page["value"]
        link = page.get("@odata.nextLink")
        if link is None:
            return listed
        if not isinstance(link, str):
            raise ProgramFailed("Graph's link to the next page of the archive is not one to follow")
        call = archive_next_page_call(link, call.asked_by)


def _archive_read(submit: Submit, call: Call, *, by_his_id: bool) -> str:
    """A read on the archive, its refusals told as what they mean for him (R-314). `by_his_id` says
    the path holds an ID he gave, so that a 400 or 404 may mean only that the ID is wrong."""
    try:
        return _read(submit, call)
    except NoPermission as error:
        raise _told(
            "the consent or permission that reading the archive mailbox needs is missing; finding "
            "it needs an administrator's consent to User.Read.All",
            error,
        ) from error
    except (NotFoundOrInvalid, ProgramFailed) as error:
        withdrawn = (405, 410, 501) if by_his_id else (400, 404, 405, 410, 501)
        if error.status not in withdrawn:
            raise
        raise _told(
            "Graph refused its beta interface, on which reading the archive mailbox rests", error
        ) from error


def _told(what: str, error: M365Error) -> NoPermission:
    told = NoPermission(f"{what}\n{error}")
    told.status = error.status
    return told


def _tree_call(depth: int, asked_by: Asker) -> Call:
    arguments = ("--depth", str(depth), "--json")
    return Call(Command(Route.MGRAPHCTL, "mail folders", arguments), asked_by)


def folders_in(answer: str) -> tuple[Folder, ...]:
    """Raises `ProgramFailed` where the answer is no folder tree, or not the whole of one."""
    try:
        tree: Any = json.loads(answer)
        if tree["truncated"]:
            raise ProgramFailed("mgraphctl's list of the folders is not whole")
        return tuple(_folder(folder) for folder in tree["items"])
    except (ValueError, LookupError, TypeError, AttributeError, RecursionError) as error:
        raise ProgramFailed("mgraphctl's answer is not a list of folders") from error


def _folder(folder: dict[str, Any]) -> Folder:
    return Folder(
        id=folder["id"],
        name=folder["displayName"],
        unread=folder["unreadItemCount"],
        total=folder["totalItemCount"],
        subfolders=tuple(_folder(child) for child in folder.get("children") or ()),
    )


def _read(submit: Submit, call: Call) -> str:
    """The answer to a read, which `submit` always makes at once."""
    result = submit(call)
    if not isinstance(result, Done):
        raise TypeError(f"a read was answered with {type(result).__name__}")
    return result.answer
