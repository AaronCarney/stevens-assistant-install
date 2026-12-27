"""The contacts primitives (Stevens project, `docs/areas/assistant/areas/contacts/design/contacts.md`):
one function per action, K1 to K12.

Each has a function that builds its `Call` and, where its answer is read, one that reads it; those
stay in the file that holds them. The primitive joins them around `submit`, which is
`writes.submit` or a chain that ends in it. The package offers the primitives, the readers of what
a write made, his main folder's ID and the restart error; the data types are imported from their
files. ARCHITECTURE.md, section 2, places the module.
"""

from __future__ import annotations

from stevens_assistant.contacts.primitives.changes import (
    add_contact,
    change_contact,
    contact_added,
    delete_contact,
)
from stevens_assistant.contacts.primitives.folders import (
    create_folder,
    delete_folder,
    folder_made,
    rename_folder,
)
from stevens_assistant.contacts.primitives.reads import (
    ChangesExpired,
    folder_changes,
    folder_list_changes,
    list_contacts,
    list_folders,
    read_contact,
    read_folder,
    search_folder,
)
from stevens_assistant.contacts.primitives.shared import (
    Submit,
    answer_of,
    main_folder,
    main_folder_id,
)

__all__ = [
    "ChangesExpired",
    "Submit",
    "add_contact",
    "answer_of",
    "change_contact",
    "contact_added",
    "create_folder",
    "delete_contact",
    "delete_folder",
    "folder_changes",
    "folder_list_changes",
    "folder_made",
    "list_contacts",
    "list_folders",
    "main_folder",
    "main_folder_id",
    "read_contact",
    "read_folder",
    "rename_folder",
    "search_folder",
]
