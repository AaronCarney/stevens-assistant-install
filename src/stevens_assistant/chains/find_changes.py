"""`find_changes`, the pass `edge_triggers` runs at the delta query's interval (Stevens project,
`docs/areas/assistant/areas/unasked-work/design/triggers.md`, "Pieces" and "Data"; the take-in design,
`docs/areas/records/design/take-in.md`, "The readers" and "Order of steps"). Every step is code.

Its delta reads run on the take-in's readers in the records store's `reader_marks`, from the marks
the take-in kept at the core's start: `delta:mail:folders` for his folder list (Mail 60), then
`delta:mail:folder:<folder ID>` for each folder that list holds (Mail 59), `delta:calendar` for his
main calendar's view (C34), and contacts' `changes_since` under the reader `delta`, which keeps its
marks in the same table. For each entry a read gives it starts `take_in_account` with `ChangeFound(source,
change, folder, read)`, the entry as the primitive gave it and the time the read gave it, at which
the take-in finds it. For new mail it reads the Inbox a second time, from its own reader
`new_mail:inbox`, which no take-in moves, and starts `new_mail` for each new message. It keeps each
reader's new mark only after it has started the chains for every entry of that read, so that a pass
that fails part way reads the same changes again.

The reads are passed in, each already bound to `writes.submit` and to `ASKED_BY`, because
`changes_since` is in `contacts.operations`, which ranks above `chains` (CH-153), and so that a test
passes stubs. `requests.find_changes_reads` binds them.

Where a source's read cannot be given as entries without losing removals (the design's extension 3a:
the calendar's mark is refused or missing; contacts' read restarted or removed a folder; a mail
list's mark or a folder's mark was refused, a folder left the list, or a folder held from the last
pass has no mark and is read whole), the pass gives none of
that source's entries, keeps none of its marks and starts `take_in_account` with `CatchUp(source)`,
which reads from the same marks, meets the same loss, writes it whole and keeps the new marks. While
`running` says that catch-up is queued or running, the pass treats the source the same way and starts
none. Mail's new messages are still announced from the pass's own reader of the Inbox.

The pass does the same where none of mail's or contacts' marks is kept, as after a setup whose read
failed, so that the take-in records the span from setup as missed; the calendar does so wherever it
has no link.

lane-f's choices, E6.2:
- New mail is a message in the read of `new_mail:inbox`, not removed, whose received time is at or
  after the time the last pass that kept that mark began (until one has, the time the chain was
  built), less `NEW_MAIL_MARGIN`, and for which no pass has started `new_mail` since the chain was
  built. A read that gave the whole folder (`full`, after Graph refused the mark, or with no mark
  yet) is judged the same way.
- `new_mail:inbox`'s mark is kept once every `new_mail` start of its read worked, and the take-in's
  Inbox mark once every `take_in_account` start of its own did: neither holds the other back.
- The new-mail read comes after the folders', and is made even where one of them raised.
- A folder that left the list loses its reader's use; the catch-up drops its mark.
- After starting a catch-up the pass remembers the source's marks as they were and, while they are
  all still those, leaves the source to it for `CATCH_UP_AGAIN_AFTER`, then reads again and starts
  one again where the loss is still there, so that a catch-up that failed does not stop the source's
  reads until the core's next start. A `CatchUp` whose start raised is not remembered, so the next
  pass starts it again.
- The folders the pass holds go with the folder list mark it kept. Where it holds none, or the kept
  mark is another (the take-in's), it reads the changes from the kept mark, so that a folder that
  left is seen, and then the whole list.
- A pass that failed is still the previous pass for the margin: it began.
- A `start` that raises is logged and left out of `Found`, and its read's mark is not kept.
- A folder read that raises ends the folder reads; the folders read before it are dealt with.
- A folder read or the new-mail read that raises does not end the pass: calendar and contacts are
  read, and then the first error is raised. A later one is logged by its kind only.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol

from stevens_assistant.calendar.primitives.reads import ChangesExpired, EventChanges
from stevens_assistant.calls import Asker
from stevens_assistant.chains import Chain, Step
from stevens_assistant.chains.take_in_account.types import (
    FOLDER_UNREAD,
    CatchUp,
    ChangeFound,
    Source,
    folder_read,
)
from stevens_assistant.chains.take_in_account.types import Marks as ReaderMarks
from stevens_assistant.mail.primitives.changes import (
    FolderChanges,
    FolderListChanges,
    MessageChange,
)

_log = logging.getLogger(__name__)

NEW_MAIL_MARGIN = timedelta(minutes=10)
"""How far before the last pass that kept new mail's mark an Inbox message may have been received
and still count as new. Mail received earlier, such as overnight with the laptop off, is recorded by
the take-in alone (records R-70) and gets none of `new_mail`'s work. That is decided: catching it up
is the gap study's G-8, which Aaron deferred on 2026-12-18 to 0.6 (Stevens project,
`docs/design/chains/find-changes.md`, step 2)."""

CATCH_UP_AGAIN_AFTER = timedelta(minutes=30)
"""How long the pass waits for an ended catch-up to keep a new mark before it starts another."""

ASKED_BY = Asker(setting_run="find_changes")
"""Who asks for the reads: no request of his, so the run of this pass."""

FOLDERS_READER = "delta:mail:folders"
NEW_MAIL_READER = "new_mail:inbox"
"""The pass's own reader of the Inbox, for `new_mail`: outside the take-in's reader names, so that
no take-in, catch-up or core start moves it."""
CALENDAR_READER = "delta:calendar"
CONTACTS_READER = "delta"
TAKE_UP = "take_up_left_items"
"""The chain a pass that announces new mail starts with `"new_mail"`, to take up what new_mail left
(the reviewer's H1)."""


def folder_reader(folder: str) -> str:
    """The reader of one folder's messages, by the folder's Graph ID."""
    return f"delta:mail:folder:{folder}"


@dataclass(frozen=True)
class NewMail:
    """What `new_mail` is given."""

    message: str
    """The message's Graph ID."""


class Marks(Protocol):
    """The records store's `reader_marks`, through `Records.reader_mark`, `keep_reader_mark` and
    `reader_mark_kept`."""

    def reader_mark(self, reader: str) -> str | None: ...

    def keep_reader_mark(self, reader: str, mark: str, time: datetime) -> None: ...

    def reader_mark_kept(self, reader: str) -> datetime | None: ...


class ContactsRead(Protocol):
    """What the pass reads of `contacts.operations`' `Changes`, which `chains` may not import. Its
    folders are not items, so they start nothing."""

    @property
    def contacts(self) -> Sequence[object]: ...

    @property
    def removed_contacts(self) -> Sequence[object]: ...

    @property
    def removed_folders(self) -> Sequence[object]: ...

    @property
    def restarted(self) -> bool: ...


@dataclass(frozen=True)
class Reads:
    """Each bound to `writes.submit` and `ASKED_BY` (`requests.find_changes_reads`).

    `folder_list(mark)` is Mail 60's `folder_list_changes`; `folder(folder, mark)` Mail 59's
    `folder_changes`; `inbox()` gives the Inbox's folder ID (Mail 27, `get_folder`); `events(state)`
    C34's `event_changes` from a delta link, which raises `ChangesExpired`; `contacts(marks)`
    contacts' `changes_since` for the reader `delta`, which reads and keeps its marks through the
    value given."""

    folder_list: Callable[[str | None], FolderListChanges]
    folder: Callable[[str, str | None], FolderChanges]
    inbox: Callable[[], str]
    events: Callable[[str | None], EventChanges]
    contacts: Callable[[ReaderMarks], ContactsRead]


class _Held:
    """The marks contacts' read is given: it reads each from the records and holds what the read asks
    to keep, so that the pass keeps them only once every entry is started."""

    def __init__(self, marks: Marks) -> None:
        self._marks = marks
        self.kept: dict[str, str] = {}

    def mark(self, name: str) -> str | None:
        return self._marks.reader_mark(name)

    def keep(self, name: str, mark: str) -> None:
        self.kept[name] = mark


@dataclass(frozen=True)
class _Wait:
    """A catch-up the pass started."""

    marks: Mapping[str, str | None]
    """The source's marks as they were then."""
    since: datetime


@dataclass(frozen=True)
class Found:
    """What a pass started: the chains, by name, and what each was given, in the order started."""

    started: tuple[tuple[str, object], ...]


def find_changes(
    reads: Reads,
    marks: Marks,
    start: Callable[[str, object], object],
    running: Callable[[str, object], bool],
    clock: Callable[[], datetime],
    *,
    contacts_held: Callable[[], bool] = lambda: False,
) -> Chain[None, Found]:
    """`contacts_held` says whether softeria's sign-in needs him: while it does, the contacts step
    reads nothing and keeps its marks, and mail and the calendar are read as ever, since the pass is
    held source by source (triggers design, "Order of steps", step 2; E9.2's drift finding E2).
    `start` starts a chain by name and returns at once (the core's `StartChain`); a start that
    returns False or raises started nothing, and its read keeps its old mark, for the next pass to
    read again (lane-a's note 2100: the core returns False for a chain it has not built or once its
    stop has begun). `running(name,
    given)` says whether a chain of that name on that input is queued or running; the core gives it
    (`Core.chain_running`). Built once, at the triggers' start, and run at each interval as
    `chains.run(chain, None)`; between runs it keeps the folders it holds, the catch-ups it waits
    for, the IDs it started `new_mail` for and the time its last pass began."""
    folders: dict[str, None] | None = None  # In the order listed; None until a list was kept.
    folders_mark: str | None = None
    """The folder list mark `folders` goes with."""
    waits: dict[Source, _Wait] = {}
    announced: set[str] = set()
    inbox_read = clock()
    """When the last pass that kept new mail's mark began, so that passes that failed before it do
    not move the margin past mail they never read."""

    def left_to_catch_up(source: Source, now: datetime) -> bool:
        """Whether the pass leaves the source's entries and marks to a catch-up."""
        try:
            if running("take_in_account", CatchUp(source)):
                return True
        except Exception as error:
            # By its kind only, since its text could hold an item's.
            _log.error(
                "asking whether the %s catch-up runs failed (%s)",
                source.value,
                type(error).__name__,
            )
            return True
        wait = waits.get(source)
        if wait is None:
            return False
        unkept = all(marks.reader_mark(name) == mark for name, mark in wait.marks.items())
        if unkept and now - wait.since < CATCH_UP_AGAIN_AFTER:
            return True
        del waits[source]
        return False

    def catch_up(this: _Pass, source: Source, readers: Iterable[str]) -> None:
        # Read before the start, since the chain may keep its marks at once.
        before = {name: marks.reader_mark(name) for name in readers}
        if this.take_in(CatchUp(source)):
            waits[source] = _Wait(before, this.began)

    def read_folder_list(_: None) -> _Pass:
        this = _Pass(start, clock(), new_since=inbox_read - NEW_MAIL_MARGIN)
        this.mail_left = left_to_catch_up(Source.MAIL, this.began)
        kept = marks.reader_mark(FOLDERS_READER)
        changed = reads.folder_list(kept)
        if folders is not None and kept == folders_mark:
            before, listed = folders, changed
            there = {} if changed.full else dict(folders)
        else:
            # With no folders held for this mark, only the whole list says which they are.
            before, listed = {}, changed if changed.full else reads.folder_list(None)
            there: dict[str, None] = {}
        for change in listed.changes:
            if change.removed:
                there.pop(change.folder, None)
            else:
                there[change.folder] = None
        # A list read whole for a refused mark names no folder that left, and with no folders held
        # nothing else shows one did, so the refusal itself leaves mail to the catch-up.
        this.refused = kept is not None and changed.full
        this.unlisted = kept is None
        removed = {change.folder for change in changed.changes if change.removed}
        this.gone = (removed | before.keys()) - there.keys()
        this.held_before = frozenset(before)
        this.folders, this.folders_mark = there, changed.mark
        return this

    def read_mail(this: _Pass) -> _Pass:
        nonlocal folders, folders_mark
        # Taken before this pass keeps a mark, and handed to each take-in it starts, which runs in
        # its own thread (`ChangeFound.folder_read`).
        read_before = {folder: folder_read(marks, folder) for folder in this.folders}
        inbox = reads.inbox()
        got: list[tuple[str, str | None, FolderChanges, datetime]] = []
        failed: Exception | None = None
        for folder in this.folders:
            mark = marks.reader_mark(folder_reader(folder))
            try:
                read = reads.folder(folder, mark)
            except Exception as error:
                failed = error  # Raised below, once the folders read before it are dealt with.
                break
            got.append((folder, mark, read, clock()))
        # A folder this pass did not read, its read failed or never made, is kept as such, so that
        # a product move into it is not credited to a later move of his that its next read finds
        # (`folder_read`; the first fix round's review, item 2).
        read_now = {folder for folder, _, _, _ in got}
        for folder in this.folders:
            if folder not in read_now:
                marks.keep_reader_mark(FOLDER_UNREAD + folder, "", this.began)
        # Every folder is read before any entry is given, since one read whole for a refused mark
        # leaves all of mail to the catch-up.
        # With no mail mark kept, as after a setup whose read failed, the pass would keep marks over
        # a span nothing records as missed, so the take-in reads it.
        unmarked = this.unlisted and all(
            marks.reader_mark(folder_reader(folder)) is None for folder in this.folders
        )
        lost = (
            this.refused
            or unmarked
            or bool(this.gone)
            # A folder held from the last pass with no mark had a start fail then, so a message
            # that pass took in may have left it since, and reading it whole would not show that.
            or any(
                read.full and (mark is not None or folder in this.held_before)
                for folder, mark, read, _ in got
            )
        )
        if lost and not this.mail_left:
            readers = map(folder_reader, (*this.folders, *this.gone))
            catch_up(this, Source.MAIL, (FOLDERS_READER, *readers))
        left = this.mail_left or lost
        # A removal of a message another folder's read gives is the trace of its move under the one
        # immutable ID, and the entry in the other folder writes the move. It is not started, since
        # the take-ins run in their own threads in no set order, and one started first would write
        # a removal that never happened (meta's reviews of R-66, item 2, and of its fix round,
        # item 3).
        given_in: dict[str, set[str]] = {}
        for folder, _, read, _ in got:
            for change in read.changes:
                if not change.removed:
                    given_in.setdefault(change.message, set()).add(folder)
        for folder, _, read, given in got:
            all_started = True
            if left:
                continue
            for change in read.changes:
                if change.removed and given_in.get(change.message, set()) - {folder}:
                    continue
                all_started &= this.take_in(
                    ChangeFound(
                        Source.MAIL, change, folder, given, folder_read=read_before[folder]
                    )
                )
            if all_started:
                marks.keep_reader_mark(folder_reader(folder), read.mark, this.began)
        if not left:
            folders, folders_mark = this.folders, this.folders_mark
            marks.keep_reader_mark(FOLDERS_READER, this.folders_mark, this.began)
        # A mail read's error is held until calendar and contacts are read.
        this.failed = failed
        try:
            announce(this, inbox)
        except Exception as error:
            if this.failed is None:
                this.failed = error
            else:
                _log_later("new mail", error)
        return this

    def announce(this: _Pass, inbox: str) -> None:
        nonlocal inbox_read
        read = reads.folder(inbox, marks.reader_mark(NEW_MAIL_READER))
        all_started = True
        any_started = False
        for change in read.changes:
            if is_new(change, this.new_since):
                if this.start("new_mail", NewMail(change.message)):
                    announced.add(change.message)
                    any_started = True
                else:
                    all_started = False
        if all_started:
            marks.keep_reader_mark(NEW_MAIL_READER, read.mark, this.began)
            inbox_read = this.began
        if any_started:
            # new_mail leaves each message until its step 12 (the reviewer's H1), for its next run
            # to take up. A start that raised is logged, and the next pass with new mail starts
            # another, so it holds back no mark.
            this.start(TAKE_UP, "new_mail")

    def is_new(change: MessageChange, since: datetime) -> bool:
        return (
            not change.removed
            and change.received is not None
            and change.received >= since
            and change.message not in announced
        )

    def read_calendar(this: _Pass) -> _Pass:
        try:
            take_calendar(this)
        except Exception as error:
            if this.failed is None:
                raise
            _log_later("the calendar", error)
        return this

    def take_calendar(this: _Pass) -> None:
        if left_to_catch_up(Source.CALENDAR, this.began):
            return
        mark = marks.reader_mark(CALENDAR_READER)
        read = None
        if mark is not None:
            try:
                read = reads.events(mark)
            except ChangesExpired:
                pass
        if read is None:
            catch_up(this, Source.CALENDAR, (CALENDAR_READER,))
            return
        given = clock()
        all_started = True
        for entry in (*read.changed, *read.removed):
            all_started &= this.take_in(ChangeFound(Source.CALENDAR, entry, read=given))
        if all_started:
            marks.keep_reader_mark(CALENDAR_READER, read.state, this.began)

    def read_contacts(this: _Pass) -> Found:
        try:
            take_contacts(this)
        except Exception as error:
            if this.failed is None:
                raise
            _log_later("the contacts", error)
        if this.failed is not None:
            raise this.failed
        return Found(tuple(this.started))

    def take_contacts(this: _Pass) -> None:
        if contacts_held() or left_to_catch_up(Source.CONTACTS, this.began):
            return
        held = _Held(marks)
        read = reads.contacts(held)
        given = clock()
        # With no contacts mark kept the take-in reads the source, as for mail.
        unmarked = bool(held.kept) and all(marks.reader_mark(name) is None for name in held.kept)
        if read.restarted or read.removed_folders or unmarked:
            catch_up(this, Source.CONTACTS, held.kept)
        else:
            all_started = True
            for entry in (*read.contacts, *read.removed_contacts):
                all_started &= this.take_in(ChangeFound(Source.CONTACTS, entry, read=given))
            if all_started:
                for name, mark in held.kept.items():
                    marks.keep_reader_mark(name, mark, this.began)

    folder_list = Step(
        "find_folder_changes", "read the changes to his folder list", read_folder_list
    )
    mail = Step("find_mail_changes", "read each folder's changes and start their chains", read_mail)
    calendar = Step(
        "find_calendar_changes", "read the calendar's changes and start their chains", read_calendar
    )
    contacts = Step(
        "find_contact_changes", "read the contacts' changes and start their chains", read_contacts
    )
    return Chain(
        "find_changes", folder_list, {folder_list: mail, mail: calendar, calendar: contacts}
    )


def _log_later(read: str, error: Exception) -> None:
    """A read that raised after the one the pass raises, by its kind only, since its text could
    hold an item's."""
    _log.error("reading %s failed too (%s)", read, type(error).__name__)


@dataclass
class _Pass:
    """What one pass hands from step to step."""

    start_chain: Callable[[str, object], object]
    began: datetime
    new_since: datetime
    """A message received at or after this is new."""
    folders: dict[str, None] = field(default_factory=dict[str, None])
    """The folders to read, and `folders_mark` the folder list mark to keep with them."""
    folders_mark: str = ""
    gone: set[str] = field(default_factory=set[str])
    """The folders that left the list."""
    held_before: frozenset[str] = frozenset()
    """The folders held from the last pass."""
    refused: bool = False
    """Whether Graph refused the folder list's mark."""
    unlisted: bool = False
    """Whether no folder list mark is kept."""
    mail_left: bool = False
    """Whether a catch-up started before this pass has mail."""
    started: list[tuple[str, object]] = field(default_factory=list[tuple[str, object]])
    failed: Exception | None = None
    """The first mail read that raised, raised again once every source is read."""

    def start(self, chain: str, given: object) -> bool:
        """False where the start raised or returned False."""
        try:
            if self.start_chain(chain, given) is False:
                return False
        except Exception:
            _log.exception("starting %s failed", chain)
            return False
        self.started.append((chain, given))
        return True

    def take_in(self, found: ChangeFound | CatchUp) -> bool:
        return self.start("take_in_account", found)
