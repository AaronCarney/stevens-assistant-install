"""A send's sent copy (Stevens project, `docs/areas/records/design/records-store.md`, "Data", "The
product's work"; records R-108; `docs/design/sends.md`, Order of steps, step 4)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

_DIGEST = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class SentCopy:
    """What `writes` read back of a message it sent: the copy's `internetMessageId`, the SHA-256 in
    lowercase hex of its body (`message_hash`, the sends design's body hash), of its text and of the
    text submitted, and when it was read. It names the send's work entry by number. No field holds
    content (records CH-14)."""

    work: int
    internet_message_id: str
    message_hash: str
    text_hash: str
    submitted_hash: str
    read: datetime
    mark: str | None = None
    """The copy's `X-Assistant-Work` header, an idempotency key and not content; None where the copy
    has none, so that no mark is told apart from a mark that differs from the send's key."""

    @property
    def changed(self) -> bool:
        """Whether the server changed the text after it was submitted."""
        return self.text_hash != self.submitted_hash


def refusal(copy: SentCopy) -> str | None:
    """Why `copy` cannot be recorded, or None where it can."""
    if not copy.internet_message_id.strip():
        return "a sent copy names its internetMessageId"
    for field in ("message_hash", "text_hash", "submitted_hash"):
        if not _DIGEST.fullmatch(getattr(copy, field)):
            return f"a sent copy's {field} is a SHA-256 in lowercase hex"
    if copy.mark is not None and not copy.mark.strip():
        return "a sent copy's mark is None where it has none, never blank"
    return None


@dataclass(frozen=True)
class PendingSentCopy:
    """A read of a send's sent copy still to be made, kept so that it survives the process ending:
    the send's work entry, the draft's immutable ID, when the read is due and the SHA-256 of the
    text submitted. Recording the copy or its absence ends it."""

    work: int
    item: str
    due: datetime
    submitted_hash: str


def pending_refusal(pending: PendingSentCopy) -> str | None:
    """Why `pending` cannot be recorded, or None where it can."""
    if not pending.item.strip():
        return "a pending sent-copy read names the draft's item ID"
    if not _DIGEST.fullmatch(pending.submitted_hash):
        return "a pending sent-copy read's submitted_hash is a SHA-256 in lowercase hex"
    return None


class MissingReason(Enum):
    """Why no sent copy was found, in fixed words that hold no content."""

    NOT_FOUND = "not found"
    """The read answered that the item does not exist, such as a 404."""
    STILL_A_DRAFT = "still a draft"
    """The item was found but was still a draft, not sent, after the last read."""
    READ_FAILED = "read failed"
    """Every read failed for another reason, such as a timeout or a server error."""


@dataclass(frozen=True)
class MissingSentCopy:
    """A send whose sent copy was not found after the bounded reads, so that the week's comparison
    sees it: the send's work entry, why, and when the last read was made."""

    work: int
    reason: MissingReason
    read: datetime
