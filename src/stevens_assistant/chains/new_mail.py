"""`new_mail`, which takes in each new message that arrives in his mailbox and starts the work new mail
sets (Stevens project, `docs/design/chains/new-mail.md`; unasked-work R-198, R-199, R-218; arrivals
R-91, R-114, R-119 to R-121; E6.5 outcome 9). It is given `find_changes`' `NewMail`.

Built here: steps 1 to 6 with extensions 5a and 6a, and step 12. Step 7 (E5.3's) and steps 8 to 11
(E5.4's, deferred to 0.2) are stand-ins that do nothing, so a message goes from step 6 through them
to step 12. Extension 6a's `mark_flood_item` marks the item in `records` (`items.flood`, lane-d's
ruling of 2026-12-22, point 3), and the mark reaches step 12 on `Arrived.flood`.

The steps' parts are taken as arguments, gathered in `NewMailSteps`, which the core binds once at its
start: the HTML read (`mail.primitives.get_html`), `read_arrival` (`chains.read_arrival`, built by
lane-c on `lane-d/e6.5`, d3a02e70), his own domains, and the flood number, a callable read at each
message, which the core binds to the named value `sender-messages-per-hour`.

lane-f's choices (E6.5):
- The sender check runs inside step 3, before the write, as the chain file's step 3 says, because
  the record needs its result; step 4 and the steps after it use the same `SenderCheck` and nothing
  checks again.
- Step 4 lets `arrivals.HiddenTextUnchecked` from `read_arrival` end the chain, after step 3 has
  recorded the arrival: a check that cannot complete stops its action, and in unasked work the item
  is taken up again when the work next runs (assistant spec R-200; arrivals design, When a step
  fails). Nothing after it runs, the named-sender alert included, so the item reaches no model.
- The chain leaves the message for its next run itself (`leave`, a `CHECK` row whose `left_by` is
  `new_mail`) in step 1, before its first read, because `find_changes` has marked the message
  announced when the chain starts: any failure in steps 2 to 11, a crash included, leaves it for
  `take_up_left_items`, which a `find_changes` pass that starts new_mail starts with `"new_mail"`
  (the reviewer's H1, 2026-12-22). Step 12 takes the row up (`take_up`) before it starts the work, because the records
  keep one open row for an item, so a chain there that leaves the message is given this row, which
  must stay left; each of those chains leaves its own item on failure (R-200), and the core's stop
  leaves the message again. Not covered: a crash during step 12. A step's error, but
  the core's stop, is raised as take-up's `CheckCouldNotComplete`, from the error, so that a run
  take-up started again is left for him on its second failure (take-up extension 4a); the stop is
  raised as it is. A run started again leaves a row of its own as well, which take-up reads as that
  run's failed check.
- `chains` ranks below `mail.operations` and `calendar.operations` (CH-153), so this module may
  not import the inputs of the chains step 12 starts (`NewMessage`, `RequestItem`). The chain ends
  with an `Arrived`, all the steps found of the message, and the core gives `work`, one builder per
  chain name in `WORK`, which makes that chain's input from the `Arrived`, or None where the chain
  has nothing to do for it, such as `tag_people` for a happening already recorded (as the take-in's
  follow-ons start nothing then).
- Step 12 runs `WORK` in its order through the core's `run_chain`, in this chain's thread, as
  lane-a ruled on Q-122 (`new-mail.md` step 12). A chain or builder that raises is logged by its
  name and the error's kind and the next runs, since each chain leaves its own item waiting on
  failure (assistant R-200); `CoreStopping` (any exception `run_chain` raises for the stop, given as
  `stopping`) ends the run and is raised on. A flood's item goes to every chain: each triage chain
  leaves a flood's item as it is itself (`NewMessage.flood`, `RequestItem.flood`), and
  `tag_people` and the withdrawal are code's work, which R-199 keeps.
- The arrival's `Happening` is built as the take-in builds one for a message it reads whole
  (`take_in_account.mail.from_change`): the same kind, identity, fields and people, time received,
  happened `arrived`. Its location is None, because `get_html` gives no folder. The take-in's
  helpers are private, so they are written again here; `tests/chains/test_new_mail.py` compares the
  two.
- Step 5 reads `alert-senders` itself to take its branch, compared as `alert_him` compares them
  (ASCII letters lower-cased, outer spaces dropped). `alert_him` checks the same again as its own
  on-check (step 2 of that chain); that is not a second sender check, which is `check.verified`.
  The alert's text names the sender alone, nothing the message says.
- Step 6 first reads the records' flood mark (`is_flood_item`, `Records.is_flood_item`). A message
  already marked is a flood's without being counted again: `take_up_left_items` starts this chain
  again on an item it left (R-199), whose count may have gone and which was counted once already.
  The read is `is_flood_item` and not a field of an entry, because no entry of the item is read here
  or in `take_up_left_items`, which holds only the left row's kind and identity.
- Step 6 counts each item once (R-198): `flood_counts` gives the counts bound to the item, which
  `RecordsFloodCounts.for_item` keeps with the item's identity, so that an item not a flood's,
  started on again by `take_up_left_items`, does not add one to its sender's count each time.
  `arrivals.FloodCounts.add` takes no item and `arrivals.is_flood` is unchanged, so the item is
  bound in the counts it is given, not passed through them.
- Extension 6a's `mark_flood_item` writes step 3's happening again with `flood` set, through the
  same `record_happening`: the write finds the happening already recorded and only marks the item,
  so no second writer of `items` is needed.
- Step 6 counts by the From address the read gives; a message with no sender is not counted and is
  never a flood's item. The flood alert is E6.6's `stop_alerts.flood_alert`, `alert_him`'s alert
  "sender-flood", turned on by the named value `alert-on-sender-flood`. It is not
  `items_left_alert`, which is turned on by a setting's alert field (R-216) and keys its limit by
  the items, so it would alert for every item. Once a day: `alert_him` sends one alert for each
  `(kind, once_key)` ever, so the once key holds the address, the verified state and the UTC date
  of the item's received time: forged mail flooding first leaves the day's alert for the sender's
  own. Its count is the items from the address, of the same verified state, in the sixty minutes up
  to the item, past the number, and its text says so.
- Step 2's read by an ID Graph answers with 404 means the message was moved or deleted since the
  delta pass found it (lane-a's note 2251): the marketing move of a run cut off before its row was
  taken up, or his own move or delete. Nothing is left under that ID to read, record or triage, so
  the run takes up its step 1 row, logs the message's ID, and ends with `MessageGone`, which the
  core counts as a finished run, never shown to him. Only a 404 at step 2 does: `NotFoundOrInvalid`
  is any refusal under 500, so a 400, an ID refused before the call (no status), and any error
  after step 2 keep the handling above, and a defect in the read still reaches him (lane-f's choice
  of 2026-12-22, narrowing lane-a's proposal). Cost: a message he deleted before step 3 has no
  arrival record, which the chain cannot make without reading it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import cast

from stevens_assistant.arrivals import (
    FloodCounts,
    SenderCheck,
    check_sender,
    from_fields,
    is_flood,
    visible_name,
)
from stevens_assistant.arrivals.floods import WINDOW
from stevens_assistant.calls import Asker
from stevens_assistant.chains import Branch, Case, Chain, Kind, Step
from stevens_assistant.chains.alert_him import (
    Alert,
    Dropped,
    Sent,
    Settings,
)
from stevens_assistant.chains.find_changes import NewMail
from stevens_assistant.chains.important import named_sender_alert
from stevens_assistant.chains.stop_alerts import flood_alert
from stevens_assistant.chains.take_in_account.types import ItemKind, Source
from stevens_assistant.records import IMMUTABLE_ID
from stevens_assistant.chains.take_up_left_items import CheckCouldNotComplete
from stevens_assistant.m365.errors import NotFoundOrInvalid
from stevens_assistant.mail.primitives import Submit, name_of
from stevens_assistant.mail.primitives.message import HtmlMessage, ReadMessage
from stevens_assistant.records.happenings import (
    AddressKind,
    Happened,
    Happening,
    Part,
    PersonOnItem,
)

__all__ = [
    "FIRST_FLOOD_LIMIT",
    "FLOOD_ALERT",
    "WORK",
    "Arrived",
    "GetHtml",
    "MessageGone",
    "NewMailSteps",
    "new_mail",
]

NOT_FOUND = 404
"""The status of Graph's answer for an ID that names no message (any more)."""


class MessageGone(Exception):
    """Ends a run whose message Graph answered 404 at step 2, once its row is taken up. The core
    counts the run as finished."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


FIRST_FLOOD_LIMIT = 20
"""The flood number's first default (R-198), the named value `sender-messages-per-hour`."""

FLOOD_ALERT = "alert-on-sender-flood"
"""The named value that turns the flood alert on (R-198; first default on)."""

WORK = (
    "move_marketing_out_of_inbox",
    "sort_by_need",
    "check_scheduling_request",
    "tag_people",
    "withdraw_answered_follow_up",
)
"""The chains step 12 starts, in the order it starts them: `sort_by_need` reads the marketing kind
`move_marketing_out_of_inbox` keeps, so it comes after it (lane-a's ruling on Q-122).
`offer_contact_from_mail` joins them in 0.2."""

_LOG = logging.getLogger(__name__)


type GetHtml = Callable[[Submit, str, Asker], HtmlMessage]
"""`mail.primitives.get_html(submit, message, asked_by)`."""


@dataclass(frozen=True)
class Arrived:
    """All the chain found of one new message, which step 12's builders make each chain's input
    from."""

    message: ReadMessage
    """As step 2 read it, its body HTML. Its subject and body are the sender's own words, which
    reach no model: a builder gives a model `text` (lane-d's ruling on `read_arrival`)."""
    check: SenderCheck
    """Step 3's sender check, the one result for whether the sender is verified."""
    happening: Happening
    """The arrival step 3 recorded."""
    number: int | None
    """What `record_happening` gave: the happening's ID, or None where it was already recorded."""
    text: str
    """What a model reads of the message, its subject and visible body, already marked as others'
    text (step 4, R-114)."""
    flood: bool
    """A flood's item, which no model reads (extension 6a, R-198, R-199)."""


@dataclass(frozen=True)
class NewMailSteps:
    """What the chain is built from, bound once at the core's start."""

    submit: Submit
    asked_by: Asker
    """The run the chain's calls are made for."""
    get_html: GetHtml
    """Step 2's read."""
    read_arrival: Callable[[HtmlMessage], str]
    """`chains.read_arrival` (step 4): the text a model reads of the message, its subject and
    visible body marked with `mark_from_others`, hidden text left out (R-114). It raises
    `HiddenTextUnchecked` for a body that is not HTML or cannot be checked."""
    record_happening: Callable[[Happening], int | None]
    """`Records.record_happening`."""
    own_domains: tuple[str, ...]
    """His own domains, for `check_sender` (R-120). No setting holds them yet."""
    settings: Settings
    """Where step 5 reads `alert-senders`."""
    alert: Callable[[Alert], Sent | Dropped]
    """`alert_him`, bound to the settings, the records and the notification."""
    flood_counts: Callable[[Happening], FloodCounts]
    """The counts for one item's check, which count the item once however often this chain is
    started on it (R-198): `records.RecordsFloodCounts.for_item` in the running product."""
    is_flood_item: Callable[[Happening], bool]
    """`Records.is_flood_item`: whether the records already mark the item a flood's."""
    flood_limit: Callable[[], int]
    """The flood number, first default `FIRST_FLOOD_LIMIT`, read at each message, since the chain is
    built once and he may change it during a flood (lane-a's note 2100)."""
    run_chain: Callable[[str, object], None]
    """The core's `run_chain`, which runs a chain by name in the caller's thread."""
    work: Mapping[str, Callable[[Arrived], object | None]]
    """For each name in `WORK`, what makes that chain's input, or None for nothing to do."""
    stopping: type[BaseException]
    """The core's `CoreStopping`, which ends step 12's run and is raised on."""
    now: Callable[[], datetime]
    """When the product found the message, for its happening."""
    leave: Callable[[str], int]
    """Leaves the message, by its Graph ID, for new_mail's next run: `Records.leave_item` with kind
    `message`, reason `CHECK` and `left_by` `new_mail`. Returns the row's number."""
    take_up: Callable[[int], None]
    """Takes that row up once the chain has run: `Records.take_up_left_item`."""


@dataclass(frozen=True)
class _Passing:
    """One message on its way through the chain, with what the steps have found of it."""

    notice: NewMail
    left: int | None = None
    """The row step 1 left the message under, taken up once step 12 has run."""
    read: HtmlMessage | None = None
    check: SenderCheck | None = None
    happening: Happening | None = None
    number: int | None = None
    text: str = ""
    named: bool = False
    flood: bool = False
    marked_before: bool = False
    """The item was a flood's already, by its mark in the records, before this run."""
    limit: int = 0
    """The flood number step 6 counted by, read once for the message, so that the alert gives the
    number the count used though he changes it between the two."""

    @property
    def message(self) -> ReadMessage:
        if self.read is None:
            raise RuntimeError("the message is not read yet")
        return self.read.message

    @property
    def verified(self) -> bool:
        if self.check is None:
            raise RuntimeError("the sender is not checked yet")
        return self.check.verified

    @property
    def marked(self) -> bool:
        if self.check is None:
            raise RuntimeError("the sender is not checked yet")
        return self.check.marked


def new_mail(steps: NewMailSteps) -> Chain[NewMail, Arrived]:
    """The chain, returning what it found of the message, which step 12 handed to the work."""

    def receive(notice: NewMail) -> _Passing:
        """Step 1: `find_changes` found the message and started the chain with its ID. The
        message is left for the next run before anything is read of it."""
        return _Passing(notice, left=steps.leave(notice.message))

    def checked(does: Callable[[_Passing], object]) -> Callable[[_Passing], object]:
        """The step, with its error raised as `CheckCouldNotComplete`, but the core's stop."""

        def step(passing: _Passing) -> object:
            try:
                return does(passing)
            except (steps.stopping, MessageGone):
                raise
            except Exception as error:
                raise CheckCouldNotComplete(type(error).__name__) from error

        return step

    def read_message(passing: _Passing) -> _Passing:
        """Step 2, through the HTML read, with its headers. A 404 ends the run (`MessageGone`)."""
        message = passing.notice.message
        try:
            read = steps.get_html(steps.submit, message, steps.asked_by)
        except NotFoundOrInvalid as error:
            if error.status != NOT_FOUND:
                raise
            if passing.left is not None:
                steps.take_up(passing.left)
            _LOG.info("new mail %s is gone from its folder: the run ends with nothing done", message)
            raise MessageGone(message) from error
        return replace(passing, read=read)

    def record_message(passing: _Passing) -> _Passing:
        """Step 3: the sender check, then the write, marked unverified where the check did not
        verify the sender (R-119 to R-121). `()` headers hold no result, so verify nothing."""
        message = passing.message
        headers = passing.read.headers if passing.read is not None else ()
        pairs = [(header.name, header.value) for header in headers]
        check = check_sender(pairs, from_fields(pairs, message.sender), steps.own_domains)
        happening = _arrival(message, steps.now(), check)
        number = steps.record_happening(happening)
        return replace(passing, check=check, happening=happening, number=number)

    def read_arrival(passing: _Passing) -> _Passing:
        """Step 4: the text a model reads (R-114). Step 3's check is the one result for whether
        the sender is verified. `HiddenTextUnchecked` ends the chain here (R-200)."""
        if passing.read is None:
            raise RuntimeError("the message is not read yet")
        return replace(passing, text=steps.read_arrival(passing.read))

    def check_named(passing: _Passing) -> _Passing:
        """Step 5: whether the sender is one he named for alerts, verified (R-218, R-121)."""
        sender = passing.message.sender
        named = passing.verified and sender is not None and _named(sender, steps.settings)
        return replace(passing, named=named)

    def alert_named(passing: _Passing) -> _Passing:
        """Extension 5a."""
        message = passing.message
        sender = message.sender or ""
        steps.alert(
            named_sender_alert(sender, passing.verified, message.item.item, f"New mail from {sender}")
        )
        return passing

    def count_flood(passing: _Passing) -> _Passing:
        """Step 6: the count by the address the item shows, verified mail apart (R-198)."""
        message = passing.message
        if passing.happening is None:
            raise RuntimeError("the message is not recorded yet")
        if steps.is_flood_item(passing.happening):
            return replace(passing, flood=True, marked_before=True)
        if message.sender is None:
            return passing
        counts = steps.flood_counts(passing.happening)
        limit = steps.flood_limit()
        flood = is_flood(counts, message.sender, passing.verified, message.received, limit)
        return replace(passing, flood=flood, limit=limit)

    def mark_flood(passing: _Passing) -> _Passing:
        """Extension 6a: no model reads it in unasked work (R-198). The mark goes to `records`, where
        it lasts, by writing step 3's happening again with `flood`; it reaches step 12 on
        `Arrived.flood`."""
        if passing.happening is None:
            raise RuntimeError("the message is not recorded yet")
        happening = replace(passing.happening, flood=True)
        steps.record_happening(happening)
        return replace(passing, happening=happening)

    def alert_flood(passing: _Passing) -> _Passing:
        """Extension 6a: once a day for the sender, with how many items were left (R-198). An item
        marked a flood's before this run, as one `take_up_left_items` starts again, brings none: the
        alert belonged to its first count, and its counts may be gone, which would make the number
        none or less. No alert is sent with a number under one, whatever the route."""
        message = passing.message
        if passing.happening is None:
            raise RuntimeError("the message is not recorded yet")
        if passing.marked_before:
            return passing
        address = _address(message.sender or "")
        counts = steps.flood_counts(passing.happening)
        left = counts.since(address, passing.verified, message.received - WINDOW) - passing.limit
        if left < 1:
            return passing
        day = message.received.date()
        steps.alert(
            flood_alert(address, day, left, verified=passing.verified, marked=passing.marked)
        )
        return passing

    def start_work(passing: _Passing) -> Arrived:
        """Step 12: the work new mail sets, one chain after another (Q-122's ruling)."""
        if passing.check is None or passing.happening is None:
            raise RuntimeError("the message is not recorded yet")
        arrived = Arrived(
            passing.message,
            passing.check,
            passing.happening,
            passing.number,
            passing.text,
            passing.flood,
        )
        # Taken up before the work starts, since the records keep one open row for an item: a
        # chain below that leaves the message is given this row, which must stay left.
        if passing.left is not None:
            steps.take_up(passing.left)
        for name in WORK:
            try:
                given = steps.work[name](arrived)
                if given is not None:
                    steps.run_chain(name, given)
            except steps.stopping:
                steps.leave(passing.notice.message)
                raise
            except Exception as error:  # noqa: BLE001 - one chain's failure must not stop the rest.
                _LOG.error("the chain %s failed for new mail (%s)", name, type(error).__name__)
        return arrived

    read_step = Step("read_new_message", "submit_call", checked(read_message), Kind.SUB_CHAIN)
    record_step = Step("record_new_message", "record_happening", checked(record_message), Kind.SUB_CHAIN)
    arrival_step = Step(
        "read_new_message_arrival", "read_arrival", checked(read_arrival), Kind.SUB_CHAIN
    )
    named_step = Step(
        "check_named_sender",
        "check whether the sender is one he named for alerts",
        checked(check_named),
    )
    alert_named_step = Step("alert_named_sender", "alert_him", checked(alert_named), Kind.SUB_CHAIN)
    count_step = Step(
        "count_sender_flood",
        "count this sender's mail in the last sixty minutes",
        checked(count_flood),
    )
    mark_step = Step("mark_flood_item", "mark the item as read by no model", checked(mark_flood))
    alert_flood_step = Step("alert_sender_flood", "alert_him", checked(alert_flood), Kind.SUB_CHAIN)
    start_step = Step("start_new_mail_work", "start the work new mail sets", checked(start_work))
    # Steps 7 to 11 are stand-ins that do nothing (E5.3's and E5.4's), with their branches as the
    # chain file draws them; each branch takes the case that leads on to step 12, so a message goes
    # from step 7 to step 12 until they are built.
    update_step = Step(
        "check_meeting_update", "check whether it updates a request he answered", _does_nothing
    )
    thread_step = Step(
        "find_booked_event_thread",
        "check whether it is in the thread of a booked event",
        _does_nothing,
    )
    guard_step = Step(
        "guard_event_detail_judgement", "guard_unasked_claude", _does_nothing, Kind.SUB_CHAIN
    )
    judge_step = Step(
        "judge_later_event_detail",
        "judge which detail it gives for the event",
        _does_nothing,
        Kind.CLAUDE,
    )
    put_step = Step("put_detail_offer_to_him", "ask_his_approval", _does_nothing, Kind.SUB_CHAIN)
    offer_step = Step("offer_event_detail", "submit_call", _does_nothing, Kind.SUB_CHAIN)
    receive_step = Step("receive_new_mail_notice", "receive the notice of new mail", receive)
    named_state = Branch(
        "named_sender_state",
        "named and verified?",
        (
            Case("yes", lambda passing: passing.named, alert_named_step),
            Case("no", lambda passing: not passing.named, count_step),
        ),
    )
    flood_state = Branch(
        "flood_state",
        "past the flood number?",
        (
            Case("yes", lambda passing: passing.flood, mark_step),
            Case("no", lambda passing: not passing.flood, update_step),
        ),
    )
    update_state = Branch(
        "update_state",
        "what the update changes",
        (
            Case("time or recurrence", _not_yet, start_step),
            Case("place only", _not_yet, thread_step),
            Case("not an update", _until_built, thread_step),
        ),
    )
    thread_state = Branch(
        "booked_thread_state",
        "in such a thread?",
        (Case("no", _until_built, start_step), Case("yes", _not_yet, guard_step)),
    )
    detail_state = Branch(
        "detail_state",
        "which detail, and does the event have attendees?",
        (
            Case("link, place, dial-in or agenda, with attendees", _not_yet, offer_step),
            Case("link, place, dial-in or agenda, without attendees", _not_yet, put_step),
            Case("none or other", _until_built, start_step),
        ),
    )
    answer_state = Branch(
        "detail_answer_state",
        "his answer",
        (
            Case("approved", _not_yet, offer_step),
            Case("refused or lapsed", _until_built, start_step),
        ),
    )
    then: dict[Step, Step | Branch] = {
        receive_step: read_step,
        read_step: record_step,
        record_step: arrival_step,
        arrival_step: named_step,
        named_step: named_state,
        alert_named_step: count_step,
        count_step: flood_state,
        mark_step: alert_flood_step,
        alert_flood_step: start_step,
        update_step: update_state,
        thread_step: thread_state,
        guard_step: judge_step,
        judge_step: detail_state,
        put_step: answer_state,
        offer_step: start_step,
    }
    return Chain("new_mail", receive_step, then)


def _does_nothing(passing: _Passing) -> _Passing:
    """A stand-in for a step not yet built."""
    return passing


def _until_built(_: _Passing) -> bool:
    """The case a stand-in branch takes until its steps are built: the one toward step 12."""
    return True


def _not_yet(_: _Passing) -> bool:
    """A case no message takes until its branch's steps are built."""
    return False


def _arrival(message: ReadMessage, found: datetime, check: SenderCheck) -> Happening:
    """The arrival as `take_in_account.mail` writes a message it reads whole, unverified where the
    check did not verify the sender (R-121) and marked where it marks it (R-120)."""
    sender = (
        ()
        if message.sender is None
        else (
            PersonOnItem(
                message.sender,
                AddressKind.EMAIL,
                Part.SENDER,
                visible_name(name_of(message.names, message.sender)),
            ),
        )
    )
    recipients = tuple(
        PersonOnItem(
            address,
            AddressKind.EMAIL,
            Part.RECIPIENT,
            visible_name(name_of(message.names, address)),
        )
        for address in message.to + message.cc
    )
    return Happening(
        kind=ItemKind.MESSAGE,
        identity_type=IMMUTABLE_ID,
        identity=message.item.item,
        happened=Happened.ARRIVED,
        time=message.received,
        found=found,
        source=Source.MAIL,
        fields={
            "subject": message.subject,
            "read": message.read,
            "has_attachments": message.has_attachments,
            "internet_message_id": message.internet_message_id,
            # His account's conversation, so a lookup by it finds the message (records R-67).
            # Left out where the read gave none, since None would mean the field was emptied.
            **({} if message.conversation is None else {"conversation": message.conversation}),
        },
        people=sender + recipients,
        unverified=not check.verified,
        marked=check.marked,
    )


def _named(sender: str, settings: Settings) -> bool:
    """Whether `alert-senders` holds the sender. A value that does not exist names no one."""
    try:
        named = settings.named("alert-senders").value
    except LookupError:
        return False
    if not isinstance(named, tuple):
        return False
    listed = cast(tuple[object, ...], named)
    return _address(sender) in {_address(str(one)) for one in listed}


_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _address(written: str) -> str:
    """The address as `alert_him` and `is_flood` compare it: outer spaces dropped and ASCII letters
    lower-cased."""
    return written.strip().translate(_ASCII_LOWER)
