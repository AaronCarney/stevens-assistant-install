"""The draft primitives (Stevens project,
`docs/areas/assistant/areas/mail/areas/writing/design/mail-writing.md`, "Interface", "Pieces" and
"Reasons on the line"): Mail 36, 37, 17, 47 and 62. Each has a function that builds its `Call`, with the
program and command its row gives, and the primitive hands that call to `submit`. None sends
anything, and none decides whether he is asked, which `writes` and `gate` do.
"""

from __future__ import annotations

import html
import json
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal, Never, cast
from zoneinfo import ZoneInfo

from stevens_assistant.arrivals import HiddenTextUnchecked, read_visible_html, visible_text
from stevens_assistant.calls import Asker, Call, Command, ItemVersion, Message, ReadText, Route
from stevens_assistant.gate import Waiting
from stevens_assistant.m365.errors import NotFoundOrInvalid, OutcomeUnknown, ProgramFailed
from stevens_assistant.mail.primitives import Submit
from stevens_assistant.records import ItemShown, ShownKind, Work
from stevens_assistant.writes import AlreadyDone, Done, Result
from stevens_assistant.writes.effects import ZONE, is_graph_id, move_command
from stevens_assistant.writes.messages import Draft, draft_in, read_draft
from stevens_assistant.writes.from_others import texts_read, unmarked, unmarked_before

# Mail 36, a change to a draft


def draft_update(
    submit: Submit,
    draft: str,
    asked_by: Asker,
    *,
    subject: str | None = None,
    text: str | None = None,
    to: Sequence[str] | None = None,
    cc: Sequence[str] | None = None,
    bcc: Sequence[str] | None = None,
    zone: ZoneInfo | None = None,
) -> Result:
    """Changes what is given of the draft with the ID `draft` and leaves the rest; `text` is plain
    text. Raises `NotFoundOrInvalid` where the message the change answers with is no longer a
    draft: it was sent between the read and the change, which softeria cannot tie to the version
    read (it takes no `If-Match`), so the change may be on the sent message. A change held for his
    approval is not checked here but by `writes`, which refuses it where the draft has gone by the
    time it comes back, and takes its content again from the draft as it then stands."""
    result = submit(
        draft_update_call(
            submit,
            draft,
            asked_by,
            subject=subject,
            text=text,
            to=to,
            cc=cc,
            bcc=bcc,
            zone=zone,
        )
    )
    if isinstance(result, Done) and _answers_a_sent_message(result.answer):
        raise NotFoundOrInvalid(
            "the draft was sent before the change reached it; the change may be on the sent message"
        )
    return result


def _answers_a_sent_message(answer: str) -> bool:
    try:
        message: object = json.loads(answer)
    except (ValueError, RecursionError):
        return False
    return isinstance(message, dict) and cast(dict[str, object], message).get("isDraft") is False


def draft_update_call(
    submit: Submit,
    draft: str,
    asked_by: Asker,
    *,
    subject: str | None = None,
    text: str | None = None,
    to: Sequence[str] | None = None,
    cc: Sequence[str] | None = None,
    bcc: Sequence[str] | None = None,
    zone: ZoneInfo | None = None,
) -> Call:
    """It reads the draft through `submit`, and its content is the draft as it will stand. An
    empty sequence of recipients removes them; None leaves them as they are. `zone` is as
    `_shown_in` takes it."""
    _check_change(subject, text, to, cc, bcc)
    shown_in = _shown_in(zone)
    answer = _read(submit, read_draft(draft, asked_by))
    call = _change(draft, draft_in(answer), asked_by, subject, text, to, cc, bcc)
    # The read goes on the call, so that `writes` knows a change it makes at once was of a draft.
    return replace(call, zone=shown_in, read=(answer,))


def _check_change(
    subject: str | None,
    text: str | None,
    to: Sequence[str] | None,
    cc: Sequence[str] | None,
    bcc: Sequence[str] | None,
) -> None:
    """What `draft_update` and `message_change` refuse before any call."""
    if all(part is None for part in (subject, text, to, cc, bcc)):
        raise NotFoundOrInvalid("there is nothing to change")
    _check_addresses(*(to or ()), *(cc or ()), *(bcc or ()))


def _change(
    message: str,
    read: Draft,
    asked_by: Asker,
    subject: str | None,
    text: str | None,
    to: Sequence[str] | None,
    cc: Sequence[str] | None,
    bcc: Sequence[str] | None,
) -> Call:
    """The update of what is given, with the message `read` as it will stand in its content."""
    content = read.content
    body: dict[str, object] = {}
    if subject is not None:
        body["subject"] = subject
        content = replace(content, subject=subject)
    if text is not None:
        body["body"] = {"contentType": "text", "content": text}
        content = replace(content, text=text, body_type="text")
    if to is not None:
        body["toRecipients"] = _recipients(to)
        content = replace(content, to=tuple(to))
    if cc is not None:
        body["ccRecipients"] = _recipients(cc)
        content = replace(content, cc=tuple(cc))
    if bcc is not None:
        body["bccRecipients"] = _recipients(bcc)
        content = replace(content, bcc=tuple(bcc))
    # `submit` reads the message again and picks Mail 36's row or Mail 62's by `isDraft`.
    before = (read_draft(message, asked_by).command,)
    call = _update(message, body, asked_by, read.version.version, content, read.content)
    return replace(call, before=before)


# Mail 37, deleting a draft


def draft_delete(submit: Submit, draft: str, asked_by: Asker) -> Result:
    """Moves the draft with the ID `draft` to Deleted Items; where it is done, the result names its
    new ID there. Raises `NotFoundOrInvalid`, moving nothing, for what cannot be an ID, before any
    call, for an item that is not a draft, and for a draft that holds a send time, which it passes
    over: that one is a message waiting to go later (`action-facts.A10`), so moving it would cancel
    the send. A draft that holds what a prompt cannot show raises `draft_in`'s `PromptNotBuilt`."""
    return submit(draft_delete_call(submit, draft, asked_by))


def draft_delete_call(submit: Submit, draft: str, asked_by: Asker) -> Call:
    """A move to Deleted Items by `api` (`move_command`), not mgraphctl's `mail delete`, which
    deletes for good. It reads the draft through `submit`, and its content is the draft as read, so
    that he is shown what goes. Its `before` has `submit` read the draft again before the move, so that a draft changed since his
    approval, a send time given to it included, is put to him again: an approval holds only while
    what he was shown stands."""
    found = _draft(submit, draft, asked_by)
    if found.content.waits:
        raise NotFoundOrInvalid("this draft is waiting to go later, so it was not deleted")
    return Call(
        move_command(draft, "deleteditems"),
        asked_by,
        items=(ItemVersion(draft, found.version.version),),
        content=found.content,
        before=(read_draft(draft, asked_by).command,),
        from_his_account=texts_read(found.content),
    )


# Mail 17, receipts on a draft


def receipts_set(
    submit: Submit,
    draft: str,
    asked_by: Asker,
    *,
    read: bool | None = None,
    delivery: bool | None = None,
    zone: ZoneInfo | None = None,
) -> Result:
    """Asks for, or stops asking for, a read receipt, a delivery receipt or both on the draft with
    the ID `draft`; one not named is left as it is. Raises `NotFoundOrInvalid` where the message
    the change answers with is no longer a draft, as `draft_update` does and for its reason; a
    change held for his approval is checked by `writes`, as `draft_update`'s is."""
    result = submit(
        receipts_set_call(submit, draft, asked_by, read=read, delivery=delivery, zone=zone)
    )
    if isinstance(result, Done) and _answers_a_sent_message(result.answer):
        raise NotFoundOrInvalid(
            "the draft was sent before the change reached it; the change may be on the sent message"
        )
    return result


def receipts_set_call(
    submit: Submit,
    draft: str,
    asked_by: Asker,
    *,
    read: bool | None = None,
    delivery: bool | None = None,
    zone: ZoneInfo | None = None,
) -> Call:
    """softeria passes the body as given, so Graph gets `isReadReceiptRequested` although the
    tool's schema leaves it out (`softeria.F12`, `softeria.F77`). Its content is the draft as it
    will stand, so that a prompt shows the receipts asked for. `zone` is as `_shown_in` takes it."""
    body: dict[str, object] = {}
    if read is not None:
        body["isReadReceiptRequested"] = read
    if delivery is not None:
        body["isDeliveryReceiptRequested"] = delivery
    if not body:
        raise NotFoundOrInvalid("no receipt was named")
    shown_in = _shown_in(zone)
    answer = _read(submit, read_draft(draft, asked_by))
    found = draft_in(answer)
    # `submit` reads it again, so that receipts on a draft waiting to go later are put to him.
    before = (read_draft(draft, asked_by).command,)
    content = found.content
    if read is not None:
        content = replace(content, read_receipt=read)
    if delivery is not None:
        content = replace(content, delivery_receipt=delivery)
    call = _update(draft, body, asked_by, found.version.version, content, found.content)
    # The read goes on the call, as `draft_update_call`'s does.
    return replace(call, before=before, zone=shown_in, read=(answer,))


def _shown_in(zone: ZoneInfo | None) -> str | None:
    """`zone`, his mailbox's from `mailbox_zone`, as `Call.zone` holds it for the prompt of a draft
    that waits to go later. The caller gives it, as it gives `draft_send` its zone, because a mail
    primitive ranks below `other.operations` (`.importlinter`); with none, the prompt of a waiting
    draft refuses the change. Raises `ValueError` for a zone with no IANA name."""
    if zone is None:
        return None
    # The stubs type `key` as text, but a zone loaded from a file has None.
    if not ZONE.fullmatch(zone.key or ""):
        raise ValueError("the zone to show the send time in has no IANA name")
    return zone.key


# Mail 47, a reply or forward saved as a draft


def reply_draft(submit: Submit, message: str, text: str, asked_by: Asker) -> ItemVersion:
    """Saves a reply with `text` to the message with the ID `message` in his Drafts; nothing is
    sent. Graph picks its recipients and quotes the message (`action-facts.A15`), and the draft is
    then written as plain text (`plain_rewrite`)."""
    made = submit(reply_draft_call(message, text, asked_by))
    return _made_plain(submit, made, Rewrite(text, message, "reply"), asked_by)


def reply_draft_call(message: str, text: str, asked_by: Asker) -> Call:
    return _create("create-reply-draft", message, text, (), asked_by)


def reply_all_draft(submit: Submit, message: str, text: str, asked_by: Asker) -> ItemVersion:
    """As `reply_draft`, to everyone on the message but him (`action-facts.A16`)."""
    made = submit(reply_all_draft_call(message, text, asked_by))
    return _made_plain(submit, made, Rewrite(text, message, "reply-all"), asked_by)


def reply_all_draft_call(message: str, text: str, asked_by: Asker) -> Call:
    return _create("create-reply-all-draft", message, text, (), asked_by)


def forward_draft(
    submit: Submit, message: str, text: str, to: Sequence[str], asked_by: Asker
) -> ItemVersion:
    """Saves a forward of the message with the ID `message` to `to` in his Drafts, with its
    attachments (R-345, `action-facts.A17`), written as plain text as `reply_draft`'s is; nothing
    is sent."""
    made = submit(forward_draft_call(message, text, to, asked_by))
    return _made_plain(submit, made, Rewrite(text, message, "forward"), asked_by)


def forward_draft_call(message: str, text: str, to: Sequence[str], asked_by: Asker) -> Call:
    if not to:
        raise NotFoundOrInvalid("a forward needs at least one recipient")
    _check_addresses(*to)
    return _create("create-forward-draft", message, text, tuple(to), asked_by)


def _create(
    tool: str, message: str, text: str, to: tuple[str, ...], asked_by: Asker
) -> Call:
    """The create takes an empty comment: his words are written after it, with the quoted part, as
    plain text (`plain_rewrite`), so that none of them is ever in an HTML draft (Q-36). The call's
    content still holds what he gave, so that two drafts with other words under one request are
    two writes, not one found done; Graph picks the subject, the quoted text and a reply's
    recipients as it makes the draft. It names no item, so that an answer without an ID cannot be
    taken to name the original message as the new draft."""
    if not is_graph_id(message):
        raise NotFoundOrInvalid("this is not the ID of a message")
    body: dict[str, object] = {"Comment": ""}
    if to:
        body["ToRecipients"] = _recipients(to)
    inputs = {"messageId": message, "body": body}
    return Call(
        Command.of_inputs(Route.SOFTERIA, tool, inputs),
        asked_by,
        content=Message(to=to, subject="", text=text),
    )


def _made_plain(
    submit: Submit, result: Result, rewrite: Rewrite, asked_by: Asker
) -> ItemVersion:
    """The draft the create made, once `plain_or_deleted` has written it as plain text, with the
    version it then has."""
    made = _made(result)
    written = draft_in(plain_or_deleted(submit, made.item, rewrite, asked_by).answer)
    return ItemVersion(made.item, written.version.version)


def _made(result: Result) -> ItemVersion:
    """The new draft, or the one the same request made before. Raises `OutcomeUnknown` where the
    answer named none, because it may be in his Drafts."""
    match result:
        case Done(items=items) | AlreadyDone(work=Work(items=items)):
            pass
        case AlreadyDone():
            items = ()
        case Waiting():
            raise TypeError("a new draft was held for his approval, which it never needs")
    if not items:
        raise OutcomeUnknown("softeria did not say which draft it made")
    return items[0]


# The plain-text rewrite of a reply or forward draft (writing design, "Order of steps"; Q-36)

UNQUOTED = (
    "(The message could not be quoted here, because it could not be checked for text that is"
    " hidden in it.)"
)
"""The quoted part of a draft whose message `arrivals` cannot check for hidden text."""


def plain_rewrite(
    submit: Submit, draft: str, text: str, asked_by: Asker, *, read: Result | None = None
) -> Done:
    """Writes the reply or forward draft with the ID `draft`, which Graph has just made with an
    empty comment, as plain text by Mail 36's call (softeria `update-mail-message`): `text`, his
    words, then the quoted part as `arrivals` gives the text of Graph's body, Graph's header
    included and hidden text taken out, so that no draft holds an address that loads when it is
    opened (R-431) and R-343's quote is kept as text. Returns the draft read back after the write,
    so that a send's approval matches the body written. `read` is the draft's read where the caller
    has made it already.

    A repeat writes nothing where the body is already plain text and starts with `text`. Where
    `arrivals` cannot check the message for hidden text, the quoted part is `UNQUOTED`. Raises what
    `submit` raises for the write, and `NotFoundOrInvalid` where the write answers with a message
    that is no longer a draft, as `draft_update` does (`SentBeforeRewrite`). Raises `RewriteWaits`
    where the write is held for his approval, and `ProgramFailed` where the write is answered as
    done but the draft does not read back as the plain text written, both NFC-composed with each
    run of white space one space, so that no send's approval is built from a body other than the
    one written (meta's review of 2026-12-22, item 3, and its ruling on ra-w2 3 at 84a6b560). The draft made is not deleted here on a failure: `plain_or_deleted` asks for its delete
    where the draft holds none of his words."""
    # Without the marks of text from others, which `writes` takes out of the write, so that the
    # draft read back is compared with the words as written (arrivals R-114).
    text = unmarked(text)
    first = _done(submit(read_draft(draft, asked_by)) if read is None else read)
    found = draft_in(first.answer)
    if _written_plain(found.content, text):
        return first
    quoted = _quoted(found.content)
    # His words as `writes` writes them before the quoted part, a tag they would form with its
    # first `>` taken out (reviewer-2's review of the R-114 second fix round, low 2).
    body = unmarked_before(f"{text}\n\n", quoted) + quoted if quoted else text
    change = draft_update_call(lambda _: first, draft, asked_by, text=body)
    if quoted:
        # The quoted part is read from his mailbox, not given: `writes` writes it as read, a line or
        # tag a sender put in it included, where it ends the body in the content and in the input
        # Graph is given, and cleans and checks his words before it (arrivals R-114).
        ends = (("content", "text"), ("command", "body", "body", "content"))
        quote_read = tuple(ReadText(place, quoted, end=True) for place in ends)
        change = replace(change, from_his_account=(*change.from_his_account, *quote_read))
    written = submit(change)
    if isinstance(written, Waiting):
        raise RewriteWaits(
            f"The plain text of the draft {draft} waits for his approval at prompt"
            f" {written.prompt}; until then the draft stays HTML. It was not deleted, and nothing"
            " was sent."
        )
    if isinstance(written, Done) and _answers_a_sent_message(written.answer):
        raise SentBeforeRewrite(
            "the draft was sent before its plain text reached it; it may have gone as Graph made it"
        )
    last = _done(submit(read_draft(draft, asked_by)))
    back = draft_in(last.answer).content
    if not _reads_back_as(back, body):
        raise ProgramFailed(_STILL_HTML if back.body_type != "text" else _NOT_WRITTEN)
    return last


_STILL_HTML = "Graph answered the change as done, but the draft reads back as HTML"
_NOT_WRITTEN = (
    "Graph answered the change as done, but the draft does not read back as the plain text written"
)


class RewriteWaits(ProgramFailed):
    """The plain rewrite of a draft just made is held for his approval. Its text is what he is
    told: once he approves it, the draft holds his words, so no delete is asked beside it (meta's
    review of 2026-12-22, item 4)."""


class SentBeforeRewrite(NotFoundOrInvalid):
    """The draft was sent before its plain text reached it, so it is no longer a draft and no
    delete is asked (meta's review of 2026-12-22, item 6)."""


# A failed rewrite (E4.3b outcome 10, Q-36; meta's ruling of 2026-12-22 21:31, option A)

type RewriteKind = Literal["reply", "reply-all", "forward"]

_KIND_SHOWN: dict[RewriteKind, str] = {
    "reply": "a reply to",
    "reply-all": "a reply to all on",
    "forward": "a forward of",
}

_STOPS = (KeyboardInterrupt, SystemExit)
"""What ends the process, as `writes` takes it: no delete is asked once one is raised."""


@dataclass(frozen=True)
class Rewrite:
    """What a reply or forward draft is written with after Graph makes it: his words, and the
    message it answers or forwards, by its ID, with which of the three it is, for the line a failed
    rewrite's delete is asked with."""

    words: str
    message: str
    kind: RewriteKind


def plain_or_deleted(
    submit: Submit, draft: str, rewrite: Rewrite, asked_by: Asker, *, read: Result | None = None
) -> Done:
    """`plain_rewrite`; where it fails, the draft just made, HTML as Graph made it and holding none
    of his words, is moved to Deleted Items by Mail 37's call, submitted as any delete is, so that
    under the first defaults it is put to him. The call's `instead_of` says what the draft is and
    why it goes, naming the message it answers or forwards as a prompt names a message.

    The failure is then raised again in its own type, chained to it, its text naming the draft's ID
    and saying it is HTML, and what became of the delete: waiting for his approval, done, not done
    (the delete's own failure, which never takes the rewrite's place), or not asked because the
    process is stopping. A stop, the rewrite's or the delete's, passes as the stop it is. Where the
    draft reads back plain and starting with his words, the failed write landed after all: the
    draft holds his words, so it is not deleted, and the text says so."""
    rewrite = replace(rewrite, words=unmarked(rewrite.words))  # As `writes` writes them.
    try:
        return plain_rewrite(submit, draft, rewrite.words, asked_by, read=read)
    except _STOPS as stop:
        raise _retold(stop, _html(draft, stop) + _STOPPED) from stop
    except RewriteWaits as waits:
        raise _retold(waits, str(waits)) from waits
    except SentBeforeRewrite as sent:
        raise _retold(
            sent,
            f"The draft {draft} was sent before its plain text reached it, so it may have gone as"
            " Graph made it, HTML and without his words. It is no longer a draft, so no delete was"
            " asked for.",
        ) from sent
    except Exception as failure:
        if _core_stopping(failure):
            raise _retold(failure, _html(draft, failure) + _STOPPED) from failure
        raise _after_failure(submit, draft, rewrite, asked_by, failure) from failure


_STOPPED = " The core is stopping, so its delete was not asked for, and it stays in his Drafts."

_CORE_STOPPING = "stevens_assistant.core.CoreStopping"
"""`core`'s `CoreStopping`, which `run_chain` raises once the core's stop has begun. `core` is the
top rank of CH-153, which this module may not import, so the error is known by its name."""


def _core_stopping(error: BaseException) -> bool:
    """Whether `error` is the core's stop: no delete is asked once it is raised, as for a stop of
    the process (lane-k's case 4 in w11; meta's review of 2026-12-22, item 11)."""
    return any(
        f"{kind.__module__}.{kind.__qualname__}" == _CORE_STOPPING
        for kind in type(error).__mro__
    )


def _after_failure(
    submit: Submit, draft: str, rewrite: Rewrite, asked_by: Asker, failure: Exception
) -> BaseException:
    """The error `plain_or_deleted` raises for `failure`, once the delete is asked where it can
    be."""
    held: Message | None = None
    try:
        call = draft_delete_call(submit, draft, asked_by)
        held = call.content
        if call.content is not None and _written_plain(call.content, rewrite.words):
            return _retold(
                failure,
                f"The draft {draft} may not have been written as plain text ({_reason(failure)}),"
                " but it reads back as plain text with his words, so it was not deleted, and"
                " nothing was sent.",
            )
        if call.content is not None and _holds_his_words(call.content, rewrite.words):
            kind = "plain text" if call.content.body_type == "text" else "HTML"
            return _retold(
                failure,
                f"The draft {draft} may not have been written as plain text ({_reason(failure)}),"
                " but it holds his words, though they may differ from what was written in"
                f" spacing, and it is {kind}. It was not deleted, and nothing was sent.",
            )
        call = replace(call, instead_of=_why_deleted(submit, rewrite, asked_by))
        deleted = submit(call)
    except _STOPS as stop:
        return _retold(stop, _html(draft, failure, held) + _STOPPED)
    except Exception as refused:
        if _core_stopping(refused):
            return _retold(refused, _html(draft, failure, held) + _STOPPED)
        return _retold(
            failure, _html(draft, failure, held) + f" It was not deleted: {_reason(refused)}"
        )
    match deleted:
        case Waiting(prompt=prompt):
            told = (
                f" Its delete waits for his approval at prompt {prompt}; until then it stays in"
                " his Drafts."
            )
        case Done() | AlreadyDone():
            told = " It was moved to Deleted Items."
        case _:
            told = _unforeseen(deleted)
    return _retold(failure, _html(draft, failure, held) + told)


def _unforeseen(answer: Never) -> str:
    """What is told of a delete `submit` answered with something `Result` rules out: pyright
    refuses a call of this with any answer `Result` holds, so the match above stays exhaustive,
    and one that comes anyway never takes the rewrite's error's place (meta's review of
    2026-12-22, item 10)."""
    return " What became of its delete is not known."


def _html(draft: str, failure: BaseException, held: Message | None = None) -> str:
    """What is true of a draft the rewrite failed on: plain text without his words where it reads
    back so (meta's review at 84a6b560, fix 4), otherwise HTML, as Graph made it."""
    if held is not None and held.body_type == "text":
        return (
            f"The draft {draft} could not be written with his words ({_reason(failure)}); it is"
            " plain text without them, and nothing was sent."
        )
    return (
        f"The draft {draft} could not be written as plain text ({_reason(failure)}), so it is"
        " HTML, and nothing was sent."
    )


def _reason(error: BaseException) -> str:
    return str(error) or type(error).__name__


def _why_deleted(submit: Submit, rewrite: Rewrite, asked_by: Asker) -> str:
    """The line the delete's prompt shows first. The message is named as `ItemShown` names one, from
    Mail 5's read of it; where that read fails, by its ID. A stop passes."""
    # Imported here, because `message` imports this package's root, which imports this module.
    from stevens_assistant.mail.primitives.message import get

    try:
        read = get(submit, rewrite.message, asked_by)
        named = ItemShown(ShownKind.MESSAGE, read.subject, read.received, read.sender).text()
        message = f"the message {named}"
    except Exception as error:
        if _core_stopping(error):
            raise
        message = f"the message with the ID {rewrite.message}"
    return (
        f"Deletes an unfinished draft the assistant started: {_KIND_SHOWN[rewrite.kind]}"
        f" {message}. It could not be made plain text, so your words were never added to it."
        " Deleting it keeps it out of your Drafts."
    )


def _retold(error: BaseException, text: str) -> BaseException:
    """An error whose whole text is `text`, of `error`'s own type, with its attributes, those in
    `__slots__` included: built without its `__init__`, whose arguments differ from one type to the
    next. An exit keeps its code. Where that type cannot carry `text` as its whole text, such as an
    `ExceptionGroup`, whose `__new__` needs its errors, a `UnicodeDecodeError`, whose text is built
    from its fields, or a `KeyError`, which quotes it, it is the nearest type above it that can,
    so that the text still reaches the session; `BaseException` always can. The caller chains
    `error`, which is kept as it is (meta's review of 2026-12-22, item 9)."""
    for kind in type(error).__mro__:
        if issubclass(kind, BaseException):
            told = _rebuilt(kind, error, text)
            if told is not None:
                return told
    raise AssertionError("BaseException carries any text")  # pragma: no cover - never reached


def _rebuilt(kind: type[BaseException], error: BaseException, text: str) -> BaseException | None:
    """`_retold`'s error of type `kind`, or None where `kind` cannot carry `text` as its whole
    text. A stop passes."""
    try:
        told = kind.__new__(kind, text)
        told.__dict__.update(error.__dict__)
        for owner in kind.__mro__:
            slots: object = owner.__dict__.get("__slots__", ())
            for name in (slots,) if isinstance(slots, str) else cast(Sequence[str], slots):
                if name not in ("__dict__", "__weakref__") and hasattr(error, name):
                    setattr(told, name, getattr(error, name))
        if isinstance(error, SystemExit) and isinstance(told, SystemExit):
            told.code = error.code
        if str(told) == text and told.args == (text,):
            return told
    except Exception:
        pass
    return None


def _written_plain(content: Message, text: str) -> bool:
    """Whether the draft's body is plain text that starts with his words, both NFC-composed with
    each run of white space one space, since Graph may give a plain body back respaced or with
    CRLF."""
    return content.body_type == "text" and _compared(content.text).startswith(_compared(text))


def _reads_back_as(content: Message, body: str) -> bool:
    """Whether the draft's body is plain text equal to `body`, the whole text written, once both
    are NFC-composed and each run of white space is one space (meta's ruling on ra-w2 3, fix 3 of
    its review at 84a6b560)."""
    return content.body_type == "text" and _compared(content.text) == _compared(body)


def _holds_his_words(content: Message, text: str) -> bool:
    """Whether the draft's text, as he would see it, starts with his words once both are composed
    (NFC) and every run of white space in them is one space: the smallest comparison that finds
    his words where Graph has respaced or normalised them, and that does not take a quote of the
    same words further down for them, since a draft Graph made starts with its own header (meta's
    review of 2026-12-22, item 5). Where an HTML body cannot be checked for hidden text, what he
    would see is not known, so it is taken to hold them wherever they stand in its source, its
    character references read, and is not deleted. Words that are only white space are never
    found."""
    words = _compared(text)
    if not words:
        return False
    if content.body_type == "text":
        return _compared(content.text).startswith(words)
    try:
        return _compared(read_visible_html(content.text).text).startswith(words)
    except HiddenTextUnchecked:
        return words in _compared(html.unescape(_TAG.sub(" ", content.text)))


_TAG = re.compile(r"<[^>]*>")
"""An HTML tag, which stands for white space where unchecked HTML is searched for his words, since
Graph parts his lines with `<br>` (meta's review at 84a6b560, fix 2)."""


def _compared(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", text)).strip()


def _quoted(content: Message) -> str:
    """The text he would see of the body Graph made, with hidden text taken out; `UNQUOTED` where
    `arrivals` cannot tell. A plain body has only the character pass."""
    if content.body_type == "text":
        return visible_text(content.text).strip()
    try:
        return read_visible_html(content.text).text.strip()
    except HiddenTextUnchecked:
        return UNQUOTED


def _done(result: Result) -> Done:
    if not isinstance(result, Done):
        raise TypeError(f"a read was answered with {type(result).__name__}")
    return result


# Mail 62, a change to a message that is not a draft


def message_change(
    submit: Submit,
    message: str,
    asked_by: Asker,
    *,
    subject: str | None = None,
    text: str | None = None,
    to: Sequence[str] | None = None,
    cc: Sequence[str] | None = None,
    bcc: Sequence[str] | None = None,
) -> Result:
    """Changes what is given of the message with the ID `message`, which is not a draft, and leaves
    the rest; `text` is plain text."""
    return submit(
        message_change_call(
            submit, message, asked_by, subject=subject, text=text, to=to, cc=cc, bcc=bcc
        )
    )


def message_change_call(
    submit: Submit,
    message: str,
    asked_by: Asker,
    *,
    subject: str | None = None,
    text: str | None = None,
    to: Sequence[str] | None = None,
    cc: Sequence[str] | None = None,
    bcc: Sequence[str] | None = None,
) -> Call:
    """It reads the message through `submit`, and its content is the message as it will stand."""
    _check_change(subject, text, to, cc, bcc)
    read = _not_a_draft(_read(submit, read_draft(message, asked_by)))
    return _change(message, read, asked_by, subject, text, to, cc, bcc)


def _not_a_draft(answer: str) -> Draft:
    """The message `answer` gives, which is not a draft. `ReadMessage` does not say whether a
    message is a draft, so this takes the answer of `read_draft` and reads the rest as `draft_in`
    does, so that the two forms cannot differ. Raises `NotFoundOrInvalid` for a draft."""
    try:
        message: Any = json.loads(answer)
        is_draft = message["isDraft"]
    except (ValueError, LookupError, TypeError, RecursionError) as error:
        raise ProgramFailed("mgraphctl's answer is not a message") from error
    if is_draft is True:
        raise NotFoundOrInvalid("this message is a draft, which draft_update changes")
    if is_draft is not False:
        raise ProgramFailed("mgraphctl's answer does not say whether the message is a draft")
    return draft_in(json.dumps({**message, "isDraft": True}))


def _update(
    message: str,
    body: dict[str, object],
    asked_by: Asker,
    version: str | None,
    content: Message,
    read: Message,
) -> Call:
    """softeria's `update-mail-message`, by the ID the caller gave: the read's answer carries the
    immutable form of it, which this tool is not told to take. `read` is the message as read from
    his mailbox, whose texts `writes` leaves as they are where they stand in the call (arrivals
    R-114); what the change gives is checked as given."""
    inputs = {"messageId": message, "body": body}
    return Call(
        Command.of_inputs(Route.SOFTERIA, "update-mail-message", inputs),
        asked_by,
        items=(ItemVersion(message, version),),
        content=content,
        from_his_account=texts_read(read),
    )


def _draft(submit: Submit, draft: str, asked_by: Asker) -> Draft:
    """The draft as it stands. `draft_in` raises `NotFoundOrInvalid` for an item that is none."""
    return draft_in(_read(submit, read_draft(draft, asked_by)))


def _check_addresses(*addresses: str) -> None:
    for address in addresses:
        if not address or address != address.strip() or "," in address:
            raise NotFoundOrInvalid(f"{address!r} is not one address")


def _recipients(addresses: Sequence[str]) -> list[dict[str, object]]:
    return [{"emailAddress": {"address": address}} for address in addresses]


def _read(submit: Submit, call: Call) -> str:
    """The answer to a read, which `submit` always makes at once."""
    result = submit(call)
    if not isinstance(result, Done):
        raise TypeError(f"a read was answered with {type(result).__name__}")
    return result.answer
