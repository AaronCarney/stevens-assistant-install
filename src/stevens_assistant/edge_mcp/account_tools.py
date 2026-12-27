"""The account's tools, one for each of its kinds of request (Stevens project,
`docs/design/claude-code-edge.md`, "The product's tools").

As `calendar_tools`: a tool's name comes from the kind's name, its description from the kind's
docstring, and its fields from the kind's fields, so the request is built from the validated fields.
The record keeps a tool's name, so a kind that is renamed must keep its tool's old name.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, fields
from typing import Any, cast

from pydantic import BaseModel

from stevens_assistant.edge_mcp.calendar_tools import (
    REFUSES_THE_LINE,
    _Models,  # pyright: ignore[reportPrivateUsage]
)
from stevens_assistant.requests import account as kinds
from stevens_assistant.requests.account import CARRIED_OUT_BY, AccountRequest


@dataclass(frozen=True)
class AccountTool[F: BaseModel]:
    name: str
    description: str
    fields: type[F]
    request: Callable[[F], AccountRequest]
    """Builds the request from the validated fields."""


def account_tools[F: BaseModel](base: type[F]) -> tuple[AccountTool[F], ...]:
    """A tool for each kind of request of the account. Each model of fields is made from `base`,
    whose configuration says what is refused. They are made once for each `base`."""
    return cast("tuple[AccountTool[F], ...]", _made_from(base))


_CHANGES: dict[type, str] = {
    kinds.SetAutomaticReplies: "automatic-replies",
    kinds.TurnOffAutomaticReplies: "automatic-replies",
}
"""For each kind that changes an item of his, the item: his automatic replies are one item of his
mailbox's settings, however many of their fields a call sets."""

_READS: frozenset[type] = frozenset(
    {
        kinds.ReadAutomaticReplies,
        kinds.ListUsers,
        kinds.FindUsers,
        kinds.ReadProfile,
        kinds.ListRelevantPeople,
        kinds.FindRelevantPeople,
        kinds.FindPerson,
    }
)
"""The kinds that change nothing, named one by one, so that a new kind is never taken as a read for
want of a line in `_CHANGES` (meta's review of the FD fixes, item 7)."""



def _check_sorted(carried: Iterable[type], reads: frozenset[type], changes: Mapping[type, str]) -> None:
    """Raises unless each kind of `carried` is in exactly one of `reads` and `changes`."""
    unsorted = sorted(kind.__name__ for kind in carried if (kind in reads) == (kind in changes))
    if unsorted:
        raise RuntimeError(f"kinds not sorted once into reads and changes: {unsorted}")


# At load, so that a new kind is noticed at the start, and never offered uncounted.
_check_sorted(CARRIED_OUT_BY, _READS, _CHANGES)


def items_changed(request: AccountRequest) -> frozenset[str]:
    """The items `request` changes, which `Tools` counts against many-items R-93's number with
    every other slice's, named as `calendar_tools.items_changed` names them; none for a read."""
    kind = type(request)
    return frozenset() if kind in _READS else frozenset({f"{_CHANGES[kind]}:"})


@functools.cache
def _made_from(base: type[BaseModel]) -> tuple[AccountTool[BaseModel], ...]:
    models = _Models(base, offset_optional=True, not_empty=_TERMS)
    return tuple(
        AccountTool(
            "account_" + re.sub(r"(?<!^)(?=[A-Z])", "_", kind.__name__).lower(),
            " ".join((kind.__doc__ or "").split()) + ("" if kind in _READS else REFUSES_THE_LINE),
            models.of(kind),
            lambda given: cast(AccountRequest, models.value(given)),
        )
        for kind in CARRIED_OUT_BY
    )


_TERMS = frozenset(
    f"{kind.__name__}.term"
    for kind in CARRIED_OUT_BY
    if any(each.name == "term" for each in fields(cast(Any, kind)))
)
"""A term to search for is never empty."""
