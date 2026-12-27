"""The sorting primitives that mark one message (Stevens project,
`docs/areas/assistant/areas/mail/areas/sorting/design/mail-sorting.md`): Mail 11 to 14, 16 and 53,
and M12 for messages. Each has a function that builds its `Call`, with the program and command its
row of "Pieces" gives, and the primitive hands that call to `submit`. None reads an answer, and none
decides whether he is asked, which `writes` and `gate` do.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Literal

from stevens_assistant.calls import Asker, Call, Command, ItemVersion, Route
from stevens_assistant.m365.errors import NotFoundOrInvalid
from stevens_assistant.mail.primitives import Submit
from stevens_assistant.writes import Result
from stevens_assistant.writes.effects import is_graph_id

# Mail 11, read or unread


def read_state_set(
    submit: Submit, messages: Sequence[str], asked_by: Asker, *, read: bool
) -> Result:
    """Marks each of `messages`, given by ID, read or unread."""
    return submit(read_state_call(messages, asked_by, read=read))


def read_state_call(messages: Sequence[str], asked_by: Asker, *, read: bool) -> Call:
    return _mark(messages, ("--read" if read else "--unread",), asked_by)


# Mail 14 and M12, the categories of a message


def categories_set(
    submit: Submit, message: str, categories: Sequence[str], asked_by: Asker
) -> Result:
    """Makes `categories` the whole list of categories `message` holds; an empty one clears it."""
    return submit(categories_call(message, categories, asked_by))


def categories_call(message: str, categories: Sequence[str], asked_by: Asker) -> Call:
    """Raises `NotFoundOrInvalid` for a name mgraphctl would change: it splits each value at its
    commas, strips the parts and drops a blank one."""
    for name in categories:
        if not name or name != name.strip() or "," in name:
            raise NotFoundOrInvalid(f"{name!r} cannot be put on a message as it is")
    options = tuple(part for name in categories for part in ("--category", name))
    return _mark((message,), options or ("--clear-categories",), asked_by)


# Mail 16, the importance of a message or a draft


def importance_set(
    submit: Submit,
    message: str,
    importance: Literal["low", "normal", "high"],
    asked_by: Asker,
) -> Result:
    """Sets the importance of `message`, the ID of a message or a draft."""
    return submit(importance_call(message, importance, asked_by))


def importance_call(
    message: str, importance: Literal["low", "normal", "high"], asked_by: Asker
) -> Call:
    return _mark((message,), ("--importance", importance), asked_by)


# Mail 53, Focused or Other


def focused_move(
    submit: Submit, message: str, to: Literal["focused", "other"], asked_by: Asker
) -> Result:
    """Moves only `message`; no override is made for its sender (R-361)."""
    return submit(focused_call(message, to, asked_by))


def focused_call(
    message: str, to: Literal["focused", "other"], asked_by: Asker
) -> Call:
    return _update(message, {"inferenceClassification": to}, asked_by)


def _mark(messages: Sequence[str], options: tuple[str, ...], asked_by: Asker) -> Call:
    """mgraphctl's `mail mark`, which takes the IDs first and then what to set."""
    if not messages:
        raise NotFoundOrInvalid("no message was named")
    for message in messages:
        _check_id(message)
    return Call(
        Command(Route.MGRAPHCTL, "mail mark", (*messages, *options, "--json")),
        asked_by,
        items=tuple(ItemVersion(message) for message in messages),
    )


# Mail 12, the follow-up flag

type FlagStatus = Literal["flagged", "complete", "cleared"]

_GRAPH_FLAG_STATUS: dict[FlagStatus, str] = {
    "flagged": "flagged",
    "complete": "complete",
    "cleared": "notFlagged",
}


def flag_set(
    submit: Submit,
    message: str,
    status: FlagStatus,
    asked_by: Asker,
    *,
    start: datetime | None = None,
    due: datetime | None = None,
) -> Result:
    """Flags `message`, marks its flag complete or clears it, with the dates given. A due date needs
    a start date, and each date needs a time zone."""
    return submit(flag_call(message, status, asked_by, start=start, due=due))


def flag_call(
    message: str,
    status: FlagStatus,
    asked_by: Asker,
    *,
    start: datetime | None = None,
    due: datetime | None = None,
) -> Call:
    """softeria's tool, because mgraphctl's `mail mark --flag` carries no dates. Raises
    `NotFoundOrInvalid` for a due date with no start date, which Graph does not take."""
    if due is not None and start is None:
        raise NotFoundOrInvalid("a due date is set only together with a start date")
    flag: dict[str, object] = {"flagStatus": _GRAPH_FLAG_STATUS[status]}
    for field, when in (("startDateTime", start), ("dueDateTime", due)):
        if when is not None:
            local = _utc(when).replace(tzinfo=None)
            flag[field] = {"dateTime": local.isoformat(), "timeZone": "UTC"}
    return _update(message, {"flag": flag}, asked_by)


# Mail 13, the reminder time

_PSETID_COMMON = "{00062008-0000-0000-C000-000000000046}"

_REMINDER_SET = f"Boolean {_PSETID_COMMON} Id 0x8503"
_REMINDER_TIME = f"SystemTime {_PSETID_COMMON} Id 0x8502"
_REMINDER_SIGNAL_TIME = f"SystemTime {_PSETID_COMMON} Id 0x8560"


def reminder_set(
    submit: Submit, message: str, time: datetime, asked_by: Asker
) -> Result:
    """Sets the reminder of `message` to `time`, which needs a time zone."""
    return submit(reminder_call(message, time, asked_by))


def reminder_call(message: str, time: datetime, asked_by: Asker) -> Call:
    """Graph has no property for a message's reminder, so this PATCHes PidLidReminderSet,
    PidLidReminderTime and PidLidReminderSignalTime (`action-facts.A9`) through mgraphctl's `api`."""
    _check_id(message)
    when = _utc(time).replace(tzinfo=None).isoformat() + "Z"
    properties = (
        (_REMINDER_SET, "true"),
        (_REMINDER_TIME, when),
        (_REMINDER_SIGNAL_TIME, when),
    )
    body = {
        "singleValueExtendedProperties": [
            {"id": id, "value": v} for id, v in properties
        ]
    }
    arguments = (
        "PATCH",
        f"/me/messages/{message}",
        "--body",
        json.dumps(body),
        "--json",
    )
    return Call(
        Command(Route.MGRAPHCTL, "api", arguments),
        asked_by,
        items=(ItemVersion(message),),
    )


def _utc(when: datetime) -> datetime:
    """A time without a zone would be read as the zone of whichever PC this runs on."""
    if when.utcoffset() is None:
        raise ValueError("the time needs a time zone")
    return when.astimezone(UTC)


def _update(message: str, body: dict[str, object], asked_by: Asker) -> Call:
    """softeria's `update-mail-message`, which sends `body` as it is given."""
    _check_id(message)
    inputs = {"messageId": message, "body": body}
    return Call(
        Command.of_inputs(Route.SOFTERIA, "update-mail-message", inputs),
        asked_by,
        items=(ItemVersion(message),),
    )


def _check_id(message: str) -> None:
    """Refuses what cannot be a message's ID before any call. A leading dash is refused too, because
    mgraphctl would read such an argument as one of its options."""
    if not is_graph_id(message) or message.startswith("-"):
        raise NotFoundOrInvalid("this is not the ID of a message")
