"""The mail primitives (Stevens project, `docs/areas/assistant/areas/mail/design/mail.md` and
`docs/areas/assistant/areas/mail/areas/writing/design/mail-writing.md`): one function per action.

Each has a function that builds its `Call` and, where its answer is read, one that reads it. The
primitive joins them around `submit`, which is `writes.submit` or a chain that ends in it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Literal, cast
from zoneinfo import ZoneInfo

from stevens_assistant.calls import Asker, Call, Command, ItemVersion, Message, Route
from stevens_assistant.gate import Waiting
from stevens_assistant.m365.errors import NotFoundOrInvalid, OutcomeUnknown, ProgramFailed
from stevens_assistant.records import Work
from stevens_assistant.writes import AlreadyDone, Done, DraftNotRead, DryRun, Result
from stevens_assistant.writes.effects import ZONE, is_graph_id
from stevens_assistant.writes.from_others import texts_read
from stevens_assistant.writes.messages import Draft, draft_in, read_draft

type Submit = Callable[[Call], Result]

_PAGE_SIZE = 500

_LISTED_FIELDS = (
    "id",
    "changeKey",
    "internetMessageId",
    "subject",
    "from",
    "toRecipients",
    "receivedDateTime",
    "isRead",
    "hasAttachments",
    "bodyPreview",
)

_NEWEST_FIRST = "receivedDateTime desc"

IMMUTABLE_IDS = ("--header", 'Prefer: IdType="ImmutableId"')
"""The option by which mgraphctl `api` asks Graph to name each message by its immutable ID, which a
move leaves unchanged; it holds for the one request it is sent with (records R-66)."""

_HEADERS_FIELD = "internetMessageHeaders"

_HEADERS_PAGE_SIZE = 250
"""Messages a page of a list with headers holds: a message with them adds up to about 17.5 KB
(T103), so a page stays under about 4.5 MB."""

_GRAPH = "https://graph.microsoft.com/v1.0"

_NO_SUBJECT = "(no subject)"
"""What mgraphctl writes for an empty subject."""


@dataclass(frozen=True)
class Header:
    """One internet header of a message, as Graph's `internetMessageHeaders` gives it."""

    name: str
    value: str


@dataclass(frozen=True)
class ListedMessage:
    """A message as a folder's list gives it, without its whole text."""

    item: ItemVersion
    internet_message_id: str | None
    subject: str
    sender: str | None
    to: tuple[str, ...]
    received: datetime
    read: bool
    has_attachments: bool
    preview: str
    folder: str | None = None
    """Its folder's ID, where the list was asked for it, as Mail 1 asks."""
    cc: tuple[str, ...] = ()
    sent: datetime | None = None
    """When it was sent, where the list was asked for it and gives it; a draft gives none."""
    headers: tuple[Header, ...] | None = None
    """Its internet headers in Graph's order, where the list was asked for them, and empty where the
    message has none, as his own sent copies and drafts have none (T103). None where the list was
    not asked for them, so that a caller that forgot to ask cannot take a message for one with none
    (the reviewer's low 2 on `lane-f/new-mail-404`)."""
    conversation: str | None = None
    """Graph's `conversationId`, where the list was asked for it, as Mail 1 asks."""
    names: tuple[tuple[str, str], ...] = ()
    """The display name its From, To and Cc fields give each address, where they give one
    (`display_names`); `name_of` finds an address's."""


# Mail 2, the messages of one folder


def list_folder_messages(
    submit: Submit, folder: str, asked_by: Asker, *, with_headers: bool = False
) -> tuple[ListedMessage, ...]:
    """Every message of `folder`, the newest first. `folder` is its ID or Graph's well-known name for
    it, never the name he sees. `with_headers` gives each message its internet headers."""
    if with_headers:
        if not is_graph_id(folder):
            raise NotFoundOrInvalid("this is not the ID of a folder")
        named = re.escape(folder)
        listed = listed_pages(
            submit,
            f"/me/mailFolders/{folder}/messages",
            rf"/me/(?i:mailFolders)(/{named}|\('{named}'\))/messages",
            _LISTED_FIELDS,
            asked_by,
        )
    else:
        listed = folder_messages_in(_read(submit, folder_messages_call(folder, asked_by)))
    return with_smtp_senders(submit, listed, asked_by)


def listed_pages(
    submit: Submit,
    path: str,
    link_path: str,
    fields: tuple[str, ...],
    asked_by: Asker,
    *,
    immutable_ids: bool = False,
) -> tuple[ListedMessage, ...]:
    """Every message of the list at `path`, the newest first, each with its headers, one mgraphctl
    `api` call a page. softeria's `fetchAllPages` would give the whole list in one answer, which
    with headers could run to hundreds of MB for his mailbox. A next link is followed only where it
    is a v1.0 link with a query to a path that matches the pattern `link_path`, because the call
    carries his token. Raises `ProgramFailed` for any other link or an answer that is no list.
    `immutable_ids` sends `IMMUTABLE_IDS` with every page's request."""
    header = IMMUTABLE_IDS if immutable_ids else ()
    query = (
        f"$select={','.join((*fields, _HEADERS_FIELD))}",
        f"$orderby={_NEWEST_FIRST}",
        f"$top={_HEADERS_PAGE_SIZE}",
    )
    first = ("GET", path, *(part for text in query for part in ("--query", text)), *header, "--json")
    link: str | None = None
    followed: set[str] = set()
    messages: list[ListedMessage] = []
    while True:
        arguments = first if link is None else ("GET", link, *header, "--json")
        answer = _read(submit, Call(Command(Route.MGRAPHCTL, "api", arguments), asked_by))
        page, link = _listed_page(answer)
        messages += page
        if link is None:
            break
        if re.fullmatch(re.escape(_GRAPH) + link_path + r"\?[^#\s]+", link) is None:
            raise ProgramFailed("Graph's link to the list's next page is not one to follow")
        if link in followed:  # Followed again, it would page for ever.
            raise ProgramFailed("Graph gave a next page it had given before")
        followed.add(link)
    # Mail that arrives during the paging moves the pages on, so two can hold the same message.
    return tuple({message.item.item: message for message in messages}.values())


def _listed_page(answer: str) -> tuple[list[ListedMessage], str | None]:
    try:
        listing: Any = json.loads(answer)
        link = listing.get("@odata.nextLink")
        if not isinstance(link, str | None):
            raise ProgramFailed("mgraphctl's answer is not a page of messages")
        return [_listed(message, with_headers=True) for message in listing["value"]], link
    except UnreadableTime as error:
        raise ProgramFailed("mgraphctl's answer gives a time that cannot be read") from error
    except (ValueError, LookupError, TypeError, AttributeError, RecursionError) as error:
        raise ProgramFailed("mgraphctl's answer is not a page of messages") from error


def folder_messages_call(folder: str, asked_by: Asker) -> Call:
    if not is_graph_id(folder):  # `..`, for one, would list the whole mailbox.
        raise NotFoundOrInvalid("this is not the ID of a folder")
    inputs = {
        "mailFolderId": folder,
        "fetchAllPages": True,
        "top": _PAGE_SIZE,
        "select": ",".join(_LISTED_FIELDS),
        "orderby": _NEWEST_FIRST,
    }
    return Call(Command.of_inputs(Route.SOFTERIA, "list-mail-folder-messages", inputs), asked_by)


def folder_messages_in(answer: str) -> tuple[ListedMessage, ...]:
    """Raises `ProgramFailed` where the answer is no list, or not the whole of one."""
    try:
        listing: Any = json.loads(answer)
        # softeria leaves the link in where it stopped before the last page.
        if "@odata.nextLink" in listing:
            raise ProgramFailed("softeria's list of the folder is not whole")
        messages = [_listed(message, with_headers=False) for message in listing["value"]]
    except UnreadableTime as error:
        raise ProgramFailed("softeria's answer gives a time that cannot be read") from error
    except (ValueError, LookupError, TypeError, AttributeError, RecursionError) as error:
        raise ProgramFailed("softeria's answer is not a list of messages") from error
    # Mail that arrives during the paging moves the pages on, so two can hold the same message.
    return tuple({message.item.item: message for message in messages}.values())


def _listed(message: dict[str, Any], *, with_headers: bool) -> ListedMessage:
    """A draft may lack any field but the first three read here. `with_headers` says whether the
    list asked for the headers."""
    return ListedMessage(
        item=ItemVersion(message["id"], message["changeKey"]),
        received=read_time(message["receivedDateTime"]),
        internet_message_id=message.get("internetMessageId"),
        subject=message.get("subject") or "",
        sender=_address(message.get("from")),
        to=tuple(
            address
            for recipient in message.get("toRecipients") or ()
            if (address := _address(recipient)) is not None
        ),
        read=bool(message.get("isRead")),
        has_attachments=bool(message.get("hasAttachments")),
        preview=message.get("bodyPreview") or "",
        folder=message.get("parentFolderId"),
        cc=tuple(
            address
            for recipient in message.get("ccRecipients") or ()
            if (address := _address(recipient)) is not None
        ),
        sent=_sent(message),
        headers=headers_of(message) if with_headers else None,
        conversation=message.get("conversationId"),
        names=display_names(message),
    )


def display_names(message: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    """The display name Graph gives each address of a message's From, To and Cc fields, keyed by
    the address in lower case. Graph gives the address itself, an empty name or none where the
    header held no name, and none of those is kept."""
    people = (
        message.get("from"),
        *(message.get("toRecipients") or ()),
        *(message.get("ccRecipients") or ()),
    )
    found: dict[str, str] = {}
    for person in people:
        match person:
            case {"emailAddress": {"address": str(address), "name": str(name)}}:
                name = name.strip()
                if name and name.casefold() != address.casefold():
                    found.setdefault(address.casefold(), name)
            case _:
                pass
    return tuple(found.items())


def name_of(names: tuple[tuple[str, str], ...], address: str) -> str | None:
    """The display name `names` holds for `address`, whatever the case of its letters."""
    return dict(names).get(address.casefold())


def headers_of(message: dict[str, Any]) -> tuple[Header, ...]:
    """The message's internet headers, none where Graph leaves the property out. Raises `TypeError`
    or `LookupError` where they are not rows of a name and a value."""
    rows = message.get(_HEADERS_FIELD)
    if rows is None:
        return ()
    if not isinstance(rows, list):
        raise TypeError("the headers are not a list")
    pairs: list[tuple[object, object]] = [
        (row["name"], row["value"]) for row in cast("list[Any]", rows)
    ]
    headers: list[Header] = []
    for name, value in pairs:
        if not (isinstance(name, str) and isinstance(value, str)):
            raise TypeError("a header's name or value is not text")
        headers.append(Header(name, value))
    return tuple(headers)


class UnreadableTime(ValueError):
    """A time in softeria's answer that cannot be read, which fails the read with its own error."""


def _sent(message: dict[str, Any]) -> datetime | None:
    """When the message was sent, or None for a draft, which gives none, or where the call did not
    ask for it. A time that cannot be read fails the whole read (mail design, "Order of steps" 4)."""
    sent = message.get("sentDateTime")
    return read_time(sent) if sent else None


def read_time(given: Any) -> datetime:
    """A time softeria or mgraphctl gave; one that cannot be read raises `UnreadableTime`, so that the
    read fails with "a time that cannot be read"."""
    try:
        return datetime.fromisoformat(given)
    except (ValueError, TypeError) as error:
        raise UnreadableTime(given) from error


def _address(person: Any) -> str | None:
    match person:
        case {"emailAddress": {"address": str(address)}}:
            return address
        case _:
            return None


# His SMTP address in place of Exchange's internal one (Stevens T96 and T97)


def is_internal_address(address: str | None) -> bool:
    """Exchange's internal form, `/O=EXCHANGELABS/…`, which Graph's lists and delta give as `from`
    on some of his own Sent Items copies (Stevens T96). In his mailbox it names him: mail from a
    colleague lists with the colleague's SMTP address (T97, answer 4)."""
    return address is not None and address[:3].upper() == "/O="


def sender_call(message: str, asked_by: Asker) -> Call:
    """The read of one message by its ID, which gives his SMTP address as `from` where a list gave
    the internal form (T97, answer 1). Neither SMTP property gives it on those messages."""
    inputs = {"messageId": message, "select": "id,from"}
    return Call(Command.of_inputs(Route.SOFTERIA, "get-mail-message", inputs), asked_by)


def smtp_sender(submit: Submit, message: str, sender: str | None, asked_by: Asker) -> str | None:
    """`sender`, or, where it is the internal form, the address the message's own read gives. The
    internal form stays where that read gives no other or the message has gone since it was listed,
    so a read never fails for it."""
    if not is_internal_address(sender) or not is_graph_id(message):
        return sender
    try:
        answer: Any = json.loads(_read(submit, sender_call(message, asked_by)))
    except NotFoundOrInvalid:
        return sender
    except ValueError as error:
        raise ProgramFailed("softeria's answer is not a message") from error
    found = _address(cast("dict[str, Any]", answer).get("from")) if isinstance(answer, dict) else None
    return sender if found is None or is_internal_address(found) else found


def with_smtp_senders(
    submit: Submit, messages: tuple[ListedMessage, ...], asked_by: Asker
) -> tuple[ListedMessage, ...]:
    """`messages`, each internal sender replaced as `smtp_sender` does: one read per such message."""
    return tuple(
        replace(message, sender=smtp_sender(submit, message.item.item, message.sender, asked_by))
        if is_internal_address(message.sender)
        else message
        for message in messages
    )


# Mail 35, a new draft


def draft_create(
    submit: Submit,
    message: Message,
    asked_by: Asker,
    *,
    importance: Literal["low", "normal", "high"] = "normal",
) -> Result:
    """Puts `message`, whose text is plain text, in his Drafts; nothing is sent. `draft_made` gives
    the draft's ID from the result."""
    return submit(draft_call(message, asked_by, importance=importance))


def draft_call(
    message: Message,
    asked_by: Asker,
    *,
    importance: Literal["low", "normal", "high"] = "normal",
) -> Call:
    """The call's content is the draft as mgraphctl will write it. Raises `NotFoundOrInvalid` for
    recipients it would change or refuse."""
    # mgraphctl writes text only and has no option for reply-to or sender (`mgraphctl.G30`).
    if message.quoted or message.attachments or message.reply_to or message.sender is not None:
        raise ValueError("a new draft carries only its text")
    if message.body_type != "text":
        raise ValueError("a new draft carries only its text, as plain text")
    if message.importance not in ("normal", importance):
        raise ValueError("the draft's importance is not the one it is written with")
    if not message.to:
        raise NotFoundOrInvalid("a draft needs at least one recipient")
    for address in (*message.to, *message.cc, *message.bcc):
        if not address or address != address.strip() or "," in address:
            raise NotFoundOrInvalid(f"{address!r} is not one address")
    message = replace(message, subject=message.subject or _NO_SUBJECT, importance=importance)
    arguments = (
        *_each("--to", message.to),
        *_each("--cc", message.cc),
        *_each("--bcc", message.bcc),
        *("--subject", message.subject, "--importance", importance),
        *("--body-file", "-", "--json"),
    )
    return Call(
        Command(Route.MGRAPHCTL, "mail drafts create", arguments), asked_by, content=message
    )


def draft_made(result: Result) -> ItemVersion:
    """The new draft, or the one the same request made before. Raises `OutcomeUnknown` where the
    answer named none, because it may be in his Drafts."""
    match result:
        case Done(items=items) | AlreadyDone(work=Work(items=items)):
            pass
        case AlreadyDone():
            items = ()
        case Waiting():
            raise TypeError("a new draft was held for his approval, which it never needs")
    if not items:
        raise OutcomeUnknown("mgraphctl did not say which draft it made")
    return items[0]


def _each(option: str, addresses: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(part for address in addresses for part in (option, address))


# Mail 41, the send of a draft


def draft_send(
    submit: Submit,
    draft: str,
    asked_by: Asker,
    *,
    prepared: int | None = None,
    zone: ZoneInfo | None = None,
) -> Result:
    """Reads the draft with the ID `draft` and sends it as read, once he approves that. `prepared` is
    the number of the prepared entry the send carries out, and `zone` his mailbox's, as
    `draft_send_call` takes it. Repeated under the same request after the draft went, it is
    already done; an item that is no draft and was not sent so is refused by `submit`.

    Under a dry run, the read's own dry run is returned, because a read's dry run is not made
    (`docs/design/writes.md`, Data) and no send can be built without the draft; a `submit` that
    makes the read and dry-runs only the send returns the send's dry run, with its prompt."""
    read = submit(read_draft(draft, asked_by))
    if isinstance(read, DryRun):
        return read
    # The read is made once: the call is built from its answer, which this `submit` gives again.
    send = draft_send_call(lambda _: read, draft, asked_by, prepared=prepared, zone=zone)
    return submit(send)


def draft_send_call(
    submit: Submit,
    draft: str,
    asked_by: Asker,
    *,
    prepared: int | None = None,
    zone: ZoneInfo | None = None,
) -> Call:
    """The send of the draft with the ID `draft`, which it reads through `submit`. Raises
    `TypeError` where the read is not done, a dry run's included. Where the item reads back as no
    draft, the send is built with no content, by the ID Graph answered the read with: `writes` keys a
    send without its content, so the repeat of a send that went under the same request is found
    done, and refuses any other such send before the gate, since a draft can be sent only once
    (E4.3, the lead's decision on the repeated `draft_send`). Whether the draft's `from` is his is
    `writes`' to check (writing spec R-349).

    Where `zone`, his mailbox's from `mailbox_zone`, is given, the send names it as mgraphctl's
    root option `--tz`, which `api` sends nothing for (`mgraphctl.G28`), so that the prompt shows a
    send time in his zone and the digest covers it (`gate.prompts._goes_at`). It is named on a draft
    that does not wait too, so that a send time given to the draft after his approval is put to him
    again in his zone (project R-125) rather than refused. With no zone, the prompt of a draft that
    waits refuses the send rather than show the time unlabelled. Raises `ValueError` for a zone with no IANA name for `--tz` to carry."""
    # The stubs type `key` as text, but a zone loaded from a file has None.
    if zone is not None and not ZONE.fullmatch(zone.key or ""):
        raise ValueError("the zone to show the send time in has no IANA name")
    try:
        answer = _read(submit, read_draft(draft, asked_by))
    except NotFoundOrInvalid as refused:  # Nothing showed the draft (round-4 review, low 2).
        raise DraftNotRead.of(refused) from refused
    try:
        read = draft_in(answer)
    except NotFoundOrInvalid:  # No longer a draft: the item was sent, or moved out of Drafts.
        call = _send_of(ItemVersion(_answered_id(answer, draft)), None, asked_by, prepared)
    else:
        call = send_call(read, asked_by, prepared=prepared)
    if zone is None:
        return call
    arguments = ("--tz", zone.key, *call.command.arguments)
    return replace(call, command=replace(call.command, arguments=arguments))


def send_call(draft: Draft, asked_by: Asker, *, prepared: int | None = None) -> Call:
    """By the immutable ID Graph answered the read with, whichever ID the draft was asked for by, so
    that a second send of the same draft is found to be one (project R-127). The content is the
    draft as read, `from` included: `writes` refuses a `from` that is not his before any prompt
    (writing spec R-349), because his addresses do not reach a primitive."""
    return _send_of(draft.version, draft.content, asked_by, prepared)


def _send_of(
    item: ItemVersion, content: Message | None, asked_by: Asker, prepared: int | None
) -> Call:
    arguments = (
        *("POST", f"/me/messages/{item.item}/send"),
        *("--header", 'Prefer: IdType="ImmutableId"', "--json"),
    )
    return Call(
        Command(Route.MGRAPHCTL, "api", arguments),
        asked_by,
        items=(item,),
        content=content,
        prepared=prepared,
        # The draft as read from his mailbox, which `writes` leaves as it is (arrivals R-114).
        from_his_account=() if content is None else texts_read(content),
    )


def _answered_id(answer: str, asked: str) -> str:
    """The ID a read of a message answered with, which is its immutable ID, as the send of the draft
    used it; the ID `asked` for where the answer gives none that can be one."""
    try:
        message: Any = json.loads(answer)
        item = message["id"]
    except (ValueError, LookupError, TypeError, RecursionError):
        return asked
    return item if isinstance(item, str) and is_graph_id(item) else asked


def _read(submit: Submit, call: Call) -> str:
    """The answer to a read, which `submit` always makes at once."""
    result = submit(call)
    if not isinstance(result, Done):
        raise TypeError(f"a read was answered with {type(result).__name__}")
    return result.answer


# The primitives by action group. They are imported last, because each imports `Submit` and the
# shared reading pieces from above.

from stevens_assistant.mail.primitives.finding import (
    FoundMessage as FoundMessage,
    Ranked as Ranked,
    Searched as Searched,
    conversation_call as conversation_call,
    conversation_in as conversation_in,
    get_conversation as get_conversation,
    list_messages as list_messages,
    list_messages_call as list_messages_call,
    search as search,
    search_call as search_call,
    search_ranked as search_ranked,
    search_ranked_call as search_ranked_call,
    search_ranked_in as search_ranked_in,
    searched_in as searched_in,
)
from stevens_assistant.mail.primitives.message import (
    BodyType as BodyType,
    FlagState as FlagState,
    Header as Header,
    HtmlMessage as HtmlMessage,
    MailTips as MailTips,
    ReadMessage as ReadMessage,
    TipKind as TipKind,
    get as get,
    get_call as get_call,
    get_headers as get_headers,
    get_headers_call as get_headers_call,
    get_html as get_html,
    get_html_call as get_html_call,
    get_mail_tips as get_mail_tips,
    get_mail_tips_call as get_mail_tips_call,
    get_source as get_source,
    get_source_call as get_source_call,
    headers_in as headers_in,
    html_message_in as html_message_in,
    mail_tips_in as mail_tips_in,
    message_in as message_in,
    source_in as source_in,
)
from stevens_assistant.mail.primitives.folders import (
    ArchiveContents as ArchiveContents,
    ArchivedMessage as ArchivedMessage,
    Folder as Folder,
    archive_folders_call as archive_folders_call,
    archive_folders_in as archive_folders_in,
    archive_mailbox_in as archive_mailbox_in,
    archive_message_call as archive_message_call,
    archive_messages_call as archive_messages_call,
    archive_next_page_call as archive_next_page_call,
    archive_settings_call as archive_settings_call,
    archived_message_in as archived_message_in,
    folder_in as folder_in,
    folders_in as folders_in,
    get_folder as get_folder,
    get_folder_call as get_folder_call,
    list_folders as list_folders,
    list_folders_call as list_folders_call,
    list_subfolders as list_subfolders,
    list_subfolders_call as list_subfolders_call,
    read_archive as read_archive,
    subfolders_of as subfolders_of,
)
from stevens_assistant.mail.primitives.marks import (
    FlagStatus as FlagStatus,
    categories_call as categories_call,
    categories_set as categories_set,
    flag_call as flag_call,
    flag_set as flag_set,
    focused_call as focused_call,
    focused_move as focused_move,
    importance_call as importance_call,
    importance_set as importance_set,
    read_state_call as read_state_call,
    read_state_set as read_state_set,
    reminder_call as reminder_call,
    reminder_set as reminder_set,
)
from stevens_assistant.mail.primitives.lists import (
    AddCategory as AddCategory,
    Category as Category,
    CategoryOperation as CategoryOperation,
    ChangeRule as ChangeRule,
    Classification as Classification,
    CreateRule as CreateRule,
    DeleteCategory as DeleteCategory,
    DeleteRule as DeleteRule,
    FocusedOverride as FocusedOverride,
    InboxRule as InboxRule,
    ListCategories as ListCategories,
    ListRules as ListRules,
    MoveRule as MoveRule,
    RecolourCategory as RecolourCategory,
    RenameCategory as RenameCategory,
    RuleChange as RuleChange,
    TurnRule as TurnRule,
    categories_in as categories_in,
    category_list as category_list,
    category_list_call as category_list_call,
    focused_override_change as focused_override_change,
    focused_override_change_call as focused_override_change_call,
    focused_overrides_in as focused_overrides_in,
    focused_overrides_list as focused_overrides_list,
    focused_overrides_list_call as focused_overrides_list_call,
    inbox_rules as inbox_rules,
    inbox_rules_call as inbox_rules_call,
    inbox_rules_in as inbox_rules_in,
)
from stevens_assistant.mail.primitives.changes import (
    FolderChange as FolderChange,
    FolderChanges as FolderChanges,
    FolderChangesPage as FolderChangesPage,
    FolderListChanges as FolderListChanges,
    FolderListPage as FolderListPage,
    MessageChange as MessageChange,
    folder_changes as folder_changes,
    folder_changes_call as folder_changes_call,
    folder_changes_in as folder_changes_in,
    folder_list_changes as folder_list_changes,
    folder_list_changes_call as folder_list_changes_call,
    folder_list_page_in as folder_list_page_in,
)
from stevens_assistant.mail.primitives.blocking import (
    sender_block as sender_block,
)
from stevens_assistant.mail.primitives.drafts import (
    draft_delete as draft_delete,
    draft_delete_call as draft_delete_call,
    draft_update as draft_update,
    draft_update_call as draft_update_call,
    forward_draft as forward_draft,
    forward_draft_call as forward_draft_call,
    message_change as message_change,
    message_change_call as message_change_call,
    receipts_set as receipts_set,
    receipts_set_call as receipts_set_call,
    reply_all_draft as reply_all_draft,
    reply_all_draft_call as reply_all_draft_call,
    reply_draft as reply_draft,
    reply_draft_call as reply_draft_call,
)
from stevens_assistant.mail.primitives.sends import (
    forward as forward,
    message_send as message_send,
    reply as reply,
    reply_all as reply_all,
    send_later as send_later,
)
from stevens_assistant.mail.primitives.filing import (
    archive as archive,
    archive_call as archive_call,
    delete as delete,
    delete_call as delete_call,
    move as move,
    move_call as move_call,
    moved_message_in as moved_message_in,
)
from stevens_assistant.mail.primitives.attachments import (
    Link as Link,
    MessageAttachment as MessageAttachment,
    attachment_in as attachment_in,
    attachment_link_call as attachment_link_call,
    attachments_in as attachments_in,
    download_attachment as download_attachment,
    download_attachment_call as download_attachment_call,
    get_attachment as get_attachment,
    get_attachment_call as get_attachment_call,
    item_ending_in as item_ending_in,
    item_kind_call as item_kind_call,
    link_in as link_in,
    list_attachments as list_attachments,
    list_attachments_call as list_attachments_call,
)
