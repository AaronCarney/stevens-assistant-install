"""The interface of `sort_by_need` and `move_marketing_out_of_inbox`, the two chains `new_mail` starts
for each new message (Stevens project, `docs/design/chains/sort-by-need.md`,
`docs/design/chains/move-marketing-out-of-inbox.md`; E4.2). The values each judgement reads, the new
message as both chains read it, what each chain returns, and the steps other phases build, which
the chains take as arguments until those phases land.

Other lanes build against these signatures (`docs/plans/overview.md`, "The sessions", on a phase
that waits on another's function). The chains' bodies are `sort_by_need.py` and `move_marketing.py`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from stevens_assistant.calls import Asker, ItemVersion
from stevens_assistant.chains import Chain
from stevens_assistant.chains.guard_unasked_claude import ClaudeStep, Guarded
from stevens_assistant.deciding import Action, Decision
from stevens_assistant.judgement import Judgement
from stevens_assistant.mail.primitives import Submit
from stevens_assistant.records import ItemShown, LeftForHimReason, ShownKind
from stevens_assistant.records.left_items import LeftReason
from stevens_assistant.writes import Result

__all__ = [
    "MARKETING_ANSWERS",
    "MARKETING_FOLDER",
    "NEED_CATEGORIES",
    "NOT_AN_EMERGENCY",
    "ConfirmGroup",
    "Decide",
    "FindFolder",
    "Guard",
    "KeepKind",
    "KeptKind",
    "LeaveForHim",
    "MarketingKind",
    "MarketingRun",
    "MoveMessage",
    "Need",
    "NeedRun",
    "NewMessage",
    "PrepareSuggestions",
    "ReportRun",
    "Ran",
    "Screen",
    "TriageSteps",
    "move_marketing_out_of_inbox",
    "shown_message",
    "sort_by_need",
]


class Need(StrEnum):
    """What a message needs from him (`sort_by_need`, step 3; unasked-work R-54). Each value is the
    answer `judgement.ask` takes word for word."""

    REPLY = "needs his reply"
    SOMETHING_ELSE = "needs something else from him, such as a decision, a signature or a payment"
    INFORMATION = "for his information only"
    OTHER = "other"


NEED_CATEGORIES: Mapping[Need, str] = {
    Need.REPLY: "Action",
    Need.SOMETHING_ELSE: "Action",
    Need.INFORMATION: "FYI",
}
"""The category on his account that marks each need (`sort_by_need`, step 4): R-54's first mark for
the first two, its second for the third. "Other" puts no mark, because the item is left for him."""


class MarketingKind(StrEnum):
    """The kinds R-55 moves out of his inbox, and none (`move_marketing_out_of_inbox`, step 3)."""

    MARKETING = "marketing"
    COLD_PITCH = "a cold pitch"
    NOTIFICATION = "an automatic notification"
    NONE = "none"


class Screen(StrEnum):
    """R-419's answer on a kind that would be moved, given in the same judgement as the kind."""

    PLAIN = ""
    COULD_BE_IMPORTANT = "could be important"
    NOT_QUITE_WITHIN = "not quite within the work"


MARKETING_ANSWERS: Mapping[str, tuple[MarketingKind, Screen]] = {
    **{
        (f"{kind.value}, {screen.value}" if screen.value else kind.value): (kind, screen)
        for kind in (MarketingKind.MARKETING, MarketingKind.COLD_PITCH, MarketingKind.NOTIFICATION)
        for screen in Screen
    },
    MarketingKind.NONE.value: (MarketingKind.NONE, Screen.PLAIN),
}
"""Every answer of `judge_marketing_kind` but "other", which `judgement.ask` adds, with the kind and
the screen it gives. One fixed set of joined values keeps the judgement one call
(`docs/areas/assistant/design/judgement.md`, Interface)."""

MARKETING_FOLDER = "Marketing and notifications"
"""The first default's place for a moved item: a folder of that name at the top level of his mailbox
(the sorting design, Data; unasked-work R-55)."""


@dataclass(frozen=True)
class NewMessage:
    """A new message as both chains read it. `new_mail` (E6.5) builds it from Mail's read of the
    message, its text through `read_arrival`; until then the tests build it."""

    item: ItemVersion
    subject: str
    sender: str | None
    to: tuple[str, ...]
    cc: tuple[str, ...]
    text: str
    """Its subject and body as `read_arrival` gives them: plain text, hidden text taken out (arrivals
    R-114), marked as from others. Written by others."""
    received: datetime
    categories: tuple[str, ...] = ()
    """The categories it holds as read, because `categories_set` sends the whole list."""
    flood: bool = False
    """Marked as a flood's item, which no model reads (new_mail extension 6a; unasked-work R-199)."""


def shown_message(message: NewMessage) -> ItemShown:
    """How a message left for him is shown, built by code from its fields and never from a model's
    words (records CH-14). `LeaveForHim` passes it on to the `leave_for_him` chain."""
    return ItemShown(ShownKind.MESSAGE, message.subject, message.received, message.sender)


class Ran(StrEnum):
    """How a chain's run ended for the item, as the day's report lists it."""

    NOT_DONE = "not done"
    """The level was not done (extension 1a): nothing changed."""
    WAITING = "waiting"
    """The guard left the item waiting, for a stop on Claude use or a sign-in that needs him, or the
    item is a flood's (extension 2a): it stays as it is until the work starts again, and the report
    lists it while it waits (`guard_unasked_claude` extension 1a)."""
    LEFT_FOR_HIM = "left for him"
    """`leave_for_him` has the item, run by the chain or by the guard where Anthropic refused the
    judgement for its content (`guard_unasked_claude` extension 2a)."""
    MARKED = "marked"
    MOVED = "moved"
    ASKED = "asked him"
    """The change waits for his approval: a move a part sets to ask him, put to him through
    `confirm_group` (move extension 1b), or a mark the gate holds."""
    LEFT_IN_INBOX = "left in the inbox"
    """Judged none (move extension 3b)."""
    TRY_AGAIN = "taken up at the next run"
    """The change's check could not complete (extension 4a or 6a)."""


@dataclass(frozen=True)
class NeedRun:
    item: ItemVersion
    ran: Ran
    need: Need | None = None
    """The judgement's answer, where the judgement ran."""
    suggestions_started: bool = False


@dataclass(frozen=True)
class MarketingRun:
    item: ItemVersion
    ran: Ran
    kind: MarketingKind | None = None
    screen: Screen | None = None
    folder: str | None = None
    """The folder's ID where the item was moved."""


type Decide = Callable[[Action], Decision]
"""`decide_level` run on one action. E6.1 writes the settings rows; until then its stand-in gives
"done without asking" for R-54's and R-55's work."""

type Guard = Callable[[ClaudeStep], Guarded]
"""Runs the chain `guard_unasked_claude` on one Claude step. `core` passes
`lambda step: chains.run(chain, step)`, where `chain` is what `guard_unasked_claude(...)` made from
the limits, the sign-ins' state, `leave_waiting`, `leave_for_him` and the alert."""

type PrepareSuggestions = Callable[[NewMessage], None]
"""`prepare_suggestions` (E8.1): prepares the suggestions of a message that needs his reply and keeps
them in the prepared-work record (suggestions R-57)."""

type LeaveForHim = Callable[[NewMessage, LeftForHimReason, bool], None]
"""`leave_for_him` (E8.3), entered at its step 1, given the message, why it is left, and whether the
item's alert is an emergency (unasked-work FR-89; the group-runs design, `Run.leave`'s `emergency`). It
shows the message as `shown_message` builds it."""

NOT_AN_EMERGENCY = False
"""What both chains give `LeaveForHim` as its emergency flag: nothing in them judges an emergency
today."""

type ReportRun = Callable[[str, NeedRun | MarketingRun], None]
"""`report_run` (E8.4): adds the run to the day's report of the named setting's work (many-items
FR-87)."""


type KeepKind = Callable[[NewMessage, MarketingKind], None]
"""`keep_marketing_kind` (move step 4): keeps the judged kind by the item in the records (settings
R-163)."""

type KeptKind = Callable[[NewMessage], MarketingKind | None]
"""Reads the kind `keep_marketing_kind` kept by the item, or None where none was, so that
`sort_by_need`'s decide can give a part scoped by marketing kind its kind (settings R-163; meta's
ruling of 2026-12-22 11:12). Built from the records' `marketing_kind`."""

type FindFolder = Callable[[str], str]
"""Gives the ID of the folder of that name at the top level of his mailbox, creating it where it is
missing (the sorting design, Data). Folder creation is E4.4's; until then a stand-in."""

type MoveMessage = Callable[[str, str, Action], Result]
"""`mail.primitives` `move`: moves the message of the first ID to the folder of the second, through
`submit`, with the action `decide` decided, so that the gate checks that the marketing setting
approves the move and its record names that setting."""

type ConfirmGroup = Callable[[NewMessage, str], None]
"""`confirm_group` (E8.3): adds the move of the message to the folder of the given ID, which a part
sets to ask him, to the group put to him when the run ends, and carries it out once he approves
(move extension 1b). The chain does not submit the move itself, because a move is not gated
(project R-129) and the gate would not hold it."""


type LeaveWaiting = Callable[[NewMessage, LeftReason, str], None]
"""Records that the chain left the item as it is, for the reason given, by the step of the given ID,
so that the work's next run takes it up (assistant R-200; unasked-work R-199, `guard-unasked-claude`
extension 1a). Built from `Records.leave_item` with the item named by its immutable ID, as
`keep_marketing_kind` names it; taking the item up is the caller's (`new_mail`, E6.5, and
`take_up_left_items`), not the chains' (meta's ruling of 2026-12-22: lane-c's left items, not a store
of lane-k's own)."""


@dataclass(frozen=True)
class TriageSteps:
    """What both chains are built from. `new_mail` (E6.5) makes it once at the core's start."""

    submit: Submit
    judgement: Judgement
    decide: Decide
    guard: Guard
    leave_for_him: LeaveForHim
    report_run: ReportRun
    prepare_suggestions: PrepareSuggestions
    keep_kind: KeepKind
    kept_kind: KeptKind
    find_folder: FindFolder
    move: MoveMessage
    confirm_group: ConfirmGroup
    leave_waiting: LeaveWaiting
    asked_by: Asker
    """The setting's run the chains' calls are made for."""
    mailbox: str
    """His address, the one `m365` signs in as, so that `judge_need_from_him` can tell whether he is
    addressed or only copied (`triage_questions.need_inputs`)."""


def sort_by_need(steps: TriageSteps) -> Chain[NewMessage, NeedRun]:
    """Marks the message by what it needs from him and starts its suggestions where it needs his
    reply (`docs/design/chains/sort-by-need.md`)."""
    # Imported here because the steps' module imports this one's types.
    from stevens_assistant.mail.operations.sort_by_need import need_chain

    return need_chain(steps)


def move_marketing_out_of_inbox(steps: TriageSteps) -> Chain[NewMessage, MarketingRun]:
    """Moves marketing, cold pitches and automatic notifications out of his inbox
    (`docs/design/chains/move-marketing-out-of-inbox.md`)."""
    # Imported here because the steps' module imports this module's types.
    from stevens_assistant.mail.operations.move_marketing import move_marketing_chain

    return move_marketing_chain(steps)
