"""The prompt of a change to his inbox rules, the `RULE` kind (Stevens project,
`docs/areas/approvals/design/approval-prompt-fields.md`, "An inbox rule's fields"; many-items spec
R-97, R-210 and R-211; sorting spec R-363; deciding spec R-182). `prompts.build_prompt` and
`prompts.covered_read` hand every softeria `create-`, `update-` or `delete-mail-rule` here, whatever
its effect, so that a rule change never gets the prompt that shows raw arguments.

Every field is built from the one reader of a rule change, `calls.rules.read_rules`, so that the
prompt, `writes`' effect and `deciding` never read the change differently. A condition, exception
or action with no words here, a value of a form not known, a folder no read names, or a read that
is missing or does not parse raises `PromptNotBuilt` (R-87): a rule he cannot read is not carried
out. What the approval covers of the reads is the prompt's own fields (gate design, "Data").
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from stevens_assistant.calls import Call, Effect, Route
from stevens_assistant.calls.rules import (
    ChangeKind,
    Rule,
    RulesNotRead,
    RulesRead,
    by_lower_case,
    forwards_outside,
    read_rules,
    reaching_more,
)

# The rules `prompts` applies to plain values, to quoted text and to an address marked outside his
# organisation, used here and not copied, so that a value is shown the same way in every prompt.
from stevens_assistant.gate.prompts import (  # pyright: ignore[reportPrivateUsage]
    Field,
    GroupAddress,
    Prompt,
    PromptKind,
    PromptNotBuilt,
    Text,
    _address_shown,  # pyright: ignore[reportPrivateUsage]
    _json,  # pyright: ignore[reportPrivateUsage]
    _plain,  # pyright: ignore[reportPrivateUsage]
)

_RULE_TOOLS = frozenset({"create-mail-rule", "update-mail-rule", "delete-mail-rule"})


def is_rule_change(call: Call) -> bool:
    """Whether the call's command is softeria's `create-`, `update-` or `delete-mail-rule`: the
    kind is chosen by the command, whatever the effect ("An inbox rule's fields")."""
    return call.command.route is Route.SOFTERIA and call.command.name in _RULE_TOOLS


def rule_prompt(call: Call, effect: Effect) -> Prompt:
    """The `RULE` prompt. Raises `PromptNotBuilt` where the change cannot be read or shown, and
    where `effect` lets a rule that deletes for good reach more mail but the reader finds no such
    rule, since the prompt would then not name it (review CM, lead item 6)."""
    read = _read(call)
    fields = _fields(call, read)
    if effect is Effect.LETTING_A_RULE_DELETE_FOR_GOOD and not _deleting_for_good(read):
        raise PromptNotBuilt("the rule that deletes for good cannot be named")
    return Prompt(PromptKind.RULE, fields, description=call.description)


def rule_covered(call: Call) -> object:
    """What an approval of a rule change covers of its reads: the prompt's own fields, every one of
    which is built from the command and the reads, in canonical form, so that a re-read that changes
    what he was shown asks him again and one that changes nothing he was shown does not (gate
    design, "Data"). Raises `PromptNotBuilt` where the prompt cannot be built."""
    return [
        [field.name, [value.words if isinstance(value, Text) else value for value in field.values]]
        for field in _fields(call, _read(call))
    ]


def _read(call: Call) -> RulesRead:
    try:
        return read_rules(call)
    except RulesNotRead as error:
        raise PromptNotBuilt(f"the rule change cannot be read: {error}") from error


# The fields, in the design's order.


def _fields(call: Call, read: RulesRead) -> tuple[Field, ...]:
    as_is, will_be = read.as_is, read.will_be
    if as_is is not None:
        _known_keys(as_is.fields, sent=frozenset())
    if will_be is not None:
        _known_keys(will_be.fields, sent=_sent_unread(call, read))
    fields: list[Field] = [Field("Action", (_plain(_action(read)),))]
    if read.kind is ChangeKind.CHANGE:
        assert as_is is not None and will_be is not None
        fields.append(Field("Rule now", _rule_lines(as_is, read, marked=as_is)))
        fields.append(Field("Rule after", _rule_lines(will_be, read, marked=as_is)))
    else:
        shown = as_is if read.kind is ChangeKind.DELETE else will_be
        assert shown is not None
        fields.append(Field("Rule", _rule_lines(shown, read, marked=as_is)))
    # The forward line is for a rule that will act after the change, not one deleted, turned off or
    # left off, whose own lines above still say what it does (reviewer's review of wave B, low 5).
    if will_be is not None and will_be.enabled and will_be.forwards:
        fields.append(Field("Sends your mail to", tuple(_forward_lines(will_be, read))))
    fields += _when_it_acts(read)
    deleting = _deleting_for_good(read)
    if deleting:
        fields.append(
            Field(
                "Deletes for good",
                tuple(
                    _plain(
                        f"{_json(rule.name)} deletes for good the mail it catches, which cannot be"
                        " got back, and this change lets it reach more of your mail"
                    )
                    for rule in deleting
                ),
            )
        )
    sending_on = _sending_more_outside(read)
    if sending_on:
        fields.append(
            Field(
                "Lets these rules send more mail on",
                tuple(
                    _plain(f"{_json(rule.name)} {line}")
                    for rule in sending_on
                    for line in _forward_lines(rule, read, capital=False)
                ),
            )
        )
    fields.append(Field("Your rules now", _order(read.before, read.rule, created=False)))
    fields.append(Field("Your rules after", _order(read.after, read.rule, created=True)))
    details = tuple(Text(_plain(_json({key: value}))) for key, value in _unread_inputs(call, read))
    if details:
        fields.append(Field("Details", details))
    return tuple(fields)


def _action(read: RulesRead) -> str:
    """What the call does to the rule, by its name as it is (its name as it will be for a
    create)."""
    named = read.as_is or read.will_be
    assert named is not None
    name = f"the inbox rule {_json(named.name)}"
    match read.kind:
        case ChangeKind.CREATE:
            return f"Create {name}"
        case ChangeKind.CHANGE:
            return f"Change {name}"
        case ChangeKind.TURN_ON:
            return f"Turn on {name}"
        case ChangeKind.TURN_OFF:
            return f"Turn off {name}"
        case ChangeKind.DELETE:
            return f"Delete {name}"
        case ChangeKind.MOVE:
            before = _place(read.before, read.rule)
            after = _place(read.after, read.rule)
            return f"Move {name} from place {before} to place {after}"


def _place(rules: tuple[Rule, ...], identity: str | None) -> int:
    """The rule's place in the order, counted from 1, as the order fields show it."""
    return next(at for at, rule in enumerate(rules, start=1) if rule.id == identity)


def _order(rules: tuple[Rule, ...], identity: str | None, *, created: bool) -> tuple[str, ...]:
    """His rules in their order, each by name, on or off, each that stops later rules marked
    (sorting R-363; many-items R-210), and the rule the call names marked as this rule. The new rule
    of a create, which has no ID, is marked only in the order after."""
    if not rules:
        return ("No rules",)
    lines: list[str] = []
    for at, rule in enumerate(rules, start=1):
        words = f"{at}. {_json(rule.name)}, {'on' if rule.enabled else 'off'}"
        if rule.stops:
            words += ", stops later rules"
        if rule.id == identity and (identity is not None or created):
            words += ", this rule"
        lines.append(_plain(words))
    return tuple(lines)


def _forward_lines(rule: Rule, read: RulesRead, *, capital: bool = True) -> list[str]:
    """Which way the rule sends his mail on, and every address in full, each marked where deciding
    R-182's test, made on the addresses read with the call, finds it outside (many-items R-211).
    One address to a line, as `prompts` lists addresses, so no address is joined to another."""
    said = {
        "forwardTo": "forwards to",
        "forwardAsAttachmentTo": "forwards as an attachment to",
        "redirectTo": "redirects to",
    }
    lines: list[str] = []
    for forward in rule.forwards:
        how = said[forward.how]
        shown = GroupAddress(forward.address, None, read.is_outside(forward.address))
        if capital:
            how = how[0].upper() + how[1:]
        lines.append(_plain(f"{how} {_address_shown(shown)}"))
    return lines


_ACTS = (
    "It acts only on mail that arrives from now on, and leaves the mail already in your mailbox as"
    " it is.",
    "Outlook carries it out on each message as it arrives, without showing you first.",
)
_LEFT_OFF = "It is off, so Outlook will not carry it out until it is turned on."
_STOPS = "Outlook will stop carrying out this rule."


def _when_it_acts(read: RulesRead) -> list[Field]:
    """Many-items R-210: for a rule that will act, being created, changed or turned on, how it acts
    and each rule that is on, stops later rules and stands ahead of it in the order after; for one
    turned off or deleted, a change that also turns it off included, that Outlook will stop carrying
    it out (reviewer's review of wave B, low 6). A rule created, or changed and left off, will not
    act, so it is said to be off. A move adds nothing here."""
    will_be, as_is = read.will_be, read.as_is
    if read.kind in (ChangeKind.TURN_OFF, ChangeKind.DELETE):
        return [Field("When it acts", (_STOPS,))]
    if read.kind not in (ChangeKind.CREATE, ChangeKind.CHANGE, ChangeKind.TURN_ON):
        return []
    assert will_be is not None
    if not will_be.enabled:
        turned_off = as_is is not None and as_is.enabled
        return [Field("When it acts", (_STOPS if turned_off else _LEFT_OFF,))]
    fields = [Field("When it acts", _ACTS)]
    ahead = read.after[: read.after.index(will_be)]
    stopping = [rule for rule in ahead if rule.enabled and rule.stops]
    if stopping:
        fields.append(
            Field(
                "Stopped by rules ahead",
                tuple(
                    _plain(
                        f"{_json(rule.name)} is on and stops later rules, so this rule does not act"
                        " on mail it catches"
                    )
                    for rule in stopping
                ),
            )
        )
    return fields


def _deleting_for_good(read: RulesRead) -> tuple[Rule, ...]:
    """Each rule that deletes for good which the change lets reach more mail, by the test the
    effect `LETTING_A_RULE_DELETE_FOR_GOOD` is found by (`calls.rules.reaching_more`)."""
    return reaching_more(read, lambda rule: rule.deletes_for_good)


def _sending_more_outside(read: RulesRead) -> tuple[Rule, ...]:
    """Each other rule that forwards outside which the change lets reach more mail, a stop rule
    moved behind it, turned off, changed or deleted, by the test the effect
    `FORWARDING_OUTSIDE_BY_A_RULE` is found by, whether it is the effect or the second one beside it
    (`calls.rules.reaching_more`). The rule the call names is left out: its own forward line shows
    what it sends. Since these rules' forwards are fields of the prompt, the approval covers them,
    and a re-read that changes them asks him again (reviewer's review of wave B, high 1)."""
    return tuple(
        rule for rule in reaching_more(read, forwards_outside(read)) if rule.id != read.rule
    )


# One rule in plain words (many-items R-97).


def _rule_lines(rule: Rule, read: RulesRead, *, marked: Rule | None) -> tuple[str, ...]:
    """The rule as it is or will be stored, one line each: its name, which mail it catches, its
    exceptions, what it does, and whether it stops later rules; and Graph's marks of an error or of a
    rule that cannot be changed, where the rule as listed (`marked`) holds them. A body does not set
    those marks, so one it sends is shown under Details and not here."""
    held = _lowered(rule.fields)
    marks = _lowered(marked.fields) if marked is not None else {}
    conditions = _object(held.get("conditions"), "conditions")
    exceptions = _object(held.get("exceptions"), "exceptions")
    actions = _object(held.get("actions"), "actions")
    caught = _predicates(conditions)
    lines = [
        f"Name: {_json(rule.name)}",
        f"Catches: mail {'; and '.join(caught)}" if caught else "Catches: every message that arrives",
    ]
    excepted = _predicates(exceptions)
    if excepted:
        # Graph skips mail that meets any one exception (`action-facts.A66`, Q-190).
        lines.append(f"Except: mail {'; or '.join(excepted)}")
    done = _actions(actions, read)
    lines.append(f"Does: {'; '.join(done)}" if done else "Does: nothing")
    lines.append(f"Stops later rules: {'yes' if rule.stops else 'no'}")
    for key, words in (
        ("haserror", "Outlook marks this rule as in error"),
        ("isreadonly", "Outlook marks this rule as read only"),
    ):
        flag = marks.get(key)
        if flag is not None and not isinstance(flag, bool):
            raise PromptNotBuilt(f"a rule's {key} is not true or false")
        if flag:
            lines.append(words)
    return tuple(_plain(line) for line in lines)


_RULE_KEYS = frozenset(
    {
        "id",
        "displayname",
        "sequence",
        "isenabled",
        "haserror",
        "isreadonly",
        "conditions",
        "exceptions",
        "actions",
    }
)
"""The properties of Graph's messageRule (`actions.Mail 56`), in lower case."""


def _known_keys(fields: Mapping[str, Any], *, sent: frozenset[str]) -> None:
    """Raises where the rule holds a property of messageRule not known here, other than an OData
    annotation and a key of the command's body, which Details shows."""
    for key in _lowered(fields):
        if key not in _RULE_KEYS and key not in sent and not key.startswith("@odata."):
            raise PromptNotBuilt("a rule holds a property the gate has no words for")


def _sent_unread(call: Call, read: RulesRead) -> frozenset[str]:
    return frozenset(key.lower() for key, _ in _unread_inputs(call, read))


def _unread_inputs(call: Call, read: RulesRead) -> list[tuple[str, object]]:
    """Each key of the command's body the kind does not read, as sent, for Details. The reader has
    already refused any other input of the command."""
    if read.kind is ChangeKind.DELETE:
        return []
    body = cast("dict[str, object]", call.command.inputs()["body"])
    read_keys = _RULE_KEYS - {"id", "haserror", "isreadonly"}
    return [(key, value) for key, value in body.items() if key.lower() not in read_keys]


def _object(value: object, what: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise PromptNotBuilt(f"a rule's {what} is no object")
    return _lowered(cast("dict[str, Any]", value))


def _lowered(fields: Mapping[str, Any]) -> dict[str, Any]:
    """`fields` by its keys in lower case, as the reader reads them (`by_lower_case`). A key it
    cannot tell as Graph reads it, one repeated in another letter case or one holding a character
    that is not ASCII, raises `PromptNotBuilt`, so that `build_prompt` and `covered_read` meet the
    one failure they handle (reviewer's review of wave B, medium 2)."""
    try:
        return by_lower_case(fields)
    except RulesNotRead as error:
        raise PromptNotBuilt(f"a rule cannot be read: {error}") from error


# The words for each property of messageRulePredicates and messageRuleActions.

_CONTAINS = {
    "bodycontains": "whose body contains",
    "bodyorsubjectcontains": "whose subject or body contains",
    "categories": "that holds the category",
    "headercontains": "whose headers contain",
    "recipientcontains": "whose To or Cc contains",
    "sendercontains": "whose sender contains",
    "subjectcontains": "whose subject contains",
}
_ADDRESSED = {"fromaddresses": "from", "senttoaddresses": "sent to"}
_TRUE = {
    "hasattachments": "that has an attachment",
    "isapprovalrequest": "that is an approval request",
    "isautomaticforward": "that is an automatic forward",
    "isautomaticreply": "that is an automatic reply",
    "isencrypted": "that is encrypted",
    "ismeetingrequest": "that is a meeting request",
    "ismeetingresponse": "that is an answer to a meeting request",
    "isnondeliveryreport": "that is a report that a message was not delivered",
    "ispermissioncontrolled": "whose permissions are restricted",
    "isreadreceipt": "that is a read receipt",
    "issigned": "that is digitally signed",
    "isvoicemail": "that is a voicemail",
    "notsenttome": "that is not sent to you",
    "sentccme": "with you in Cc",
    "sentonlytome": "sent to you alone",
    "senttome": "with you in To",
    "senttoorccme": "with you in To or Cc",
}
_IMPORTANCE = {"low": "low", "normal": "normal", "high": "high"}
_SENSITIVITY = {
    "normal": "of normal sensitivity",
    "personal": "marked personal",
    "private": "marked private",
    "confidential": "marked confidential",
}
_FLAG = {
    "any": "any action",
    "call": "a call",
    "doNotForward": "do not forward",
    "followUp": "follow-up",
    "fyi": "your information",
    "forward": "forward",
    "noResponseNecessary": "no response necessary",
    "read": "read",
    "reply": "reply",
    "replyToAll": "reply to all",
    "review": "review",
}
"""Graph's followupFlag action values (messageActionFlag), as Graph writes them."""


def _predicates(predicates: Mapping[str, Any]) -> list[str]:
    """Each condition or exception in plain words, in the order of their keys, so that the words and
    what the approval covers are the same however Graph orders the keys (reviewer's review of wave
    B, low 7). A condition sent as false is stored as none (`action-facts.A57`), and `inbox_rules`
    refuses one, so a false value is not shown as words."""
    words: list[str] = []
    for key, value in sorted(predicates.items()):
        if key in _CONTAINS:
            words.append(f"{_CONTAINS[key]} {_either(_texts(value))}")
        elif key in _ADDRESSED:
            words.append(f"{_ADDRESSED[key]} {_either(_addresses(value))}")
        elif key in _TRUE:
            if value is not True:
                raise PromptNotBuilt(f"the condition {key} is not true")
            words.append(_TRUE[key])
        elif key == "importance":
            words.append(f"of {_enum(value, _IMPORTANCE)} importance")
        elif key == "sensitivity":
            words.append(_enum(value, _SENSITIVITY))
        elif key == "messageactionflag":
            words.append(f"flagged for {_enum(value, _FLAG)}")
        elif key == "withinsizerange":
            words.append(_size(value))
        else:
            raise PromptNotBuilt("a rule holds a condition the gate has no words for")
    return words


def _actions(actions: Mapping[str, Any], read: RulesRead) -> list[str]:
    """Each action in plain words, in the order of their keys, as for the conditions; an action
    that is false does nothing and is not shown, and the stop has its own line."""
    words: list[str] = []
    for key, value in sorted(actions.items()):
        match key:
            case "stopprocessingrules":
                _flag(value, key)
            case "markasread" | "delete" | "permanentdelete":
                if _flag(value, key):
                    words.append(
                        {
                            "markasread": "marks it as read",
                            "delete": "moves it to Deleted Items",
                            "permanentdelete": "deletes it for good, which cannot be got back",
                        }[key]
                    )
            case "assigncategories":
                words.append(f"gives it the categories {_both(_texts(value))}")
            case "movetofolder" | "copytofolder":
                verb = "moves" if key == "movetofolder" else "copies"
                words.append(f"{verb} it to the folder {_json(_folder(value, read))}")
            case "forwardto" | "forwardasattachmentto" | "redirectto":
                verb = {
                    "forwardto": "forwards it to",
                    "forwardasattachmentto": "forwards it as an attachment to",
                    "redirectto": "redirects it to",
                }[key]
                words.append(f"{verb} {_both(_addresses(value))}")
            case "markimportance":
                words.append(f"marks it as of {_enum(value, _IMPORTANCE)} importance")
            case _:
                raise PromptNotBuilt("a rule holds an action the gate has no words for")
    return words


def _flag(value: object, key: str) -> bool:
    if not isinstance(value, bool):
        raise PromptNotBuilt(f"the action {key} is not true or false")
    return value


def _texts(value: object) -> list[str]:
    """A non-empty list of text, each quoted as `prompts` quotes a name."""
    if not isinstance(value, list) or not value:
        raise PromptNotBuilt("a rule's list of text is empty or no list")
    held = cast("list[object]", value)
    if not all(isinstance(each, str) for each in held):
        raise PromptNotBuilt("a rule's list of text holds what is no text")
    return [_json(each) for each in held]


def _addresses(value: object) -> list[str]:
    """Each recipient's address in full and quoted, as `prompts` quotes a name, so that an address
    holding " and " or " or " is not read as two in the list it is joined into (reviewer's review of
    wave B, low 9). From a non-empty list of Graph's recipient, its keys read in any case: an
    `emailAddress` with an `address` and, where held, a `name`, and nothing else."""
    if not isinstance(value, list) or not value:
        raise PromptNotBuilt("a rule's list of recipients is empty or no list")
    found: list[str] = []
    for recipient in cast("list[object]", value):
        held = _object(recipient, "recipient")
        email = _object(held.get("emailaddress"), "address")
        address, name = email.get("address"), email.get("name")
        if (
            held.keys() != {"emailaddress"}
            or not email.keys() <= {"address", "name"}
            or not isinstance(address, str)
            or not address
            or (name is not None and not isinstance(name, str))
        ):
            raise PromptNotBuilt("a rule's recipient is not of Graph's form")
        found.append(_json(address))
    return found


def _folder(value: object, read: RulesRead) -> str:
    """The folder's name, from its read (inbox rules design, Order of steps, `change_rules`)."""
    if not isinstance(value, str) or value not in read.folders:
        raise PromptNotBuilt("a rule names a folder no read names")
    return read.folders[value]


def _enum(value: object, words: Mapping[str, str]) -> str:
    if not isinstance(value, str) or value not in words:
        raise PromptNotBuilt("a rule holds a value of a form the gate does not know")
    return words[value]


def _size(value: object) -> str:
    """Graph's sizeRange, in kilobytes: a minimum, a maximum or both, each a whole number."""
    held = _object(value, "size range")
    least, most = held.get("minimumsize"), held.get("maximumsize")
    if not held or not held.keys() <= {"minimumsize", "maximumsize"}:
        raise PromptNotBuilt("a rule's size range is not of Graph's form")
    for size in (least, most):
        if size is not None and (isinstance(size, bool) or not isinstance(size, int) or size < 0):
            raise PromptNotBuilt("a rule's size is not a number of kilobytes")
    if least is not None and most is not None:
        return f"of {least} KB to {most} KB in size"
    return f"of at least {least} KB in size" if most is None else f"of at most {most} KB in size"


def _joined(values: list[str], last: str) -> str:
    return values[0] if len(values) == 1 else f"{', '.join(values[:-1])} {last} {values[-1]}"


def _either(values: list[str]) -> str:
    """Values of which any one is enough, as Graph reads a list in one condition."""
    return _joined(values, "or")


def _both(values: list[str]) -> str:
    """Values each of which the action is carried out for."""
    return _joined(values, "and")

