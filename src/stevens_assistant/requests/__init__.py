"""Layer 3's shared module: takes one request and has code carry it out (Stevens project,
`docs/design/requests.md`). Thin: the mail slice's kinds, the calendar slice's, the contacts
slice's and the account's (M2, M3, O1, O2 and O4), each on one item, with no preferences.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, fields, replace
from functools import partial
from typing import Any, Literal, Protocol, cast, overload
from uuid import uuid4

from stevens_assistant.calendar.requests import CARRIED_OUT_BY as CALENDAR
from stevens_assistant.calendar.requests import CalendarRequest, carried_out_in
from stevens_assistant.calendar.requests.zone import filled_by_requests
from stevens_assistant.calls import Asker, Call, Command
from stevens_assistant.chains import run
from stevens_assistant.chains.draft_message import (
    WENT_UNCHECKED,
    entry_gone,
    failed_for_certain,
    send_ended_unknown,
)
from stevens_assistant.chains.carry_out_request import (
    GivenBefore,
    OnceGiven,
    OneCall,
    ReadWhole,
    Submit,
    carry_out_request,
)
from stevens_assistant.chains.submit_call import submit_call
from stevens_assistant.contacts.operations.changes import ReaderMarks
from stevens_assistant.contacts.requests import CARRIED_OUT_BY as CONTACTS
from stevens_assistant.contacts.requests import ContactsRequest, carried_out_with
from stevens_assistant.gate import PromptNotBuilt, RepeatRefused, WithdrawnByStop
from stevens_assistant.gate import Waiting as Held
from stevens_assistant.m365.errors import M365Error, NoPermission, NotFoundOrInvalid, OutcomeUnknown
from stevens_assistant.mail.operations.filing_bulk import (
    LEFT_IN_DELETED_ITEMS,
    NOT_AVAILABLE,
    NOT_SHOWN,
    SET_APART,
    Filed,
    FiledMany,
    FiledOne,
    FileMany,
    GroupAsked,
    ManyItems,
    NotFiled,
    RunEnded,
)
from stevens_assistant.mail.requests import CARRIED_OUT_BY as MAIL
from stevens_assistant.mail.requests import (
    ArchiveMessage,
    DeleteMessage,
    MailRequest,
    MoveMessage,
    RunWhole,
    SendDraft,
)
from stevens_assistant.mail.requests import carried_out_in as mail_carried_out_in
from stevens_assistant.mail.requests import carried_out_with as mail_carried_out_with
from stevens_assistant.other.operations import mailbox_zone
from stevens_assistant.prepared import HeldRefusal, KeptSend, Marked, Prepared, draft_sent_by
from stevens_assistant.requests.account import CARRIED_OUT_BY as ACCOUNT
from stevens_assistant.requests.account import AccountRequest
from stevens_assistant.requests.answers import (
    PRODUCT_ERRORS,
    AlreadyDone,
    Answer,
    Done,
    MayHaveHappened,
    NotDone,
    Reason,
    Waiting,
    answer_to,
)
from stevens_assistant.workfolder import WorkFolder
from stevens_assistant.writes import AlreadyDone as MadeBefore
from stevens_assistant.writes import Done as Made
from stevens_assistant.writes import DraftNotRead, NoLongerADraft
from stevens_assistant.writes import Result

__all__ = [
    "ANOTHER_SEND",
    "ENTRY_GONE",
    "IN_HIS_DRAFTS",
    "MAYBE_IN_HIS_DRAFTS",
    "NOT_MARKED",
    "REVISION_KEPT",
    "WENT",
    "AlreadyDone",
    "Answer",
    "Done",
    "HeldCall",
    "MayHaveHappened",
    "NotDone",
    "OnceGiven",
    "Reason",
    "Request",
    "Requests",
    "Waiting",
    "in_his_drafts",
    "sent_note",
    "went_text",
]

type Request = MailRequest | CalendarRequest | ContactsRequest | AccountRequest

type _Entry = OneCall[Any, Answer] | ReadWhole[Any, Answer] | RunWhole

_CARRIED_OUT_BY: dict[type, _Entry] = {
    **MAIL,
    **CALENDAR,
    **CONTACTS,
    **ACCOUNT,
}

_log = logging.getLogger(__name__)

_ONE_ITEM_FILING = (MoveMessage, ArchiveMessage, DeleteMessage)
"""The kinds that file one message. Many-items R-93 counts the items of one request of his, or of
one setting's run, and its prompt is built on a `FileMany`, so a request of his or a setting's run
files one message by these kinds at most."""

ONE_AT_A_TIME = (
    "One message was already filed or is waiting under this request of his or this setting's run,"
    " so this one was not filed: send every message to file as one FileMany, so that he is asked"
    " once for the whole where the count needs it."
)
"""The session's answer to a second one-item filing under one request of his or one setting's run
(review j of E4.4, fault 5)."""

NOTHING_FILED = "No message was filed: each one tried failed or was not reached."
"""His answer to work on many items that ended with no message filed and none waiting (review j of
E4.4, fault 8)."""


IN_HIS_DRAFTS = "The message was not sent; its draft is still in your Drafts folder in Outlook."
"""Added to the answer to a draft's send that failed for certain where the draft is known to exist:
the draft is kept, never deleted by the product, and he is told where it is (writing design,
Q-37)."""

MAYBE_IN_HIS_DRAFTS = (
    "The message was not sent; its draft should still be in your Drafts folder in Outlook unless"
    " you sent or deleted it there."
)
"""`IN_HIS_DRAFTS` where the failure leaves unknown whether the draft is still there, because it
may have come before the draft was read again, and he may have sent or deleted it in Outlook
meanwhile (reviewer's round-2 review of E4.3b, low 5)."""

ENTRY_GONE = (
    "The prepared draft was already gone, so it was not marked used; the message itself was sent."
)
"""The note where a sent draft's entry was already used or withdrawn (Q-51)."""

REVISION_KEPT = (
    "The message was sent as he approved it. The prepared draft was changed after its send was"
    " asked for, so the changed draft is kept and was not marked used."
)
"""The note where a sent draft's entry was changed while its send was held, so that it no longer
holds what was sent (reviewer's high 2 on E4.3b)."""

NOT_MARKED = (
    "The message was sent, but the prepared draft could not be marked as sent, so it still shows as"
    " ready; it should not be sent again."
)
"""The note where the mark of a sent draft's entry could not be saved (reviewer's medium 6 on
E4.3b)."""

ANOTHER_SEND = (
    "The message was sent as he approved it. Another send of the prepared draft is waiting for his"
    " answer, so the draft was not marked used."
)
"""The note where a sent draft's entry has another send held, as after a restart."""

_NOTES: dict[Marked, str | None] = {
    Marked.USED: None,
    Marked.GONE: ENTRY_GONE,
    Marked.CHANGED: REVISION_KEPT,
    Marked.NOT_SAVED: NOT_MARKED,
    Marked.ANOTHER_SEND: ANOTHER_SEND,
}

_NOT_WIRED = (
    "Work that runs unasked has no way here to be decided by a setting, so this was not done."
)


@dataclass(frozen=True)
class _Asked:
    request: Request
    asked_by: Asker


@dataclass(frozen=True)
class _Picked:
    asked: _Asked
    by: _Entry


@dataclass(frozen=True)
class _Built:
    call: Call
    read: Callable[[str], object]
    refused: Callable[[M365Error], Answer | None] | None


@dataclass(frozen=True)
class _BuiltWhole:
    """A read run whole, which makes its calls only when it is run."""

    run: Callable[[], object]
    kind: str
    held: list[Held]
    """What `submit` gave for its call held for his approval, once `run` has had one."""


class _AfterHeld(Exception):
    """A call a read run whole asked for after its held call, which is never made."""


@dataclass(frozen=True)
class _BuiltRun:
    """Work on many items, which makes its calls and gives its answer only when it is run; None
    where the core gave no `ManyItems` to run it with."""

    run: Callable[[], Filed] | None
    read: Callable[[str], object]


@dataclass(frozen=True)
class _Submitted:
    built: _Built
    result: Result


@dataclass(frozen=True)
class _Answered:
    """An answer that is complete before the last step."""

    answer: Answer



class HeldCall(Protocol):
    """One of the calls the gate still holds at a start, as `hold_again` reads it: the pair of the
    prompt it waits at (None where none is kept) and the call, and whether its row is his
    approval of the call (`approved`), not an open prompt's. `Gate.held_calls` gives them; a plain
    pair, which says nothing of `approved`, is not one (reviewer's round-14 low 1 on E4.3b), nor
    is one with `approved` whose places hold other types, reversed or not two (round-15 low 3):
    the prompt is read at 0 and the call at 1, each typed."""

    @property
    def approved(self) -> bool: ...

    @overload
    def __getitem__(self, key: Literal[0], /) -> int | None: ...
    @overload
    def __getitem__(self, key: Literal[1], /) -> Call: ...

    def __len__(self) -> int:
        """Two: `hold_again` refuses one of any other length, which pyright cannot see (reviewer's
        round-16 medium 2 on E4.3b)."""
        ...


class Requests:
    """Made once, at the core's start. `submit` is `writes.submit`, and `submit_unasked`
    `writes.submit_unasked`, which takes each call work a setting starts asks for; with none, the
    call such work's request comes to is not carried out. `tell_him` gets each call that was held
    for his approval, with its answer, once the call has ended. `work_folder` is the sessions'
    working folder, which a save goes into. `sends_a_draft` says whether a command sends a draft;
    the core passes `writes`' own test, which `requests` may not import (CH-153). `marks` keeps his
    last look at his contacts' and his mail's changes; without it they are not read. `many_items` is
    what work on many items needs of E8.3 and E8.4; where it is not given, filing in bulk is answered
    as not
    available yet."""

    def __init__(
        self,
        *,
        submit: Submit,
        prepared: Prepared,
        tell_him: Callable[[Call, Answer], None],
        work_folder: WorkFolder,
        sends_a_draft: Callable[[Command], bool],
        many_items: ManyItems | None = None,
        submit_unasked: Submit | None = None,
        marks: ReaderMarks | None = None,
    ) -> None:
        self._sends_a_draft = sends_a_draft
        self._submit_call = submit_call(submit)
        self._submit_unasked = None if submit_unasked is None else submit_call(submit_unasked)
        self._prepared = prepared
        self._tell_him = tell_him
        # The entries that need what this object is given, put over the table's.
        self._given = {
            **carried_out_in(work_folder),
            **mail_carried_out_in(work_folder),
            **({} if marks is None else carried_out_with(marks)),
            **({} if marks is None else mail_carried_out_with(marks)),
        }
        self._many_items = many_items
        self._words: dict[str, str] = {}
        self._latest: dict[str, str] = {}
        self._numbers: dict[str, int] = {}
        """Each request's number, from 1, in the order `record_words` made it in this run
        (`order_of`)."""
        self._words_lock = threading.Lock()
        self._send_zone: str | None = None
        self._filed_one: set[tuple[str, str]] = set()
        """The requests of his, keyed `("request", id)`, and the settings' runs, keyed
        `("run", id)` as `Tools._count_changed` keys them, under which one message was filed, is
        waiting, may have been filed, or is being filed now. The kind is in the key so that a
        request ID and a run ID that are the same string count apart. In memory alone, as his
        words and request IDs are: a restart of the core forgets every request ID, so no session
        acts under one from before it."""
        self._filed_one_lock = threading.Lock()
        self._withdraw: Callable[[int], None] | None = None
        """The start's withdrawal of a held call at its prompt, by which a held send refused when
        carried out has its approval ended (`refused_held`)."""
        self._approved_at: Callable[[int], bool] | None = None
        """The gate's read of whether he approved the call a prompt held (`mark_again`)."""
        self._held_calls: Callable[[], Iterable[HeldCall]] | None = None
        """The gate's held calls, read for the prompt a held send waits at now (`mark_again`)."""
        self._withdrawing = threading.local()
        """On the thread of the start's withdrawal of a held send (`_withdrawn`), that send's entry
        and draft (`hold`), and whether the gate, closing its prompt in that withdrawal, ended its
        hold (`ended`), since the gate tells a prompt closed unmade on the thread that closed it
        (`held_call_unmade`; reviewer's round-13 medium 1 on E4.3b)."""
        self._approved: set[tuple[int, str]] = set()
        """The held sends he had approved, by entry and the draft each sends: each the gate's held
        calls gave at the start as an approval's row (`hold_again`), and each he approved in this
        run, once carried out (`refused_held`), so that what the start tells of one it could not
        withdraw needs no second read of the open prompts (reviewer's round-13 medium 2 on
        E4.3b)."""
        self._chain = carry_out_request(
            fill=self._fill,
            pick=self._pick,
            build=self._build,
            submit=self._confirm,
            answer=self._answer,
        )

    def record_words(self, words: str, session: str) -> str:
        """Keeps his words as he gave them, in memory alone because they are content, and returns their
        request ID: a new one each time, because his asking again allows the work again. Each is
        numbered as it is made (`order_of`)."""
        request = str(uuid4())
        with self._words_lock:
            self._numbers[request] = len(self._numbers) + 1
            self._words[request] = words
            self._latest[session] = request
        return request

    def order_of(self, request: str | None) -> int | None:
        """The number of the request `request`, rising, from 1, in the order he gave his words in
        this run of the core, by which the "may have gone" mark of a draft's send passes only words
        he gave after it (reviewer's round-4 medium 1 on E4.3b); None for no request, or one this
        run did not make, which passes no such mark."""
        if request is None:
            return None
        with self._words_lock:
            return self._numbers.get(request)

    def last_number(self) -> int:
        """The highest number `order_of` has given in this run, 0 before any: the "may have gone"
        mark of a draft's send is set at it, so that only words he gives after its outcome became
        unknown pass it (reviewer's round-5 medium 1 on E4.3b)."""
        with self._words_lock:
            return len(self._numbers)

    def latest_request(self, session: str) -> str | None:
        """The ID of the last words he gave in the session."""
        return self._latest.get(session)

    def is_latest(self, request: str) -> bool:
        """Whether `request` is the last words he gave in any session."""
        return request in self._latest.values()

    def words_of(self, request: str) -> str | None:
        return self._words.get(request)

    def carry_out(self, request: Request, asked_by: Asker) -> Answer:
        """Every error of the product's own comes back as an answer; any other is raised. Carried out
        for his words, or for a setting's run, which no words of his cover and which only a setting or
        he at a prompt can approve (`docs/design/requests.md`, "from E6")."""
        if not asked_by.request and not asked_by.setting_run:
            return NotDone(Reason.NO_WORDS, "No words of his ask for this, so it was not done.")
        one_item = isinstance(request, _ONE_ITEM_FILING)
        # A setting's run has no request of his, so its one filing is counted by the run, as R-93
        # counts; the check above gives one of the two.
        filer = (
            ("request", asked_by.request)
            if asked_by.request
            else ("run", asked_by.setting_run or "")
        )
        if one_item and not self._take_one_filing(filer):
            return NotDone(Reason.NOT_FOUND_OR_INVALID, ONE_AT_A_TIME)
        try:
            answer = run(self._chain, _Asked(request, asked_by))
        except PRODUCT_ERRORS as error:
            answer = answer_to(error)
            if isinstance(request, SendDraft):
                # Refused before the gate, it says where the draft is, as a held send does
                # (reviewer's round-4 review of lane-e/e4.3b, low 2). Where `_fill`'s read of his
                # zone, the one step before the draft is read, refused this call, nothing showed
                # the draft (its round-5 review, low 6); that is marked on this call's error, not
                # read from the zone kept, which another send may have filled meanwhile (its
                # round-6 review, low 9).
                answer = in_his_drafts(answer, error, reached=not _zone_refused(error))
        # Any other error leaves the request's one filing taken, because the move may have happened.
        if one_item and isinstance(answer, NotDone):
            with self._filed_one_lock:
                self._filed_one.discard(filer)
        return answer

    def _take_one_filing(self, filer: tuple[str, str]) -> bool:
        """Takes the one message `filer`, his request or a setting's run, may file by a one-item
        kind, before any call, so that two at once cannot both pass; False where it was taken
        already. A filing that ends not done gives it back."""
        with self._filed_one_lock:
            if filer in self._filed_one:
                return False
            self._filed_one.add(filer)
            return True

    def held_call_ended(self, call: Call, ended: Result | Exception) -> None:
        """For `writes.resume_held`, which logs an error this raises. A call that ended unmade ends
        its prepared entry's held send, so that the draft can be sent or revised again, where it
        failed for certain (`failed_for_certain`); one whose outcome is unknown, or that ended in
        any other error, a bug's included, ends it with a mark by which a later send of it under
        words he gave before now is refused, because it may have gone (reviewer's round-2 medium 5,
        round-5 mediums 1 and 3 on E4.3b), and one whose copy Sent Items holds marks the entry as
        a done send marks it, with what became of it told after what he is told of the send
        (round-3 medium 1), a bug's error included, which is then told as gone, not as failed
        (round-6 low 5)."""
        marked: Marked | None = None
        if (
            call.prepared is not None
            and isinstance(ended, Exception)
            and not failed_for_certain(ended)
        ):
            # `OutcomeUnknown` or a bug's error: the send may have gone, so its kept send stays
            # and it is never released (reviewer's round-5 medium 3 on E4.3b).
            marked = send_ended_unknown(
                self._prepared,
                call.prepared,
                draft_sent_by(call),
                self.last_number,
                ended,
            )
        elif call.prepared is not None and isinstance(ended, Exception):
            self._prepared.release_send(call.prepared, draft_sent_by(call))
        if call.prepared is not None and isinstance(ended, Held):
            # Asked again, at a new prompt: the same call's hold now waits there.
            self._prepared.held_at(call.prepared, draft_sent_by(call), ended.prompt)
        match ended:
            case M365Error():
                own = _own_answer(_refused_by(call.kind, self._table), ended)
                answer = answer_to(ended) if own is None else own
                if self._sends_a_draft(call.command):
                    answer = in_his_drafts(answer, ended)
                went_note = None if marked is None else sent_note(marked)
                if went_note is not None and isinstance(answer, MayHaveHappened):
                    answer = replace(answer, text=f"{answer.text} {went_note}")
                self._tell_him(call, answer)
            case _RefusedAgain():
                # Its refusal was told when it was first refused (reviewer's round-11 high 1).
                _log.info("a held send of prepared work refused before was refused again")
            case _HeldNotSent():
                self._tell_him(call, NotDone(Reason.NOT_FOUND_OR_INVALID, str(ended)))
            case PromptNotBuilt() | RepeatRefused():
                answer = answer_to(ended)
                if self._sends_a_draft(call.command):
                    answer = in_his_drafts(answer, ended)
                self._tell_him(call, answer)
            case WithdrawnByStop():
                # His stop's own reply and the run's report say it; nothing was sent (finding 4).
                _log.info("a held call his stop withdrew was not made")
            case Exception():
                if marked is not None:
                    # Its copy is in Sent Items, so it went and its entry was marked: he is told
                    # so, as on the `OutcomeUnknown` path (reviewer's round-6 low 5 on E4.3b).
                    self._tell_him(call, MayHaveHappened(went_text(marked)))
                else:
                    self._tell_him(
                        call, MayHaveHappened("It failed in a way that was not foreseen.")
                    )
                raise ended
            case _:
                read = partial(_read_held, call, self._table)
                before = partial(_held_before, call, self._table)
                self._tell_him(call, self._answered(call, ended, read, before))

    def hold_again(self, held: Iterable[HeldCall]) -> None:
        """For the core's start, before any tool is served and before `writes.resume_held` hands
        calls back: holds again each prepared entry's send whose call the gate still holds, given
        by `Gate.held_calls` with the prompt it waits at, so that a restart forgets no hold
        (reviewer's round-2 high 1 on E4.3b). A call that names an entry that is gone holds
        nothing. Each held as his approval's row, which `Gate.held_calls` marks, as any with no
        prompt is, is kept as approved (`_approved`; reviewer's round-13 medium 2); a plain pair,
        which does not say, is no `HeldCall` (round-14 low 1). One not of two places raises
        `ValueError`, as unpacking it did, before it is read (round-16 medium 2)."""
        for each in held:
            if len(each) != 2:
                raise ValueError(f"a held call has two places, not {len(each)}")
            prompt, call = each[0], each[1]
            if call.prepared is not None:
                sends = draft_sent_by(call)
                self._prepared.hold_again(call.prepared, sends, prompt)
                if sends is not None and (prompt is None or each.approved):
                    self._approved.add((call.prepared, sends))

    def mark_again(
        self,
        ended: Callable[[str], bool | None],
        went: Collection[str],
        look: Callable[[str], bool | None] | None = None,
        tell_unknown: Callable[[KeptSend], None] | None = None,
        *,
        withdraw: Callable[[int], None] | None = None,
        tell_withdrawn: Callable[[KeptSend], None] | None = None,
        tell_not_withdrawn: Callable[[KeptSend, bool], None] | None = None,
        approved_at: Callable[[int], bool] | None = None,
        held_calls: Callable[[], Iterable[HeldCall]] | None = None,
    ) -> None:
        """For the core's start, once `hold_again` has run and before any tool is served or any
        held call is handed back: for each prepared entry, each send the store keeps of it whose
        call is not held again is read (reviewer's round-6 medium 1 on E4.3b). Where for any of
        them `ended` says the gate's approval of the send of that draft was used (True), the store
        kept that Sent Items showed it went, or the start found its copy in Sent Items or the
        records (`went`, the drafts of the sends a stop cut off that went, and `look`, the start's
        read for the send of a draft whose outcome `ended` says is unknown), the entry is marked as
        a done send marks it, so that a mark lost before the stop is made now, and he is told
        nothing new; else where any send's outcome is unknown (False) and its copy was not found,
        as for one a stop cut off, it keeps the "may have gone" mark, which each request of the new
        run passes (lane-e's choice 1); a send whose call the gate holds no more is forgotten
        (reviewer's round-3 mediums 2 and 3, round-4 medium 2, on E4.3b). Where `look` cannot tell
        (None, or it raises), and no send of the entry went, the first such send is handed to
        `tell_unknown`, which tells him at the start that Sent Items could not be checked for it and
        it may have gone, before the mark is kept, so that he is told of each such mark (round-5
        medium 4, round-6 high 1); where that notice fails, the mark is kept untold, which no
        request passes until a refusal has told him (round-6 low 4).

        Each send that went is tried in turn, and each is recorded as gone: where the entry no
        longer holds what it carried, only its row is dropped; where a send of the entry is held,
        its row is kept as gone, for the entry to be marked once the held send ends (round-7
        medium 3, round-8 medium 1). An entry none of whose sends that went marked it, held or
        not, is read for its sends of unknown outcome as one with none that went, so that he is
        told of them and the mark is kept (round-8 low 4). Where a send of the entry is held again
        over the restart, and any of its kept sends that went carried what the entry holds now,
        the held send is first withdrawn by `withdraw`, given the prompt it waits at, so that no
        second copy goes, and he is told by `tell_withdrawn` of that send, before the sends that
        went mark the entry (round-7 medium 1, round-8 medium 1); where either is not given, or
        the held send waits at no prompt, or `withdraw` raises, it is left held, and the entry
        marked once it ends, as before; except where `withdraw` raises or the held send waits at
        no prompt and `tell_not_withdrawn` is given: he is told by it of that send, given whether he
        had approved it (`_approved`), the hold ends, the entry is marked now, and the held send, when he approves it, is refused before its
        call is made (`refused_held`; lane-e's ruling on the reviewer's round-10 medium 1). Where
        the mark of a send that went cannot be saved, each
        send that went is recorded as gone and the entry left unsettled, for each later send or
        revision to settle it again first (`Prepared.unsettled_at_start`; lane-e's ruling on the
        reviewer's round-10 medium 2). First the kept
        sends' records that they ended unknown in the last run, read by the start's notices of the
        calls cut off, are ended, and the rows kept past their entry's mark for them are dropped,
        with nothing told: no restart cut those sends off (round-7 high 1). Where the kept sends
        cannot be read, every entry is left unsettled as "not read", since which have kept sends
        cannot be told, and all this is tried again first before each later send or revision of
        any entry, which is refused as not checked while the read fails; once it works, each entry
        is settled as here (`Prepared.unread_at_start`; reviewer's round-11 medium 3). Where the
        held send ends meanwhile, refused by him or dropped by the gate, as it can while a retry of
        that read runs, he is told nothing of it (reviewer's round-13 medium 1). `approved_at`, the
        gate's `Gate.approved_at`, says whether he approved the call a prompt held, so that a send
        he approved is told as approved from the moment his approval is kept (reviewer's round-15
        medium 1), and `held_calls`, the gate's `Gate.held_calls`, gives the prompt the held send
        waits at now, so that one the sweep asked again is withdrawn there (round-15 medium 2)."""
        self._withdraw = withdraw
        self._approved_at = approved_at
        self._held_calls = held_calls
        settle = partial(
            self._settle_kept,
            ended=ended,
            went=went,
            look=look,
            tell_unknown=tell_unknown,
            withdraw=withdraw,
            tell_withdrawn=tell_withdrawn,
            tell_not_withdrawn=tell_not_withdrawn,
        )

        def read_again() -> None:
            """The start's read and settling of the kept sends, tried again; raises where the
            read still fails."""
            self._prepared.clear_ended_unknown()
            settle(self._prepared.kept_sends())

        self._prepared.clear_ended_unknown()
        try:
            kept_sends = self._prepared.kept_sends()
        except Exception:
            # Which entries have kept sends cannot be told, so every entry is left unsettled, and
            # each send or revision tries this again first (reviewer's round-11 medium 3).
            _log.exception("the kept sends of prepared work could not be read")
            self._prepared.unread_at_start(read_again)
            return
        settle(kept_sends)

    def _settle_kept(
        self,
        kept_sends: list[KeptSend],
        *,
        ended: Callable[[str], bool | None],
        went: Collection[str],
        look: Callable[[str], bool | None] | None,
        tell_unknown: Callable[[KeptSend], None] | None,
        withdraw: Callable[[int], None] | None,
        tell_withdrawn: Callable[[KeptSend], None] | None,
        tell_not_withdrawn: Callable[[KeptSend, bool], None] | None,
    ) -> None:
        """`mark_again`'s settling of the kept sends it read, `kept_sends`, entry by entry."""
        by_entry: dict[int, list[KeptSend]] = {}
        for kept in kept_sends:
            by_entry.setdefault(kept.number, []).append(kept)
        for number, sends in by_entry.items():
            held = self._prepared.held_draft(number)
            gone: list[KeptSend] = []
            # The drafts of the sends that went whose copy was found, or the store kept as gone.
            found: set[str] = set()
            unknown: list[KeptSend] = []
            untold: list[KeptSend] = []
            for kept in sends:
                if held is not None and kept.draft == held:
                    continue  # Its own call is handed back, and ends it.
                outcome = self._outcome_at_start(kept, ended, went, look)
                if outcome is True or outcome == "used":
                    gone.append(kept)
                    if outcome is True:
                        found.add(kept.draft)
                elif outcome is None:
                    self._prepared.drop_kept_send(number, kept.draft)
                else:
                    unknown.append(kept)
                    if outcome == "cannot tell":
                        untold.append(kept)
            if gone and held is not None:
                holding = [
                    kept for kept in gone if self._prepared.holds_what_went(number, kept.draft)
                ]
                prompt = self._prepared.held_prompt(number, held)
                tried: list[int] = []
                if (
                    holding
                    and not self._withdrawn(
                        number, held, prompt, holding[0], withdraw, tell_withdrawn, tried
                    )
                    and withdraw is not None
                    and tell_withdrawn is not None
                    and tell_not_withdrawn is not None
                ):
                    self._not_withdrawn(number, held, holding[0], tell_not_withdrawn, tried)
            marked = False
            for kept in gone:
                at_start = self._prepared.sent_at_start(
                    number, kept.draft, found=kept.draft in found
                )
                if at_start is Marked.NOT_SAVED:
                    # Each send that went is kept as gone, and the entry left for `_settle_went`,
                    # so that no retry of this mark drops a later one's row (lane-e's ruling on
                    # the reviewer's round-10 medium 2 on E4.3b). Its unknown sends are still
                    # read below, since it may yet be settled with none of them marking it.
                    self._prepared.unsettled_at_start(
                        number, [each.draft for each in gone], found=found
                    )
                    break
                if at_start not in (Marked.CHANGED, Marked.ANOTHER_SEND):
                    marked = True
                    break
            if not marked and unknown:
                told = True
                if untold and tell_unknown is not None:
                    try:
                        tell_unknown(untold[0])
                    except Exception:
                        _log.exception("that the send of prepared work %s may have gone could"
                                       " not be told", number)
                        told = False
                self._prepared.may_have_gone_at_start(number, told=told)

    def _withdrawn(
        self,
        number: int,
        held: str,
        prompt: int | None,
        gone: KeptSend,
        withdraw: Callable[[int], None] | None,
        tell_withdrawn: Callable[[KeptSend], None] | None,
        tried: list[int],
    ) -> bool:
        """`mark_again`'s withdrawal of the entry's send held again over the restart, the call
        that sends the draft `held`, waiting at `prompt`, where its kept send `gone` went and
        carried what the entry holds now: withdrawn, and he is told, before the entry is marked, so
        that its subject can be read; the caller then marks it (reviewer's round-7 and round-8
        mediums 1 on E4.3b). False, with nothing done, where it cannot be withdrawn. Where the hold
        ended meanwhile, his refusal or the gate's sweep closing its prompt before this withdrawal
        did, True with nothing told: only a hold this withdrawal ended is told withdrawn, its
        prompt closed by it, as the gate says on this thread (`held_call_unmade`), or, for a send he
        had approved (`_approved`), whose prompt is closed, its hold ended here (reviewer's
        round-13 medium 1; medium 2). Where the gate's sweep asked it again at a new prompt after
        `held_prompt` read `prompt`, it is withdrawn at that prompt too, so that no prompt is left
        open that could only be refused, and told as withdrawn where that closes it; where that
        withdrawal raises, False, as for any (reviewer's round-14 medium 2). The prompt it waits at
        now is read from the gate (`held_calls`), which has it from the moment the sweep's new
        prompt is kept, before the sweep moves the hold to it (reviewer's round-15 medium 2). Each
        prompt tried is put in `tried`, for `_not_withdrawn`."""
        if withdraw is None or tell_withdrawn is None or prompt is None:
            return False
        tried.append(prompt)
        if not self._withdraw_at(number, held, prompt, withdraw):
            return False
        ended: bool = self._withdrawing.ended
        anew = self._held_now(number, held, tried)
        while not ended and anew is not None:
            # The sweep asked it again at a new prompt after `held_prompt` read it: withdrawn
            # there too, so that no prompt is left open that could only be refused (reviewer's
            # round-14 and round-15 mediums 2 on E4.3b).
            tried.append(anew)
            if not self._withdraw_at(number, held, anew, withdraw):
                return False
            ended = self._withdrawing.ended
            anew = self._held_now(number, held, tried)
        # Where the gate did not close it unmade, as for an approval not yet used.
        released = self._prepared.release_send(number, held)
        if not ended and not (released and self._was_approved(number, held, tried)):
            return True  # It ended meanwhile, not by this withdrawal: nothing is told of it.
        try:
            tell_withdrawn(gone)
        except Exception:
            _log.exception("that the send of prepared work %s was withdrawn could not be told",
                           number)
        return True

    def _withdraw_at(
        self, number: int, held: str, prompt: int, withdraw: Callable[[int], None]
    ) -> bool:
        """`_withdrawn`'s withdrawal of the held send at `prompt`, noting whether the gate closed
        it unmade on this thread (`held_call_unmade`); False, logged, where it raises."""
        self._withdrawing.hold = (number, held)
        self._withdrawing.ended = False
        try:
            withdraw(prompt)
        except Exception:
            _log.exception("the send of prepared work %s held over the restart could not be"
                           " withdrawn", number)
            return False
        finally:
            self._withdrawing.hold = None
        return True

    def _held_now(self, number: int, held: str, tried: Collection[int]) -> int | None:
        """A prompt, none of `tried`, at which the gate holds the entry's send of the draft `held`
        now, as its held calls give it (reviewer's round-15 medium 2 on E4.3b); without the
        gate's held calls, or where they cannot be read, which is logged, the prompt the
        prepared store has for it. None where there is none."""
        listed: Iterable[HeldCall] | None = None
        if self._held_calls is not None:
            try:
                listed = list(self._held_calls())
            except Exception:
                _log.exception("the gate's held calls could not be read for prepared work %s",
                               number)
        if listed is None:
            prompt = self._prepared.held_prompt(number, held)
            return None if prompt in tried else prompt
        for each in listed:
            at, call = each[0], each[1]
            if (
                at is not None
                and at not in tried
                and call.prepared == number
                and draft_sent_by(call) == held
            ):
                return at
        return None

    def _was_approved(self, number: int, held: str, prompts: Collection[int]) -> bool:
        """Whether he approved the entry's send of the draft `held`: as `_approved` keeps it, or,
        from the moment his approval is kept, before the gate tells of it (`held_call_approved`),
        as the gate says of any of `prompts` (`approved_at`; reviewer's round-15 medium 1 on
        E4.3b). Where the gate cannot say, which is logged, as `_approved` keeps it."""
        if (number, held) in self._approved:
            return True
        if self._approved_at is None:
            return False
        try:
            return any(self._approved_at(prompt) for prompt in prompts)
        except Exception:
            _log.exception("whether the send of prepared work %s was approved could not be read",
                           number)
            return False

    def _not_withdrawn(
        self,
        number: int,
        held: str,
        gone: KeptSend,
        tell_not_withdrawn: Callable[[KeptSend, bool], None],
        tried: Collection[int] = (),
    ) -> None:
        """`mark_again`'s end of the entry's send held again over the restart, the call that sends
        the draft `held`, where its kept send `gone` went and carried what the entry holds now but
        the held send could not be withdrawn: its hold ends, so that the caller
        marks the entry, whose mark, kept past it in the prepared store, refuses the held send when
        it is carried out, in this run or after a restart (`refused_held`; lane-e's ruling on the
        reviewer's round-10 medium 1, reviewer's round-11 high 1 on E4.3b); and he is told, before
        the entry is marked, so that its subject can be read. Where its hold ended meanwhile, by
        his refusal or the gate's sweep, nothing is told (reviewer's round-13 medium 1). He is
        told whether he had approved it (`_approved`; medium 2), which is known from the moment
        his approval is kept, before its call is handed over (`held_call_approved`; reviewer's
        round-14 medium 1), and, before then, from the moment it is kept, by the gate's read of the
        prompts its withdrawal tried, `tried` (`approved_at`; reviewer's round-15 medium 1), and of
        the prompt the gate's held calls show it waiting at, where that is none of them, as after
        the sweep asked it again there before its hold moved (`_held_now`; reviewer's round-16
        low 2)."""
        if not self._prepared.release_send(number, held, settle=False):
            return
        prompts = list(tried)
        anew = self._held_now(number, held, prompts)
        if anew is not None:
            prompts.append(anew)
        approved = self._was_approved(number, held, prompts)
        try:
            tell_not_withdrawn(gone, approved)
        except Exception:
            _log.exception("that the send of prepared work %s could not be withdrawn could not be"
                           " told", number)

    def refused_held(self, call: Call) -> bool | Exception | None:
        """For `writes.resume_held`'s `refuse`: whether a held send of a prepared draft, carried out
        now, whether he approved it in this run or the start handed it back, is refused before any
        read, message or `/send`, from what the prepared store keeps, so that it holds over a
        restart (`Prepared.held_refusal`; reviewer's round-11 high 1 on E4.3b). Where its entry
        was marked used by a send of it, it gives whether that send's copy was found, from which
        `writes` builds its refusal of a draft sent already, `SENT_AND_FOUND` or `SENT_ALREADY`;
        where that refusal was told before, an error by which it is refused with nothing told;
        where the entry is gone otherwise, an error told as a send of an entry gone is; and where
        whether an earlier send went cannot be checked, one told as `WENT_UNCHECKED`. Each refused
        call's approval is withdrawn at its prompt, so that no restart hands it back; where it
        has none, or that fails, which is logged, the next restart hands it back and it is refused
        again. Where `held_refusal` raises, as on an unforeseen error in settling the entry again,
        its approval is withdrawn as a refusal's is, and the error told as `UNCHECKED`'s is raised,
        from it, so that `writes` refuses the call, logs it and ends its approval whether or not
        its prompt is known (reviewer's round-12 low 5 on E4.3b). None for any other call."""
        if call.prepared is None:
            return None
        sends = draft_sent_by(call)
        if sends is None:
            return None
        # He approved it, in this run or before the stop (reviewer's round-13 medium 2 on E4.3b).
        self._approved.add((call.prepared, sends))
        try:
            refusal = self._prepared.held_refusal(call.prepared)
        except Exception as error:
            self._withdraw_refused(call.prepared, sends)
            raise _HeldNotSent(_HELD_UNCHECKED) from error
        if refusal is None:
            return None
        self._withdraw_refused(call.prepared, sends)
        match refusal:
            case HeldRefusal.SENT_AND_FOUND:
                return True
            case HeldRefusal.SENT:
                return False
            case HeldRefusal.TOLD:
                return _RefusedAgain("refused before, and told then")
            case HeldRefusal.GONE:
                return _HeldNotSent(entry_gone(call.prepared))
            case HeldRefusal.UNCHECKED:
                return _HeldNotSent(_HELD_UNCHECKED)

    def _withdraw_refused(self, number: int, sends: str) -> None:
        """Withdraws the approval of the refused held send of the draft `sends` of entry `number`
        at its prompt, where it is known; where that fails, it is logged."""
        prompt = self._prepared.prompt_of(number, sends)
        if prompt is not None and self._withdraw is not None:
            try:
                self._withdraw(prompt)
            except Exception:
                _log.exception("the approval of the refused send of prepared work %s could not be"
                               " withdrawn", number)

    @staticmethod
    def _outcome_at_start(
        kept: KeptSend,
        ended: Callable[[str], bool | None],
        went: Collection[str],
        look: Callable[[str], bool | None] | None,
    ) -> bool | Literal["cannot tell", "used"] | None:
        """`mark_again`'s reading of one kept send: True where it went and its copy was found, as
        the store kept it or Sent Items shows; "used" where it went, as the gate says or the store
        kept it, though its copy was not found; False where its outcome is unknown, "cannot
        tell" where it is unknown and `look` cannot tell, None where the gate holds its call no
        more."""
        try:
            outcome = True if kept.went or kept.draft in went else ended(kept.draft)
            if outcome is True and not (kept.found or kept.draft in went):
                outcome = "used"
        except Exception:
            _log.exception("the gate could not say how the send of prepared work %s ended",
                           kept.number)
            outcome = False  # Read as unknown, so that it is not sent again unasked.
        if outcome is not False or look is None:
            return outcome
        try:
            found = look(kept.draft)
        except Exception:
            _log.exception("Sent Items was not read for the send of prepared work %s", kept.number)
            found = None
        if found is None:
            return "cannot tell"
        return found

    def held_call_asked_anew(self, prompt: int, call: Call) -> None:
        """For `Gate.on_asked_anew`: a held send the sweep asked again waits at its new prompt, so
        that dropping that prompt unread ends its hold (reviewer's round-2 low 1 on E4.3b)."""
        if call.prepared is not None:
            self._prepared.held_at(call.prepared, draft_sent_by(call), prompt)

    def held_call_approved(self, prompt: int, call: Call) -> None:
        """For `Gate.on_approved`: he approved the held send at `prompt`, his approval kept and the
        call not yet handed over, so that a retry of the start's read of the kept sends running
        before `refused_held` does tells him of it as approved (`_approved`; reviewer's round-14
        medium 1 on E4.3b). Called on the thread that answered."""
        if call.prepared is not None:
            sends = draft_sent_by(call)
            if sends is not None:
                self._approved.add((call.prepared, sends))

    def held_call_unmade(self, prompt: int, call: Call | None) -> None:
        """For `Gate.on_unmade`: a prompt closed with its call not made, refused by him, withdrawn
        or dropped, ends the held send of the prepared entry it carried, so that the draft can be
        revised or sent again. Where the start's withdrawal on this thread closed it, that
        withdrawal is told it ended the hold (`_withdrawn`)."""
        ended = self._prepared.release_unmade(
            prompt,
            None if call is None else call.prepared,
            None if call is None else draft_sent_by(call),
        )
        if getattr(self._withdrawing, "hold", None) in ended:
            self._withdrawing.ended = True

    def _fill(self, asked: _Asked) -> _Asked:
        """No kind has a field he may leave open for a preference yet; E8.2 brings the preferences.
        A kind's `time_zone` that `Requests` fills gets his mailbox's IANA zone (M1), whatever the
        caller gave: a calendar kind's is read once for the request, and a draft's send's once for
        the life of this object. A read that fails is not kept, and refuses the request."""
        if isinstance(asked.request, SendDraft):
            zone = self._send_zone
            if zone is None:
                try:
                    zone = mailbox_zone(self._submit, asked.asked_by).key
                except BaseException as error:
                    _mark_zone_refused(error)  # On this call, which no other send shares.
                    raise
                self._send_zone = zone
            return replace(asked, request=replace(asked.request, time_zone=zone))
        if not any(
            each.name == "time_zone" and filled_by_requests(each) for each in fields(asked.request)
        ):
            return asked
        zone = mailbox_zone(self._submit, asked.asked_by)
        # `Any`: the check above, which the type checker cannot follow, says the kind has the field.
        filled = replace(cast(Any, asked.request), time_zone=zone.key)
        return replace(asked, request=filled)

    @property
    def _table(self) -> Mapping[type, _Entry]:
        """The shared table with this object's own entries over it."""
        return {**_CARRIED_OUT_BY, **self._given}

    def _pick(self, asked: _Asked) -> _Picked:
        return _Picked(asked, self._table[type(asked.request)])

    def _submit(self, call: Call) -> Result:
        """A call a kind makes while it builds its call, or runs whole, goes to `submit_unasked` too
        where work a setting started asks for it. Without `submit_unasked` such a call is refused,
        as `submit_unasked` refuses a write that cannot be put to him: nothing here can decide a
        write, and the requests may not tell a read from a write (CH-153), so a read is refused
        too.

        Raises `NoPermission` for that refusal."""
        if not call.asked_by.request:
            if self._submit_unasked is None:
                raise NoPermission(_NOT_WIRED)
            return run(self._submit_unasked, call)
        return run(self._submit_call, call)

    def _build(self, picked: _Picked) -> _Built | _BuiltWhole | _BuiltRun:
        asked = picked.asked
        match picked.by:
            case RunWhole(run=work, read=read_one):
                if self._many_items is None:
                    return _BuiltRun(None, read_one)
                steps = self._many_items.steps(self._submit)
                # `cast`: the table holds `RunWhole` for `FileMany` alone.
                request = cast(FileMany, asked.request)
                return _BuiltRun(partial(work, steps, request, asked.asked_by), read_one)
            case ReadWhole(run=read, held=read_held):
                kind = type(asked.request).__name__
                held: list[Held] = []

                def submit(call: Call) -> Result:
                    # At most one call is held, and it is the last (meta's review of F3, 2).
                    if held:
                        raise _AfterHeld(f"a call of {kind} after its held call")
                    # Named where the kind reads a held call, so that `held` reads it once made.
                    result = self._submit(call if read_held is None else replace(call, kind=kind))
                    if isinstance(result, Held):
                        held.append(result)
                    return result

                return _BuiltWhole(partial(read, submit, asked.request, asked.asked_by), kind, held)
            case OneCall(build=build, read=read_answer, refused=refused):
                built = build(self._submit, asked.request, asked.asked_by)
                call = replace(built, kind=type(asked.request).__name__)
                return _Built(call, partial(read_answer, asked.request), refused)

    def _confirm(self, built: _Built | _BuiltWhole | _BuiltRun) -> _Submitted | _Answered:
        if isinstance(built, _BuiltWhole):
            match _run_whole(built):
                case Held(prompt=prompt, changed=changed):
                    return _Answered(Waiting(prompt, changed))
                case MadeBefore(work=work):
                    return _Answered(AlreadyDone(None if work is None else work.finished))
                case GivenBefore(result=result, when=when):
                    return _Answered(AlreadyDone(when, result))
                case result:
                    return _Answered(Done(result))
        if isinstance(built, _BuiltRun):
            if built.run is None:
                return _Answered(NotDone(Reason.NOT_AVAILABLE, NOT_AVAILABLE))
            return _Answered(self._filed(built.run(), built.read))
        try:
            if built.call.asked_by.request:
                return _Submitted(built, self._submit(built.call))
            return self._confirm_unasked(built)
        except M365Error as error:
            answer = _own_answer(built.refused, error)
            if answer is None:
                raise
            return _Answered(answer)

    def _confirm_unasked(self, built: _Built) -> _Submitted | _Answered:
        """The call of a request that work a setting started asks for has no words of his, so it goes
        to `submit_unasked`, which carries a write out only where `deciding`, under the setting that
        started the run, finds a setting that approves it, or else once he approves it at a prompt
        (`docs/design/requests.md`, `carry_out`). Without it, nothing is carried out."""
        if self._submit_unasked is None:
            return _Answered(NotDone(Reason.NO_PERMISSION, _NOT_WIRED))
        return _Submitted(built, run(self._submit_unasked, built.call))

    def _answer(self, submitted: _Submitted | _Answered) -> Answer:
        match submitted:
            case _Answered(answer=answer):
                return answer
            case _Submitted(built=built, result=result):
                return self._answered(built.call, result, built.read)

    def _answered(
        self,
        call: Call,
        result: Result,
        read: Callable[[str], object],
        before: Callable[[], object] | None = None,
    ) -> Done | AlreadyDone | Waiting:
        """`before` reads what a call found done before gave, where its kind can say; it is run only
        for such a call."""
        match result:
            case Held(prompt=prompt, changed=changed):
                return Waiting(prompt, changed)
            case MadeBefore(work=work):
                note = self._remove_prepared(call)
                return AlreadyDone(
                    None if work is None else work.finished,
                    None if before is None else before(),
                    note,
                )
            case Made(answer=answer):
                note = self._remove_prepared(call)
                return Done(read(answer), note)

    def _filed(self, filed: Filed, read: Callable[[str], object]) -> Answer:
        """His answer to work on many items, with a note of the messages left in Deleted Items or
        set apart from the group, where there are any."""
        match filed:
            case NotFiled(text=text):
                reason = Reason.NOT_SHOWN if text == NOT_SHOWN else Reason.NOT_FOUND_OR_INVALID
                return NotDone(reason, text)
            case FiledOne(result=result, call=call, already_deleted=left):
                answer = self._answered(call, result, read)
                # The call's own note, such as Q-51's, is kept before the note of what was left.
                note = " ".join(filter(None, (answer.note, _note(left)))) or None
                return replace(answer, note=note)
            case GroupAsked(prompt=prompt, set_apart=set_apart, already_deleted=left):
                return Waiting(prompt, changed=False, note=_note(left, len(set_apart)))
            case RunEnded(end=end, already_deleted=left) if not end.done and not end.waiting:
                # Each message was not finished or not reached, so he is not told it was done.
                return NotDone(Reason.FAILED, " ".join(filter(None, (NOTHING_FILED, _note(left)))))
            case RunEnded(end=end, already_deleted=left):
                result = FiledMany(end.done, end.waiting, end.not_finished, end.not_reached)
                return Done(result, note=_note(left))

    def _remove_prepared(self, call: Call) -> str | None:
        """Marks the call's prepared entry used where it still holds what was sent, and returns what
        else he is told (`sent_note`). Never raises, because the call has been made."""
        if call.prepared is None:
            return None
        try:
            marked = self._prepared.mark_sent(call.prepared, draft_sent_by(call))
        except Exception:
            _log.exception("a prepared entry that was used could not be removed")
            marked = Marked.NOT_SAVED
        return sent_note(marked)


WENT = "Sent Items holds its copy, so it went."
"""What he is told of a held send that ended in a bug's error but whose copy Sent Items holds, as
the `OutcomeUnknown` path tells it (reviewer's round-6 low 5 on E4.3b), with `sent_note` after."""


def went_text(marked: Marked) -> str:
    """`WENT`, with what became of the sent draft's entry (`sent_note`) after it."""
    note = sent_note(marked)
    return WENT if note is None else f"{WENT} {note}"


_ZONE_REFUSED = "_stevens_zone_refused"


def _mark_zone_refused(error: BaseException) -> None:
    """Marks on `error` that the read of his zone for a draft's send raised it, before the draft
    was read (reviewer's round-6 low 9 on E4.3b)."""
    try:
        setattr(error, _ZONE_REFUSED, True)
    except AttributeError:  # An error that takes no attribute is read as one that came later.
        pass


def _zone_refused(error: BaseException) -> bool:
    return getattr(error, _ZONE_REFUSED, False) is True


def sent_note(marked: Marked) -> str | None:
    """What he is told of a sent draft's entry beside the send's answer: that it was already gone
    (Q-51), that it was changed and is kept, or that it could not be marked; None where it was
    marked used."""
    return _NOTES[marked]


_HELD_UNCHECKED = f"The draft was not sent: {WENT_UNCHECKED}."
"""A held send of a prepared draft refused because whether an earlier send of it went cannot be
checked (`Requests.refused_held`)."""


class _HeldNotSent(RepeatRefused):
    """A held send of a prepared draft refused before any call because its entry is gone, or
    whether an earlier send went cannot be checked (`Requests.refused_held`), its text the whole
    of what he is told, as a refusal of the send of a draft is told: a `RepeatRefused`, so that it
    reads as failed for certain (reviewer's round-11 high 1 on E4.3b)."""


class _RefusedAgain(RepeatRefused):
    """A held send of a prepared draft refused again, as a draft sent already, whose refusal was
    told when it was first refused, so that nothing is told now (reviewer's round-11 high 1 on
    E4.3b)."""


def in_his_drafts(answer: Answer, error: BaseException, *, reached: bool = True) -> Answer:
    """The answer to a draft's send that failed for certain says where the draft is (Q-37). Only a
    `NotDone` is certain: a send whose outcome is unknown may have gone.

    After a 404, on `/send` or on the read of the draft, and after a draft read again as no longer
    one (`NoLongerADraft`), the draft may not exist, so nothing is said of it. After any other
    `NotFoundOrInvalid`, a sender refusal made on the draft read again or Graph's refusal of `/send`
    such as a 400 or a 413, and after `PromptNotBuilt`, which a draft read as one gives, it is there:
    `IN_HIS_DRAFTS`. After any other failure it may have come before the draft was read again, so it
    should still be there unless he sent or deleted it in Outlook: `MAYBE_IN_HIS_DRAFTS`
    (reviewer's round-2 review of E4.3b, medium 3 and low 5). So is a refused read of the draft
    (`DraftNotRead`) other than a 404, which showed nothing of it (its round-3 review, low 2).

    With `reached` False, `error` was raised before the draft was read, such as by a refused read
    of his mailbox's zone, so whatever it is, a 404 included, it says nothing of the draft:
    `MAYBE_IN_HIS_DRAFTS` (its round-5 review, low 6)."""
    if not isinstance(answer, NotDone):
        return answer
    if not reached:
        there = False
    elif _no_draft_there(error):
        return answer
    else:
        there = isinstance(error, NotFoundOrInvalid | PromptNotBuilt) and not isinstance(
            error, DraftNotRead
        )
    text = answer.text.rstrip()
    stop = "" if text.endswith((".", "!", "?")) else "."
    return replace(answer, text=f"{text}{stop} {IN_HIS_DRAFTS if there else MAYBE_IN_HIS_DRAFTS}")


def _no_draft_there(error: BaseException) -> bool:
    """Whether `error` found the draft gone: Graph's 404, or a read of it as no longer a draft."""
    if isinstance(error, NoLongerADraft):
        return True
    return isinstance(error, NotFoundOrInvalid) and error.status == 404


def _note(left: int, set_apart: int = 0) -> str | None:
    """The fixed words for messages left in Deleted Items and messages set apart from the group;
    None where there are neither."""
    words = [
        each.of(count)
        for each, count in ((LEFT_IN_DELETED_ITEMS, left), (SET_APART, set_apart))
        if count
    ]
    return " ".join(words) or None


def _run_whole(built: _BuiltWhole) -> object:
    """The result of a read run whole; or, where it held a call, what `submit` gave for that call,
    whatever the kind went on to do or raise, because that call alone waits for his approval and no
    call after it is made. A kind that goes on is a defect, and is logged."""
    try:
        result = built.run()
    except Exception:
        if not built.held:
            raise
        _log.exception("a read run whole of kind %r raised after its held call", built.kind)
        return built.held[0]
    if built.held and result is not built.held[0]:
        _log.error("a read run whole of kind %r gave its own result after its held call", built.kind)
        return built.held[0]
    return result


def _read_by(
    name: str | None, table: Mapping[type, _Entry]
) -> OneCall[Any, Answer] | None:
    """The table's entry for the kind of request a call names, where that kind is carried out by one
    call."""
    return next(
        (
            by
            for kind, by in table.items()
            if kind.__name__ == name and isinstance(by, OneCall)
        ),
        None,
    )


def _refused_by(
    name: str | None, table: Mapping[type, _Entry]
) -> Callable[[M365Error], Answer | None] | None:
    """The `refused` hook of the kind of request a call names, whether it is carried out by one call
    or run whole; None where the kind has none."""
    return next(
        (
            by.refused
            for kind, by in table.items()
            if kind.__name__ == name and isinstance(by, OneCall | ReadWhole)
        ),
        None,
    )


def _own_answer(
    refused: Callable[[M365Error], Answer | None] | None, error: M365Error
) -> Answer | None:
    """The kind's own answer to a failed call, or None for the generic one. A kind is never given an
    outcome that is not known, because no answer may tell him a write was not done where it may have
    happened."""
    if refused is None or isinstance(error, OutcomeUnknown):
        return None
    return refused(error)


def _held_reader(
    call: Call, table: Mapping[type, _Entry]
) -> Callable[[Call, str], object] | None:
    """The `held` reader of the call's kind, where its kind has one."""
    return next(
        (
            by.held
            for kind, by in table.items()
            if kind.__name__ == call.kind and isinstance(by, ReadWhole) and by.held is not None
        ),
        None,
    )


def _held_before(
    call: Call, table: Mapping[type, _Entry]
) -> object:
    """What a held call found done before gave, read from the call alone by its kind's `held`
    reader, such as the path a save wrote; None where the kind has none or it cannot be read."""
    reader = _held_reader(call, table)
    if reader is None:
        return None
    try:
        return reader(call, "")
    except Exception:
        _log.exception("a held call of kind %r done before could not be read", call.kind)
        return None


def _read_held(
    call: Call, table: Mapping[type, _Entry], answer: str
) -> object:
    """A held call's result, read by its kind, which gets no request, because a held call has none.
    Never raises, because the call has been made."""
    whole = _held_reader(call, table)
    if whole is not None:
        try:
            return whole(call, answer)
        except Exception:
            _log.exception("the answer to a held call of kind %r could not be read", call.kind)
            return _nothing(answer)
    if call.kind is None:
        # No request kind made it, as with the draft-message chain's send of prepared work, so
        # there is no answer to read, and that is expected (rehearsal run 3).
        return _nothing(answer)
    by = _read_by(call.kind, table)
    if by is None:
        _log.warning(
            "a held call of kind %r has no kind that reads its answer, so it has no result",
            call.kind,
        )
        return _nothing(answer)
    try:
        return by.read(None, answer)
    except Exception:
        _log.exception("the answer to a held call of kind %r could not be read", call.kind)
        return _nothing(answer)


def _nothing(_: str) -> None:
    """The result of a held call whose answer is not read."""
    return None
