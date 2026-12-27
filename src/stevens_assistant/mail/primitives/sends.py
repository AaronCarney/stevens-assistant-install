"""The send primitives (Stevens project,
`docs/areas/assistant/areas/mail/areas/writing/design/mail-writing.md`, "Interface", "Pieces",
"Reasons on the line" and "Order of steps"; `docs/design/sends.md`, Order of steps): Mail 42, 44 to
46 and 50. Mail 41's `draft_send` is in `mail.primitives`, Mail 37's `draft_delete` in
`mail.primitives.drafts`, and the operation `draft_then_send` in `mail.operations`.

Every send is created as a draft from JSON through mgraphctl's `api`, read back, then sent through
`api`, because only `api` carries `Prefer: IdType="ImmutableId"` and the product's headers
(`mgraphctl.G5`, `softeria.F4`; mail CH-41). `writes` adds the product's mark to the create, reads
the draft again just before `/send` and reads the sent copy after it, so no primitive here does.
Each hands its calls to `submit` and returns what `submit` returns for the last one it makes: done,
waiting for his approval, or already done. A send repeated under the same request after its draft
went is already done. `prepared` is the number of the prepared entry the send
carries out, as for `draft_send`. Whether the work runs under a setting is `asked_by.setting_run`.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Literal
from zoneinfo import ZoneInfo

from stevens_assistant.calls import Asker, Call, Command, Message, Route
from stevens_assistant.gate import PromptNotBuilt, RepeatRefused
from stevens_assistant.m365.errors import M365Error, NotFoundOrInvalid
from stevens_assistant.mail.primitives import Submit, draft_made, draft_send_call
from stevens_assistant.mail.primitives.drafts import Rewrite, plain_or_deleted
from stevens_assistant.writes import AlreadyDone, Done, DraftNotRead, Result
from stevens_assistant.writes.effects import ZONE, is_graph_id
from stevens_assistant.writes.messages import SEND_TIME, draft_in, read_draft

_IMMUTABLE_IDS = 'Prefer: IdType="ImmutableId"'
_SUPPRESS_AUTO_RESPONSES = "Integer 0x3FDF"
"""PR_AUTO_RESPONSE_SUPPRESS, which puts `X-Auto-Response-Suppress: All` on the sent message
(`action-facts.A12`, T69)."""


_AFTER_THE_CREATE = "raised after the create, whose draft is in his Drafts"
"""The note put on an error of the product's raised by a step after the create, so that the
caller, catching the error as it is, can tell him where the draft is (reviewer's medium 7 on
E4.3b)."""


def after_the_create(error: BaseException) -> bool:
    """Whether `error` was raised by a step after a send's create had made its draft: the read back
    of that draft or its send."""
    return _AFTER_THE_CREATE in getattr(error, "__notes__", ())



def message_send(
    submit: Submit,
    message: Message,
    asked_by: Asker,
    *,
    importance: Literal["low", "normal", "high"] = "normal",
    prepared: int | None = None,
) -> Result:
    """Mail 42: a new message, created as a draft with the product's mark, read back and sent once
    he approves it. `message` is as `draft_create` takes it."""
    return _create_then_send(
        submit, message_send_call(message, asked_by, importance=importance), prepared
    )


def message_send_call(
    message: Message,
    asked_by: Asker,
    *,
    importance: Literal["low", "normal", "high"] = "normal",
) -> Call:
    """The create of a new message's draft, `POST /me/messages` with the message as JSON. Its
    content is the message as it will stand. Raises `NotFoundOrInvalid` for recipients no draft
    can take, and `ValueError` for what this create does not write."""
    return _new_message_call(message, asked_by, importance, send_at=None)


def reply(
    submit: Submit,
    message: str,
    text: str,
    asked_by: Asker,
    *,
    cc: Sequence[str] = (),
    bcc: Sequence[str] = (),
    prepared: int | None = None,
) -> Result:
    """Mail 44: a reply with `text` to the message with the ID `message`, addressed as R-343 sets
    and copied to `cc` and `bcc`, sent once he approves it."""
    call = reply_call(message, text, asked_by, cc=cc, bcc=bcc)
    return _create_then_send(submit, call, prepared, rewrite=Rewrite(text, message, "reply"))


def reply_call(
    message: str, text: str, asked_by: Asker, *, cc: Sequence[str] = (), bcc: Sequence[str] = ()
) -> Call:
    """The create of the reply's draft, `createReply`. Graph addresses it to the reply-to address
    where the message names one and to the sender otherwise, and quotes the message
    (`action-facts.A15`), so no To is set here (writing design, "When a step fails"). Graph copies
    no one, so `cc` and `bcc` are added inside `message`. Raises `NotFoundOrInvalid` for a copy
    that is not one address."""
    return _reply_or_forward_call("createReply", message, text, (), cc, bcc, asked_by)


def reply_all(
    submit: Submit,
    message: str,
    text: str,
    asked_by: Asker,
    *,
    cc: Sequence[str] = (),
    bcc: Sequence[str] = (),
    prepared: int | None = None,
) -> Result:
    """Mail 45: as `reply`, to everyone on the message but him (R-344)."""
    call = reply_all_call(message, text, asked_by, cc=cc, bcc=bcc)
    return _create_then_send(submit, call, prepared, rewrite=Rewrite(text, message, "reply-all"))


def reply_all_call(
    message: str, text: str, asked_by: Asker, *, cc: Sequence[str] = (), bcc: Sequence[str] = ()
) -> Call:
    """The create of the reply to all's draft, `createReplyAll`, which leaves him out of To and Cc
    (`action-facts.A16`). Graph copies no one blind, so `bcc` is added inside `message`. Raises
    `NotFoundOrInvalid` for any `cc`, because a Cc inside `message` would stand in place of the Cc
    Graph copies from the message, and those people would not be reached (R-344)."""
    if cc:
        raise NotFoundOrInvalid("a reply to all cannot add a copy: it would drop the message's own")
    return _reply_or_forward_call("createReplyAll", message, text, (), (), bcc, asked_by)


def forward(
    submit: Submit,
    message: str,
    text: str,
    to: Sequence[str],
    asked_by: Asker,
    *,
    cc: Sequence[str] = (),
    bcc: Sequence[str] = (),
    prepared: int | None = None,
) -> Result:
    """Mail 46: a forward of the message with the ID `message` to `to`, copied to `cc` and `bcc`,
    with its attachments (R-345), sent once he approves it."""
    call = forward_call(message, text, to, asked_by, cc=cc, bcc=bcc)
    return _create_then_send(submit, call, prepared, rewrite=Rewrite(text, message, "forward"))


def forward_call(
    message: str,
    text: str,
    to: Sequence[str],
    asked_by: Asker,
    *,
    cc: Sequence[str] = (),
    bcc: Sequence[str] = (),
) -> Call:
    """The create of the forward's draft, `createForward`, with its To beside `message` and its
    copies inside it. Graph carries the message's files into it (`action-facts.A17`), so none is
    added here. Raises `NotFoundOrInvalid` for no recipient, for one that is not one address, and
    for recipients given as one string, whose letters would each be taken for an address."""
    if isinstance(to, str) or not to:
        raise NotFoundOrInvalid("a forward needs a sequence of at least one recipient")
    _check_addresses(*to)
    return _reply_or_forward_call("createForward", message, text, tuple(to), cc, bcc, asked_by)


def send_later(
    submit: Submit,
    message: Message,
    asked_by: Asker,
    at: datetime,
    *,
    zone: ZoneInfo,
    importance: Literal["low", "normal", "high"] = "normal",
    prepared: int | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Result:
    """Mail 50: as `message_send`, handed to Exchange to send at `at`, which carries its offset and
    must be later than `clock` reads. `zone` is his mailbox's, from `mailbox_zone`, which the caller
    gives because a mail primitive ranks below `other.operations` (`.importlinter`)."""
    call = send_later_call(message, asked_by, at, zone=zone, importance=importance, clock=clock)
    return _create_then_send(submit, call, prepared, zone=zone)


def send_later_call(
    message: Message,
    asked_by: Asker,
    at: datetime,
    *,
    zone: ZoneInfo,
    importance: Literal["low", "normal", "high"] = "normal",
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Call:
    """As `message_send_call`, with the deferred send time `SystemTime 0x3FEF` set in the same
    body, in UTC (`actions.Mail 50`, `action-facts.A10`): Exchange holds the draft in Drafts and
    sends it then, so nothing on his laptop has to run. Raises `ValueError` for a time without its
    offset, which could be read in more than one zone, and `NotFoundOrInvalid` for a time not
    later than `clock` reads, because Graph would send the message at once.

    The create names `zone` as mgraphctl's root option `--tz`, as the calendar calls name theirs,
    and so does the send (`draft_send_call`), so that the prompt shows the send time in his zone
    (R-210, R-412) and the digest covers the zone with the command; `api` sends nothing for it
    (`mgraphctl.G28`). Not a field of `Message`, because `writes` replaces the send's content with
    the draft read again just before `/send`, which holds no zone. Raises `ValueError` for a zone
    with no IANA name for `--tz` to carry."""
    # The stubs type `key` as text, but a zone loaded from a file has None.
    if not ZONE.fullmatch(zone.key or ""):
        raise ValueError("the zone to show the send time in has no IANA name")
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("the time to send must carry its offset")
    if at <= clock():
        raise NotFoundOrInvalid("the time to send is not later than now")
    send_at = at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    create = _new_message_call(message, asked_by, importance, send_at=send_at)
    return _in_zone(create, zone.key)


# The steps every send shares


def _create_then_send(
    submit: Submit,
    create: Call,
    prepared: int | None,
    *,
    zone: ZoneInfo | None = None,
    rewrite: Rewrite | None = None,
) -> Result:
    """The create, then, once it is done, the read back of the draft it made and the send of that
    draft (`docs/design/sends.md`, Order of steps, steps 1 to 3); `writes` adds the mark to the
    create and makes step 4. For a reply or forward, `rewrite` holds his words, and the draft Graph
    made is written as plain text with them between the read and the send, and read back again, so
    that the send's approval matches the body written (`drafts.plain_rewrite`; writing design,
    "Order of steps"). Where that fails, nothing is sent: `drafts.plain_or_deleted` asks for the
    draft's delete and raises. A create held for his approval is returned as it is, and so is what a
    dry run's `submit` answers, because nothing can be read back before the draft exists (E4.3,
    Architecture notes).

    Where the create was done before and its draft reads back as no draft, the draft has gone,
    by an earlier run of this send or by his hand, and the send is already done. An error of the
    product's in a step after the create is raised as it is, with a note `after_the_create` finds
    where this create made the draft. One found done before made it on an earlier try, and it may
    have been sent since, so its error carries no note (reviewer's round-2 review of E4.3b,
    low 6)."""
    made = submit(create)
    if not isinstance(made, Done | AlreadyDone):
        return made
    draft = draft_made(made)
    try:
        try:
            read = submit(read_draft(draft.item, create.asked_by))
        except NotFoundOrInvalid as refused:  # Nothing showed the draft (round-3 low 2).
            raise DraftNotRead.of(refused) from refused
        if isinstance(made, AlreadyDone) and isinstance(read, Done) and _no_draft(read.answer):
            return AlreadyDone(None)
    except (M365Error, PromptNotBuilt, RepeatRefused) as error:
        if isinstance(made, Done):
            error.add_note(_AFTER_THE_CREATE)
        raise
    # An item that reads as no draft is not written: the send below refuses it, as sent already.
    # The rewrite is outside the note's reach: its failure says itself whether the draft is HTML,
    # deleted or waiting on his answer to its delete (`drafts.plain_or_deleted`).
    if rewrite is not None and isinstance(read, Done) and not _no_draft(read.answer):
        read = plain_or_deleted(submit, draft.item, rewrite, create.asked_by, read=read)
    try:
        # The read is made once: the call is built from its answer, which this `submit` gives again.
        send = draft_send_call(
            lambda _: read, draft.item, create.asked_by, prepared=prepared, zone=zone
        )
        if rewrite is not None:  # For the message's unverified mark on the prompt (arrivals R-120).
            send = replace(send, made_from=rewrite.message)
        return submit(send)
    except (M365Error, PromptNotBuilt, RepeatRefused) as error:
        if isinstance(made, Done):
            error.add_note(_AFTER_THE_CREATE)
        raise


def _in_zone(call: Call, zone: str) -> Call:
    """`call` with `--tz <zone>` before its subcommand, the one place mgraphctl takes it."""
    arguments = ("--tz", zone, *call.command.arguments)
    return replace(call, command=replace(call.command, arguments=arguments))


def _no_draft(answer: str) -> bool:
    """Whether the message a draft's read answered with is no longer a draft. An item that cannot
    be read at all raises from the read itself, so it is never taken for a sent one."""
    try:
        draft_in(answer)
    except NotFoundOrInvalid:
        return True
    return False


def _new_message_call(
    message: Message,
    asked_by: Asker,
    importance: Literal["low", "normal", "high"],
    *,
    send_at: str | None,
) -> Call:
    """Mail 42's and Mail 50's create. No `from`, because signed in as him the sender is him
    (assistant CH-5); plain text only, until Q-36 settles HTML (R-431)."""
    if message.quoted or message.attachments:
        raise ValueError("a new message carries only its text; files are Mail 43's")
    if message.reply_to or message.sender is not None:
        raise ValueError("no send sets the reply-to address or the sender")
    if message.body_type != "text":
        raise ValueError("a new message is plain text until Q-36 settles HTML")
    if message.send_at is not None:
        raise ValueError("a message that goes later is send_later's")
    if message.importance not in ("normal", importance):
        raise ValueError("the message's importance is not the one it is written with")
    if not message.to:
        raise NotFoundOrInvalid("a message needs at least one recipient")
    _check_addresses(*message.to, *message.cc, *message.bcc)
    body: dict[str, object] = {
        "subject": message.subject,
        "body": {"contentType": "text", "content": message.text},
        "toRecipients": _recipients(message.to),
        "ccRecipients": _recipients(message.cc),
        "bccRecipients": _recipients(message.bcc),
        "importance": importance,
    }
    properties = _properties(asked_by, send_at)
    if properties:
        body["singleValueExtendedProperties"] = properties
    content = replace(message, importance=importance, send_at=send_at)
    return _api_create("/me/messages", body, asked_by, content)


def _reply_or_forward_call(
    create: str,
    message: str,
    text: str,
    to: tuple[str, ...],
    cc: Sequence[str],
    bcc: Sequence[str],
    asked_by: Asker,
) -> Call:
    """Mail 44's to 46's create, `POST /me/messages/{id}/<create>`, with an empty `comment`, so that
    Graph still adds the quoted part: his words are written after it, with that part, as plain text
    (`drafts.plain_rewrite`), so that none of them is ever in an HTML draft (Q-36). The body's
    `message` holds the copies and R-203's property, and `writes` adds the mark inside it; a
    forward's To stays beside it. Raises `NotFoundOrInvalid` where `message` cannot be a message's
    ID, and for a copy that is not one address, or copies given as one string. The call's content
    holds only what he gave, because Graph picks the subject, the quoted text and a reply's To as
    it makes the draft; it holds his words, so that two sends with other words under one request
    are two creates; the send holds the draft as read back."""
    if not is_graph_id(message):
        raise NotFoundOrInvalid("this is not the ID of a message")
    if isinstance(cc, str) or isinstance(bcc, str):
        raise NotFoundOrInvalid("copies are given as a sequence of addresses")
    _check_addresses(*cc, *bcc)
    body: dict[str, object] = {"comment": ""}
    if to:
        body["toRecipients"] = _recipients(to)
    inside: dict[str, object] = {}
    if cc:
        inside["ccRecipients"] = _recipients(cc)
    if bcc:
        inside["bccRecipients"] = _recipients(bcc)
    properties = _properties(asked_by, None)
    if properties:
        inside["singleValueExtendedProperties"] = properties
    if inside:
        body["message"] = inside
    content = Message(to=to, subject="", text=text, cc=tuple(cc), bcc=tuple(bcc))
    return _api_create(f"/me/messages/{message}/{create}", body, asked_by, content)


def _properties(asked_by: Asker, send_at: str | None) -> list[dict[str, str]]:
    """The message properties a create sets: R-203's header under a setting, by the property behind
    it, because Graph drops the header itself in sending (`docs/design/writes.md`, Pieces, "The
    product's mark and R-203's header"); and the time of a later send (`action-facts.A10`)."""
    properties: list[dict[str, str]] = []
    if asked_by.setting_run is not None:
        properties.append({"id": _SUPPRESS_AUTO_RESPONSES, "value": "-1"})
    if send_at is not None:
        properties.append({"id": SEND_TIME, "value": send_at})
    return properties


def _api_create(path: str, body: dict[str, object], asked_by: Asker, content: Message) -> Call:
    """A draft created from JSON through `api`, asking for immutable IDs, so that the draft keeps
    its ID from Drafts to Sent Items (`mgraphctl.G5`, `mgraphctl.G28`). The call names no item, so
    that an answer without an ID cannot be taken to name another message as the new draft. The text
    is in `--body`, because `api` takes its body there and `writes` adds the mark to it."""
    arguments = (
        *("POST", path),
        *("--body", json.dumps(body)),
        *("--header", _IMMUTABLE_IDS, "--json"),
    )
    return Call(Command(Route.MGRAPHCTL, "api", arguments), asked_by, content=content)


def _check_addresses(*addresses: str) -> None:
    """Each address must be one: not blank, not padded and with no comma."""
    for address in addresses:
        if not address or address != address.strip() or "," in address:
            raise NotFoundOrInvalid(f"{address!r} is not one address")


def _recipients(addresses: Sequence[str]) -> list[dict[str, object]]:
    return [{"emailAddress": {"address": address}} for address in addresses]
