"""The contacts reads K1, K2, K3, K7, K8 and K12 (Stevens project,
`docs/areas/assistant/areas/contacts/design/contacts.md`, "Pieces").

Each action has a function that builds its `Call` and one that reads its answer; the primitive joins
them around `submit`, which is `writes.submit` or a chain that ends in it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from stevens_assistant.calls import Asker, Call, Command, ItemVersion, Route
from stevens_assistant.contacts.primitives.shared import (
    Submit,
    answer_of,
    checked_id,
    main_folder_id,
)
from stevens_assistant.m365.errors import NotFoundOrInvalid, ProgramFailed

_NOT_AN_ANSWER = (ValueError, LookupError, TypeError, AttributeError, RecursionError)
"""What reading an answer that is not the one asked for raises."""


@dataclass(frozen=True)
class Email:
    address: str
    name: str | None = None


@dataclass(frozen=True)
class Contact:
    """One of his contacts. `folder` is the ID of the folder it is in."""

    item: ItemVersion
    folder: str
    display_name: str = ""
    given_name: str | None = None
    surname: str | None = None
    emails: tuple[Email, ...] = ()
    mobile_phone: str | None = None
    business_phones: tuple[str, ...] = ()
    home_phones: tuple[str, ...] = ()
    company: str | None = None
    job_title: str | None = None
    whole: Mapping[str, Any] = field(default_factory=dict[str, Any], hash=False)
    """Every field Graph gave, for what must keep the whole contact, such as a merge's saved copy."""


@dataclass(frozen=True)
class Folder:
    """One of his contact folders. `parent` is the ID of the folder it is in, which for a folder at
    the top is his main Contacts folder (`action-facts.A41`)."""

    item: str
    parent: str | None
    name: str


def _softeria(tool: str, inputs: dict[str, object], asked_by: Asker) -> Call:
    """Every page: softeria gives the first only otherwise (`softeria.F80`)."""
    inputs = {**inputs, "fetchAllPages": True}
    return Call(Command.of_inputs(Route.SOFTERIA, tool, inputs), asked_by)


def _api_get(path: str, asked_by: Asker, *, immutable_ids: bool = False) -> Call:
    """With `immutable_ids`, Graph is asked to give its immutable IDs."""
    arguments = (
        *("GET", path),
        *(("--header", 'Prefer: IdType="ImmutableId"') if immutable_ids else ()),
        "--json",
    )
    return Call(Command(Route.MGRAPHCTL, "api", arguments), asked_by)


def _whole_list(answer: str) -> list[dict[str, Any]]:
    """The items of softeria's list, each once by its ID. Raises where the answer is no list, or
    stopped before its last page, at a cap or otherwise, since every read covers all (R-397)."""
    listing: Any = json.loads(answer)
    if "@odata.nextLink" in listing or listing.get("_meta", {}).get("result_has_more"):
        raise ValueError("the list is not whole")
    items: list[dict[str, Any]] = listing["value"]
    return list({_text(item["id"]): item for item in items}.values())


def _text(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("a text is missing")
    return value


def _contact(contact: dict[str, Any], folder: str) -> Contact:
    return Contact(
        item=ItemVersion(_text(contact["id"]), contact.get("changeKey")),
        folder=folder,
        display_name=contact.get("displayName") or "",
        given_name=contact.get("givenName") or None,
        surname=contact.get("surname") or None,
        emails=tuple(
            Email(email["address"], email.get("name") or None)
            for email in contact.get("emailAddresses") or ()
            if email.get("address")
        ),
        mobile_phone=contact.get("mobilePhone") or None,
        business_phones=tuple(contact.get("businessPhones") or ()),
        home_phones=tuple(contact.get("homePhones") or ()),
        company=contact.get("companyName") or None,
        job_title=contact.get("jobTitle") or None,
        whole=contact,
    )


def contacts_in(answer: str, folder: str) -> tuple[Contact, ...]:
    """softeria's answer for the contacts of the folder with the ID `folder`, a list or a search.
    Raises `ProgramFailed` where it is no list of contacts, or not the whole of one."""
    try:
        return tuple(_contact(contact, folder) for contact in _whole_list(answer))
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed(
            "softeria's answer is not the whole list of the contacts"
        ) from error


# K1, the contacts of one folder


def list_contacts(
    submit: Submit, folder: str, asked_by: Asker, *, main_folder: str | None = None
) -> tuple[Contact, ...]:
    """Every contact of the folder with the ID `folder`, its subfolders' not included.
    `main_folder` is the ID of his main Contacts folder where the caller holds it; with none it is
    read first."""
    checked_id(folder, "a contact folder")
    if main_folder is None:
        main_folder = main_folder_id(submit, asked_by)
    call = list_contacts_call(folder, main_folder, asked_by)
    return contacts_in(answer_of(submit, call), folder)


def list_contacts_call(folder: str, main_folder: str, asked_by: Asker) -> Call:
    return _folder_call(folder, main_folder, {}, asked_by)


def _folder_call(
    folder: str, main_folder: str, query: dict[str, object], asked_by: Asker
) -> Call:
    checked_id(folder, "a contact folder")
    if folder == main_folder:
        return _softeria("list-outlook-contacts", query, asked_by)
    inputs = {"contactFolderId": folder, **query}
    return _softeria("list-contact-folder-contacts", inputs, asked_by)


# K3, the contacts of one folder that match a term


def search_folder(
    submit: Submit,
    folder: str,
    asked_by: Asker,
    *,
    address: str | None = None,
    name_start: str | None = None,
    main_folder: str | None = None,
) -> tuple[Contact, ...]:
    """The contacts of the folder with the ID `folder` that have the email address `address`, or
    whose first or last name starts with `name_start`: one of the two, ignoring case in a name.
    `main_folder` is as `list_contacts` takes it."""
    checked_id(folder, "a contact folder")
    _filter(address, name_start)  # Refused before the main folder is read.
    if main_folder is None:
        main_folder = main_folder_id(submit, asked_by)
    call = search_folder_call(
        folder, main_folder, asked_by, address=address, name_start=name_start
    )
    return contacts_in(answer_of(submit, call), folder)


def search_folder_call(
    folder: str,
    main_folder: str,
    asked_by: Asker,
    *,
    address: str | None = None,
    name_start: str | None = None,
) -> Call:
    """Graph filters (`actions.K3`, `action-facts.A40`), so that no search reads every contact."""
    query: dict[str, object] = {"filter": _filter(address, name_start)}
    return _folder_call(folder, main_folder, query, asked_by)


def _filter(address: str | None, name_start: str | None) -> str:
    match address, name_start:
        case str(), None if address.strip():
            return f"emailAddresses/any(a:a/address eq {_quoted(address)})"
        case None, str() if name_start.strip():
            start = _quoted(name_start)
            return f"startswith(givenName,{start}) or startswith(surname,{start})"
        case _:
            raise NotFoundOrInvalid(
                "a search takes an email address or the start of a name"
            )


def _quoted(value: str) -> str:
    """An OData string, in which a `'` is written twice, so that none in `value` ends it."""
    return "'" + value.replace("'", "''") + "'"


# K7, the folders at the top or below one


def list_folders(
    submit: Submit, parent: str | None, asked_by: Asker
) -> tuple[Folder, ...]:
    """The folders directly below the folder with the ID `parent`, or with None those at the top."""
    return folders_in(answer_of(submit, list_folders_call(parent, asked_by)))


def list_folders_call(parent: str | None, asked_by: Asker) -> Call:
    if parent is None:
        return _softeria("list-contact-folders", {}, asked_by)
    inputs: dict[str, object] = {
        "contactFolderId": checked_id(parent, "a contact folder")
    }
    return _softeria("list-contact-folder-child-folders", inputs, asked_by)


def folders_in(answer: str) -> tuple[Folder, ...]:
    """softeria's answer for a list of folders. Raises `ProgramFailed` where it is no list of
    folders, or not the whole of one."""
    try:
        return tuple(_folder(folder) for folder in _whole_list(answer))
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed(
            "softeria's answer is not the whole list of the folders"
        ) from error


def _folder(folder: dict[str, Any]) -> Folder:
    return Folder(
        _text(folder["id"]), folder.get("parentFolderId"), _text(folder["displayName"])
    )


# K8, one folder


def read_folder(submit: Submit, folder: str, asked_by: Asker) -> Folder:
    return folder_in(answer_of(submit, read_folder_call(folder, asked_by)))


def read_folder_call(folder: str, asked_by: Asker) -> Call:
    return _api_get(
        f"/me/contactFolders/{checked_id(folder, 'a contact folder')}", asked_by
    )


def folder_in(answer: str) -> Folder:
    """mgraphctl's answer for one folder. Raises `ProgramFailed` where it is no folder."""
    try:
        return _folder(json.loads(answer))
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed("mgraphctl's answer is not a contact folder") from error


# K2, one contact


def read_contact(submit: Submit, contact: str, asked_by: Asker) -> Contact:
    """The contact with the ID `contact`, in whichever folder it is (`action-facts.A36`)."""
    return contact_in(answer_of(submit, read_contact_call(contact, asked_by)))


def read_contact_call(contact: str, asked_by: Asker) -> Call:
    arguments = (checked_id(contact, "a contact"), "--json")
    return Call(Command(Route.MGRAPHCTL, "people contact", arguments), asked_by)


def contact_in(answer: str) -> Contact:
    """mgraphctl's answer for one contact. Raises `ProgramFailed` where it is no contact with its
    folder."""
    try:
        contact: Any = json.loads(answer)
        return _contact(contact, _text(contact["parentFolderId"]))
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed("mgraphctl's answer is not a contact") from error


# K12, the changes since a token


@dataclass(frozen=True)
class RemovedContact:
    """A contact Graph gives as removed from the folder with the ID `folder`."""

    item: str
    folder: str
    reason: str


@dataclass(frozen=True)
class RemovedFolder:
    """A folder Graph gives as removed. Graph gives no parent with it."""

    item: str
    reason: str


@dataclass(frozen=True)
class ChangesPage[Changed, Removed]:
    """One page of a delta answer: every page but the last has a next link, the last a delta link."""

    changed: tuple[Changed, ...]
    removed: tuple[Removed, ...]
    next_link: str | None
    delta_link: str | None


@dataclass(frozen=True)
class ContactChanges:
    """A folder's contacts changed, new ones included, and removed since the token given. `token`
    is what the next read is given. A changed contact holds the fields Graph gave with the change."""

    changed: tuple[Contact, ...]
    removed: tuple[RemovedContact, ...]
    token: str


@dataclass(frozen=True)
class FolderListChanges:
    """As `ContactChanges`, of the folder list."""

    changed: tuple[Folder, ...]
    removed: tuple[RemovedFolder, ...]
    token: str


class ChangesExpired(NotFoundOrInvalid):
    """Graph no longer takes the token: the caller starts again with a read given none."""


_RESTART = re.compile(
    r"^error\[(?:(?i:syncStateNotFound)\]|BadRequest\]: Badly formed token\.)",
    re.MULTILINE,
)
"""mgraphctl's texts for a token to start again from, as for the calendar's delta links; a 410 is
one whatever its text."""

_GRAPH = r"https://graph\.microsoft\.com/v1\.0"
_CONTACTS_LINK = re.compile(
    _GRAPH
    + r"/me/contactFolders(?:/[^/?#\s()']+|\('[^/?#\s']+'\))/contacts/delta\?[^\s#]+",
    re.IGNORECASE,
)
_FOLDERS_LINK = re.compile(_GRAPH + r"/me/contactFolders/delta\?[^\s#]+", re.IGNORECASE)
"""A next or delta link, which is the token. It is called whole, as Graph gave it. A folder's link
names its folder in either of the two forms Graph writes a key in."""


def folder_changes(
    submit: Submit, folder: str, token: str | None, asked_by: Asker
) -> ContactChanges:
    """The changes of the contacts of the folder with the ID `folder` since the read that gave
    `token`; with none, every contact in it. Follows each next link to the last page. The caller
    keeps the token."""
    changed, removed, newer = _every_page(
        submit,
        folder_changes_call(folder, token, asked_by),
        lambda answer: folder_changes_page_in(answer, folder),
        lambda next_link: folder_changes_call(folder, next_link, asked_by),
        lambda contact: contact.item.item,
        lambda gone: gone.item,
    )
    return ContactChanges(changed, removed, newer)


def folder_changes_call(folder: str, token: str | None, asked_by: Asker) -> Call:
    """The call for `token`, the next or delta link a previous answer gave, or, with none, the
    first request. mgraphctl's `api` without `--all`, with which mgraphctl drops both links.
    Every request asks for immutable IDs, which the take-in's contacts reads use."""
    checked_id(folder, "a contact folder")
    first = f"/me/contactFolders/{folder}/contacts/delta"
    return _changes_call(first, _CONTACTS_LINK, token, asked_by, immutable_ids=True)


def folder_changes_page_in(
    answer: str, folder: str
) -> ChangesPage[Contact, RemovedContact]:
    """mgraphctl's answer for one page of the changes of a folder's contacts. Raises
    `ProgramFailed` where it is no page, or holds neither link, or both."""
    return _page_in(
        answer,
        _CONTACTS_LINK,
        lambda contact: _contact(contact, folder),
        lambda gone, reason: RemovedContact(gone, folder, reason),
    )


def folder_list_changes(
    submit: Submit, token: str | None, asked_by: Asker
) -> FolderListChanges:
    """The changes of the list of his contact folders, at every depth, since the read that gave
    `token`; with none, every folder."""
    changed, removed, newer = _every_page(
        submit,
        folder_list_changes_call(token, asked_by),
        folder_list_changes_page_in,
        lambda next_link: folder_list_changes_call(next_link, asked_by),
        lambda folder: folder.item,
        lambda gone: gone.item,
    )
    return FolderListChanges(changed, removed, newer)


def folder_list_changes_call(token: str | None, asked_by: Asker) -> Call:
    return _changes_call("/me/contactFolders/delta", _FOLDERS_LINK, token, asked_by)


def folder_list_changes_page_in(answer: str) -> ChangesPage[Folder, RemovedFolder]:
    """As `folder_changes_page_in`, of the folder list. A change may come without a name."""
    return _page_in(answer, _FOLDERS_LINK, _changed_folder, RemovedFolder)


def _changed_folder(folder: dict[str, Any]) -> Folder:
    return Folder(
        _text(folder["id"]),
        folder.get("parentFolderId"),
        folder.get("displayName") or "",
    )


def _changes_call(
    first: str,
    link: re.Pattern[str],
    token: str | None,
    asked_by: Asker,
    *,
    immutable_ids: bool = False,
) -> Call:
    if token is None:
        return _api_get(first, asked_by, immutable_ids=immutable_ids)
    if not link.fullmatch(token):
        raise NotFoundOrInvalid("this is not a token of these changes")
    return _api_get(token, asked_by, immutable_ids=immutable_ids)


def _page_in[Changed, Removed](
    answer: str,
    link: re.Pattern[str],
    changed: Callable[[dict[str, Any]], Changed],
    removed: Callable[[str, str], Removed],
) -> ChangesPage[Changed, Removed]:
    """`changed` reads an item of the page, `removed` the ID and reason of one Graph marks
    `@removed`."""
    try:
        page: Any = json.loads(answer)
        next_link, delta_link = (
            page.get("@odata.nextLink"),
            page.get("@odata.deltaLink"),
        )
        if (next_link is None) == (delta_link is None):
            raise ValueError("a page has a next link or a delta link, and not both")
        if not link.fullmatch(next_link if delta_link is None else delta_link):
            raise ValueError("a link of a delta answer leads elsewhere")
        items: list[dict[str, Any]] = page["value"]
        return ChangesPage(
            tuple(changed(item) for item in items if "@removed" not in item),
            tuple(
                removed(_text(item["id"]), item["@removed"].get("reason") or "")
                for item in items
                if "@removed" in item
            ),
            next_link,
            delta_link,
        )
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed("mgraphctl's answer is not a page of changes") from error


def _every_page[Changed, Removed](
    submit: Submit,
    call: Call,
    read: Callable[[str], ChangesPage[Changed, Removed]],
    next_call: Callable[[str], Call],
    changed_id: Callable[[Changed], str],
    removed_id: Callable[[Removed], str],
) -> tuple[tuple[Changed, ...], tuple[Removed, ...], str]:
    """Every page from `call` on, and the delta link of the last. An item two pages give is kept
    once, as the later gives it."""
    latest: dict[str, tuple[Changed, None] | tuple[None, Removed]] = {}
    followed: set[str] = set()
    while True:
        page = read(_answer_or_restart(submit, call))
        given = [(changed_id(item), (item, None)) for item in page.changed]
        gone = [(removed_id(item), (None, item)) for item in page.removed]
        for key, found in [*given, *gone]:
            latest.pop(key, None)
            latest[key] = found
        if page.delta_link is not None:
            return (
                tuple(item for item, _ in latest.values() if item is not None),
                tuple(item for _, item in latest.values() if item is not None),
                page.delta_link,
            )
        assert (
            page.next_link is not None
        )  # The page reader gives one link or the other.
        if page.next_link in followed:
            raise ProgramFailed(
                "mgraphctl's pages of changes lead back to one given before"
            )
        followed.add(page.next_link)
        call = next_call(page.next_link)


def _answer_or_restart(submit: Submit, call: Call) -> str:
    try:
        return answer_of(submit, call)
    except NotFoundOrInvalid as error:
        if error.status == 410 or _RESTART.search(str(error)):
            raise ChangesExpired(str(error)) from error
        raise
