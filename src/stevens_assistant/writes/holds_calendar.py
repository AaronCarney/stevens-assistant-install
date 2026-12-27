"""Whether a calendar write's result already holds, whoever reached it (Stevens project,
`docs/design/writes.md`, "Pieces", the check against the same result, and "Order of steps", step 2;
assistant C-24; E6.4 outcome 6).

Each check is True only where the result surely holds. Where it cannot tell, it is False, and the
write goes on to the gate.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import cast

from stevens_assistant.calls import Call, Command, Effect, Route
from stevens_assistant.gate.prompts import removed_attachment
from stevens_assistant.records import Records
from stevens_assistant.writes.effects import ZONE, without_his_zone

_log = logging.getLogger(__name__)

_RESPONSES = {"accept": "accepted", "tentative": "tentativelyAccepted", "decline": "declined"}
"""Graph's `responseStatus` for each answer of `calendar respond`."""

_SHARING_LIST = Command.of_inputs(
    Route.SOFTERIA, "list-my-calendar-permissions", {"fetchAllPages": True}
)
"""C31's `sharing_call`."""

_FILES_EXPANDED = "$expand=attachments($select=id,name,contentType,size)"
_HIS_ZONE_ASKED = re.compile(
    rf'Prefer:outlook\.timezone="{ZONE.pattern}", outlook\.body-content-type="text"'
)
"""The query and the header of C24's read of the event."""


def _object(value: object) -> dict[str, object]:
    """`value` where it is a JSON object; else an empty one, which holds nothing."""
    return cast("dict[str, object]", value) if isinstance(value, dict) else {}


def _parsed(answer: str) -> dict[str, object]:
    try:
        return _object(json.loads(answer))
    except (ValueError, RecursionError):
        return {}


def _gets_event(read: Command, event: str) -> bool:
    """Whether `read` is C2's `event_call` of `event`, in a zone."""
    match (read.route, read.name, read.arguments):
        case (Route.MGRAPHCTL, "calendar get", ("--tz", zone, of, "--json")):
            return of == event and not zone.startswith("-") and ZONE.fullmatch(zone) is not None
        case _:
            return False


def _gets_event_with_files(read: Command, event: str) -> bool:
    """Whether `read` is C24's `api GET` of `event` with its files."""
    match (read.route, read.name, read.arguments):
        case (
            Route.MGRAPHCTL,
            "api",
            ("GET", path, "--query", query, "--header", str(header), "--json"),
        ):
            return (
                path == f"/me/events/{event}"
                and query == _FILES_EXPANDED
                and _HIS_ZONE_ASKED.fullmatch(header) is not None
            )
        case _:
            return False


def _event_read(
    call: Call, event: str, reads: Callable[[Command, str], bool] = _gets_event
) -> dict[str, object] | None:
    """The event `event` as the call's one read before answered it; None where that read is not
    the one the primitive builds, or the answer is not of that event. The forms are restated here
    because `writes` ranks below the primitives; the tests build each call through them."""
    before, answer = call.sole_before(), call.sole_read()
    if before is None or answer is None or not reads(before, event):
        return None
    found = _parsed(answer)
    return found if found.get("id") == event else None


def _answered(call: Call, command: Command) -> bool:
    """His `responseStatus` is the answer asked, and the call sends none. The read does not say
    whether an answer was sent, and a comment or a proposed time is something the organiser may
    not have had, so a call that would send any of them never holds."""
    match command.arguments:
        case (event, answer, *options) if "--no-send" in options and set(options) <= {
            "--no-send",
            "--json",
        }:
            found = _event_read(call, event)
            if found is None or found.get("isOrganizer") is not False:
                return False
            response = _object(found.get("responseStatus")).get("response")
            return response == _RESPONSES.get(answer, "")
        case _:
            return False


def _inputs(command: Command, *keys: str) -> dict[str, object] | None:
    """The command's inputs where they are `keys` and no others."""
    inputs = command.inputs()
    return inputs if inputs.keys() == set(keys) else None


def _cancelled(call: Call, command: Command) -> bool:
    """His meeting is shown cancelled and the call carries no comment, which the attendees may not
    have had."""
    inputs = _inputs(command, "eventId", "body")
    if inputs is None or inputs["body"] not in ({}, {"Comment": ""}):
        return False
    found = _event_read(call, str(inputs["eventId"])) or {}
    return found.get("isOrganizer") is True and found.get("isCancelled") is True


def _list(value: object) -> list[object] | None:
    return cast("list[object]", value) if isinstance(value, list) else None


def _names(value: object) -> set[str] | None:
    """`value` as a set of names; None where it is no list of texts."""
    found = _list(value)
    if found is None or not all(isinstance(name, str) for name in found):
        return None
    return set(cast("list[str]", found))


def _people(value: object) -> set[tuple[str, str]] | None:
    """Each attendee by address and type, one with no type being required; None where one has no
    address, or a type that is not text."""
    found: set[tuple[str, str]] = set()
    entries = _list(value)
    if entries is None:
        return None
    for entry in map(_object, entries):
        address = _object(entry.get("emailAddress")).get("address")
        kind = entry.get("type", "required")
        if not isinstance(address, str) or not isinstance(kind, str):
            return None
        found.add((address.casefold(), kind))
    return found


def _same_text(part: str, asked: object, held: object) -> bool:
    """Both objects have the text `part`, and the same."""
    wanted = _object(asked).get(part)
    return isinstance(wanted, str) and _object(held).get(part) == wanted


def _same_time(asked: object, held: object) -> bool:
    """Two of Graph's times in one zone; times named in two zones are not compared."""
    if not _same_text("timeZone", asked, held):
        return False
    asked, held = _object(asked), _object(held)
    try:
        return datetime.fromisoformat(str(asked.get("dateTime"))) == datetime.fromisoformat(
            str(held.get("dateTime"))
        )
    except ValueError:
        return False


def _same_recurrence(asked: object, held: object) -> bool:
    """Every field sent is as asked. Graph also answers the fields a kind of pattern does not use,
    which the call does not send (`recurrence_in_graph` sends every one its kind needs)."""
    for part in ("pattern", "range"):
        wanted, has = _object(_object(asked).get(part)), _object(_object(held).get(part))
        if not wanted:
            return False
        for key, value in wanted.items():
            if key not in has:
                return False
            if key == "daysOfWeek":
                days = _names(value)
                if days is None or days != _names(has.get(key)):
                    return False
            elif has.get(key) != value:
                return False
    return True


def _field_holds(key: str, asked: object, event: dict[str, object]) -> bool:
    """Whether the event as read has `asked` at the body key `key` of C10's change. A key not
    named here cannot be told."""
    held = event.get(key)
    match key:
        case "subject":
            return isinstance(asked, str) and held == asked
        case "start" | "end":
            return _same_time(asked, held)
        case "location":
            return _same_text("displayName", asked, held)
        case "body":
            return all(_same_text(part, asked, held) for part in ("contentType", "content"))
        case "attendees":
            people = _people(asked)
            return people is not None and people == _people(held)
        case "categories":
            names = _names(asked)
            return names is not None and names == _names(held)
        case "isReminderOn" | "reminderMinutesBeforeStart":
            return isinstance(asked, int) and type(held) is type(asked) and held == asked
        case "recurrence":
            return _same_recurrence(asked, held)
        case _:
            return False


def _changed(call: Call, records: Records, command: Command) -> bool:
    """Each field of C10's change already as asked, by the read before. A change with none, which
    sets his categories or reminder alone, never holds: the records hold no reminder, and cannot
    tell whether an event's latest happening carried its categories, so an older list may stand
    after he changed it in Outlook."""
    inputs = _inputs(command, "eventId", "body") or {}
    event, body = str(inputs.get("eventId")), _object(inputs.get("body"))
    if not body:
        return False
    if call.before:
        found = _event_read(call, event)
        return found is not None and all(
            _field_holds(key, value, found) for key, value in body.items()
        )
    return False


def _has_teams_link(call: Call, command: Command) -> bool:
    match command.arguments:
        case (event, "--teams", "--json"):
            found = _event_read(call, event) or {}
            return (
                found.get("isOnlineMeeting") is True
                and found.get("onlineMeetingProvider") == "teamsForBusiness"
            )
        case _:
            return False


def _file_gone(call: Call, command: Command) -> bool:
    """C24: the event's files, read whole, no longer list the one to be removed."""
    removed = removed_attachment(command)
    if removed is None:
        return False
    event, attachment = removed
    found = _event_read(call, event, _gets_event_with_files) or {}
    files = _list(found.get("attachments"))
    return (
        files is not None
        and "attachments@odata.nextLink" not in found
        and _all_others(files, attachment)
    )


def _marked_whole(listing: dict[str, object]) -> bool:
    """Whether softeria's list is all of it: no next page, and no `_meta` or one that is an object
    with `result_has_more` absent or exactly False, as for mail's lists (`holds_mail`)."""
    meta = listing.get("_meta", {})
    return (
        "@odata.nextLink" not in listing
        and isinstance(meta, dict)
        and cast("dict[str, object]", meta).get("result_has_more", False) is False
    )


def _all_others(entries: list[object], gone: str) -> bool:
    """Whether every entry is named by an ID, and none by `gone`."""
    ids = [_object(entry).get("id") for entry in entries]
    return all(isinstance(one, str) and one != gone for one in ids)


def _sharing_holds(call: Call, records: Records) -> bool:
    """C32 and X5, by the list of who has access, read before. A new share has no read before."""
    before, answer = call.sole_before(), call.sole_read()
    if before != _SHARING_LIST or answer is None:
        return False
    listing = _parsed(answer)
    entries = _list(listing.get("value"))
    if entries is None:
        return False
    command = call.command
    if command.route is not Route.SOFTERIA:
        return False
    match command.name:
        case "delete-my-calendar-permission":
            inputs = _inputs(command, "calendarPermissionId")
            share = None if inputs is None else inputs["calendarPermissionId"]
            return _marked_whole(listing) and isinstance(share, str) and _all_others(entries, share)
        case "update-my-calendar-permission":
            inputs = _inputs(command, "calendarPermissionId", "body") or {}
            share, body = inputs.get("calendarPermissionId"), _object(inputs.get("body"))
            return (
                isinstance(share, str)
                and body.keys() == {"role"}
                and isinstance(body["role"], str)
                and any(
                    one.get("id") == share and one.get("role") == body["role"]
                    for one in map(_object, entries)
                )
            )
        case _:
            return False


def _event_holds(call: Call, records: Records) -> bool:
    """For each effect on an event, by the command, because one effect has several commands. A
    delete never holds: its read before showed the event, since a failed read stops the call."""
    command = without_his_zone(call.command)
    if command is None:
        return False
    match (command.route, command.name):
        case (Route.MGRAPHCTL, "calendar respond"):
            return _answered(call, command)
        case (Route.SOFTERIA, "cancel-calendar-event"):
            return _cancelled(call, command)
        case (Route.SOFTERIA, "update-calendar-event"):
            return _changed(call, records, command)
        case (Route.MGRAPHCTL, "calendar update"):
            return _has_teams_link(call, command)
        case (Route.MGRAPHCTL, "api"):
            return _file_gone(call, command)
        case _:
            return False


def never_raises(check: Callable[[Call, Records], bool]) -> Callable[[Call, Records], bool]:
    """A check that fails cannot tell, so it is False. This takes what the tests of each shape do
    not, such as a command whose inputs are no JSON object."""

    def checked(call: Call, records: Records) -> bool:
        try:
            return check(call, records)
        except Exception as error:  # noqa: BLE001 - whatever it is, the write goes on to the gate
            # The type alone: the text of an error may hold what was read of his account.
            _log.warning("a result check failed: %s", type(error).__name__)
            return False

    return checked


HOLDS: Mapping[Effect, Callable[[Call, Records], bool]] = {
    Effect.ANSWERING: never_raises(_event_holds),
    Effect.EVENT_WITHOUT_A_MESSAGE: never_raises(_event_holds),
    Effect.MEETING: never_raises(_event_holds),
    Effect.DELETING_AN_EVENT: never_raises(_event_holds),
    Effect.CHANGING_AN_EVENT: never_raises(_event_holds),
    Effect.SHARING_HIS_CALENDAR: never_raises(_sharing_holds),
}
