"""The kinds of request of the account slice (`other`), which has no requests module, and what
carries out each (Stevens project, `docs/design/requests.md`, "Pieces";
`docs/areas/assistant/areas/account/design/account.md`): M2, M3, O1, O2 and O4.

M1 has no kind: the account design gives it to `mailbox_zone` and to chains, not to him. X1 is
deferred to 0.6, and T1 and T5 to 0.2.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from stevens_assistant.calendar.requests.zone import FILLED_BY_REQUESTS
from stevens_assistant.calls import Asker, Call, RepliesNow
from stevens_assistant.chains.carry_out_request import OneCall, ReadWhole, Submit
from stevens_assistant.other.operations import automatic_replies_now, find_person
from stevens_assistant.other.operations.people import Found
from stevens_assistant.other.primitives.mailbox import (
    Audience,
    AutomaticReplies,
    NewReplies,
    mailbox_settings_call,
    set_automatic_replies_call,
    set_automatic_replies_in,
)
from stevens_assistant.other.primitives.people import (
    list_people_call,
    list_users_call,
    listed_people_in,
    listed_users_in,
    own_profile_call,
    own_profile_in,
    search_people_call,
    search_users_call,
    searched_people_in,
    searched_users_in,
)

NOT_A_REQUEST: frozenset[Callable[..., Call]] = frozenset(
    {
        mailbox_settings_call,  # M1: read for other work, through `mailbox_zone` and chains.
    }
)
"""The `*_call` functions of the account's primitives that no kind of request carries out."""


@dataclass(frozen=True)
class ReadAutomaticReplies:
    """His automatic replies as they are (M2): off, on or on a schedule, the schedule in his
    mailbox's time zone, the reply inside his organisation, the reply outside it, and who outside
    gets one."""

    time_zone: str = field(default="", kw_only=True, metadata=FILLED_BY_REQUESTS)
    """His mailbox's IANA zone, filled in by `Requests`."""


@dataclass(frozen=True)
class SetAutomaticReplies:
    """Turns his automatic replies on, or on a schedule when both a start and an end are given (M3).
    It replaces both replies and who outside gets one. It is held until he approves it at a prompt
    code shows him."""

    message: str
    """The reply to people inside his organisation, as plain text."""
    external: Audience
    """Who outside his organisation gets a reply: nobody, his contacts alone, or everybody."""
    external_message: str | None = None
    """The reply to people outside his organisation, as plain text; needed unless nobody outside
    gets one."""
    start: datetime | None = None
    """When the schedule starts; give it with the end, or give neither to leave the replies on."""
    end: datetime | None = None
    """When the schedule ends, after its start."""
    time_zone: str = field(default="", kw_only=True, metadata=FILLED_BY_REQUESTS)
    """His mailbox's IANA zone, filled in by `Requests`; a time without an offset is read in it."""


@dataclass(frozen=True)
class TurnOffAutomaticReplies:
    """Turns his automatic replies off (M3). It is held until he approves it at a prompt code shows
    him."""

    time_zone: str = field(default="", kw_only=True, metadata=FILLED_BY_REQUESTS)
    """His mailbox's IANA zone, filled in by `Requests`."""


@dataclass(frozen=True)
class ListUsers:
    """Every user in his organisation's Microsoft 365 directory, with their name and, where they
    have one, email address (O1)."""


@dataclass(frozen=True)
class FindUsers:
    """The users in his organisation's directory found by the start of any word of their name, or
    the start of their address (O1)."""

    term: str
    """The start of a word of the name, or of the address."""


@dataclass(frozen=True)
class ReadProfile:
    """His own name and every email address of his mailbox, the main one first (O2)."""


@dataclass(frozen=True)
class ListRelevantPeople:
    """The people Microsoft ranks as most relevant to him, the most relevant first (O4)."""


@dataclass(frozen=True)
class FindRelevantPeople:
    """Those among the people relevant to him whose name starts as given (O4)."""

    term: str
    """The start of the name."""


@dataclass(frozen=True)
class FindPerson:
    """The email address of a person he names, looked for both in his organisation's directory and
    among the people relevant to him. Each address found is given once; a user with no email
    address is left out."""

    term: str
    """The person's name, or the start of it."""


type AccountRequest = (
    ReadAutomaticReplies
    | SetAutomaticReplies
    | TurnOffAutomaticReplies
    | ListUsers
    | FindUsers
    | ReadProfile
    | ListRelevantPeople
    | FindRelevantPeople
    | FindPerson
)


def _replies(submit: Submit, request: ReadAutomaticReplies, asked_by: Asker) -> AutomaticReplies:
    replies = automatic_replies_now(submit, asked_by)
    zone = ZoneInfo(request.time_zone)
    return replace(
        replies,
        start=None if replies.start is None else replies.start.astimezone(zone),
        end=None if replies.end is None else replies.end.astimezone(zone),
    )


def _replies_now(submit: Submit, zone: str, asked_by: Asker) -> RepliesNow:
    """What M3's approval shows of his replies as they are (many-items spec R-210)."""
    now = automatic_replies_now(submit, asked_by)
    return RepliesNow(
        zone=zone,
        status=now.status,
        external=now.external,
        start=None if now.start is None else now.start.isoformat(),
        end=None if now.end is None else now.end.isoformat(),
        message=now.message,
        external_message=now.external_message,
    )


def _in_zone(time_: datetime | None, zone: ZoneInfo) -> datetime | None:
    """A time without an offset is in his mailbox's zone; one with an offset, which names another
    zone, stands as given (account spec R-412)."""
    if time_ is None or time_.utcoffset() is not None:
        return time_
    return time_.replace(tzinfo=zone)


def _set(submit: Submit, request: SetAutomaticReplies, asked_by: Asker) -> Call:
    zone = ZoneInfo(request.time_zone)
    replies = NewReplies(
        request.message,
        request.external,
        request.external_message,
        start=_in_zone(request.start, zone),
        end=_in_zone(request.end, zone),
    )
    now = _replies_now(submit, request.time_zone, asked_by)
    return set_automatic_replies_call(replies, asked_by, now=now)


def _turn_off(submit: Submit, request: TurnOffAutomaticReplies, asked_by: Asker) -> Call:
    now = _replies_now(submit, request.time_zone, asked_by)
    return set_automatic_replies_call(None, asked_by, now=now)


def _set_done(_: object, answer: str) -> None:
    """No result. An answer that does not say how his replies stand raises `OutcomeUnknown`, which
    reaches him only for a set no prompt held, one a setting approved ahead of time. A set held for
    his approval, the usual case, is read by `Requests` without raising (`_read_held`), so an
    unreadable answer to it is logged and told as done with no result."""
    set_automatic_replies_in(answer)


def _alone[Result](
    build: Callable[[Asker], Call], read: Callable[[str], Result]
) -> OneCall[Any, Any]:
    """An entry whose call takes nothing from the request."""
    return OneCall(lambda _, __, asked_by: build(asked_by), lambda _, answer: read(answer))


def _by_term[Result](
    build: Callable[[str, Asker], Call], read: Callable[[str], Result]
) -> OneCall[Any, Any]:
    """An entry whose call takes the request's `term`."""
    return OneCall(
        lambda _, request, asked_by: build(request.term, asked_by),
        lambda _, answer: read(answer),
    )


def _find_person(submit: Submit, request: FindPerson, asked_by: Asker) -> tuple[Found, ...]:
    return find_person(submit, request.term, asked_by)


CARRIED_OUT_BY: Mapping[type, OneCall[Any, Any] | ReadWhole[Any]] = {
    ReadAutomaticReplies: ReadWhole(_replies),
    SetAutomaticReplies: OneCall(_set, _set_done),
    TurnOffAutomaticReplies: OneCall(_turn_off, _set_done),
    ListUsers: _alone(list_users_call, listed_users_in),
    FindUsers: _by_term(search_users_call, searched_users_in),
    ReadProfile: _alone(own_profile_call, own_profile_in),
    ListRelevantPeople: _alone(list_people_call, listed_people_in),
    FindRelevantPeople: _by_term(search_people_call, searched_people_in),
    FindPerson: ReadWhole(_find_person),
}
