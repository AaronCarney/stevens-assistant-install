"""Whether a follow-on runs on items already on his account, from the settings store (Stevens
project, `docs/areas/records/design/take-in.md`, "The follow-on" and setup step 6;
`docs/design/chains/take-in-account.md`, extension 2a; settings R-99).

`FollowOns.on_existing` is this module's `on_existing_from`, given his settings store.
"""

from __future__ import annotations

from collections.abc import Callable

from stevens_assistant.chains.take_in_account.types import FollowOn
from stevens_assistant.settings import SettingsStore, UnknownSetting
from stevens_assistant.settings.records import Reach

_ROWS = {
    FollowOn.TAG_PEOPLE: "tagging-a-person",
    FollowOn.PUT_CATEGORIES_ON_EVENTS: "categorising-an-event-by-a-part",
}
"""The settings appendix row that governs each follow-on. `withdraw_answered_request` has none: it
takes back a request the product raised, which no row names, and no design says it runs on the
backlog, so it is off for existing items."""


def on_existing_from(settings: SettingsStore) -> Callable[[FollowOn], bool]:
    """Gives the function that answers for each follow-on from its setting's field for items
    already on his account. It reads the store at each call, so that a setting he changes before
    setup reaches the backlog is honoured. A setting the store does not hold is off."""

    def on_existing(follow_on: FollowOn) -> bool:
        row_id = _ROWS.get(follow_on)
        if row_id is None:
            return False
        try:
            setting = settings.current(row_id)
        except UnknownSetting:
            return False
        return setting.reach is Reach.EXISTING_TOO

    return on_existing
