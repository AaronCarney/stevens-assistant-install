"""The contacts design's operations (Stevens project,
`docs/areas/assistant/areas/contacts/design/contacts.md`, "Pieces"), offered to chains and requests.
The data types and protocols are imported from their files. ARCHITECTURE.md, section 2, places the
module."""

from __future__ import annotations

from stevens_assistant.contacts.operations.changes import changes_since
from stevens_assistant.contacts.operations.folders import (
    count_folder,
    folder_tree,
    list_all_contacts,
    search_contacts,
)
from stevens_assistant.contacts.operations.merge import (
    changes_since_merge,
    load_contact_set,
    save_contact_set,
)

__all__ = [
    "changes_since",
    "changes_since_merge",
    "count_folder",
    "folder_tree",
    "list_all_contacts",
    "load_contact_set",
    "save_contact_set",
    "search_contacts",
]
