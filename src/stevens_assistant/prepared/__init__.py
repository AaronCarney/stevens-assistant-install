"""Prepared work: what the assistant has prepared and he has not yet used, kept apart from the records
because it is content (Stevens project, `docs/areas/assistant/design/prepared-work.md`). An entry is
kept until it is marked used or withdrawn, with no time limit, and `Prepared.listen` gives the change
feed.
"""

from __future__ import annotations

import builtins
import logging
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from threading import RLock
from typing import Literal, Self, overload

from pydantic import TypeAdapter

from stevens_assistant.calls import Call, Hidden
from stevens_assistant.store import Change, Row, Store, StoreError, StoreName, Value, open_store

_log = logging.getLogger(__name__)

SCHEMA_VERSION = 8
"""Raised by each change, with no migration, to the schema or to a kept content's fields that a row
kept before it cannot be read by. 2: `ShownClash.request` became required (11da04a), so a raised
request kept at 1 with a clash fails to read (meta's review of E6.7 round 4, F3). 3: the column
`made`, the time an entry was put (E4.3b), which a row kept at 2 lacks. 4: the table `sends`, each
entry's last send bound to its call (reviewer's round-3 medium 2 on E4.3b), which a store kept at 3
lacks. 5: the column `went` of `sends`, a send Sent Items showed went whose mark was not saved
(reviewer's round-4 medium 2 on E4.3b), which a store kept at 4 lacks. 6: the column `request` of
`sends` dropped, which nothing read (reviewer's round-5 low 4 on E4.3b), so that a store kept at 5
holds a column this version does not make. 7: `sends` keeps a row for each send of an entry, keyed
by the entry and the draft its call sends, until the entry is settled (reviewer's round-6 medium 1
on E4.3b), so that a store kept at 6, keyed by the entry alone, cannot keep a second. 8: the column
`unknown` of `sends`, a send that ended with its outcome unknown in the run that kept it
(reviewer's round-7 high 1 on E4.3b), which a store kept at 7 lacks."""

SCHEMA = (
    """CREATE TABLE prepared (
        number INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL,
        concerns TEXT,
        content TEXT NOT NULL,
        made TEXT NOT NULL
    ) STRICT""",
    # Each send of an entry bound to its call, a row of its own: the draft the call sends and what it
    # carried, kept from before the call is handed to the gate until it ends unmade or failed for
    # certain, or its entry is marked or gone; a send of unknown outcome keeps its row until the
    # start or a done send settles the entry (reviewer's round-6 medium 1 on E4.3b). `went` is not
    # 0 where Sent Items showed it went and its mark could not be saved (reviewer's round-4 medium 2
    # on E4.3b): 2 where its copy was found, 1 where it was not or is not known to be (reviewer's
    # round-12 medium 1). Neither the gate nor the records keep the entry an approval in use or used
    # was for, so the core's start finds by this the entry of a send that a stop cut off, or whose
    # mark was lost (reviewer's round-3 medium 2 on E4.3b). `unknown` is 1 where the send ended
    # with its outcome unknown in the run that kept it, so that the next start never takes it for a
    # send a restart cut off, though the gate left its approval in use; such a row outlives its
    # entry's mark until that start (reviewer's round-7 high 1 on E4.3b). A row whose `draft` is ''
    # is no send but the mark of an entry its send marked used (`kind` 'sent'), kept past the entry
    # while the gate holds a call of it, so that a held send of the entry is refused as a draft sent
    # already, not taken for one gone otherwise: `went` 1 where its copy was found, `content`
    # 'told' once a refusal of it has been told (reviewer's round-11 high 1 on E4.3b; kept in this
    # table, with no new schema, so that the version stays 8).
    """CREATE TABLE sends (
        number INTEGER NOT NULL,
        draft TEXT NOT NULL,
        kind TEXT NOT NULL,
        content TEXT NOT NULL,
        went INTEGER NOT NULL DEFAULT 0,
        unknown INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (number, draft)
    ) STRICT""",
)


@dataclass(frozen=True)
class Place:
    """A marked place in a body of text, for a fact, a figure or a commitment of his that nothing he
    gave supplies (suggestions spec R-8). Its offsets are into the text that holds it, `Draft.text`
    or `ReplyAnswer.text`, as the dashboard takes them (`docs/areas/dashboard/design/work-pages.md`,
    "Data", `places`); a place whose `start` equals its `end` marks where something is to be put in.
    While `filled` is None the text holding it cannot be sent or approved (R-24); a filled place's
    span holds what fills it."""

    start: int
    end: int
    label: str
    """What goes there, for him to read."""
    filled: str | None = None


def _check_places(text: str, places: tuple[Place, ...]) -> None:
    """Raises `ValueError` for a place whose label says nothing, one outside `text`, overlapping
    another or out of order, or a filled one whose span does not hold what fills it. The dashboard
    shows each place by its offsets, and places in one body do not overlap."""
    reached = 0
    for place in places:
        if not place.label.strip():
            raise ValueError(f"the place at {place.start} does not say what goes there")
        if not reached <= place.start <= place.end <= len(text):
            raise ValueError(
                f"the place {place.label!r} is outside the text, overlaps another or is out of"
                " order"
            )
        if place.filled is not None and text[place.start : place.end] != place.filled:
            raise ValueError(f"the place {place.label!r} does not hold what fills it")
        reached = place.end


def _unfilled(places: tuple[Place, ...]) -> tuple[Place, ...]:
    return tuple(place for place in places if place.filled is None)


@dataclass(frozen=True)
class Draft:
    """A message not yet sent."""

    to: tuple[str, ...]
    subject: str
    text: str
    cc: tuple[str, ...] = ()
    bcc: tuple[str, ...] = ()
    places: tuple[Place, ...] = ()
    """Each marked place, in the order of the text. While one is unfilled, the draft is not sent
    (suggestions spec R-24); a revision that fills a place may leave it out."""
    answered: str | None = None
    """The ID of the message a reply answers or a forward carries; None for a new message."""
    answered_as: Literal["reply", "reply_all", "forward"] | None = None
    """How that message is answered or carried; set exactly where `answered` is."""

    def __post_init__(self) -> None:
        _check_places(self.text, self.places)
        if (self.answered is None) != (self.answered_as is None):
            raise ValueError("a draft holds the message it answers and how, or neither")

    def unfilled(self) -> tuple[Place, ...]:
        return _unfilled(self.places)


@dataclass(frozen=True)
class InvitationAnswer:
    """An invitation's response, which code prepares (`check_scheduling_request`, step 9)."""

    response: str
    """As the calendar primitives take it: "accept", "tentativelyAccept" or "decline"."""
    comment: str = ""


@dataclass(frozen=True)
class ReplyAnswer:
    """A reply naming the chosen time, which a session drafts (step 9). Each marked place is held
    by its offsets into `text`, as a draft's are, so that code, not a reading of the text, finds
    it."""

    to: tuple[str, ...]
    subject: str
    text: str
    cc: tuple[str, ...] = ()
    places: tuple[Place, ...] = ()
    """Each marked place, in the order of the text."""

    def __post_init__(self) -> None:
        _check_places(self.text, self.places)

    def unfilled(self) -> tuple[Place, ...]:
        return _unfilled(self.places)


@dataclass(frozen=True)
class ShownClash:
    """An event the request clashes with, as he is shown it (assistant R-65)."""

    identity_type: str
    identity: str
    start: datetime
    end: datetime
    show_as: str
    request: int | None
    """The prepared entry number of another raised request he has not answered, where the clash is
    with that request; None where it is with an event on his calendar (R-65's two kinds)."""


@dataclass(frozen=True)
class RaisedRequest:
    """A scheduling request raised to him and waiting for his approval (`check_scheduling_request`,
    step 10). `concerns` on its entry is the item it was found in. Each pair of times is a start and
    an end, each with its offset."""

    kind: str
    """The chain's `RequestKind` value: an invitation, a proposed meeting or an event notice."""
    wording: str
    people: tuple[str, ...]
    named: tuple[tuple[datetime, datetime], ...]
    open_within: tuple[tuple[datetime, datetime], ...]
    length: timedelta | None
    zone: str
    """His mailbox's IANA zone, in which every time is shown."""
    clashes: tuple[ShownClash, ...]
    proposed: tuple[datetime, datetime] | None
    free: tuple[tuple[datetime, datetime], ...]
    """His own free times, as his calendar shows him, to show while he chooses (assistant R-2)."""
    free_for_all: tuple[tuple[datetime, datetime], ...]
    """The times at which he and every person in `people` whose schedule was read are free; empty
    where the request names no one else. Shown apart from `free`, labelled as including others'
    schedules."""
    answer: InvitationAnswer | ReplyAnswer | None
    """None for an event notice that expects no answer. Where no free time keeps to a hard
    preference, only an answer that keeps to it, such as declining (preferences spec R-80)."""
    unread: tuple[str, ...]
    """The people whose schedule could not be read, which `free_for_all` takes no account of."""
    event: tuple[str, str] | None = None
    """The request's own event, as `(identity type, identity)`, where Outlook placed one."""


type Content = Draft | RaisedRequest
"""The kinds of prepared work; each further kind joins here and in `_KINDS`."""

_KINDS: dict[type[Content], str] = {Draft: "draft", RaisedRequest: "scheduling request"}
"""Each kind's name, kept in its entry's `kind` column, by which its content is read back. Within a
content, a union's members are told apart by their JSON type and their fields' names."""

_ADAPTERS: dict[str, TypeAdapter[Content]] = {
    name: TypeAdapter(kind) for kind, name in _KINDS.items()
}


class State(StrEnum):
    """Whether he can approve an entry yet (suggestions spec R-24). Read from the content and never
    stored, so the two cannot disagree."""

    NEEDS_FILLING = "needs_filling"
    """The content holds a marked place he has not filled."""
    READY = "ready"


@dataclass(frozen=True)
class PreparedEntry:
    number: int
    content: Content
    concerns: str | None
    """The ID of the item it concerns, such as the message a draft answers."""
    made: datetime
    """When it was put, in UTC; a change leaves it as it was."""

    @property
    def state(self) -> State:
        match self.content:
            case Draft() as holder:
                pass
            case RaisedRequest(answer=ReplyAnswer() as holder):
                pass
            case RaisedRequest():
                return State.READY
        return State.NEEDS_FILLING if holder.unfilled() else State.READY


class NotPrepared(LookupError):
    """No entry has this number: it was used, withdrawn or never put."""

    def __init__(self, number: int) -> None:
        super().__init__(f"no prepared work has the number {number}")
        self.number = number


class NotKept(Exception):
    """A put or a change that the store could not save. Nothing was kept or altered, and nothing is
    tried again; the message says so in plain words, for him."""


class Changed(NotKept):
    """A change refused because the entry no longer holds what its caller read: another change came
    between. Nothing was altered."""

    def __init__(self, number: int) -> None:
        super().__init__(f"prepared work {number} changed meanwhile, so it was left as it is")
        self.number = number


class SentUnmarked(Exception):
    """A send or a revision refused because an earlier send of the entry was made but its mark
    could not be saved, so that it still shows as ready (reviewer's round-2 medium 4 on E4.3b). The
    mark is tried again first, each time (round-3 medium 3)."""

    def __init__(self, number: int) -> None:
        super().__init__(f"prepared work {number} was sent already but could not be marked as sent")
        self.number = number


class WentUnchecked(SentUnmarked):
    """A send or a revision refused because the store could not read the entry's sends kept as
    gone when a held send of it ended, so that whether an earlier send went is not known (lane-e's
    ruling on the reviewer's round-10 medium 2 on E4.3b), or could not save the mark they make
    while none of them carried what the entry holds now, so that it is not known whether what it
    holds went (reviewer's round-11 medium 2), or because the core's start could not read the kept
    sends and the read still fails (round-11 medium 3). They are read again first, each time. A
    `SentUnmarked`, so that a caller that knows no other refuses it as one."""

    def __init__(self, number: int) -> None:
        Exception.__init__(
            self, f"whether an earlier send of prepared work {number} went could not be checked"
        )
        self.number = number


class SendUnknown(Exception):
    """A send or a revision refused because an earlier send of the entry ended with its outcome
    unknown, so that it may have gone (reviewer's round-2 medium 5 on E4.3b). Each is refused under
    any request of his numbered no higher than the mark, the highest number given when it was set,
    each time, and goes on only under words he gave after it (round-3 medium 1, round-4 medium 1,
    round-5 medium 1)."""

    def __init__(self, number: int) -> None:
        super().__init__(f"an earlier send of prepared work {number} may have gone")
        self.number = number


class SendNotKept(NotKept):
    """A send refused because the store could not keep it bound to its call (`Prepared.held_by`),
    so that nothing would find its entry after a restart (reviewer's round-4 medium 2 on E4.3b).
    The call is not handed on, so nothing was sent."""

    def __init__(self, number: int) -> None:
        super().__init__(f"the send of prepared work {number} could not be kept, so it was not made")
        self.number = number


class SendHeld(NotKept):
    """A change, or a second send, refused because a send of the entry is held for his approval or
    under way. Nothing was altered."""

    def __init__(self, number: int) -> None:
        super().__init__(f"a send of prepared work {number} is waiting for his answer")
        self.number = number


class Marked(StrEnum):
    """What became of an entry whose send was made (`Prepared.mark_sent`)."""

    USED = "used"
    """Marked used."""
    GONE = "gone"
    """Already used or withdrawn, so not marked (Q-51)."""
    CHANGED = "changed"
    """It no longer holds what the send carried, so it is kept, not marked."""
    NOT_SAVED = "not saved"
    """The store could not save the mark, so it still shows as it was."""
    ANOTHER_SEND = "another send"
    """Another send of it is held, so it is kept for that one, not marked."""


class HeldRefusal(StrEnum):
    """Why a held send of an entry is refused when it is carried out, before any call
    (`Prepared.held_refusal`; reviewer's round-11 high 1 on E4.3b)."""

    SENT_AND_FOUND = "sent and found"
    """Its entry was marked used by a send of it whose copy was found."""
    SENT = "sent"
    """Its entry was marked used by a send of it whose copy was not found, or not known to be; or
    it is unsettled by a mark not saved of a send that carried what it holds now."""
    GONE = "gone"
    """Its entry is gone otherwise: withdrawn, used, or never put."""
    UNCHECKED = "unchecked"
    """Whether an earlier send of it went could not be checked: its entry is unsettled and cannot
    be settled yet, or the store cannot be read."""
    TOLD = "told"
    """As `SENT_AND_FOUND` or `SENT`, refused before and told then, so that it is refused again
    with nothing told."""


_MARK_ROW = ""
"""The `draft` of the row that keeps the mark of an entry its send marked used, past the entry
(`SCHEMA`); no draft's ID is empty."""

_MARK_KIND = "sent"
_TOLD_MARK = "told"

_WENT = 1
"""The `went` of a send kept as gone whose copy was not found, or not known to be (`SCHEMA`)."""
_WENT_FOUND = 2
"""The `went` of a send kept as gone whose copy was found (reviewer's round-12 medium 1 on E4.3b; no
new schema, so that the version stays 8)."""


_UNTOLD = -1
"""The "may have gone" mark the start keeps where its notice of the send could not be given: no
request passes it until a refusal of a send or a revision has told him, which moves it to the
highest number given then (reviewer's round-6 low 4 on E4.3b)."""


def _stricter(mark: int, other: int | None) -> int:
    """The mark that passes fewer requests of the two: an untold one, or the higher."""
    if other is None:
        return mark
    if _UNTOLD in (mark, other):
        return _UNTOLD
    return max(mark, other)


@dataclass
class _HeldSend:
    """An entry's one send: what it carries, and, once the gate holds it for his approval, the
    draft its call sends and the prompt it waits at."""

    content: Content
    sends: str | None = None
    prompt: int | None = None
    mark: int | None = None
    """The "may have gone" mark this send passed, kept while it is held and put back, unchanged,
    where it ends unmade or failed for certain (reviewer's round-5 medium 2 on E4.3b)."""
    kept: bool = False
    """Whether this send's row is kept in the store (`held_by`, `hold_again`)."""


@dataclass(frozen=True)
class KeptSend:
    """A send of an entry as the store keeps it across a restart, one of each send not yet settled:
    the draft its call sends, whether it went while its mark could not be saved, as Sent Items
    showed or the gate says, and whether its copy was then found (`Prepared.kept_sends`; lane-e's
    follow-up to the reviewer's round-12 medium 1 on E4.3b)."""

    number: int
    draft: str
    went: bool = False
    found: bool = False


def draft_sent_by(call: Call) -> str | None:
    """The ID of the draft a held send's call sends, its first item, by which the hold is matched to
    the call when it ends; None for a call that names no item."""
    return call.items[0].item if call.items else None


class FeedKind(StrEnum):
    PUT = "put"
    CHANGED = "changed"
    USED = "used"
    WITHDRAWN = "withdrawn"


@dataclass(frozen=True)
class FeedEvent:
    """One thing that happened to the entry `number`, as the change feed tells it."""

    kind: FeedKind
    number: int


type Listener = Callable[[FeedEvent], None]


class Prepared:
    """Each call on an entry's number raises `NotPrepared` where the entry is gone, and does nothing
    more."""

    def __init__(self, store: Store, *, clock: Callable[[], datetime] | None = None) -> None:
        self._store = store
        self._clock = clock or (lambda: datetime.now(UTC))
        """Gives the time an entry is put, with its zone."""
        self._order = RLock()
        """Held from before a change until every listener is told of it, so that the feed gives the
        changes in the order they were made."""
        self._listeners: dict[object, Listener] = {}
        self._sends: dict[int, _HeldSend] = {}
        """Each entry with a send held for his approval or under way. In memory alone, as the held
        send's request is: the core holds them again at its start from the gate's held calls
        (`hold_again`)."""
        self._sent_unmarked: dict[int, tuple[Content | None, bool]] = {}
        """Each entry sent whose mark could not be saved, with what the send carried (None for a
        send held by none) and whether Sent Items held its copy (`found`; reviewer's round-14 low 2
        on E4.3b): the mark is tried again at each later send or revision of it, which is
        refused while it still cannot be saved. In memory, until it is withdrawn or marked; the
        core's start finds it again from the gate (`sent_at_start`)."""
        self._may_have_gone: dict[int, int] = {}
        """Each entry whose last send ended with its outcome unknown, with the highest number the
        caller had given his requests when it was set (0 for one set at the start): a send or a
        revision is refused under a request numbered no higher, and goes on only under words he
        gave after the outcome became unknown (reviewer's round-4 and round-5 mediums 1 on E4.3b).
        The numbers are the caller's, rising within a run of the core. While a send that passed it
        is held, the mark is kept in that hold (`_HeldSend.mark`). In memory; the core's start
        finds it again from the gate (`may_have_gone_at_start`)."""
        self._ended_here: set[str] = set()
        """The drafts of the sends that ended unknown in this run whose record of it the store
        could not keep (`record_unknown`), so that this run never takes such a send for one a
        restart cut off (reviewer's round-8 medium 2 on E4.3b). In memory alone."""
        self._keep_elsewhere: Callable[[str], None] | None = None
        """Where such a record is kept for the next start instead (`keep_unknown_with`)."""
        self._unsettled: dict[int, Literal["not read", "not saved"]] = {}
        """Each entry whose sends kept as gone could not be settled when its held send ended,
        because the store could not read them or save its mark (`_settle_went`): each later send or
        revision of it settles it again first, and is refused while that fails, as for a mark not
        saved, or, where they could not be read, as for an earlier send not checked (reviewer's
        round-10 medium 2 on E4.3b). In memory; the core's start reads the rows kept as gone
        again."""
        self._prompts: dict[tuple[int, str], int] = {}
        """The prompt each held send waits at, or was approved at, by its entry and the draft its
        call sends, whether or not the entry is still kept, so that a refused held send's approval
        can be ended (`prompt_of`). In memory; the core's start gives them again from the gate's
        held calls (`hold_again`)."""
        self._held_entries: set[int] = set()
        """The entries of the calls the gate held at the start, and of each send held since, whose
        marks are kept past them (`clear_ended_unknown`)."""
        self._reading = RLock()
        """Held, apart from `_order`, while the start's read of the kept sends is tried again
        (`_read_again`), so that one try runs at a time and each send, revision or held send that
        would try it waits for it, while every other call goes on (reviewer's round-12 low 4 on
        E4.3b)."""
        self._in_read = False
        """Whether that read is being tried now, on the thread holding `_reading`, so that it never
        tries itself again."""
        self._unread: Callable[[], None] | None = None
        """Where the core's start could not read the kept sends, its read and settling of them
        (`unread_at_start`): until it works, every entry is unsettled as "not read", and it is
        tried again first before each send or revision of any entry (reviewer's round-11 medium 3
        on E4.3b). In memory; the next start reads them again."""
        self._gone_here: dict[int, dict[str, bool]] = {}
        """The drafts of each unsettled entry's sends the start found had gone whose record of it
        (`went`) the store could not keep, each with whether its copy was found, read by
        `_settle_went` beside the rows that keep it (lane-e's ruling on the reviewer's round-10
        medium 2 on E4.3b; round-12 medium 1). In memory alone."""

    @classmethod
    def open(
        cls,
        folder: Path,
        key: Hidden[bytes] | bytes,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> Self:
        store = open_store(folder, StoreName.PREPARED, key, SCHEMA, version=SCHEMA_VERSION)
        return cls(store, clock=clock)

    def close(self) -> None:
        self._store.close()

    def listen(self, listener: Listener) -> Callable[[], None]:
        """Tells `listener` of each later put, change, use and withdrawal, once it is saved, in the
        order they happened; returns the call that stops this. It is called on the thread that made
        the change while others wait to make theirs, so it must return at once and change nothing
        here. What it raises is logged, because the change has been made."""
        handle = object()
        with self._order:
            self._listeners[handle] = listener

        def stop() -> None:
            with self._order:
                self._listeners.pop(handle, None)

        return stop

    def put(self, content: Content, concerns: str | None = None) -> int:
        """Keeps `content`, and returns its entry's number, which is never given again. Raises
        `NotKept` where it cannot be saved."""
        with self._order:
            try:
                with self._store.transaction() as change:
                    rows = change(
                        "INSERT INTO prepared (kind, concerns, content, made) VALUES (?, ?, ?, ?)"
                        " RETURNING number",
                        (
                            _KINDS[type(content)],
                            concerns,
                            _to_text(content),
                            self._clock().astimezone(UTC).isoformat(),
                        ),
                    )
            except StoreError as error:
                raise NotKept(
                    "the prepared work could not be saved, so it is not kept"
                ) from error
            number = int(str(rows[0][0]))
            self._tell(FeedEvent(FeedKind.PUT, number))
        return number

    def get(self, number: int) -> PreparedEntry:
        rows = self._store.rows(f"{_SELECT} WHERE number = ?", (number,))
        if not rows:
            raise NotPrepared(number)
        return _entry(rows[0])

    @overload
    def change(self, number: int, content: Content) -> None: ...

    @overload
    def change(
        self,
        number: int,
        content: Content,
        *,
        was: Content,
        order: int | None,
        latest: Callable[[], int],
    ) -> None: ...

    def change(
        self,
        number: int,
        content: Content,
        *,
        was: Content | None = None,
        order: int | None = None,
        latest: Callable[[], int] | None = None,
    ) -> None:
        """Raises `NotKept` where it cannot be saved, and the entry stays as it was. Where `was` is
        given, the change is made only where the entry still holds `was`, no send of it is held and
        no earlier send of it was made but not marked or may have gone, checked in the same
        transaction as the change, so that nothing comes between: else it raises `Changed`,
        `SendHeld`, `SentUnmarked` or `SendUnknown`, and the entry stays as it is, or `NotPrepared`
        where it is gone. A mark not saved is tried again first, and where it is saved now the
        entry is gone (`NotPrepared`). `order` is the number of the request that directs the change,
        None where it has none: the "may have gone" mark refuses it unless it is numbered higher
        than the mark, words he gave after it, and a change kept under such a request moves the mark
        to what `latest` gives, the highest number given, read under the lock that moves the mark
        when the change is kept, so that only words he gives after it pass it, not those he gave
        while the revision ran (lane-e's ruling on E4.3b's round 4; reviewer's round-4 and round-5
        mediums 1, round-6 lows 1 and 2). `order` and `latest` are required with `was`, and raise
        `TypeError` without `latest`."""
        update = (
            "UPDATE prepared SET kind = ?, content = ? WHERE number = ? RETURNING number",
            (_KINDS[type(content)], _to_text(content), number),
        )
        if was is not None and latest is None:
            raise TypeError("a change with `was` takes `latest`")
        try:
            if was is None or latest is None:
                self._change_one(number, FeedKind.CHANGED, *update)
                return
            self._unsent_or_held(number)
            self._read_again(number)
            with self._order:
                self._check_revisable(number, order, latest)
                with self._store.transaction() as change:
                    held = self._held_in(change, number)
                    if held is None:
                        raise NotPrepared(number)
                    if held != was:
                        raise Changed(number)
                    change(*update)
                if number in self._may_have_gone and order is not None:
                    # Passed by later words of his: the revised draft may now be sent only under
                    # words he gives after it is kept, the highest number read under this lock.
                    self._may_have_gone[number] = max(order, latest())
                self._tell(FeedEvent(FeedKind.CHANGED, number))
        except StoreError as error:
            raise NotKept(
                f"the change to prepared work {number} could not be saved, so it stays as it was"
            ) from error

    def hold_send(
        self, number: int, order: int | None = None, latest: Callable[[], int] | None = None
    ) -> Content:
        """Takes the entry's one send, made under the request numbered `order`, held from now until it ends
        (`release_send`, `release_unmade`, `mark_sent`), and returns what it holds, which the send
        is to carry. Raises `SendHeld` where a send of it is held already, so that two at once
        cannot both pass, and `NotPrepared` where it is gone.

        Where an earlier send of it was made but not marked, the mark is tried again: where it is
        saved now, the entry is gone (`NotPrepared`), and where it still cannot be, `SentUnmarked`
        is raised, each time (reviewer's round-3 medium 3 on E4.3b). Where the last send of it
        ended with its outcome unknown, `SendUnknown` is raised for a send under a request numbered
        no higher than the mark, or with no number, each time, and a send under a later one, words
        he gave after the mark was set, goes on: the mark is kept in its hold, ended where the send
        is done or went, moved where its outcome is unknown too, and put back, unchanged, where it
        ends unmade or failed for certain (round-3 medium 1, round-4 medium 1, round-5 medium 2).
        A mark the start kept untold refuses every send, and the refusal, which tells him, moves it
        to what `latest` gives, so that words he gives after it pass (round-6 low 4). Where the
        entry's sends kept as gone could not be settled, it is settled again first: where it is
        marked now, the entry is gone (`NotPrepared`), and where it still cannot be, `SentUnmarked`
        is raised, each time (round-10 medium 2), or `WentUnchecked` where those sends could not be
        read or none of them carried what the entry holds now (round-11 medium 2)."""
        with self._order:
            if number in self._sends:
                raise SendHeld(number)
            self.get(number)
        self._read_again(number)
        with self._order:
            if number in self._sends:
                raise SendHeld(number)
            content = self.get(number).content
            if number in self._unsettled:
                self._settle_again(number)
            if number in self._sent_unmarked:
                content = self._unmarked_again(number)
            if not self._passes(number, order):
                self._told_by_refusal(number, latest)
                raise SendUnknown(number)
            mark = self._may_have_gone.pop(number, None)
            self._sends[number] = _HeldSend(content, mark=mark)
            return content

    def check_revisable(
        self, number: int, order: int | None = None, latest: Callable[[], int] | None = None
    ) -> None:
        """Raises as `change` with `was` would for the entry's send and marks, before the job of a
        revision directed under the request numbered `order` starts: `SendHeld`, `SentUnmarked`
        (after the mark is tried again), `SendUnknown` where `order` is not higher than the "may
        have gone" mark's, or `NotPrepared` where the mark is saved now or the entry is gone. Moves
        no mark, but for a mark the start kept untold, which its refusal moves to what `latest`
        gives (round-6 low 4): only the change kept moves the "may have gone" mark."""
        self.get(number)
        self._unsent_or_held(number)
        self._read_again(number)
        with self._order:
            self._check_revisable(number, order, latest)

    def _unsent_or_held(self, number: int) -> None:
        """Raises `SendHeld` where a send of the entry is held, before the start's read of the
        kept sends is tried again outside `_order` (`_read_again`)."""
        with self._order:
            if number in self._sends:
                raise SendHeld(number)

    def _check_revisable(
        self, number: int, order: int | None, latest: Callable[[], int] | None
    ) -> None:
        """Held under `_order`, after `_read_again`."""
        if number in self._sends:
            raise SendHeld(number)
        self.get(number)
        if number in self._unsettled:
            self._settle_again(number)
        if number in self._sent_unmarked:
            self._unmarked_again(number)
        if not self._passes(number, order):
            self._told_by_refusal(number, latest)
            raise SendUnknown(number)

    def _passes(self, number: int, order: int | None) -> bool:
        """Whether a send or a revision under the request numbered `order` passes the entry's "may
        have gone" mark: where there is none, or `order` is higher than the mark's, and the mark is
        not one kept untold. Held under `_order`."""
        mark = self._may_have_gone.get(number)
        return mark is None or (mark != _UNTOLD and order is not None and order > mark)

    def _told_by_refusal(self, number: int, latest: Callable[[], int] | None) -> None:
        """Moves a mark the start kept untold to what `latest` gives, read here, under `_order`,
        since the refusal about to be raised tells him it may have gone (reviewer's round-6 low 4
        on E4.3b). Nothing for any other mark, or without `latest`."""
        if latest is not None and self._may_have_gone.get(number) == _UNTOLD:
            self._may_have_gone[number] = latest()

    def _unmarked_again(self, number: int) -> Content:
        """Tries again the mark of the entry sent but not marked, as `mark_sent` makes it, and
        returns what the entry holds where it was changed since its send, so that it is kept and its
        sent mark ends. Raises `NotPrepared` where it is marked now or gone, and `SentUnmarked`
        where the store still cannot save the mark. The mark keeps whether the send's copy was
        found, as the first try had it (reviewer's round-14 low 2 on E4.3b). Held under
        `_order`."""
        sent, found = self._sent_unmarked[number]
        marked = self._mark(number, sent, found=found)
        if marked is Marked.NOT_SAVED:
            raise SentUnmarked(number)
        if marked is Marked.CHANGED:
            self._sent_unmarked.pop(number, None)
            return self.get(number).content
        raise NotPrepared(number)

    def held_by(self, number: int, sends: str | None) -> None:
        """The send that took the entry's hold is the call that sends the draft `sends`: bound
        before the call is handed to the gate, so that an answer to its prompt given before its
        number is known finds the hold (reviewer's round-2 medium 1 on E4.3b), and kept in the
        store as a row of its own beside the entry's earlier sends not yet settled, so that the
        core's start finds the entry of that call where a stop cuts it off or its mark is lost
        (round-3 medium 2, round-6 medium 1). Raises `SendNotKept` where the store cannot
        keep it, so that the call is not handed on (round-4 medium 2); the hold stays bound to the
        call, for `release_send` to end. Nothing where the hold is bound already, or none is
        held."""
        with self._order:
            hold = self._sends.get(number)
            if hold is None or hold.sends is not None:
                return
            hold.sends = sends
            if sends is None:
                return
            try:
                with self._store.transaction() as change:
                    change(
                        "INSERT OR REPLACE INTO sends (number, draft, kind, content)"
                        " VALUES (?, ?, ?, ?)",
                        (number, sends, _KINDS[type(hold.content)], _to_text(hold.content)),
                    )
                hold.kept = True
            except StoreError as error:
                _log.exception("the send of prepared work %s could not be kept", number)
                raise SendNotKept(number) from error

    def held_at(self, number: int, sends: str | None, prompt: int) -> None:
        """The entry's held send, the call that sends the draft `sends`, waits at `prompt`: where it
        is first held, or where the gate asks again for that same call. Nothing where the held
        send is another's, so that an older call never takes a newer hold."""
        with self._order:
            if sends is not None:
                self._prompts[(number, sends)] = prompt
            self._held_entries.add(number)
            hold = self._sends.get(number)
            if hold is not None and hold.sends == sends:
                hold.prompt = prompt

    def hold_again(self, number: int, sends: str | None, prompt: int | None) -> None:
        """At a start, before any send: holds the entry's send for the call the gate still holds,
        which sends the draft `sends` and waits at `prompt` (None for one he approved that is not
        yet carried out, whose prompt is closed), with what the entry holds now (reviewer's round-2
        high 1 on E4.3b). Nothing more where the entry is gone, or a send of it is held already:
        the prompt and the entry are kept either way, for `prompt_of` and `clear_ended_unknown`
        (reviewer's round-11 high 1)."""
        with self._order:
            # Kept for a call of an entry that is gone too, which is refused when carried out.
            self._held_entries.add(number)
            if sends is not None and prompt is not None:
                self._prompts[(number, sends)] = prompt
            if number in self._sends:
                return
            try:
                content = self.get(number).content
            except NotPrepared:
                return
            # Its kept row, bound before the stop, is the store's to drop where it ends unmade.
            self._sends[number] = _HeldSend(content, sends, prompt, kept=True)

    def held_draft(self, number: int) -> str | None:
        """The draft the entry's held send's call sends; None where none is held, or it is not
        bound yet."""
        with self._order:
            hold = self._sends.get(number)
            return None if hold is None else hold.sends

    def send_unknown(
        self,
        number: int,
        sends: str | None,
        latest: Callable[[], int],
        *,
        left_in_use: bool = False,
    ) -> None:
        """Ends the entry's held send, the call that sends the draft `sends`, whose outcome is
        unknown, and keeps a mark at what `latest` gives, the highest number the caller has given
        his requests so far, read under the lock that sets the mark, by which a later send or
        revision of it under a request numbered no higher is refused (`hold_send`), so that only
        words he gives after the outcome became unknown pass it (reviewer's round-5 medium 1,
        round-6 low 1 on E4.3b). Its kept row stays in the store, beside any earlier one. Where an
        earlier send of it is kept as gone (`sent_at_start`), the entry is marked. With
        `left_in_use`, where `writes` left its approval in use because the records could not end
        its work, its kept row records that it ended unknown in this run (`record_unknown`); never
        for a stop, whose approval is left in use so that the next start tells him it was cut off
        (reviewer's round-8 high 1 on E4.3b). Nothing more where another send of it is held."""
        with self._order:
            if left_in_use:
                self.record_unknown(number, sends)
            hold = self._sends.get(number)
            if hold is not None and hold.sends != sends:
                return
            self._sends.pop(number, None)
            self._may_have_gone[number] = latest()
            self._settle_went(number)

    def keep_unknown_with(self, keep: Callable[[str], None]) -> None:
        """`keep` keeps, for the next start, that the send of the draft it is given ended unknown in
        this run, where this store cannot (`record_unknown`); it raises where it cannot either. The
        core gives the gate's (`Gate.record_send_unknown`; reviewer's round-8 medium 2 on
        E4.3b)."""
        self._keep_elsewhere = keep

    def record_unknown(self, number: int, sends: str | None) -> None:
        """Keeps on the entry's kept send, the call that sends the draft `sends`, that it ended with
        its outcome unknown in this run, so that the next start never takes it for a send a restart
        cut off, whatever the gate says of its approval, which `writes` leaves in use where the
        records cannot end its work (reviewer's round-7 high 1 on E4.3b). Such a row is kept past
        its entry's mark, until the next start reads it (`ended_unknown`,
        `clear_ended_unknown`). Where the store cannot keep it, which is logged, the row is left as
        it was, and it is kept in memory for this run and, where one is given, by
        `keep_unknown_with`'s keeper for the next start; where that fails too, it is logged
        (round-8 medium 2)."""
        if sends is None:
            return
        with self._order:
            try:
                with self._store.transaction() as change:
                    change(
                        "UPDATE sends SET unknown = 1 WHERE number = ? AND draft = ?",
                        (number, sends),
                    )
            except StoreError:
                _log.exception(
                    "that the send of prepared work %s ended unknown could not be kept", number
                )
                self._ended_here.add(sends)
                self._keep_unknown_elsewhere(number, sends)

    def _keep_unknown_elsewhere(self, number: int, sends: str) -> None:
        if self._keep_elsewhere is None:
            _log.error(
                "nothing else keeps that the send of prepared work %s ended unknown for the next"
                " start",
                number,
            )
            return
        try:
            self._keep_elsewhere(sends)
        except Exception:
            _log.exception(
                "that the send of prepared work %s ended unknown could not be kept elsewhere"
                " either; the next start may tell it as cut off",
                number,
            )

    def ended_unknown(self, draft: str) -> bool:
        """Whether a kept send of the draft `draft`, its entry's or one kept past its entry's mark,
        ended with its outcome unknown in the run that kept it (`record_unknown`), for the core's
        start, before `clear_ended_unknown`: no restart cut it off. True also for one this run
        keeps in memory because the store could not keep it (round-8 medium 2). False where the
        store cannot read it, which is logged."""
        if draft in self._ended_here:
            return True
        try:
            return bool(
                self._store.rows(
                    "SELECT 1 FROM sends WHERE draft = ? AND unknown = 1 LIMIT 1", (draft,)
                )
            )
        except StoreError:
            _log.exception("the kept sends of prepared work could not be read")
            return False

    def clear_ended_unknown(self) -> None:
        """At a start, once the calls the stop cut off are told, before the kept sends are read and
        before any send: the rows kept past their entry's mark for a send that ended unknown in the
        last run are dropped, and each other kept send's record of it is ended, so that it goes
        when its entry is marked (`record_unknown`). The mark kept past an entry is dropped too,
        unless the gate holds a call of that entry (`hold_again`), which is refused by it when
        carried out (reviewer's round-11 high 1 on E4.3b). Never raises for a store that fails,
        which is logged."""
        with self._order:
            held = sorted(self._held_entries)
            try:
                with self._store.transaction() as change:
                    change(
                        "DELETE FROM sends WHERE number NOT IN (SELECT number FROM prepared)"
                        f" AND (draft != ? OR number NOT IN ({', '.join('?' * len(held))}))",
                        (_MARK_ROW, *held),
                    )
                    change("UPDATE sends SET unknown = 0 WHERE unknown = 1")
            except StoreError:
                _log.exception("the kept sends' records of an unknown end could not be cleared")

    def record_went(self, number: int, sends: str | None, *, found: bool = False) -> None:
        """Keeps on the entry's kept send, the call that sends the draft `sends`, that it went, as
        Sent Items showed or the gate says, where its mark could not be saved, so that the core's
        start marks it sent (reviewer's round-4 medium 2 on E4.3b), and whether its copy was
        `found`, kept with the mark it makes (round-12 medium 1). A store that cannot keep it is
        logged: the start then reads Sent Items again for it."""
        if sends is None:
            return
        with self._order:
            try:
                with self._store.transaction() as change:
                    change(
                        "UPDATE sends SET went = ? WHERE number = ? AND draft = ?",
                        (_WENT_FOUND if found else _WENT, number, sends),
                    )
            except StoreError:
                _log.exception("that the send of prepared work %s went could not be kept", number)

    def send_held(self, number: int) -> bool:
        with self._order:
            return number in self._sends

    def release_send(self, number: int, sends: str | None, *, settle: bool = True) -> bool:
        """Ends the entry's held send, unmade or failed for certain, where it is the call that sends
        the draft `sends`, or, with `sends` None, the send that took it and is not held yet; nothing
        for another's. A "may have gone" mark it passed is put back, unchanged, and only its own
        kept row is dropped (reviewer's round-5 medium 2, round-6 medium 1 on E4.3b). Says whether
        it ended that hold: False where it had ended already, or is another's, so that the core's
        start tells nothing of a hold that ended meanwhile (reviewer's round-13 medium 1). With
        `settle` False the entry is left for the caller to mark, as the core's start marks it from
        its sends that went, so that it is still kept while he is told of it."""
        with self._order:
            hold = self._sends.get(number)
            if hold is None or hold.sends != sends:
                return False
            del self._sends[number]
            self._unmade(number, hold, settle=settle)
            return True

    def release_unmade(
        self, prompt: int, number: int | None, sends: str | None
    ) -> builtins.list[tuple[int, str | None]]:
        """Ends the held send whose prompt was closed with its call not made (`Gate.on_unmade`):
        the one waiting at `prompt`, or the one of entry `number` whose call sends `sends`, since
        the gate may have asked again at another prompt. A call that cannot be read gives neither
        `number` nor `sends`. As `release_send`, a mark it passed is put back. Gives the entry and
        the draft of each hold it ended (reviewer's round-13 medium 1 on E4.3b)."""
        ended: builtins.list[tuple[int, str | None]] = []
        with self._order:
            for held, hold in builtins.list(self._sends.items()):
                same_call = sends is not None and held == number and hold.sends == sends
                if hold.prompt == prompt or same_call:
                    del self._sends[held]
                    self._unmade(held, hold)
                    ended.append((held, hold.sends))
        return ended

    def _unmade(self, number: int, hold: _HeldSend, *, settle: bool = True) -> None:
        """Ends what the held send `hold`, ended unmade, left: its own kept row dropped, the rows of
        the entry's earlier sends left, and the "may have gone" mark it passed, put back unchanged;
        where an earlier send of it is kept as gone, the entry is marked (reviewer's round-6
        medium 1 on E4.3b), unless `settle` is False. Held under `_order`."""
        if hold.mark is not None:
            self._may_have_gone[number] = _stricter(hold.mark, self._may_have_gone.get(number))
        if hold.kept and hold.sends is not None:
            self._drop_kept(number, hold.sends)
        if settle:
            self._settle_went(number)

    def _settle_went(self, number: int) -> bool | None:
        """Marks the entry, with no send of it held, where the store keeps one of its sends as gone,
        as `mark_sent` marks it. Each send kept as gone is tried in turn, in the order kept: one
        whose content the entry no longer holds has only its row dropped, and the entry is marked
        by the first whose content it still holds (reviewer's round-9 medium 1 on E4.3b). True
        where it is marked, or gone; False where nothing marks it, or a send of it is held. None
        where the store cannot read those sends, or cannot save a mark or a dropped row: the rows
        kept as gone are left as they are, not taken for a send's mark not saved, so that no later
        retry drops them, and the entry is kept unsettled, for each later send or revision to
        settle it again first (`_settle_again`; round-10 medium 2). Held under `_order`; never
        raises for a store that fails."""
        if number in self._sends:
            return False
        try:
            rows = self._went_rows(number)
        except StoreError:
            _log.exception("the kept sends of prepared work %s could not be read", number)
            self._unsettled[number] = "not read"
            return None
        for draft, kind, content, found in rows:
            sent = _ADAPTERS[str(kind)].validate_json(str(content))
            marked = self._mark(number, sent, str(draft), retried=False, found=bool(found))
            if marked is Marked.NOT_SAVED:
                self._unsettled[number] = "not saved"
                return None
            if marked is not Marked.CHANGED:
                return True
        self._unsettled.pop(number, None)
        self._gone_here.pop(number, None)
        return False

    def _went_rows(self, number: int) -> builtins.list[tuple[Value, Value, Value, bool]]:
        """The entry's sends kept as gone, in the order kept, each its draft, kind and content and
        whether its copy was found: the rows that keep it (`went`) and those `_gone_here` holds.
        Raises `StoreError` where the store cannot read them. Held under `_order`."""
        here = self._gone_here.get(number, {})
        rows = self._store.rows(
            "SELECT draft, kind, content, went FROM sends WHERE draft != ?"
            " AND ((number = ? AND went != 0)"
            f" OR (number = ? AND draft IN ({', '.join('?' * len(here)) or 'NULL'})))"
            " ORDER BY rowid",
            (_MARK_ROW, number, number, *sorted(here)),
        )
        return [
            (draft, kind, content, went == _WENT_FOUND or here.get(str(draft), False))
            for draft, kind, content, went in rows
        ]

    def _went_holding_now(self, number: int) -> bool | None:
        """Whether the copy was found of the first of the entry's sends kept as gone that carried
        what the entry holds now, so that what it holds was sent (reviewer's round-11 medium 2 on
        E4.3b; round-12 medium 1). None where none did, the entry is gone, or the store cannot read
        them, which is logged. Held under `_order`."""
        try:
            rows = self._went_rows(number)
            content = self.get(number).content
        except NotPrepared:
            return None
        except StoreError:
            _log.exception("the kept sends of prepared work %s could not be read", number)
            return None
        for _, kind, sent, found in rows:
            if _ADAPTERS[str(kind)].validate_json(str(sent)) == content:
                return found
        return None

    def unread_at_start(self, read: Callable[[], None]) -> None:
        """At a start, where the kept sends could not be read: every entry is left unsettled as
        "not read", since which have kept sends cannot be told, and `read`, the start's read and
        settling of them, which raises where the read still fails, is tried again first before each
        later send or revision of any entry (`hold_send`, `check_revisable`, `change` with `was`)
        and each held send carried out (`held_refusal`), refused as not checked while it fails
        (reviewer's round-11 medium 3 on E4.3b)."""
        with self._order:
            self._unread = read

    def _read_again(self, number: int) -> None:
        """Tries again the start's read and settling of the kept sends where it failed
        (`unread_at_start`), before a send, a revision or a held send of the entry `number`. Raises
        `WentUnchecked` where it fails again, which is logged; once it works, it is not tried
        again. Never under `_order`, so that its read of Sent Items, its withdrawals and its
        notices hold up no other call on prepared work (reviewer's round-12 low 4 on E4.3b): each
        of its writes is a call here that takes `_order` and reads the entry as it is then, in the
        transaction that writes, as at the start; and a send, revision or held send that would try
        it meanwhile waits for it (`_reading`). The caller takes `_order` after and reads the entry
        again, since it may be marked now."""
        with self._reading:
            with self._order:
                read = self._unread
                if read is None or self._in_read:
                    return  # The read, which sends nothing, never tries itself again.
                self._in_read = True
            try:
                read()
            except Exception:
                _log.exception("the kept sends of prepared work could not be read again")
                raise WentUnchecked(number) from None
            else:
                with self._order:
                    self._unread = None
            finally:
                with self._order:
                    self._in_read = False

    def _settle_again(self, number: int) -> None:
        """Settles again the entry whose sends kept as gone could not be settled when its held send
        ended (`_settle_went`), before a send or a revision of it. Raises `NotPrepared` where it is
        marked now; `SentUnmarked` where the store still cannot save the mark and one of those
        sends carried what the entry holds now, so that the send or the revision is refused with
        6e's words for a mark not saved (reviewer's round-10 medium 2 on E4.3b); and
        `WentUnchecked` where it still cannot read those sends (lane-e's ruling on it), or cannot
        save the mark and none of them carried what the entry holds now, so that no words say a
        version never sent was sent already (reviewer's round-11 medium 2). Held under
        `_order`."""
        settled = self._settle_went(number)
        if settled is None:
            if self._unsettled.get(number) == "not read" or self._went_holding_now(number) is None:
                raise WentUnchecked(number)
            raise SentUnmarked(number)
        if settled:
            raise NotPrepared(number)

    def mark_sent(self, number: int, sends: str | None, *, found: bool = False) -> Marked:
        """Marks used the entry its send has just sent, the call that sends the draft `sends` (None
        for a send made before its call was bound), where it still holds what that send carried,
        checked in the same transaction as the mark, and ends that held send. Where another send of
        it is held, it is left for that one. Where none is held, it is marked as `mark_used` marks.
        Never raises for a store that fails, an entry that is gone or one changed meanwhile, because
        the send has been made: it says which, and a store's failure is logged; a later send of an
        entry whose mark could not be saved is refused (`SentUnmarked`). With `found`, Sent Items
        holds the send's copy, which the mark row keeps (reviewer's round-13 low 4 on E4.3b)."""
        with self._order:
            hold = self._sends.get(number)
            if hold is not None and hold.sends != sends:
                return Marked.ANOTHER_SEND
            sent = None if hold is None else self._sends.pop(number).content
            return self._mark(number, sent, sends, found=found)

    def _mark(
        self,
        number: int,
        sent: Content | None,
        went: str | None = None,
        *,
        retried: bool = True,
        found: bool = False,
    ) -> Marked:
        """`mark_sent`'s mark of an entry whose send carried `sent`, the send of the draft `went`
        (None where it is not known), with no hold left: where it cannot be saved, the entry keeps
        a sent mark, so that it is not sent again and the mark is tried again. Where the entry no
        longer holds what that send carried, only that send's kept row is dropped, so that a later
        send of it whose outcome is unknown keeps its row and its "may have gone" mark (reviewer's
        round-7 medium 3 on E4.3b); the mark ends only where no kept row is left. A row recorded
        as ended unknown in this run is kept past the mark, until the next start
        (`record_unknown`). With `retried` False, a mark not saved is left to the caller, and kept
        for no retry (`_settle_went`). An entry marked used keeps its mark past it, in the same
        transaction, with whether the send's copy was `found` (`SCHEMA`; reviewer's round-11 high
        1 on E4.3b). Held under `_order`."""
        try:
            with self._store.transaction() as change:
                held = self._held_in(change, number)
                if held is not None and sent is not None and held != sent:
                    if went is None:
                        change("DELETE FROM sends WHERE number = ? AND unknown = 0", (number,))
                    else:
                        change(
                            "DELETE FROM sends WHERE number = ? AND draft = ? AND unknown = 0",
                            (number, went),
                        )
                    left = change("SELECT 1 FROM sends WHERE number = ? LIMIT 1", (number,))
                    marked = Marked.CHANGED
                else:
                    change("DELETE FROM prepared WHERE number = ?", (number,))
                    change(
                        "DELETE FROM sends WHERE number = ? AND unknown = 0 AND draft != ?",
                        (number, _MARK_ROW),
                    )
                    left = []
                    marked = Marked.GONE if held is None else Marked.USED
                    if marked is Marked.USED:
                        change(
                            "INSERT OR REPLACE INTO sends (number, draft, kind, content, went)"
                            " VALUES (?, ?, ?, '', ?)",
                            (number, _MARK_ROW, _MARK_KIND, int(found)),
                        )
        except StoreError:
            _log.exception("prepared work %s was sent but could not be marked used", number)
            if retried:
                self._sent_unmarked[number] = (sent, found)  # So that it is not sent again.
            return Marked.NOT_SAVED
        if marked is Marked.CHANGED:
            self._sent_unmarked.pop(number, None)
            if not left:
                self._may_have_gone.pop(number, None)
            return marked
        self._forget(number)
        if marked is Marked.USED:
            self._tell(FeedEvent(FeedKind.USED, number))
        return marked

    def kept_sends(self) -> builtins.list[KeptSend]:
        """Each send the store keeps of an entry it still holds, an entry's in the order they were
        kept, for the core's start (`held_by`); not a row kept past its entry's mark
        (`record_unknown`)."""
        return [
            KeptSend(int(str(number)), str(draft), went=bool(went), found=went == 2)
            for number, draft, went in self._store.rows(
                "SELECT number, draft, went FROM sends"
                " WHERE number IN (SELECT number FROM prepared) ORDER BY number, rowid"
            )
        ]

    def held_prompt(self, number: int, sends: str | None = None) -> int | None:
        """The prompt the entry's held send waits at; None where none is held, or it waits at
        none, as one he approved that is not yet carried out. With `sends`, None too where the held
        send is not the call that sends that draft."""
        with self._order:
            hold = self._sends.get(number)
            if hold is None or (sends is not None and hold.sends != sends):
                return None
            return hold.prompt

    def holds_what_went(self, number: int, sends: str) -> bool:
        """Whether the entry still holds what its kept send of the draft `sends` carried, for the
        core's start (reviewer's round-7 medium 1 on E4.3b). False where either is gone, or the
        store cannot read them, which is logged."""
        with self._order:
            try:
                rows = self._store.rows(
                    "SELECT kind, content FROM sends WHERE number = ? AND draft = ?",
                    (number, sends),
                )
                content = self.get(number).content
            except NotPrepared:
                return False
            except StoreError:
                _log.exception("the kept send of prepared work %s could not be read", number)
                return False
            if not rows:
                return False
            return _ADAPTERS[str(rows[0][0])].validate_json(str(rows[0][1])) == content

    def sent_at_start(self, number: int, sends: str, *, found: bool = False) -> Marked:
        """At a start, before any send: marks the entry whose kept send of the draft `sends` the
        gate says was carried out, or went, where it still holds what that send carried, as
        `mark_sent` marks it, so that a mark lost before a stop is made now (reviewer's round-3
        mediums 2 and 3 on E4.3b). Where a send of it is held, that send's row is kept as gone, and
        the entry is marked once the held send ends unmade or unknown (round-6 medium 1). `found`
        is whether the start found that send's copy, kept with the mark (round-11 high 1). Where
        the store cannot read what that send carried, `NOT_SAVED`, as for a mark not saved, so that
        the start leaves the entry unsettled (`unsettled_at_start`), not marked as if that send
        carried what it holds now (reviewer's round-12 medium 2). Never raises for a store that
        fails."""
        with self._order:
            if number in self._sends:
                self.record_went(number, sends, found=found)
                return Marked.ANOTHER_SEND
            try:
                rows = self._store.rows(
                    "SELECT kind, content FROM sends WHERE number = ? AND draft = ?",
                    (number, sends),
                )
            except StoreError:
                _log.exception("the kept send of prepared work %s could not be read", number)
                return Marked.NOT_SAVED
            sent = (
                _ADAPTERS[str(rows[0][0])].validate_json(str(rows[0][1])) if rows else None
            )
            return self._mark(number, sent, sends, found=found)

    def prompt_of(self, number: int, sends: str) -> int | None:
        """The prompt the entry's send of the draft `sends` waits at, or was approved at, as the
        gate gave it at the start or since (`hold_again`, `held_at`); None where none is known,
        as for an approval kept with no prompt (reviewer's round-11 high 1 on E4.3b)."""
        with self._order:
            return self._prompts.get((number, sends))

    def held_refusal(self, number: int) -> HeldRefusal | None:
        """Why a held send of the entry, carried out now, whether he approved it in this run or
        the start handed it back, is refused before any read, message or call; None where it goes
        on (reviewer's round-11 high 1 on E4.3b). Read from what the store keeps, not from memory,
        so that it holds over a restart. First, where the start could not read the kept sends,
        that is tried again (`unread_at_start`): `UNCHECKED` where it still fails. A send of it held
        in this run goes on. An entry unsettled is settled again first (`_settle_went`): where that
        still fails, `SENT_AND_FOUND` or `SENT` where its mark was not saved and a send kept as gone
        carried what it holds now, by whether that send's copy was found (round-12 medium 1), else
        `UNCHECKED`. Then an entry still kept goes on; one gone whose mark is
        kept past it gives `SENT_AND_FOUND` or `SENT`, by whether its copy was found, the first
        time, recorded as told, and `TOLD` each later time; any other gone gives `GONE`; and a
        store that cannot be read gives `UNCHECKED`, which is logged."""
        try:
            self._read_again(number)
        except WentUnchecked:
            return HeldRefusal.UNCHECKED
        with self._order:
            if number in self._sends:
                return None
            if number in self._unsettled and self._settle_went(number) is None:
                found = (
                    self._went_holding_now(number)
                    if self._unsettled.get(number) == "not saved"
                    else None
                )
                if found is None:
                    return HeldRefusal.UNCHECKED
                return HeldRefusal.SENT_AND_FOUND if found else HeldRefusal.SENT
            try:
                if self._store.rows("SELECT 1 FROM prepared WHERE number = ?", (number,)):
                    return None
                marks = self._store.rows(
                    "SELECT went, content FROM sends WHERE number = ? AND draft = ?",
                    (number, _MARK_ROW),
                )
            except StoreError:
                _log.exception("whether prepared work %s is kept could not be read", number)
                return HeldRefusal.UNCHECKED
            if not marks:
                return HeldRefusal.GONE
            found, told = marks[0]
            if str(told) == _TOLD_MARK:
                return HeldRefusal.TOLD
            try:
                with self._store.transaction() as change:
                    change(
                        "UPDATE sends SET content = ? WHERE number = ? AND draft = ?",
                        (_TOLD_MARK, number, _MARK_ROW),
                    )
            except StoreError:
                _log.exception(
                    "that the refusal of a send of prepared work %s was told could not be kept",
                    number,
                )
            return HeldRefusal.SENT_AND_FOUND if found else HeldRefusal.SENT

    def unsettled_at_start(
        self, number: int, gone: builtins.list[str], *, found: Collection[str] = ()
    ) -> None:
        """At a start, before any send: where the mark `sent_at_start` made of the entry could not
        be saved, each of its sends the start found had gone, the drafts `gone`, is recorded as gone
        (`record_went`, or in memory where the store cannot), with whether its copy was found, its
        draft among `found` (reviewer's round-12 medium 1 on E4.3b), and the entry is left
        unsettled, so that each later send or revision settles it again first (`_settle_went`),
        refused while that fails, and no retry of the mark drops a later send's row (lane-e's
        ruling on the reviewer's round-10 medium 2 on E4.3b)."""
        with self._order:
            self._sent_unmarked.pop(number, None)
            for draft in gone:
                copy = draft in found
                try:
                    with self._store.transaction() as change:
                        change(
                            "UPDATE sends SET went = ? WHERE number = ? AND draft = ?",
                            (_WENT_FOUND if copy else _WENT, number, draft),
                        )
                except StoreError:
                    _log.exception(
                        "that the send of prepared work %s went could not be kept", number
                    )
                    self._gone_here.setdefault(number, {})[draft] = copy
            self._unsettled[number] = "not saved"

    def may_have_gone_at_start(self, number: int, *, told: bool = True) -> None:
        """At a start, before any send: keeps for the entry whose kept send's outcome the gate says
        is unknown, as one cut off by a stop, the mark `send_unknown` keeps, numbered 0, the highest
        number given before any tool is served, so that each request of his in the new run passes
        it, he having been told of the send at the start (reviewer's round-3 medium 2 on E4.3b;
        lane-e's choice 1 on round 4). With `told` False, his notice could not be given, so the
        mark is kept untold, which no request passes until a refusal tells him (round-6 low 4).
        Where a send of it is held, the mark is kept in that hold, put back where it ends unmade
        (round-6 medium 1)."""
        mark = 0 if told else _UNTOLD
        with self._order:
            hold = self._sends.get(number)
            if hold is not None:
                hold.mark = _stricter(mark, hold.mark)
            else:
                self._may_have_gone[number] = _stricter(mark, self._may_have_gone.get(number))

    def drop_kept_send(self, number: int, sends: str) -> None:
        """At a start: forgets the entry's kept send of the draft `sends`, whose call the gate says
        ended unmade or holds no more, leaving its other sends."""
        with self._order:
            self._drop_kept(number, sends)

    def _drop_kept(self, number: int, sends: str) -> None:
        try:
            with self._store.transaction() as change:
                change("DELETE FROM sends WHERE number = ? AND draft = ?", (number, sends))
        except StoreError:
            _log.exception("the kept send of prepared work %s could not be forgotten", number)

    def _forget(self, number: int) -> None:
        """Ends what is held in memory of an entry that is gone."""
        self._sends.pop(number, None)
        self._sent_unmarked.pop(number, None)
        self._may_have_gone.pop(number, None)
        self._unsettled.pop(number, None)
        self._gone_here.pop(number, None)

    @staticmethod
    def _held_in(change: Change, number: int) -> Content | None:
        """The entry's content as the transaction `change` reads it; None where it is gone."""
        rows = change(f"{_SELECT} WHERE number = ?", (number,))
        return _entry(rows[0]).content if rows else None

    def list(
        self,
        kind: type[Content] | None = None,
        concerns: str | None = None,
        state: State | None = None,
    ) -> builtins.list[PreparedEntry]:
        """The entries, oldest first, of one kind, about one item or in one state where given."""
        kind_name = None if kind is None else _KINDS[kind]
        rows = self._store.rows(
            f"{_SELECT} WHERE (?1 IS NULL OR kind = ?1) AND (?2 IS NULL OR concerns = ?2)"
            " ORDER BY number",
            (kind_name, concerns),
        )
        entries = [_entry(row) for row in rows]
        return [each for each in entries if state is None or each.state is state]

    def mark_used(self, number: int) -> None:
        """Removes an entry he has used; the records keep its history."""
        self._remove(number, FeedKind.USED)

    def withdraw(self, number: int) -> None:
        """Removes an entry that is no longer wanted."""
        self._remove(number, FeedKind.WITHDRAWN)

    def _remove(self, number: int, kind: FeedKind) -> None:
        with self._order:
            self._sends.pop(number, None)
            with self._store.transaction() as change:
                if not change(
                    "DELETE FROM prepared WHERE number = ? RETURNING number", (number,)
                ):
                    raise NotPrepared(number)
                # A row recorded as ended unknown in this run is kept until the next start.
                change("DELETE FROM sends WHERE number = ? AND unknown = 0", (number,))
            # Only once it is gone: a removal that fails leaves the marks.
            self._forget(number)
            self._tell(FeedEvent(kind, number))

    def _change_one(
        self, number: int, kind: FeedKind, statement: str, values: tuple[Value, ...]
    ) -> None:
        with self._order:
            with self._store.transaction() as change:
                if not change(statement, values):
                    raise NotPrepared(number)
            self._tell(FeedEvent(kind, number))

    def _tell(self, event: FeedEvent) -> None:
        for listener in builtins.list(self._listeners.values()):
            try:
                listener(event)
            except Exception:
                _log.exception("a listener of prepared work's changes failed")


_SELECT = "SELECT number, kind, concerns, content, made FROM prepared"


def _to_text(content: Content) -> str:
    return _ADAPTERS[_KINDS[type(content)]].dump_json(content).decode()


def _entry(row: Row) -> PreparedEntry:
    number, kind, concerns, content, made = row
    return PreparedEntry(
        number=int(str(number)),
        content=_ADAPTERS[str(kind)].validate_json(str(content)),
        concerns=None if concerns is None else str(concerns),
        made=datetime.fromisoformat(str(made)),
    )
