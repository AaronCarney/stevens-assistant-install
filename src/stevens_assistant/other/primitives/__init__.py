"""The account primitives (Stevens project, `docs/areas/assistant/areas/account/design/account.md`):
one function per action, M1 to M3, O1, O2 and O4.

Each has a function that builds its `Call` and one that reads its answer; those stay in the file
that holds them. The primitive joins them around `submit`, which is `writes.submit` or a chain that
ends in it. The package offers the primitives; the data types are imported from their files.
ARCHITECTURE.md, section 2, places the module.
"""

from __future__ import annotations

from stevens_assistant.other.primitives.mailbox import (
    read_automatic_replies,
    read_mailbox_settings,
    set_automatic_replies,
)
from stevens_assistant.other.primitives.people import (
    list_people,
    list_users,
    read_own_profile,
    search_people,
    search_users,
)
from stevens_assistant.other.primitives.shared import Submit, answer_of

__all__ = [
    "Submit",
    "answer_of",
    "list_people",
    "list_users",
    "read_automatic_replies",
    "read_mailbox_settings",
    "read_own_profile",
    "search_people",
    "search_users",
    "set_automatic_replies",
]
