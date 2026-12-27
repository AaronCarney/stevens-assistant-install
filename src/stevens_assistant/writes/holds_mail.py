"""Whether a mail write's result already holds, whoever brought it about (Stevens project,
`docs/design/writes.md`, "Pieces", the check against the same result, and "Order of steps", step 2;
assistant C-24; E6.4 outcome 6).

Each check answers True only where the result surely holds, on the records of his account or the
answers to the call's reads before it. Where it cannot tell it answers False, and the write goes on
to the gate. That holds for anything malformed too, so no check raises.
"""

from __future__ import annotations

import functools
import json
import unicodedata
from collections.abc import Callable, Mapping
from typing import Any, cast

from stevens_assistant.calls import Call, Command, Effect, Route
from stevens_assistant.gate.prompts import blocked_entry_key, blocked_senders_added
from stevens_assistant.records import ByField, Count, Counted, Records
from stevens_assistant.records.lookups import Answer, Exact, Query

type _Check = Callable[[Call, Records], bool]

_RULE_INPUTS: Mapping[str, set[str]] = {
    "create-mail-rule": {"mailFolderId", "body"},
    "update-mail-rule": {"mailFolderId", "messageRuleId", "body"},
    "delete-mail-rule": {"mailFolderId", "messageRuleId"},
}
"""The inputs each rule change is compared by: with any other, it may do more than is compared."""

_RULE_PARTS = ("conditions", "exceptions", "actions")

_OVERRIDE_INPUTS: Mapping[str, set[str]] = {
    "create-focused-inbox-override": {"body"},
    "update-focused-inbox-override": {"inferenceClassificationOverrideId", "body"},
    "delete-focused-inbox-override": {"inferenceClassificationOverrideId"},
}

_FORWARDING_TYPES: Mapping[str, tuple[type, ...]] = {
    "ForwardingSmtpAddress": (str, type(None)),
    "DeliverToMailboxAndForward": (bool,),
}
"""The settings of `Set-Mailbox` this can compare, with the types each is compared in."""


def _never_raising(check: _Check) -> _Check:
    """`check`, answering False where it raises, since an error here would stop the write he asked
    for. A backstop: each check guards what it reads itself."""

    @functools.wraps(check)
    def guarded(call: Call, records: Records) -> bool:
        try:
            return check(call, records)
        except Exception:  # noqa: BLE001 - a backstop: whatever it is, the write goes on to the gate
            return False

    return guarded


def _message_marked(call: Call, records: Records) -> bool:
    """Only categories are checked, from the record: it holds no read state, flag, importance,
    reminder or Focused class of a message, and no call that marks one has a read before it."""
    command = call.command
    if (command.route, command.name) != (Route.MGRAPHCTL, "mail mark"):
        return False
    if not all(isinstance(each, str) for each in cast("tuple[object, ...]", command.arguments)):
        return False
    messages: list[str] = []
    asked: set[str] = set()
    left = iter(command.arguments)
    for argument in left:
        if argument == "--category":
            asked.add(next(left, ""))
        elif not argument.startswith("-"):
            messages.append(argument)
        elif argument != "--json":
            return False
    if not messages or not asked:
        return False
    # The items that have one of the names, and every name each of those has: the call makes the
    # names the whole list, so having one of them more is not the result.
    query = Query(kinds=("message",), fields=(Exact("categories", min(asked)),))
    try:
        found = records.look_up(query)
        counted = records.count(Count(query, ByField("categories")))
    except Exception:  # noqa: BLE001 - the store's error type may not be imported here
        # Any failure of the store is one it cannot tell from. Its error type is not named: only the
        # store's four owners may import it (`.importlinter`).
        return False
    if not isinstance(found, Answer) or not isinstance(counted, Counted):
        return False
    items = {entry.identity: entry.item for entry in found.entries if entry.removed is None}
    return all(
        message in items
        and asked
        == {
            part.key
            for part in counted.parts
            if any(each.item == items[message] for each in part.items)
        }
        for message in messages
    )


def _sorting_as_asked(call: Call, records: Records) -> bool:
    """A blocked sender, an inbox rule or a Focused Inbox override, each judged on the call's read
    of the list it would change."""
    match call.command.route, call.command.name:
        case Route.EXCHANGE, "Set-MailboxJunkEmailConfiguration":
            return _already_blocked(call)
        case Route.SOFTERIA, "create-mail-rule" | "update-mail-rule" | "delete-mail-rule":
            return _rule_as_asked(call)
        case Route.SOFTERIA, (
            "create-focused-inbox-override"
            | "update-focused-inbox-override"
            | "delete-focused-inbox-override"
        ):
            return _override_as_asked(call)
        case _:
            return False


def _already_blocked(call: Call) -> bool:
    identity = _text(_exact_inputs(call.command).get("Identity"))
    if identity is None:
        return False
    # Only now: it reads the inputs unguarded, and these are known to be readable.
    added = blocked_senders_added(call.command)
    if added is None:
        return False
    answer = _answer_to(call, "Get-MailboxJunkEmailConfiguration", {"Identity": identity})
    held = _only_object(answer).get("BlockedSendersAndDomains")
    if not isinstance(held, list):
        return False
    entries = cast("list[object]", held)
    if not all(isinstance(each, str) for each in entries):
        return False
    blocked = {blocked_entry_key(each) for each in cast("list[str]", entries)}
    return all(blocked_entry_key(each) in blocked for each in added)


def _rule_as_asked(call: Call) -> bool:
    inputs = _exact_inputs(call.command)
    if inputs.keys() != _RULE_INPUTS.get(call.command.name):
        return False
    folder = _text(inputs.get("mailFolderId"))
    if folder is None:
        return False
    read = {"mailFolderId": folder, "fetchAllPages": True}
    rules = _whole_list(_answer_to(call, "list-mail-rules", read))
    if rules is None:
        return False
    identity, body = _text(inputs.get("messageRuleId")), inputs.get("body")
    match call.command.name:
        case "delete-mail-rule" if identity:
            return all(rule["id"] != identity for rule in rules)
        case "update-mail-rule" if identity and isinstance(body, dict) and body:
            sent = cast("dict[str, object]", body)
            rule = _only_item(rules, identity)
            return (
                rule is not None
                and _free_of_error(rule)
                and all(k in rule and _equal(rule[k], v) for k, v in sent.items())
            )
        case "create-mail-rule" if isinstance(body, dict) and body:
            asked: dict[str, object] = {"isEnabled": True, **cast("dict[str, object]", body)}
            return any(_same_rule(rule, asked) for rule in rules)
        case _:
            return False


def _same_rule(rule: Mapping[str, Any], asked: Mapping[str, object]) -> bool:
    """Whether `rule` does what a new rule of `asked` would: it runs, has each field asked, and no
    condition, exception or action besides."""
    return (
        _free_of_error(rule)
        and all(
            name in rule and _equal(rule[name], value)
            for name, value in asked.items()
            if name not in _RULE_PARTS
        )
        and all(_equal(_part(rule, name), _part(asked, name)) for name in _RULE_PARTS)
    )


def _free_of_error(rule: Mapping[str, Any]) -> bool:
    """Whether the read marks `rule` free of error: a rule in error does not run, and a flag missing
    or of any other value does not say it runs."""
    return rule.get("hasError") is False


def _only_item(items: list[dict[str, Any]], identity: str) -> dict[str, Any] | None:
    """The one item of `identity`; None where there is none or more than one, since a read listing
    one ID twice does not say which is the item."""
    found = [item for item in items if item["id"] == identity]
    return found[0] if len(found) == 1 else None


def _part(rule: Mapping[str, object], name: str) -> object:
    """A rule's conditions, exceptions or actions, where one left out or null is an empty one."""
    held = rule.get(name)
    return {} if held is None else held


def _equal(held: object, asked: object) -> bool:
    """Whether two JSON values are one, types and all, at every depth: to `==`, 1 is True. A loop,
    so that no depth of nesting raises."""
    pairs = [(held, asked)]
    while pairs:
        one, other = pairs.pop()
        if type(one) is not type(other):
            return False
        if isinstance(one, dict):
            left, right = cast("dict[str, object]", one), cast("dict[str, object]", other)
            if left.keys() != right.keys():
                return False
            pairs += [(left[key], right[key]) for key in left]
        elif isinstance(one, list):
            first, second = cast("list[object]", one), cast("list[object]", other)
            if len(first) != len(second):
                return False
            pairs += zip(first, second, strict=True)
        elif one != other:
            return False
    return True


def _override_as_asked(call: Call) -> bool:
    read = {"fetchAllPages": True}
    overrides = _whole_list(_answer_to(call, "list-focused-inbox-overrides", read))
    if overrides is None:
        return False
    inputs = _exact_inputs(call.command)
    if inputs.keys() != _OVERRIDE_INPUTS.get(call.command.name):
        return False
    identity = _text(inputs.get("inferenceClassificationOverrideId"))
    if call.command.name == "delete-focused-inbox-override":
        return identity is not None and all(held["id"] != identity for held in overrides)
    body = inputs.get("body")
    if not isinstance(body, dict):
        return False
    sent = cast("dict[str, object]", body)
    wanted = _text(sent.get("classifyAs"))
    if wanted is None:
        return False
    if call.command.name == "update-focused-inbox-override":
        return (
            sent.keys() == {"classifyAs"}
            and identity is not None
            and _override_classed(_only_item(overrides, identity), wanted)
        )
    address = sent.get("senderEmailAddress")
    if sent.keys() != {"classifyAs", "senderEmailAddress"} or not isinstance(address, dict):
        return False
    named = cast("dict[str, object]", address)
    sender = _text(named.get("address"))
    if named.keys() != {"address"} or sender is None:
        return False
    # Every override listed for the sender: where two say different things, or one cannot be read,
    # which one Exchange applies is not known.
    held: list[str] = []
    for override in overrides:
        listed = _sender_of(override)
        if listed is None:
            return False
        if _same_address(listed, sender):
            classified = _text(override.get("classifyAs"))
            if classified is None:
                return False
            held.append(classified)
        elif _maybe_same_address(listed, sender):
            return False
    return bool(held) and all(c == wanted for c in held)


def _override_classed(held: Mapping[str, Any] | None, wanted: str) -> bool:
    """Whether the override `held` classifies its sender's mail as `wanted`."""
    return held is not None and _text(held.get("classifyAs")) == wanted


def _sender_of(override: Mapping[str, Any]) -> str | None:
    """The sender address of an override; None where it cannot be read as a string."""
    match override.get("senderEmailAddress"):
        case {"address": str(address)}:
            return address
        case _:
            return None


def _same_address(one: str, other: str) -> bool:
    """Whether two addresses are one, blind to letter case only where both are ASCII: whether
    Exchange takes `STRAßE` as `strasse`, or the Kelvin sign as `K`, cannot be told offline."""
    if one.isascii() and other.isascii():
        return one.lower() == other.lower()
    return one == other


def _maybe_same_address(one: str, other: str) -> bool:
    """Whether Exchange might take two addresses as one: with white space and invisible format
    characters dropped, compatibility forms composed (an accent, a fullwidth letter) and full case
    folding, none of which `_same_address` relies on. An override for such an address may be the
    sender's, so a check that cannot tell answers False."""
    return _loosened(one) == _loosened(other)


def _loosened(address: str) -> str:
    """`address` as the loosest reading Exchange might give it, for `_maybe_same_address`."""
    kept = "".join(c for c in address if not c.isspace() and unicodedata.category(c) != "Cf")
    folded = unicodedata.normalize("NFKC", kept).casefold()
    return unicodedata.normalize("NFKC", folded)


def _text(value: object) -> str | None:
    """`value` where it is a non-empty string, as an ID or a mailbox must be to name anything."""
    return value if isinstance(value, str) and value else None


def _exact_inputs(command: Command) -> dict[str, object]:
    """The command's inputs where it is just as `Command.of_inputs` makes it; empty otherwise, such
    as for an input given twice, of which `inputs` would show only the last, or for arguments that
    cannot be read as inputs."""
    try:
        inputs = command.inputs()
        made = Command.of_inputs(command.route, command.name, inputs)
    except (ValueError, TypeError, AttributeError, RecursionError):
        return {}
    return inputs if command == made else {}


def _answer_to(call: Call, name: str, inputs: Mapping[str, object]) -> object:
    """The answer to the call's read before it that is exactly the command `name` of `inputs` on the
    same route, as the primitive builds it: a read with other or extra inputs may answer about
    something else, or part of the list. None where there is no such read or its answer cannot be
    read."""
    if len(call.read) != len(call.before):
        return None
    wanted = Command.of_inputs(call.command.route, name, inputs)
    for before, answer in zip(call.before, call.read, strict=True):
        if before == wanted:
            try:
                return json.loads(answer)
            except (ValueError, TypeError, RecursionError):
                return None
    return None


def _only_object(answer: object) -> dict[str, object]:
    """The one object of an Exchange answer about one mailbox; empty where it is anything else."""
    if isinstance(answer, list):
        found = cast("list[object]", answer)
        if len(found) == 1 and isinstance(found[0], dict):
            return cast("dict[str, object]", found[0])
    return {}


def _whole_list(answer: object) -> list[dict[str, Any]] | None:
    """The items of a softeria list answer; None where it is no list, holds something with no ID or
    one ID twice, or stops before the last page or is not marked whole (a `_meta` absent, or with
    `result_has_more` absent or exactly False), since an item not in it may still be there."""
    if not isinstance(answer, dict):
        return None
    listing = cast("dict[str, object]", answer)
    held = listing.get("value")
    if "@odata.nextLink" in listing or not isinstance(held, list):
        return None
    if "_meta" in listing:
        meta = listing["_meta"]
        if not isinstance(meta, dict):
            return None
        if cast("dict[str, object]", meta).get("result_has_more", False) is not False:
            return None
    items: list[dict[str, Any]] = []
    for each in cast("list[object]", held):
        if not isinstance(each, dict):
            return None
        item = cast("dict[str, Any]", each)
        if not isinstance(item.get("id"), str):
            return None
        items.append(item)
    if len({item["id"] for item in items}) != len(items):
        return None
    return items


def _forwarding_as_asked(call: Call, records: Records) -> bool:
    """Forwarding, judged on the call's read of the mailbox. Automatic replies are never found done:
    a call to them has no read before it that shows them as they stand."""
    if (call.command.route, call.command.name) != (Route.EXCHANGE, "Set-Mailbox"):
        return False
    asked = _exact_inputs(call.command)
    identity = _text(asked.pop("Identity", None))
    if identity is None:
        return False
    held = _only_object(_answer_to(call, "Get-Mailbox", {"Identity": identity}))
    return bool(asked) and all(
        name in _FORWARDING_TYPES
        and isinstance(value, _FORWARDING_TYPES[name])
        and name in held
        and isinstance(held[name], _FORWARDING_TYPES[name])
        and _same_forwarding(held[name], value)
        for name, value in asked.items()
    )


def _same_forwarding(held: object, asked: object) -> bool:
    """Whether a setting read is the one asked, of a type already checked: an address as Exchange
    gives it, with `smtp:` in any letter case, is the one set."""
    if isinstance(held, str) and isinstance(asked, str):
        return _same_address(_unprefixed(held), _unprefixed(asked))
    return held == asked


def _unprefixed(address: str) -> str:
    """`address` without an `smtp:` prefix in ASCII of any letter case."""
    prefix = address[:5]
    return address[5:] if prefix.isascii() and prefix.lower() == "smtp:" else address


HOLDS: Mapping[Effect, _Check] = {
    Effect.MARKING_A_MESSAGE: _never_raising(_message_marked),
    Effect.CHANGING_HOW_MAIL_IS_SORTED: _never_raising(_sorting_as_asked),
    Effect.SETTING_REPLIES_OR_FORWARDING: _never_raising(_forwarding_as_asked),
}
"""The mail effects with a check, for `Writes(result_holds=...)`."""
