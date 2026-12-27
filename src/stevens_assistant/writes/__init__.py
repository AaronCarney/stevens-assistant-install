"""The write module: every call on his account or phone, a read included, is carried out by
`Writes.submit` (Stevens project, `docs/design/writes.md`)."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import stat
import tempfile
import threading
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePath
from typing import Any, Literal, cast, overload
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from stevens_assistant import deciding
from stevens_assistant.calls import Asker, Call, Command, Effect, ItemVersion, Message, Route
from stevens_assistant.gate import (
    Authorised,
    BarredSend,
    Gate,
    RepeatRefused,
    UnknownOutcome,
    Waiting,
)
from stevens_assistant.gate.digest import digest
from stevens_assistant.gate.rows import is_gated, row_of
from stevens_assistant.m365.errors import (
    M365Error,
    NoPermission,
    NotFoundOrInvalid,
    NotStarted,
    OutcomeUnknown,
    ProgramFailed,
    SignIn,
)
from stevens_assistant.m365.exchange import Exchange
from stevens_assistant.m365.mgraphctl import Mgraphctl
from stevens_assistant.m365.signins import SignIns
from stevens_assistant.m365.softeria import Softeria
from stevens_assistant.records import (
    NONE_NEEDED,
    MissingReason,
    MissingSentCopy,
    Outcome,
    PendingSentCopy,
    Records,
    SentCopy,
    Work,
    WorkEntry,
)
from stevens_assistant.settings.records import ConditionKind, ItemFacts, Part, Setting
from stevens_assistant.workfolder import WorkFolder
from stevens_assistant.writes.dry_run import (
    SHOWS_ITS_REQUESTS,
    DryRun,
    HttpRequest,
    read_requests,
    showing_requests,
)
from stevens_assistant.writes import holds
from stevens_assistant.writes.effects import (
    also_effects,
    deletes_an_event_alone,
    draft_sent,
    effect_after_read,
    effect_of,
    save_target,
    saves_over_a_file,
    without_his_zone,
)
from stevens_assistant.writes.from_others import as_written
from stevens_assistant.writes.messages import draft_in, read_draft
from stevens_assistant.writes.sent import (
    MARK_HEADER,
    SENT_COPY_DELAY,
    SENT_COPY_READS,
    creates_a_draft_to_send,
    draft_marked,
    drafts_read,
    read_sent_copy,
    sent_copy_in,
    text_hash,
    with_mark,
)
from stevens_assistant.writes.unknown_send import (
    CannotTell,
    InSentItems,
    NotFound,
    SendOutcomeUnknown,
    Went,
    create_key,
    found_in_sent_items,
    sent_items_read,
)

__all__ = [
    "MARK_HEADER",
    "AlreadyDone",
    "Barred",
    "Done",
    "DraftNotRead",
    "DryRun",
    "HttpRequest",
    "NoLongerADraft",
    "Result",
    "SentCopy",
    "Writes",
    "approval_left_in_use",
    "fields_hash_as_kept",
    "in_sent_items_of",
    "not_sent",
    "text_hash",
]

_SIGN_INS = {
    Route.MGRAPHCTL: SignIn.MGRAPHCTL,
    Route.SOFTERIA: SignIn.SOFTERIA,
    Route.EXCHANGE: SignIn.BROKER,
}

_TEXT_ON_STANDARD_INPUT = ("--body-file", "-")

_MAY_SEND = {
    Effect.SENDING,
    Effect.MEETING,
    Effect.ANSWERING,
    Effect.DELETING_AN_EVENT,
    Effect.SHARING_HIS_CALENDAR,
    Effect.CHANGING_AN_EVENT,
    Effect.UNKNOWN,
}
"""The effects whose call may tell someone, so a failure reported after it may follow a sent
message."""

_SENT_ALREADY = (
    "This draft was sent already, so it is not sent again. Its copy has not been found in Sent"
    " Items yet, so he can look for it there."
)
_SENT_AND_FOUND = (
    "This draft was sent already, and its copy was found in Sent Items, so it is not sent again."
    " He can find it in Sent Items."
)

_GOES_LATER = (
    "This draft's send was done already, and it is set to go at its send time, so it is not sent"
    " again. Until then only he can change or stop it, in Outlook."
)
_GOES_LATER_AT = (
    "This draft's send was done already, and it is set to go at {at}, so it is not sent again. Its"
    " copy cannot be in Sent Items before then, and until then only he can change or stop it, in"
    " Outlook."
)
_UNKNOWN_SEND = (
    "The outcome of this draft's earlier send is unknown, and Sent Items has not shown its copy,"
    " so it is not sent again. Only he can send it now, in Outlook, once he has looked for it in"
    " Sent Items."
)
_UNKNOWN_SEND_LATER = (
    "The outcome of this draft's earlier send is unknown, and Sent Items has not shown its copy,"
    " which cannot be there before the draft's send time, {at}, so it is not sent again. Only he"
    " can send it now, in Outlook, once he has looked for it in the Outbox, or in Sent Items after"
    " {at}."
)
_UNKNOWN_BUT_WENT = (
    "The outcome of this draft's earlier send was unknown, but its copy was found in Sent Items"
    " afterwards, so it went and is not sent again. He can find it in Sent Items."
)
"""What a repeat send refused before the gate tells him, one for each case: a send done before
whose copy the records have not found, one whose copy they found, a send done to go later whose
draft still waits, the same where the draft no longer reads as one but the records hold its send
time, an unknown send whose copy has not been found, the same for a draft that holds a
send time, and an unknown send whose copy was found after (meta's merge review of E4.3, writes item
1; meta's review of E4.3's fix round, fault 5). Each says what he can do now, and where the product
never sends the draft again, that only he can. None says a copy is in Sent Items unless one was
found there, and a draft with a send time is looked for in the Outbox too, because its copy cannot
reach Sent Items before that time, which is given in his zone (meta's review of E4.3's second fix
round, faults D and E). Where the draft no longer reads as one, the send time is the one the
records hold (`_send_time_kept`; meta's review of its third fix round, item 7)."""

_STOPS = (KeyboardInterrupt, SystemExit)
"""What ends the process. A send cut off by one is left for the next start to look for; any other
error, a cancellation in a process that goes on included, ends the send there (meta's review of
E4.3's fix round, fault 9)."""

_ADDRESSES_UNREAD = (
    "the draft names a sender, and his addresses could not be read to check it is his"
)
"""What a send is refused with where it names a sender that is not his configured address and his
mailbox's addresses could not be read, so that it cannot be told whether the sender is his
(`_sender_refused`)."""

_PROGRAM_ERRORS = (OSError, ValueError, EOFError)
"""What a route can raise outside the product's errors from its program and the reading of its
answer, such as a broken pipe, a time-out or text that cannot be decoded. A send that ends in one
is unknown, as one that ends in `ProgramFailed` is: each is raised after the program started,
because a route raises only `NotStarted` before the start, and that ends failed; any other error is
a bug, which reaches the caller as itself after the send is ended as unknown (meta's merge review
of E4.3, writes item 2; meta's review of E4.3's fix round, faults 2 and 3; meta's review of its
second fix round, fault A)."""

_PROGRAM_ERROR_TEXT = (
    "the program that sends mail failed in a way it does not report, so whether this message went"
    " is not known"
)
"""What he is told of a send that ended in one of `_PROGRAM_ERRORS`, in place of its raw text."""

_log = logging.getLogger(__name__)

_FIELD_READ = {
    ConditionKind.SENDER_ADDRESS: "sender",
    ConditionKind.SENDER_DOMAIN: "sender domain",
    ConditionKind.RECIPIENT: "recipients",
    ConditionKind.FOLDER: "folder",
    ConditionKind.SUBJECT_WORDS: "subject",
    ConditionKind.ITEM_KIND: "kind",
    ConditionKind.TAG: "tags",
    ConditionKind.TIME_WINDOW: "at",
    ConditionKind.COUNT: "count",
}
"""The field each kind of condition reads (`Condition.matches`), as `_as_compared` names it."""


class _NotHeld(ValueError):
    """A setting's write that comes with no action and is not a held call he approved
    (`Writes._fields_read`). `submit` and the dry run first look for the same write done before or
    of unknown outcome under the setting's key, with the call's kept fields; where neither is found,
    the write is not refused but judged with no fields, keyed by its run, with no action, so that
    only he can approve it (the lead's ruling 3 on the merge of main). Never raised out of
    `Writes`."""


OUTSIDE_THE_FOLDER = (
    "A file is saved only into the working folder itself, so this one was not saved: open the message"
    " or the event in Outlook to get it."
)
"""Why a save outside the working folder, or into a folder inside it, is refused, and where he gets
the file instead (plan E4.4, outcome 2; assistant CH-17)."""

TAKEN = "a save's target is taken, or cannot be checked"
"""Why a save is refused whose target holds a file or a link, found before the call or when the
saved file is put at its name."""


class NoLongerADraft(NotFoundOrInvalid):
    """The draft a send names read back as no longer a draft: it was sent, or moved out of Drafts,
    so it is not said to be in his Drafts. The sender refusals and Graph's refusals of `/send` other
    than its 404 are plain `NotFoundOrInvalid`, raised where the draft is there (reviewer's round-2
    review of E4.3b, medium 3)."""


class DraftNotRead(NotFoundOrInvalid):
    """The read of the draft a send names, its read back after the create or its read again before
    `/send`, was refused, by Graph or by mgraphctl with no status. It keeps the refusal's `status`.
    Nothing showed the draft is there, so it is not said plainly to be in his Drafts, as it is after
    a sender refusal or Graph's refusal of `/send` (reviewer's round-3 review of E4.3b, low 2)."""

    @classmethod
    def of(cls, refused: NotFoundOrInvalid) -> DraftNotRead:
        """`refused`, marked as a refused read of the draft, with its status."""
        marked = cls(str(refused))
        marked.status = refused.status
        return marked


@dataclass(frozen=True)
class Done:
    """The call was made."""

    answer: str
    """What the route returned."""
    items: tuple[ItemVersion, ...]
    """The item the answer names, or else the call's own."""


@dataclass(frozen=True)
class AlreadyDone:
    """The call was not made, because its work was done before."""

    work: Work | None
    """The entry of that work; None where the result was reached some other way."""


@dataclass(frozen=True)
class Barred:
    """The call was not made, and he was not asked: it is a message a setting would send without
    asking that the send check bars (unasked-work R-206). Its work entry records it as not done."""

    work: int
    """The number of the work entry that records it as not done."""
    setting_id: str | None
    setting_version: int | None
    part_id: str | None
    limit: str | None
    """R-90, R-204 or R-205."""


_RENEWAL_READS = {
    SignIn.MGRAPHCTL: Command(Route.MGRAPHCTL, "api", ("GET", "/me?$select=id", "--json")),
    SignIn.SOFTERIA: Command.of_inputs(Route.SOFTERIA, "get-current-user", {}),
}
"""The fixed read `Writes.renew` makes for each program's sign-in: `api GET` rather than `status`,
which answers from the cached token, and `get-current-user` rather than `verify-login`, which reports
a failure as an ordinary result (Stevens project, `docs/areas/assistant/design/sign-ins.md`, Order
of steps, 3)."""


class _Renewing(threading.local):
    """The one call `renew` built and is carrying out on this thread, which alone step 2 does not
    refuse for its sign-in being marked."""

    call: Call | None = None


type Result = Done | AlreadyDone | Waiting
"""What `submit` answers for a call that comes with no action, which only he approves and which is
never barred."""


class Writes:
    """Made once, at the core's start.

    `result_holds` has, for each effect that can be tested so, whether a call's result already
    holds, whoever reached it; with none given, the checks of `holds` on `records`. `own_addresses`
    gives his mailbox's addresses, which the core reads once and keeps, and `configured_addresses`
    the address his profile configures; a send of a draft whose `from` is none of them is refused
    (writing spec R-349). Where his mailbox's addresses could not be read, a send of a draft that
    names a `from` other than a configured address is refused as his addresses unread.
    """

    def __init__(
        self,
        *,
        gate: Gate,
        records: Records,
        signins: SignIns,
        mgraphctl: Mgraphctl,
        softeria: Softeria,
        exchange: Exchange,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        result_holds: Mapping[Effect, Callable[[Call], bool]] | None = None,
        work_folder: WorkFolder | None = None,
        settings: deciding.SettingsSource | None = None,
        later: Callable[[float, Callable[[], None]], None] | None = None,
        own_addresses: Callable[[], Sequence[str]] = tuple,
        configured_addresses: Sequence[str] = (),
        unasked_action: Callable[[Call, Effect], deciding.Action | None] | None = None,
        decide: Callable[[deciding.Action], deciding.Decision] | None = None,
    ) -> None:
        self._own_addresses = own_addresses
        """The addresses read from his mailbox; none where the read failed."""
        self._configured_addresses = tuple(configured_addresses)
        """The address his profile configures, which is his whatever the read of his mailbox
        does."""
        self._unasked_action = unasked_action
        """For `submit_unasked`: the action a call carries out under the setting that started its
        run, with the item's fields its conditions read; None where it cannot be told."""
        self._decide = decide
        """For `submit_unasked`: `deciding.decide`, bound to his settings and his mailbox's
        addresses."""
        self._gate = gate
        self._records = records
        self._signins = signins
        self._mgraphctl = mgraphctl
        self._softeria = softeria
        self._exchange = exchange
        self._clock = clock
        self._result_holds = holds.result_holds(records) if result_holds is None else result_holds
        self._work_folder = work_folder
        """The sessions' working folder, into which C22's save is a read (`effects.effect_of`)."""
        self._later = later or self._on_timer
        """Runs work after a delay in seconds, off the caller's thread. What it holds is lost when
        the process ends or `close` runs, so each read put off is also a pending row in the records
        (`resume_sent_copy_reads`)."""
        self._timers: set[threading.Timer] = set()
        """The timers `_on_timer` started whose work has not ended."""
        self._timers_lock = threading.Lock()
        self._closed = False
        """Whether `close` has run, after which `_on_timer` starts no timer."""
        self._settings = settings
        """His settings, whose conditions say which item fields a setting's write is judged by; with
        none, no field counts (`_fields_read`)."""
        self._under_way: set[str] = set()
        """The idempotency keys of the writes being submitted now."""
        self._one_ended = threading.Condition()
        self._found_went: set[int] = set()
        """The work entries of unknown sends whose copy this process found in Sent Items, as it
        ended or at the core's start (`look_for_cut_off`), so that a repeat is told it went. It is
        lost when the process ends; a sent copy recorded for the entry says the same after."""
        self._approval_left_in_use: dict[str, int] = {}
        """The work entry of each send, by its key, whose outcome turned unknown and whose approval
        was left in use because the records could not end its work entry or the gate could not end
        the approval (`_end_unknown_send`), so that its error says so (`approval_left_in_use`).
        Where the records could not end the entry, a repeat is refused by it while this process
        runs (`_unknown_refused`)."""
        self._submits = threading.local()
        """Each thread's `submit`s under way, innermost last, each with whether its write's route
        has been called, so that an error raised after the route returns is not tagged as not sent
        (reviewer's round-7 medium 2 on E4.3b)."""
        self._renewing = _Renewing()

    def close(self) -> None:
        """Cancels each read put off on a timer of its own that has not begun, and waits for one
        under way to end, so that none is made on stores the core closes after this; from then on a
        read put off starts no timer (reviewer's review of E4.3's round 6, item 10). Each read's
        pending row stays in the records, so that the next start puts it off again
        (`resume_sent_copy_reads`). Work given to a `later` passed in is the caller's to end."""
        with self._timers_lock:
            self._closed = True
            timers = list(self._timers)
        for timer in timers:
            timer.cancel()
        for timer in timers:
            if timer is not threading.current_thread():
                timer.join()

    def _on_timer(self, delay: float, work: Callable[[], None]) -> None:
        """Runs `work` after `delay` seconds on a timer `close` can cancel; nothing once `close`
        has run."""

        def run() -> None:
            try:
                work()
            finally:
                with self._timers_lock:
                    self._timers.discard(timer)

        with self._timers_lock:
            if self._closed:
                return
            timer = threading.Timer(delay, run)
            timer.name = "sent-copy-read"
            timer.daemon = True
            self._timers.add(timer)
            timer.start()

    def resume_held(
        self,
        tell: Callable[[Call, Result | Exception], None],
        refuse: Callable[[Call], bool | Exception | None] | None = None,
    ) -> None:
        """Submits again each call he approved before the stop, and from then on each he approves,
        once `gate.mark_cut_off` has run. `tell` gets each such call with its result or the error it
        raised. Where `refuse` gives True or False for a call, the call is not submitted, so that
        no route is called for it, and `tell` gets the refusal of a draft sent already instead,
        whose copy was found (True) or not (False); `requests` reads no text of `writes`, so the
        refusal is built here. Where it gives an error, the call is not submitted either, and
        `tell` gets that error. The core passes `Requests.refused_held`, which refuses the held
        send of a prepared draft whose entry is no longer in his prepared work, or whose earlier
        send cannot be checked (lane-e's ruling on the reviewer's round-10 medium 1, reviewer's
        round-11 high 1 on E4.3b). Where `refuse` raises, the call is refused too, not submitted:
        the error is logged, its approval ended as a refusal's is (`Gate.spend`), so that no later
        hand-back makes it, and `tell` gets that error, tagged as raised before any route was
        called (`not_sent`; reviewer's round-12 low 5 on E4.3b)."""

        def carry_out(call: Call) -> None:
            refused: Exception | None = None
            if refuse is not None:
                try:
                    found = refuse(call)
                except Exception as error:
                    _log.exception("whether a held call is refused could not be told")
                    _tag(error, _NOT_SENT)
                    refused = error
                    try:
                        self._gate.spend(call, effect_of(call.command, self._work_folder))
                    except Exception:
                        _log.exception("the approval of a held call refused could not be ended")
                else:
                    if isinstance(found, Exception):
                        refused = found
                    elif found is not None:
                        refused = RepeatRefused(
                            _SENT_AND_FOUND if found else _SENT_ALREADY, went=True)
            try:
                # With no action: `_fields_read` asks the gate.
                answer = refused if refused is not None else self.submit(call)
            except Exception as error:
                answer = error
            try:
                tell(call, answer)
            except Exception:  # The gate has more calls to hand over, and this one has ended.
                _log.exception("the end of a held call could not be told")

        self._gate.hand_back(carry_out)

    def resume_sent_copy_reads(self) -> None:
        """Puts off again each read of a sent copy still pending when the process last ended, which
        the core runs at its start beside `resume_held` (`docs/design/sends.md`, Order of steps, step
        4). Where some of its reads are still ahead, a read whose time has passed is made at once, as
        the latest of its reads already due, so that the reads after it keep their times. Where the
        time of every read has passed, the bounded reads begin again from the start, the first 20
        seconds after it, so that one failed read at the start does not record the copy missing for
        good (meta's merge review of E4.3, rest half item 3)."""
        now = self._clock()
        for pending in self._records.pending_sent_copies():
            times = _read_times(pending)
            if times[-1] <= now:
                again = replace(pending, due=now + timedelta(seconds=SENT_COPY_DELAY))
                self._put_off_read(again, 0)
                continue
            passed = [at for at, when in enumerate(times) if when <= now]
            self._put_off_read(pending, passed[-1] if passed else 0)

    @overload
    def submit(self, call: Call, dry_run: Literal[False] = False) -> Result: ...

    @overload
    def submit(
        self, call: Call, dry_run: Literal[False] = False, *, action: deciding.Action
    ) -> Result | Barred: ...

    @overload
    def submit(
        self, call: Call, dry_run: Literal[True], *, action: deciding.Action | None = None
    ) -> DryRun: ...

    def submit(
        self, call: Call, dry_run: bool = False, *, action: deciding.Action | None = None
    ) -> Result | Barred | DryRun:
        """Carries `call` out, unless it must wait for his approval or was done before. With
        `dry_run`, it only says what the call would do.

        A call that is not a read is first given to `from_others.as_written`, which takes every
        `from-others` mark out of its command and content, keeping the text inside, and refuses with
        `NotFoundOrInvalid` one that holds the line a read tool gives in place of text it could not
        check, so that neither reaches his account (arrivals R-114). `submit_unasked` does the same.

        `action` is the action the call carries out, as its maker gave it to `deciding`; the gate
        asks `deciding` with it whether a setting approves the call. With none, only he can. Where
        `deciding` bars it, a message the send check stops, the call is not made, no prompt opens,
        and `bar` records it as not done (unasked-work R-206).

        Raises the product's errors, `NotFoundOrInvalid` for a save whose target is taken
        unless the same save was done before under the same key, which is answered `AlreadyDone`,
        for a send of a draft whose `from` is not his (writing spec R-349) and for a send of an item
        that is no longer a draft and was not sent before under the same request, `RepeatRefused`
        for a write made before whose outcome is unknown, gated or not (project R-127), and for a
        send of a draft that went or may have gone before under another request, and
        `PromptNotBuilt`; and `ValueError` for a read before the call that is not a read, for a call
        whose asker is not one request or one setting's run or not who asked for its action
        (`_check_asker`), and for a call whose action is a setting's that does not name that
        setting, its action's row: a run that names no setting, or another (`_check_asker`).

        A setting's write that comes with no action and is not a held call he approved
        (`_fields_read`) is first checked, under the setting's key with the fields it keeps, against
        a write of unknown outcome and the same write done before, and is answered `RepeatRefused`
        or `AlreadyDone` where either is found: a later run of the setting may have used his
        approval before the held call it approved started (lane-h's re-review of E6.4's security
        fixes, finding 2). Otherwise it is made with no fields, whatever the call carries, keyed by
        its run, and with no action, so that only he can approve it (the lead's ruling 3 on the
        merge of main).

        Every error raised before a write's route is called, a bug's included, is tagged as not
        sent (`not_sent`), so that the send of a prepared draft it ends is released as one that
        failed for certain (reviewer's round-6 low 6 on E4.3b). One raised once the route was
        called, after it returned included, such as a stop's `KeyboardInterrupt` as the write's
        lock is let go, is not (round-7 medium 2); nor is one raised in a `submit` nested inside
        another's write after that write's route was called, such as the read of Sent Items after
        a send ends unknown: only where no `submit` under way on the thread has called a route is
        it tagged (round-8 medium 3).
        """
        frames = self._frames()
        frames.append(False)
        try:
            effect = effect_of(call.command, self._work_folder)
            _check_asker(call, action, effect)
            if effect is not Effect.READING:
                call = as_written(call)
            return self._submit(call, dry_run, action, resent=False)
        except BaseException as error:
            if not any(frames) and not getattr(error, _TRIED, False):
                _tag(error, _NOT_SENT)
            raise
        finally:
            frames.pop()

    def _frames(self) -> list[bool]:
        """This thread's `submit`s under way, innermost last, each with whether its write's route
        has been called."""
        frames: list[bool] | None = getattr(self._submits, "frames", None)
        if frames is None:
            frames = self._submits.frames = []
        return frames

    def renew(self, sign_in: SignIn) -> None:
        """The silent renewal read of mgraphctl's or softeria's sign-in, which `m365.signins` makes
        of a marked sign-in (Stevens project, `docs/design/writes.md`, Interface, `writes.renew`;
        `writes-decisions/2026-12-23.md`). It builds the fixed read itself, asked by no request and
        no setting's run, as the core's own reads are, and carries it through `submit`'s steps on
        the calling thread, because `SignIns.check` lets only the renewing thread through; step 2
        alone does not refuse it for its own sign-in being marked. Nothing a caller passes reaches
        past step 2: the exemption is this call object, built here and held only for this thread
        while it is carried out, and `submit` refuses every other call through a marked sign-in.

        Returns where the read succeeds; raises the route's error where it fails, and `ValueError`
        for the broker, whose renewal is `exchange.renew()`, a silent token request."""
        command = _RENEWAL_READS.get(sign_in)
        if command is None:
            raise ValueError(f"writes renews only the two programs' sign-ins, not {sign_in}")
        call = Call(command, Asker())
        effect = effect_of(call.command, self._work_folder)
        if effect is not Effect.READING:  # The effect table must hold it as a read (R-129).
            raise ValueError(f"the renewal of {sign_in} is not a read but {effect}")
        _check_asker(call, None, effect)
        self._renewing.call = call
        try:
            answer = self._submit(call, False, None, resent=False)
        finally:
            self._renewing.call = None
        if not isinstance(answer, Done):  # A read is neither held nor done before.
            raise RuntimeError(f"the renewal read of {sign_in} was not made")

    @overload
    def _submit(
        self,
        call: Call,
        dry_run: Literal[False],
        action: deciding.Action | None,
        read: Call | None = None,
        *,
        resent: bool,
    ) -> Result | Barred: ...

    @overload
    def _submit(
        self,
        call: Call,
        dry_run: Literal[True],
        action: deciding.Action | None,
        read: Call | None = None,
        *,
        resent: bool,
    ) -> DryRun: ...

    @overload
    def _submit(
        self,
        call: Call,
        dry_run: bool,
        action: deciding.Action | None,
        read: Call | None = None,
        *,
        resent: bool,
    ) -> Result | Barred | DryRun: ...

    def _submit(
        self,
        call: Call,
        dry_run: bool,
        action: deciding.Action | None,
        read: Call | None = None,
        *,
        resent: bool,
    ) -> Result | Barred | DryRun:
        """`submit` once the asker is checked. `read` is `call` with the answers to its reads before
        it, where they were made for it already (`submit_unasked`), so that it is decided and
        authorised on that one read and they are not made again. `resent` is true for the send of a
        draft as it now stands, which `submit` makes itself after the call it was given (project
        R-125)."""
        if self._saves_outside_the_folder(call.command):
            # Spent as a taken target's is, so that a save held before this refusal came is not
            # carried out by his approval and is not handed back at each start.
            if not dry_run:
                self._gate.spend(call, effect_of(call.command, self._work_folder))
            raise NotFoundOrInvalid(OUTSIDE_THE_FOLDER)
        if saves_over_a_file(call.command):
            # A save made before under the same key took its own target, so the check for work done
            # before comes first; without it no save asked again could be found done.
            # Keyed and compared as the write below is, so that a setting's save is found under the
            # key and with the fields its first submission kept (E6.4 outcome 5).
            taken = effect_of(call.command, self._work_folder)
            try:
                fields, held = self._fields_read(call, action, resent)
            except _NotHeld:
                fields, held = None, False
            key = _key(call, taken, action, by_setting=held)
            already = self._already_done(call, taken, key, fields, whole=False)
            if already is not None:
                if not dry_run:
                    # A held save handed back done before ends its approval, so that no later start
                    # hands it back again and no other save with the same wording takes it.
                    self._gate.spend(call, taken)
                    return already
                self._signins.check(_SIGN_INS[call.command.route])
                return self._dry_run(call, taken, action, resent)
            # Also after his approval, because a file may have come there while the save waited;
            # that approval is spent, so a retry asks him again. A dry run spends nothing.
            if not dry_run:
                self._gate.spend(call, effect_of(call.command, self._work_folder))
            raise NotFoundOrInvalid(TAKEN)
        found = effect_of(call.command, self._work_folder)
        # Before the read, an update told as sent is not yet judged where the read can show the
        # event has no one else on it (`_refuse_unasked_send`).
        _refuse_unasked_send(call, found, before_read=bool(call.before))
        if call.before:
            answered = self.read_before(call, spends=not dry_run) if read is None else read
            if isinstance(answered, Waiting):
                return answered
            call = answered
        effect = effect_after_read(call, found)
        read_alone = (effect is not found and effect in _ALONE) or deletes_an_event_alone(call, effect)
        _refuse_unasked_send(call, effect, read_alone=read_alone)
        if creates_a_draft_to_send(call.command):
            # Raises where the create names the mark itself or its headers are malformed, also
            # where it is gated for its headers, so that no copy carries a mark not its own.
            with_mark(call, "")
        draft = draft_sent(call.command)
        if draft is not None and [item.item for item in call.items] != [draft]:
            raise ValueError("a send's one item must be the draft its path names")
        if call is not self._renewing.call:  # By identity: only the call `renew` built passes.
            self._signins.check(_SIGN_INS[call.command.route])
        if draft is not None:
            # Before any prompt; a dry run is refused too, as the run would be.
            refused = self._sender_refused(call.content)
            if refused is not None:
                error, not_his = refused
                if not_his and not dry_run:
                    # A held call he approved, from an address that is no longer his, ends his
                    # approval with the refusal, as at the read again before `/send`, so that no
                    # start hands it back again (E4.3's fix round after the merge to main).
                    self._gate.spend(call, effect)
                raise error
        if dry_run:
            return self._dry_run(call, effect, action, resent)
        if effect is Effect.READING:
            authorised = self._gate.authorise(call, effect)
            if isinstance(authorised, Waiting):  # A read comes with no action, so is not barred.
                return authorised
            return _done(call, self._run(call, changes=False))
        kept = call.asked_by.fields
        try:
            fields, held = self._fields_read(call, action, resent)
            before = None
        except _NotHeld:
            # Not refused, but made with no fields, keyed by its run, and with no action, so that
            # only he can approve it (`_NotHeld`). First, the same write is looked for under the
            # setting's key with the call's kept fields: a later run of the setting may have used
            # his approval before the held call it approved started (lane-h's re-review of E6.4's
            # security fixes, finding 2).
            fields, held = None, False
            before = _key(call, effect, None, by_setting=True)
        key = _key(call, effect, action, by_setting=held)
        handed = call  # With the fields it kept, by which the gate knows a held call.
        if fields != kept:  # Before the gate, which may hold the call.
            call = replace(call, asked_by=replace(call.asked_by, fields=fields))
        with ExitStack() as alone:
            if before is not None:
                # Held through the write too, so that no write of the setting's key comes between.
                # Always this key before the run's, and no write holds the run's before this one.
                alone.enter_context(self._alone(before))
                earlier = self._found_before(call, effect, before, kept, whole=True)
                if earlier is None:
                    earlier = self._made_on_its_approval(handed, before)
                if earlier is not None:
                    return earlier
                if kept is not None and self._gate.holds_approved(handed):
                    # Held again: a later run took his approval while this call waited here, and its
                    # write failed, which left the approval unused. The call takes it as the held
                    # call it is, under the setting's key it already holds, with the fields it kept,
                    # and is not put to him again under its run's key, where a second write would
                    # follow (the reviewer's fourth-round review of E6.4, item 1). A held call kept
                    # with no fields is keyed by its run as it is, and takes the approval there.
                    call, fields, key = handed, kept, before
            if key != before:
                alone.enter_context(self._alone(key))
            refuse_by_setting = key == before
            if draft is not None:
                # Before the gate, and whether the draft still reads back or not, so that neither
                # a change to the draft, another zone nor a new request puts a send that went or
                # may have gone to him again (gate design, "When a step fails"; the review of E4.3
                # outcomes 3 to 5, fault 2; meta's merge review of E4.3, writes item 1). Under
                # the lock on the draft's own key, so that no send of the draft ends between the
                # key's choice and the write (`_send_key`).
                key = self._send_key(call, key)
                refused = self._repeat_refused(call, key)
                if refused is not None:
                    raise refused
            if refuse_by_setting:
                self._refuse_unknown_repeat(call, None, by_setting=True)
            else:
                self._refuse_unknown_repeat(call, action, by_setting=held)
            already = self._found_before(call, effect, key, fields, whole=False)
            if already is not None:
                return already
            if draft is not None and call.content is None:
                raise self._no_draft_to_send(key, call)
            authorised = self._gate.authorise(call, effect, action)
            if isinstance(authorised, BarredSend):
                return self.bar(call, authorised.decision)
            if isinstance(authorised, Waiting):
                return authorised
            done = self._write(call, effect, key, fields, authorised)
        # Once this write no longer holds back others, because the next may wait for one of them.
        # With no action, so that only he approves the draft as it now stands.
        return self._submit(done, False, None, resent=True) if isinstance(done, Call) else done

    def bar(self, call: Call, decision: deciding.Decision) -> Barred:
        """Records a message the send check barred as work not done, naming the setting, its
        version, the part and the limit that barred it, and makes no call (unasked-work R-206).
        The one place a barred send is recorded: `submit` calls it where the gate bars a call, and
        `check_send_under_setting`'s `bar_message` where `deciding` barred it before the gate.

        Raises `ValueError` for a decision that is not barred."""
        if decision.outcome is not deciding.Outcome.BARRED:
            raise ValueError(f"only a barred send is recorded so, not one {decision.outcome}")
        entry = WorkEntry(
            time=self._clock(),
            action=effect_of(call.command, self._work_folder).value,
            approved_by=NONE_NEEDED,
            row=decision.setting_id,
            request=call.asked_by.request,
            session=call.asked_by.session,
        )
        why = (
            f"Not sent: {decision.limit} barred it under the setting {decision.setting_id},"
            f" version {decision.setting_version}, part {decision.part_id}."
        )
        return Barred(
            work=self._records.add_not_done(entry, why),
            setting_id=decision.setting_id,
            setting_version=decision.setting_version,
            part_id=decision.part_id,
            limit=decision.limit,
        )

    def _saves_outside_the_folder(self, command: Command) -> bool:
        """Whether `command` is C22's or Mail 10's save, of any ending, to a target that is not
        directly in the working folder once resolved: another folder, a folder inside it, a path
        through `..` or a link, another drive, or a path that is not absolute or cannot be resolved.
        A folder inside it is refused because a folder on the way to the target could be swapped for
        a link between his approval and the save, and `_save` then puts the file only into the
        folder itself, by the path the folder resolves (the security review of aa294af). A save into the
        folder that `effect_of` does not take as a read, such as a document that can carry macros,
        is left to the gate. With no working folder, nothing is refused here and every save is
        gated as unknown."""
        if self._work_folder is None:
            return False
        output = save_target(command)
        if output is None:
            return False
        if not PurePath(output).is_absolute():
            return True
        try:
            resolved = Path(output).resolve()
            return str(resolved) != output or resolved.parent != self._work_folder.resolve(".")
        except (OSError, RuntimeError):  # A target that cannot be resolved is not shown inside.
            return True

    def submit_unasked(self, call: Call) -> Result:
        """Carries out a call that work a setting's run asks for and that no chain decided, such as
        the call of a request a chain's session makes (`docs/design/requests.md`, `carry_out`): it
        has no words of his, so a write is decided by `deciding` under the setting that started the
        run, and is made only where a setting approves it, or else once he approves it at a prompt.
        Only a gated write can be put to him; any other no setting approves is refused.

        Raises `NoPermission` for a write no setting approves that cannot be put to him, and what
        `submit` raises.
        """
        if call.asked_by.request or not call.asked_by.setting_run:
            raise ValueError("only work a setting's run asks for is submitted as unasked")
        commanded = effect_of(call.command, self._work_folder)
        _check_asker(call, None, commanded)
        if commanded is not Effect.READING:
            call = as_written(call)
        now = self._read_now(call)
        if isinstance(now, Waiting):
            return now
        read, effect = now
        if effect is Effect.READING:
            return _not_barred(self._submit(call, False, None, read, resent=False))
        action = None if self._unasked_action is None else self._unasked_action(call, effect)
        if action is not None:
            _check_asker(call, action, commanded)
        decision = None if action is None or self._decide is None else self._decide(action)
        approved = (
            decision is not None
            and decision.outcome is deciding.Outcome.DONE
            and decision.setting_id is not None
            and decision.setting_version is not None
        )
        put_to_him = is_gated(effect) and (
            decision is None or decision.outcome is deciding.Outcome.ASKS
        )
        if not (approved or put_to_him):
            raise NoPermission(
                "No setting approves this for work that runs unasked, and it cannot be put to him,"
                " so it was not done."
            )
        # The action goes to the gate, which asks `deciding` whether a setting approves a gated
        # call, and to the idempotency key, which it keys by the setting's ID. The read it was
        # decided on goes too, so that the gate authorises it on that read and not on a later one,
        # which could show an effect that is not gated where this one showed a gated one.
        return _not_barred(self._submit(call, False, action, read, resent=False))

    def _read_now(self, call: Call) -> tuple[Call | None, Effect] | Waiting:
        """`call` with the answers to its reads before it, made for it, or None where it has none;
        and the effect `submit` finds for it on those answers. A held read is returned, as
        `submit` returns it."""
        found = effect_of(call.command, self._work_folder)
        if not call.before:
            return None, found
        _refuse_unasked_send(call, found, before_read=True)
        read = self.read_before(call)
        if isinstance(read, Waiting):
            return read
        return read, effect_after_read(read, found)

    def read_before(self, call: Call, *, spends: bool = True) -> Call | Waiting:
        """`call` with the answers to its reads before it, each made through `submit` in order, also
        in a dry run (Stevens project, `docs/design/writes.md`, Order of steps, steps 1 and 4). Any
        `read` the call came with is replaced, so a held call is judged on the items as they now
        stand. Every read is checked to be one before any is made. A held read is returned as
        `submit` returns it, and the reads after it are not made.

        The one step `submit`, its dry run and unasked work make, public so that `Runs` makes a
        line's reads by it before the gate holds the line (area many-items, `group-approval.md`,
        "The group's reads").

        A change to a message by softeria's `update-mail-message` that its primitive built with the
        message as it will stand (`mail.primitives.drafts`) gets that content again from this read,
        so that its prompt, its digests and the call itself take the message as it now stands, not
        as the primitive first read it (`_change_as_read`; meta's review of E4.3's fix round, faults
        1 and 6).

        Where `_change_as_read` refuses the call, his approval of it ends with the refusal, so that
        no start hands it back to be refused again (meta's review of E4.3's second fix round, I);
        not where `spends` is False, as in a dry run, which spends nothing.

        Raises `ValueError` where a read before the call is not a read, `TypeError` where a read is
        answered anything but `Done`, and what `submit` raises for a read.
        """
        if any(effect_of(before) is not Effect.READING for before in call.before):
            raise ValueError("a call's read before it must be a read")
        answers: list[str] = []
        for before in call.before:
            answer = self.submit(Call(before, call.asked_by))
            if isinstance(answer, Waiting):
                return answer
            if not isinstance(answer, Done):  # A read is never found done before.
                raise TypeError(f"a read answered {type(answer).__name__}")
            answers.append(answer.answer)
        try:
            return self._change_as_read(call, replace(call, read=tuple(answers)))
        except NotFoundOrInvalid:
            if spends:  # `call` holds the read he was asked with, which his approval is bound to.
                found = effect_of(call.command, self._work_folder)
                self._gate.spend(call, effect_after_read(call, found))
            raise

    @staticmethod
    def _change_as_read(earlier: Call, now: Call) -> Call:
        """`now`, a call `read_before` has just read for, with its content made again from that
        read where it is a change to a message by softeria's `update-mail-message` whose content is
        the message as it will stand and whose one read before it is `read_draft`'s of that message:
        the message as read, with what the change's body gives put over it. Its item keeps the ID
        the change names, with the version read. Any other call is `now` as it is.

        Raises `NotFoundOrInvalid` where `earlier`, the same call as `submit` last read for it, as a
        held call comes back or as its primitive read it, read a draft and `now` reads a message that
        is no longer one: the draft went, or was moved, since that read, and a change of a draft is
        not made on a message that has gone. Raises `ProgramFailed` for a read that is no message,
        and `PromptNotBuilt` for one a prompt cannot show, as `draft_in` does."""
        from typing import cast

        if (now.command.route, now.command.name) != (Route.SOFTERIA, "update-mail-message"):
            return now
        inputs = now.command.inputs()
        message, body, answer = inputs.get("messageId"), inputs.get("body"), now.sole_read()
        if now.content is None or not isinstance(message, str) or not isinstance(body, dict):
            return now
        try:
            reads_the_message = now.sole_before() == read_draft(message, now.asked_by).command
        except NotFoundOrInvalid:  # Not an ID, so no read of it.
            return now
        if answer is None or not reads_the_message:
            return now
        is_draft = Writes._draft_or_not(answer)
        if is_draft is None:
            raise ProgramFailed("mgraphctl's answer does not say whether the message is a draft")
        was_draft = Writes._draft_or_not(earlier.sole_read() or "")
        if was_draft and not is_draft:
            raise NotFoundOrInvalid(
                "this message is no longer a draft; it may have been sent already, so it was not"
                " changed"
            )
        # `draft_in` reads the rest of a message that is not a draft as `message_change` does.
        fields: dict[str, Any] = json.loads(answer)
        read = draft_in(json.dumps({**fields, "isDraft": True}))
        content = Writes._with_change(read.content, cast(dict[str, Any], body))
        return replace(now, items=(ItemVersion(message, read.version.version),), content=content)

    @staticmethod
    def _draft_or_not(answer: str) -> bool | None:
        """Whether the message a read answered with is a draft, as its `isDraft` says; None where
        the answer is no message or does not say."""
        from typing import cast

        try:
            fields: object = json.loads(answer)
        except (ValueError, RecursionError):
            return None
        if not isinstance(fields, dict):
            return None
        is_draft = cast(dict[str, object], fields).get("isDraft")
        return is_draft if isinstance(is_draft, bool) else None

    @staticmethod
    def _with_change(content: Message, body: dict[str, Any]) -> Message:
        """`content` with what an `update-mail-message` body from `mail.primitives.drafts` gives
        put over it, field by field as the primitive puts it (`_change`, `receipts_set_call`); a key
        of the body that no field of a message holds changes none."""

        def addresses(recipients: list[dict[str, Any]]) -> tuple[str, ...]:
            return tuple(str(each["emailAddress"]["address"]) for each in recipients)

        try:
            if "subject" in body:
                content = replace(content, subject=str(body["subject"]))
            if "body" in body:
                kind = "html" if body["body"]["contentType"] == "html" else "text"
                content = replace(content, text=str(body["body"]["content"]), body_type=kind)
            if "toRecipients" in body:
                content = replace(content, to=addresses(body["toRecipients"]))
            if "ccRecipients" in body:
                content = replace(content, cc=addresses(body["ccRecipients"]))
            if "bccRecipients" in body:
                content = replace(content, bcc=addresses(body["bccRecipients"]))
            if "isReadReceiptRequested" in body:
                content = replace(content, read_receipt=bool(body["isReadReceiptRequested"]))
            if "isDeliveryReceiptRequested" in body:
                content = replace(
                    content, delivery_receipt=bool(body["isDeliveryReceiptRequested"])
                )
        except (LookupError, TypeError) as error:
            raise ValueError("the change's body is not in the form its primitive gives") from error
        return content

    def _dry_run(
        self, call: Call, effect: Effect, action: deciding.Action | None, resent: bool
    ) -> DryRun:
        already = None
        made = call
        if effect is not Effect.READING:
            try:
                fields, held = self._fields_read(call, action, resent)
            except _NotHeld:
                # As `submit` does: a write of unknown outcome or done before is first found under
                # the setting's key with the call's kept fields (lane-h's re-review of E6.4's
                # security fixes, finding 2), and the write is otherwise judged with no fields,
                # under its run's key.
                before = _key(call, effect, None, by_setting=True)
                kept = call.asked_by.fields
                already = self._found_before(call, effect, before, kept, whole=True)
                if already is None:
                    already = self._made_on_its_approval(call, before)
                fields, held = None, False
            key = _key(call, effect, action, by_setting=held)
            if already is None:
                if draft_sent(call.command) is not None:
                    key = self._send_key(call, key)  # The key the run would take.
                    refused = self._repeat_refused(call, key)  # As the run would be refused.
                    if refused is not None:
                        raise refused
                # `_found_before`, as `submit` does, so that a write of unknown outcome is refused
                # here too and not shown as one the call would make (project R-127; meta's review
                # of E6.4's changes to other lanes' modules, item 7).
                already = self._found_before(call, effect, key, fields, whole=False)
            if creates_a_draft_to_send(call.command) and effect is Effect.WRITING_A_DRAFT:
                made = with_mark(call, key)  # The requests shown are the ones the run would make.
            if draft_sent(call.command) is not None and call.content is None:
                # No prompt can show a send with no content, and the run never asks for one.
                if already is None:
                    raise self._no_draft_to_send(key, call)
                row = row_of(effect)
                return DryRun(
                    call=call,
                    effect=effect,
                    row=None if row is None else row.name,
                    gated=is_gated(effect),
                    prompt=None,
                    already_done=True,
                    requests=None,
                )
        found = self._gate.preview(call, effect, action)
        requests = None
        if call.command.route is Route.MGRAPHCTL and call.command.name in SHOWS_ITS_REQUESTS:
            shown = replace(made, command=showing_requests(made.command))
            requests = read_requests(self._run(shown, changes=False))
        return DryRun(
            call=call,
            effect=effect,
            also=also_effects(call, effect),
            row=found.row,
            gated=found.gated,
            prompt=found.prompt,
            already_done=already is not None,
            requests=requests,
            barred=found.barred,
        )

    def _refuse_unknown_repeat(
        self, call: Call, action: deciding.Action | None, *, by_setting: bool
    ) -> None:
        """Refuses a repeat of work whose earlier outcome is unknown, gated or not, because a
        repeated write cannot be told from the first by code (Stevens project,
        `docs/design/writes-decisions/2026-12-22.md`, the section on refusing every unknown repeat;
        project R-127). It asks under the call's key for every effect but a read, because a write
        that landed can change the next read and so the effect, and with it the key; so it keys on
        the work, not the effect. The key holds the request, so a new request of his is not refused
        (C-24). `action` and `by_setting` are those the call's own key was made with (`_key`).

        Not for a create of a send's draft as writing a draft, whose write first looks in Drafts for
        the draft an earlier create under the key left, failed or unknown, and makes no second one
        (`_draft_left_before`; meta's review of E4.3, fault 6), as `_found_before` leaves it."""
        creates = creates_a_draft_to_send(call.command)
        for effect in Effect:
            if effect is Effect.READING or (creates and effect is Effect.WRITING_A_DRAFT):
                continue
            key = _key(call, effect, action, by_setting=by_setting)
            if self._records.unknown_work(key) is not None:
                raise RepeatRefused(f"the outcome of this call is unknown: {effect}")

    def _found_before(
        self, call: Call, effect: Effect, key: str, fields: str | None, *, whole: bool
    ) -> AlreadyDone | None:
        """The same write done before (`_already_done`), or None where there is none. `whole` is
        how `_same_fields` compares the fields: true for the fields the caller supplied, false for
        those `_fields_read` worked out.

        Raises `RepeatRefused` where a write of the key has an unknown outcome. Here and not only
        in the gate, which checks only gated writes: a draft whose first attempt timed out may have
        been made (project R-127; lane-h's security review of E6.4, fault 6). Not for a create of
        a send's draft, whose write first looks in Drafts for the draft an earlier create under the
        key left, failed or unknown, and makes no second one (`_draft_left_before`; meta's review of
        E4.3, fault 6)."""
        creates = creates_a_draft_to_send(call.command) and effect is Effect.WRITING_A_DRAFT
        if not creates and self._records.unknown_work(key) is not None:
            raise RepeatRefused(f"the outcome of this write is unknown: {effect}")
        return self._already_done(call, effect, key, fields, whole=whole)

    def _made_on_its_approval(self, call: Call, key: str) -> AlreadyDone | None:
        """The write done under `key`, the setting's, on the approval of his that held `call`, where
        a later run of the setting took that approval before the held call started
        (`Gate.taken_approval`); None where there is none. He edited the setting between, so the
        fields the held call kept are not the set that run wrote with, and the whole comparison
        finds nothing; yet that write is the one his approval made, so the held call is answered
        by it, and he is not asked again for a second write (meta's third-round review of E6.4,
        item 2). The gate vouches for the held call here, so its fields choose nothing, and a
        write of the key made on another approval is not taken for it (the round-1 rule, item 6)."""
        approved_by = self._gate.taken_approval(call)
        if approved_by is None:
            return None
        for work in self._records.work_by_key(key):
            if work.outcome is Outcome.DONE and work.entry.approved_by == approved_by:
                return AlreadyDone(work)
        return None

    def _already_done(
        self, call: Call, effect: Effect, key: str, fields: str | None, *, whole: bool
    ) -> AlreadyDone | None:
        """The check against the same write, then against the same result (`docs/design/writes.md`,
        Pieces). A setting's write done before is made again only where `fields`, the hash of the
        item fields its conditions read, differs from the one kept with it (C-24's "unless"),
        compared as `whole` names (`_same_fields`)."""
        work = self._records.done_work(key)
        if work is not None and _same_fields(work.entry.fields, fields, whole=whole):
            return AlreadyDone(work)
        holds = self._result_holds.get(effect)
        return AlreadyDone(None) if holds is not None and holds(call) else None

    def _sender_refused(self, content: Message | None) -> tuple[NotFoundOrInvalid, bool] | None:
        """The refusal of a message to send that names a sender not his, with whether it found a
        sender that is not his, rather than his addresses unread; None where the message passes.

        It is refused where the message names a `from` that is not one of his addresses, compared
        without regard to case, because every message sent for him shows him as its sender
        (writing spec R-349) and one set in Outlook to another mailbox would go out as that
        mailbox. Where his mailbox's addresses could not be read, a draft that names a
        `from` other than his configured address is refused, because Graph's `sender` can be set to
        another mailbox by a client too, as Outlook's send-as sets both (the review of E4.3
        outcomes 3 to 5, fault 1).

        Graph's `sender`, the mailbox the message is sent by (`content.sent_by`), is checked the
        same way, because one that is not his sends it as another mailbox's, on his behalf or not
        (meta's review of E4.3's fix round, ask 3's ruling). His addresses are asked for only where
        either is set.

        An address is his where it is his configured address or one read from his mailbox. One that
        is neither is refused as not his only where his mailbox's addresses were read; where they
        could not be, it may be another of his addresses, so it is refused as his addresses unread,
        which spends no approval (reviewer's review of E4.3's round 5, item 1)."""
        if content is None or not (content.sender or content.sent_by):
            return None
        read = {address.casefold() for address in self._own_addresses()}
        his = read | {address.casefold() for address in self._configured_addresses}
        named = (
            (content.sender, "the draft names a sender that is not his, and is sent only as him"),
            (
                content.sent_by,
                "the draft names a mailbox it is sent by that is not his, and is sent only as him",
            ),
        )
        for address, not_his in named:
            if address and address.casefold() not in his:
                if not read:
                    return NotFoundOrInvalid(_ADDRESSES_UNREAD), False
                return NotFoundOrInvalid(not_his), True
        return None

    def _repeat_refused(self, call: Call, key: str) -> RepeatRefused | None:
        """The refusal of a send of a draft that a send's work entry under `key`, which names the
        draft and no request (`_key`), already ended done or unknown under any request, saying
        which; None where there is none. A draft that went cannot go twice, and one whose send is
        unknown must not (project R-127): this replaces the earlier choice that a new request
        reopens a send (C-24). A send done under the same request is left to `_already_done`, so
        that its repeat is already done, and one that failed sent nothing and may go again.

        A send done whose draft still reads as one with a send time is told it waits to go, as a
        send done to go later does until its time (meta's review of E4.3's fix round, fault 5),
        where that time is later than the send's start, as it must be to have put the send off
        (`_after_start`; reviewer's review of E4.3's round 7, item 4). The
        refusal says the copy is in Sent Items only where the records found it there (meta's review
        of E4.3's second fix round, fault E). A send done whose draft reads as a plain draft with no
        send time, and whose copy was never found, is not refused: `_send_key` has keyed its repeat
        apart, so that it is asked of him as a new send."""
        done = self._records.done_work(key)
        if done is not None and done.entry.request != call.asked_by.request:
            if self._records.sent_copy(done.number) is not None:
                return RepeatRefused(_SENT_AND_FOUND, went=True, when=done.finished)
            own = call.content.send_at if call.content is not None else None
            goes = _goes_later(call.content) if own is not None else None
            if own is not None and (goes is None or self._after_start(goes, done.number)):
                # A send time earlier than the send's start did not put the send off, so it is not
                # told (reviewer's review of E4.3's round 7, item 4); one that cannot be read is.
                return RepeatRefused(_GOES_LATER, went=True, when=done.finished)
            goes = self._send_time_kept(done.number)
            if goes is not None and goes > self._clock():
                at = _send_time_shown(goes, call)
                return RepeatRefused(_GOES_LATER_AT.format(at=at), went=True, when=done.finished)
            return RepeatRefused(_SENT_ALREADY, went=True, when=done.finished)
        return self._unknown_refused(key, call)

    def _send_time_kept(self, number: int) -> datetime | None:
        """The send time of the send of work entry `number`, from the pending read of its sent copy
        kept before `/send`, whose first read is due `SENT_COPY_DELAY` after the later of the send's
        start, its send time and the time before which it is not delivered (`_sent_copy_read`). It
        is the time before which no copy can reach Sent Items, so it stands where the draft no
        longer reads with its own (meta's review of E4.3's third fix round, item 7). None where no
        read is pending, where the send was not put off, or where the records cannot be read.

        `_write` keeps that read due from the work's start itself, so a send was put off exactly
        where its time is later than the work's start: its draft held a send time or a time before
        which it is not delivered that was later than the start. So the time a plain send's read of
        its draft took is never told as a send time (reviewer's review of E4.3's round 5, item
        7)."""
        try:
            pending = [held for held in self._records.pending_sent_copies() if held.work == number]
            started = self._records.work(number).entry.time
        except Exception:
            _log.exception("the send time of work entry %d could not be read", number)
            return None
        if not pending:
            return None
        goes = pending[0].due - timedelta(seconds=SENT_COPY_DELAY)
        return goes if goes > started else None

    def _after_start(self, goes: datetime, number: int) -> bool:
        """Whether `goes` is later than the start of work entry `number`, as a send time must be to
        have put the send off (`_send_time_kept`). Where the records cannot give the start, it
        counts as later, so that the time is told as before rather than dropped."""
        try:
            started = self._records.work(number).entry.time
        except Exception:
            _log.exception("the start of work entry %d could not be read", number)
            return True
        return goes > started

    def _send_key(self, call: Call, key: str) -> str:
        """The key of the send of a draft `call`, whose draft's own key is `key` (`_key`): `key`
        itself, but for a repeat of a send done under another request whose draft now reads as a
        plain draft with no send time and whose copy the records never found in Sent Items. That
        draft did not go: a send-later whose send time he cleared in Outlook is one. Its repeat is
        keyed by the draft and that earlier work entry, so that it finds neither that send done nor
        its refusal, and is asked of him as a new send; and so again for each such send after it
        (meta's review of E4.3's second fix round, fault E). A key that work was entered under is
        followed whatever the draft reads as now, so that the repeat of such a send after it went
        finds it, done already under its own request and refused under another. An earlier send
        under a key that ended unknown keeps the key, so that it is refused (project R-127), and so
        does one whose copy the records found. Whether Exchange lets a send-later be made a plain
        draft again is unchecked, so this holds either way."""
        plain = call.content is not None and call.content.send_at is None
        while self._records.unknown_work(key) is None:
            done = self._records.done_work(key)
            if (
                done is None
                or done.entry.request == call.asked_by.request
                or self._records.sent_copy(done.number) is not None
            ):
                break
            covered = json.dumps([key, "sent again after", done.number])
            following = hashlib.sha256(covered.encode("utf-8")).hexdigest()
            if not (plain or self._records.work_by_key(following)):
                break
            key = following
        return key

    def _unknown_refused(self, key: str, call: Call) -> RepeatRefused | None:
        """The refusal of a send whose earlier send under `key` ended unknown, told that it went
        where its copy was found in Sent Items after, by this process as it ended or at the core's
        start, or by the read of its sent copy, which the records keep; None where none ended
        unknown. A send whose approval was left in use (`_approval_left_in_use`) counts while this
        process runs, which matters only where the records could not end its work entry unknown;
        where they did but the gate could not end its approval, the records' entry is read
        (`_end_unknown_send`). Where `call`, the repeat, reads its draft with a send time, or
        the records hold one where it no longer reads as a draft (`_send_time_kept`), the refusal
        gives that time in his zone and says to look in the Outbox before it (`_send_time_shown`;
        meta's review of E4.3's second fix round, fault D, and of its third, item 7)."""
        unknown = self._records.unknown_work(key)
        number = self._approval_left_in_use.get(key) if unknown is None else unknown.number
        if number is None:
            return None
        went = number in self._found_went or self._records.sent_copy(number) is not None
        if went:
            return RepeatRefused(_UNKNOWN_BUT_WENT, went=True)
        own = call.content.send_at if call.content is not None else None
        goes = _goes_later(call.content) if own is not None else self._send_time_kept(number)
        if own is not None and goes is not None and not self._after_start(goes, number):
            # A send time earlier than the send's start did not put the send off, so it is not
            # told, as `_send_time_kept` tells none (reviewer's review of E4.3's round 6, item 7).
            return RepeatRefused(_UNKNOWN_SEND, told=True)
        if own is not None or goes is not None:
            at = _send_time_shown(goes, call)
            return RepeatRefused(_UNKNOWN_SEND_LATER.format(at=at), told=True)
        return RepeatRefused(_UNKNOWN_SEND, told=True)

    def _no_draft_to_send(self, key: str, call: Call) -> NoLongerADraft | RepeatRefused:
        """The refusal of a send whose item read back as no draft and was not sent before under the
        same request (`mail.primitives.draft_send_call`): it was sent or moved some other way, so
        nothing can be shown or sent. Where a send under the same key ended unknown, the refusal
        says so, as the gate's would."""
        unknown = self._unknown_refused(key, call)
        if unknown is not None:
            return unknown
        return NoLongerADraft("this message is no longer a draft; it may have been sent already")

    def _fields_read(
        self, call: Call, action: deciding.Action | None, resent: bool = False
    ) -> tuple[str | None, bool]:
        """For a setting's write, each item field the setting's conditions read with its hash, as a
        JSON object; None for his request, whose key alone judges a repeat. And whether the call is
        a held call he approved that kept fields, which `_key` keys by its setting as its first
        submission was keyed; a held call kept with none is keyed by its run.

        A setting's write that comes with its action has the fields found from it, under the
        setting of the action's row. One with no action keeps the fields `submit` found before the
        gate in two cases: a held call he approved, which the gate hands back with none, and the
        send of a draft as it now stands, which `submit` makes itself (`resent`). A held call is
        told apart by what the gate holds, not by anything its caller sets: an unused approval of
        his for a call of the same digest whose kept asker, fields included, is the call's
        (`Gate.holds_approved`). Any other caller would choose which fields the check against the
        same write compares (lane-h's security review of E6.4, fault 5). A write of a setting's run
        that names no setting and comes with no action has no fields: it is keyed by its run, and
        only he approves it.

        Raises `_NotHeld` for a write that names its setting, comes with no action and is neither of
        the two: its callers look for it among the writes done before under the setting's key with
        the call's kept fields, and otherwise make it with no fields, keyed by its run (lane-h's
        re-review of E6.4's security fixes, finding 2; the lead's ruling 3 on the merge of main).

        E6.4 outcome 5's choices, for the design's "Pieces" to take up:
        - The hash is taken from `action.item`, as the run's maker gave it, before the write, not
          after its outcome: `submit` has no reader of an item's fields, and the effects whose write
          changes such a field (a move, a category) have the check against the same result behind
          this one.
        - With no settings source, no field counts: the hash covers no field, so a setting's write
          kept with one is not made again.
        The conditions are those of every part `deciding` may read for the action: the setting's
        current version, the one in force when the work was queued as it reads now (`_parts`), and
        his parts for this request.
        """
        # A call with a setting's action whose run names no setting, or another setting than the
        # action's row, never comes here: its callers are reached only through `submit` and
        # `submit_unasked`, whose `_check_asker` refuses it.
        setting = call.asked_by.setting
        if call.asked_by.request is not None:
            return None, False
        if action is None:
            if resent:
                return call.asked_by.fields, False
            if self._gate.holds_approved(call):
                # Keyed by its setting only where its first submission was, that is where it came
                # with an action and so kept fields. One that came with none was kept with no
                # fields under its run's key, and its write is made under that key, so that a later
                # run of the setting is put to him again and not told the work is done (meta's
                # review of E6.4's changes to other lanes' modules, item 1).
                fields = call.asked_by.fields
                return fields, fields is not None
            if setting is None:
                return None, False
            raise _NotHeld(
                f"a write of the setting {setting} with no action is not a held call he approved"
            )
        setting = action.row.name
        read: set[str] = set()
        request_parts = deciding.request_parts_that_decide(action)
        for part in (*self._parts(action), *request_parts):
            read.update(_FIELD_READ[condition.kind] for condition in part.scope)
        named = _as_compared(action.item)
        # Each field by its own hash, so that `_same_fields` compares the set field by field.
        hashed = {field: _hashed(json.dumps(named[field])) for field in sorted(read)}
        return json.dumps(hashed), False

    def _parts(self, action: deciding.Action) -> tuple[Part, ...]:
        """The parts of each version of the setting that `deciding` may read for work queued at
        `queued_at`, read as `deciding.cover_that_holds` reads them: the current version, and the
        version in force when the work was queued with the ends reached by now applied
        (`in_force_as_now`). So a part that has lapsed since the work was queued adds no field, and
        a version whose own end is reached since adds its first default's parts and not its own:
        their fields decide nothing, and a change in one is no change C-24 counts (meta's
        third-round review of E6.4, item 1). For an action that carries a category, only the parts
        that name it, which alone decide it (`deciding.narrowed`)."""
        if self._settings is None:
            return ()
        settings = self._settings
        setting, queued_at = action.row.name, action.queued_at
        reads: tuple[Callable[[], Setting], ...] = (
            lambda: settings.current(setting),
            lambda: settings.in_force_as_now(setting, queued_at),
        )
        parts: list[Part] = []
        for read in reads:
            try:
                parts.extend(deciding.narrowed(read(), action).parts)
            except LookupError:  # No setting is stored, so no part is read (`deciding`).
                pass
        return tuple(parts)

    def _write(
        self, call: Call, effect: Effect, key: str, fields: str | None, authorised: Authorised
    ) -> Done | Call:
        """Makes the write; or, where it would send a draft that is not as `call` holds it, leaves
        it unsent and returns the call that sends the draft as it now stands (project R-125)."""
        started = self._clock()
        try:
            number = self._records.start_work(
                WorkEntry(
                    time=started,
                    action="; ".join(
                        each.value for each in (effect, *also_effects(call, effect))
                    ),
                    approved_by=authorised.approved_by,
                    row=authorised.row,
                    key=key,
                    request=call.asked_by.request,
                    session=call.asked_by.session,
                    fields=fields,
                )
            )
        except BaseException:
            self._finish_approval(authorised, Outcome.FAILED)  # The call never began.
            raise
        try:
            now = self._as_it_now_stands(call)
        except BaseException:
            self._finish(authorised, number, Outcome.FAILED)  # Nothing was sent.
            raise
        if draft_sent(call.command) is not None:
            # A `from` set after his approval is refused, not put to him again.
            refused = self._sender_refused(now.content)
            if refused is not None:
                self._finish(authorised, number, Outcome.FAILED)  # Nothing was sent.
                error, not_his = refused
                if not_his:
                    # His approval ends with the refusal, so that no later send of the draft goes
                    # on it (meta's review of E4.3's second fix round, I). Addresses that could not
                    # be read show no sender that is not his, so that passing failure leaves it to
                    # be used (meta's review of its third fix round, item 4).
                    self._gate.spend(call, effect)
                raise error
        if now.content != call.content:
            self._finish(authorised, number, Outcome.FAILED)
            return now
        made = call
        if creates_a_draft_to_send(call.command) and effect is Effect.WRITING_A_DRAFT:
            made = with_mark(call, key)  # After the key, which would otherwise cover itself.
            try:
                left = self._draft_left_before(call, key, number)
            except BaseException:
                self._finish(authorised, number, Outcome.FAILED)  # Nothing was created.
                raise
            if left is not None:
                self._finish(authorised, number, Outcome.DONE, left.items)
                return left
        sent = draft_sent(call.command)
        pending = None
        if sent is not None and call.content is not None:
            # Before `/send`, so that no stop after it answers loses the read of the sent copy; a
            # send that fails ends it with the failure (meta's merge review of E4.3, writes item 5).
            # Due from the work's start, so that only a send put off is due later than that
            # (`_send_time_kept`).
            pending = self._sent_copy_read(sent, call.content, number, since=started)
            self._keep_pending(pending)
        frames = self._frames()
        if frames:
            frames[-1] = True  # From here, an error the `submit` raises may follow the route's call.
        try:
            return self._run_made(authorised, number, key, call, made, effect, sent, pending)
        except BaseException as error:
            _tag(error, _TRIED)  # Raised once the route was called, so it may have been made.
            raise

    def _run_made(
        self,
        authorised: Authorised,
        number: int,
        key: str,
        call: Call,
        made: Call,
        effect: Effect,
        sent: str | None,
        pending: PendingSentCopy | None,
    ) -> Done:
        """`_write`'s call of the route, and what follows it."""
        try:
            answer = self._run(made, changes=True)
        except _STOPS:
            if sent is None:
                self._finish(authorised, number, Outcome.UNKNOWN)
                raise
            # The process is stopping. The send is recorded unknown, so that it is refused again,
            # and its approval is left in use, so that the next start finds it cut off and reads
            # Sent Items for it (`look_for_cut_off`; meta's merge review of E4.3, writes item 2).
            self._records.finish_work(number, Outcome.UNKNOWN, self._clock())
            raise
        except BaseException as error:
            outcome = _outcome_of(error, effect)
            if outcome is Outcome.UNKNOWN and sent is not None:
                # Whatever the error, a bug's or a cancellation's in a process that goes on
                # included, the send may have gone: it is ended in the unknown send's order, and
                # Sent Items is read for it now, because no start comes to look for it (meta's
                # review of E4.3's fix round, faults 2 and 9).
                found = self._end_unknown_send(
                    authorised, number, key, call.asked_by, sent, pending
                )
                # Its approval left in use because the records could not end its work or the
                # gate could not end the approval, which the error says, so that the next start
                # does not tell it as cut off; a stop's
                # never says so (reviewer's round-8 high 1 on E4.3b).
                left_in_use = key in self._approval_left_in_use
                if not isinstance(error, (ProgramFailed, OutcomeUnknown, *_PROGRAM_ERRORS)):
                    # A bug's error reaches the caller as itself, so that tests see it, with what
                    # Sent Items said, so that a copy found marks the draft sent (reviewer's
                    # round-5 medium 3 on E4.3b).
                    _with_sent_items(error, found)
                    if left_in_use:
                        _tag(error, _LEFT_IN_USE)
                    raise
                # An error of the program's own is told in the product's words, not its raw text
                # (meta's merge review of E4.3, writes item 2).
                text = str(error) if isinstance(error, M365Error) else _PROGRAM_ERROR_TEXT
                unknown = SendOutcomeUnknown(text, found)
                if left_in_use:
                    _tag(unknown, _LEFT_IN_USE)
                raise unknown from error
            self._finish(authorised, number, outcome, ends_pending=outcome is Outcome.FAILED)
            if outcome is Outcome.UNKNOWN and isinstance(error, ProgramFailed):
                raise OutcomeUnknown(str(error)) from error
            raise
        done = _done(call, answer)
        moves = _MOVES & {effect, *also_effects(call, effect)}
        self._finish(
            authorised,
            number,
            Outcome.DONE,
            done.items,
            destination=_destination(answer) if moves else None,
        )
        if sent is not None and call.content is not None:
            # Put off from `/send`'s answer, so that the first read is 20 seconds or more after it
            # (`docs/design/sends.md`, Order of steps, step 4). The row kept before the call holds
            # the due time from before it, which only a read put off again at a start uses.
            self._put_off_read(self._sent_copy_read(sent, call.content, number), 0)
        return done

    def _keep_pending(self, pending: PendingSentCopy) -> None:
        """Keeps `pending`, the read of a send's sent copy, before `/send` is called. Where the
        records refuse it or fail, the send still goes, and the read is made only while this
        process runs, as where it could not be kept with the send's end before."""
        try:
            self._records.record_pending_sent_copy(pending)
        except Exception:
            _log.exception(
                "the pending read of work entry %d's sent copy was not kept", pending.work
            )

    def _end_unknown_send(
        self,
        authorised: Authorised,
        number: int,
        key: str,
        asked_by: Asker,
        sent: str,
        pending: PendingSentCopy | None,
    ) -> InSentItems:
        """Ends the send of draft `sent`, work entry `number`, whose outcome is unknown, and says
        what Sent Items holds of it (`docs/areas/approvals/design/gate.md`, "When a step fails").

        The work entry is ended unknown first, so that the send is refused again whatever the read
        of Sent Items does (project R-127). The approval is ended only after the read, so that a
        stop before the read leaves it in use, and the next start finds the send cut off and reads
        Sent Items for it (`look_for_cut_off`). Where the work entry cannot be ended, a stop
        included, the approval is left in use too, so that the entry stays open and the next start
        finds the send cut off in the same way (meta's review of E4.3's second fix round, fault C).
        Where the records fail in any other way, the process goes on, so the send is kept by its
        key, `key`, as unknown while it runs, so that a repeat is refused and told it may have gone,
        and Sent Items is still read (meta's review of its third fix round, item 3). Where the gate
        cannot end the approval, as where its store is locked, the approval is left in use as where
        the records cannot end the entry, and the send's error says so (reviewer's round-9 high 1
        on E4.3b). Either way the send is kept by its key in `_approval_left_in_use`. A stop passes.
        The pending read of the sent copy kept before `/send` stays, and its first read is put off,
        whether the work entry was ended or not, so that the records hold the copy where it went
        (records R-108; the review of E4.3 outcomes 3 to 5, fault 5)."""
        try:
            self._records.finish_work(number, Outcome.UNKNOWN, self._clock())
        except Exception:
            _log.exception("the work entry %d of a send of unknown outcome was not ended", number)
            self._approval_left_in_use[key] = number
        found = self._look_in_sent_items(asked_by, sent, number)
        if isinstance(found, Went):
            self._found_went.add(number)
        if pending is not None:
            # Also for an entry not ended, so that a copy that reaches Sent Items later, as a
            # send-later's does, is still read in this process (reviewer's review of E4.3's round 5,
            # item 5).
            self._put_off_read(pending, 0)
        if key in self._approval_left_in_use:
            return found  # The approval stays in use, as for a stop.
        try:
            self._finish_approval(authorised, Outcome.UNKNOWN)
        except Exception:
            # The approval stays in use, as where the records could not end the entry: the send's
            # own error goes on, tagged as such, and the next start does not tell it as cut off
            # (reviewer's round-9 high 1 on E4.3b). A stop passes.
            _log.exception(
                "the approval of work entry %d, a send of unknown outcome, was not ended", number
            )
            self._approval_left_in_use[key] = number
        return found

    def _draft_left_before(self, call: Call, key: str, number: int) -> Done | None:
        """The draft an earlier create under `key` left, as this create's result, so that one key
        marks one draft (meta's review of E4.3, fault 6). Drafts is read through `submit` only where
        an earlier work entry under `key` ended failed or unknown, because Graph may have made its
        draft before the failure. None where there is no such entry, or Drafts holds no draft with
        the mark. Raises `ProgramFailed` where Drafts cannot be read or its answer cannot tell, so
        that no second draft is made: a retry looks again."""
        earlier = [
            work
            for work in self._records.work_by_key(key)
            if work.number != number and work.outcome in (Outcome.FAILED, Outcome.UNKNOWN)
        ]
        if not earlier:
            return None
        read = drafts_read(call.asked_by)
        if effect_of(read.command) is not Effect.READING:
            raise ProgramFailed("the effect table holds no row for the read of Drafts")
        try:
            answer = self.submit(read)
        except Exception as error:
            raise ProgramFailed("Drafts could not be read for a draft an earlier create left") from error
        if not isinstance(answer, Done):
            raise ProgramFailed(f"the read of Drafts answered {type(answer).__name__}")
        since = min(work.entry.time for work in earlier)
        try:
            found = draft_marked(answer.answer, mark=key, since=since)
        except ProgramFailed as error:
            raise ProgramFailed(f"Drafts cannot tell whether an earlier create left a draft: {error}") from error
        if found is None:
            return None
        named = json.dumps({"id": found.item, "changeKey": found.version})
        return Done(named, (found,))

    def _sent_copy_read(
        self, sent: str, content: Message, number: int, *, since: datetime | None = None
    ) -> PendingSentCopy:
        """The pending read of the sent copy of the send of draft `sent`, work entry `number`
        (`docs/design/sends.md`, Order of steps, step 4). The first is due 20 seconds after
        `since`, or now where it is None, as after `/send`'s answer; or after the send time of a
        message sent to go later, or after the time before which it is not delivered, where either
        is later (`_goes_later`). Nothing here raises, because the send has been made."""
        now = self._clock() if since is None else since
        goes = _goes_later(content)
        start = now if goes is None else max(now, goes)
        return PendingSentCopy(
            work=number,
            item=sent,
            due=start + timedelta(seconds=SENT_COPY_DELAY),
            submitted_hash=text_hash(content.body_type, content.text),
        )

    def _put_off_read(self, pending: PendingSentCopy, at: int) -> None:
        """Puts off the read `at` of `pending`'s reads until its time (`SENT_COPY_READS`)."""
        delay = (_read_times(pending)[at] - self._clock()).total_seconds()
        self._later(max(0.0, delay), lambda: self._read_pending(pending, at))

    def _read_pending(self, pending: PendingSentCopy, at: int) -> None:
        """Makes the read `at` of `pending`'s reads. A sent copy found is recorded, which ends the
        pending row; otherwise, as where the records refuse the copy, the next read whose time has
        not passed is put off, and after the last the copy is recorded missing with why. The send's outcome stays as it is, because the
        send has been made, and nothing here raises, because it runs off any caller's thread."""
        try:
            found = self._sent_copy(pending)
        except Exception:
            _log.exception("the sent copy of work entry %d was not read back", pending.work)
            found = MissingReason.READ_FAILED
        if isinstance(found, SentCopy):
            if self._keep_sent_copy(found, pending):
                return
            # Read again as a read that failed, so that the pending row ends after the last read
            # (the review of E4.3 outcomes 3 to 5, fault 3).
            found = MissingReason.READ_FAILED
        now = self._clock()
        times = _read_times(pending)
        following = [later for later in range(at + 1, len(times)) if times[later] > now]
        if following:
            self._put_off_read(pending, following[0])
            return
        try:
            self._records.record_missing_sent_copy(MissingSentCopy(pending.work, found, now))
        except Exception:
            _log.exception("the missing sent copy of work entry %d was not recorded", pending.work)
            return
        _log.warning(
            "the sent copy of work entry %d was not found: %s", pending.work, found.value
        )

    def _sent_copy(self, pending: PendingSentCopy) -> SentCopy | MissingReason:
        """The sent copy of `pending`'s send, read through `submit` under the send's own request
        and session; or why there is none to record yet."""
        entry = self._records.work(pending.work).entry
        asked_by = Asker(request=entry.request, session=entry.session)
        try:
            answer = self.submit(read_sent_copy(pending.item, asked_by))
        except NotFoundOrInvalid:
            return MissingReason.NOT_FOUND
        except Exception:
            _log.exception("the sent copy of work entry %d could not be read", pending.work)
            return MissingReason.READ_FAILED
        if not isinstance(answer, Done):
            _log.error("the read of work entry %d's sent copy was held", pending.work)
            return MissingReason.READ_FAILED
        try:
            copy = sent_copy_in(
                answer.answer,
                work=pending.work,
                submitted_hash=pending.submitted_hash,
                read=self._clock(),
            )
        except ProgramFailed:
            _log.exception("the sent copy of work entry %d could not be read", pending.work)
            return MissingReason.READ_FAILED
        return MissingReason.STILL_A_DRAFT if copy is None else copy

    def _keep_sent_copy(self, copy: SentCopy, pending: PendingSentCopy) -> bool:
        """Records `copy` through the records' writer, and warns where its text is not the text
        approved or its mark is not the key of the create that made the draft (records R-108).
        False where the records refuse it or fail, so that the caller reads it again."""
        try:
            self._records.record_sent_copy(copy)
        except Exception:
            _log.exception("the sent copy of work entry %d was not recorded", copy.work)
            return False
        if copy.changed:
            _log.warning("the sent copy of work entry %d differs from the text approved", copy.work)
        if copy.mark != create_key(self._records, copy.work, pending.item):
            _log.warning(
                "the sent copy of work entry %d does not carry its create's key", copy.work
            )
        return True

    def look_for_cut_off(self, cut_off: UnknownOutcome) -> UnknownOutcome:
        """`cut_off`, a call the last stop cut off as `gate.mark_cut_off` gave it, with whether it
        went: where it is a send of one draft whose work entry ended unknown, Sent Items is read for
        its copy, as for a send whose outcome turned unknown while the process ran
        (`docs/areas/approvals/design/gate.md`, "When a step fails"; the review of E4.3 outcomes 3
        to 5, fault 5). Any other call is given back as it is. Never raises, and never sends."""
        if cut_off.effect is not Effect.SENDING or len(cut_off.items) != 1:
            return cut_off
        found = self.sent_items_say(cut_off)
        if found is None:
            return cut_off
        return replace(cut_off, went=isinstance(found, Went))

    def sent_items_say(self, cut_off: UnknownOutcome) -> InSentItems | None:
        """What Sent Items says of `cut_off`, a send of one draft whose work entry ended unknown,
        read as `look_for_cut_off` reads it, telling a copy not found apart from a read that cannot
        tell (a read that fails, or one past a page), so that the core's start tells him of a kept
        send it cannot tell of (reviewer's round-5 medium 4 on E4.3b). None where it is no such
        send, or its work entry cannot be found. Never raises, and never sends."""
        entry = self._unknown_send_of(cut_off)
        if entry is None:
            return None
        asked_by = Asker(request=entry.entry.request, session=entry.entry.session)
        found = self._look_in_sent_items(asked_by, cut_off.items[0], entry.number)
        if isinstance(found, Went):
            self._found_went.add(entry.number)  # So that a repeat is told it went.
        return found

    def records_say_went(self, cut_off: UnknownOutcome) -> bool:
        """Whether what the records keep of `cut_off`'s work, a send of one draft whose work entry
        ended unknown, says it went: its sent copy recorded, or its copy found in Sent Items by this
        process, so that the core's start marks its entry without reading Sent Items again
        (reviewer's round-6 high 1 on E4.3b). False where they do not, or cannot be read, which is
        logged. Never raises, and never sends."""
        entry = self._unknown_send_of(cut_off)
        if entry is None:
            return False
        try:
            return entry.number in self._found_went or (
                self._records.sent_copy(entry.number) is not None
            )
        except Exception:
            _log.exception("the sent copy of work entry %d could not be read", entry.number)
            return False

    def _unknown_send_of(self, cut_off: UnknownOutcome) -> Work | None:
        """The work entry of `cut_off`, a send of one draft whose work entry ended unknown; None
        for any other call, or where it cannot be found, which is logged."""
        if cut_off.effect is not Effect.SENDING or len(cut_off.items) != 1:
            return None
        try:
            sends = [
                work
                for work in self._records.work_approved_by(cut_off.approved_by)
                if work.entry.action == Effect.SENDING.value and work.outcome is Outcome.UNKNOWN
            ]
        except Exception:
            _log.exception("the work of a send the stop cut off could not be found")
            return None
        return sends[0] if sends else None

    def _look_in_sent_items(self, asked_by: Asker, sent: str, number: int) -> InSentItems:
        """Reads Sent Items through `submit` for the copy of the send of draft `sent`, whose work
        entry is `number` (`docs/areas/approvals/design/gate.md`, "When a step fails"). A read the
        effect table holds no row for is not made; one that fails, is put to him or whose answer
        cannot be read is logged. Each says nothing, and none is ever a write."""
        read = sent_items_read(asked_by)
        if effect_of(read.command) is not Effect.READING:
            return CannotTell("the effect table holds no row for the read of Sent Items")
        try:
            answer = self.submit(read)
            if not isinstance(answer, Done):
                raise TypeError(f"the read of Sent Items answered {type(answer).__name__}")
            since = self._records.work(number).entry.time
            mark = create_key(self._records, number, sent)
            return found_in_sent_items(answer.answer, draft=sent, mark=mark, since=since)
        except Exception:
            _log.exception("Sent Items was not read for the send of work entry %d", number)
            return CannotTell("Sent Items could not be read")

    def _as_it_now_stands(self, call: Call) -> Call:
        """A send of a draft, with the draft read again; any other call as it is. A change to a
        draft or message by `update-mail-message` is not read again here: `submit` made its read
        before it, and took its content from that read (`read_before`), just before the gate and
        this write, in the same pass."""
        sent = draft_sent(call.command)
        if sent is None:
            return call
        try:
            answer = self._run(read_draft(sent, call.asked_by), changes=False)
        except NotFoundOrInvalid as refused:
            raise DraftNotRead.of(refused) from refused
        try:
            draft = draft_in(answer)
        except NotFoundOrInvalid as error:  # Its one refusal: the message is no longer a draft.
            raise NoLongerADraft(str(error)) from error
        # The ID stays the one its path names, because Graph may answer with another form of it.
        items = (ItemVersion(sent, draft.version.version),)
        return replace(call, items=items, content=draft.content)

    def _finish(
        self,
        authorised: Authorised,
        number: int,
        outcome: Outcome,
        items: tuple[ItemVersion, ...] = (),
        *,
        ends_pending: bool = False,
        destination: str | None = None,
    ) -> None:
        """The gate first, because after a crash its store corrects the records. With
        `ends_pending`, the pending read of the sent copy kept before a send that failed ends in the
        same transaction as the work (meta's merge review of E4.3, writes item 5). `destination` is
        the folder a move's answer put the message in.

        Where the gate cannot end the approval, as where its store is locked, the failure is logged
        with the work entry's number alone and the approval is left in use: the work entry is still
        ended with the write's own outcome, so that the caller is given that outcome and not the
        gate's error, and the next start, finding the approval in use and its work ended, ends the
        approval from it and tells no cut-off (`Gate.mark_cut_off`; reviewer's round-10 high 1 on
        E4.3b). A stop passes, before the work entry is ended, so that the next start tells it as cut
        off."""
        try:
            self._finish_approval(authorised, outcome)
        except Exception:
            _log.exception("the approval of work entry %d was not ended", number)
        if ends_pending:
            self._records.finish_work(number, outcome, self._clock(), items, ends_pending=True)
        elif destination is not None:
            self._records.finish_work(
                number, outcome, self._clock(), items, destination=destination
            )
        else:
            self._records.finish_work(number, outcome, self._clock(), items)

    def _finish_approval(self, authorised: Authorised, outcome: Outcome) -> None:
        if authorised.approval is not None:
            self._gate.finish(authorised.approval, outcome)

    def _run(self, call: Call, *, changes: bool) -> str:
        """The only place a route is called from."""
        command = call.command
        unasked = call.asked_by.request is None
        target = save_target(command)
        if target is not None:
            return self._save(call, target, changes=changes, unasked=unasked)
        match command.route:
            case Route.MGRAPHCTL:
                return self._mgraphctl.run(
                    _mgraphctl_args(command),
                    _standard_input(call),
                    changes=changes,
                    unasked=unasked,
                )
            case Route.SOFTERIA:
                return self._softeria.call(
                    command.name, command.inputs(), changes=changes, unasked=unasked
                )
            case Route.EXCHANGE:
                return self._exchange.run(
                    command.name, command.inputs(), changes=changes, unasked=unasked
                )

    def _save(self, call: Call, target: str, *, changes: bool, unasked: bool) -> str:
        """C22's or Mail 10's save, which mgraphctl writes into a fresh private folder of `writes`
        and `writes` then puts at `target` by a move that fails where the name holds anything, a
        link included, and follows no link there (review j, fault 3; meta's ruling of 2026-12-22).
        mgraphctl's `--output` writes through a link, so a link planted at `target` after the
        effect check would take the bytes elsewhere. Only the command mgraphctl runs names the
        private folder: the call, and so its digest, its key and what the gate and the records
        hold, keep `target`. The private folder is in the working folder, beside the file, so the
        move stays on one volume; its name begins with a dot, which the folder's own tools refuse,
        and it is removed in every outcome. The working folder is told the file is a saved
        attachment before mgraphctl is run, and so where the save then fails, which leaves a name
        it reads only through the hidden-text step."""
        # With a working folder, `submit` has refused a target anywhere but directly in it, and the
        # file goes into the folder by the path it resolves, never back through the target's folders.
        place = target_folder = Path(target).parent
        if self._work_folder is not None:
            place = target_folder = self._work_folder.resolve(".")
        try:
            private = Path(tempfile.mkdtemp(prefix=".saving-", dir=place))
        except OSError as error:  # Nothing was asked of mgraphctl.
            raise ProgramFailed(f"a save's private folder could not be made: {error}") from error
        try:
            held = private / PurePath(target).name
            if self._work_folder is not None:
                # Before the file is there, so that no read finds it before it is known as saved:
                # its text reaches a model only through the hidden-text step (arrivals R-114).
                try:
                    self._work_folder.saved(PurePath(target).name)
                except OSError as error:  # Nothing was asked of mgraphctl.
                    raise ProgramFailed(
                        f"the working folder could not keep that the file is saved: {error}"
                    ) from error
            answer = self._mgraphctl.run(
                _mgraphctl_args(_saving_to(call.command, held)),
                _standard_input(call),
                changes=changes,
                unasked=unasked,
            )
            _put_without_replacing(held, target_folder / PurePath(target).name)
            return _naming_target(answer, str(held), target)
        finally:
            shutil.rmtree(private, ignore_errors=True)
            if os.path.lexists(private):
                _log.warning("a save's private folder could not be removed: %s", private)

    @contextmanager
    def _alone(self, key: str) -> Generator[None]:
        """Holds back the same write until this one has ended, so that it finds this one done."""
        with self._one_ended:
            self._one_ended.wait_for(lambda: key not in self._under_way)
            self._under_way.add(key)
        try:
            yield
        finally:
            with self._one_ended:
                self._under_way.remove(key)
                self._one_ended.notify_all()


def _read_times(pending: PendingSentCopy) -> list[datetime]:
    """When each of `pending`'s reads is due (`SENT_COPY_READS`)."""
    return [pending.due + timedelta(seconds=offset) for offset in SENT_COPY_READS]


def _goes_at(send_at: str | None) -> datetime | None:
    """The send time of a message sent to go later, as Graph gives `SystemTime 0x3FEF` (UTC, with
    `Z` and up to seven digits of a second), or None where there is none or it cannot be read."""
    if send_at is None:
        return None
    whole, dot, rest = send_at.removesuffix("Z").partition(".")
    text = f"{whole}.{rest[:6]}" if dot else whole
    try:
        goes = datetime.fromisoformat(text)
    except ValueError:
        _log.warning("a send time Graph gave could not be read")
        return None
    return goes.replace(tzinfo=UTC) if goes.tzinfo is None else goes


def _goes_later(content: Message | None) -> datetime | None:
    """The later of `content`'s send time and the time before which it is not delivered, which is
    the time before which no copy of it can reach Sent Items, as the pending read of its sent copy
    takes it (`Writes._sent_copy_read`); None where it has neither or neither can be read
    (reviewer's review of E4.3's round 5, item 6)."""
    if content is None:
        return None
    times = [goes for goes in (_goes_at(content.send_at), _goes_at(content.deliver_at)) if goes]
    return max(times, default=None)


def _send_time_shown(goes: datetime | None, call: Call) -> str:
    """The send time `goes` as a refusal tells it: in his mailbox's zone with the zone's name,
    as the `[waiting]` send prompt shows it (`gate.prompts._goes_at`). The zone is the leading
    `--tz <zone>` of the call's mgraphctl command, or else the call's own (`Call.zone`). Where
    neither names a zone that is known, the time is given in UTC, labelled so, because a refusal is
    told whatever the call names; where the time cannot be read, it is "its send time"."""
    if goes is None:
        return "its send time"
    arguments = call.command.arguments
    zone = call.zone
    if call.command.route is Route.MGRAPHCTL and arguments[:1] == ("--tz",) and len(arguments) > 1:
        zone = arguments[1]
    shown_in = ZoneInfo("UTC")
    if zone is not None:
        try:
            shown_in = ZoneInfo(zone)
        except (ZoneInfoNotFoundError, ValueError):
            _log.warning("his zone is not known, so a send time is told in UTC")
    return f"{goes.astimezone(shown_in):%Y-%m-%d %H:%M}, {shown_in.key}"


_UNASKED_NEVER = {
    Effect.SENDING,
    Effect.SETTING_REPLIES_OR_FORWARDING,
    Effect.MEETING,
    Effect.SHARING_HIS_CALENDAR,
    Effect.UNKNOWN,
}
"""What work that runs unasked never does in 0.1.0, because each sends or lets mail go out, or, for
an unknown effect, may."""

_SEND_UNLESS_TOLD = {Effect.ANSWERING, Effect.DELETING_AN_EVENT, Effect.CHANGING_AN_EVENT}
"""Effects that send unless the call's `event` says it sends nothing."""

_ALONE = {Effect.EVENT_WITHOUT_A_MESSAGE, Effect.DELETING_A_FOLDER_OR_ITEM}
"""The effects `effect_after_read` gives a change to an event that has no one else on it before or
after the call and reaches no one beyond them: such a change sends no message."""


def _refuse_unasked_send(
    call: Call, effect: Effect, *, before_read: bool = False, read_alone: bool = False
) -> None:
    """Work that runs unasked sends nothing in 0.1.0 (Aaron, 2026-12-22, cut A; `docs/plans/overview.md`,
    "Version 0.1.0"): a call no words of his asked for is refused before any call where it sends or
    may send, an unknown effect included.

    A calendar primitive tells an update as sent where its inputs cannot show that the event has no
    one else on it, which only `submit`'s read shows (`calendar.primitives.changing._event_after`).
    So with `before_read`, for a call with reads before it, that word is not yet judged; and with
    `read_alone`, where the read showed the event alone before and after and the effect was found
    from it, the change sends nothing whatever the primitive told.

    The create of a draft to send, the first step of every send, is refused too, so that no draft
    is left in his Drafts for a send that would be refused next (reviewer, optional low on E4.3's
    merge of main); a draft only kept is made through softeria, not by such a create."""
    if call.asked_by.request:
        return
    event = call.event
    told_update = event is not None and event.sends_update and not (before_read or read_alone)
    sends = (
        effect in _UNASKED_NEVER
        or creates_a_draft_to_send(call.command)
        or told_update
        or (effect in _SEND_UNLESS_TOLD and event is None)
    )
    if sends:
        raise NoPermission("Work that runs unasked sends nothing, so this was not done.")


def _key(
    call: Call, effect: Effect, action: deciding.Action | None, *, by_setting: bool = False
) -> str:
    """The idempotency key: the same work under the same request, or for unasked work under the same
    setting (C-24; `docs/design/writes.md`, "The idempotency key"), but for a send of a draft. The
    setting's ID is the row of the action the call carries out; a call made under a setting with no
    action, which only he can approve, is keyed by its setting's run, so the check holds within that
    run. With `by_setting`, a call with no action that names its setting is keyed by that setting:
    a held call he approved whose first submission came with an action and so was keyed so, that it
    finds the work that submission keyed (meta's review of E6.4's changes to other lanes' modules,
    item 1), and the look for the same write that `submit` makes first for any other such call
    (lane-h's re-review of E6.4, finding 2).

    A send of a draft is keyed by its draft's ID alone, with the effect, without its content, its
    request or any option of its command, so that an option that changes nothing sent gives the same
    key (meta's review of E4.3's fix round, fault 7), because a draft can be sent only once: its
    repeat after the draft went, which reads no draft and so carries no content, then finds the
    first send, and so does a send under a new request, which `submit` refuses where the first went
    or may have gone (meta's merge review of E4.3, writes item 1). The key names the draft from the
    work entry's start, so a send that a stop cut off, whose entry ends unknown with no item, is
    found too. So a send under another zone, whose command leads with a `--tz` pair, finds the first
    one done or unknown. The approval digest still covers the content.

    A create of a send's draft from JSON leaves the `--tz` pair out of its digest too, for the same
    reason, so that a retry under another zone finds the first create and makes no second draft
    (writes item 3)."""
    asked_by = call.asked_by
    asker: list[str]
    if asked_by.request:
        asker = [asked_by.request]  # The form from before unasked work had a key.
    elif asked_by.setting_run and action is not None:
        asker = ["setting", action.row.name]
    elif asked_by.setting_run and by_setting and asked_by.setting:
        asker = ["setting", asked_by.setting]
    elif asked_by.setting_run:
        asker = ["setting run", asked_by.setting_run]
    else:
        raise ValueError("a write needs the request or the setting's run that asked for it")
    sent = draft_sent(call.command)
    if sent is not None:
        covered = json.dumps([effect.value, sent])
        return hashlib.sha256(covered.encode("utf-8")).hexdigest()
    if creates_a_draft_to_send(call.command):
        call = replace(call, command=without_his_zone(call.command) or call.command)
    covered = json.dumps([effect.value, digest(call), *asker])
    return hashlib.sha256(covered.encode("utf-8")).hexdigest()


def _same_fields(kept: str | None, now: str | None, *, whole: bool) -> bool:
    """Whether a write kept with `kept` is the same work as one judged by `now`: a hash missing on
    either side matches only one missing on the other, so a write made without one is never
    taken for a write whose item has changed.

    Otherwise, with `whole`, the whole set is compared, each field and its hash. Its callers give
    it for the fields the call's caller supplied, the kept fields `submit` and the dry run look for
    under the setting's key: a hash that names fewer fields, or none, would match any write of the
    key whose fields it leaves out, so a caller's `fields` could choose an `AlreadyDone` (meta's
    review of E6.4's changes to other lanes' modules, item 6).

    Without `whole`, only the fields named on both sides are compared, for the fields
    `_fields_read` worked out, which no caller chooses: an edit of the setting that reads one more
    field or one fewer, or a part that lapses and so drops its conditions from `_parts`, changes
    which fields are read and not the item, and C-24 makes the write again only for a changed item
    (meta's second-round review of E6.4, item 3). A field read both times whose hash differs makes
    it again."""
    if kept is None or now is None:
        return kept == now
    then, hashes = _hashes(kept), _hashes(now)
    if then is None or hashes is None:
        # Only `submit` writes these, so a defect or a store changed by hand; the write is made
        # again rather than he be told work was done that may not have been (lane-h's security
        # review of E6.4, fault 5).
        _log.warning(
            "a setting's write kept item fields that are not a JSON object of texts, so it is"
            " not taken as done before"
        )
        return False
    if whole:
        return then == hashes
    return all(then[field] == hashes[field] for field in then.keys() & hashes.keys())


def fields_hash_as_kept(kept: str | None, item: ItemFacts) -> bool:
    """Whether `item`'s fields hash now as a setting's write done before kept them in `kept`, its
    work entry's `fields`: each kept field is hashed from `item` as `_fields_read` hashes it, in the
    form the conditions compare (`_as_compared`), and every one must match. A field the write did
    not keep is not compared, so a change to a field no condition read leaves the item as kept.

    The core's step 1 of `put_categories_on_events` asks it of a happening, so that the change the
    work's own write brought starts nothing (E8.6, "The core join's design", step 1; R-235). The
    hashing stays here, its one owner. A write that kept no hash, or kept none that can be read or
    names no field, shows nothing of the item as it left it, so it matches no item."""
    if kept is None:
        return False
    then = _hashes(kept)
    if not then:
        return False
    named = _as_compared(item)
    return all(
        field in named and _hashed(json.dumps(named[field])) == hashed
        for field, hashed in then.items()
    )


def _hashes(text: str) -> dict[str, str] | None:
    """The hashes `_fields_read` wrote, by field; None where `text` is not a JSON object whose keys
    and values are all texts."""
    try:
        named: object = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(named, dict):
        return None
    pairs = cast("dict[object, object]", named)
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in pairs.items()):
        return None
    return cast("dict[str, str]", pairs)


def _check_asker(call: Call, action: deciding.Action | None, effect: Effect) -> None:
    """Refuses a call whose `Asker` fields do not agree with each other or with its action: a write,
    or any call with an action, is asked by exactly one of his request or a setting's run; one
    that names its setting names its run too; and an action is asked by the same
    (`deciding.Asker`), a setting's action only by a run that names the setting of its row, since
    `deciding` reads that setting. A run that names no setting is the core's own work, keyed by its
    run, which only he approves (`_key`): it comes with no action, so it never borrows a setting's
    approval by naming the setting in its action (meta's gate fault of 2026-12-22, E4.1). A read
    with no action may come from neither, as the core's own reads do, but never from both (lane-h's
    security review of E6.4, fault 9; the lead's ruling 4 on the merge of main).

    `effect` is the command's alone: the read before a call may change which write it is, but never
    makes a read of a write or a write of a read."""
    asker = call.asked_by
    by_request = asker.request is not None
    by_setting = asker.setting is not None or asker.setting_run is not None
    if by_request and by_setting:
        raise ValueError("a call is asked by his request or by a setting's run, not both")
    if action is None and effect is Effect.READING:
        return
    if asker.setting is not None and asker.setting_run is None:
        raise ValueError("a write needs its request or its setting's run, not a setting alone")
    if not by_request and asker.setting_run is None:
        raise ValueError("a write needs the request or the setting's run that asked for it")
    if action is not None:
        expected = deciding.Asker.REQUEST if by_request else deciding.Asker.SETTING
        if action.asked_by is not expected:
            raise ValueError(f"the call is asked by {expected} and its action by {action.asked_by}")
        if action.asked_by is deciding.Asker.SETTING and asker.setting != action.row.name:
            # `deciding` reads the setting of the action's row, so a run that names no setting, or
            # another, would borrow that setting's approval (meta's gate fault of 2026-12-22).
            raise ValueError(
                f"the call names the setting {asker.setting} and its action the setting"
                f" {action.row.name}"
            )


def _not_barred(answer: Result | Barred) -> Result:
    """`submit_unasked`'s answer. Work that runs unasked sends nothing (`_refuse_unasked_send`), so
    the send check, the one thing that bars, never reaches its calls; were one barred all the same,
    `bar` has recorded it as not done, and it is refused as one no setting approves."""
    if isinstance(answer, Barred):
        raise NoPermission(
            f"Not done: {answer.limit} barred it under the setting {answer.setting_id}."
        )
    return answer


def _as_compared(item: ItemFacts) -> dict[str, object]:
    """Each field of `item` in the form the conditions compare it (`Condition.matches`), so that a
    difference they cannot see, such as an address's case or the recipients' order, is no change on
    the item: texts lowercased but not stripped, since the conditions see a space, the sender's
    domain as the part after its last "@", the subject as its set of words, lists as sorted sets,
    and the time as its clock time in its own zone. Tags None and none stay apart, as an unknown
    detail and a known empty one."""

    def lowered(text: str | None) -> str | None:
        return None if text is None else text.lower()

    return {
        "sender": lowered(item.sender),
        "sender domain": None if item.sender is None else item.sender.rpartition("@")[2].lower(),
        "recipients": sorted({address.lower() for address in item.recipients}),
        "folder": lowered(item.folder),
        "subject": None if item.subject is None else sorted(set(item.subject.lower().split())),
        "kind": lowered(item.kind),
        "tags": None if item.tags is None else sorted({tag.lower() for tag in item.tags}),
        # The time window reads only the clock time, in the zone the time carries.
        "at": None if item.at is None else item.at.time().isoformat(),
        "count": item.count,
    }


def _hashed(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


_TRIED = "_stevens_route_called"
"""The attribute of an error raised once a write's route was called."""

_NOT_SENT = "_stevens_not_sent"
"""The attribute of an error `Writes.submit` raised before any write's route was called, so that
nothing was sent (reviewer's round-6 low 6 on E4.3b)."""


def _tag(error: BaseException, tag: str) -> None:
    try:
        setattr(error, tag, True)
    except (AttributeError, TypeError):  # An error that takes no attribute is read as untagged.
        _log.warning("a %s could not be tagged", type(error).__name__)


_LEFT_IN_USE = "_stevens_approval_left_in_use"
"""The attribute of the error of a send whose outcome turned unknown, raised once its route was
called, whose approval `Writes` left in use because the records could not end its work entry or
the gate could not end the approval (reviewer's round-8 and round-9 highs 1 on E4.3b)."""


def approval_left_in_use(error: BaseException) -> bool:
    """Whether `Writes.submit` raised `error` for a send whose outcome turned unknown and whose
    approval it left in use because the records could not end its work entry or the gate could not
    end the approval (`_end_unknown_send`), so that the next start would find it cut off though he
    was told of it in this run (reviewer's round-7, round-8 and round-9 highs 1 on E4.3b). False
    for a stop's `KeyboardInterrupt` or `SystemExit`,
    whose approval is left in use so that the next start tells him it was cut off, and for any
    other error."""
    return getattr(error, _LEFT_IN_USE, False) is True


def not_sent(error: BaseException) -> bool:
    """Whether `Writes.submit` raised `error` before it called any write's route, as before a
    send's `/send`, so that nothing was sent: on the read of the draft before it, at the gate or
    before it (reviewer's round-6 low 6 on E4.3b). False for an error also tagged as raised once a
    route was called, whatever else tagged it (round-8 medium 3)."""
    return getattr(error, _NOT_SENT, False) is True and getattr(error, _TRIED, False) is not True


_IN_SENT_ITEMS = "_stevens_in_sent_items"
"""The attribute of a bug's error that holds what Sent Items said of the send it ended."""


def _with_sent_items(error: BaseException, found: InSentItems) -> None:
    try:
        setattr(error, _IN_SENT_ITEMS, found)
    except (AttributeError, TypeError):  # An error that takes no attribute says nothing.
        _log.warning("what Sent Items said could not be kept on a %s", type(error).__name__)


def in_sent_items_of(error: BaseException) -> InSentItems | None:
    """What Sent Items said of the send that `error` ended, where `Writes.submit` read it before
    raising a bug's error as itself after the send (`SendOutcomeUnknown.in_sent_items` holds it for
    any other error); None where it read none."""
    found = getattr(error, _IN_SENT_ITEMS, None)
    return found if isinstance(found, Went | NotFound | CannotTell) else None


def _outcome_of(error: BaseException, effect: Effect) -> Outcome:
    """How a write that raised `error` ended. One whose route raised `NotStarted` sent nothing, so
    it failed, whatever it would have done; a route raises it only before its program starts, so no
    other error, a `ValueError` or an `OSError` included, is taken as never started (meta's review
    of E4.3's fix round, fault 3, and of its second fix round, fault A)."""
    if isinstance(error, NotStarted):
        return Outcome.FAILED
    if not isinstance(error, M365Error) or isinstance(error, OutcomeUnknown):
        return Outcome.UNKNOWN
    if effect in _MAY_SEND and isinstance(error, ProgramFailed):
        return Outcome.UNKNOWN  # It may have failed after Graph took the send.
    return Outcome.FAILED


def _standard_input(call: Call) -> str | None:
    arguments = call.command.arguments
    asked_for = _TEXT_ON_STANDARD_INPUT in zip(arguments, arguments[1:], strict=False)
    return call.content.text if asked_for and call.content is not None else None


def _saving_to(command: Command, held: Path) -> Command:
    """`command`, a save, with `held` as its `--output` in place of the target."""
    arguments = list(command.arguments)
    arguments[arguments.index("--output") + 1] = str(held)
    return replace(command, arguments=tuple(arguments))


def _put_without_replacing(held: Path, target: Path) -> None:
    """Puts the file mgraphctl saved at `held` at `target`, by one call of the system that fails
    where `target` names anything, a link that leads nowhere included, and writes through no link
    there. On Windows, `os.rename` is `MoveFileExW` without `MOVEFILE_REPLACE_EXISTING`, which
    refuses a name that exists, a link's own included. Elsewhere `os.rename` replaces the name, so
    the file is hard-linked to it instead (`link`, which fails with `EEXIST` on a name that exists
    and does not follow a link at the new name), and the private folder's removal then takes its
    other name away. Raises `NotFoundOrInvalid` where the name is taken, and `ProgramFailed` where
    mgraphctl left no file or the file cannot be put there."""
    try:
        if not stat.S_ISREG(held.lstat().st_mode):
            raise ProgramFailed("mgraphctl's save left something other than a file")
    except FileNotFoundError as error:
        raise ProgramFailed("mgraphctl ended without saving the file") from error
    try:
        if os.name == "nt":
            os.rename(held, target)
        else:
            os.link(held, target)
    except FileExistsError as error:
        raise NotFoundOrInvalid(TAKEN) from error
    except OSError as error:
        raise ProgramFailed(f"the saved file could not be put at its name: {error}") from error


def _naming_target(answer: str, held: str, target: str) -> str:
    """mgraphctl's answer to a save, with the private path it names replaced by the target, in each
    of the two forms JSON may write it."""
    for ascii_only in (True, False):
        given = json.dumps(held, ensure_ascii=ascii_only)[1:-1]
        wanted = json.dumps(target, ensure_ascii=ascii_only)[1:-1]
        answer = answer.replace(given, wanted)
    return answer


_MOVES = frozenset({Effect.MOVING_A_MESSAGE, Effect.MOVING_TO_DELETED_ITEMS_OR_JUNK})
"""The effects of work that moves a message, whose answer's folder the work entry keeps."""


def _destination(answer: str) -> str | None:
    """The `parentFolderId` of a move's answer, the folder it put the message in, so that the
    take-in names the move only where it found the message there (records R-161 under immutable
    IDs, R-66); None where the answer gives none. Never raises, because the call has been made.
    Two answers put the product's move to him (meta's R-66 review, item 4): one with no
    `parentFolderId`, whose move names no folder, and one with no `id`, for which `_done` keeps the
    caller's ID, an ordinary one where a session made the call, which the take-in's immutable ID
    never matches. Graph's answer to a move gives both."""
    try:
        named: Any = json.loads(answer)
    except (ValueError, RecursionError):
        return None
    match named:
        case {"parentFolderId": str(folder)} if folder:
            return folder
        case _:
            return None


def _done(call: Call, answer: str) -> Done:
    """Never raises, because the call has been made."""
    try:
        named: Any = json.loads(answer)
    except (ValueError, RecursionError):
        named = None
    match named:
        case {"id": str(item), "changeKey": str(version)}:
            return Done(answer, (ItemVersion(item, version),))
        case {"id": str(item)}:
            return Done(answer, (ItemVersion(item),))
        case _:
            return Done(answer, call.items)



def _mgraphctl_args(command: Command) -> tuple[str, ...]:
    """mgraphctl's command line, with a leading `--tz <zone>` pair before the subcommand
    (`effects.without_his_zone`)."""
    rest = without_his_zone(command)
    if rest is None or rest is command:
        return (*command.name.split(), *command.arguments)
    return (*command.arguments[:2], *rest.name.split(), *rest.arguments)
