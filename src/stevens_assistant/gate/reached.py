"""Whom a call reaches: each address it sends to, forwards to or grants access to, read from the
call itself (Stevens project, `docs/areas/approvals/design/gate.md`; deciding R-181, R-182). The
gate tests a calendar call's recipients by it before a setting approves the call, and the group's
prompt shows every address a group reaches by it (many-items R-208)."""

from __future__ import annotations

import json
import re
from typing import cast

from stevens_assistant.calls import Call, Command, Effect, Route
from stevens_assistant.gate.prompts import (
    PromptNotBuilt,
    calendar_arguments,
    keys_by_case,
    reads_the_named_event,
    removed_attachment,
    replies_options,
    without_his_zone,
)

CALENDAR = frozenset(
    {
        Effect.MEETING,
        Effect.ANSWERING,
        Effect.DELETING_AN_EVENT,
        Effect.SHARING_HIS_CALENDAR,
    }
)
"""The gated effects whose recipients are read from the call itself: it carries no `content`."""

_HIS_OWN = frozenset({"isreminderon", "reminderminutesbeforestart", "categories"})
"""The body keys, casefolded, of an event's fields that send no update when changed alone
(`action-facts.A32`)."""


class Untold(ValueError):
    """A call does not say whom it reaches, or forwards an event that may have no one else on it, so
    no setting approves it and no group's prompt shows it."""


def removes_access(call: Call) -> bool:
    """Whether a calendar share call takes access away and so grants none."""
    if call.command.name == "delete-my-calendar-permission":
        return True
    return (
        call.command.name == "update-my-calendar-permission"
        and _value(call.command.inputs().get("body"), "role") == "none"
    )


_ADDRESS_PART = r"[!#-+\--:=?A-~]+"
"""Printable ASCII with no space, control character, `,`, `;`, `<`, `>`, `"` or `@`, so that no
lookalike of a separator, blank or quote from beyond ASCII passes as part of an address."""
_ONE_ADDRESS = re.compile(rf"{_ADDRESS_PART}@{_ADDRESS_PART}")


def _one_address_each[Addresses: (tuple[str, ...], set[str])](addresses: Addresses) -> Addresses:
    """`addresses`, each of them one address. Raises `Untold` for any other text: the prompt writes
    an address's marks after it, and takes its domain from its end, so text that holds its own
    marks or two addresses would be shown as what it is not."""
    if not all(map(_ONE_ADDRESS.fullmatch, addresses)):
        raise Untold
    return addresses


def addresses_reached(call: Call, effect: Effect) -> tuple[str, ...]:
    """Each address a call sends to, invites, forwards to or gives access to, for the group's prompt
    (many-items R-208): a message's recipients in their order, and otherwise, sorted, whom a
    calendar call or a change to an event reaches as `calendar_reached` finds it, the forwarding
    address his mailbox is given, and the addresses a mail rule forwards or redirects to. Raises
    `Untold` where the call does not say, and for any other call of unknown effect, which may send
    or grant to anyone; a call of any other effect reaches no one. Raises `PromptNotBuilt` for
    automatic replies set to go outside his organisation. Every address returned is one address
    (`_one_address_each`)."""
    return _one_address_each(_reached(call, effect))


def _reached(call: Call, effect: Effect) -> tuple[str, ...]:
    """`addresses_reached` before its check of each address."""
    content = call.content
    if effect is Effect.SENDING and content is not None:
        return (*content.to, *content.cc, *content.bcc)
    command = without_his_zone(call.command)
    if command is None:
        raise Untold
    # Moving, disabling or deleting a rule that stops processing lets a later one forward mail it
    # never saw. An update that sends `actions` is refused too: Graph's PATCH replaces `actions`
    # whole (Stevens project, docs/reference/microsoft/action-facts.json A54), so one sent without
    # `stopProcessingRules` lets later forwarding rules see mail they never saw.
    if (command.route, command.name) in _CHANGES_A_RULE:
        raise Untold
    if effect in CALENDAR or effect is Effect.CHANGING_AN_EVENT:
        return tuple(sorted(calendar_reached(call, effect)))
    if effect is Effect.SETTING_REPLIES_OR_FORWARDING:
        return _forwarded_to(command)
    if (command.route, command.name) == (Route.SOFTERIA, "create-mail-rule") and effect in (
        Effect.CHANGING_HOW_MAIL_IS_SORTED,
        Effect.UNKNOWN,
    ):
        return tuple(sorted(_rule_forwards(command)))
    if effect is Effect.UNKNOWN and not _moves_a_message(command):
        raise Untold
    return ()


_FORWARDING_KEYS = frozenset({"ForwardingSmtpAddress", "DeliverToMailboxAndForward"})
"""The parameters of `Set-Mailbox` the effect table takes as setting his forwarding
(`writes.effects._FORWARDING`)."""


def _forwarded_to(command: Command) -> tuple[str, ...]:
    """Whom setting his automatic replies or forwarding reaches. Automatic replies go to whoever
    writes to him, whom no address names; `Set-Mailbox`'s forwarding goes to the one address it
    gives, and turning it off to no one. Raises `Untold` where the address cannot be read, or the
    call keeps a forwarding address it does not name, such as `DeliverToMailboxAndForward` alone,
    and `PromptNotBuilt` for automatic replies with `--external all` or `contacts`, or with no
    `--external` unless `--clear` turns them off, since mgraphctl then takes `all` (G47)."""
    match (command.route, command.name):
        case (Route.MGRAPHCTL, "mailbox oof set"):
            # Read as the call's own prompt reads them, so a message's text is not an option.
            given = replies_options(command)
            external = given.get("--external")
            if external in ("all", "contacts") or (external is None and "--clear" not in given):
                # No line could be marked outside for them, since no address names them.
                raise PromptNotBuilt(
                    "automatic replies that go outside your organisation are not put on a group"
                )
            return ()
        case (Route.EXCHANGE, "Set-Mailbox"):
            inputs = command.inputs()
            if not inputs.keys() - {"Identity"} <= _FORWARDING_KEYS:
                raise Untold
            if "ForwardingSmtpAddress" not in inputs:
                raise Untold
            value = inputs["ForwardingSmtpAddress"]
            if value is None or value == "":
                return ()
            if not isinstance(value, str):
                raise Untold
            return (value[5:] if value[:5].casefold() == "smtp:" else value,)
        case _:
            raise Untold


_CHANGES_A_RULE = frozenset(
    {(Route.SOFTERIA, "update-mail-rule"), (Route.SOFTERIA, "delete-mail-rule")}
)
"""The changes to a rule he has, whose reach cannot be read from the call."""
_RULE_SENDS = ("forwardTo", "forwardAsAttachmentTo", "redirectTo")
"""The actions of a mail rule that send each message on, each a list of Graph's recipients."""


def _rule_forwards(command: Command) -> set[str]:
    """The addresses a new mail rule's actions forward or redirect to, its keys read in any case
    (softeria.F79); none for a rule with no actions. Raises `Untold` where they cannot be read."""
    body = command.inputs().get("body")
    if not isinstance(body, dict):
        raise Untold
    fields = cast("dict[str, object]", body)
    known = keys_by_case(fields)
    if known is None:
        raise Untold
    if "actions" not in known or fields[known["actions"]] is None:
        return set()
    actions = fields[known["actions"]]
    if not isinstance(actions, dict):
        raise Untold
    listed = cast("dict[str, object]", actions)
    named = keys_by_case(listed)
    if named is None:
        raise Untold
    reached: set[str] = set()
    for action in _RULE_SENDS:
        if action.casefold() in named:
            reached |= _addresses(listed[named[action.casefold()]])
    return reached


_MOVES_A_MESSAGE = re.compile(r"/me/messages/[A-Za-z0-9_=-]+/(move|copy)")

_IMMUTABLE_ID = ("--header", 'Prefer: IdType="ImmutableId"')
"""The header as `mail.primitives.send_call` gives it."""


def _moves_a_message(command: Command) -> bool:
    """Whether `command` is mgraphctl's `api` move or copy of one message to a folder, with nothing
    but the folder in its body, with or without the header that asks for immutable IDs: it reaches
    no one, though the effect table has no row for it."""
    # A `writes.effects` row for moving a message is the lasting home, settled in the E8.3 plan.
    if (command.route, command.name) != (Route.MGRAPHCTL, "api"):
        return False
    arguments = command.arguments
    for at in range(len(arguments) - 2):  # Before the last argument, which must be `--json`.
        # After `--body`, `--header` would be the body's value and not an option.
        if arguments[at : at + 2] == _IMMUTABLE_ID and arguments[at - 1 : at] != ("--body",):
            arguments = arguments[:at] + arguments[at + 2 :]
            break
    match arguments:
        case ("POST", str(path), "--body", str(text), "--json"):
            if not _MOVES_A_MESSAGE.fullmatch(path):
                return False
            try:
                body = json.loads(text)
            except (ValueError, RecursionError):
                return False
            return (
                isinstance(body, dict)
                and list(cast("dict[str, object]", body)) == ["destinationId"]
                and isinstance(cast("dict[str, object]", body)["destinationId"], str)
            )
        case _:
            return False


def moves_one_message(command: Command) -> bool:
    """Whether `command` is a move of one message to a folder, and not a copy of one."""
    return _moves_a_message(command) and command.arguments[1].endswith("/move")


def calendar_reached(call: Call, effect: Effect) -> set[str]:
    """Each address a calendar call, or a change to an event, sends a message to or grants access
    to: those the command names and, where the call sends the event's people a message, those on
    the event as read. Raises `Untold` where the call does not say, or names by other than one
    address (`_one_address_each`)."""
    return _one_address_each(_calendar_reached(call, effect))


def _calendar_reached(call: Call, effect: Effect) -> set[str]:
    command = call.command
    if effect is Effect.SHARING_HIS_CALENDAR:
        return set() if removes_access(call) else _grantee(call)
    match (command.route, command.name):
        case (Route.MGRAPHCTL, "calendar create"):
            return _options_people(command.arguments)
        case (Route.SOFTERIA, "create-calendar-event"):
            return _listed_people(command, "attendees")
        case (Route.SOFTERIA, "forward-calendar-event"):
            forwarded = _listed_people(command, "ToRecipients")
            if not forwarded:  # A forward sends, so it goes to someone.
                raise Untold
            return forwarded
        case (Route.MGRAPHCTL, "calendar update"):
            named = _options_people(command.arguments)
        case (Route.SOFTERIA, "update-calendar-event"):
            named = _listed_people(command, "attendees")
        case _:
            named: set[str] = set()
    if _sends_nothing(command):
        return named
    # Those a new list leaves out too: each is sent a cancellation (events spec R-381).
    return named | _on_event(call)


def _sends_nothing(command: Command) -> bool:
    """Whether the command shows that a calendar call sends the event's people no message.
    `Call.event` is not asked, because it is in neither the digest nor the command. Every command
    not listed here, a deletion and a cancellation among them, is taken to send."""
    match (command.route, command.name):
        case (Route.MGRAPHCTL, "calendar respond"):
            options = _options(command.arguments)
            given = {option for option, _ in options}
            sending = [option for option, _ in options if option in ("--send", "--no-send")]
            # Graph takes a proposed time only with the answer sent (`actions.C18`); `action-facts.A33`
            # sources only a decline's comment as unsent with `--no-send`. The last switch holds.
            return (
                sending[-1:] == ["--no-send"]
                and not given & {"--propose-start", "--propose-end"}
                and (
                    "--comment" not in given
                    # The answer is the second positional, lowercased; the first is the event's ID.
                    or [word.lower() for word in _positionals(command.arguments)[1:2]]
                    == ["decline"]
                )
            )
        case (Route.SOFTERIA, "update-calendar-event"):
            body = command.inputs().get("body")
            if not isinstance(body, dict) or not body:
                return False
            known = keys_by_case(cast("dict[str, object]", body))
            return known is not None and known.keys() <= _HIS_OWN
        case (Route.SOFTERIA, "add-calendar-event-attachment"):
            return True  # `action-facts.A61`.
        case (Route.MGRAPHCTL, "api"):
            return removed_attachment(command) is not None  # C24, `action-facts.A61`.
        case _:
            return False


def _options_people(arguments: tuple[str, ...]) -> set[str]:
    """The `--attendees` and `--optional` of `calendar create` or `calendar update`."""
    return {
        value for option, value in _options(arguments) if option in ("--attendees", "--optional")
    }


def _options(arguments: tuple[str, ...]) -> list[tuple[str, str]]:
    """Each option of `calendar create`, `update` or `respond` with its value, empty for one with
    none, as `calendar_arguments` reads them for the call's prompt."""
    # A `--` that ends the options for click never gets here, nor to `_positionals`: through
    # `_read` and `_words`, `writes.effects._of_calendar_create`, `_of_calendar_update` and
    # `_of_calendar_respond` make such a call `Effect.UNKNOWN`, which has no row, so
    # `_approving_setting` returns before reading the command. A `--` given as an option's value
    # is that value here, as for click.
    return [(option, value or "") for _, option, value in calendar_arguments(arguments) if option]


def _positionals(arguments: tuple[str, ...]) -> list[str]:
    """The arguments that are neither an option nor an option's value."""
    return [argument for argument, option, _ in calendar_arguments(arguments) if not option]


def _listed_people(command: Command, key: str) -> set[str]:
    """The addresses softeria's body lists under `key`, in any case (softeria.F79); none where it
    has no such key."""
    body = command.inputs().get("body")
    known = keys_by_case(cast("dict[str, object]", body)) if isinstance(body, dict) else None
    if known is None:
        raise Untold
    name = known.get(key.casefold())
    return set() if name is None else _addresses(cast("dict[str, object]", body)[name])


def _on_event(call: Call) -> set[str]:
    """The other people on the event as `submit` read it: its attendees where he organises it, and
    on an invitation its organiser, whom an answer or a decline goes to. A read of another event
    than the call names says nothing of them (meta's review of ce7d4ae)."""
    if not reads_the_named_event(call):
        raise Untold
    event = _read_of(call)
    organises = _value(event, "isOrganizer")
    if organises is True:
        return _addresses(_value(event, "attendees"))
    if organises is False:
        return _addresses([_value(event, "organizer")])
    raise Untold


def _grantee(call: Call) -> set[str]:
    """Whom a share or a change of access gives access to: the share's body names them, and a change
    names the share alone, whose holder the list read before it gives. His organisation's share has
    no address."""
    inputs = call.command.inputs()
    if call.command.name == "create-my-calendar-permission":
        return _addresses([inputs.get("body")])
    listed = _value(_read_of(call), "value")
    if isinstance(listed, list):
        for share in cast("list[object]", listed):
            if _value(share, "id") == inputs.get("calendarPermissionId"):
                holder = _value(share, "emailAddress")
                address = (
                    cast("dict[str, object]", holder).get("address")
                    if isinstance(holder, dict)
                    else None
                )
                return {address} if isinstance(address, str) and address else set()
    raise Untold


def _read_of(call: Call) -> object:
    read = call.sole_read()
    if read is None:
        raise Untold
    try:
        return json.loads(read)
    except (ValueError, RecursionError) as error:
        raise Untold from error


def _addresses(listed: object) -> set[str]:
    """The address of each of Graph's attendees or recipients."""
    if not isinstance(listed, list):
        raise Untold
    addresses: set[str] = set()
    for entry in cast("list[object]", listed):
        address = _value(_value(entry, "emailAddress"), "address")
        if not isinstance(address, str):
            raise Untold
        addresses.add(address)
    return addresses


def _value(holder: object, key: str) -> object:
    """The value of `key`, in any case, in a JSON object."""
    if isinstance(holder, dict):
        fields = cast("dict[str, object]", holder)
        known = keys_by_case(fields)
        if known is not None and key.casefold() in known:
            return fields[known[key.casefold()]]
    raise Untold
