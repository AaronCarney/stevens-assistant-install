"""His mailbox settings and automatic replies (Stevens project,
`docs/areas/assistant/areas/account/design/account.md`, "Pieces"): M1 to M3.

Each action has a function that builds its `Call` and one that reads its answer; the primitive joins
them around `submit`, which is `writes.submit` or a chain that ends in it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, time
from typing import Any, Literal

from stevens_assistant.calls import Asker, Call, Command, ItemVersion, RepliesNow, Route
from stevens_assistant.m365.errors import (
    NotFoundOrInvalid,
    OutcomeUnknown,
    ProgramFailed,
)
from stevens_assistant.other.primitives.shared import Submit, answer_of
from stevens_assistant.writes import Result

_NOT_AN_ANSWER = (ValueError, LookupError, TypeError, AttributeError, RecursionError)
"""What reading an answer that is not the one asked for raises."""


type Status = Literal["disabled", "alwaysEnabled", "scheduled"]
type Audience = Literal["none", "contacts", "all"]
"""Who outside his organisation gets a reply: nobody, his contacts alone, or everybody."""

_STATUSES: dict[str, Status] = {
    "disabled": "disabled",
    "alwaysEnabled": "alwaysEnabled",
    "scheduled": "scheduled",
}
_AUDIENCES: dict[str, Audience] = {
    "none": "none",
    "contactsOnly": "contacts",
    "all": "all",
}
"""Graph's `externalAudience`, by the word `mailbox oof set --external` takes."""


@dataclass(frozen=True)
class AutomaticReplies:
    """His automatic replies as they stand (actions.M2)."""

    status: Status
    external: Audience
    start: datetime | None = None
    """The schedule's start, in UTC. It counts only where `status` is "scheduled"."""
    end: datetime | None = None
    message: str = ""
    """The reply inside his organisation, as Graph holds it, which is HTML."""
    external_message: str = ""


@dataclass(frozen=True)
class NewReplies:
    """Automatic replies to turn on: always, or with `start` and `end` on a schedule."""

    message: str
    """The reply inside his organisation, as plain text."""
    external: Audience
    external_message: str | None = None
    """The reply outside it, as plain text; needed unless `external` is "none"."""
    start: datetime | None = None
    """With its zone; the caller gives it in his mailbox's zone (R-412)."""
    end: datetime | None = None


@dataclass(frozen=True)
class WorkingHours:
    days: tuple[str, ...]
    """Graph's day names, such as "monday"."""
    start: time
    end: time
    time_zone: str
    """As Graph gives it, which may be a Windows name."""


@dataclass(frozen=True)
class MailboxSettings:
    """His mailbox's settings (actions.M1)."""

    time_zone: str
    """As Graph gives it, which may be a Windows name such as "Pacific Standard Time"."""
    working_hours: WorkingHours | None = None
    language: str | None = None
    """The locale, such as "en-US"."""
    date_format: str | None = None
    time_format: str | None = None
    meeting_requests: str | None = None
    """Who receives meeting requests where he has a calendar delegate, as Graph names it."""
    automatic_replies: AutomaticReplies | None = None


# M1, his mailbox settings


def read_mailbox_settings(submit: Submit, asked_by: Asker) -> MailboxSettings:
    return mailbox_settings_in(answer_of(submit, mailbox_settings_call(asked_by)))


def mailbox_settings_call(asked_by: Asker) -> Call:
    return Call(Command(Route.MGRAPHCTL, "mailbox settings", ("--json",)), asked_by)


def mailbox_settings_in(answer: str) -> MailboxSettings:
    """Raises `ProgramFailed` where the answer is not his mailbox's settings."""
    try:
        settings: dict[str, Any] = json.loads(answer)
        hours: dict[str, Any] | None = settings.get("workingHours")
        language: dict[str, Any] = settings.get("language") or {}
        replies: dict[str, Any] | None = settings.get("automaticRepliesSetting")
        return MailboxSettings(
            time_zone=settings["timeZone"],
            working_hours=_working_hours(hours) if hours else None,
            language=language.get("locale") or None,
            date_format=settings.get("dateFormat") or None,
            time_format=settings.get("timeFormat") or None,
            meeting_requests=settings.get("delegateMeetingMessageDeliveryOptions")
            or None,
            automatic_replies=_automatic_replies(replies) if replies else None,
        )
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed("mgraphctl's answer is not his mailbox settings") from error


def _working_hours(hours: dict[str, Any]) -> WorkingHours:
    return WorkingHours(
        days=tuple(hours["daysOfWeek"]),
        start=time.fromisoformat(hours["startTime"]),
        end=time.fromisoformat(hours["endTime"]),
        time_zone=hours["timeZone"]["name"],
    )


# M2, his automatic replies


def read_automatic_replies(submit: Submit, asked_by: Asker) -> AutomaticReplies:
    return automatic_replies_in(answer_of(submit, automatic_replies_call(asked_by)))


def automatic_replies_call(asked_by: Asker) -> Call:
    return Call(Command(Route.MGRAPHCTL, "mailbox oof get", ("--json",)), asked_by)


def automatic_replies_in(answer: str) -> AutomaticReplies:
    """Raises `ProgramFailed` where the answer is not an automatic replies setting."""
    try:
        return _automatic_replies(json.loads(answer))
    except _NOT_AN_ANSWER as error:
        raise ProgramFailed(
            "mgraphctl's answer is not his automatic replies"
        ) from error


def _automatic_replies(setting: dict[str, Any]) -> AutomaticReplies:
    return AutomaticReplies(
        status=_STATUSES[setting["status"]],
        external=_AUDIENCES[setting["externalAudience"]],
        start=_time(setting.get("scheduledStartDateTime")),
        end=_time(setting.get("scheduledEndDateTime")),
        message=setting.get("internalReplyMessage") or "",
        external_message=setting.get("externalReplyMessage") or "",
    )


def _time(time_: dict[str, Any] | None) -> datetime | None:
    """Graph's dateTimeTimeZone, in UTC because no call here asks for another zone."""
    if not time_:
        return None
    if time_["timeZone"] != "UTC":
        raise ValueError(f"a time in {time_['timeZone']!r}, not UTC")
    return datetime.fromisoformat(time_["dateTime"]).replace(tzinfo=UTC)


# M3, turning his automatic replies on or off


def set_automatic_replies(
    submit: Submit,
    replies: NewReplies | None,
    asked_by: Asker,
    *,
    now: RepliesNow | None = None,
) -> Result:
    """Turns his automatic replies on as `replies` gives them, or off where it is None. `now` is
    his replies as they stand and his mailbox's zone, which the approval shows; without it the gate
    builds no prompt, so nothing is set."""
    return submit(set_automatic_replies_call(replies, asked_by, now=now))


_REPLIES_SETTING = ItemVersion("automaticRepliesSetting")
"""M3's item: Graph's name for the setting, so a new M3 prompt replaces one still waiting and the
record names what was set (the `oof set` answer has no `id`)."""


def set_automatic_replies_call(
    replies: NewReplies | None, asked_by: Asker, *, now: RepliesNow | None = None
) -> Call:
    """Raises `NotFoundOrInvalid` for a reply without a text, or a schedule without both its ends
    or one that ends before it starts, and `ValueError` for a time without its zone."""
    arguments = ("--clear",) if replies is None else _setting(replies)
    return Call(
        Command(Route.MGRAPHCTL, "mailbox oof set", (*arguments, "--json")),
        asked_by,
        items=(_REPLIES_SETTING,),
        replies_now=now,
    )


def _setting(replies: NewReplies) -> tuple[str, ...]:
    """The options that turn replies on. `--external` is always given, because mgraphctl takes
    "all" where it is not, and no text is empty, because mgraphctl would send the inside reply in
    place of an empty outside one (`mgraphctl.G47`)."""
    arguments = ("--message", _reply(replies.message), "--external", replies.external)
    outside = replies.external_message
    if outside is not None:
        arguments = (*arguments, "--external-message", _reply(outside))
    elif replies.external != "none":
        raise NotFoundOrInvalid(
            "a reply to people outside his organisation needs its text"
        )
    return (*arguments, *_schedule(replies.start, replies.end))


def _reply(text: str) -> str:
    if not text.strip():
        raise NotFoundOrInvalid("an automatic reply needs its text")
    return text


def _schedule(start: datetime | None, end: datetime | None) -> tuple[str, ...]:
    """Each time with its offset, because mgraphctl reads a bare time in its own zone."""
    if start is None and end is None:
        return ()
    if start is None or end is None:
        raise NotFoundOrInvalid("a schedule has both a start and an end")
    if _aware(end) <= _aware(start):
        raise NotFoundOrInvalid("a schedule ends after it starts")
    return (
        "--start",
        start.isoformat(timespec="seconds"),
        "--end",
        end.isoformat(timespec="seconds"),
    )


def _aware(time_: datetime) -> datetime:
    if time_.tzinfo is None or time_.utcoffset() is None:
        raise ValueError("a time is given with its zone")
    return time_


def set_automatic_replies_in(answer: str) -> AutomaticReplies | None:
    """The replies as mgraphctl's answer to a set gives them; None where it gives no setting, as its
    `{"status": "ok"}` does. Raises `OutcomeUnknown` where the answer cannot be read."""
    try:
        answered: dict[str, Any] = json.loads(answer)
        if answered == {"status": "ok"}:
            return None
        return _automatic_replies(answered["automaticRepliesSetting"])
    except _NOT_AN_ANSWER as error:
        raise OutcomeUnknown(
            "the answer did not say how his automatic replies now stand"
        ) from error
