"""The reads of `find_changes`, bound to the primitives (Stevens project,
`docs/design/chains/find-changes.md`). It is here because it reads both `chains.find_changes` and
`contacts.operations`, and the requests are the lowest rank above them that no slice's independence
keeps from the other slices' reads (CH-153, `.importlinter`). It is no request of his."""

from __future__ import annotations

from stevens_assistant.calendar.primitives.reads import event_changes
from stevens_assistant.chains.find_changes import ASKED_BY, CONTACTS_READER, Reads
from stevens_assistant.contacts.operations.changes import changes_since
from stevens_assistant.contacts.primitives import Submit
from stevens_assistant.mail.primitives.changes import folder_changes, folder_list_changes
from stevens_assistant.mail.primitives.folders import get_folder


def find_changes_reads(submit: Submit) -> Reads:
    """`submit` is `writes.submit`. Contacts' marks come from the pass at each read. A folder's
    messages come with their internet headers, which the take-in's sender check reads (arrivals
    R-120): a folder made after the core starts is read whole here, and its mark keeps that read's
    fields (the reviewer's M2). The Inbox read for new_mail takes them too, though new_mail reads
    them from the message itself; it is read whole only on its first pass or a refused mark."""
    return Reads(
        folder_list=lambda mark: folder_list_changes(submit, mark, ASKED_BY),
        folder=lambda folder, mark: folder_changes(
            submit, folder, mark, ASKED_BY, with_headers=True, immutable_ids=True
        ),
        inbox=lambda: get_folder(submit, "inbox", ASKED_BY).id,
        events=lambda state: event_changes(submit, ASKED_BY, state, immutable_ids=True),
        contacts=lambda marks: changes_since(submit, CONTACTS_READER, marks, ASKED_BY),
    )
