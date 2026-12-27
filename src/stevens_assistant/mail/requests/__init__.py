"""The mail slice's kinds of request, and what carries out each (Stevens project,
`docs/design/requests.md`). Thin: E4 adds the other kinds. Filing in bulk, `FileMany`, is a kind
too, carried out whole by its operation (`RunWhole`)."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol
from zoneinfo import ZoneInfo

from stevens_assistant.calls import Asker, Call, Command, Route
from stevens_assistant.chains.carry_out_request import (
    GivenBefore,
    OnceGiven,
    OneCall,
    ReadWhole,
    Submit,
)
from stevens_assistant.gate import Waiting as Held
from stevens_assistant.m365.errors import (
    M365Error,
    NoPermission,
    NotFoundOrInvalid,
    ProgramFailed,
    SignInNeedsHim,
)
from stevens_assistant.mail.operations import reading
from stevens_assistant.mail.operations.filing_bulk import (
    ALREADY_DELETED,
    NO_JUNK,
    NOT_CHECKED,
    Filed,
    FileMany,
    FilingSteps,
    file_many,
    needs_folder_ids,
    not_checked,
)
from stevens_assistant.mail.primitives import (
    AddCategory,
    Category,
    ChangeRule,
    Classification,
    CreateRule,
    DeleteRule,
    FlagStatus,
    FocusedOverride,
    Header,
    InboxRule,
    ListCategories,
    ListedMessage,
    ListRules,
    MoveRule,
    RuleChange,
    Searched,
    TurnRule,
    categories_call,
    category_list,
    draft_send_call,
    flag_call,
    focused_call,
    focused_override_change,
    focused_overrides_in,
    focused_overrides_list_call,
    folder_in,
    get_folder_call,
    importance_call,
    inbox_rules,
    inbox_rules_call,
    inbox_rules_in,
    read_state_call,
    reminder_call,
    sender_block,
)
from stevens_assistant.mail.primitives.attachments import (
    Link,
    MessageAttachment,
    SavedBefore,
    attachment_in,
    attachments_in,
    download_attachment,
    get_attachment_call,
    list_attachments_call,
)
from stevens_assistant.mail.primitives.blocking import refusal as block_refusal
from stevens_assistant.mail.primitives.changes import (
    FolderChange,
    MessageChange,
    folder_changes,
    folder_changes_call,
    folder_list_changes,
)
from stevens_assistant.mail.primitives.filing import (
    archive_call,
    delete_call,
    move_call,
    moved_message_in,
    read_place,
)
from stevens_assistant.mail.primitives.finding import (
    Ranked,
    get_conversation,
    list_newest_folder_messages,
    list_newest_messages,
    search,
    search_ranked,
)
from stevens_assistant.mail.primitives.folders import (
    ArchiveContents,
    ArchivedMessage,
    Folder,
    folders_in,
    list_folders_call,
    list_subfolders,
    read_archive,
)
from stevens_assistant.mail.primitives.lists import (
    DeleteCategory,
    RecolourCategory,
    categories_in,
    category_list_call,
)
from stevens_assistant.mail.primitives.message import (
    MailTips,
    ReadMessage as ReadMessage,
    get_headers_call,
    get_html_call,
    get_mail_tips,
    get_source_call,
    headers_in,
    html_message_in,
    source_in,
)
from stevens_assistant.workfolder import WorkFolder
from stevens_assistant.writes import AlreadyDone as MadeBefore
from stevens_assistant.writes import Done as Made

if TYPE_CHECKING:
    from _typeshed import DataclassInstance

    from stevens_assistant.requests.answers import NotDone


@dataclass(frozen=True)
class ListFolder:
    """The messages of one folder. Its result is a `Listed`."""

    folder: str
    """The folder's ID or Graph's well-known name for it."""


@dataclass(frozen=True)
class Listed:
    """A folder's messages, or his whole mailbox's, the newest first, as far as one answer gives
    them (review FD 10)."""

    messages: tuple[ListedMessage, ...]
    more: int
    """How many of the folder's or the mailbox's messages, all older than the last given, are left
    out."""


@dataclass(frozen=True)
class SendDraft:
    """The send of a draft from his Drafts. It has no result."""

    draft: str
    """The draft's ID."""
    prepared: int | None = None
    """The number of the prepared entry the send carries out."""
    time_zone: str = field(default="", kw_only=True)
    """His mailbox's IANA zone, which `Requests` fills and a caller does not give, so that the
    prompt can show a send time in it (project R-210, R-412)."""


@dataclass(frozen=True)
class GetMessage:
    """A read of one message whole (Mail 5), which leaves it unread if it was. Its result is a
    `ReadMessage` whose subject, sender and text are as `mail.operations.reading` gives them, the
    text read from the body's HTML and cut short where it would not fit one answer."""

    message: str
    """The message's ID."""


@dataclass(frozen=True)
class SearchMessages:
    """The messages in all his folders that meet everything given (Mail 3). Its result is a
    `Searched`."""

    words: str | None = None
    """Words the message holds."""
    sender: str | None = None
    """The sender's whole address."""
    recipient: str | None = None
    """A recipient's whole address, in To, Cc or Bcc."""
    read: bool | None = None
    """Whether the message is read."""
    after: datetime | None = None
    """The earliest time received, taken in, with its zone."""
    before: datetime | None = None
    """The latest time received, taken in, with its zone."""


@dataclass(frozen=True)
class MarkRead:
    """Marks messages read or unread (Mail 11). It has no result."""

    messages: tuple[str, ...]
    """The messages' IDs."""
    read: bool
    """True for read, False for unread."""


@dataclass(frozen=True)
class SetCategories:
    """Makes a list of categories the whole list one message holds; an empty one clears it (Mail
    14). It has no result."""

    message: str
    """The message's ID."""
    categories: tuple[str, ...]
    """The categories' names."""


@dataclass(frozen=True)
class SetFlag:
    """Flags one message, marks its flag complete or clears it (Mail 12). It has no result."""

    message: str
    """The message's ID."""
    status: FlagStatus
    start: datetime | None = None
    """The flag's start, with its zone."""
    due: datetime | None = None
    """The flag's due time, with its zone; it needs a start."""


type MailRequest = (
    ListFolder
    | SendDraft
    | GetMessage
    | SearchMessages
    | MarkRead
    | SetCategories
    | SetFlag
    | MoveMessage
    | ArchiveMessage
    | DeleteMessage
    | FileMany
    | ListMessages
    | SearchRanked
    | GetHeaders
    | GetSource
    | ListFolders
    | ListSubfolders
    | GetFolder
    | GetConversation
    | GetMailTips
    | SetReminder
    | SetImportance
    | MoveToFocusedOrOther
    | ListHisCategories
    | AddHisCategory
    | RecolourHisCategory
    | DeleteHisCategory
    | ListFocusedOverrides
    | SetFocusedOverride
    | BlockSender
    | ListInboxRules
    | CreateInboxRule
    | ChangeInboxRule
    | TurnInboxRule
    | MoveInboxRule
    | DeleteInboxRule
    | ReadFolderChanges
    | ReadFolderListChanges
    | ReadArchive
    | ListMessageAttachments
    | GetMessageAttachment
    | SaveMessageAttachment
)
"""Every kind of request of the mail slice."""


@dataclass(frozen=True)
class MoveMessage:
    """The move of a message to a folder, Mail 19. Its result is the moved message by its new ID, an
    `ItemVersion`. A move to Deleted Items is carried out as `DeleteMessage`, and one to Junk Email
    is refused."""

    message: str
    """The message's ID."""
    folder: str
    """The folder's ID or Graph's well-known name for it."""


@dataclass(frozen=True)
class ArchiveMessage:
    """The move of a message to his Archive folder, Mail 21. Its result is as `MoveMessage`'s."""

    message: str
    """The message's ID."""


@dataclass(frozen=True)
class DeleteMessage:
    """The delete of a message to Deleted Items, Mail 22, refused for one already there, because 0.1.0
    deletes nothing for good (E4.4 outcome 4). Its result is as `MoveMessage`'s."""

    message: str
    """The message's ID."""


def _move_call(submit: Submit, request: MoveMessage, asked_by: Asker) -> Call:
    """A move to Junk Email or a folder under it is refused, and one to Deleted Items or a folder
    under it is carried out as `DeleteMessage`, each told by its well-known name, in any case, or by
    its ID, which the reads of where the folder sits, made first, tell (filing design, Order of
    steps, step 1). Any other move by ID carries the folders those reads found above it, for
    `writes` to read again; one whose chain reaches msgfolderroot through neither is not gated."""
    if not needs_folder_ids(request.folder):
        if request.folder.lower() == "junkemail":
            raise NotFoundOrInvalid(NO_JUNK.one)
        if request.folder.lower() == "deleteditems":
            return _checked_delete(submit, request.message, asked_by, None)
        return move_call(request.message, request.folder, asked_by)
    # Built first, because it refuses what is not a message's ID before any read.
    move_call(request.message, request.folder, asked_by)
    try:
        place = read_place(submit, request.folder, asked_by)
    except M365Error as error:
        raise not_checked(error, NOT_CHECKED.one) from error
    match place.within:
        case "junkemail":
            raise NotFoundOrInvalid(NO_JUNK.one)
        case "deleteditems":
            return _checked_delete(submit, request.message, asked_by, place.deleted_items)
        case _:  # Under msgfolderroot, or outside it, which `writes` gates.
            return move_call(request.message, request.folder, asked_by, place.above)


def _archive_call(_: Submit, request: ArchiveMessage, asked_by: Asker) -> Call:
    return archive_call(request.message, asked_by)


def _delete_call(submit: Submit, request: DeleteMessage, asked_by: Asker) -> Call:
    return _checked_delete(submit, request.message, asked_by, None)


def _checked_delete(
    submit: Submit, message: str, asked_by: Asker, deleted_items: str | None
) -> Call:
    """The delete, refused for a message already in Deleted Items. Deleted Items' ID is read where
    `deleted_items` is None."""
    # Built first, because it refuses what is not a message's ID before the ID goes into a path.
    call = delete_call(message, asked_by)
    try:
        if deleted_items is None:
            deleted_items = folder_in(_read(submit, get_folder_call("deleteditems", asked_by))).id
        folder = _folder_of(_read(submit, _folder_of_call(message, asked_by)))
        # An answer with an empty ID would match no folder, and so pass the check below.
        if not deleted_items:
            raise ProgramFailed("mgraphctl's answer gives Deleted Items no ID")
    except M365Error as error:
        raise not_checked(error, NOT_CHECKED.one) from error
    if folder == deleted_items:
        raise NotFoundOrInvalid(ALREADY_DELETED.one)
    return call


def _folder_of_call(message: str, asked_by: Asker) -> Call:
    """The read of the folder that holds the message. It goes by the route that reads Deleted Items,
    so that both give the folder's ID in one form."""
    arguments = (
        *("GET", f"/me/messages/{message}"),
        *("--query", "$select=parentFolderId", "--json"),
    )
    return Call(Command(Route.MGRAPHCTL, "api", arguments), asked_by)


def _folder_of(answer: str) -> str:
    """Raises `ProgramFailed` where the answer names no folder."""
    try:
        message = json.loads(answer)
    except (ValueError, RecursionError):
        message = None
    match message:
        case {"parentFolderId": str(folder)} if folder:
            return folder
        case _:
            raise ProgramFailed("mgraphctl's answer does not say which folder holds the message")


def _read(submit: Submit, call: Call) -> str:
    """The answer to a read, which `submit` always makes at once."""
    result = submit(call)
    if not isinstance(result, Made):
        raise TypeError(f"a read was answered with {type(result).__name__}")
    return result.answer


def _moved_message(_: object, answer: str) -> object:
    return moved_message_in(answer)


def _send_call(submit: Submit, request: SendDraft, asked_by: Asker) -> Call:
    zone = ZoneInfo(request.time_zone) if request.time_zone else None
    return draft_send_call(submit, request.draft, asked_by, prepared=request.prepared, zone=zone)


def _get_call(_: Submit, request: GetMessage, asked_by: Asker) -> Call:
    """The read with the body as HTML, `get_html`'s, because softeria gives the body as text, in
    which hidden text cannot be found (arrivals R-114)."""
    return get_html_call(request.message, asked_by)


def _message(_: GetMessage, answer: str) -> object:
    """Read as `get_html` reads it, the subject marked as from others, each address given the
    character pass (`reading.address`), its display names left out (as `reading.seen_listed`
    leaves them out), and the body the text he would see, marked, or
    `reading.UNCHECKED` where that cannot be checked. A text that would not fit one answer is cut
    where it would end, before it is marked, and the result says that it was (review FD 10). Its
    body type is "text", which the body given is, as before."""
    read = html_message_in(answer).message
    read = replace(
        read,
        subject=reading.marked("subject", read.subject),
        sender=reading.address(read.sender),
        to=reading.addresses(read.to),
        cc=reading.addresses(read.cc),
        bcc=reading.addresses(read.bcc),
        body_type="text",
        names=(),
    )
    visible = reading.visible_body(read.body)
    if visible is None:
        return replace(read, body=reading.UNCHECKED)
    room = _MOST_ANSWER_TEXT - _text_length(replace(read, body="", body_cut_short=True))
    body, cut_short = _marked_within("body", visible, room)
    return replace(read, body=body, body_cut_short=cut_short)


def _marked_within(field: str, text: str, room: int) -> tuple[str, bool]:
    """`text` marked as from others under `field`, cut first where the marked text would run past
    `room` UTF-16 units, so that the cut never falls inside its marks; and whether it was cut."""
    whole = reading.marked(field, text)
    if _string_length(whole) <= room:
        return whole, False
    marks = _string_length(reading.marked(field, ""))
    return reading.marked(field, _cut_to(text, room - marks)), True


_MOST_ANSWER_TEXT = 400_000
"""In UTF-16 units: the most text the messages of a search's or a folder's result, or the message
of a read, may run to. A session is given no more than 500,000 of one answer (Stevens project,
`docs/reference/claude-code/sessions.json`, C14), and the rest of the answer and JSON's own marks
need far less than the difference."""

_MOST_LISTED = 100
"""The most messages a folder's result gives (review FD 10). A message as a list gives it runs to
about 1,000 to 2,000 UTF-16 units, its IDs and preview the most of it, so 100 of them sit well
inside `_MOST_ANSWER_TEXT` and leave the session's context room; where they still would not fit,
fewer are given."""


def _searched(submit: Submit, request: SearchMessages, asked_by: Asker) -> Searched:
    """Read by `search`, cut before any sender's re-read to the messages that fit one answer. A
    search Graph filters whole has no end of its own, so the messages are given in the order Graph
    sends them, the newest first for a search in `$filter`, and where any are left out the result
    says that some may be missing. A sender read again may run longer than its internal form, so
    the messages are fitted once more after."""
    found = search(
        submit,
        asked_by,
        words=request.words,
        sender=request.sender,
        recipient=request.recipient,
        read=request.read,
        after=request.after,
        before=request.before,
        keep=lambda messages: len(_fitting(messages)),
    )
    seen = tuple(reading.seen_listed(message) for message in found.messages)
    kept = _fitting(seen)
    return Searched(kept, cut_short=found.cut_short or len(kept) < len(seen))


def _fitting[T: DataclassInstance](
    items: tuple[T, ...], room: int = _MOST_ANSWER_TEXT
) -> tuple[T, ...]:
    """The first of `items`, as far as they fit in `room` UTF-16 units, one answer unless given."""
    for count, item in enumerate(items):
        room -= _text_length(item)
        if room < 0:
            return items[:count]
    return items


def _text_length(item: DataclassInstance) -> int:
    """About as long as the item's JSON in the answer, in UTF-16 units."""
    return _string_length(json.dumps(asdict(item), default=str, ensure_ascii=False))


def _string_length(text: str) -> int:
    """How long `text` runs as a JSON string in the answer, less its quotes, in UTF-16 units."""
    escaped = json.dumps(text, ensure_ascii=False)[1:-1]
    return len(escaped.encode("utf-16-le", "surrogatepass")) // 2


def _read_state_call(_: Submit, request: MarkRead, asked_by: Asker) -> Call:
    return read_state_call(request.messages, asked_by, read=request.read)


_NEW_CATEGORY_COLOUR = "none"
"""The colour a category he names that his list lacks is added in: none, as he named none, and the
operation that adds one has no default (sorting design, `put_new_category`)."""


def _categories_call(submit: Submit, request: SetCategories, asked_by: Asker) -> Call:
    """As `put_new_category` does for one category (sorting R-356): each name his list lacks is
    added to it first, a name it spells in another letter case is put as it spells it, and a name
    given twice, in any letter case, is sent once. The call is built before any add, so that a
    name it refuses leaves his list as it is. An empty list clears them, which needs no list.

    Where marking is gated, an add may be held for his approval at a prompt. Every other name is
    still tried, and the message is left as it is, with the names added and those that wait told
    (review FD 4). Nothing sets the message's categories once he approves: the held add's call
    carries no kind of request, so its end is told and read by none. Asked again after his
    approval, the request finds the names on his list and sets them. An add that fails stops the
    request, with what was already added told in the error's text."""
    named = _once(request.categories)
    as_named = categories_call(request.message, named, asked_by)
    if not named:
        return as_named
    spelled = {
        category.name.casefold(): category.name
        for category in category_list(submit, ListCategories(), asked_by)
    }
    added: list[str] = []
    held: list[tuple[str, Held]] = []
    for name in named:
        if name.casefold() in spelled:
            continue
        try:
            result = category_list(submit, AddCategory(name, _NEW_CATEGORY_COLOUR), asked_by)
        except M365Error as error:
            done = _so_far(added, held)
            raise _told_with(
                error, f"{done}{'; ' if done else ''}the message's categories are not set."
            ) from error
        if isinstance(result, Made | MadeBefore):
            added.append(name)
        else:
            held.append((name, result))
    if held:
        raise ProgramFailed(
            f"{_so_far(added, held)}, so the message's categories are not set yet. Once he has"
            " approved, setting them again finds the names on his list."
        )
    put = tuple(spelled.get(name.casefold(), name) for name in named)
    return categories_call(request.message, put, asked_by)


def _so_far(added: list[str], held: list[tuple[str, Held]]) -> str:
    """What the adds to his list have done so far, or "" where none was made or held."""
    parts = [f"{name!r} was added to his list" for name in added]
    parts += [f"{name!r} waits for his approval at prompt {each.prompt}" for name, each in held]
    return "; ".join(parts)


def _told_with(error: M365Error, more: str) -> M365Error:
    """An error of the same kind, so that it is answered as `error` is, whose text adds `more`."""
    text = f"{error} {more}"
    told = (
        SignInNeedsHim(error.sign_in, text)
        if isinstance(error, SignInNeedsHim)
        else type(error)(text)
    )
    told.status = error.status
    return told


def _once(names: tuple[str, ...]) -> tuple[str, ...]:
    """Each name once, at its first place and as first spelled."""
    seen: dict[str, str] = {}
    for name in names:
        seen.setdefault(name.casefold(), name)
    return tuple(seen.values())


def _flag_call(_: Submit, request: SetFlag, asked_by: Asker) -> Call:
    return flag_call(request.message, request.status, asked_by, start=request.start, due=request.due)


def _folder_messages(submit: Submit, request: ListFolder, asked_by: Asker) -> Listed:
    """Read by `list_newest_folder_messages`, which gives the newest first and cuts to the newest
    `_MOST_LISTED` before any sender's re-read, then cut to fewer where those would not fit one
    answer, with how many are left out (review FD 10). The call still fetches every page, so that
    the count is whole."""
    newest = list_newest_folder_messages(submit, request.folder, asked_by, _MOST_LISTED)
    kept = _fitting(tuple(reading.seen_listed(message) for message in newest.messages))
    return Listed(kept, more=newest.more + len(newest.messages) - len(kept))


def _no_result(_: object, __: str) -> None:
    return None


# The plain reads (E4.1b outcome 7): Mail 1, 4, 6, 7, 25, 26, 27, 58 and 61


@dataclass(frozen=True)
class ListMessages:
    """Every message in all his folders, each once (Mail 1). Its result is a `Listed`, cut as a
    folder's is."""


@dataclass(frozen=True)
class SearchRanked:
    """His messages that match words, the three Microsoft Search ranks most relevant first, then the
    rest newest first (Mail 4). Its result is a `Ranked`, cut where it would not fit one answer."""

    words: str
    """The words to search for, as Microsoft Search takes them."""


@dataclass(frozen=True)
class GetHeaders:
    """The internet headers of one message (Mail 6). Its result is a tuple of `Header`, in the
    order Graph gives them."""

    message: str
    """The message's ID."""


@dataclass(frozen=True)
class GetSource:
    """The MIME source of one message (Mail 7). Its result is a `Source`."""

    message: str
    """The message's ID."""


@dataclass(frozen=True)
class Source:
    """A message's MIME source as `reading.seen_source` gives it: its headers and its part
    structure, each text part with the text he would not see left out and every other part named
    by its type, file name and size, not its bytes (Mail 7, mail R-420; arrivals R-114). The parts
    are cut short where they would not fit one answer."""

    headers: tuple[Header, ...]
    parts: tuple[reading.SourcePart, ...]
    cut_short: bool
    """Whether parts after the last given are left out."""


@dataclass(frozen=True)
class ListFolders:
    """His folders at the top level (Mail 25). Its result is a tuple of `Folder`."""


@dataclass(frozen=True)
class ListSubfolders:
    """The folders under one folder (Mail 26). Its result is a tuple of `Folder`, each holding those
    under it as far down as asked."""

    folder: str
    """The folder's ID."""
    depth: int | None = None
    """How many levels down, at least one; None for all of them."""


@dataclass(frozen=True)
class GetFolder:
    """The name and counts of one folder (Mail 27). Its result is a `Folder`."""

    folder: str
    """The folder's ID or Graph's well-known name for it."""


@dataclass(frozen=True)
class GetConversation:
    """Every message of one conversation, in whichever folder it sits (Mail 58). Its result is a
    `Conversation`."""

    conversation: str
    """The conversation's ID."""


@dataclass(frozen=True)
class Conversation:
    """A conversation's messages in the order sent, as far as one answer gives them."""

    messages: tuple[ListedMessage, ...]
    more: int
    """How many of the conversation's messages, all sent after the last given, are left out."""


@dataclass(frozen=True)
class GetMailTips:
    """What Graph tells of recipients before a message is sent to them: an automatic reply, a full
    mailbox and whether each is inside his organisation (Mail 61). Its result is a tuple of
    `MailTips`, one for each address, in the order given."""

    addresses: tuple[str, ...]
    """The recipients' whole addresses."""


def _mailbox_messages(submit: Submit, _: ListMessages, asked_by: Asker) -> Listed:
    """Read by `list_newest_messages`, which cuts to `_MOST_LISTED` before any sender's re-read,
    then cut further as `_folder_messages` cuts a folder's, with how many are left out."""
    newest = list_newest_messages(submit, asked_by, _MOST_LISTED)
    kept = _fitting(tuple(reading.seen_listed(message) for message in newest.messages))
    return Listed(kept, more=newest.more + len(newest.messages) - len(kept))


def _ranked_search(submit: Submit, request: SearchRanked, asked_by: Asker) -> Ranked:
    """Read whole by `search_ranked`, and given only as far as its messages fit one answer; where
    any are left out, the result says that some may be missing."""
    found = search_ranked(submit, request.words, asked_by)
    seen = tuple(reading.seen_found(message) for message in found.messages)
    kept = _fitting(seen)
    if len(kept) == len(seen):
        return replace(found, messages=seen)
    return Ranked(kept, more=True, ranked_by_relevance=min(found.ranked_by_relevance, len(kept)))


def _headers_call(_: Submit, request: GetHeaders, asked_by: Asker) -> Call:
    return get_headers_call(request.message, asked_by)


def _headers(_: GetHeaders, answer: str) -> tuple[Header, ...]:
    """Each value marked as from others (`reading.seen_headers`)."""
    return reading.seen_headers(headers_in(answer))


def _source_call(_: Submit, request: GetSource, asked_by: Asker) -> Call:
    return get_source_call(request.message, asked_by)


def _source(_: GetSource, answer: str) -> Source:
    """Read as `get_source` reads it, then parsed by `reading.seen_source`, its headers and then
    its parts given as far as they fit one answer. A text part too long to fit is named without
    its text, as an attachment is, and the parts after it are still given (meta's review of the
    R-114 branch, low 6)."""
    seen = reading.seen_source(source_in(answer))
    headers = _fitting(seen.headers, _MOST_ANSWER_TEXT - _text_length(Source((), (), True)))
    room = _MOST_ANSWER_TEXT - _text_length(Source(headers, (), True))
    parts = _parts_fitting(seen.parts, room)
    cut_short = len(headers) < len(seen.headers) or len(parts) < len(seen.parts)
    return Source(headers, parts if len(headers) == len(seen.headers) else (), cut_short)


def _parts_fitting(
    parts: tuple[reading.SourcePart, ...], room: int
) -> tuple[reading.SourcePart, ...]:
    """The first of `parts` as far as they fit in `room`, each that would not fit with its text
    given without it."""
    given: list[reading.SourcePart] = []
    for part in parts:
        for each in (part, replace(part, text=None)):
            if _text_length(each) <= room:
                given.append(each)
                room -= _text_length(each)
                break
        else:
            break
    return tuple(given)


def _cut_to(text: str, room: int) -> str:
    """The start of `text` that runs to no more than `room` as a JSON string, in UTF-16 units."""
    end = 0
    for end, character in enumerate(text):
        room -= _string_length(character)
        if room < 0:
            return text[:end]
    return text


def _folders_call(_: Submit, __: ListFolders, asked_by: Asker) -> Call:
    return list_folders_call(asked_by)


def _folders(_: ListFolders, answer: str) -> tuple[Folder, ...]:
    return folders_in(answer)


def _subfolders(submit: Submit, request: ListSubfolders, asked_by: Asker) -> tuple[Folder, ...]:
    """Run whole by `list_subfolders`, whose checks of the ID and the depth come before its call."""
    return list_subfolders(submit, request.folder, asked_by, depth=request.depth)


def _one_folder_call(_: Submit, request: GetFolder, asked_by: Asker) -> Call:
    return get_folder_call(request.folder, asked_by)


def _one_folder(_: GetFolder, answer: str) -> Folder:
    return folder_in(answer)


def _conversation(submit: Submit, request: GetConversation, asked_by: Asker) -> Conversation:
    """Read whole by `get_conversation`, which may read a message again for its sender's address,
    and cut where its messages would not fit one answer, with how many are left out."""
    messages = get_conversation(submit, request.conversation, asked_by)
    kept = _fitting(tuple(reading.seen_listed(message) for message in messages))
    return Conversation(kept, more=len(messages) - len(kept))


def _mail_tips(submit: Submit, request: GetMailTips, asked_by: Asker) -> tuple[MailTips, ...]:
    """Run whole by `get_mail_tips`, which asks for each kind of tip in a call of its own. Each
    automatic reply, which its recipient wrote, is given as `reading.seen_tips` gives it."""
    return reading.seen_tips(get_mail_tips(submit, request.addresses, asked_by))


@dataclass(frozen=True)
class SetReminder:
    """Sets one message's reminder to a time (Mail 13). It has no result."""

    message: str
    """The message's ID."""
    time: datetime
    """When the reminder is to show, with its zone."""


@dataclass(frozen=True)
class SetImportance:
    """Sets the importance of one message or draft (Mail 16). It has no result."""

    message: str
    """The message's or the draft's ID."""
    importance: Literal["low", "normal", "high"]


@dataclass(frozen=True)
class MoveToFocusedOrOther:
    """Moves one message to Focused or to Other, and makes no override for its sender (Mail 53,
    R-361). It has no result."""

    message: str
    """The message's ID."""
    to: Literal["focused", "other"]


@dataclass(frozen=True)
class ListHisCategories:
    """His category list (Mail 15). Its result is a `ListedCategories`."""


@dataclass(frozen=True)
class ListedCategories:
    """His categories, as far as one answer gives them."""

    categories: tuple[Category, ...]
    more: int
    """How many of his categories, all after the last given, are left out."""


@dataclass(frozen=True)
class AddHisCategory:
    """Adds a category to his list (Mail 15). It has no result; his list gives its ID."""

    name: str
    """The category's name."""
    colour: str
    """Graph's name for its colour: `none`, or `preset0` to `preset24`."""


@dataclass(frozen=True)
class RecolourHisCategory:
    """Changes the colour of a category on his list (Mail 15). It has no result."""

    category: str
    """The category's ID."""
    colour: str
    """Graph's name for its colour: `none`, or `preset0` to `preset24`."""


@dataclass(frozen=True)
class DeleteHisCategory:
    """Deletes a category from his list, once he approves at its prompt (Mail 15). It has no
    result. A category cannot be renamed, so no kind asks for that (R-357)."""

    category: str
    """The category's ID."""


def _reminder_call(_: Submit, request: SetReminder, asked_by: Asker) -> Call:
    """A time without its zone is refused as invalid here, where the primitive would raise a
    `ValueError` that no answer reads."""
    if request.time.utcoffset() is None:
        raise NotFoundOrInvalid("the reminder's time needs its time zone")
    return reminder_call(request.message, request.time, asked_by)


def _importance_call(_: Submit, request: SetImportance, asked_by: Asker) -> Call:
    return importance_call(request.message, request.importance, asked_by)


def _focused_call(_: Submit, request: MoveToFocusedOrOther, asked_by: Asker) -> Call:
    return focused_call(request.message, request.to, asked_by)


def _list_categories_call(_: Submit, __: ListHisCategories, asked_by: Asker) -> Call:
    return category_list_call(ListCategories(), asked_by)


def _add_category_call(_: Submit, request: AddHisCategory, asked_by: Asker) -> Call:
    return category_list_call(AddCategory(request.name, request.colour), asked_by)


def _recolour_category_call(_: Submit, request: RecolourHisCategory, asked_by: Asker) -> Call:
    return category_list_call(RecolourCategory(request.category, request.colour), asked_by)


def _delete_category_call(_: Submit, request: DeleteHisCategory, asked_by: Asker) -> Call:
    """The call carries his list, read before it, from which the gate names the category."""
    return category_list_call(DeleteCategory(request.category), asked_by)


def _listed_categories(_: ListHisCategories, answer: str) -> object:
    """Read as `category_list` reads his list, in the order mgraphctl gives it, and cut where the
    rest would not fit one answer, with how many are left out."""
    categories = categories_in(answer)
    kept = _fitting(categories)
    return ListedCategories(kept, more=len(categories) - len(kept))


# Mail 51, 52 and 56: his Focused Inbox overrides and his inbox rules.


@dataclass(frozen=True)
class ListFocusedOverrides:
    """Each sender whose mail he has put always in Focused or always in Other (Mail 51). Its result
    is an `OverridesListed`."""


@dataclass(frozen=True)
class OverridesListed:
    """His Focused Inbox overrides, as far as one answer gives them."""

    overrides: tuple[FocusedOverride, ...]
    more: int
    """How many of his overrides, all after the last given, are left out."""


@dataclass(frozen=True)
class SetFocusedOverride:
    """Puts one sender's later mail always in Focused or always in Other, or takes his override for
    that sender off (Mail 52). It has no result; where his overrides already are as asked, nothing
    is changed and it is told as done before."""

    sender: str
    """The sender's one exact address."""
    classify_as: Classification | None
    """`focused` or `other`; None takes the override off."""


@dataclass(frozen=True)
class BlockSender:
    """Adds one address or domain to his blocked senders, once he approves at its prompt (Mail 55,
    R-362). It has no result; where it is already blocked, nothing is changed and it is told as done
    before."""

    sender: str
    """One address, or one domain as `domain.tld` or `@domain.tld`."""
    mailbox: str = field(default="", kw_only=True)
    """His own address, whose junk mail settings are changed, which `Tools` fills and a model does
    not give."""


@dataclass(frozen=True)
class ListInboxRules:
    """His inbox rules in the order they run (Mail 56). Its result is an `InboxRulesListed`."""


@dataclass(frozen=True)
class InboxRulesListed:
    """His inbox rules in the order they run, as far as one answer gives them."""

    rules: tuple[InboxRule, ...]
    more: int
    """How many of his rules, all later in the order than the last given, are left out."""


@dataclass(frozen=True)
class CreateInboxRule:
    """Makes a new inbox rule (Mail 56). It has no result."""

    fields: Mapping[str, object]
    """Graph's messageRule fields, its `displayName` among them."""


@dataclass(frozen=True)
class ChangeInboxRule:
    """Changes fields of one inbox rule (Mail 56). It has no result."""

    rule: str
    """The rule's ID."""
    fields: Mapping[str, object]
    """The messageRule fields to change, as Graph names them."""


@dataclass(frozen=True)
class TurnInboxRule:
    """Turns one inbox rule on or off (Mail 56). It has no result."""

    rule: str
    """The rule's ID."""
    on: bool
    """True to turn it on, False to turn it off."""


@dataclass(frozen=True)
class MoveInboxRule:
    """Moves one inbox rule to another place in the order the rules run (Mail 56). It has no
    result."""

    rule: str
    """The rule's ID."""
    sequence: int
    """Its new place in the order."""


@dataclass(frozen=True)
class DeleteInboxRule:
    """Deletes one inbox rule (Mail 56). It has no result."""

    rule: str
    """The rule's ID."""


type _RuleRequest = (
    CreateInboxRule | ChangeInboxRule | TurnInboxRule | MoveInboxRule | DeleteInboxRule
)


def _overrides_call(_: Submit, __: ListFocusedOverrides, asked_by: Asker) -> Call:
    return focused_overrides_list_call(asked_by)


def _overrides(_: ListFocusedOverrides, answer: str) -> object:
    """Read as `focused_overrides_list` reads it, each sender's address given the character pass
    (`reading.seen_overrides`), and cut where they would not fit one answer, with how many are left
    out."""
    overrides = reading.seen_overrides(focused_overrides_in(answer))
    kept = _fitting(overrides)
    return OverridesListed(kept, more=len(overrides) - len(kept))


def _set_override(
    submit: Submit, request: SetFocusedOverride, asked_by: Asker
) -> MadeBefore | Held | None:
    """The primitive, which lists his overrides and then makes the one change, if any, they need.
    The change made is told as having no result."""
    result = focused_override_change(submit, request.sender, request.classify_as, asked_by)
    return None if isinstance(result, Made) else result


def _block_sender(
    submit: Submit, request: BlockSender, asked_by: Asker
) -> MadeBefore | Held | None:
    """The primitive, which reads his junk mail settings and then makes the one change, if any. The
    change made is told as having no result."""
    if not request.mailbox:
        raise ProgramFailed("his own address is not set, so no sender was blocked")
    result = sender_block(submit, request.sender, asked_by, mailbox=request.mailbox)
    return None if isinstance(result, Made) else result


def _block_refused(error: M365Error) -> NotDone | None:
    """R-362: Exchange refusing the block he approved, in the same words as a refusal before it."""
    # Imported here: `requests` imports this module, so a top-level import is a cycle.
    from stevens_assistant.requests.answers import NotDone, Reason

    if not isinstance(error, NoPermission):
        return None
    return NotDone(Reason.NO_PERMISSION, str(block_refusal(error)))


def _no_held_result(_: Call, __: str) -> None:
    """A held change that he approved has no result."""
    return None


def _rules_call(_: Submit, __: ListInboxRules, asked_by: Asker) -> Call:
    return inbox_rules_call(ListRules(), asked_by)


def _rules(_: ListInboxRules, answer: str) -> object:
    """Read as `inbox_rules` reads them, in the order they run, each rule's names and addresses given
    the character pass (`reading.seen_rules`), and cut where they would not fit one answer, with how
    many are left out."""
    rules = reading.seen_rules(inbox_rules_in(answer))
    kept = _fitting(rules)
    return InboxRulesListed(kept, more=len(rules) - len(kept))


def _rule_change_call(submit: Submit, request: _RuleRequest, asked_by: Asker) -> Call:
    """As `change_rules` does: his rules are listed first, and the change carries the reads that
    list plans, which `writes` makes again for its effect and his prompt. A change without them
    would be unknown, and so neither put to him nor made. Built once before the list, so that what
    the primitive refuses is refused before any call."""
    change = _rule_change(request)
    inbox_rules_call(change, asked_by)
    listed = inbox_rules(submit, ListRules(), asked_by)
    return inbox_rules_call(change, asked_by, listed=listed)


def _rule_change(request: _RuleRequest) -> RuleChange:
    match request:
        case CreateInboxRule(fields):
            return CreateRule(fields)
        case ChangeInboxRule(rule, fields):
            return ChangeRule(rule, fields)
        case TurnInboxRule(rule, on):
            return TurnRule(rule, on)
        case MoveInboxRule(rule, sequence):
            return MoveRule(rule, sequence)
        case DeleteInboxRule(rule):
            return DeleteRule(rule)


# Mail 59 and 60, the change reads, and Mail 57, the archive read


class ReaderMarks(Protocol):
    """The marks of the readers of changes, the records store's `reader_marks`, as the core gives
    them (`records.marks.RecordsMarks`). A name says whose mark it is and over what."""

    def mark(self, name: str) -> str | None:
        """The mark last kept under `name`, or None where none was."""
        ...

    def keep(self, name: str, mark: str) -> None:
        """Keeps `mark` under `name`, in place of the one before."""
        ...


_HIM = "him"
"""The one reader of mail's changes all his own requests share (R-316, R-317). Its names are apart
from those of the pass that finds changes (`delta:mail:...`, `new_mail:inbox`), so that neither's
read moves the other's mark."""


@dataclass(frozen=True)
class ReadFolderChanges:
    """What changed among one folder's messages since his own requests last read them, Mail 59:
    every message where they never have, or where Graph no longer takes the mark. Its result is a
    `MessagesChanged`, and his mark moves on only once he is given it whole."""

    folder: str
    """The folder's ID or Graph's well-known name for it. His mark is kept under the name as given,
    so a folder named both ways has two."""


@dataclass(frozen=True)
class ReadFolderListChanges:
    """What changed among his folders since his own requests last read them, Mail 60: every folder
    where they never have, or where Graph no longer takes the mark. Its result is a
    `FoldersChanged`, and his mark moves on only once he is given it whole."""


@dataclass(frozen=True)
class MessagesChanged:
    """The changes a read of one folder gave, in Graph's order, as far as one answer gives them."""

    changes: tuple[MessageChange, ...]
    full: bool
    """No mark was used, so `changes` hold every message in the folder."""
    cut_short: bool
    """Changes after the last given are left out, because they would not fit one answer. Where
    `full`, his mark still moves on once he is given it, because the folder's existing messages are
    found by listing it; otherwise a folder whose whole read never fits would be read whole each
    time and never move on (meta's review of E4.1b item 7, 1). Where not `full`, his mark is not
    moved, because Graph's new mark is past every change, those left out too; the next read gives
    the same changes again."""
    more: int
    """How many changes after the last given are left out; 0 where `cut_short` is false. Where
    `full`, these are messages already in the folder that no list reaches past its newest 100
    (meta's note of 2026-12-22 22:23, 2)."""


@dataclass(frozen=True)
class FoldersChanged:
    """As `MessagesChanged`, for his folder list, whose existing folders are found by listing
    them."""

    changes: tuple[FolderChange, ...]
    full: bool
    cut_short: bool
    more: int


def _folder_changes(
    marks: ReaderMarks, submit: Submit, request: ReadFolderChanges, asked_by: Asker
) -> object:
    # Built first, because it refuses what is not a folder's ID before the ID goes into a name.
    folder_changes_call(request.folder, None, asked_by)
    reader = f"mail:{_HIM}:folder:{request.folder}"
    # Cut by length before the senders' re-reads, and fitted again after, because his SMTP address
    # can run longer than the internal form it replaces (meta's note of 2026-12-22 22:57, 2).
    read = folder_changes(
        submit,
        request.folder,
        marks.mark(reader),
        asked_by,
        keep=lambda changes: len(_fitting(changes)),
    )
    given = _fitting(tuple(reading.seen_change(change) for change in read.changes))
    more = read.left_out + len(read.changes) - len(given)
    cut_short = more > 0
    return _kept_once_given(
        MessagesChanged(given, read.full, cut_short, more),
        marks,
        reader,
        read.mark,
        cut_short,
        read.full,
    )


def _folder_list_changes(
    marks: ReaderMarks, submit: Submit, _: ReadFolderListChanges, asked_by: Asker
) -> object:
    reader = f"mail:{_HIM}:folders"
    read = folder_list_changes(submit, marks.mark(reader), asked_by)
    given = _fitting(read.changes)
    cut_short = len(given) < len(read.changes)
    more = len(read.changes) - len(given)
    return _kept_once_given(
        FoldersChanged(given, read.full, cut_short, more),
        marks,
        reader,
        read.mark,
        cut_short,
        read.full,
    )


def _kept_once_given(
    result: object, marks: ReaderMarks, reader: str, mark: str, cut_short: bool, full: bool
) -> object:
    """The result, whose mark is kept once it has been given to him (meta's review of E9.2 F1, 1).
    A result cut short from a mark keeps none, because Graph gives no mark for the changes given
    alone; a full read cut short keeps Graph's, because what it leaves out is found by listing
    (meta's review of E4.1b item 7, 1)."""
    if cut_short and not full:
        return result
    return OnceGiven(result, partial(marks.keep, reader, mark))


def _no_marks(_: Submit, __: object, ___: Asker) -> object:
    raise ProgramFailed("what has changed cannot be read: nothing here keeps his last look")


@dataclass(frozen=True)
class ReadArchive:
    """A read of his archive mailbox, Mail 57: with neither ID, the folders at its top; with a
    folder's ID, its subfolders and messages; with a message's ID, that message whole. Its result is
    an `ArchivePlace` or an `ArchivedRead`. It needs User.Read.All, which waits for an
    administrator's approval; until then it fails with an error that says so (mail design,
    Sign-ins)."""

    folder: str | None = None
    """The ID of a folder of the archive."""
    message: str | None = None
    """The ID of a message of the archive; not given with `folder`."""


@dataclass(frozen=True)
class ArchivePlace:
    """What one place of the archive holds, as far as one answer gives it."""

    folders: tuple[Folder, ...]
    messages: tuple[ListedMessage, ...]
    """The newest first."""
    more_folders: int
    """How many of its folders, after the last given, are left out."""
    more_messages: int
    """How many of its messages, all older than the last given, are left out."""


@dataclass(frozen=True)
class ArchivedRead:
    """A message of the archive with its whole text, cut where it would not fit one answer."""

    message: ListedMessage
    cc: tuple[str, ...]
    text: str
    text_cut_short: bool


def _archive(submit: Submit, request: ReadArchive, asked_by: Asker) -> object:
    if request.folder is not None and request.message is not None:
        raise NotFoundOrInvalid("the archive is read by a folder's ID or a message's, not both")
    read = read_archive(submit, asked_by, folder=request.folder, item=request.message)
    if isinstance(read, ArchivedMessage):
        return _archived_read(read)
    return _archive_place(read)


def _archive_place(read: ArchiveContents) -> ArchivePlace:
    """The folders first, then the messages in the room they leave."""
    folders = _fitting(read.folders)
    room = _MOST_ANSWER_TEXT - sum(_text_length(folder) for folder in folders)
    messages = _fitting(tuple(reading.seen_listed(message) for message in read.messages), room)
    return ArchivePlace(
        folders,
        messages,
        more_folders=len(read.folders) - len(folders),
        more_messages=len(read.messages) - len(messages),
    )


def _archived_read(read: ArchivedMessage) -> ArchivedRead:
    """As `_message` gives and cuts a message's text, read from its HTML."""
    cc = reading.addresses(read.cc)
    whole = ArchivedRead(reading.seen_listed(read.message), cc, "", text_cut_short=False)
    visible = None if read.text is None else reading.visible_body(read.text)
    if visible is None:
        return replace(whole, text=reading.UNCHECKED)
    room = _MOST_ANSWER_TEXT - _text_length(replace(whole, text="", text_cut_short=True))
    text, cut_short = _marked_within("body", visible, room)
    return replace(whole, text=text, text_cut_short=cut_short)


# The attachment reads (mail R-308 to R-310): Mail 8, 9 and 10


@dataclass(frozen=True)
class ListMessageAttachments:
    """The attachments of one message, inline images and attached messages included, without their
    content (Mail 8). Its result is a tuple of `MessageAttachment`, each name and content type
    marked as from others."""

    message: str
    """The message's ID."""


@dataclass(frozen=True)
class GetMessageAttachment:
    """One attachment's details, without its content (Mail 9). Its result is a
    `MessageAttachment`, its name and content type marked as from others."""

    message: str
    """The message's ID."""
    attachment: str
    """The attachment's ID, as the list of the message's attachments gives it."""


@dataclass(frozen=True)
class SaveMessageAttachment:
    """One attachment saved into the working folder, an attached message as a message file
    (Mail 10). Its result is the saved file's path as the working folder's own tools take it:
    relative to the folder, with forward slashes. For a link, which holds no content, nothing is
    saved and its result is a `Link`, its address marked as from others."""

    message: str
    """The message's ID."""
    attachment: str
    """The attachment's ID, as the list of the message's attachments gives it."""


def _seen_attachment(attachment: MessageAttachment) -> MessageAttachment:
    """The name and the content type marked: whoever sent the attachment wrote both. An empty one
    stays as it is."""
    content_type = attachment.content_type
    return replace(
        attachment,
        name=reading.marked("name", attachment.name) if attachment.name else attachment.name,
        content_type=reading.marked("content-type", content_type) if content_type else content_type,
    )


def _attachments_call(_: Submit, request: ListMessageAttachments, asked_by: Asker) -> Call:
    return list_attachments_call(request.message, asked_by)


def _attachments(_: object, answer: str) -> tuple[MessageAttachment, ...]:
    return tuple(_seen_attachment(each) for each in attachments_in(answer))


def _attachment_call(_: Submit, request: GetMessageAttachment, asked_by: Asker) -> Call:
    return get_attachment_call(request.message, request.attachment, asked_by)


def _attachment(_: object, answer: str) -> MessageAttachment:
    return _seen_attachment(attachment_in(answer))


def _save_attachment(
    folder: WorkFolder, submit: Submit, request: SaveMessageAttachment, asked_by: Asker
) -> str | Link | Held | GivenBefore:
    """Saved by the primitive. A save made before under the same request is given with the file it
    wrote, as C22's is; what `submit` gave for a save it held is given as it is."""
    saved = download_attachment(submit, request.message, request.attachment, folder, asked_by)
    if isinstance(saved, Link):
        return Link(reading.marked("link", saved.url))
    if isinstance(saved, SavedBefore):
        work = saved.done.work
        return GivenBefore(folder.named(saved.path), None if work is None else work.finished)
    if isinstance(saved, Path):
        return folder.named(saved)
    return saved


def _saved_to(folder: WorkFolder, call: Call, _: str) -> str:
    """Where a save held for his approval wrote the file: the path its call gave mgraphctl."""
    arguments = call.command.arguments
    return folder.named(Path(arguments[arguments.index("--output") + 1]))


@dataclass(frozen=True)
class RunWhole:
    """How a kind of request on many messages is carried out: whole, by its operation, which makes
    each call through the steps' `submit` or its run, may hold calls for his approval, and gives its
    own answer. Neither `OneCall`, which makes one call, nor `ReadWhole`, which is for reads alone,
    fits it."""

    run: Callable[[FilingSteps, FileMany, Asker], Filed]
    read: Callable[[str], object]
    """Turns the route's answer to a call on one message into the result, where the request
    selected one message and so made its one call alone."""


CARRIED_OUT_BY: Mapping[type, OneCall[Any, Any] | ReadWhole[Any] | RunWhole] = {
    ListFolder: ReadWhole(_folder_messages),
    SendDraft: OneCall(_send_call, _no_result),
    MoveMessage: OneCall(_move_call, _moved_message),
    ArchiveMessage: OneCall(_archive_call, _moved_message),
    DeleteMessage: OneCall(_delete_call, _moved_message),
    FileMany: RunWhole(file_many, moved_message_in),
    GetMessage: OneCall(_get_call, _message),
    SearchMessages: ReadWhole(_searched),
    MarkRead: OneCall(_read_state_call, _no_result),
    SetCategories: OneCall(_categories_call, _no_result),
    SetFlag: OneCall(_flag_call, _no_result),
    ListMessages: ReadWhole(_mailbox_messages),
    SearchRanked: ReadWhole(_ranked_search),
    GetHeaders: OneCall(_headers_call, _headers),
    GetSource: OneCall(_source_call, _source),
    ListFolders: OneCall(_folders_call, _folders),
    ListSubfolders: ReadWhole(_subfolders),
    GetFolder: OneCall(_one_folder_call, _one_folder),
    GetConversation: ReadWhole(_conversation),
    GetMailTips: ReadWhole(_mail_tips),
    SetReminder: OneCall(_reminder_call, _no_result),
    SetImportance: OneCall(_importance_call, _no_result),
    MoveToFocusedOrOther: OneCall(_focused_call, _no_result),
    ListHisCategories: OneCall(_list_categories_call, _listed_categories),
    AddHisCategory: OneCall(_add_category_call, _no_result),
    RecolourHisCategory: OneCall(_recolour_category_call, _no_result),
    DeleteHisCategory: OneCall(_delete_category_call, _no_result),
    ListFocusedOverrides: OneCall(_overrides_call, _overrides),
    SetFocusedOverride: ReadWhole(_set_override, held=_no_held_result),
    BlockSender: ReadWhole(_block_sender, held=_no_held_result, refused=_block_refused),
    ListInboxRules: OneCall(_rules_call, _rules),
    CreateInboxRule: OneCall(_rule_change_call, _no_result),
    ChangeInboxRule: OneCall(_rule_change_call, _no_result),
    TurnInboxRule: OneCall(_rule_change_call, _no_result),
    MoveInboxRule: OneCall(_rule_change_call, _no_result),
    DeleteInboxRule: OneCall(_rule_change_call, _no_result),
    ReadFolderChanges: ReadWhole(_no_marks),
    ReadFolderListChanges: ReadWhole(_no_marks),
    ReadArchive: ReadWhole(_archive),
    ListMessageAttachments: OneCall(_attachments_call, _attachments),
    GetMessageAttachment: OneCall(_attachment_call, _attachment),
}
"""`ReadFolderChanges` and `ReadFolderListChanges` need the readers' marks: `carried_out_with`
gives their entries that have them. `SaveMessageAttachment` needs the working folder, so it has no
entry here: `carried_out_in` gives it, as the calendar's gives C22's save."""


def carried_out_with(marks: ReaderMarks) -> Mapping[type, ReadWhole[Any]]:
    """The entries that need the readers' marks, for `Requests` to put over the table's."""
    return {
        ReadFolderChanges: ReadWhole(partial(_folder_changes, marks)),
        ReadFolderListChanges: ReadWhole(partial(_folder_list_changes, marks)),
    }


def carried_out_in(folder: WorkFolder) -> Mapping[type, ReadWhole[Any]]:
    """The entries that need the working folder, for `Requests` to add to its table."""
    return {
        SaveMessageAttachment: ReadWhole(
            partial(_save_attachment, folder), held=partial(_saved_to, folder)
        ),
    }
