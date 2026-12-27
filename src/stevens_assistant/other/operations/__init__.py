"""The account design's operations (Stevens project,
`docs/areas/assistant/areas/account/design/account.md`, "Interface"), offered to chains and requests.
The data types are imported from their files. ARCHITECTURE.md, section 2, places the module."""

from __future__ import annotations

from stevens_assistant.other.operations.people import find_person, own_addresses
from stevens_assistant.other.operations.replies import automatic_replies_now
from stevens_assistant.other.operations.zone import mailbox_zone

__all__ = ["automatic_replies_now", "find_person", "mailbox_zone", "own_addresses"]
