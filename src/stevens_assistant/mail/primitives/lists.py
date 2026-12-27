"""The sorting primitives for his category list, his Focused Inbox overrides and his inbox rules
(Stevens project, `docs/areas/assistant/areas/mail/areas/sorting/design/mail-sorting.md`; Mail 15,
51, 52 and 56): one function per action.

Each has a function that builds its `Call` and, where its answer is read, one that reads it. The
primitive joins them around `submit`, and `writes` and the gate decide what waits for his approval.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, Literal, cast, overload

from stevens_assistant.calls import Asker, Call, Command, ItemVersion, Route
from stevens_assistant.calls.rules import LIST_READ, is_one_address, reads_before
from stevens_assistant.m365.errors import NoPermission, NotFoundOrInvalid, ProgramFailed
from stevens_assistant.mail.primitives import Submit
from stevens_assistant.writes import AlreadyDone, Done, Result
from stevens_assistant.writes.effects import is_graph_id

# Mail 15, M10, M11, his category list


@dataclass(frozen=True)
class Category:
    id: str
    name: str
    colour: str
    """Graph's name for it: `none`, or `preset0` to `preset24`."""


@dataclass(frozen=True)
class ListCategories:
    pass


@dataclass(frozen=True)
class AddCategory:
    name: str
    colour: str


@dataclass(frozen=True)
class RecolourCategory:
    category: str
    """The category's ID."""
    colour: str


@dataclass(frozen=True)
class DeleteCategory:
    category: str
    """The category's ID."""


@dataclass(frozen=True)
class RenameCategory:
    """A rename he asks for, which is always refused (R-357)."""

    category: str
    name: str


type CategoryOperation = (
    ListCategories | AddCategory | RecolourCategory | DeleteCategory | RenameCategory
)

_CATEGORIES = "/me/outlook/masterCategories"


@overload
def category_list(
    submit: Submit, operation: ListCategories, asked_by: Asker
) -> tuple[Category, ...]: ...


@overload
def category_list(
    submit: Submit,
    operation: AddCategory | RecolourCategory | DeleteCategory | RenameCategory,
    asked_by: Asker,
) -> Result: ...


def category_list(
    submit: Submit, operation: CategoryOperation, asked_by: Asker
) -> tuple[Category, ...] | Result:
    """His categories where `operation` lists them, and otherwise what `submit` returns for the
    change, which may be a wait for his approval."""
    call = category_list_call(operation, asked_by)
    if isinstance(operation, ListCategories):
        return categories_in(_read(submit, call))
    return submit(call)


def category_list_call(operation: CategoryOperation, asked_by: Asker) -> Call:
    """mgraphctl lists with its own command; it has none that changes the list, so a change is an
    `api` call. Raises `NoPermission` for a rename, because Graph cannot change a category's
    name."""
    match operation:
        case ListCategories():
            return Call(Command(Route.MGRAPHCTL, "mail categories", ("--json",)), asked_by)
        case AddCategory(name, colour):
            body = {"displayName": name, "color": colour}
            return _api("POST", _CATEGORIES, asked_by, body=body)
        case RecolourCategory(category, colour):
            path = f"{_CATEGORIES}/{_id(category, 'a category')}"
            return _api("PATCH", path, asked_by, body={"color": colour}, item=category)
        case DeleteCategory(category):
            path = f"{_CATEGORIES}/{_id(category, 'a category')}"
            # The call names only the category's ID, so it carries his list, read first, from which
            # the gate names the category by its name and colour (`approval-prompts.md`, "A category
            # deleted, and a Focused Inbox override changed"; project spec R-87).
            listing = category_list_call(ListCategories(), asked_by).command
            return replace(_api("DELETE", path, asked_by, item=category), before=(listing,))
        case RenameCategory():
            raise NoPermission("a category's name cannot be changed")


def _api(
    method: str,
    path: str,
    asked_by: Asker,
    *,
    body: dict[str, str] | None = None,
    item: str | None = None,
) -> Call:
    options: tuple[str, ...] = ()
    if body is not None:
        options = ("--body", json.dumps(body, ensure_ascii=False, sort_keys=True))
    return Call(
        Command(Route.MGRAPHCTL, "api", (method, path, *options, "--json")),
        asked_by,
        items=() if item is None else (ItemVersion(item),),
    )


def categories_in(answer: str) -> tuple[Category, ...]:
    """Raises `ProgramFailed` where the answer is no list, or not the whole of one."""
    try:
        listing: Any = json.loads(answer)
        if listing["truncated"]:
            raise ProgramFailed("mgraphctl's list of the categories is not whole")
        return tuple(
            Category(item["id"], item["displayName"], item["color"]) for item in listing["items"]
        )
    except (ValueError, LookupError, TypeError, RecursionError) as error:
        raise ProgramFailed("mgraphctl's answer is not a list of categories") from error


# Mail 51 and 52, M15, his Focused Inbox overrides

type Classification = Literal["focused", "other"]


@dataclass(frozen=True)
class FocusedOverride:
    id: str
    sender: str
    classify_as: Classification


def focused_overrides_list(submit: Submit, asked_by: Asker) -> tuple[FocusedOverride, ...]:
    """Each sender whose mail he has put always in Focused or always in Other."""
    return focused_overrides_in(_read(submit, focused_overrides_list_call(asked_by)))


def focused_overrides_list_call(asked_by: Asker) -> Call:
    inputs = {"fetchAllPages": True}
    command = Command.of_inputs(Route.SOFTERIA, "list-focused-inbox-overrides", inputs)
    return Call(command, asked_by)


def focused_overrides_in(answer: str) -> tuple[FocusedOverride, ...]:
    """Raises `ProgramFailed` where the answer is no list, or not the whole of one."""
    return tuple(_override(held) for held in _values(answer, "overrides"))


def _override(held: dict[str, Any]) -> FocusedOverride:
    match held:
        case {
            "id": str(identity),
            "classifyAs": "focused" | "other" as classify_as,
            "senderEmailAddress": {"address": str(address)},
        }:
            return FocusedOverride(identity, address, classify_as)
        case _:
            raise ProgramFailed("softeria's answer holds something that is no override")


def focused_override_change(
    submit: Submit, sender: str, classify_as: Classification | None, asked_by: Asker
) -> Result:
    """Puts `sender`'s later mail always in Focused or Other, or with None takes his override off.
    It reads the overrides first, because Graph creates, updates and deletes by different calls.
    Where they already are as asked, it makes no change and answers `AlreadyDone`."""
    _address_of(sender)
    overrides = focused_overrides_list(submit, asked_by)
    call = focused_override_change_call(overrides, sender, classify_as, asked_by)
    return AlreadyDone(None) if call is None else submit(call)


def focused_override_change_call(
    overrides: tuple[FocusedOverride, ...],
    sender: str,
    classify_as: Classification | None,
    asked_by: Asker,
) -> Call | None:
    """The call that brings `overrides`, as just read, to what is asked; None where they are. Each
    change carries his overrides, read again first, because a create names the sender and an update
    or delete only the override's ID, and the gate shows the override as it is from that read
    (`approval-prompts.md`, "A category deleted, and a Focused Inbox override changed"; R-87)."""
    call = _override_change(overrides, sender, classify_as, asked_by)
    if call is None:
        return None
    return replace(call, before=(focused_overrides_list_call(asked_by).command,))


def _override_change(
    overrides: tuple[FocusedOverride, ...],
    sender: str,
    classify_as: Classification | None,
    asked_by: Asker,
) -> Call | None:
    """The change, judged on `overrides`. Graph matches a sender in ASCII letter case only, so the
    senders are compared so; where `casefold`, which makes `ß` equal `ss` and the Kelvin sign equal
    `k`, would judge a held sender otherwise, which override is meant is not clear, and the sender
    is refused as `_address_of` refuses one that is not one address (review CF, 2)."""
    address = _address_of(sender).encode().lower()
    matching: list[FocusedOverride] = []
    for override in overrides:
        same = override.sender.encode("utf-8", "surrogatepass").lower() == address
        if same != (override.sender.casefold() == sender.casefold()):
            raise NotFoundOrInvalid(f"{sender!r} matches an override's sender only beyond ASCII case")
        if same:
            matching.append(override)
    if len(matching) > 1:
        raise ProgramFailed("softeria's answer holds the sender's override twice")
    held = matching[0] if matching else None
    if held is None:
        if classify_as is None:
            return None
        body = {"classifyAs": classify_as, "senderEmailAddress": {"address": sender}}
        return _softeria("create-focused-inbox-override", {"body": body}, asked_by)
    if held.classify_as == classify_as:
        return None
    inputs: dict[str, object] = {
        "inferenceClassificationOverrideId": _id(held.id, "an override")
    }
    if classify_as is None:
        return _softeria("delete-focused-inbox-override", inputs, asked_by, item=held.id)
    inputs["body"] = {"classifyAs": classify_as}
    return _softeria("update-focused-inbox-override", inputs, asked_by, item=held.id)


# Mail 56, M7, M8 and M9, his inbox rules


@dataclass(frozen=True)
class InboxRule:
    id: str
    name: str
    sequence: int
    """Its place in the order the rules run."""
    enabled: bool
    fields: Mapping[str, Any]
    """The whole messageRule as Graph gives it, which the prompt for a change is built from."""


@dataclass(frozen=True)
class ListRules:
    pass


@dataclass(frozen=True)
class CreateRule:
    fields: Mapping[str, object]
    """Graph's messageRule fields."""


@dataclass(frozen=True)
class ChangeRule:
    rule: str
    """The rule's ID."""
    fields: Mapping[str, object]
    """The messageRule fields to change."""


@dataclass(frozen=True)
class TurnRule:
    rule: str
    on: bool


@dataclass(frozen=True)
class MoveRule:
    rule: str
    sequence: int


@dataclass(frozen=True)
class DeleteRule:
    rule: str


type RuleChange = CreateRule | ChangeRule | TurnRule | MoveRule | DeleteRule

_RULES_FOLDER = "inbox"


@overload
def inbox_rules(submit: Submit, operation: ListRules, asked_by: Asker) -> tuple[InboxRule, ...]: ...


@overload
def inbox_rules(
    submit: Submit,
    operation: RuleChange,
    asked_by: Asker,
    *,
    listed: tuple[InboxRule, ...] | None = None,
) -> Result: ...


def inbox_rules(
    submit: Submit,
    operation: ListRules | RuleChange,
    asked_by: Asker,
    *,
    listed: tuple[InboxRule, ...] | None = None,
) -> tuple[InboxRule, ...] | Result:
    """His inbox rules in the order they run where `operation` lists them, and otherwise what
    `submit` returns for the change, which may be a wait for his approval. `listed` is his rules as
    just listed, from which a change's reads before it are planned (`inbox_rules_call`)."""
    call = inbox_rules_call(operation, asked_by, listed=listed)
    if isinstance(operation, ListRules):
        return inbox_rules_in(_read(submit, call))
    return submit(call)


def inbox_rules_call(
    operation: ListRules | RuleChange,
    asked_by: Asker,
    *,
    listed: tuple[InboxRule, ...] | None = None,
) -> Call:
    """The list, or the change. A change given `listed`, his rules as the operation just listed
    them, carries its reads before it in `Call.before`: the rule list, his profile and each folder
    the rule names as it is or will be (inbox rules design, Order of steps, `change_rules`;
    `calls.rules.reads_before`). Without `listed` it carries none, and the reader then finds it
    unknown. Raises `NotFoundOrInvalid`, before any call, for a create with no name and for a rule
    holding a condition or exception that is `false` (sorting design, Interface, `inbox_rules`)."""
    if isinstance(operation, ListRules):
        return Call(LIST_READ, asked_by)
    call = _rule_change_call(operation, asked_by)
    if listed is None:
        return call
    return replace(call, before=reads_before(call.command, [rule.fields for rule in listed]))


def _rule_change_call(operation: RuleChange, asked_by: Asker) -> Call:
    inputs: dict[str, object] = {"mailFolderId": _RULES_FOLDER}
    match operation:
        case CreateRule(fields):
            name = fields.get("displayName")
            if not isinstance(name, str) or not name.strip():
                # Graph answers 201 to a nameless create and makes nothing (`action-facts.A57`).
                raise NotFoundOrInvalid(
                    "a rule with no name cannot be made: Graph would answer that it was made"
                    " and make nothing, so give the rule a name"
                )
            _refuse_false_predicates(fields)
            inputs["body"] = dict(fields)
            return _softeria("create-mail-rule", inputs, asked_by)
        case ChangeRule(rule, fields):
            _refuse_false_predicates(fields)
            return _rule_update(rule, dict(fields), asked_by)
        case TurnRule(rule, on):
            return _rule_update(rule, {"isEnabled": on}, asked_by)
        case MoveRule(rule, sequence):
            return _rule_update(rule, {"sequence": sequence}, asked_by)
        case DeleteRule(rule):
            inputs["messageRuleId"] = _id(rule, "a rule")
            return _softeria("delete-mail-rule", inputs, asked_by, item=rule)


def _refuse_false_predicates(fields: Mapping[str, object]) -> None:
    """Raises `NotFoundOrInvalid` naming a condition or exception of `fields` that is `false`, which
    Graph stores as none, so a rule left with no other would act on every message
    (`action-facts.A57`)."""
    for part, word in (("conditions", "condition"), ("exceptions", "exception")):
        predicates = fields.get(part)
        if not isinstance(predicates, Mapping):
            continue
        for key, value in cast("Mapping[str, object]", predicates).items():
            if value is False:
                raise NotFoundOrInvalid(
                    f"the {word} {key}: false is one Graph cannot hold: it would keep no {word}, so"
                    " the rule could act on every message"
                )


def _rule_update(rule: str, body: dict[str, object], asked_by: Asker) -> Call:
    inputs: dict[str, object] = {
        "mailFolderId": _RULES_FOLDER,
        "messageRuleId": _id(rule, "a rule"),
        "body": body,
    }
    return _softeria("update-mail-rule", inputs, asked_by, item=rule)


def inbox_rules_in(answer: str) -> tuple[InboxRule, ...]:
    """The rules in the order they run. Raises `ProgramFailed` where the answer is no list, or not
    the whole of one."""
    rules = [_rule(rule) for rule in _values(answer, "rules")]
    return tuple(sorted(rules, key=lambda rule: rule.sequence))


def _rule(rule: dict[str, Any]) -> InboxRule:
    match rule:
        case {"id": str(identity), "sequence": int(sequence), "isEnabled": bool(enabled)}:
            return InboxRule(identity, rule.get("displayName") or "", sequence, enabled, rule)
        case _:
            raise ProgramFailed("softeria's answer holds something that is no rule")


def _address_of(sender: str) -> str:
    """`sender`, where it is one exact address (`calls.rules.is_one_address`), the check the gate's
    override prompt makes; else `NotFoundOrInvalid`, before any call."""
    if not is_one_address(sender):
        raise NotFoundOrInvalid(f"{sender!r} is not one address")
    return sender


def _softeria(
    tool: str, inputs: dict[str, object], asked_by: Asker, *, item: str | None = None
) -> Call:
    return Call(
        Command.of_inputs(Route.SOFTERIA, tool, inputs),
        asked_by,
        items=() if item is None else (ItemVersion(item),),
    )


def _values(answer: str, of: str) -> list[Any]:
    """The `value` of a softeria list answer."""
    try:
        listing: Any = json.loads(answer)
        # softeria leaves the link in where it stopped before the last page.
        if "@odata.nextLink" in listing:
            raise ProgramFailed(f"softeria's list of the {of} is not whole")
        values: Any = listing["value"]
    except (ValueError, LookupError, TypeError, RecursionError) as error:
        raise ProgramFailed(f"softeria's answer is not a list of {of}") from error
    match values:
        case [*held]:
            return held
        case _:
            raise ProgramFailed(f"softeria's answer is not a list of {of}")


def _id(text: str, of: str) -> str:
    """`text`, which goes into a Graph path; raises `NotFoundOrInvalid` where it cannot."""
    if not is_graph_id(text):
        raise NotFoundOrInvalid(f"this is not the ID of {of}")
    return text


def _read(submit: Submit, call: Call) -> str:
    """The answer to a read, which `submit` always makes at once."""
    result = submit(call)
    if not isinstance(result, Done):
        raise TypeError(f"a read was answered with {type(result).__name__}")
    return result.answer
