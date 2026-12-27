"""The product's mark on a draft it creates, and the read back of a sent copy (Stevens project,
`docs/design/sends.md`, Order of steps, steps 1 and 4; `docs/design/writes.md`, Pieces, "The
product's mark and R-203's header"; records spec R-108; meta's review of E4.3, faults 5 and 6).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace
from datetime import datetime
from html.parser import HTMLParser
from typing import Any, Literal, cast

from stevens_assistant.calls import Asker, Call, Command, ItemVersion, Route
from stevens_assistant.gate.prompts import without_his_zone
from stevens_assistant.m365.errors import ProgramFailed
from stevens_assistant.records.sent_copies import SentCopy

MARK_HEADER = "X-Assistant-Work"
"""The product's mark: an internet message header holding the idempotency key of the call that
created the draft. It names no person or firm, because every recipient's copy carries it. The week's
comparison (E7.6) reads it by this name, which Graph compares without regard to case."""

SENT_COPY_DELAY = 20.0
"""Seconds from `/send`'s answer, or from the send time of a message sent to go later, to the first
read of the sent copy: T42 found the copy 20 seconds after, and no sooner read was tried
(`mail.G8`)."""

SENT_COPY_READS = (0.0, 120.0, 600.0, 3600.0)
"""When each read of the sent copy is made, in seconds after the first is due: at once, then 2, 10
and 60 minutes after. Where the last finds no sent copy, it is recorded missing (Q-177, settled by
the lead for E4.3's fix of meta's fault 5)."""

SENT_COPY_FIELDS = "$select=internetMessageId,body,internetMessageHeaders,isDraft"
"""What the read of a sent copy asks for: `isDraft` too, because a message sent to go later is still
a draft in Drafts until Exchange sends it (`action-facts.A10`), and must not be taken as sent."""

DRAFTS_FIELDS = (
    "$select=id,changeKey,createdDateTime,internetMessageHeaders",
    "$orderby=createdDateTime desc",
    "$top=50",
)
"""The newest fifty drafts, each with its ID, its version, when it was made and its headers, for
the look for a draft an earlier create under the same key left. Each parameter goes in a
`--query` of its own: mgraphctl splits each on its first `=`, so one holding all three would reach
Graph as a `$select` holding `&`, which Graph refuses (research's note of 2026-12-23, 10:05)."""

CREATES_A_MESSAGE = re.compile(r"/me/messages")
"""A new message's draft, created from JSON (Mail 42, 43, 50)."""
CREATES_A_REPLY = re.compile(r"/me/messages/[A-Za-z0-9_=-]+/create(Reply|ReplyAll)")
"""A reply's or a reply to all's draft (Mail 44, 45)."""
CREATES_A_FORWARD = re.compile(r"/me/messages/[A-Za-z0-9_=-]+/createForward")
"""A forward's draft (Mail 46), the one create that takes recipients beside `message`."""


def text_hash(body_type: Literal["text", "html"], content: str) -> str:
    """The hash of a body's words: markup, script and style taken out of an HTML body, entities read,
    and each run of white space made one space, so that the draft read back and the sent copy
    compare equal where Exchange only rewrote the markup or the line ends."""
    words = _words_of_html(content) if body_type == "html" else content
    joined = " ".join(words.split())
    return hashlib.sha256(joined.encode("utf-8", "surrogatepass")).hexdigest()


def creates_a_draft_to_send(command: Command) -> bool:
    """Whether the command creates a draft from JSON through `api`, which carries the mark."""
    return _create(command) is not None


def with_mark(call: Call, key: str) -> Call:
    """The create with the mark added to its message's headers, inside `message` for a reply or a
    forward, which gets a `message` where it has none (`action-facts.A12`). Raises `ValueError`
    where the call is no create from JSON, where its headers are not a list of objects, or where
    it already names the mark, because it would then carry a key that is not its own."""
    place = _create(call.command)
    if place is None:
        raise ValueError("the call creates no draft from JSON")
    at, inside = place
    arguments = list(call.command.arguments)
    body: object = json.loads(arguments[at])
    if not isinstance(body, dict):
        raise ValueError("a create's body must be an object")
    held = cast(dict[str, object], body)
    message: object = held.setdefault("message", {}) if inside else held
    if not isinstance(message, dict):
        raise ValueError("a create's message must be an object")
    fields = cast(dict[str, object], message)
    headers: object = fields.get("internetMessageHeaders", [])
    if not isinstance(headers, list) or not all(
        isinstance(header, dict) for header in cast(list[object], headers)
    ):
        raise ValueError("a create's headers must be a list of objects")
    named = cast(list[dict[str, object]], headers)
    if any(
        str(header.get("name", "")).lower() == MARK_HEADER.lower() for header in named
    ):
        raise ValueError("a create may not name the product's mark itself")
    fields["internetMessageHeaders"] = [*named, {"name": MARK_HEADER, "value": key}]
    # Escaped, so that a lone surrogate the create holds stays text a command line can carry.
    arguments[at] = json.dumps(held)
    return replace(call, command=replace(call.command, arguments=tuple(arguments)))


_API_OPTIONS = {
    "--dry-run": False,
    "--json": False,
    "--header": True,
    "--query": True,
    "--body": True,
}
"""`api`'s harmless options, each with whether it takes a value, as `effects._HARMLESS["api"]`
holds them; a test keeps the two the same, because `effects` imports this module."""


def _create(command: Command) -> tuple[int, bool] | None:
    """Where the body of a create from JSON is among `command`'s arguments, and whether its
    message sits inside `message`; None where `command` is no such create. The options are read
    as mgraphctl reads them, his zone first, so the body is the value of `--body` itself."""
    if (command.route, command.name) != (Route.MGRAPHCTL, "api"):
        return None
    zoneless = without_his_zone(command)
    if zoneless is None:
        return None
    skipped = len(command.arguments) - len(zoneless.arguments)
    method, path, *options = (*zoneless.arguments, "", "")[
        : max(2, len(zoneless.arguments))
    ]
    if method != "POST":
        return None
    if CREATES_A_MESSAGE.fullmatch(path):
        inside = False
    elif CREATES_A_REPLY.fullmatch(path) or CREATES_A_FORWARD.fullmatch(path):
        inside = True
    else:
        return None
    body = None
    index = 0
    while index < len(options):
        option = options[index]
        if option not in _API_OPTIONS:
            return None
        if _API_OPTIONS[option]:
            index += 1
            if index == len(options):
                return None
            if option == "--body":
                if body is not None:
                    return None
                body = index
        index += 1
    return None if body is None else (skipped + 2 + body, inside)


def read_sent_copy(sent: str, asked_by: Asker) -> Call:
    """The read of the sent copy by the draft's immutable ID, which it keeps in Sent Items
    (`docs/design/writes.md`, Pieces; T17, T63, T64, T69)."""
    arguments = (
        *("GET", f"/me/messages/{sent}"),
        *("--query", SENT_COPY_FIELDS),
        *("--header", 'Prefer: IdType="ImmutableId"'),
        "--json",
    )
    return Call(Command(Route.MGRAPHCTL, "api", arguments), asked_by)


def sent_copy_in(
    answer: str, *, work: int, submitted_hash: str, read: datetime
) -> SentCopy | None:
    """The sent copy in the records' form, or None where the item is still a draft, as a message
    sent to go later is until Exchange sends it (`action-facts.A10`). Raises `ProgramFailed` where
    the answer is no message, or does not say whether it is a draft."""
    try:
        message: Any = json.loads(answer)
        draft = message["isDraft"]
        if type(draft) is not bool:
            raise TypeError("isDraft is not true or false")
        if draft:
            return None
        body = message["body"]
        content = body["content"]
        kind = body["contentType"].lower()
        if kind not in ("text", "html") or type(content) is not str:
            raise ValueError(kind)
        identity = message["internetMessageId"]
        if not isinstance(identity, str) or not identity:
            raise ValueError("no internetMessageId")
        marks = [
            header["value"]
            for header in message.get("internetMessageHeaders") or ()
            if str(header.get("name", "")).lower() == MARK_HEADER.lower()
        ]
    except (
        ValueError,
        LookupError,
        TypeError,
        AttributeError,
        RecursionError,
    ) as error:
        raise ProgramFailed("mgraphctl's answer is not a sent message") from error
    return SentCopy(
        work=work,
        internet_message_id=identity,
        message_hash=hashlib.sha256(content.encode("utf-8", "surrogatepass")).hexdigest(),
        text_hash=text_hash(kind, content),
        submitted_hash=submitted_hash,
        read=read,
        # A blank mark is no mark, which the records hold as None (the review of E4.3 outcomes 3
        # to 5, fault 3).
        mark=str(marks[0]) if marks and str(marks[0]).strip() else None,
    )


def drafts_read(asked_by: Asker) -> Call:
    """The read of the newest drafts with their headers, by immutable ID, for the look before a
    create whose key an earlier create that failed or ended unknown carried (meta's review of E4.3,
    fault 6). Its path and options are those of `unknown_send.sent_items_read`, which the effect
    table holds as reading."""
    arguments = (
        *("GET", "/me/mailFolders/drafts/messages"),
        *(option for field in DRAFTS_FIELDS for option in ("--query", field)),
        *("--header", 'Prefer: IdType="ImmutableId"'),
        "--json",
    )
    return Call(Command(Route.MGRAPHCTL, "api", arguments), asked_by)


def draft_marked(answer: str, *, mark: str, since: datetime) -> ItemVersion | None:
    """The draft in `drafts_read`'s answer whose mark holds `mark`, with its version; None where
    there is none and the answer holds the whole folder, or reaches back to a draft made before
    `since`, when the earliest create under that key began. Raises `ProgramFailed` where the answer
    is in no form Graph gives, or where Drafts holds more drafts made since than were read, one of
    which may carry the mark."""
    try:
        listed: Any = json.loads(answer)
        more = "@odata.nextLink" in listed
        made: list[datetime] = []
        for draft in listed["value"]:
            identity, version = draft["id"], draft["changeKey"]
            if not isinstance(identity, str) or not identity or not isinstance(version, str):
                raise TypeError("a draft's ID or version is not text")
            created = datetime.fromisoformat(draft["createdDateTime"])
            if created.tzinfo is None:
                raise ValueError("a draft's creation time names no zone")
            made.append(created)
            for header in draft.get("internetMessageHeaders") or ():
                if (
                    str(header["name"]).lower() == MARK_HEADER.lower()
                    and header["value"] == mark
                ):
                    return ItemVersion(identity, version)
    except (ValueError, LookupError, TypeError, AttributeError, RecursionError) as error:
        raise ProgramFailed("mgraphctl's answer is not a list of drafts") from error
    if not more or any(created < since for created in made):
        return None
    raise ProgramFailed("Drafts holds more drafts since the earlier create than were read")


def _words_of_html(content: str) -> str:
    reader = _Words()
    reader.feed(content)
    reader.close()
    return " ".join(reader.words)


class _Words(HTMLParser):
    """The text of an HTML body, without what a reader never sees as words."""

    _UNSEEN = frozenset({"script", "style", "head", "title"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.words: list[str] = []
        self._unseen = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._UNSEEN:
            self._unseen += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in self._UNSEEN and self._unseen:
            self._unseen -= 1

    def handle_data(self, data: str) -> None:
        if not self._unseen:
            # `convert_charrefs` has read the entities once; reading them again would make `&amp;lt;` `<`.
            self.words.append(data.replace("\xa0", " "))
