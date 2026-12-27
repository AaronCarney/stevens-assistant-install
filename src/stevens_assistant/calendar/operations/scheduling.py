"""The values `check_scheduling_request` passes between its steps (Stevens project,
`docs/design/chains/check-scheduling-request.md`). Each step is its own module in
`calendar.operations`; the raised request it keeps is `prepared.RaisedRequest`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from stevens_assistant.calendar.operations.free_times import Window
from stevens_assistant.calls import ItemVersion


class RequestKind(StrEnum):
    """What an item holds for his calendar (the chain, step 2; assistant R-53, R-217). Each value
    is the answer `judgement.ask` takes word for word, but `INVITATION`, which code tells by
    Graph's `meetingMessageType` before any model is asked."""

    INVITATION = "an invitation"
    PROPOSED_MEETING = "a proposed meeting"
    EVENT_NOTICE = "a notice of an event its sender holds for him"
    MARKETING_DATE = "a date marketing names for its sender's own event"
    NONE = "none"
    OTHER = "other"


RAISED_KINDS = frozenset(
    {RequestKind.INVITATION, RequestKind.PROPOSED_MEETING, RequestKind.EVENT_NOTICE}
)
"""The kinds the chain raises to him; none and a marketing date close the check (extension 2a),
and other leaves the item for him (extension 2b)."""


@dataclass(frozen=True)
class RequestItem:
    """A new item as the chain reads it. `new_mail` (E6.5) builds it from Mail's read of the
    message; until then the tests build it."""

    item: ItemVersion
    subject: str
    sender: str | None
    to: tuple[str, ...]
    cc: tuple[str, ...]
    text: str
    """Its body as plain text, hidden text taken out (arrivals R-114). Written by others."""
    received: datetime
    meeting_message_type: str | None = None
    """Graph's `meetingMessageType` where the item is an `eventMessage`, such as
    "meetingRequest"; None for any other message."""
    event: tuple[str, str] | None = None
    """The request's own event on his calendar, as `(identity type, identity)` in the records,
    where Outlook placed one; step 7 leaves it out of the clashes."""
    flood: bool = False
    """`new_mail` marks the item as one of a flood's, which the chain leaves entirely as it is, code's
    own steps included (extension 1a; unasked-work R-199)."""


@dataclass(frozen=True)
class RequestWording:
    """What step 5 gives, once code has checked each time it read (FR-55)."""

    wording: str
    """What is to be scheduled, with whom, and when or within what times, in as few words as say
    it."""
    named: tuple[Window, ...]
    """Each time the item sets or offers, one for a fixed time, several for a choice. Where the item
    gives a time without its end, the model gives none, and code ends it after
    `free_times.meeting_length`, so that the length is his preferences' and not one the model
    invented."""
    open_within: tuple[Window, ...]
    """The times within which the item leaves the time open, such as "any time next week"; step 8
    proposes a time only within these."""
    length: timedelta | None = None
    """The length the item asks for, where it asks for one."""


@dataclass(frozen=True)
class StepFailed:
    """The step could not give its answer. For step 9 it stands apart from None, which is a request
    that expects no answer."""

    why: str
    for_him: bool = False
    """True where the step had what it needed but cannot use it, such as an answer code refuses or an
    item with no sender to reply to: the item is left for him (FR-77). False where the step could
    not complete, by an error or no answer in time: the chain ends as assistant R-200 sets for its
    kind of work, which for unasked work leaves the item as it is to be taken up again (judgement
    design, "When a step fails"; the chain's extension 2c)."""
