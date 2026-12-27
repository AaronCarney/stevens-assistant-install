"""The sorting primitive that blocks a sender (Stevens project,
`docs/areas/assistant/areas/mail/areas/sorting/design/mail-sorting.md`; Mail 55, M14), through
Exchange, because no Graph call blocks a sender.

It builds its calls and hands each to `submit`; `writes` and the gate decide what waits for his
approval, and the gate builds the prompt.
"""

from __future__ import annotations

import json
from typing import Any

from stevens_assistant.calls import Asker, Call, Command, Route
from stevens_assistant.gate.prompts import blocked_entry_key, blocked_sender_form
from stevens_assistant.m365.errors import NoPermission, NotFoundOrInvalid, ProgramFailed
from stevens_assistant.mail.primitives import Submit
from stevens_assistant.writes import AlreadyDone, Done, Result

# R-362's message for Exchange refusing the cmdlet, as where his role assignment policy lacks
# MyBaseOptions (exchange-rbac.B8), which holds both junk cmdlets, so that the read is refused first.
_NOT_ALLOWED = (
    "Your organisation does not let you change your own junk mail settings; tell Aaron and he will"
    " look at it."
)


def sender_block(submit: Submit, sender: str, asked_by: Asker, *, mailbox: str) -> Result:
    """Adds `sender` to the blocked senders of `mailbox`, his own address. `sender` is one address
    (`name@domain.tld`) or one domain (`domain.tld` or `@domain.tld`, added without the `@`).

    It reads his junk settings first and, where they already block `sender` in any letter case,
    answers `AlreadyDone` with no change. Otherwise returns what `submit` returns, which may be a
    wait for his approval. Raises `NotFoundOrInvalid`, with no call made, for anything else, and
    `NoPermission` with R-362's words where Exchange refuses a call made at once. A change refused
    after he approved it is told by whoever carries out the held call, in the words `refusal` gives."""
    entry = _checked(sender)
    try:
        return _block(submit, entry, asked_by, mailbox)
    except NoPermission as error:
        raise refusal(error) from error


def refusal(error: NoPermission) -> NoPermission:
    """Exchange's refusal of a block, or of the read before it, in R-362's words, followed by the
    route's own."""
    told = NoPermission(f"{_NOT_ALLOWED}\n{error}")
    told.status = error.status
    return told


def _block(submit: Submit, entry: str, asked_by: Asker, mailbox: str) -> Result:
    inputs: dict[str, object] = {"Identity": mailbox}
    read = Command.of_inputs(Route.EXCHANGE, "Get-MailboxJunkEmailConfiguration", inputs)
    if blocked_entry_key(entry) in _blocked(submit(Call(read, asked_by))):
        return AlreadyDone(None)
    change = Command.of_inputs(
        Route.EXCHANGE,
        "Set-MailboxJunkEmailConfiguration",
        inputs | {"BlockedSendersAndDomains": {"Add": [entry]}},
    )
    # `submit` reads again, so that the prompt shows the list as it stands when it is opened.
    return submit(Call(change, asked_by, before=(read,)))


def _checked(sender: str) -> str:
    """`sender` as his list is to hold it, by the gate's test, so that the effect table and the
    prompt take the change as the block it is."""
    entry = sender.removeprefix("@")
    wanted = ("domain",) if sender.startswith("@") else ("address", "domain")
    if blocked_sender_form(entry) not in wanted:
        raise NotFoundOrInvalid(f"{sender!r} is not one address or domain")
    return entry


def _blocked(result: Result) -> set[str]:
    """What the read's answer says is blocked, casefolded and without a domain's `@`. Raises
    `ProgramFailed` where the answer is not one mailbox's junk settings."""
    if not isinstance(result, Done):  # A read is always made at once.
        raise TypeError(f"a read was answered with {type(result).__name__}")
    try:
        listing: Any = json.loads(result.answer)
    except (ValueError, RecursionError) as error:
        raise ProgramFailed("Exchange's answer is not his junk mail settings") from error
    match listing:
        case [{"BlockedSendersAndDomains": None}]:  # How Exchange may answer an empty list.
            return set()
        case [{"BlockedSendersAndDomains": [*held]}]:
            if all(isinstance(one, str) for one in held):
                return {blocked_entry_key(one) for one in held}
        case _:
            pass
    raise ProgramFailed("Exchange's answer is not his junk mail settings")
