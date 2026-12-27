"""What the waiting session's read tools give a model of mail others wrote (arrivals R-86, R-114;
E9.2 batch 2, R-114 on the read tools, as lane-b settled it on 2026-12-23).

Each text from others is given as `read_arrival` gives a message: marked as from others by
`arrivals.mark_from_others`, with the text he would not see on opening the item left out by the
same step, `arrivals.visible_html_text` for a body in HTML and the mark's own character pass for a
text that never was HTML, such as a subject. Where the step cannot check a text, as for a body
Graph gives only as plain text or HTML the check cannot read, the text is left out and `UNCHECKED`
stands in its place, as `summarise.take_from_mail_read` leaves out a message it cannot check.

The requests rank above this module and may not use `arrivals` themselves, so they reach it here.
"""

from __future__ import annotations

import email
import email.policy
from dataclasses import dataclass, replace
from email.message import Message
from typing import Any, cast

from stevens_assistant.arrivals import (
    HiddenTextUnchecked,
    mark_from_others,
    visible_html_text,
    visible_text,
)
from stevens_assistant.mail.primitives import FocusedOverride, Header, InboxRule, ListedMessage
from stevens_assistant.mail.primitives.changes import MessageChange
from stevens_assistant.mail.primitives.finding import FoundMessage
from stevens_assistant.mail.primitives.message import MailTips
from stevens_assistant.writes.from_others import UNCHECKED as UNCHECKED


def marked(field: str, text: str) -> str:
    """`text`, from others, marked as from others under the name `field`, with the invisible
    characters he would not see left out."""
    return mark_from_others([(field, text)])


def visible_body(html: str) -> str | None:
    """The text of an HTML body he would see on opening it, not yet marked, or None where its
    hidden text cannot be checked. Not marked, so that a request can cut it to fit one answer
    before it marks it with `marked`."""
    try:
        return visible_html_text(html)
    except HiddenTextUnchecked:
        return None


def _preview(preview: str) -> str:
    """Graph's preview is the body's plain text, in which no HTML says what was hidden."""
    return UNCHECKED if preview else preview


def address(address: str | None) -> str | None:
    """An address, the sender's or a recipient's, with the character pass the mark applies and no
    mark, since other tools take addresses as they are given: a quoted local part can carry text he
    does not see (meta's review of the R-114 branch, medium 4)."""
    return None if address is None else visible_text(address)


def addresses(given: tuple[str, ...]) -> tuple[str, ...]:
    """Each of `given` as `address` gives it."""
    return tuple(visible_text(each) for each in given)


def seen_overrides(overrides: tuple[FocusedOverride, ...]) -> tuple[FocusedOverride, ...]:
    """Each Focused Inbox override with its sender's address given the character pass."""
    return tuple(replace(each, sender=visible_text(each.sender)) for each in overrides)


def seen_rules(rules: tuple[InboxRule, ...]) -> tuple[InboxRule, ...]:
    """Each inbox rule with every text in it given the character pass, its name, the names and
    addresses of its senders, recipients, forwards and redirects and the words its conditions and
    exceptions look for among them, since a rule made from a message copies them from it; but its
    IDs, which are no one's words and which the pass could read as encoded text."""
    return tuple(
        replace(
            each,
            name=visible_text(each.name),
            fields=cast("dict[str, Any]", _seen_value(dict(each.fields))),
        )
        for each in rules
    )


_RULE_IDS = frozenset({"id", "moveToFolder", "copyToFolder"})
"""The rule's own ID and the folders' IDs, which the character pass leaves as they are."""


def _seen_value(value: object) -> object:
    match value:
        case str():
            return visible_text(value)
        case dict():
            given = cast("dict[str, object]", value)
            return {
                key: each if key in _RULE_IDS else _seen_value(each) for key, each in given.items()
            }
        case list():
            return [_seen_value(each) for each in cast("list[object]", value)]
        case _:
            return value


def seen_listed(message: ListedMessage) -> ListedMessage:
    """A listed message with its subject marked, its preview left out, each address given the
    character pass and its display names left out: they are for the take-in's records, and the
    session is not given them unmarked (Stevens R-91 fix)."""
    return replace(
        message,
        subject=marked("subject", message.subject),
        sender=address(message.sender),
        to=addresses(message.to),
        cc=addresses(message.cc),
        preview=_preview(message.preview),
        names=(),
    )


def seen_found(message: FoundMessage) -> FoundMessage:
    """As `seen_listed`, for a message Microsoft Search found."""
    return replace(
        message,
        subject=marked("subject", message.subject),
        sender=address(message.sender),
        preview=_preview(message.preview),
    )


def seen_change(change: MessageChange) -> MessageChange:
    """A folder's change with its subject marked, each address given the character pass and its
    display names left out, as `seen_listed` leaves them out."""
    subject = None if change.subject is None else marked("subject", change.subject)
    return replace(
        change,
        subject=subject,
        sender=address(change.sender),
        to=None if change.to is None else addresses(change.to),
        cc=None if change.cc is None else addresses(change.cc),
        names=(),
    )


def seen_headers(headers: tuple[Header, ...]) -> tuple[Header, ...]:
    """Each header's value marked: a sender writes them all, his display name and the subject
    among them, and the servers between write the rest."""
    return tuple(Header(header.name, marked("header", header.value)) for header in headers)


def seen_tips(tips: tuple[MailTips, ...]) -> tuple[MailTips, ...]:
    """Each automatic reply, which its recipient wrote in HTML, as its visible text, marked, and
    each address given the character pass."""
    return tuple(
        replace(tip, address=visible_text(tip.address), auto_reply=_auto_reply(tip.auto_reply))
        for tip in tips
    )


def _auto_reply(reply: str | None) -> str | None:
    if reply is None:
        return None
    visible = visible_body(reply)
    return UNCHECKED if visible is None else marked("auto-reply", visible)


# Mail 7, a message's MIME source


@dataclass(frozen=True)
class SourcePart:
    """One part of a message's MIME source."""

    part: str
    """Where it sits: "1" for the message itself, "1.2" for the second part under it."""
    content_type: str
    file_name: str | None
    """Marked as from others; None where the part names no file."""
    size: int | None
    """The bytes of its content once decoded; None for a part that holds other parts."""
    text: str | None
    """For an HTML text part that is no attachment, the text he would see, marked, or `UNCHECKED`;
    for a plain text part that is no attachment, `UNCHECKED`. None for every other part, whose
    bytes are not given, and for a text part too long to give in one answer."""


@dataclass(frozen=True)
class SeenSource:
    headers: tuple[Header, ...]
    """The message's own headers, each value marked."""
    parts: tuple[SourcePart, ...]
    """In the order the source holds them, each part before those under it."""


def seen_source(source: bytes) -> SeenSource:
    """The headers and the part structure of a MIME source (Mail 7, mail R-420), each text part run
    through the hidden-text step, and every other part named by its type, file name and size."""
    message = email.message_from_bytes(source, policy=email.policy.default)
    headers = tuple(Header(name, marked("header", _header_text(value))) for name, value in message.items())
    return SeenSource(headers, tuple(_parts(message, "1")))


def _header_text(value: object) -> str:
    """The header's value with its encoded words decoded, so that no text hides in them, and any
    byte that is not text replaced."""
    return str(value).encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def _parts(part: Message, at: str) -> list[SourcePart]:
    if part.get_content_disposition() == "attachment" and part.is_multipart():
        # An attached message, or any attached part that holds others, is named like any other
        # attachment, and what it holds is not read (meta's review of the R-114 branch, medium 3).
        return [SourcePart(at, part.get_content_type(), _file_name(part), _held_size(part), None)]
    if part.is_multipart():
        payload: object = part.get_payload()
        children: list[Message] = [
            cast("Message", child)
            for child in (cast("list[object]", payload) if isinstance(payload, list) else [])
            if isinstance(child, Message)
        ]
        listed = [SourcePart(at, part.get_content_type(), _file_name(part), None, None)]
        for number, child in enumerate(children, start=1):
            listed += _parts(child, f"{at}.{number}")
        return listed
    content = part.get_payload(decode=True)
    data = content if isinstance(content, bytes) else b""
    return [SourcePart(at, part.get_content_type(), _file_name(part), len(data), _text(part, data))]


def _held_size(part: Message) -> int | None:
    """The bytes of what an attached part holds, each part under it whole; None where they cannot
    be written out again."""
    payload: object = part.get_payload()
    held = cast("list[object]", payload) if isinstance(payload, list) else []
    try:
        return sum(len(child.as_bytes()) for child in held if isinstance(child, Message))
    except (ValueError, LookupError, TypeError, UnicodeError):
        return None


def _file_name(part: Message) -> str | None:
    name = part.get_filename()
    return None if name is None else marked("file-name", name)


def _text(part: Message, data: bytes) -> str | None:
    """A plain or HTML part that is the message's text; an attached file is named, not read
    (R-115 is the attachments' own check). A plain part is `UNCHECKED`, beside an HTML part or
    alone: no HTML says what in it he would not see, and where an HTML part stands beside it, he is
    shown that one and never the plain text, as `read_arrival` takes a body that is not HTML
    (meta's review of the R-114 branch, high 2). An empty plain part stays empty."""
    if part.get_content_disposition() == "attachment":
        return None
    kind = part.get_content_type()
    if kind not in ("text/plain", "text/html"):
        return None
    if kind == "text/plain":
        return UNCHECKED if data else ""
    visible = visible_body(_decoded(data, part.get_content_charset()))
    return UNCHECKED if visible is None else marked("part", visible)


def _decoded(data: bytes, charset: str | None) -> str:
    try:
        return data.decode(charset or "utf-8", errors="replace")
    except LookupError:
        return data.decode("utf-8", errors="replace")
