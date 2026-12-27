"""`find_request_clashes`, step 7 of `check_scheduling_request` (Stevens project,
`docs/design/chains/check-scheduling-request.md`): what he has on his calendar at each time a
scheduling request names (assistant R-65). The records' read says which events clash.

The other scheduling requests raised to him, which R-65 lists too, are not read: deferred to
version 0.6.
"""

from __future__ import annotations

from stevens_assistant.calendar.operations.scheduling import RequestWording
from stevens_assistant.prepared import ShownClash
from stevens_assistant.records import Records, Unreadable


def find_request_clashes(
    records: Records, wording: RequestWording, own_event: tuple[str, str] | None
) -> tuple[ShownClash, ...] | Unreadable:
    """Each event that clashes with a time the request names, once, the earliest first.
    `own_event` is the request's own event, as `(identity type, identity)`, which is no clash.

    Where the records cannot be read for any of the times, the result is that `Unreadable`, so that
    a request is not shown as clash-free. A request that names no time has no clashes: the time
    proposed within its open ranges is a free one."""
    clashes: set[ShownClash] = set()
    for start, end in wording.named:
        found = records.find_request_clashes(start, end, leaving_out=own_event)
        if isinstance(found, Unreadable):
            return found
        clashes.update(
            ShownClash(c.identity_type, c.identity, c.start, c.end, c.show_as, request=None)
            for c in found
        )
    return tuple(sorted(clashes, key=lambda clash: (clash.start, clash.identity)))
