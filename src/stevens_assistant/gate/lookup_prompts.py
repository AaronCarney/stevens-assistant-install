"""The prompts of a category delete and of a Focused Inbox override change, each shown from the
answer to the call's one read before it, because the call itself names only an ID and project spec
R-87 has the prompt show the action as it will be carried out (Stevens project,
`docs/areas/approvals/design/approval-prompts.md`, "A category deleted, and a Focused Inbox override
changed"). `prompts.build_prompt` and `prompts.covered_read` hand these two kinds here.

What each prompt takes from the read is found once, by `_category` and `_override`, so that the
prompt and what the approval covers (gate design, "Data") never differ.
"""

from __future__ import annotations

import json
import re
import string
from dataclasses import dataclass
from typing import Any, Literal

from stevens_assistant.calls import Call, Command, Route
from stevens_assistant.calls.rules import is_one_address

# The rules `prompts` applies to plain values and to Graph's nested values, used here and not
# copied, so that a name or an address is shown the same way in every prompt.
from stevens_assistant.gate.prompts import (  # pyright: ignore[reportPrivateUsage]
    GRAPH_ID,
    Field,
    Prompt,
    PromptKind,
    PromptNotBuilt,
    _dict,  # pyright: ignore[reportPrivateUsage]
    _inner,  # pyright: ignore[reportPrivateUsage]
    _list,  # pyright: ignore[reportPrivateUsage]
    _plain,  # pyright: ignore[reportPrivateUsage]
    without_his_zone,
)

_DELETES_A_CATEGORY = re.compile(rf"/me/outlook/masterCategories/({GRAPH_ID})")
"""Mail 15's delete path, as `lists.category_list_call` builds it; its group is the category's ID."""

_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)
"""Graph reads an ID in either case of an ASCII letter. `str.lower` would also turn the Kelvin sign
into `k`, and so match an ID that is another."""

_COLOURS = {
    "none": "No colour",
    **{
        f"preset{number}": words
        for number, words in enumerate(
            (
                "Red",
                "Orange",
                "Brown",
                "Yellow",
                "Green",
                "Teal",
                "Olive",
                "Blue",
                "Purple",
                "Cranberry",
                "Steel",
                "Dark steel",
                "Gray",
                "Dark gray",
                "Black",
                "Dark red",
                "Dark orange",
                "Dark brown",
                "Dark yellow",
                "Dark green",
                "Dark teal",
                "Dark olive",
                "Dark blue",
                "Dark purple",
                "Dark cranberry",
            )
        )
    },
}
"""The words for each value of a category's colour, as Microsoft's page maps them for Outlook's
desktop client (`action-facts.A63`)."""

_LISTS_CATEGORIES = Command(Route.MGRAPHCTL, "mail categories", ("--json",))
"""The one read a category delete is shown from: his whole list, as the primitive builds it."""

_OVERRIDE_TOOLS = {
    "create-focused-inbox-override",
    "update-focused-inbox-override",
    "delete-focused-inbox-override",
}
_LISTS_OVERRIDES = Command.of_inputs(
    Route.SOFTERIA, "list-focused-inbox-overrides", {"fetchAllPages": True}
)
"""The one read an override change is shown from: all his overrides, every page."""

_OVERRIDE_ID = "inferenceClassificationOverrideId"
_SHOWN_AS = {"focused": "Focused", "other": "Other", None: "None"}

type _Classification = Literal["focused", "other"] | None


def kind_of(call: Call) -> PromptKind | None:
    """The kind the call's command gives, whatever its effect; None for any other command. A
    category delete is any mgraphctl `api` call holding a `delete` argument and an argument naming
    `masterCategories`, each in any ASCII case and anywhere, so that one in a shape mgraphctl still
    carries out is not shown as some other action; `_category` then shows only the one shape
    (review CN item 1). An override change is chosen by softeria's tool."""
    if _names_a_category_delete(call.command):
        return PromptKind.CATEGORY_DELETE
    command = call.command
    if command.route is Route.SOFTERIA and command.name in _OVERRIDE_TOOLS:
        return PromptKind.FOCUSED_OVERRIDE
    return None


def lookup_prompt(call: Call) -> Prompt | None:
    """The prompt of a category delete or an override change; None for any other call. Raises
    `PromptNotBuilt` where the read is missing, unreadable, not whole, or holds no category or
    override with the ID the command names."""
    match kind_of(call):
        case PromptKind.CATEGORY_DELETE:
            return _category_prompt(call)
        case PromptKind.FOCUSED_OVERRIDE:
            return _override_prompt(call)
        case _:
            return None


def lookup_covered(call: Call) -> object:
    """What an approval of either kind covers of the read: only what the prompt takes from it, in
    canonical form, so that a re-read that changes another category or override does not ask him
    again, and one that changes what he was shown does (gate design, "Data"). Raises
    `PromptNotBuilt` where the prompt could not be built, for the caller to cover the read whole."""
    match kind_of(call):
        case PromptKind.CATEGORY_DELETE:
            taken = _category(call)
            return {"name": taken.name, "colour": taken.colour}
        case PromptKind.FOCUSED_OVERRIDE:
            change = _override(call)
            return {"sender": change.sender, "now": change.now}
        case _:
            raise PromptNotBuilt("the call is neither a category delete nor an override change")


# A category deleted (Mail 15; action-facts.A55)


@dataclass(frozen=True)
class _Category:
    name: str
    colour: str


def _names_a_category_delete(command: Command) -> bool:
    """Whether `command` is mgraphctl's `api` with an argument `delete` and an argument holding
    `mastercategories`, in any ASCII case."""
    if (command.route, command.name) != (Route.MGRAPHCTL, "api"):
        return False
    lowered = [argument.translate(_ASCII_LOWER) for argument in command.arguments]
    return "delete" in lowered and any("mastercategories" in argument for argument in lowered)


def _deleted_category(command: Command) -> str | None:
    """The category's ID where `command` is mgraphctl's `api DELETE` of one category, whatever
    follows the path, his zone taken off as `prompts` does for every mgraphctl command; None for any
    other."""
    stripped = without_his_zone(command)
    if stripped is None or (stripped.route, stripped.name) != (Route.MGRAPHCTL, "api"):
        return None
    match stripped.arguments:
        case ("DELETE", str(path), *_):
            found = _DELETES_A_CATEGORY.fullmatch(path)
            return None if found is None else found[1]
        case _:
            return None


def _category_prompt(call: Call) -> Prompt:
    taken = _category(call)
    return Prompt(
        PromptKind.CATEGORY_DELETE,
        (
            Field("Action", ("Delete a category from your category list",)),
            Field("Category", (_plain(taken.name),)),
            # A value the table does not hold is shown as read.
            Field("Colour", (_COLOURS.get(taken.colour) or _plain(taken.colour),)),
            Field(
                "Messages and events",
                ("Each message and event that holds this category keeps its name.",),
            ),
        ),
        description=call.description,
    )


def _category(call: Call) -> _Category:
    """The category the path names, from mgraphctl's whole list read before the call. Only the
    delete `lists.category_list_call` builds is shown, because another argument could change what
    the call does."""
    identity = _deleted_category(call.command)
    stripped = without_his_zone(call.command)
    # The method and the path, which `_deleted_category` has read, and `--json` alone after them.
    if identity is None or stripped is None or stripped.arguments[2:] != ("--json",):
        raise PromptNotBuilt("the category delete holds an argument the gate does not read")
    listing = _read(call, _LISTS_CATEGORIES)
    # mgraphctl marks a list it stopped short with `truncated`, where softeria leaves Graph's link.
    if listing.get("truncated") is not False or "@odata.nextLink" in listing:
        raise PromptNotBuilt("his category list, as read, is not whole")
    entries = _entries(listing.get("items"))
    categories: dict[str, _Category] = {}
    for entry in entries:
        match entry:
            case {"id": str(held), "displayName": str(name), "color": str(colour)}:
                held = held.translate(_ASCII_LOWER)
                if held in categories:
                    raise PromptNotBuilt("his category list, as read, holds one ID twice")
                categories[held] = _Category(name, colour)
            case _:
                raise PromptNotBuilt("his category list, as read, holds what is no category")
    wanted = identity.translate(_ASCII_LOWER)
    if wanted not in categories:
        raise PromptNotBuilt("his category list, as read, does not hold the category deleted")
    return categories[wanted]


# A Focused Inbox override changed (Mail 52)


@dataclass(frozen=True)
class _Change:
    action: str
    sender: str
    """The sender's address as Graph holds it, as the read spells it, wherever the read holds the
    override: for an update or a delete, the override whose ID the command names; for a create, the
    override whose sender equals the command's in ASCII letter case. Only for a create whose sender
    the read does not hold is it the command's, which is then one exact address
    (`calls.rules.is_one_address`)."""
    now: _Classification
    after: _Classification


def _override_prompt(call: Call) -> Prompt:
    change = _override(call)
    return Prompt(
        PromptKind.FOCUSED_OVERRIDE,
        (
            Field("Action", (change.action,)),
            Field("Sender", (_plain(change.sender),)),
            Field("Now", (_SHOWN_AS[change.now],)),
            Field("After", (_SHOWN_AS[change.after],)),
        ),
        description=call.description,
    )


def _override(call: Call) -> _Change:
    """The override as it is, from the read, and as it will be, from the command. Only the inputs
    `lists.focused_override_change_call` sends are read; any other raises `PromptNotBuilt`, because
    such an input could change what the prompt shows."""
    overrides = _overrides(_read(call, _LISTS_OVERRIDES))
    try:
        inputs = call.command.inputs()
    except (ValueError, AttributeError, RecursionError) as error:
        raise PromptNotBuilt("the override change's inputs cannot be read") from error
    name, body = call.command.name, _dict(inputs.get("body"))
    after = None if body is None else _classification(body.get("classifyAs"))
    identity = inputs.get(_OVERRIDE_ID)
    if name == "create-focused-inbox-override":
        sender_held = _dict((body or {}).get("senderEmailAddress")) or {}
        sender = _inner(body, "senderEmailAddress", "address")
        if (
            set(inputs) != {"body"}
            or body is None
            or set(body) != {"classifyAs", "senderEmailAddress"}
            or set(sender_held) != {"address"}
            or sender is None
            or after is None
        ):
            raise PromptNotBuilt("the override change holds an input the gate does not read")
        if not is_one_address(sender):
            raise PromptNotBuilt("the override's sender is not one address")
        # Graph matches a sender in ASCII letter case only. Where `casefold`, which makes `ß`
        # equal `ss` and the Kelvin sign equal `k`, would judge two senders otherwise, which one is
        # meant is not clear, so the prompt is not built (review CF, 2).
        held: list[tuple[str, _Classification]] = []
        for entry in overrides.values():
            same = _ascii_folded(entry[0]) == _ascii_folded(sender)
            if same != (entry[0].casefold() == sender.casefold()):
                raise PromptNotBuilt("his overrides, as read, hold a sender like this one")
            if same:
                held.append(entry)
        if len(held) > 1:
            raise PromptNotBuilt("his overrides, as read, hold the sender twice")
        # Graph's create, for a sender that already has an override, changes that override.
        if held:
            return _unless_kept(_Change("Change a Focused Inbox override", *held[0], after))
        return _Change("Add a Focused Inbox override", sender, None, after)
    if name == "update-focused-inbox-override":
        if (
            set(inputs) != {_OVERRIDE_ID, "body"}
            or not isinstance(identity, str)
            or body is None
            or set(body) != {"classifyAs"}
            or after is None
        ):
            raise PromptNotBuilt("the override change holds an input the gate does not read")
        sender, now = _held(overrides, identity)
        return _unless_kept(_Change("Change a Focused Inbox override", sender, now, after))
    if set(inputs) != {_OVERRIDE_ID} or not isinstance(identity, str):
        raise PromptNotBuilt("the override change holds an input the gate does not read")
    sender, now = _held(overrides, identity)
    return _Change("Remove a Focused Inbox override", sender, now, None)


def _classification(value: object) -> _Classification:
    """Graph's `classifyAs`, Focused or Other; None for any other value."""
    match value:
        case "focused":
            return "focused"
        case "other":
            return "other"
        case _:
            return None


def _overrides(listing: dict[str, Any]) -> dict[bytes, tuple[str, _Classification]]:
    """Each override as read, by its ID in ASCII lower case (`_ascii_folded`): its sender's address
    and Focused or Other."""
    # softeria leaves the link in where it stopped before the last page.
    if "@odata.nextLink" in listing:
        raise PromptNotBuilt("his overrides, as read, are not whole")
    overrides: dict[bytes, tuple[str, _Classification]] = {}
    for entry in _entries(listing.get("value")):
        identity, address = entry.get("id"), _inner(entry, "senderEmailAddress", "address")
        classify_as = _classification(entry.get("classifyAs"))
        if not isinstance(identity, str) or address is None or classify_as is None:
            raise PromptNotBuilt("his overrides, as read, hold what is no override")
        # Graph reads an ID in either ASCII letter case, so two that differ only so are one.
        if _ascii_folded(identity) in overrides:
            raise PromptNotBuilt("his overrides, as read, hold one ID twice")
        overrides[_ascii_folded(identity)] = (address, classify_as)
    return overrides


def _held(
    overrides: dict[bytes, tuple[str, _Classification]], identity: str
) -> tuple[str, _Classification]:
    """The override whose ID is `identity` in ASCII letter case, as Graph finds it; `_overrides`
    has made each such ID unique. Raises where another override holds its sender, in ASCII letter
    case, since which of the two Graph applies cannot be told (review CN item 2)."""
    if _ascii_folded(identity) not in overrides:
        raise PromptNotBuilt("his overrides, as read, do not hold the override changed")
    held = overrides[_ascii_folded(identity)]
    same = [entry for entry in overrides.values() if _ascii_folded(entry[0]) == _ascii_folded(held[0])]
    if len(same) > 1:
        raise PromptNotBuilt("his overrides, as read, hold the sender twice")
    return held


def _ascii_folded(value: str) -> bytes:
    """`value` with only its ASCII letters lowered, as Graph compares an ID or an address: the
    bytes' `lower` leaves every other character as it is, and `surrogatepass` keeps a lone surrogate
    JSON may carry."""
    return value.encode("utf-8", "surrogatepass").lower()


def _unless_kept(change: _Change) -> _Change:
    """A change that would leave the override as it is is no change he can be asked about."""
    if change.now == change.after:
        raise PromptNotBuilt("the override change leaves the override as it is")
    return change


# The read


def _read(call: Call, wanted: Command) -> dict[str, Any]:
    """The answer to the call's one read before it, where that read is `wanted` exactly, as its
    primitive builds it: a filter or a page size would narrow the list."""
    before, read = call.sole_before(), call.sole_read()
    if before != wanted or read is None:
        raise PromptNotBuilt(f"{call.command.name} is shown with what it acts on, read first")
    try:
        listing = _dict(json.loads(read))
    except (ValueError, RecursionError) as error:
        raise PromptNotBuilt("the read before the call is not the list it names") from error
    if listing is None:
        raise PromptNotBuilt("the read before the call is not the list it names")
    return listing


def _entries(listed: object) -> list[dict[str, Any]]:
    """Each entry of a list read, where every one is an object."""
    held = _list(listed)
    entries = [_dict(each) for each in held or []]
    if held is None or None in entries:
        raise PromptNotBuilt("the read before the call is not the list it names")
    return [entry for entry in entries if entry is not None]
