"""A draft as Graph gives it, read into the content a `Call` holds (Stevens project,
`docs/design/writes.md`, "Pieces"). The primitive that sends a draft and `writes`, which reads it
again just before the send, both use this, so that the two reads cannot differ in form.
"""

from __future__ import annotations

import json
import re
from base64 import b64decode
from dataclasses import dataclass
from typing import Any, Literal, cast

from stevens_assistant.calls import Asker, Attachment, Call, Command, ItemVersion, Message, Route
from stevens_assistant.gate.prompts import PromptNotBuilt
from stevens_assistant.m365.errors import NotFoundOrInvalid, ProgramFailed
from stevens_assistant.writes.effects import is_graph_id


SEND_TIME = "SystemTime 0x3FEF"
"""PR_DEFERRED_SEND_TIME: a draft that holds it waits in Drafts until Exchange sends it at that time
(Mail 50, `action-facts.A10`)."""

DELIVERY_TIME = "SystemTime 0x000F"
"""PR_DEFERRED_DELIVERY_TIME, which Outlook's "Do not deliver before" sets: a message that holds it
is not delivered before that time, so it too waits to go later."""

DRAFT_EXPANDED = (
    "$expand=attachments,singleValueExtendedProperties("
    f"$filter=id eq '{SEND_TIME}' or id eq '{DELIVERY_TIME}')"
)
"""A draft's read: its files, and the two properties that say it waits to go later. Graph gives
the receipts and `sender` without being asked, as it gives the rest of the message. `effects`
repeats it, because it cannot import this module; a test holds the two the same."""


_TAGGED_ID = re.compile(r"(?P<type>[A-Za-z]+) 0x(?P<tag>[0-9A-Fa-f]{1,4})")
"""A property ID of a type and a tag. Graph gives the tag back in lower case and without leading
zeros, `SystemTime 0xf` for `SystemTime 0x000F` (test's wave 40)."""


def _same_property(given: str) -> str | None:
    """Which of `SEND_TIME` and `DELIVERY_TIME` the property ID `given` names, in any form Graph
    gives it; None where it names neither."""
    found = _TAGGED_ID.fullmatch(given)
    if found is None:
        return None
    for known in (SEND_TIME, DELIVERY_TIME):
        own = _TAGGED_ID.fullmatch(known)
        assert own is not None
        if (found["type"].lower(), int(found["tag"], 16)) == (
            own["type"].lower(),
            int(own["tag"], 16),
        ):
            return known
    return None


@dataclass(frozen=True)
class Draft:
    version: ItemVersion
    content: Message


def read_draft(draft: str, asked_by: Asker) -> Call:
    """The call that reads a whole draft by its ID, for `draft_in` to take its answer.
    Raises `NotFoundOrInvalid` for what cannot be an ID, because the effect of such a path is unknown
    and the read would be put to him."""
    if not is_graph_id(draft):
        raise NotFoundOrInvalid("this is not the ID of a message")
    arguments = (
        *("GET", f"/me/messages/{draft}"),
        *("--query", DRAFT_EXPANDED),
        *("--header", 'Prefer: IdType="ImmutableId"'),
        "--json",
    )
    return Call(Command(Route.MGRAPHCTL, "api", arguments), asked_by, items=(ItemVersion(draft),))


def draft_in(answer: str) -> Draft:
    """Raises `NotFoundOrInvalid` where the message is no longer a draft, `PromptNotBuilt` where it
    holds what a prompt cannot show, and `ProgramFailed` where the answer is no message."""
    try:
        message: Any = json.loads(answer)
        if not message["isDraft"]:
            raise NotFoundOrInvalid("this message is no longer a draft; it may have been sent already")
        if "attachments@odata.nextLink" in message:
            raise PromptNotBuilt("the draft has more attachments than Graph gives at once")
        return Draft(
            ItemVersion(message["id"], message["changeKey"]),
            Message(
                to=_addresses(message["toRecipients"]),
                cc=_addresses(message["ccRecipients"]),
                bcc=_addresses(message["bccRecipients"]),
                subject=message["subject"] or "",
                text=message["body"]["content"],
                attachments=tuple(_file(attachment) for attachment in message["attachments"]),
                body_type=_body_type(message["body"]["contentType"]),
                importance=_importance(message.get("importance") or "normal"),
                reply_to=_addresses(message.get("replyTo") or []),
                sender=_sender(message.get("from")),
                send_at=_waiting_time(message, SEND_TIME),
                deliver_at=_waiting_time(message, DELIVERY_TIME),
                read_receipt=_flag(message, "isReadReceiptRequested"),
                delivery_receipt=_flag(message, "isDeliveryReceiptRequested"),
                sent_by=_sender(message.get("sender")),
            ),
        )
    except (ValueError, LookupError, TypeError, RecursionError) as error:
        raise ProgramFailed("mgraphctl's answer is not a message") from error


def _waiting_time(message: dict[str, Any], kind: str) -> str | None:
    """The draft `message`'s property `kind`, `SEND_TIME` or `DELIVERY_TIME`; None where it holds
    none. Raises `PromptNotBuilt` where it holds a property that is neither, or one of them twice,
    and `TypeError` or `LookupError` where a property is in no form Graph gives."""
    properties: object = message.get("singleValueExtendedProperties") or []
    if not isinstance(properties, list):
        raise TypeError("singleValueExtendedProperties is not a list")
    entries = cast(list[dict[str, object]], properties)
    given = [entry["id"] for entry in entries]
    if not all(isinstance(identity, str) for identity in given):
        raise TypeError("a property's ID is not text")
    ids = [_same_property(cast(str, identity)) for identity in given]
    if None in ids or len(set(ids)) != len(ids):
        raise PromptNotBuilt("the draft holds a property a prompt cannot show")
    times = [entry["value"] for entry, known in zip(entries, ids, strict=True) if known == kind]
    if not times:
        return None
    if not isinstance(times[0], str):
        raise TypeError("the time the draft waits for is not text")
    return times[0]


def _flag(message: dict[str, Any], name: str) -> bool:
    """A receipt request, which Graph gives on every message. Raises `LookupError` where it is
    missing and `TypeError` where it is no boolean, because a receipt that cannot be read cannot be
    shown."""
    value: object = message[name]
    if not isinstance(value, bool):
        raise TypeError(f"{name} is not a boolean")
    return value


def _body_type(kind: object) -> Literal["text", "html"]:
    if not isinstance(kind, str):
        raise TypeError("the body's contentType is not text")
    match kind.lower():
        case "text":
            return "text"
        case "html":
            return "html"
        case _:
            raise PromptNotBuilt(f"the draft's body is {kind!r}, neither text nor HTML")


def _importance(level: str) -> Literal["low", "normal", "high"]:
    match level.lower():
        case "low":
            return "low"
        case "normal":
            return "normal"
        case "high":
            return "high"
        case _:
            raise PromptNotBuilt(f"the draft's importance is {level!r}")


def _sender(sender: dict[str, Any] | None) -> str | None:
    """The address of Graph's `from` or `sender`; None where the draft names none, as a new draft
    does until it is sent."""
    if sender is None:
        return None
    address = sender["emailAddress"].get("address")
    if not address:
        raise PromptNotBuilt("the draft's sender has no address")
    return address


def _addresses(recipients: list[dict[str, Any]]) -> tuple[str, ...]:
    addresses = tuple(recipient["emailAddress"].get("address") for recipient in recipients)
    if not all(addresses):
        raise PromptNotBuilt("a recipient of the draft has no address")
    return addresses


def _file(attachment: dict[str, Any]) -> Attachment:
    content = attachment.get("contentBytes")
    if attachment["@odata.type"] != "#microsoft.graph.fileAttachment" or content is None:
        raise PromptNotBuilt("an attachment of the draft is not a file that can be shown")
    return Attachment(attachment["name"], b64decode(content, validate=True))
