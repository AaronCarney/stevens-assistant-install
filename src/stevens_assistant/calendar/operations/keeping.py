"""`keep_raised_request`, step 10 of `check_scheduling_request` (Stevens project,
`docs/design/chains/check-scheduling-request.md`): the raised request, its clashes, its proposed
time and its answer are kept as prepared work.
"""

from __future__ import annotations

from stevens_assistant.calendar.operations.scheduling import StepFailed
from stevens_assistant.calendar.operations.proposing import RequestProposal
from stevens_assistant.calendar.operations.scheduling import (
    RequestItem,
    RequestKind,
    RequestWording,
)
from stevens_assistant.prepared import (
    InvitationAnswer,
    NotKept,
    Prepared,
    RaisedRequest,
    ReplyAnswer,
    ShownClash,
)
from stevens_assistant.records import Unreadable


def keep_raised_request(
    prepared: Prepared,
    *,
    item: RequestItem,
    kind: RequestKind,
    wording: RequestWording,
    people: tuple[str, ...],
    clashes: tuple[ShownClash, ...] | Unreadable,
    proposal: RequestProposal,
    answer: InvitationAnswer | ReplyAnswer | None,
    zone: str,
) -> int | StepFailed:
    """Keeps the request as one entry that concerns `item`, and returns the entry's number. `zone`
    is his mailbox's IANA zone.

    `clashes` is step 7's result as it is. Where that says the records could not be read, nothing
    is kept and the step fails, which leaves the request for him: kept with no clashes, it would
    read as clash-free (assistant R-65).

    Where the entry cannot be saved, the step fails for him with `NotKept`'s message, so that
    nothing is tried again (prepared-work design, "When a step fails")."""
    if isinstance(clashes, Unreadable):
        return StepFailed(clashes.why)
    request = RaisedRequest(
        kind=kind.value,
        wording=wording.wording,
        people=people,
        named=wording.named,
        open_within=wording.open_within,
        length=wording.length,
        zone=zone,
        clashes=clashes,
        proposed=proposal.proposed,
        free=proposal.free,
        free_for_all=proposal.free_for_all,
        answer=answer,
        unread=proposal.unread,
        event=item.event,
    )
    try:
        return prepared.put(request, concerns=item.item.item)
    except NotKept as error:
        return StepFailed(str(error), for_him=True)
