"""The reads of one message and the mail tips (Stevens project,
`docs/areas/assistant/areas/mail/design/mail.md`, "Interface" and "Pieces"): Mail 5, 6, 7 and 61.

As in the rest of `mail.primitives`, each has a function that builds its `Call` and one that reads
its answer, and the primitive joins them around `submit`.
"""

from __future__ import annotations

import json
from base64 import b64decode
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, cast, get_args

from stevens_assistant.calls import Asker, Call, Command, ItemVersion, Route
from stevens_assistant.m365.errors import NotFoundOrInvalid, ProgramFailed
from stevens_assistant.mail.primitives import (
    Header,
    Submit,
    UnreadableTime,
    display_names,
    read_time,
)
from stevens_assistant.writes import Done
from stevens_assistant.writes.effects import is_graph_id

# Mail 5, one message

_READ_FIELDS = (
    "id",
    "changeKey",
    "internetMessageId",
    "subject",
    "from",
    "toRecipients",
    "ccRecipients",
    "bccRecipients",
    "receivedDateTime",
    "isRead",
    "flag",
    "categories",
    "importance",
    "hasAttachments",
    "body",
    "conversationId",
)
"""`conversationId` is read for `check_request_still_open` and `check_meeting_update` (Stevens
project, `docs/design/chains/check-scheduling-request.md`, step 12, and
`docs/design/chains/new-mail.md`, step 7). A meeting message's own properties, such as
`meetingMessageType`, and its `event` are not: Graph takes them in `$select` and `$expand` only
behind the `microsoft.graph.eventMessage/` cast, and softeria's tool then keeps only the cast's
name when it trims its answer to the selected fields, so the properties never reach the caller."""


type FlagState = Literal["notFlagged", "complete", "flagged"]
"""Graph's own values of a flag's status."""

type BodyType = Literal["text", "html"]


@dataclass(frozen=True)
class ReadMessage:
    """A message as a read of it gives it (R-305)."""

    item: ItemVersion
    internet_message_id: str | None
    subject: str
    sender: str | None
    """None for a message that names no sender, such as a draft."""
    to: tuple[str, ...]
    cc: tuple[str, ...]
    bcc: tuple[str, ...]
    received: datetime
    read: bool
    flag: FlagState
    categories: tuple[str, ...]
    importance: str
    has_attachments: bool
    body: str
    body_type: BodyType
    """"text", which softeria asks Graph for, or "html" where Graph gave HTML all the same, as its
    documentation says it does for an event message."""
    conversation: str | None = None
    """Graph's `conversationId`, which Mail 58 takes, or None where Graph gave none."""
    body_cut_short: bool = False
    """Whether `body` is only the start of the message's text. A read never cuts it; a request's
    answer cuts a text too long to give in one answer (review FD 10)."""
    names: tuple[tuple[str, str], ...] = ()
    """The display name its From, To and Cc fields give each address, where they give one
    (`display_names`); `name_of` finds an address's."""


def get(submit: Submit, message: str, asked_by: Asker) -> ReadMessage:
    """The message with the ID `message`. The read is a plain GET, so an unread message stays
    unread."""
    return message_in(_read(submit, get_call(message, asked_by)))


def get_call(message: str, asked_by: Asker) -> Call:
    """softeria's tool, because mgraphctl's `mail read` selects no flag, categories, Bcc recipients
    or `changeKey`. softeria asks Graph for a plain-text body by itself, and takes no input for it."""
    _checked(message)
    inputs = {"messageId": message, "select": ",".join(_READ_FIELDS)}
    return Call(Command.of_inputs(Route.SOFTERIA, "get-mail-message", inputs), asked_by)


def message_in(answer: str) -> ReadMessage:
    """Raises `ProgramFailed` where the answer is no message, or lacks a property the read selects
    and R-305 needs."""
    try:
        return _read_message(json.loads(answer), "softeria")
    except (ValueError, RecursionError) as error:
        raise ProgramFailed("softeria's answer is not a message") from error


def _read_message(message: Any, program: str) -> ReadMessage:
    """As `message_in`, for a message Graph gave through `program`."""
    try:
        read, flag = message["isRead"], message["flag"]["flagStatus"]
        categories, body = message["categories"], message["body"]
        if not isinstance(read, bool):
            raise ProgramFailed(f"{program}'s answer does not say whether the message is read")
        if flag not in get_args(FlagState.__value__):
            raise ProgramFailed(f"{program}'s answer does not say whether the message is flagged")
        if not isinstance(categories, list) or not all(
            isinstance(name, str) for name in cast("list[object]", categories)
        ):
            raise ProgramFailed(f"{program}'s answer does not list the message's categories")
        if body["contentType"] not in get_args(BodyType.__value__):
            raise ProgramFailed(f"{program}'s answer gives the body as neither text nor HTML")
        return ReadMessage(
            item=ItemVersion(message["id"], message["changeKey"]),
            internet_message_id=message.get("internetMessageId"),
            subject=message.get("subject") or "",
            sender=_address(message.get("from")),
            to=_addresses(message["toRecipients"]),
            cc=_addresses(message["ccRecipients"]),
            bcc=_addresses(message["bccRecipients"]),
            received=read_time(message["receivedDateTime"]),
            read=read,
            flag=flag,
            categories=tuple(cast("list[str]", categories)),
            importance=message["importance"],
            has_attachments=message["hasAttachments"],
            body=body["content"],
            body_type=body["contentType"],
            conversation=message.get("conversationId"),
            names=display_names(message),
        )
    except UnreadableTime as error:
        raise ProgramFailed(f"{program}'s answer gives a time that cannot be read") from error
    except (ValueError, LookupError, TypeError, RecursionError) as error:
        raise ProgramFailed(f"{program}'s answer is not a message") from error


# Mail 6, a message's internet headers


def get_headers(submit: Submit, message: str, asked_by: Asker) -> tuple[Header, ...]:
    """The internet headers of the message with the ID `message`, in the order Graph gives them."""
    return headers_in(_read(submit, get_headers_call(message, asked_by)))


def get_headers_call(message: str, asked_by: Asker) -> Call:
    _checked(message)
    return Call(Command(Route.MGRAPHCTL, "mail read", (message, "--headers", "--json")), asked_by)


def headers_in(answer: str) -> tuple[Header, ...]:
    """Raises `ProgramFailed` where the answer is no message."""
    try:
        message: Any = json.loads(answer)
        message["id"]  # An answer without one is no message, so it cannot be one without headers.
        # Graph leaves the property out for a message that never travelled, such as a draft.
        return tuple(
            Header(row["name"], row["value"]) for row in message.get("internetMessageHeaders", ())
        )
    except (ValueError, LookupError, TypeError, AttributeError, RecursionError) as error:
        raise ProgramFailed("mgraphctl's answer is not a message with its headers") from error


# Mail 5 with its body as HTML and Mail 6 in one read, for `new_mail`


@dataclass(frozen=True)
class HtmlMessage:
    message: ReadMessage
    """Every field `get` gives; `body_type` is always "html"."""
    headers: tuple[Header, ...]
    """In the order Graph gives them; none where Graph gives none, as for a draft or, by T97, some
    of his own Sent Items copies."""


def get_html(
    submit: Submit, message: str, asked_by: Asker, *, immutable_ids: bool = False
) -> HtmlMessage:
    """The message with the ID `message`, its body as HTML, with its internet headers. R-114 builds
    what a model reads of a body only from this form (Stevens `docs/design/chains/new-mail.md`).
    The read is a plain GET, so an unread message stays unread. `immutable_ids` names the message
    by its immutable ID, as new_mail records it (records R-66)."""
    call = get_html_call(message, asked_by, immutable_ids=immutable_ids)
    return html_message_in(_read(submit, call))


def get_html_call(message: str, asked_by: Asker, *, immutable_ids: bool = False) -> Call:
    """mgraphctl's `api`, because softeria is started with its body format set to text for the
    whole process and takes no input for it. Graph's `Prefer` gives the body as HTML whatever form
    it was sent in. With `immutable_ids` the one `Prefer` header carries both preferences, because
    mgraphctl keeps only the last of two headers with one name (RFC 7240 lets one header carry
    several)."""
    _checked(message)
    prefer = 'Prefer: outlook.body-content-type="html"'
    arguments = (
        "GET",
        f"/me/messages/{message}",
        *("--query", f"$select={','.join(_READ_FIELDS)},internetMessageHeaders"),
        *("--header", f'{prefer}, IdType="ImmutableId"' if immutable_ids else prefer),
        "--json",
    )
    return Call(Command(Route.MGRAPHCTL, "api", arguments), asked_by)


def html_message_in(answer: str) -> HtmlMessage:
    """Raises `ProgramFailed` where the answer is no message with its headers, or its body is not
    HTML: the read never falls back to text."""
    try:
        given: Any = json.loads(answer)
        read = _read_message(given, "mgraphctl")
        rows = given.get("internetMessageHeaders", ())
        if not isinstance(rows, (list, tuple)):
            raise ProgramFailed("mgraphctl's answer does not list the message's headers")
        headers = tuple(Header(row["name"], row["value"]) for row in cast("list[Any]", rows))
    except (ValueError, LookupError, TypeError, AttributeError, RecursionError) as error:
        raise ProgramFailed("mgraphctl's answer is not a message with its headers") from error
    if read.body_type != "html":
        raise ProgramFailed("mgraphctl's answer gives the body as text, not HTML")
    return HtmlMessage(read, headers)


# Mail 7, a message's MIME source


def get_source(submit: Submit, message: str, asked_by: Asker) -> bytes:
    """The MIME source of the message with the ID `message`, byte for byte."""
    return source_in(_read(submit, get_source_call(message, asked_by)))


def get_source_call(message: str, asked_by: Asker) -> Call:
    _checked(message)
    inputs = {"messageId": message}
    return Call(Command.of_inputs(Route.SOFTERIA, "get-mail-message-mime", inputs), asked_by)


def source_in(answer: str) -> bytes:
    """softeria gives a source that is UTF-8 as its text, and any other in base64. Raises
    `ProgramFailed` where the answer holds neither."""
    try:
        source: Any = json.loads(answer)
        match source:
            case {"rawResponse": str(text)}:
                return text.encode()
            case {"encoding": "base64", "contentBytes": str(encoded)}:
                return b64decode(encoded, validate=True)
            case _:
                pass
    except (ValueError, RecursionError) as error:
        raise ProgramFailed("softeria's answer is not a message's source") from error
    raise ProgramFailed("softeria's answer is not a message's source")


# Mail 61 and M17, the mail tips of recipients

type TipKind = Literal["automaticReplies", "mailboxFullStatus", "recipientScope"]

_TIP_KINDS: tuple[TipKind, ...] = ("automaticReplies", "mailboxFullStatus", "recipientScope")
"""Out of office, a full mailbox and an external recipient, which `actions.Mail 61` names.
softeria's
tool takes only one kind in a call, so each is asked for on its own."""


@dataclass(frozen=True)
class MailTips:
    """What Graph tells of one recipient before a message is sent to them."""

    address: str
    auto_reply: str | None
    """The automatic reply's text, which is HTML, or None where Graph gave none."""
    mailbox_full: bool | None
    scope: str | None
    """Graph's `recipientScope`, such as "internal" or "external"."""
    error: str | None
    """Why Graph could not give a tip; the fields it could not give are None."""


def get_mail_tips(
    submit: Submit, addresses: Sequence[str], asked_by: Asker
) -> tuple[MailTips, ...]:
    """The tips of each of `addresses`, in the order given, an address given twice answered once."""
    answers = tuple(
        _read(submit, get_mail_tips_call(addresses, kind, asked_by)) for kind in _TIP_KINDS
    )
    return mail_tips_in(answers, addresses)


def get_mail_tips_call(addresses: Sequence[str], kind: TipKind, asked_by: Asker) -> Call:
    if not addresses or any(not one or one != one.strip() for one in addresses):
        raise NotFoundOrInvalid("mail tips need the address of each recipient")
    body = {"EmailAddresses": list(_once(addresses).values()), "MailTipsOptions": kind}
    return Call(Command.of_inputs(Route.SOFTERIA, "get-mail-tips", {"body": body}), asked_by)


def mail_tips_in(answers: Sequence[str], addresses: Sequence[str]) -> tuple[MailTips, ...]:
    """Joins the answers for the three kinds of tip, given in the order `get_mail_tips` asks for
    them. Raises `ProgramFailed` where one does not give every recipient the tip or an error."""
    asked = _once(addresses)
    try:
        replies, full, scope = (
            _tips_by_address(answer, kind, asked)
            for answer, kind in zip(answers, _TIP_KINDS, strict=True)
        )
        return tuple(
            MailTips(
                address,
                auto_reply=replies[key].get("automaticReplies", {}).get("message") or None,
                mailbox_full=full[key].get("mailboxFull"),
                scope=scope[key].get("recipientScope"),
                error=next(
                    (
                        tip[key]["error"]["message"]
                        for tip in (replies, full, scope)
                        if "error" in tip[key]
                    ),
                    None,
                ),
            )
            for key, address in asked.items()
        )
    except (ValueError, LookupError, TypeError, AttributeError, RecursionError) as error:
        raise ProgramFailed("softeria's answer is not the recipients' mail tips") from error


_TIP_FIELDS: dict[TipKind, str] = {
    "automaticReplies": "automaticReplies",
    "mailboxFullStatus": "mailboxFull",
    "recipientScope": "recipientScope",
}
"""The property of an answer that holds each kind of tip."""


def _tips_by_address(
    answer: str, kind: TipKind, asked: dict[str, str]
) -> dict[str, dict[str, Any]]:
    listing: Any = json.loads(answer)
    if "@odata.nextLink" in listing:
        raise ProgramFailed("softeria's mail tips are not whole")
    tips = {tip["emailAddress"]["address"].casefold(): tip for tip in listing["value"]}
    field = _TIP_FIELDS[kind]
    if tips.keys() != asked.keys() or any(
        field not in tip and "error" not in tip for tip in tips.values()
    ):
        raise ProgramFailed("softeria's answer lacks a recipient's mail tip")
    return tips


def _once(addresses: Sequence[str]) -> dict[str, str]:
    """Each address once, as first written, under the form that ignores its letters' case."""
    once: dict[str, str] = {}
    for address in addresses:
        once.setdefault(address.casefold(), address)
    return once


def _addresses(recipients: list[Any]) -> tuple[str, ...]:
    return tuple(
        address for recipient in recipients if (address := _address(recipient)) is not None
    )


def _address(person: Any) -> str | None:
    match person:
        case {"emailAddress": {"address": str(address)}}:
            return address
        case _:
            return None


def _read(submit: Submit, call: Call) -> str:
    """The answer to a read, which `submit` always makes at once."""
    result = submit(call)
    if not isinstance(result, Done):
        raise TypeError(f"a read was answered with {type(result).__name__}")
    return result.answer


def _checked(message: str) -> None:
    """mgraphctl takes the ID as an argument of its command, so one that starts with `-` would be
    read as an option."""
    if not is_graph_id(message) or message.startswith("-"):
        raise NotFoundOrInvalid("this is not the ID of a message")
