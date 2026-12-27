"""The calendar's primitives that answer an invitation and change an event's attachments: C15 to
C18, C23 and C24 (Stevens project, `docs/areas/assistant/areas/calendar/areas/events/design/events.md`,
"Pieces"). Each builds its call and hands it to `submit`, which runs the gate, the dry run and the
audit. Each takes IDs, never display names.
"""

from __future__ import annotations

import base64
import json
import mimetypes
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from stevens_assistant.calendar.primitives.changing import read_standing
from stevens_assistant.calendar.primitives.reads import event_call
from stevens_assistant.calendar.primitives.shared import (
    Submit,
    answer_of,
    check_time_zone,
)
from stevens_assistant.calls import Asker, Call, Command, EventAfter, ItemVersion, Route
from stevens_assistant.gate import Waiting
from stevens_assistant.m365.errors import (
    M365Error,
    NoPermission,
    NotFoundOrInvalid,
    OutcomeUnknown,
    ProgramFailed,
)
from stevens_assistant.writes import AlreadyDone, Done, Result
from stevens_assistant.workfolder import Refused, WorkFolder
from stevens_assistant.writes.effects import is_graph_id

type _Answer = Literal["accept", "tentative", "decline"]


def _check_id(item: str, kind: str) -> str:
    """An ID goes into a Graph path, where `..`, for one, would reach another item, and into
    mgraphctl's command line, where one that starts with `-` would be read as an option."""
    if not is_graph_id(item) or item.startswith("-"):
        raise NotFoundOrInvalid(f"this is not the ID of {kind}")
    return item


# C15 to C17, an answer to an invitation


def accept(
    submit: Submit,
    event: str,
    time_zone: str,
    asked_by: Asker,
    *,
    comment: str | None = None,
    send: bool = True,
    version: str | None = None,
) -> Result:
    """Accepts the invitation with the ID `event`. `send` False answers no one (R-386)."""
    return submit(
        accept_call(event, time_zone, asked_by, comment=comment, send=send, version=version)
    )


def accept_call(
    event: str,
    time_zone: str,
    asked_by: Asker,
    *,
    comment: str | None = None,
    send: bool = True,
    version: str | None = None,
) -> Call:
    return _respond_call(event, "accept", time_zone, asked_by, comment, send, version)


def accept_tentatively(
    submit: Submit,
    event: str,
    time_zone: str,
    asked_by: Asker,
    *,
    comment: str | None = None,
    send: bool = True,
    version: str | None = None,
) -> Result:
    """Accepts the invitation with the ID `event` tentatively, as `accept` does."""
    return submit(
        accept_tentatively_call(
            event, time_zone, asked_by, comment=comment, send=send, version=version
        )
    )


def accept_tentatively_call(
    event: str,
    time_zone: str,
    asked_by: Asker,
    *,
    comment: str | None = None,
    send: bool = True,
    version: str | None = None,
) -> Call:
    return _respond_call(event, "tentative", time_zone, asked_by, comment, send, version)


def decline(
    submit: Submit,
    event: str,
    time_zone: str,
    asked_by: Asker,
    *,
    comment: str | None = None,
    send: bool = True,
    version: str | None = None,
) -> Result:
    """Declines the invitation with the ID `event`, as `accept` does. The event leaves his calendar
    whether or not the answer is sent (`action-facts.A33`)."""
    return submit(
        decline_call(event, time_zone, asked_by, comment=comment, send=send, version=version)
    )


def decline_call(
    event: str,
    time_zone: str,
    asked_by: Asker,
    *,
    comment: str | None = None,
    send: bool = True,
    version: str | None = None,
) -> Call:
    return _respond_call(event, "decline", time_zone, asked_by, comment, send, version)


def _respond_call(
    event: str,
    answer: _Answer,
    time_zone: str,
    asked_by: Asker,
    comment: str | None,
    send: bool,
    version: str | None,
) -> Call:
    """mgraphctl's `calendar respond` (`mgraphctl.G41`). Raises `NotFoundOrInvalid` for a comment
    with no answer sent, before the call, because Graph refuses it (`action-facts.A33`)."""
    _check_id(event, "an event")
    if comment and not send:
        raise NotFoundOrInvalid(
            "a comment goes only with his answer; send the answer or leave the comment out"
        )
    arguments = (
        event,
        answer,
        *(("--comment", comment) if comment else ()),
        *(() if send else ("--no-send",)),
    )
    return Call(
        Command(Route.MGRAPHCTL, "calendar respond", arguments),
        asked_by,
        items=(ItemVersion(event, version),),
        event=EventAfter(gone=answer == "decline", sends_update=send),
        before=(event_call(event, time_zone, asked_by).command,),
    )


# C18, a new time proposed

_REFUSED_PROPOSAL = (
    "InvalidTimeProposalException",
    "Attendees cannot propose a new time",
)
"""How Graph's 400 for an organiser who takes no proposals is told apart from other 400s: its inner
error type, or its text where a route passes only the message (`action-facts.A28`)."""

PROPOSALS_NOT_TAKEN = "nothing was sent: the organiser does not take proposals of a new time"
"""What he is told where the organiser takes no proposals."""


def propose_time(
    submit: Submit,
    event: str,
    start: datetime,
    end: datetime,
    time_zone: str,
    asked_by: Asker,
    *,
    decline: bool = False,
    comment: str | None = None,
    version: str | None = None,
) -> Result:
    """Proposes `start` to `end` for the invitation with the ID `event`, accepting it tentatively,
    or declining it where `decline`. The times are his wall-clock times in `time_zone`, the zone his
    mailbox settings give. A proposal always answers the organiser (`actions.C18`).

    Reads the event first, as `checked_proposal` does. A time he takes on his own meeting is
    C10."""
    call = checked_proposal(
        submit,
        event,
        start,
        end,
        time_zone,
        asked_by,
        decline=decline,
        comment=comment,
        version=version,
    )
    try:
        return submit(call)
    except NotFoundOrInvalid as error:
        if proposal_refused(error):
            raise NotFoundOrInvalid(PROPOSALS_NOT_TAKEN) from error
        raise


def checked_proposal(
    submit: Submit,
    event: str,
    start: datetime,
    end: datetime,
    time_zone: str,
    asked_by: Asker,
    *,
    decline: bool = False,
    comment: str | None = None,
    version: str | None = None,
) -> Call:
    """`propose_time_call`'s call, once the event is read (C2). Raises `NotFoundOrInvalid` where its
    organiser takes no proposals (R-389). Graph may still refuse the call, which
    `proposal_refused` tells apart."""
    call = propose_time_call(
        event,
        start,
        end,
        time_zone,
        asked_by,
        decline=decline,
        comment=comment,
        version=version,
    )
    if not _takes_proposals(answer_of(submit, event_call(event, time_zone, asked_by))):
        raise NotFoundOrInvalid(PROPOSALS_NOT_TAKEN)
    return call


def propose_time_call(
    event: str,
    start: datetime,
    end: datetime,
    time_zone: str,
    asked_by: Asker,
    *,
    decline: bool = False,
    comment: str | None = None,
    version: str | None = None,
) -> Call:
    """mgraphctl's `calendar respond` with `--propose-start` and `--propose-end` (`mgraphctl.G41`),
    never `--no-send`, because Graph takes a proposal only with the answer sent (`actions.C18`).
    `--tz` always, because mgraphctl's own default is the laptop's zone (the design's "Data")."""
    _check_id(event, "an event")
    if start.tzinfo is not None or end.tzinfo is not None:
        raise NotFoundOrInvalid(
            "a proposed time is given in his zone, without an offset"
        )
    if not start < end:
        raise NotFoundOrInvalid("a proposed time ends after it starts")
    check_time_zone(time_zone)
    answer: _Answer = "decline" if decline else "tentative"
    arguments = (
        *("--tz", time_zone),  # First: `writes` moves it before the subcommand.
        *(event, answer),
        *("--propose-start", start.isoformat(timespec="seconds")),
        *("--propose-end", end.isoformat(timespec="seconds")),
        *(("--comment", comment) if comment else ()),
    )
    return Call(
        Command(Route.MGRAPHCTL, "calendar respond", arguments),
        asked_by,
        items=(ItemVersion(event, version),),
        event=EventAfter(gone=decline, sends_update=True),
        before=(event_call(event, time_zone, asked_by).command,),
    )


def proposal_refused(error: M365Error) -> bool:
    """Whether `error` is Graph's refusal of a proposal because the organiser takes none."""
    return any(sign in str(error) for sign in _REFUSED_PROPOSAL)


def _takes_proposals(answer: str) -> bool:
    """Whether the event a read gave lets its attendees propose a new time. Graph's default is true,
    so an event that does not say is taken to allow it, and Graph's own refusal then tells him."""
    try:
        event: Any = json.loads(answer)
        allowed = event.get("allowNewTimeProposals", True)
    except (ValueError, AttributeError, RecursionError) as error:
        raise ProgramFailed("mgraphctl's answer is not an event") from error
    return allowed is not False


# C23 and C24, not on an invitation


def _check_attachments_are_his(
    submit: Submit, event: str, time_zone: str, asked_by: Asker
) -> None:
    """A file attached or removed changes the meeting itself, which his account cannot do on an
    invitation (R-427, `action-facts.A31`)."""
    if not read_standing(submit, event, time_zone, asked_by).organises:
        raise NoPermission(
            "On an invitation only its reminder and categories can be changed, not its files."
            " To change the meeting, propose a new time or ask its organiser."
        )


# C24, an attachment taken off an event


def remove_attachment(
    submit: Submit,
    event: str,
    attachment: str,
    time_zone: str,
    asked_by: Asker,
    *,
    version: str | None = None,
) -> Result:
    """Takes the attachment with the ID `attachment` off the event with the ID `event`, as
    `checked_removal` allows."""
    return submit(
        checked_removal(submit, event, attachment, time_zone, asked_by, version=version)
    )


def checked_removal(
    submit: Submit,
    event: str,
    attachment: str,
    time_zone: str,
    asked_by: Asker,
    *,
    version: str | None = None,
) -> Call:
    """`remove_attachment_call`'s call, once the event is read (C2). Raises `NoPermission` where it
    is an invitation (R-427)."""
    call = remove_attachment_call(event, attachment, time_zone, asked_by, version=version)
    _check_attachments_are_his(submit, event, time_zone, asked_by)
    return call


def remove_attachment_call(
    event: str,
    attachment: str,
    time_zone: str,
    asked_by: Asker,
    *,
    version: str | None = None,
) -> Call:
    """mgraphctl's `api DELETE`, because neither program has a tool for it (`mgraphctl.G28`,
    `actions.C24`). Graph sends a meeting's attendees nothing for it (`action-facts.A61`). The read before it takes the event's files too, which
    his approval names."""
    path = f"/me/events/{_check_id(event, 'an event')}/attachments/" + _check_id(
        attachment, "an attachment"
    )
    return Call(
        Command(Route.MGRAPHCTL, "api", ("DELETE", path, "--json")),
        asked_by,
        items=(ItemVersion(event, version),),
        event=EventAfter(sends_update=False),
        before=(_event_with_files(event, time_zone, asked_by),),
    )


def _event_with_files(event: str, time_zone: str, asked_by: Asker) -> Command:
    """The event with its attachments' names, types and sizes, which `calendar get` has no option
    to give. mgraphctl's `api GET` passes Graph's answer through as `calendar get --json` does, and
    the header asks what `calendar get` asks: his zone and a text body."""
    # Its checks of the ID and the zone; a zone it takes can stand in the header's quoted string.
    event_call(event, time_zone, asked_by)
    arguments = (
        "GET",
        f"/me/events/{event}",
        *("--query", "$expand=attachments($select=id,name,contentType,size)"),
        "--header",
        f'Prefer:outlook.timezone="{time_zone}", outlook.body-content-type="text"',
        "--json",
    )
    return Command(Route.MGRAPHCTL, "api", arguments)


# C23, a file attached to an event

SINGLE_REQUEST_LIMIT = 3 * 1024 * 1024
"""The size, in bytes, from which a file needs an upload session: Graph takes up to 3 MB in one
request (`actions.C23`)."""


def attach_file(
    submit: Submit,
    event: str,
    file: Path,
    work_folder: Path,
    time_zone: str,
    asked_by: Asker,
    *,
    version: str | None = None,
) -> Result:
    """Attaches `file`, which lies in `work_folder`, the sessions' working folder (assistant CH-17),
    to the event with the ID `event`, as `checked_attachment` allows. `attachment_made` gives the
    attachment's ID from the result."""
    return submit(
        checked_attachment(
            submit, event, file, work_folder, time_zone, asked_by, version=version
        )
    )


def checked_attachment(
    submit: Submit,
    event: str,
    file: Path,
    work_folder: Path,
    time_zone: str,
    asked_by: Asker,
    *,
    version: str | None = None,
) -> Call:
    """`attach_file_call`'s call, once the event is read (C2). Raises `NoPermission` where it is an
    invitation (R-427)."""
    call = attach_file_call(event, file, work_folder, time_zone, asked_by, version=version)
    _check_attachments_are_his(submit, event, time_zone, asked_by)
    return call


def attach_file_call(
    event: str,
    file: Path,
    work_folder: Path,
    time_zone: str,
    asked_by: Asker,
    *,
    version: str | None = None,
) -> Call:
    """softeria's `add-calendar-event-attachment` below the single-request limit (`softeria.F46`).
    From it the design names `upload-attachment-from-file` (`softeria.F38`), which softeria offers
    only where it was started with `MS365_MCP_UPLOAD_DIRS`; no start sets that yet, so such a file
    raises `NoPermission`, no route. Graph sends a meeting's attendees nothing for it
    (`action-facts.A61`)."""
    _check_id(event, "an event")
    found = _named_in(file, work_folder)
    size = found.stat().st_size
    if size >= SINGLE_REQUEST_LIMIT:
        raise NoPermission(
            "a file of 3 MB or more needs softeria's upload tool, which is not set up yet"
        )
    body = {
        "@odata.type": "#microsoft.graph.fileAttachment",
        "name": found.name,
        "contentBytes": base64.b64encode(found.read_bytes()).decode("ascii"),
        "contentType": mimetypes.guess_type(found.name)[0]
        or "application/octet-stream",
    }
    return Call(
        Command.of_inputs(
            Route.SOFTERIA,
            "add-calendar-event-attachment",
            {"eventId": event, "body": body},
        ),
        asked_by,
        items=(ItemVersion(event, version),),
        event=EventAfter(sends_update=False),
        before=(event_call(event, time_zone, asked_by).command,),
    )


def _named_in(file: Path, work_folder: Path) -> Path:
    """`file`, where the working folder's own rule lets a tool act on it (`WorkFolder.resolve`). A
    relative `file` is taken from the working folder."""
    no_file = f"{file.name!r} is not a file of the working folder"
    outside = f"{file.name!r} is outside the working folder"
    try:
        folder = work_folder.resolve(strict=True)
    except OSError as error:
        raise NotFoundOrInvalid(no_file) from error
    base = work_folder.absolute()
    given = base / file
    try:
        # The rule takes a path from the folder, which `file` may name by its own or its real path.
        name = given.relative_to(base if given.is_relative_to(base) else folder)
        found = WorkFolder(folder).resolve(name.as_posix())
    except ValueError as error:
        raise NotFoundOrInvalid(outside) from error
    except Refused as error:
        try:
            inside = given.resolve().is_relative_to(folder)
        except OSError as unreadable:
            raise NotFoundOrInvalid(no_file) from unreadable
        raise NotFoundOrInvalid(no_file if inside else outside) from error
    except OSError as error:
        raise NotFoundOrInvalid(no_file) from error
    if not found.is_file():
        raise NotFoundOrInvalid(no_file)
    return found


def attachment_made(result: Result) -> str:
    """The ID of the attachment `attach_file` made. Raises `OutcomeUnknown` where the answer names
    none, because the attachment may be on the event."""
    match result:
        case Done(answer=answer):
            try:
                named: Any = json.loads(answer)
            except (ValueError, RecursionError):
                named = None
            match named:
                case {"id": str(attachment)} if attachment:
                    return attachment
                case _:
                    pass
        case AlreadyDone():  # Its work entry names the event, not the attachment.
            pass
        case Waiting():
            raise TypeError(
                "the attachment is held for his approval and is not made yet"
            )
    raise OutcomeUnknown("softeria did not say which attachment it made")
