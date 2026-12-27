"""The change reads, Mail 59 and 60 (Stevens project, `docs/areas/assistant/areas/mail/design/mail.md`
and `mail-decisions/2026-12-22.md`): what changed since a reader's mark, and the new mark. The caller
reads and keeps the mark; nothing here keeps it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from stevens_assistant.calls import Asker, Call, Command, Route
from stevens_assistant.m365.errors import NotFoundOrInvalid, ProgramFailed, Throttled
from stevens_assistant.mail.primitives import (
    IMMUTABLE_IDS,
    Header,
    Submit,
    display_names,
    headers_of,
    is_internal_address,
    smtp_sender,
)
from stevens_assistant.writes import Done
from stevens_assistant.writes.effects import is_graph_id

_GRAPH = "https://graph.microsoft.com/v1.0"
_FOLDER_LIST_DELTA = "/me/mailFolders/delta"


# Mail 59, the changes to a folder's messages

_MESSAGE_FIELDS = (
    "id",
    "changeKey",
    "internetMessageId",
    "subject",
    "from",
    "receivedDateTime",
    "isRead",
    "toRecipients",
    "ccRecipients",
    "sentDateTime",
    "conversationId",
)


@dataclass(frozen=True)
class MessageChange:
    """A message that arrived or changed, or that left the folder. Graph may leave out what did not
    change, and gives only the ID of a message that left."""

    message: str
    removed: bool
    version: str | None = None
    internet_message_id: str | None = None
    subject: str | None = None
    sender: str | None = None
    received: datetime | None = None
    read: bool | None = None
    to: tuple[str, ...] | None = None
    """The addresses it was to, in order, leaving out a recipient with no address. None where the
    entry leaves the field out, so it says nothing about them; empty where Graph gives none."""
    cc: tuple[str, ...] | None = None
    """The addresses copied, as `to`."""
    sent: datetime | None = None
    """When it was sent. None where the entry leaves the field out, or gives null, as for a
    draft."""
    headers: tuple[Header, ...] | None = None
    """Its internet headers in Graph's order, where the read was asked for them, and empty where the
    entry leaves the field out, as it does for a message with none (his own sent copies and drafts,
    T103). None where the read was not asked for them, so that a caller that forgot to ask cannot
    take a message for one with none (the reviewer's low 2 on `lane-f/new-mail-404`). A read from a
    mark counts as asked where `with_headers` was given, since the mark keeps the fields of the
    request that made it."""
    conversation: str | None = None
    """Graph's `conversationId`, which the take-in records (records R-67). None where the entry
    leaves it out."""
    names: tuple[tuple[str, str], ...] = ()
    """The display name its From, To and Cc fields give each address, where they give one
    (`display_names`); `name_of` finds an address's."""


@dataclass(frozen=True)
class FolderChanges:
    """As `FolderListChanges`, for one folder's messages."""

    changes: tuple[MessageChange, ...]
    mark: str
    full: bool
    left_out: int = 0
    """How many changes after the last given were left out, where the read was given `keep`."""


type Keep = Callable[[tuple[MessageChange, ...]], int]
"""Given the changes read, how many of the first of them the caller will use."""


def folder_changes(
    submit: Submit,
    folder: str,
    mark: str | None,
    asked_by: Asker,
    *,
    with_headers: bool = False,
    keep: Keep | None = None,
    immutable_ids: bool = False,
) -> FolderChanges:
    """The changes to the messages of `folder`, its ID or well-known name, since `mark`, or every
    message where `mark` is None or Graph no longer accepts it. `mark` is what an earlier call for
    the same folder returned to the same reader. `with_headers` asks for each message's internet
    headers in the first request; a later page and the mark keep that request's fields, so a mark
    made without them gives none until a read without a mark is made. `immutable_ids`, as the
    take-in reads, sends `Prefer: IdType="ImmutableId"` on every request, so that each message is
    named by the ID a move leaves unchanged (records R-66); a mark serves either form (Graph's
    concepts/outlook-immutable-id.md).

    `keep`, for a read he is shown, cuts the changes before any sender is read again, so that a
    whole Sent Items costs one re-read per change given and not per message in it, and
    `left_out` counts the rest. No more than `_MOST_SENDER_READS` senders are read again, and a
    re-read that Graph throttles or that fails leaves that sender, and every later one, in the
    internal form, so that neither ends the read and loses its mark (meta's notes of 2026-12-22
    22:23, 1, and 22:57, 1). Without `keep`, as the
    take-in reads, every sender is read again and a throttle ends the read, so that no internal
    form reaches his records."""
    try:
        return _folder_read(submit, folder, mark, asked_by, with_headers, keep, immutable_ids)
    except _MarkRefused:
        pass
    except NotFoundOrInvalid as refusal:
        # Every 410, because a mark that aged out may carry another code (`action-facts.A52`).
        if refusal.status != 410:
            raise
    return _folder_read(submit, folder, None, asked_by, with_headers, keep, immutable_ids)


def folder_changes_call(
    folder: str,
    link: str | None,
    asked_by: Asker,
    *,
    with_headers: bool = False,
    immutable_ids: bool = False,
) -> Call:
    """The first request of the folder's delta where `link` is None, and otherwise the request for
    `link`, a mark or the next page's link as Graph returned it. Raises `ProgramFailed` for a link
    that leads anywhere but to this folder's delta on Graph's v1.0 interface, because the call
    carries his token."""
    if not is_graph_id(folder):
        raise NotFoundOrInvalid("this is not the ID of a folder")
    if link is None:
        fields = (*_MESSAGE_FIELDS, "internetMessageHeaders") if with_headers else _MESSAGE_FIELDS
        query = ("--query", f"$select={','.join(fields)}")
        arguments = ("GET", f"/me/mailFolders/{folder}/messages/delta", *query)
    else:
        # Microsoft's examples write the folder as `mailFolders/{id}` and as `mailfolders('{id}')`,
        # and `mailFolders` in either case.
        named = re.escape(folder)
        path = rf"/me/(?i:mailFolders)(/{named}|\('{named}'\))/messages/delta"
        if not _is_delta_link(link, path):
            raise ProgramFailed("Graph's link to the folder's changes is not one to follow")
        arguments = ("GET", link)
    header = IMMUTABLE_IDS if immutable_ids else ()
    return Call(Command(Route.MGRAPHCTL, "api", (*arguments, *header, "--json")), asked_by)


def _folder_read(
    submit: Submit,
    folder: str,
    mark: str | None,
    asked_by: Asker,
    with_headers: bool,
    keep: Keep | None,
    immutable_ids: bool,
) -> FolderChanges:
    """As `_folder_list_read`, for one folder's messages."""
    call = folder_changes_call(
        folder, mark, asked_by, with_headers=with_headers, immutable_ids=immutable_ids
    )
    try:
        answer = _read(submit, call)
    except NotFoundOrInvalid as refusal:
        if mark is not None and refusal.status == 400:  # A damaged mark (`action-facts.A52`).
            raise _MarkRefused from refusal
        raise
    page = folder_changes_in(answer, with_headers=with_headers)
    changes = list(page.changes)
    while page.next_link is not None:
        call = folder_changes_call(folder, page.next_link, asked_by, immutable_ids=immutable_ids)
        page = folder_changes_in(_read(submit, call), with_headers=with_headers)
        changes += page.changes
    if keep is None:
        changes = [
            replace(change, sender=smtp_sender(submit, change.message, change.sender, asked_by))
            if is_internal_address(change.sender)
            else change
            for change in changes
        ]
        return FolderChanges(tuple(changes), page.mark, full=mark is None)
    kept = changes[: keep(tuple(changes))]
    return FolderChanges(
        _senders_until_throttled(submit, kept, asked_by),
        page.mark,
        full=mark is None,
        left_out=len(changes) - len(kept),
    )


_MOST_SENDER_READS = 100
"""The most senders a read given `keep` reads again. The cut by length still lets through hundreds
of short changes, each re-read a call in a row (meta's note of 2026-12-22 22:57, 1)."""


def _senders_until_throttled(
    submit: Submit, changes: list[MessageChange], asked_by: Asker
) -> tuple[MessageChange, ...]:
    """`changes`, each internal sender replaced as `smtp_sender` does, until `_MOST_SENDER_READS`
    re-reads are made or one is throttled or fails; from there on each keeps the internal form, and
    no more re-reads are made."""
    resolved: list[MessageChange] = []
    reads = 0
    stopped = False
    for change in changes:
        if not stopped and is_internal_address(change.sender):
            reads += 1
            try:
                change = replace(
                    change, sender=smtp_sender(submit, change.message, change.sender, asked_by)
                )
            except (Throttled, ProgramFailed):
                stopped = True
            stopped = stopped or reads >= _MOST_SENDER_READS
        resolved.append(change)
    return tuple(resolved)


@dataclass(frozen=True)
class FolderChangesPage:
    """As `FolderListPage`, for one folder's messages."""

    changes: tuple[MessageChange, ...]
    next_link: str | None
    mark: str


def folder_changes_in(answer: str, *, with_headers: bool = False) -> FolderChangesPage:
    """Raises `ProgramFailed` where the answer is no page of a delta. `with_headers` says whether
    the read asked for the headers."""
    entries, next_link, mark = _page(answer)
    try:
        changes = tuple(_message_change(entry, with_headers) for entry in entries)
    except _UnreadableTime as error:
        raise ProgramFailed("mgraphctl's answer gives a time that cannot be read") from error
    except (ValueError, LookupError, TypeError, AttributeError) as error:
        raise ProgramFailed("mgraphctl's answer is not a list of changed messages") from error
    return FolderChangesPage(changes, next_link, mark)


def _message_change(entry: dict[str, Any], with_headers: bool) -> MessageChange:
    sender = entry.get("from")
    received = entry.get("receivedDateTime")
    sent = entry.get("sentDateTime")
    return MessageChange(
        entry["id"],
        removed="@removed" in entry,
        version=entry.get("changeKey"),
        internet_message_id=entry.get("internetMessageId"),
        subject=entry.get("subject"),
        sender=sender["emailAddress"].get("address") if sender else None,
        received=None if received is None else _time(received),
        read=entry.get("isRead"),
        to=_addresses(entry.get("toRecipients")),
        cc=_addresses(entry.get("ccRecipients")),
        sent=None if sent is None else _time(sent),
        headers=headers_of(entry) if with_headers else None,
        conversation=entry.get("conversationId"),
        names=display_names(entry),
    )


class _UnreadableTime(ValueError):
    """A time in a delta entry that cannot be read, which fails the read with its own error."""


def _time(given: Any) -> datetime:
    try:
        return datetime.fromisoformat(given)
    except (ValueError, TypeError) as error:
        raise _UnreadableTime(given) from error


def _addresses(recipients: Any) -> tuple[str, ...] | None:
    """The addresses of a list of recipients, or None where there is no list."""
    if recipients is None:
        return None
    return tuple(
        address
        for recipient in recipients
        if (address := recipient.get("emailAddress", {}).get("address")) is not None
    )


# Mail 60, the changes to his folder list


@dataclass(frozen=True)
class FolderChange:
    """A folder that was added or changed, or that left the list. Graph may leave out what did not
    change, and gives only the ID of a folder that left."""

    folder: str
    removed: bool
    name: str | None = None
    parent: str | None = None


@dataclass(frozen=True)
class FolderListChanges:
    """`changes` are in Graph's order, so a folder that changed twice may be in them twice. `mark` is
    what to pass next time. `full` says that no mark was used, so `changes` hold the whole list."""

    changes: tuple[FolderChange, ...]
    mark: str
    full: bool


def folder_list_changes(submit: Submit, mark: str | None, asked_by: Asker) -> FolderListChanges:
    """The changes to his folder list since `mark`, or the whole list where `mark` is None or Graph no
    longer accepts it. `mark` is what an earlier call returned to the same reader."""
    try:
        return _folder_list_read(submit, mark, asked_by)
    except _MarkRefused:
        pass
    except NotFoundOrInvalid as refusal:
        # Every 410, because a mark that aged out may carry another code (`action-facts.A52`).
        if refusal.status != 410:
            raise
    return _folder_list_read(submit, None, asked_by)


def folder_list_changes_call(link: str | None, asked_by: Asker) -> Call:
    """The first request where `link` is None, and otherwise the request for `link`, a mark or the
    next page's link as Graph returned it. Raises `ProgramFailed` for a link that leads anywhere but
    to the folder list's delta on Graph's v1.0 interface, because the call carries his token."""
    if link is not None and not _is_delta_link(link, _FOLDER_LIST_DELTA):
        raise ProgramFailed("Graph's link to the folder list's changes is not one to follow")
    arguments = ("GET", _FOLDER_LIST_DELTA if link is None else link, "--json")
    return Call(Command(Route.MGRAPHCTL, "api", arguments), asked_by)


def _folder_list_read(submit: Submit, mark: str | None, asked_by: Asker) -> FolderListChanges:
    """Every page from `mark`, or from the first request. Only the request for the mark itself raises
    `_MarkRefused`, because a later page's link is Graph's own and not the reader's."""
    try:
        answer = _read(submit, folder_list_changes_call(mark, asked_by))
    except NotFoundOrInvalid as refusal:
        if mark is not None and refusal.status == 400:  # A damaged mark (`action-facts.A52`).
            raise _MarkRefused from refusal
        raise
    page = folder_list_page_in(answer)
    changes = list(page.changes)
    while page.next_link is not None:
        page = folder_list_page_in(
            _read(submit, folder_list_changes_call(page.next_link, asked_by))
        )
        changes += page.changes
    return FolderListChanges(tuple(changes), page.mark, full=mark is None)


class _MarkRefused(Exception):
    """Graph could not read the mark. It never leaves this module."""


@dataclass(frozen=True)
class FolderListPage:
    """One page of a delta: it has the link to the next page, or else the new mark."""

    changes: tuple[FolderChange, ...]
    next_link: str | None
    mark: str


def folder_list_page_in(answer: str) -> FolderListPage:
    """Raises `ProgramFailed` where the answer is no page of a delta."""
    entries, next_link, mark = _page(answer)
    return FolderListPage(
        tuple(
            FolderChange(
                entry["id"],
                removed="@removed" in entry,
                name=entry.get("displayName"),
                parent=entry.get("parentFolderId"),
            )
            for entry in entries
        ),
        next_link,
        mark,
    )


def _is_delta_link(link: str, path: str) -> bool:
    """Whether `link` is a full v1.0 link with a query to a path that matches the pattern `path`."""
    return re.fullmatch(re.escape(_GRAPH) + path + r"\?[^#\s]*", link) is not None


def _page(answer: str) -> tuple[list[dict[str, Any]], str | None, str]:
    """A delta page's entries, the link to the next page, and the new mark, which is empty where a
    next page is to come."""
    try:
        listing: Any = json.loads(answer)
        next_link = listing.get("@odata.nextLink")
        mark = "" if next_link is not None else listing["@odata.deltaLink"]
        if not (
            isinstance(listing["value"], list)
            and isinstance(mark, str)
            and isinstance(next_link, str | None)
            and all(isinstance(entry["id"], str) for entry in listing["value"])
        ):
            raise ProgramFailed("the answer is not a page of changes")
        entries: list[dict[str, Any]] = listing["value"]
    except (
        ValueError,
        LookupError,
        TypeError,
        AttributeError,
        RecursionError,
    ) as error:
        raise ProgramFailed("the answer is not a page of changes") from error
    return entries, next_link, mark


def _read(submit: Submit, call: Call) -> str:
    """The answer to a read, which `submit` always makes at once."""
    result = submit(call)
    if not isinstance(result, Done):
        raise TypeError(f"a read was answered with {type(result).__name__}")
    return result.answer
