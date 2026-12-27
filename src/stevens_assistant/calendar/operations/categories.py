"""The operations of `put_categories_on_events` that sit in the calendar slice (Stevens project,
`docs/design/chains/put-categories-on-events.md`, steps 2 and 1a/2a/3a; unasked-work R-235; E8.6,
Architecture notes): which parts of his setting for categories on events cover an event, and the end
of a run that puts no category on.

Each reads only the setting and the event's happening as `records` holds it, and calls no primitive. The types they answer in
are the chain's, in `chains`, which ranks below.
"""

from __future__ import annotations

from stevens_assistant.chains.put_categories_on_events import (
    CategoryPart,
    SkipReason,
    Skipped,
)
from stevens_assistant.records.happenings import Happening
from stevens_assistant.settings.records import ItemFacts, Setting

__all__ = ["find_category_parts", "skip_event_category"]


def find_category_parts(setting: Setting | None, event: Happening) -> tuple[CategoryPart, ...]:
    """Step 2: each part of `setting` that covers `event`, in the setting's order, by the words in
    the event's subject alone (E8.6 outcome 1; the closed condition kinds of the settings design,
    Data). `setting` None, or a setting with no part, covers nothing (R-235: no part until he sets
    one). A part whose cover cannot be told does not cover the event."""
    if setting is None:
        return ()
    subject = event.fields.get("subject")
    if not isinstance(subject, str):
        return ()
    # Only the subject is filled in, so a condition of any other kind cannot be told.
    item = ItemFacts(subject=subject)
    # A part's action is its category. The setting's action names the work, so it is no fallback.
    return tuple(
        CategoryPart(part, part.action)
        for part in setting.parts
        if part.action is not None and part.covers(item) is True
    )


def skip_event_category(happening: int | None, reason: SkipReason) -> Skipped:
    """Extensions 1a, 2a and 3a: ends the run for the event, putting nothing on and asking nothing."""
    return Skipped(happening, reason)
