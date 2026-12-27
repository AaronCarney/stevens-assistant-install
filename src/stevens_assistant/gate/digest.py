"""The two digests of a call (Stevens project, `docs/areas/approvals/design/gate.md`, "Data"):
`digest`, SHA-256 over what the call will carry out, and `approval_digest`, which an approval is
matched by and which also covers what he was shown of the call's read before it."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict

from stevens_assistant.calls import Call
from stevens_assistant.gate.prompts import covered_read


def digest(call: Call) -> str:
    """Covers the command with every argument, the items' IDs and the whole content. The block on a
    repeat and the idempotency key use it.

    The read before the call and its answer are left out, because once a write has landed the next
    read differs, and the same call would pass for a new one. Who asked, a model's description, the prepared entry's number, the request's kind, the line
    on what is done instead and the items' version markers are left out, because none of them is
    carried out. The gate itself keeps an approval to its kind and line, and replaces an open prompt
    that holds another of either.
    """
    content = None if call.content is None else asdict(call.content)
    if call.content is not None and content is not None:
        content["attachments"] = [
            [attachment.name, hashlib.sha256(attachment.content).hexdigest()]
            for attachment in call.content.attachments
        ]
    # JSON keeps each value apart from its neighbours, so text cannot move from one to the next.
    covered: dict[str, object] = {
        "command": asdict(call.command),
        "items": [item.item for item in call.items],
        "content": content,
    }
    return _hashed(covered)


def approval_digest(call: Call) -> str:
    """What an approval and an open prompt are matched by: for a call that reads its item first,
    `digest` with that read's command and what `prompts.covered_read` takes from its answer, so an
    approval holds only while what he was shown stands; for any other call, `digest` itself. What a
    primitive tells the prompt of the item as it stands, such as K11's counts or M3's replies, is
    covered the same way, and so is the zone a waiting message's send time was shown in."""
    told = [
        asdict(shown)
        for shown in (call.folder_holds, call.replies_now)
        if shown is not None
    ]
    if call.zone is not None and call.content is not None and call.content.waits:
        told.append({"zone": call.zone})  # Goes at was shown in it.
    if not call.before and not told:
        return digest(call)
    if not call.before:
        return _hashed([digest(call), told])
    covered = [digest(call), [asdict(each) for each in call.before], covered_read(call)]
    return _hashed([*covered, told] if told else covered)


def _hashed(covered: object) -> str:
    canonical = json.dumps(covered, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
