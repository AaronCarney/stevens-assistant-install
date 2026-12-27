"""`propose_request_time` (Stevens project, `docs/design/chains/check-scheduling-request.md`,
step 8 and extension 8a): the time proposed for a scheduling request and the free times shown while
he chooses (assistant R-1, R-2), on `propose_free_time` and `find_free_times`.

A request leaves the time open where it gives a range, or several times to choose among (R-1).
Within a range a free time is proposed. Of several times, one of those at which he is free is
proposed, at its own start and end, since the sender chose it (suggestions spec, "What every
suggestion keeps to"). A single time the item sets has nothing proposed.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime

from stevens_assistant.calendar.operations.free_times import (
    FreeTime,
    Preferences,
    Window,
    WorkingHours,
    find_free_times,
    hard_kept_times,
    hard_kept_within,
    meeting_length,
    propose_free_time,
)
from stevens_assistant.calendar.operations.scheduling import RequestWording
from stevens_assistant.calendar.primitives import Submit
from stevens_assistant.calls import Asker


@dataclass(frozen=True)
class RequestProposal:
    proposed: Window | None
    """The time proposed, where the request leaves the time open and a free one is left: the best
    of `free_for_all` where a person's schedule was read, else of `free`."""
    free: tuple[Window, ...]
    """His free times, as his calendar shows him, to show while he chooses (assistant R-2); none
    for a fixed time."""
    free_for_all: tuple[Window, ...]
    """The times of `free` at which every person named whose schedule was read is also free; none
    where no schedule was read."""
    kept: tuple[Window, ...]
    """The named times no hard preference rules out, whether or not he is free at them."""
    none_kept: bool
    """The request names or leaves open times and his hard preferences rule out every one; it is
    then raised with only the answers that keep to them (preferences spec R-80)."""
    unread: tuple[str, ...]
    """The people whose schedule could not be read, which `free_for_all` takes no account of, so
    that he is told so (R-2)."""


def propose_request_time(
    submit: Submit,
    asked_by: Asker,
    wording: RequestWording,
    *,
    time_zone: str,
    now: datetime,
    hard: Preferences,
    soft: Preferences,
    soft_in_words: tuple[str, ...] = (),
    hard_in_words: tuple[str, ...] = (),
    working_hours: WorkingHours | None = None,
    people: tuple[str, ...] = (),
    own_event: str | None = None,
) -> RequestProposal:
    """`people` are the others whose schedules are read, for a range and for several named times
    alike; `own_event` is the ID of the request's own event, which takes no time."""
    kept = hard_kept_times(
        submit,
        asked_by,
        wording.named,
        time_zone=time_zone,
        now=now,
        hard=hard,
        apart_from=own_event,
    )
    none_kept = (
        bool(wording.named or wording.open_within)
        and not kept
        and not hard_kept_within(
            submit,
            asked_by,
            wording.open_within,
            meeting_length(hard, wording.length, soft),
            time_zone=time_zone,
            now=now,
            hard=hard,
            apart_from=own_event,
        )
    )

    if wording.open_within:
        proposal = propose_free_time(
            submit,
            asked_by,
            within=wording.open_within,
            time_zone=time_zone,
            now=now,
            length=wording.length,
            hard=hard,
            soft=soft,
            soft_in_words=soft_in_words,
            hard_in_words=hard_in_words,
            working_hours=working_hours,
            people=people,
            apart_from=own_event,
        )
        first = proposal.proposed
        found = proposal.free
        return RequestProposal(
            None if first is None else (first.start, first.end),
            _windows(found.his),
            _windows(found.times) if found.schedule_read else (),
            kept,
            none_kept,
            found.unread,
        )

    if len(wording.named) < 2:
        return RequestProposal(None, (), (), kept, none_kept, ())

    # Each choice is searched as a window of its own length, which holds that one time.
    searches = tuple(
        find_free_times(
            submit,
            asked_by,
            within=((start, end),),
            time_zone=time_zone,
            now=now,
            length=end - start,
            hard=replace(hard, length=None),
            soft=soft,
            working_hours=working_hours,
            people=people,
            apart_from=own_event,
        )
        for start, end in kept
    )
    his = _best_first(time for search in searches for time in search.his)
    for_all = _best_first(time for search in searches for time in search.times)
    return RequestProposal(
        for_all[0] if for_all else None,
        his,
        for_all if any(search.schedule_read for search in searches) else (),
        kept,
        none_kept,
        tuple(dict.fromkeys(person for search in searches for person in search.unread)),
    )


def _windows(times: Iterable[FreeTime]) -> tuple[Window, ...]:
    return tuple((time.start, time.end) for time in times)


def _best_first(times: Iterable[FreeTime]) -> tuple[Window, ...]:
    """The times of several searches in `find_free_times`'s order."""
    return _windows(sorted(times, key=lambda time: (time.against, time.start)))
