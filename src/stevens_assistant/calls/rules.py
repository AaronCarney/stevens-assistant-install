"""The one reader of a change to his inbox rules (Stevens project,
`docs/areas/assistant/areas/mail/areas/sorting/design/inbox-rules.md`, Data and Order of steps).

A rule change carries its reads before in `Call.before` and their answers in `Call.read`
(`docs/design/writes.md`, Data). This module turns those into his rules as they are and as they will
be, his own addresses and the names of the folders the rule names, and holds deciding R-182's test,
so that `writes`' effect, the gate's prompt and `deciding` cannot read them differently. It is in
the lowest rank, inside `calls`, so that CH-153's table of ranks gains no module.

Every read that is missing, of another rule set or folder, or does not parse, and a rule the change
names that the list does not hold, raises `RulesNotRead`, which each caller takes as "unknown" or
`PromptNotBuilt`.
"""

from __future__ import annotations

import json
import string
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any, Literal, cast

from stevens_assistant.calls import Call, Command, Route

_INBOX = "inbox"

LIST_READ = Command.of_inputs(
    Route.SOFTERIA, "list-mail-rules", {"mailFolderId": _INBOX, "fetchAllPages": True}
)
"""softeria's `list-mail-rules` of his inbox, every page: his rules in the order they run
(`action-facts.A19`)."""

PROFILE_READ = Command(
    Route.MGRAPHCTL,
    "api",
    ("GET", "/me", "--query", "$select=displayName,proxyAddresses", "--json"),
)
"""O2's read of his profile, the same command `other.primitives.people.own_profile_call` builds; the
mail slice may not import `other`, so a test compares the two."""

_FOLDER_QUERY = "$select=displayName"

_CREATE, _UPDATE, _DELETE = "create-mail-rule", "update-mail-rule", "delete-mail-rule"

type How = Literal["forwardTo", "forwardAsAttachmentTo", "redirectTo"]
_FORWARDS: tuple[How, ...] = ("forwardTo", "forwardAsAttachmentTo", "redirectTo")
_FOLDER_ACTIONS = ("moveToFolder", "copyToFolder")
_REPLACED_WHOLE = ("conditions", "exceptions", "actions")


def folder_read(folder: str) -> Command:
    """mgraphctl's `api GET` of one folder with its name alone, not `mail folders`
    (Order of steps, `change_rules`)."""
    return Command(
        Route.MGRAPHCTL,
        "api",
        ("GET", f"/me/mailFolders/{folder}", "--query", _FOLDER_QUERY, "--json"),
    )


class NotRead(StrEnum):
    """Why a rule change could not be read."""

    NOT_A_RULE_CHANGE = "the command is no change to the rules of his inbox"
    READ_MISSING = "a read before the change is missing or not the one it must be"
    UNREADABLE = "a read's answer does not parse"
    NO_SUCH_RULE = "the list does not hold the rule the change names"
    NO_FOLDER_READ = "the rule names a folder no read names"
    NOT_PLACED = "where the rule will stand in the order cannot be told"


class RulesNotRead(Exception):
    """A rule change that cannot be read, with its typed reason."""

    def __init__(self, reason: NotRead, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else str(reason))
        self.reason = reason


def by_lower_case(fields: Mapping[str, Any]) -> dict[str, Any]:
    """`fields` with each key in lower case. Graph reads a body's keys in any case (`softeria.F79`,
    found on action bodies and held here of a messageRule too), so every key of a rule, of its
    objects and of a recipient is read through this, here and in `writes`. Raises `RulesNotRead`
    where a key holds a character that is not ASCII, since how Graph folds such a key (the dotless
    `ı`, the Kelvin sign) cannot be told, and where two keys differ only in case, since which of the
    two Graph takes cannot be told."""
    if any(not key.isascii() for key in fields):
        raise RulesNotRead(NotRead.UNREADABLE, "a key holds a character that is not ASCII")
    lowered = {_lower(key): value for key, value in fields.items()}
    if len(lowered) != len(fields):
        raise RulesNotRead(NotRead.UNREADABLE, "two keys differ only in case")
    return lowered


_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


def _lower(key: str) -> str:
    """`key` with its ASCII letters in lower case, and every other character as it is."""
    return key.translate(_ASCII_LOWER)


def _object(value: object, what: str) -> dict[str, Any] | None:
    """`value` by its keys in lower case where it is an object, None where it is null or absent;
    raises where it is of another type, so that a value of the wrong type is never read as an
    empty one."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise RulesNotRead(NotRead.UNREADABLE, f"{what} is no object")
    return by_lower_case(cast("dict[str, Any]", value))


def _with(fields: Mapping[str, Any], key: str, value: object) -> dict[str, Any]:
    """`fields` with `key` set to `value`, in place of any key that differs from it only in
    case."""
    return {**{k: v for k, v in fields.items() if _lower(k) != _lower(key)}, key: value}


class ChangeKind(StrEnum):
    """The kind of change, from the command alone (Order of steps, "The kind of change is the
    command's")."""

    CREATE = "create"
    DELETE = "delete"
    TURN_ON = "turn on"
    TURN_OFF = "turn off"
    MOVE = "move"
    CHANGE = "change"


@dataclass(frozen=True)
class Forward:
    """One address a rule sends his mail to, and how: forwards, forwards as an attachment or
    redirects (many-items R-211)."""

    how: How
    address: str


@dataclass(frozen=True)
class Rule:
    """One of his rules, as it is or as it will be."""

    id: str | None
    """Graph's ID; None for the rule a create makes, which has none yet."""
    name: str
    sequence: int
    """Its place in the order: as listed for his rules as they are, and counted from 1 for his rules
    as they will be."""
    enabled: bool
    stops: bool
    """Whether it stops later rules (`actions.stopProcessingRules`)."""
    forwards: tuple[Forward, ...]
    folders: tuple[str, ...]
    """The ID of each folder its actions name, `moveToFolder` and `copyToFolder`."""
    deletes_for_good: bool
    """Whether its actions hold `permanentDelete: true`."""
    fields: Mapping[str, Any] = field(compare=False)
    """The whole messageRule, which the prompt reads its conditions, exceptions and actions from.
    Its keys are as listed or sent, in any case, so they are read through `by_lower_case`."""


@dataclass(frozen=True)
class RulesRead:
    """A rule change, read: what the gate's prompt, `writes`' effect and `deciding` take."""

    kind: ChangeKind
    rule: str | None
    """The ID of the rule the change names; None for a create."""
    before: tuple[Rule, ...]
    """His rules as they are, in the order they run."""
    after: tuple[Rule, ...]
    """His rules as they will be, in the order they will run."""
    own_addresses: tuple[str, ...]
    """His own addresses, from the profile read: each SMTP entry of `proxyAddresses`, its main one
    first."""
    folders: Mapping[str, str]
    """The name of each folder read, by its ID; it holds every folder the rule names as it is and as
    it will be."""

    @property
    def as_is(self) -> Rule | None:
        """The rule as it is; None for a create."""
        return next((r for r in self.before if r.id == self.rule), None) if self.rule else None

    @property
    def will_be(self) -> Rule | None:
        """The rule as it will be; None for a delete."""
        return next((r for r in self.after if r.id == self.rule), None)

    def is_outside(self, address: str) -> bool:
        """R-182's test, made on the addresses read with the call."""
        return is_outside(address, self.own_addresses)


def is_outside(address: str, own_addresses: Sequence[str]) -> bool:
    """Deciding R-182: an address is outside his organisation where its domain, compared whole, is
    none of the domains of his mailbox's addresses, leaving out the onmicrosoft.com domain. Where he
    has no address, every address is outside. The one test, which `deciding`, `writes` and the gate
    take from here.

    Only one exact address can be inside (`is_one_address`): a list of addresses, a bare domain, a
    display name or a host whose labels are not clean is outside, so that no text that holds an
    outside address is taken for one of his. An own address that is not one exact address gives no
    domain. Both are ASCII, so their domains are compared in ASCII letter case."""
    domains = {
        a.rpartition("@")[2].lower()
        for a in own_addresses
        if is_one_address(a) and not a.lower().endswith(".onmicrosoft.com")
    }
    return not is_one_address(address) or address.rpartition("@")[2].lower() not in domains


_ATOM = r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+"
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
_ONE_ADDRESS = re.compile(rf"{_ATOM}(?:\.{_ATOM})*@{_LABEL}(?:\.{_LABEL})*")
"""One address: a dot-atom local part (RFC 5322, 3.2.3) of ASCII characters, one `@`, and a host
whose labels are ASCII letters, digits and inner hyphens."""


def is_one_address(address: str) -> bool:
    """Whether `address` is one exact email address and nothing else: no second address joined by a
    comma, semicolon, space or newline, no display name, prefix, quote or padding, and a host whose
    labels are clean, with no empty label and no trailing dot. R-182's test and the Focused Inbox
    override's sender take it, so that text that is not one address is never matched as one."""
    return _ONE_ADDRESS.fullmatch(address) is not None


# The kind of change.


def _change(command: Command) -> tuple[str, str | None, dict[str, Any] | None]:
    """The tool, the rule's ID and the body of a rule change of his inbox, as `inbox_rules_call`
    builds it."""
    if command.route is not Route.SOFTERIA:
        raise RulesNotRead(NotRead.NOT_A_RULE_CHANGE, command.name)
    try:
        inputs = command.inputs()
    except (ValueError, AttributeError, RecursionError) as error:
        raise RulesNotRead(NotRead.NOT_A_RULE_CHANGE, "its inputs do not parse") from error
    wanted = {
        _CREATE: {"mailFolderId", "body"},
        _UPDATE: {"mailFolderId", "messageRuleId", "body"},
        _DELETE: {"mailFolderId", "messageRuleId"},
    }.get(command.name)
    if wanted is None or inputs.keys() != wanted or inputs["mailFolderId"] != _INBOX:
        raise RulesNotRead(NotRead.NOT_A_RULE_CHANGE, command.name)
    rule = inputs.get("messageRuleId")
    if rule is not None and not isinstance(rule, str):
        raise RulesNotRead(NotRead.NOT_A_RULE_CHANGE, "the rule's ID is no text")
    body: object = inputs.get("body")
    if command.name != _DELETE and not isinstance(body, dict):
        raise RulesNotRead(NotRead.NOT_A_RULE_CHANGE, "the body is no object")
    try:
        null = body is not None and _holds_null(cast("object", body))
    except RecursionError as error:
        raise RulesNotRead(NotRead.NOT_A_RULE_CHANGE, "the body is nested too deep") from error
    if null:
        raise RulesNotRead(NotRead.NOT_A_RULE_CHANGE, "the body sends a null")
    return command.name, rule, cast("dict[str, Any] | None", body)


def _holds_null(value: object) -> bool:
    """Whether `value` is null or holds one at any depth. What Graph does with a null sent in a
    rule's body, on a create or an update, is in no reference row (review CM item 2), so a body
    holding one is not read."""
    if value is None:
        return True
    if isinstance(value, dict):
        return any(_holds_null(held) for held in cast("dict[str, object]", value).values())
    if isinstance(value, list):
        return any(_holds_null(held) for held in cast("list[object]", value))
    return False


def kind_of(command: Command) -> ChangeKind:
    """`create-` or `delete-mail-rule`; `update-mail-rule` with only `isEnabled`, turning on or off;
    with only `sequence`, a move; with anything else, a change (Order of steps). The body's keys
    are read in any case, as Graph reads them (`softeria.F79`)."""
    tool, _, body = _change(command)
    if tool == _CREATE:
        return ChangeKind.CREATE
    if tool == _DELETE or body is None:
        return ChangeKind.DELETE
    sent = by_lower_case(body)
    if sent.keys() == {"isenabled"}:
        on = sent["isenabled"]
        if not isinstance(on, bool):
            raise RulesNotRead(NotRead.NOT_A_RULE_CHANGE, "isEnabled is not true or false")
        return ChangeKind.TURN_ON if on else ChangeKind.TURN_OFF
    if sent.keys() == {"sequence"}:
        _sequence(sent["sequence"])
        return ChangeKind.MOVE
    return ChangeKind.CHANGE


def sends_permanent_delete(command: Command) -> bool:
    """Whether `command` creates or changes a rule of his with a body whose `actions` holds
    `permanentDelete` set to anything but `false`. Read from the command alone, so that a create or
    change whose reads fail is still known to delete for good, which 0.1.0 refuses (choice B;
    review CM, lead item 6). Each key is matched as Graph may read it (`_may_be`), and a body
    `_change` will not read, such as one holding a null or two keys that differ only in case, is
    still looked through."""
    if command.route is not Route.SOFTERIA or command.name not in (_CREATE, _UPDATE):
        return False
    try:
        body = command.inputs().get("body")
    except (ValueError, AttributeError, RecursionError):
        return False
    if not isinstance(body, dict):
        return False
    for key, actions in cast("dict[object, object]", body).items():
        if not (isinstance(key, str) and _may_be(key, "actions") and isinstance(actions, dict)):
            continue
        for flag, value in cast("dict[object, object]", actions).items():
            if isinstance(flag, str) and _may_be(flag, "permanentdelete") and value is not False:
                return True
    return False


def _may_be(key: str, name: str) -> bool:
    """Whether Graph may read `key` as `name`, which is in lower case: in ASCII case, by Unicode's
    full case folding, or by upper-casing, which takes the dotless `ı` and the long `ſ` to `I` and
    `S` (review CM, item 1; meta's review of lead item 6, item 1)."""
    return name in (_lower(key), key.casefold(), key.upper().lower())


def listed_rule_deletes_for_good(call: Call) -> bool:
    """Whether `call` changes or turns on a rule that the answer to its rule list read shows
    deleting for good, read on its own, so that a change whose other reads fail is still refused
    under choice B (meta's review of lead item 6, item 2). False where the list or the command
    cannot be read."""
    try:
        kind = kind_of(call.command)
        if kind not in (ChangeKind.CHANGE, ChangeKind.TURN_ON):
            return False
        if not call.before or call.before[0] != LIST_READ or not call.read:
            return False
        _, rule, _ = _change(call.command)
        return any(held.id == rule and held.deletes_for_good for held in listed_rules(call.read[0]))
    except RulesNotRead:
        return False


def _sequence(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise RulesNotRead(NotRead.NOT_A_RULE_CHANGE, "a sequence is not a place in the order")
    return value


# His rules.


def _rule(fields: Mapping[str, Any], identity: str | None, sequence: int) -> Rule:
    """A Rule from a messageRule's fields, each key read in any case; raises where a field read here
    is not of Graph's form. A null is read as absent; a value of any other wrong type raises, so
    that it is never read as an empty one."""
    held = by_lower_case(fields)
    enabled, name = held.get("isenabled"), held.get("displayname")
    if name is None:
        name = ""
    if not isinstance(enabled, bool) or not isinstance(name, str):
        raise RulesNotRead(NotRead.UNREADABLE, "a rule is not of Graph's form")
    _object(held.get("conditions"), "conditions")
    _object(held.get("exceptions"), "exceptions")
    actions = _object(held.get("actions"), "actions") or {}
    forwards: list[Forward] = []
    for how in _FORWARDS:
        recipients: object = actions.get(_lower(how))
        if recipients is None:
            continue
        if not isinstance(recipients, list):
            raise RulesNotRead(NotRead.UNREADABLE, f"{how} is no list")
        for recipient in cast("list[object]", recipients):
            address = _address(recipient)
            if address is None:
                raise RulesNotRead(NotRead.UNREADABLE, f"{how} holds no address")
            forwards.append(Forward(how, address))
    folders: list[str] = []
    for key in _FOLDER_ACTIONS:
        folder = actions.get(_lower(key))
        if folder is None:
            continue
        if not isinstance(folder, str) or not folder:
            raise RulesNotRead(NotRead.UNREADABLE, f"{key} is no folder ID")
        folders.append(folder)
    for flag in ("stopProcessingRules", "permanentDelete", "delete"):
        value = actions.get(_lower(flag))
        if value is not None and not isinstance(value, bool):
            raise RulesNotRead(NotRead.UNREADABLE, f"{flag} is not true or false")
    return Rule(
        identity,
        name,
        sequence,
        enabled,
        actions.get("stopprocessingrules") is True,
        tuple(forwards),
        tuple(folders),
        actions.get("permanentdelete") is True,
        fields,
    )


def _address(recipient: object) -> str | None:
    """A recipient's address, its keys read in any case; None where it holds none."""
    try:
        named = _object(recipient, "a recipient")
        address = _object(named.get("emailaddress"), "an address") if named else None
    except RulesNotRead:
        return None
    found = address.get("address") if address else None
    return found if isinstance(found, str) and found else None


def _listed(entry: object) -> Rule:
    """One rule of the list, with its ID and its place as listed."""
    if not isinstance(entry, Mapping):
        raise RulesNotRead(NotRead.UNREADABLE, "the rule list holds no rule")
    fields = cast("Mapping[str, Any]", entry)
    held = by_lower_case(fields)
    identity, sequence = held.get("id"), held.get("sequence")
    if not isinstance(identity, str) or isinstance(sequence, bool) or not isinstance(sequence, int):
        raise RulesNotRead(NotRead.UNREADABLE, "the rule list holds no rule")
    return _rule(fields, identity, sequence)


def listed_rules(answer: str) -> tuple[Rule, ...]:
    """His rules as they are, in the order they run, from softeria's `list-mail-rules` answer. A
    rule listed twice, and two rules with one sequence, raise, since the order cannot be told."""
    try:
        listing: object = json.loads(answer)
    except (ValueError, RecursionError) as error:
        raise RulesNotRead(NotRead.UNREADABLE, "the rule list") from error
    if not isinstance(listing, dict):
        raise RulesNotRead(NotRead.UNREADABLE, "the rule list")
    held = cast("dict[str, object]", listing)
    values = held.get("value")
    # softeria leaves the link in where it stopped before the last page.
    if "@odata.nextLink" in held or not isinstance(values, list):
        raise RulesNotRead(NotRead.UNREADABLE, "the rule list is not whole")
    rules = [_listed(entry) for entry in cast("list[object]", values)]
    ids = [r.id for r in rules]
    if len(set(ids)) != len(ids):
        raise RulesNotRead(NotRead.UNREADABLE, "the rule list holds a rule twice")
    sequences = [r.sequence for r in rules]
    if len(set(sequences)) != len(sequences):
        raise RulesNotRead(NotRead.UNREADABLE, "two rules of the list hold one sequence")
    return tuple(sorted(rules, key=lambda r: r.sequence))


def _renumbered(rules: Sequence[Rule]) -> tuple[Rule, ...]:
    """The rules with each one's place counted from 1, as Graph keeps sequences without gaps
    (`action-facts.A19`)."""
    return tuple(
        replace(r, sequence=place, fields=_with(r.fields, "sequence", place))
        for place, r in enumerate(rules, start=1)
    )


def _placed(others: list[Rule], moved: Rule, sequence: int, earlier: bool) -> tuple[Rule, ...]:
    """`moved` put among `others` at `sequence`: ahead of the rule holding it where `earlier`, else
    behind it; at the end where the sequence is past every rule's (`action-facts.A19`; T84)."""
    holder = next((i for i, r in enumerate(others) if r.sequence == sequence), None)
    if holder is None:
        if others and sequence <= others[-1].sequence:
            raise RulesNotRead(NotRead.NOT_PLACED, "the sequence is held by no rule")
        return _renumbered([*others, moved])
    at = holder if earlier else holder + 1
    return _renumbered([*others[:at], moved, *others[at:]])


def rules_after(
    command: Command, before: Sequence[Rule]
) -> tuple[ChangeKind, str | None, tuple[Rule, ...]]:
    """The kind, the rule's ID and his rules as they will be, by Order of steps: each field the body
    sends, in any case, replaces the field it has in any case, a sent `conditions`, `exceptions` or
    `actions` whole (`action-facts.A54`); a move, or a new rule, at a held `sequence` placed as
    Graph places it (`action-facts.A19`, T84); a new rule with `delete: true` stopping later rules,
    since Graph adds `stopProcessingRules: true` at creation (`action-facts.A54`)."""
    kind = kind_of(command)
    _, rule, body = _change(command)
    if kind is ChangeKind.CREATE:
        assert body is not None
        sent = _sent(body)
        fields: dict[str, Any] = dict(body)
        actions = sent.get("actions")
        if actions is not None:
            # `_rule` refuses a `delete` that is not true or false.
            if by_lower_case(actions).get("delete") is True:
                stopping = _with(actions, "stopProcessingRules", True)
                fields = _with(fields, _key_of(fields, "actions"), stopping)
        if sent.get("isenabled") is None:
            fields = _with(fields, "isEnabled", True)
        if sent.get("sequence") is None:
            raise RulesNotRead(NotRead.NOT_PLACED, "a new rule with no sequence")
        new = _rule(fields, None, _sequence(sent["sequence"]))
        return kind, None, _placed(list(before), new, new.sequence, earlier=True)
    place = next((i for i, r in enumerate(before) if r.id == rule), None)
    if place is None:
        raise RulesNotRead(NotRead.NO_SUCH_RULE, str(rule))
    held = before[place]
    others = [r for r in before if r.id != rule]
    if kind is ChangeKind.DELETE or body is None:
        return kind, rule, _renumbered(others)
    sent = _sent(body)
    merged = {k: v for k, v in held.fields.items() if _lower(k) not in sent} | body
    changed = _rule(merged, rule, held.sequence)
    sent_sequence = sent.get("sequence")
    if sent_sequence is None or _sequence(sent_sequence) == held.sequence:
        return kind, rule, _renumbered([*before[:place], changed, *before[place + 1 :]])
    sequence = _sequence(sent_sequence)
    return kind, rule, _placed(others, changed, sequence, earlier=sequence < held.sequence)


def _sent(body: Mapping[str, Any]) -> dict[str, Any]:
    """A rule change's body by its keys in lower case; raises where a sent `conditions`,
    `exceptions` or `actions` is neither an object nor null, since it would replace that object
    whole with what Graph refuses or cannot be told."""
    sent = by_lower_case(body)
    for key in _REPLACED_WHOLE:
        value = sent.get(key)
        if value is not None and not isinstance(value, dict):
            raise RulesNotRead(NotRead.NOT_A_RULE_CHANGE, f"{key} is no object")
    return sent


def _key_of(fields: Mapping[str, Any], key: str) -> str:
    """The key of `fields` that is `key` in any case, as it is written there."""
    return next(k for k in fields if _lower(k) == _lower(key))


# The reads before.


def reads_before(command: Command, listed: Sequence[Mapping[str, Any]]) -> tuple[Command, ...]:
    """The reads a rule change carries, in order: the rule list, his profile, then one read for each
    folder the rule names as it is in `listed` (the operation's list) or as it will be, by ID
    (Order of steps, `change_rules`). A folder or rule that cannot be told is left out, and the
    reader then fails on it."""
    folders: set[str] = set()
    try:
        before = tuple(sorted((_listed(fields) for fields in listed), key=lambda r: r.sequence))
        _, rule, after = rules_after(command, before)
        for held in (*before, *after):
            if held.id == rule:
                folders.update(held.folders)
    except RulesNotRead:
        pass
    return (LIST_READ, PROFILE_READ, *(folder_read(f) for f in sorted(folders)))


def _own_addresses(answer: str) -> tuple[str, ...]:
    """Each SMTP entry of `proxyAddresses`, the main one (`SMTP:`) first, as `read_own_profile`
    reads them. The profile read selects no `mail`, so none is taken."""
    try:
        profile: object = json.loads(answer)
    except (ValueError, RecursionError) as error:
        raise RulesNotRead(NotRead.UNREADABLE, "his profile") from error
    if not isinstance(profile, dict):
        raise RulesNotRead(NotRead.UNREADABLE, "his profile")
    fields = cast("dict[str, object]", profile)
    proxies = fields.get("proxyAddresses")
    if not isinstance(proxies, list):
        raise RulesNotRead(NotRead.UNREADABLE, "his profile holds no addresses")
    entries: list[tuple[str, str]] = []
    for entry in cast("list[object]", proxies):
        if not isinstance(entry, str):
            raise RulesNotRead(NotRead.UNREADABLE, "his profile holds no addresses")
        kind, _, address = entry.partition(":")
        if kind.lower() == "smtp":
            entries.append((kind, address))
    # Graph writes the main address's prefix `SMTP` and each other's `smtp`.
    entries.sort(key=lambda entry: entry[0] != "SMTP")
    return tuple(dict.fromkeys(address for _, address in entries))


def _folder_of(before: Command) -> str | None:
    match before:
        case Command(Route.MGRAPHCTL, "api", ("GET", str(path), "--query", query, "--json")) if (
            query == _FOLDER_QUERY and path.startswith("/me/mailFolders/")
        ):
            folder = path.removeprefix("/me/mailFolders/")
            return folder if folder and "/" not in folder else None
        case _:
            return None


def _folder_name(folder: str, answer: str) -> str:
    try:
        held: object = json.loads(answer)
    except (ValueError, RecursionError) as error:
        raise RulesNotRead(NotRead.UNREADABLE, "a folder") from error
    fields = cast("dict[str, object]", held) if isinstance(held, dict) else {}
    name, identity = fields.get("displayName"), fields.get("id", folder)
    if not isinstance(name, str) or identity != folder:
        raise RulesNotRead(NotRead.UNREADABLE, "a folder's answer is not that folder's name")
    return name


def read_rules(call: Call) -> RulesRead:
    """`call`, a rule change, read from its command and the answers to its reads before
    (`Call.read`). Raises `RulesNotRead`."""
    kind_of(call.command)
    if len(call.before) < 2 or len(call.read) != len(call.before):
        raise RulesNotRead(NotRead.READ_MISSING, "the call holds no answers to its reads")
    if call.before[0] != LIST_READ or call.before[1] != PROFILE_READ:
        raise RulesNotRead(NotRead.READ_MISSING, "the reads are not the rule list and his profile")
    folders: dict[str, str] = {}
    for before, answer in zip(call.before[2:], call.read[2:], strict=True):
        folder = _folder_of(before)
        if folder is None:
            raise RulesNotRead(NotRead.READ_MISSING, "a read is no folder's")
        folders[folder] = _folder_name(folder, answer)
    before_rules = listed_rules(call.read[0])
    own = _own_addresses(call.read[1])
    kind, rule, after = rules_after(call.command, before_rules)
    read = RulesRead(kind, rule, before_rules, after, own, folders)
    for held in (read.as_is, read.will_be):
        if held is not None and not set(held.folders) <= folders.keys():
            raise RulesNotRead(NotRead.NO_FOLDER_READ, ", ".join(held.folders))
    return read


# Which rules a change lets reach more mail.


def reaching_more(read: RulesRead, acts: Callable[[Rule], bool]) -> tuple[Rule, ...]:
    """Each rule, in his rules as they will be, that is on and `acts`, such as deleting for good,
    and that the change lets reach more mail, by many-items R-211's test: the call creates, changes,
    turns on or moves that rule, or moves behind it, turns off, changes or deletes a rule that is
    on, stops later rules and stood ahead of it (inbox rules design, Order of steps, the last item).
    It is the one test `writes.effects` makes for both effects, giving the rules themselves, so that
    the gate's prompt names the rule the effect is about (approval prompt fields design, "An inbox
    rule's fields"; review CM, lead item 6)."""
    as_is = read.as_is
    order_before = [rule.id for rule in read.before]
    order_after = [rule.id for rule in read.after]
    found: list[Rule] = []
    for acting in read.after:
        if not acting.enabled or not acts(acting):
            continue
        if acting.id == read.rule:
            # The rule the call names, on as it will be: created, changed, turned on or moved.
            found.append(acting)
            continue
        if as_is is None or not (as_is.enabled and as_is.stops):
            continue
        if order_before.index(as_is.id) > order_before.index(acting.id):
            continue  # It did not stand ahead of the acting rule.
        if read.kind in (ChangeKind.TURN_OFF, ChangeKind.CHANGE, ChangeKind.DELETE) or (
            read.kind is ChangeKind.MOVE
            and order_after.index(as_is.id) > order_after.index(acting.id)
        ):
            found.append(acting)
    return tuple(found)


def forwards_outside(read: RulesRead) -> Callable[[Rule], bool]:
    """Whether a rule forwards, forwards as an attachment or redirects to an address R-182 finds
    outside his organisation, by the addresses read with the call: the test `reaching_more` is
    given for the effect `FORWARDING_OUTSIDE_BY_A_RULE`, so that the gate's prompt names the rules
    the effect is about (approval prompt fields design, "An inbox rule's fields"; reviewer's review
    of wave B, high 1). `writes.effects` finds the effect by this same test, so the two cannot
    drift apart (reviewer's acceptance of the fix round, low)."""
    return lambda rule: any(read.is_outside(forward.address) for forward in rule.forwards)
