"""The answer to `store_setting_change`'s end, for the edge's `POST /settings/change` and
`POST /settings/named` (Stevens project, `docs/areas/dashboard/design/dashboard-settings.md`, "Data"
and "Order of steps" 4).

The edge may not import `stevens_assistant.chains`, so it knows the chain's ends by their shape:
`Stored` is a dataclass whose fields are exactly `value`, of the kind the route changed, and `work`,
an `int` that is not a bool; `Refused` is a dataclass whose one field is `reason`, text; `Waiting` is
the gate's own. Anything else is none of the three and is never answered `stored`.
"""

from __future__ import annotations

from dataclasses import fields, is_dataclass

from stevens_assistant.gate import Waiting


def answer_to_end(ended: object, changed: type) -> dict[str, object] | None:
    """The answer to the chain's end, where `changed` is the type of value the route changed; `None`
    for an end that is none of the three."""
    if isinstance(ended, Waiting):
        return {"waiting": True}
    if not is_dataclass(ended) or isinstance(ended, type):
        return None
    shape: dict[str, object] = {each.name: getattr(ended, each.name) for each in fields(ended)}
    if shape.keys() == {"reason"} and isinstance(shape["reason"], str):
        return {"refused": shape["reason"]}
    if shape.keys() == {"value", "work"} and isinstance(shape["value"], changed):
        if type(shape["work"]) is int:
            return {"stored": True}
    return None
