"""The `time_zone` field of the calendar kinds of request, which `Requests` fills from his mailbox
settings and a caller does not give (Stevens project,
`docs/areas/assistant/areas/calendar/design/calendar.md`, "Data").

Each kind writes the field as `field(default="", kw_only=True, metadata=FILLED_BY_REQUESTS)`, in
place, not through a helper: a type checker sees a field as keyword-only only where `field` itself is
called, so a helper would let a positional zone type-check that fails at run time."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import Field
from types import MappingProxyType
from typing import Any

_FILLED_BY = "filled_by"
_REQUESTS = "requests"

FILLED_BY_REQUESTS: Mapping[str, str] = MappingProxyType({_FILLED_BY: _REQUESTS})
"""The metadata of a field that `Requests` fills."""


def filled_by_requests(each: Field[Any]) -> bool:
    """Whether `Requests` fills this dataclass field, so that no caller is asked for it."""
    return each.metadata.get(_FILLED_BY) == _REQUESTS
