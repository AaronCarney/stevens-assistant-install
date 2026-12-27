"""The read of Sent Items for a send whose outcome is unknown, and what its answer says (Stevens
project, `docs/areas/approvals/design/gate.md`, "When a step fails", "An unknown send";
`docs/design/writes.md`, "When a step fails"; project R-127; E4.3 outcome 5).

Graph documents `internetMessageHeaders` as returned only when `$select` names it, and documents
no `$filter` on it, so the newest messages of Sent Items are read with their headers and matched
here.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from stevens_assistant.calls import Asker, Call, Command, Effect, Route
from stevens_assistant.m365.errors import OutcomeUnknown
from stevens_assistant.records import Outcome, Records
from stevens_assistant.writes.sent import MARK_HEADER

SENT_ITEMS_FIELDS = (
    "$select=id,sentDateTime,internetMessageHeaders",
    "$orderby=sentDateTime desc",
    "$top=50",
)
"""The newest fifty messages of Sent Items, each with its ID, its send time and its headers, one
`--query` each, as `sent.DRAFTS_FIELDS` says why."""


def sent_items_read(asked_by: Asker) -> Call:
    """The read of the newest messages in Sent Items with their headers, by immutable ID, so that
    a sent draft's copy is named by the ID the draft had (`docs/design/writes.md`, Pieces)."""
    arguments = (
        *("GET", "/me/mailFolders/sentitems/messages"),
        *(option for field in SENT_ITEMS_FIELDS for option in ("--query", field)),
        *("--header", 'Prefer: IdType="ImmutableId"'),
        "--json",
    )
    return Call(Command(Route.MGRAPHCTL, "api", arguments), asked_by)


@dataclass(frozen=True)
class Went:
    """Sent Items holds the send's copy, so the send went."""

    copy: str
    """The copy's immutable ID."""


@dataclass(frozen=True)
class NotFound:
    """Sent Items, read as far back as the send's start, holds no copy of it. Graph may still be
    sending it, so the outcome stays unknown (`docs/areas/approvals/design/gate.md`, "When a step
    fails")."""


@dataclass(frozen=True)
class CannotTell:
    """The read of Sent Items says nothing either way."""

    why: str


type InSentItems = Went | NotFound | CannotTell



class SendOutcomeUnknown(OutcomeUnknown):
    """A send whose outcome is unknown, with what Sent Items said of it. It is never sent again,
    whatever that is (project R-127). Its text is the program's own, and where Sent Items holds the
    copy it adds that the send went, so that he is told (`docs/areas/approvals/design/gate.md`,
    "When a step fails"); a send not found is told as unknown, which the program's text and the
    error's kind already say."""

    def __init__(self, text: str, in_sent_items: InSentItems) -> None:
        super().__init__(text)
        self.text = text
        self.in_sent_items = in_sent_items

    def __str__(self) -> str:
        if isinstance(self.in_sent_items, Went):
            return f"{self.text}. Sent Items holds its copy, so it went."
        return self.text


LOOKED_BACK = 500
"""How many work entries before a send are searched for the create of its draft."""


def create_key(records: Records, send: int, draft: str) -> str | None:
    """The idempotency key of the create that made `draft`, which its mark holds: that of the
    oldest draft written, done and naming `draft`, among the entries before the send's entry
    `send`, because a later change of the draft is a draft written that names it too. None where
    none is found, as for a draft the product did not create."""
    key = None
    for number in range(send - 1, max(0, send - 1 - LOOKED_BACK), -1):
        work = records.work(number)
        if (
            work.entry.action == Effect.WRITING_A_DRAFT.value
            and work.outcome is Outcome.DONE
            and any(item.item == draft for item in work.items)
        ):
            key = work.entry.key
    return key


_NOT_A_LIST = "mgraphctl's answer is not a list of messages"


def found_in_sent_items(
    answer: str, *, draft: str, mark: str | None, since: datetime
) -> InSentItems:
    """What `sent_items_read`'s answer says of the send of `draft`.

    A message went where its mark holds `mark`, the key of the create that made the draft, or
    where its ID is `draft`'s immutable ID, which a sent draft keeps. With no such message, the
    send is not found where the answer holds the whole folder, or reaches back to a message sent
    before `since`, when the send's work began; otherwise there may be a copy further back, and it
    cannot tell. An answer in no form Graph gives cannot tell either.
    """
    try:
        listed: Any = json.loads(answer)
        messages = [_message(each) for each in listed["value"]]
        more = "@odata.nextLink" in listed
    except (ValueError, LookupError, TypeError, AttributeError, RecursionError):
        return CannotTell(_NOT_A_LIST)
    for identity, _, marks in messages:
        if identity == draft or (mark is not None and mark in marks):
            return Went(identity)
    if not more or any(sent < since for _, sent, _ in messages):
        return NotFound()
    return CannotTell("Sent Items holds more messages since the send than were read")


def _message(message: Any) -> tuple[str, datetime, list[str]]:
    """A listed message's ID, its send time and the values of its marks. Raises `ValueError`,
    `LookupError` or `TypeError` where it is in no form Graph gives."""
    identity = message["id"]
    if not isinstance(identity, str) or not identity:
        raise TypeError("a message's ID is not text")
    sent = datetime.fromisoformat(message["sentDateTime"])
    if sent.tzinfo is None:
        raise ValueError("a message's send time names no zone")
    headers: Any = message.get("internetMessageHeaders") or []
    marks: list[str] = []
    for header in headers:
        name, value = header["name"], header["value"]
        if not isinstance(name, str) or not isinstance(value, str):
            raise TypeError("a header is not text")
        if name.lower() == MARK_HEADER.lower():
            marks.append(value)
    return identity, sent, marks
