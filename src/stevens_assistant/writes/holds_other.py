"""Whether a deletion's result already holds (Stevens project, `docs/design/writes.md`, "Pieces",
the check against the same result, and "Order of steps", step 2; assistant C-24; E6.4)."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from typing import cast

from stevens_assistant.calls import Call, Command, Effect, Route
from stevens_assistant.gate.prompts import ZONE, removed_attachment, without_his_zone
from stevens_assistant.records import Records
from stevens_assistant.writes.holds_calendar import never_raises

_FILES_EXPANDED = "$expand=attachments($select=id,name,contentType,size)"
_HIS_ZONE_ASKED = re.compile(
    rf'Prefer:outlook\.timezone="{ZONE.pattern}", outlook\.body-content-type="text"'
)


def _deleted_already(call: Call, records: Records) -> bool:
    """Only the removal of an event's file can be told. A contact's delete cannot: the take-in can
    write REMOVED after CHANGED for one moved between folders, so no record shows it surely gone."""
    # Typed as text, but a check may not raise, and the parsers below do on anything else.
    if not all(isinstance(one, str) for one in cast(tuple[object, ...], call.command.arguments)):
        return False
    stripped = without_his_zone(call.command)
    removed = None if stripped is None else removed_attachment(stripped)
    if removed is None or len(call.read) != len(call.before):
        return False
    event, attachment = removed
    answers = [
        answer
        for before, answer in zip(call.before, call.read)
        if _is_read_with_files(before, event)
    ]
    return bool(answers) and all(_no_longer_on(event, attachment, one) for one in answers)


def _is_read_with_files(before: Command, event: str) -> bool:
    """Whether `before` is C24's expanded read of the event, exactly as
    `responding.remove_attachment_call` builds it: no other read is known to list every file. It is
    written out here because `writes` imports no primitive."""
    if (before.route, before.name) != (Route.MGRAPHCTL, "api"):
        return False
    match before.arguments:
        case ("GET", path, "--query", query, "--header", str(header), "--json"):
            return (
                path == f"/me/events/{event}"
                and query == _FILES_EXPANDED
                and _HIS_ZONE_ASKED.fullmatch(header) is not None
            )
        case _:
            return False


def _no_longer_on(event: str, attachment: str, read: str) -> bool:
    """Whether the event, as the read before answers it, has its whole list of files and none with
    this ID."""
    try:
        answer: object = json.loads(read)
    except (ValueError, TypeError, RecursionError):
        return False
    match answer:
        case {"id": str(read_of), "attachments": list()} if read_of == event:
            fields = cast(dict[str, object], answer)
            if "attachments@odata.nextLink" in fields:
                return False
            listed = cast(list[object], fields["attachments"])
            return all(_another_file(one, attachment) for one in listed)
        case _:
            return False


def _another_file(listed: object, attachment: str) -> bool:
    match listed:
        case {"id": str(other)}:
            return other != attachment
        case _:
            return False


HOLDS: Mapping[Effect, Callable[[Call, Records], bool]] = {
    Effect.DELETING_A_FOLDER_OR_ITEM: never_raises(_deleted_already),
}
