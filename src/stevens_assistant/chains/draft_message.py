"""`draft_message`, the chain that drafts a message he writes or dictates, revises it as he directs and
sends it once he approves (Stevens project, `docs/design/chains/draft-message.md`; E4.3 outcome 6).

Steps 2 and 5 and extension 5a are a session's work, not code's. Each comes in as a function of
`DraftSteps`, which the caller binds to the session: here only what code gives each one and takes
back is fixed. Step 1, `match_his_words`, comes in the same way, since that sub-chain is not built.
Step 6's sends are given too, as `Sends`: a new message's is `mail.operations.draft_then_send`,
which ranks above `chains`, and a reply's or a forward's is its own primitive of
`mail.primitives.sends`, so that it is created from the message it answers.

The draft tools run the chain in three parts, one per tool, built from the same steps as the whole
(`draft_message_parts`): a draft is kept with no time limit, so a run waiting at step 5 would be lost
at a core restart, and the send must work on any kept entry.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal, Protocol

from stevens_assistant.calls import Asker, Call, Message
from stevens_assistant.chains import Branch, Case, Chain, Kind, Step, run
from stevens_assistant.chains.submit_call import submit_call
from stevens_assistant.gate import PromptNotBuilt, RepeatRefused, WithdrawnByStop
from stevens_assistant.gate import Waiting as Held
from stevens_assistant.m365.errors import M365Error, OutcomeUnknown
from stevens_assistant.prepared import (
    Changed,
    Draft,
    Marked,
    NotKept,
    NotPrepared,
    Place,
    Prepared,
    RaisedRequest,
    SendHeld,
    SendNotKept,
    SendUnknown,
    SentUnmarked,
    WentUnchecked,
    draft_sent_by,
)
from stevens_assistant.writes import (
    AlreadyDone,
    Done,
    Result,
    approval_left_in_use,
    in_sent_items_of,
    not_sent,
)
from stevens_assistant.writes.effects import is_graph_id
from stevens_assistant.writes.unknown_send import SendOutcomeUnknown, Went

__all__ = [
    "Answered",
    "AnsweredAs",
    "Asked",
    "Change",
    "Directed",
    "DraftParts",
    "DraftSteps",
    "HisWords",
    "Kept",
    "Latest",
    "MarkedSent",
    "Order",
    "NotADraft",
    "NotDrafted",
    "NotSent",
    "PlacesOpen",
    "Send",
    "SentWent",
    "Sends",
    "SendsDraft",
    "SendsForward",
    "SendsReply",
    "check_revisable",
    "draft_message",
    "draft_message_parts",
    "failed_for_certain",
    "revising",
    "send_ended_unknown",
    "sending",
]

_log = logging.getLogger(__name__)

type Submit = Callable[[Call], Result]

type Order = Callable[[str | None], int | None]
"""The number of a request of his, rising in the order he gave his words in this run of the core;
None for no request or one it does not know (`Requests.order_of`, which `chains` may not import,
CH-153). The "may have gone" mark of a send passes only a request numbered higher than its own
(reviewer's round-4 medium 1 on E4.3b)."""


type Latest = Callable[[], int]
"""The highest number `Order` has given so far, 0 before any (`Requests.last_number`): each "may
have gone" mark, and each move of one, is set at it, so that only words he gives after the outcome
became unknown, or after a revision is kept, pass it (reviewer's round-5 medium 1 on E4.3b)."""


def _unordered(_request: str | None) -> int | None:
    """The order where the caller gives none: no request is known, so none passes the "may have
    gone" mark."""
    return None


def _none_given() -> int:
    """The highest number given where the caller numbers no request."""
    return 0

type AnsweredAs = Literal["reply", "reply_all", "forward"]


@dataclass(frozen=True)
class HisWords:
    """What he wrote or dictated, and the waiting session it came to: the chain's input."""

    words: str
    session: str


@dataclass(frozen=True)
class Answered:
    """The message a reply answers or a forward carries. Others wrote all of it, so a session is
    given it only as material marked as theirs."""

    kind: AnsweredAs
    sender: str
    """Its sender's address. A task prompt names the sender by address alone, never by a display
    name."""
    subject: str
    """For code only: no task prompt holds it, since `text` holds it marked as from others."""
    received: datetime
    text: str
    """What `read_arrival` returned: the subject and the visible body, hidden text already taken
    out and marked as from others (arrivals R-86, R-114). The only text of the message's own that a
    task prompt holds."""
    message_id: str
    """Its immutable ID in his mailbox, from which the reply or the forward is made."""


@dataclass(frozen=True)
class Asked:
    """His words as a request (step 1), which the drafting is given (step 2)."""

    words: str
    asked_by: Asker
    names: tuple[tuple[str, str], ...] = ()
    """Each name in his words with the address step 1 gives it."""
    message: Answered | None = None
    """None for a new message."""


@dataclass(frozen=True)
class Kept:
    """The draft as kept in `prepared` (step 3), under its entry's number."""

    asked: Asked
    number: int
    draft: Draft


@dataclass(frozen=True)
class Change:
    """He directs a change (extension 5a)."""

    words: str
    asked_by: Asker
    """Holds the ID of the words that direct it, which the revising job is bound to."""
    names: tuple[tuple[str, str], ...] = ()
    """Each name in these words with its address, as `Asked.names`: the people the change adds or
    moves between To, Cc and Bcc."""
    removes: tuple[str, ...] = ()
    """The address of each person the change takes off the draft, one his words give only by role
    included. Such a person may only be dropped (reviewer's round-4 review of lane-e/e4.3b,
    medium 3)."""


@dataclass(frozen=True)
class Send:
    """He asks for the draft to be sent (step 6)."""


class NotDrafted(Exception):
    """Step 2 or extension 5a made no draft. Its text, in code's words, says why. The chain ends
    with it: nothing more is kept, and a kept draft stays as it was."""


class NotSent(Exception):
    """The send was refused before any call. Its text, in code's words, says why. The draft stays."""


class NotADraft(NotPrepared):
    """The entry holds prepared work of another kind, a scheduling request, so it is not sent or
    revised as a draft."""


def entry_gone(number: int) -> str:
    """His words where no draft in his prepared work has the number `number`: a send or a revision
    of it is refused, and so is a held send of it carried out (reviewer's round-11 high 1 on
    E4.3b)."""
    return (
        f"No draft in his prepared work has the number {number}: it was sent, withdrawn or never"
        " made."
    )


def changed_while_revised(number: int) -> str:
    """His words where his draft changed while the revising job ran (reviewer's high 1 on E4.3b)."""
    return (
        f"Draft {number} in his prepared work changed while it was being revised, so the revision"
        " was not kept and the draft stays as it is now; he can ask for the change again."
    )


def send_waiting(number: int, *, revision_done: bool) -> str:
    """His words where a send of his draft is held: the revision is refused before its job starts,
    or not kept once it has run (reviewer's high 2 on E4.3b)."""
    end = (
        "the revision was not kept and the draft stays as it is"
        if revision_done
        else "the draft was not revised"
    )
    return (
        f"A send of draft {number} in his prepared work is waiting for his answer at its prompt,"
        f" so {end}."
    )


def sent_already(number: int, *, revision_done: bool) -> str:
    """His words where a revision is refused because the draft's message was sent already, and its
    mark is not saved yet (reviewer's round-3 low 1 on E4.3b)."""
    end = _revision_end(revision_done)
    return f"The message of draft {number} in his prepared work was sent already, so {end}."


def earlier_send_may_have_gone(number: int, *, revision_done: bool) -> str:
    """His words where a revision is refused because an earlier send of the draft ended with its
    outcome unknown (reviewer's round-3 low 1 on E4.3b)."""
    end = _revision_end(revision_done)
    return (
        f"An earlier send of draft {number} in his prepared work may have gone, so {end}. Look in"
        " his Sent Items first."
    )


def _revision_end(revision_done: bool) -> str:
    return (
        "the revision was not kept and the draft stays as it is"
        if revision_done
        else "the draft was not revised"
    )


SENT_ALREADY_WAITING = "a send of it is already waiting for his answer at its prompt"
"""Why a second send of a draft is refused (reviewer's medium 5 on E4.3b)."""

SENT_NOT_MARKED = (
    "the message was sent already, so it is not sent again; the draft is marked as sent once that"
    " can be saved"
)
"""Why a send of a draft is refused after its earlier send was made but not marked, and the mark,
tried again, still cannot be saved (reviewer's round-2 medium 4 and round-3 medium 3 on E4.3b)."""

WENT_UNCHECKED = (
    "your assistant could not check whether an earlier send of it went, so it is not sent until"
    " that can be checked"
)
"""Why a send of a draft is refused where the sends of it kept as gone could not be read when a
held send of it ended, and still cannot be, so that whether an earlier send went is not known
(lane-e's ruling on the reviewer's round-10 medium 2 on E4.3b); and where the mark they make still
cannot be saved and none of them carried what the draft holds now, so that its version was never
sent (reviewer's round-11 medium 2)."""

NOT_CHANGED_WENT_UNCHECKED = (
    "The draft was not changed: your assistant could not check whether an earlier send of it went,"
    " so it is not changed until that can be checked."
)
"""His words where a revision is refused for the same reason as `WENT_UNCHECKED`, before its job
or once it has run (lane-e's ruling on the reviewer's round-10 medium 2 on E4.3b)."""

MAY_HAVE_GONE = (
    "an earlier send of it may have gone. Look in his Sent Items first; if it is not there, ask"
    " again to send it"
)
"""Why a send of a draft is refused after an earlier send's outcome was unknown, under any words
he gave before it became unknown, each time (reviewer's round-2 medium 5, round-3 medium 1 and
round-5 medium 1 on E4.3b); his asking again, under new words, goes ahead."""

SEND_NOT_KEPT = (
    "its send could not be saved in his prepared work, so it was not made; ask again to send it."
    " The message made for it is still in his Drafts folder in Outlook, his to delete or send"
    " there, and each new ask makes another"
)
"""Why a send of a draft is refused where the store cannot keep it bound to its call, which must be
kept before the call goes on (reviewer's round-4 medium 2 on E4.3b). Its call comes after the
create and the read back of the Graph draft, which are made already, so each ask leaves a copy in
his Drafts, which goes twice if he sends one from Outlook too (round-5 low 3)."""


class SentWent(SendOutcomeUnknown):
    """A send made at once whose outcome turned unknown but whose copy Sent Items holds, so that it
    went: its entry was marked as a done send's is, and `marked` says what became of it (reviewer's
    round-3 medium 1 on E4.3b)."""

    def __init__(self, error: SendOutcomeUnknown, marked: Marked) -> None:
        super().__init__(error.text, error.in_sent_items)
        self.marked = marked


def failed_for_certain(error: BaseException) -> bool:
    """Whether a send whose call raised `error` once it was bound was certainly not made: any error
    `writes` raised before it called `/send`, which it tags (`not_sent`; reviewer's round-6 low 6
    on E4.3b), a refusal of the product's own, an `M365Error` that is not `OutcomeUnknown` (`writes`
    raises one only for a send that failed), a prompt not built, a repeat refused or an approval his
    stop withdrew. Any other error, a bug's or a stop's included, may have come after Graph took
    the send, so the send is ended as one of unknown outcome (`send_ended_unknown`), never released
    (reviewer's round-5 medium 3 on E4.3b)."""
    if not_sent(error):
        return True
    certain = M365Error | PromptNotBuilt | RepeatRefused | WithdrawnByStop
    return isinstance(error, certain) and not isinstance(error, OutcomeUnknown)


def send_ended_unknown(
    prepared: Prepared, number: int, sends: str | None, latest: Latest, error: BaseException
) -> Marked | None:
    """Ends the held send of entry `number`, the call that sends the draft `sends`, whose outcome
    is unknown, `latest` giving the highest number given his requests so far, which `prepared`
    reads under the lock that sets the mark (reviewer's round-6 low 1). Where Sent Items holds its copy, it went, so
    the entry is marked as a done send marks it (`Prepared.mark_sent`, with its checks) and what
    became of it is returned, and where that mark cannot be saved, the kept send records that it
    went, so that the core's start marks it (round-4 medium 2); else it keeps the mark by which a
    later send or revision of it under a request numbered no higher than that is refused, and
    None is returned (reviewer's round-3 medium 1, round-4 and round-5 mediums 1 on E4.3b). Sent
    Items' reading is the error's, `SendOutcomeUnknown.in_sent_items`, or, for a bug's error
    raised after the send, the one `writes` kept on it (`in_sent_items_of`; round-5 medium 3).
    Never raises for the mark, because the send may have been made. Either way, where `writes`
    left its approval in use because the records could not end its work or the gate could not end
    the approval (`approval_left_in_use`),
    its kept row first records that it ended unknown in this run, so that the next start never
    takes it for a send a restart cut off (reviewer's round-7 high 1); never for a stop's error,
    whose approval is left in use so that the next start tells him it was cut off (round-8
    high 1)."""
    found = (
        error.in_sent_items if isinstance(error, SendOutcomeUnknown) else in_sent_items_of(error)
    )
    left_in_use = approval_left_in_use(error)
    if isinstance(found, Went):
        if left_in_use:
            prepared.record_unknown(number, sends)
        try:
            marked = prepared.mark_sent(number, sends, found=True)  # Sent Items holds its copy.
        except Exception:
            _log.exception("prepared work %s was sent but could not be marked", number)
            marked = Marked.NOT_SAVED
        if marked is Marked.NOT_SAVED:
            prepared.record_went(number, sends, found=True)
        return marked
    prepared.send_unknown(number, sends, latest, left_in_use=left_in_use)
    return None


@dataclass(frozen=True)
class MarkedSent:
    """A send that was made, and what became of its entry (step 7)."""

    result: Done | AlreadyDone
    marked: Marked


@dataclass(frozen=True)
class PlacesOpen:
    """The send was refused because the draft holds marked places he has not filled: nothing was
    submitted, no approval was offered, and the draft stays (extension 4a; suggestions spec R-24)."""

    number: int
    places: tuple[Place, ...]


@dataclass(frozen=True)
class _Written:
    """A draft written (step 2) or revised (extension 5a), with the entry it replaces where there is
    one."""

    asked: Asked
    draft: Draft
    number: int | None
    read: Draft | None = None
    """For a revision, the draft as `prepared` held it when the revision began: it is kept only
    where the entry still holds this."""


@dataclass(frozen=True)
class Directed:
    """Step 5's answer: the kept draft and what his next words say of it. It is the revise part's
    and the send part's input, made by `revising` and `sending`."""

    kept: Kept
    said: Change | Send | None
    """None where his next words come as a tool call, which ends the part that reached step 5."""


@dataclass(frozen=True)
class _Sent:
    number: int
    result: Result | PlacesOpen
    sends: str | None = None
    """The draft its send's call sends, by which its hold is matched; None where no send was
    made."""


class SendsDraft(Protocol):
    """`mail.operations.draft_then_send`: makes the message a draft in his Drafts and sends it once he
    approves the send."""

    def __call__(
        self, submit: Submit, message: Message, asked_by: Asker, *, prepared: int | None = None
    ) -> Result: ...


class SendsReply(Protocol):
    """`mail.primitives.sends.reply` and `reply_all`: a reply with `text` to the message with the ID
    `message`, sent once he approves it."""

    def __call__(
        self,
        submit: Submit,
        message: str,
        text: str,
        asked_by: Asker,
        *,
        cc: Sequence[str] = (),
        bcc: Sequence[str] = (),
        prepared: int | None = None,
    ) -> Result: ...


class SendsForward(Protocol):
    """`mail.primitives.sends.forward`: a forward of the message with the ID `message` to `to`."""

    def __call__(
        self,
        submit: Submit,
        message: str,
        text: str,
        to: Sequence[str],
        asked_by: Asker,
        *,
        cc: Sequence[str] = (),
        bcc: Sequence[str] = (),
        prepared: int | None = None,
    ) -> Result: ...


@dataclass(frozen=True)
class Sends:
    """Step 6's sends, one for a new message and one for each way of answering or carrying one."""

    new: SendsDraft
    reply: SendsReply
    reply_all: SendsReply
    forward: SendsForward


@dataclass(frozen=True)
class DraftSteps:
    """The steps that are a session's, or a sub-chain not built yet, bound by the caller."""

    match_his_words: Callable[[HisWords], Asked]
    """Step 1: his words reach the waiting session as a request."""
    write_draft: Callable[[Asked], Draft]
    """Step 2: a background session, handed the work through `edge_mcp`'s `work.start`, drafts the
    message, leaving a marked place for what his words do not give."""
    show_unfilled_place: Callable[[Kept], None]
    """Extension 4a: shows him where each unfilled place is, as the dashboard's prepared-work view
    does when told the list has changed."""
    his_next_word: Callable[[Kept], Change | Send | None]
    """Step 5: the waiting session reads his next words. None where they come as a later tool call,
    as in the draft tools' parts, which end here."""
    revise_draft: Callable[[Kept, Change], Draft]
    """Extension 5a: a session revises the draft as he directs. It is given the draft as `prepared`
    holds it at that moment."""


@dataclass(frozen=True)
class DraftParts:
    """The whole chain, as drawn, and the three parts the draft tools run, each made of the whole's
    own steps so that the drawing and the parts cannot drift apart. Step 1 is no part's: until
    `match_his_words` is built, the write tool's fields stand for it."""

    whole: Chain[HisWords, Result | PlacesOpen | MarkedSent]
    write: Chain[Asked, Directed]
    """Steps 2 to 4, with extension 4a, ending at step 5."""
    revise: Chain[Directed, Directed]
    """Extension 5a, then steps 3 and 4, ending at step 5."""
    send: Chain[Directed, Result | PlacesOpen | MarkedSent]
    """Steps 6 and 7."""
    order: Order = _unordered
    """The order of his requests that the parts compare by, which the caller of `revising` passes
    on too."""
    latest: Latest = _none_given
    """The highest number `order` has given so far, at which the parts set each "may have gone"
    mark and move it."""


def draft_message(
    prepared: Prepared,
    submit: Submit,
    steps: DraftSteps,
    sends: Sends,
    *,
    order: Order = _unordered,
    latest: Latest = _none_given,
) -> Chain[HisWords, Result | PlacesOpen | MarkedSent]:
    """`submit` is `writes.submit`, which step 6 reaches through the chain `submit_call`. The chain
    ends with what the send answered: `Waiting` until he answers the prompt, `PlacesOpen`, or, for a
    send made at once, `MarkedSent`."""
    return draft_message_parts(prepared, submit, steps, sends, order=order, latest=latest).whole


def draft_message_parts(
    prepared: Prepared,
    submit: Submit,
    steps: DraftSteps,
    sends: Sends,
    *,
    order: Order = _unordered,
    latest: Latest,
) -> DraftParts:
    """The whole chain and its three parts, over one set of steps. `order` numbers his requests;
    with none given, no request passes a "may have gone" mark. `latest`, required, gives the
    highest number `order` has given so far (reviewer's round-6 low 2 on E4.3b)."""
    through = submit_call(submit)

    def submit_through(call: Call) -> Result:
        return run(through, call)

    def match(words: HisWords) -> Asked:
        return steps.match_his_words(words)

    def write(asked: Asked) -> _Written:
        return _Written(asked, steps.write_draft(asked), None)

    def keep(written: _Written) -> Kept:
        """The message answered or carried is set from his request at each keeping, never taken from
        a session's answer."""
        message = written.asked.message
        draft = replace(
            written.draft,
            answered=None if message is None else message.message_id,
            answered_as=None if message is None else message.kind,
        )
        if written.number is None:
            return Kept(written.asked, prepared.put(draft), draft)
        # A revision always holds the draft it read (`revise`).
        assert written.read is not None
        try:
            prepared.change(
                written.number,
                draft,
                was=written.read,
                order=order(written.asked.asked_by.request),
                latest=latest,
            )
        except Changed as changed:
            raise NotKept(changed_while_revised(written.number)) from changed
        except (SendHeld, SentUnmarked, SendUnknown) as refused:
            raise NotKept(_not_revised(written.number, refused, revision_done=True)) from refused
        return Kept(written.asked, written.number, draft)

    def show(kept: Kept) -> Kept:
        steps.show_unfilled_place(kept)
        return kept

    def next_words(kept: Kept) -> Directed:
        return Directed(kept, steps.his_next_word(kept))

    def revise(directed: Directed) -> _Written:
        """Revises the draft as `prepared` holds it now, never as the chain kept it, so that a place he
        filled on the dashboard meanwhile is kept; and it is kept only where the entry still holds
        that draft once the revision is made, so that an edit of his made while it ran is never
        lost. A draft whose send is held is not revised."""
        kept = directed.kept
        assert isinstance(directed.said, Change)
        _revisable(prepared, kept.number, order(directed.said.asked_by.request), latest)
        read = _draft_of(prepared, kept.number)
        now = Kept(kept.asked, kept.number, read)
        return _Written(kept.asked, steps.revise_draft(now, directed.said), kept.number, read)

    def send_draft(directed: Directed) -> _Sent:
        """Sends the draft as `prepared` holds it, never as a session gives it. The entry's one send
        is taken first, so that a second send, or a revision, of it is refused while this one is
        held for his approval or under way; it ends here unless the send is held."""
        kept = directed.kept
        number_of_request = order(kept.asked.asked_by.request)
        try:
            content = prepared.hold_send(kept.number, number_of_request, latest)
        except SendHeld as held:
            raise NotSent(SENT_ALREADY_WAITING) from held
        except WentUnchecked as unchecked:
            raise NotSent(WENT_UNCHECKED) from unchecked
        except SentUnmarked as unmarked:
            raise NotSent(SENT_NOT_MARKED) from unmarked
        except SendUnknown as unknown:
            raise NotSent(MAY_HAVE_GONE) from unknown
        bound: list[str | None] = []
        handed: list[bool] = []
        """Holds True once the send's call is kept bound and handed on."""

        def submit_kept(call: Call) -> Result:
            if call.prepared is not None:
                # Bound to the send's call before the gate holds it, so that an answer to its
                # prompt given before `Held` returns finds the hold (reviewer's round-2 medium 1).
                bound[:] = [draft_sent_by(call)]
                try:
                    prepared.held_by(kept.number, bound[0])
                except SendNotKept as not_kept:  # Nothing finds its entry after a restart.
                    raise NotSent(SEND_NOT_KEPT) from not_kept
                handed[:] = [True]
            return submit_through(call)

        try:
            draft = _as_draft(kept.number, content)
            if unfilled := draft.unfilled():
                result: Result | PlacesOpen = PlacesOpen(kept.number, unfilled)
            else:
                result = _send(sends, submit_kept, draft, kept.asked.asked_by, kept.number)
        except BaseException as error:
            sent = bound[0] if bound else None
            if not handed or failed_for_certain(error):
                # Refused before its call was handed on, or failed for certain after: nothing was
                # sent, so the hold ends and a mark it passed is put back (round-5 medium 2).
                prepared.release_send(kept.number, sent)
            else:
                # Any other error once the call was handed on, `OutcomeUnknown`, a bug's or a
                # stop's `KeyboardInterrupt`: the send may have gone, or went, so a later send of
                # it under words he gave before now is refused, or the entry is marked (round-2
                # medium 5, round-3 medium 1, round-4 low 5, round-5 medium 3).
                marked = send_ended_unknown(prepared, kept.number, sent, latest, error)
                if marked is not None and isinstance(error, SendOutcomeUnknown):
                    raise SentWent(error, marked) from error
            raise
        sent = bound[0] if bound else None
        if isinstance(result, Held):
            # Its end, or its prompt's closing unmade, ends the hold.
            prepared.held_at(kept.number, sent, result.prompt)
        elif isinstance(result, PlacesOpen):
            prepared.release_send(kept.number, None)
        return _Sent(kept.number, result, sent)

    def draft_sent(sent: _Sent) -> Result | PlacesOpen | MarkedSent:
        """A send held for his approval leaves the draft: `requests` marks it used once the approved
        call ends, through the call's `prepared`, and a refused prompt leaves it (extension 6a). A
        send made at once marks it here, where it still holds what was sent, and says what became
        of it."""
        if isinstance(sent.result, Done | AlreadyDone):
            try:
                marked = prepared.mark_sent(sent.number, sent.sends)
            except Exception:  # The send has been made, so its answer stands.
                _log.exception("prepared work %s was sent but could not be marked", sent.number)
                marked = Marked.NOT_SAVED
            return MarkedSent(sent.result, marked)
        return sent.result

    his_draft_words = Step("his_draft_words", "match_his_words", match, Kind.SUB_CHAIN)
    write_draft = Step("write_draft", "session drafts the message", write, Kind.CLAUDE)
    keep_draft = Step("keep_draft", "keep the draft in the prepared-work record", keep)
    show_unfilled_place = Step("show_unfilled_place", "show him where the place is", show)
    his_next_word = Step(
        "his_next_word", "waiting session reads his next words", next_words, Kind.CLAUDE
    )
    revise_draft = Step("revise_draft", "session revises the draft", revise, Kind.CLAUDE)
    send_step = Step("send_draft", "submit_call", send_draft, Kind.SUB_CHAIN)
    draft_sent_step = Step("draft_sent", "mark the draft used", draft_sent)

    def place_open(kept: Kept) -> bool:
        return bool(_draft_of(prepared, kept.number).unfilled())

    def no_place_open(kept: Kept) -> bool:
        return not place_open(kept)

    def is_change(directed: Directed) -> bool:
        return isinstance(directed.said, Change)

    def is_send(directed: Directed) -> bool:
        return isinstance(directed.said, Send)

    marked_place_open = Branch(
        "marked_place_open",
        "a marked place unfilled?",
        (Case("yes", place_open, show_unfilled_place), Case("no", no_place_open, his_next_word)),
    )
    next_step = Branch(
        "next_step",
        "change or send?",
        (Case("change", is_change, revise_draft), Case("send", is_send, send_step)),
    )
    whole: Chain[HisWords, Result | PlacesOpen | MarkedSent] = Chain(
        "draft_message",
        his_draft_words,
        {
            his_draft_words: write_draft,
            write_draft: keep_draft,
            keep_draft: marked_place_open,
            show_unfilled_place: his_next_word,
            his_next_word: next_step,
            revise_draft: keep_draft,
            send_step: draft_sent_step,
        },
    )
    # Each part ends where the whole waits on him: at step 5, or once the send has answered.
    kept_and_shown = {keep_draft: marked_place_open, show_unfilled_place: his_next_word}
    return DraftParts(
        whole=whole,
        write=Chain(
            "draft_message_write", write_draft, {write_draft: keep_draft, **kept_and_shown}
        ),
        revise=Chain(
            "draft_message_revise", revise_draft, {revise_draft: keep_draft, **kept_and_shown}
        ),
        send=Chain("draft_message_send", send_step, {send_step: draft_sent_step}),
        order=order,
        latest=latest,
    )


def revising(
    prepared: Prepared,
    number: int,
    change: Change,
    read_answered: Callable[[str, AnsweredAs], Answered],
    *,
    order: int | None = None,
) -> Directed:
    """The revise part's input for the entry `number`. Where its draft answers or carries a message,
    `read_answered` reads that message again by the ID and kind the draft holds, since `prepared`
    keeps no text of it. Raises `NotPrepared` where the entry is gone or holds no draft, and
    `NotKept` where a send of it is held, or an earlier send was made but not marked, or may have
    gone and `order`, the number of the request that directs this change (`DraftParts.order`), is
    not higher than that mark's, before any read."""
    _revisable(prepared, number, order)
    draft = _draft_of(prepared, number)
    message = (
        None
        if draft.answered is None or draft.answered_as is None
        else read_answered(draft.answered, draft.answered_as)
    )
    asked = Asked(change.words, change.asked_by, change.names, message)
    return Directed(Kept(asked, number, draft), change)


def sending(prepared: Prepared, number: int, asked_by: Asker) -> Directed:
    """The send part's input for the entry `number`, sent for the request `asked_by` holds. Raises
    `NotPrepared` where the entry is gone or holds no draft. A send reads no words of his."""
    return Directed(Kept(Asked("", asked_by), number, _draft_of(prepared, number)), Send())


def check_revisable(prepared: Prepared, number: int, order: int | None, latest: Latest) -> None:
    """As `revising` checks the entry before any read, with `latest`, by which the refusal of a
    mark the start kept untold moves it, since the refusal tells him (reviewer's round-6 low 4 on
    E4.3b). The caller of `revising` calls this first."""
    _revisable(prepared, number, order, latest)


def _revisable(
    prepared: Prepared, number: int, order: int | None, latest: Latest | None = None
) -> None:
    """Raises `NotKept` before the job of a revision directed under the request numbered `order`
    where a send of the entry is held, or an earlier send of it was made but not marked, or may have
    gone and `order` is not higher than that mark's (reviewer's round-3 low 1 on E4.3b; lane-e's
    ruling on round 4 and reviewer's round-4 medium 1: only later words of his pass that mark); a
    mark not saved is tried again first, and `NotPrepared` is raised where it is saved now (round-3
    medium 3), so that the revision is answered as for a used entry. With `latest`, a mark the
    start kept untold is moved by its refusal (round-6 low 4)."""
    try:
        prepared.check_revisable(number, order, latest)
    except (SendHeld, SentUnmarked, SendUnknown) as refused:
        raise NotKept(_not_revised(number, refused, revision_done=False)) from refused


def _not_revised(
    number: int, refused: SendHeld | SentUnmarked | SendUnknown, *, revision_done: bool
) -> str:
    match refused:
        case WentUnchecked():
            return NOT_CHANGED_WENT_UNCHECKED
        case SendHeld():
            return send_waiting(number, revision_done=revision_done)
        case SentUnmarked():
            return sent_already(number, revision_done=revision_done)
        case SendUnknown():
            return earlier_send_may_have_gone(number, revision_done=revision_done)


def _draft_of(prepared: Prepared, number: int) -> Draft:
    """The entry's draft as `prepared` holds it now (step 4 reads its unfilled places there). Raises
    `NotPrepared` where the entry is gone, and where it holds any other kind of prepared work, such
    as a raised request, which is no draft (`NotADraft`)."""
    return _as_draft(number, prepared.get(number).content)


def _as_draft(number: int, content: Draft | RaisedRequest) -> Draft:
    match content:
        case Draft() as draft:
            return draft
        case RaisedRequest():
            raise NotADraft(number)


def _send(sends: Sends, submit: Submit, draft: Draft, asked_by: Asker, number: int) -> Result:
    """Sends `draft`, the entry `number`: as the reply or forward it is, where it holds the message
    it answers, and as a new message where it does not. A reply takes the draft's text and copies,
    because Graph picks its subject and To, and a forward its text, `to` and copies. Raises `NotSent`, with
    no call made, where what the draft holds cannot be a message's ID."""
    if draft.answered is None or draft.answered_as is None:  # `Draft` holds both or neither.
        return sends.new(submit, _message(draft), asked_by, prepared=number)
    if not is_graph_id(draft.answered):
        raise NotSent(
            "what the draft holds as the message it answers is not the ID of a message, so it is"
            " not sent"
        )
    match draft.answered_as:
        case "reply":
            return sends.reply(
                submit, draft.answered, draft.text, asked_by, cc=draft.cc, bcc=draft.bcc,
                prepared=number,
            )
        case "reply_all":
            return sends.reply_all(
                submit, draft.answered, draft.text, asked_by, cc=draft.cc, bcc=draft.bcc,
                prepared=number,
            )
        case "forward":
            return sends.forward(
                submit, draft.answered, draft.text, draft.to, asked_by, cc=draft.cc,
                bcc=draft.bcc, prepared=number,
            )


def _message(draft: Draft) -> Message:
    return Message(to=draft.to, subject=draft.subject, text=draft.text, cc=draft.cc, bcc=draft.bcc)
