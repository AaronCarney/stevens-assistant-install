"""What a dry run gives back, and mgraphctl's own dry run (Stevens project, `docs/design/writes.md`,
"Data" and "Order of steps", step 4)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, replace

from stevens_assistant.calls import Call, Command, Effect
from stevens_assistant.gate.prompts import Prompt
from stevens_assistant.writes.effects import without_his_zone

SHOWS_ITS_REQUESTS = frozenset(
    {
        "api",
        "mail drafts create",
        "mail mark",
        "calendar create",
        "calendar update",
        "calendar respond",
        "calendar delete",
        "mailbox oof set",
    }
)
"""The mgraphctl commands with an effect that take `--dry-run`."""


@dataclass(frozen=True)
class HttpRequest:
    """A request mgraphctl would send to Graph."""

    method: str
    url: str
    headers: Mapping[str, str]
    body: object


@dataclass(frozen=True)
class DryRun:
    """What a call would do."""

    call: Call
    effect: Effect
    row: str | None
    gated: bool
    prompt: Prompt | None
    """The prompt it would bring, not opened; None where he would not be asked."""
    already_done: bool
    requests: tuple[HttpRequest, ...] | None
    """None where the route cannot show them."""
    also: tuple[Effect, ...] = ()
    """The effects it has beside `effect`, such as a rule change that both lets a rule that deletes
    for good and a rule that forwards outside reach more mail (`writes.effects.also_effects`)."""
    barred: str | None = None
    """The limit by which the send check would bar the call, such as "R-204", where `deciding`
    bars it, so that the call would not be made and would be recorded as not done
    (unasked-work R-206); None where it is not barred (lane-h's re-review of E6.4's security fixes,
    finding 3)."""


def showing_requests(command: Command) -> Command:
    """mgraphctl's command, made to print its requests and send none. The options come first,
    because after a `--` among the call's own arguments they would be taken for values; only a
    leading `--tz` pair stays before them, because `writes` moves it before the subcommand."""
    stripped = without_his_zone(command)
    lead = (
        command.arguments[:2]
        if stripped is not None and stripped is not command
        else ()
    )
    rest = command.arguments[len(lead) :]
    return replace(command, arguments=(*lead, "--dry-run", "--json", *rest))


def read_requests(shown: str) -> tuple[HttpRequest, ...]:
    return tuple(
        HttpRequest(
            request["method"], request["url"], request["headers"], request["body"]
        )
        for request in json.loads(shown)["requests"]
    )
