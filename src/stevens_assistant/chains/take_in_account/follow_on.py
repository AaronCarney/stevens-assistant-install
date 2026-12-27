"""Starts the work a new happening sets (Stevens project,
`docs/areas/records/design/take-in.md`, "The follow-on")."""

from __future__ import annotations

import logging
from collections.abc import Callable

from stevens_assistant.chains.take_in_account.types import (
    FollowOn,
    FollowOns,
    ItemKind,
)
from stevens_assistant.records.happenings import Happened, Happening

_LOG = logging.getLogger(__name__)


def start_intake_follow_on(
    happening: Happening,
    number: int | None,
    follow_ons: FollowOns,
    *,
    at_setup: bool,
) -> tuple[FollowOn, ...]:
    """Starts each follow-on the happening calls for and returns those that started, in order.

    `number` is what `record_happening` returned: None for a happening met again, which starts
    nothing (the chain, extension 5a). At setup, a follow-on starts only where its setting says it
    runs on items already on his account (settings R-99). One that raises is logged and left out,
    the others still start, and nothing is retried.

    `withdraw_answered_request` starts for a sent message only. An event he answered should start
    it too, but no read yet tells which change to an event is his answer.
    """
    if number is None:
        return ()
    wanted: list[tuple[FollowOn, Callable[[Happening, int], None]]] = []
    if happening.people:
        wanted.append((FollowOn.TAG_PEOPLE, follow_ons.tag_people))
    if happening.happened is Happened.SENT:
        wanted.append(
            (FollowOn.WITHDRAW_ANSWERED_REQUEST, follow_ons.withdraw_answered_request)
        )
    if happening.kind == ItemKind.EVENT and happening.happened in (
        Happened.CREATED,
        Happened.CHANGED,
    ):
        wanted.append(
            (FollowOn.PUT_CATEGORIES_ON_EVENTS, follow_ons.put_categories_on_events)
        )
    started: list[FollowOn] = []
    for follow_on, start in wanted:
        if at_setup and not _on_existing(follow_ons, follow_on):
            continue
        try:
            start(happening, number)
        except Exception:  # noqa: BLE001 - a failed follow-on must not stop the others.
            _LOG.exception("%s failed for happening %d", follow_on, number)
        else:
            started.append(follow_on)
    return tuple(started)


def _on_existing(follow_ons: FollowOns, follow_on: FollowOn) -> bool:
    """Whether the follow-on runs on items already on his account. A field that cannot be read
    counts as off, its first default (settings R-99), and is logged."""
    try:
        return follow_ons.on_existing(follow_on)
    except Exception:  # noqa: BLE001 - an unreadable setting must not stop the other follow-ons.
        _LOG.exception(
            "the setting of %s for existing items could not be read", follow_on
        )
        return False
