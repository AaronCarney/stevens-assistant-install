"""Filing in bulk: his request to move, archive or delete many messages (Stevens project, E4.4
outcome 6; `docs/areas/assistant/areas/many-items/design/group-runs.md`, "Order of steps", A, and
"When a step fails"; `group-approval.md`, Interface and Data; many-items R-93 and R-207, FR-96).

The messages are selected through E4.1's reads, and one call is built for each with the filing
primitives' `*_call` functions before any is submitted. Where the items counted pass the set number,
or two or more of the calls are gated with no setting approving them ahead of time, the whole is
put to him once through `confirm_group`; otherwise each call goes through the run's `submit`, which
reaches `submit_call`. When the work ends, `report_run` is given the run's end.

`confirm_group`, the run and `report_run` are E8.3's and E8.4's and not built yet, so this module
names the shapes it needs of them (`ConfirmGroup`, `Run`, `ReportRun`, `Line`, `RunEnd`) after the
designs; `Requests` is given them as one `ManyItems` once those phases land, and answers filing in
bulk as not available until then. 0.1.0 deletes nothing for good: a delete is a move to Deleted
Items, and a message already there, as a read of the message without `Prefer:` tells, is left
there; a move into Junk Email or a folder under it is refused and one under Deleted Items made a
delete, the folder told by its well-known name or by the reads of where it sits (E4.4 outcome 4;
`filing.read_place`). This module also holds the fixed words of those refusals, which
`mail.requests` uses for one message.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol

from stevens_assistant.calls import Asker, Call, Command, Effect, Route
from stevens_assistant.chains.runs import CALL_NOT_MADE
from stevens_assistant.gate import PromptNotBuilt, RepeatRefused, Waiting
from stevens_assistant.m365.errors import (
    M365Error,
    NotFoundOrInvalid,
    ProgramFailed,
    SignInNeedsHim,
)
from stevens_assistant.mail.primitives import ListedMessage, Submit, list_folder_messages
from stevens_assistant.mail.primitives.filing import (
    DELETED_ITEMS,
    JUNK_EMAIL,
    FolderPlace,
    archive_call,
    delete_call,
    move_call,
    read_place,
)
from stevens_assistant.mail.primitives.finding import search
from stevens_assistant.mail.primitives.folders import get_folder
from stevens_assistant.writes import AlreadyDone, Done, Result
from stevens_assistant.writes.effects import (
    FOLDER_READS,
    effect_after_read,
    effect_of,
    is_folder_id,
    is_graph_id,
)

# The fixed words he is told. The designs give none, so they are written here plainly, and the
# requests on one message (`mail.requests`) take theirs from here too, so that both say the same.


@dataclass(frozen=True)
class Words:
    """Fixed words in one form, written once for one message and once for many. `{count}`, where
    the words for many hold it, is the number of messages."""

    one: str
    many: str

    def of(self, count: int) -> str:
        """The words for `count` messages."""
        return self.one if count == 1 else self.many.format(count=count)


NO_JUNK = Words(
    one=(
        "Moving mail to Junk Email is not offered yet, so this message was not moved. You can move"
        " it there in Outlook."
    ),
    many=(
        "Moving mail to Junk Email is not offered yet, so these messages were not moved. You can"
        " move them there in Outlook."
    ),
)
ALREADY_DELETED = Words(
    one=(
        "This message is already in Deleted Items, so it was not deleted again. Deleting for good is"
        " not offered yet: to remove it for good, empty Deleted Items in Outlook."
    ),
    many=(
        "These messages are already in Deleted Items, so they were not deleted again. Deleting for"
        " good is not offered yet: to remove them for good, empty Deleted Items in Outlook."
    ),
)
NOT_CHECKED = Words(
    one=(
        "It could not be checked whether this message is already in Deleted Items or would go to"
        " Deleted Items or Junk Email, so it was not moved or deleted."
    ),
    many=(
        "It could not be checked whether these messages are already in Deleted Items or would go to"
        " Deleted Items or Junk Email, so they were not moved or deleted."
    ),
)
LEFT_IN_DELETED_ITEMS = Words(
    one="One message was already in Deleted Items, so it was left there.",
    many="{count} messages were already in Deleted Items, so they were left there.",
)
SET_APART = Words(
    one=(
        "One message was not put on the prompt and was not filed, because an earlier try at it has"
        " an unknown outcome."
    ),
    many=(
        "{count} messages were not put on the prompt and were not filed, because earlier tries at"
        " them have unknown outcomes."
    ),
)
NOT_AVAILABLE = "Filing many messages at once is not available yet, so nothing was done."
NONE_SELECTED = "No message matches the request, so nothing was done."
NOT_SHOWN = "The messages could not be shown to you for approval, so nothing was done."
SEARCH_CUT_SHORT = (
    "The search may not have found every message that matches, so nothing was moved or deleted."
    " Ask again with a narrower search."
)
TWO_WAYS = "The request would file the same message in two ways, so nothing was done."

_SET_APART = "an earlier try's outcome is unknown"
"""The reason given for a line the gate sets apart, because a call like it before has an unknown
outcome and is never made again (approvals R-127)."""


# Deleted Items and Junk Email by their IDs. Each has an ID of its own, as has every folder under
# either, so a move by a folder's ID may be a move into either; it is told by reading where the
# folder sits first (filing design, Order of steps, step 1), by the same reads `writes` makes before
# such a move (`filing.read_place`, `writes.effects.move_reads`).


def needs_folder_ids(folder: str) -> bool:
    """Whether a move to `folder` must read where it sits first (`read_place`): where `folder` is a
    folder's ID as mgraphctl takes one, which may be either folder's or one under either."""
    return is_folder_id(folder)


def not_checked(error: M365Error, words: str) -> M365Error:
    """The refusal of a filing where a read before it failed. It is of the read's own kind, so that
    he is told the same reason, and a sign-in that needs him still says what he does (assistant
    R-245)."""
    if isinstance(error, SignInNeedsHim):
        return SignInNeedsHim(error.sign_in, f"{words} {error}")
    return type(error)(words)


def _read(submit: Submit, call: Call) -> str:
    """The answer to a read, which `submit` always makes at once."""
    result = submit(call)
    if not isinstance(result, Done):
        raise TypeError(f"a read was answered with {type(result).__name__}")
    return result.answer


# What he asks for


@dataclass(frozen=True)
class InFolder:
    """Every message of one folder, by E4.1's Mail 2."""

    folder: str
    """The folder's ID, or Graph's well-known name for it."""


@dataclass(frozen=True)
class Matching:
    """The messages in all his folders that meet every criterion given, by E4.1's Mail 3."""

    words: str | None = None
    sender: str | None = None
    recipient: str | None = None
    read: bool | None = None
    after: datetime | None = None
    before: datetime | None = None


@dataclass(frozen=True)
class Named:
    """The messages his request names, by their IDs."""

    messages: tuple[str, ...]


type Selection = InFolder | Matching | Named


@dataclass(frozen=True)
class MoveMany:
    """Moves the selected messages to the folder of the ID `folder` (Mail 19)."""

    selection: Selection
    folder: str


@dataclass(frozen=True)
class ArchiveMany:
    """Moves the selected messages to his Archive folder (Mail 21)."""

    selection: Selection


@dataclass(frozen=True)
class DeleteMany:
    """Moves the selected messages to Deleted Items, where they stay restorable (Mail 22)."""

    selection: Selection


type Filing = MoveMany | ArchiveMany | DeleteMany


@dataclass(frozen=True)
class FileMany:
    """One request of his, which may file messages in more than one way, such as archiving some and
    deleting others. R-93 counts its items over all its parts."""

    parts: tuple[Filing, ...]


# The shapes E8.3 and E8.4 build, as this module uses them


@dataclass(frozen=True)
class Line:
    """One call of a run, none submitted (`group-approval.md`, Data, "A `Line`"). A stand-in for
    E8.3's `gate.Line`."""

    call: Call
    effect: Effect
    counted_as: str
    """The kind of action R-240 counts the line under, such as "moved to Receipts"."""
    undo: str
    """Where the item goes, from which he can move it back, such as "in Deleted Items"."""
    action: object | None = None
    """The `deciding.Action` its maker gives `deciding`; a request gives none yet (E6.1)."""
    step_only: bool = False
    asks_him: bool = False


@dataclass(frozen=True)
class Scope:
    """The scope R-208 puts on the group's prompt: the request's parts as code holds them, marked
    as the assistant's reading of his request. The gate builds the words shown from them."""

    parts: tuple[Filing, ...]
    reading: bool = True


@dataclass(frozen=True)
class NoGroup:
    """`confirm_group`'s answer where no group is needed: each line goes through the run on its own,
    except those set apart."""

    set_apart: tuple[Line, ...] = ()


@dataclass(frozen=True)
class GroupWaiting:
    """`confirm_group`'s answer where the group's prompt is open, its lines held in the gate."""

    number: int
    set_apart: tuple[Line, ...] = ()


class ConfirmGroup(Protocol):
    """E8.3's `gate.confirm_group(lines, scope, left, run_id, setting_id)`. It raises
    `PromptNotBuilt` where a line cannot be shown, and then opens nothing."""

    def __call__(
        self,
        lines: tuple[Line, ...],
        scope: Scope,
        left: tuple[str, ...],
        run_id: str,
        setting_id: str | None,
    ) -> NoGroup | GroupWaiting: ...


class Run(Protocol):
    """E8.3's `Run`, as `Runs.start(request, asked_by=...)` gives it."""

    @property
    def id(self) -> str: ...

    def submit(self, line: Line) -> Result:
        """The only way a run's call reaches `submit_call`."""
        ...

    def wait_for(self, group: GroupWaiting) -> None:
        """Hands the run to `Runs`, which keeps it in progress until he answers the group and then
        ends it."""
        ...


type StartRun = Callable[[Asker], Run]
"""E8.3's `Runs.start` for a request's run, given the request's `Asker`."""


@dataclass(frozen=True)
class ItemDone:
    item: str
    """The message's ID before it was moved."""
    counted_as: str | None
    """None where the work was done before, so this call changed nothing (R-240)."""


@dataclass(frozen=True)
class ItemWaiting:
    item: str
    prompt: int
    """The number of the prompt its call is held on."""


@dataclass(frozen=True)
class ItemNotFinished:
    item: str
    reason: str
    """The error's kind, never its message (CH-14), or a reason written by code."""


@dataclass(frozen=True)
class RunEnd:
    """What `report_run` is given when the run ends (`group-runs.md`, Data, "A `RunEnd`"). A
    stand-in for E8.3's, holding the parts a request's run that files mail can have."""

    run_id: str
    asked_by: Asker
    done: tuple[ItemDone, ...] = ()
    waiting: tuple[ItemWaiting, ...] = ()
    not_finished: tuple[ItemNotFinished, ...] = ()
    not_reached: tuple[ItemNotFinished, ...] = ()
    kind: str = "request"
    setting_id: str | None = None
    stopped: bool = False


type ReportRun = Callable[[RunEnd], None]
"""E8.4's `report_run`, a stub in 0.1.0 that records its call and reports nothing."""

type Gated = Callable[[Line], bool]
"""Whether the gate would ask him for the line's call with no setting approving it ahead of time:
`gate.preview(line.call, line.effect, line.action).prompt is not None`, which opens nothing and
changes no store. It may raise `PromptNotBuilt`."""


@dataclass(frozen=True)
class ManyItems:
    """The parts of E8.3 and E8.4 that work on many items needs, which the core gives `Requests`
    once those phases land: everything of `FilingSteps` but `submit`, which `Requests` builds."""

    start_run: StartRun
    confirm_group: ConfirmGroup
    report_run: ReportRun
    gated: Gated
    group_from: int = 3

    def steps(self, submit: Submit) -> FilingSteps:
        """The operation's steps, its calls going through `submit`."""
        return FilingSteps(
            submit, self.start_run, self.confirm_group, self.report_run, self.gated, self.group_from
        )


@dataclass(frozen=True)
class FilingSteps:
    """What the operation is built from. The core makes it once."""

    submit: Submit
    """The chain `submit_call` over `writes.submit`, run with `chains.run`, as `Requests` runs it:
    the selection's reads, and the call of a request on one item, go through it."""
    start_run: StartRun
    confirm_group: ConfirmGroup
    report_run: ReportRun
    gated: Gated
    group_from: int = 3
    """R-93's named value: more items than this bring the group's prompt. First default three."""


# What he is told


@dataclass(frozen=True)
class NotFiled:
    """Nothing was changed, for the reason in the fixed words."""

    text: str


@dataclass(frozen=True)
class FiledOne:
    """The request selected one message, so its call went through `submit_call` alone, with no run
    (`group-runs.md`, Interface)."""

    result: Result
    call: Call
    """The call that was submitted, which `requests` reads the result of."""
    already_deleted: int = 0


@dataclass(frozen=True)
class GroupAsked:
    """The group's prompt is open and nothing has changed; the run ends once he answers it."""

    prompt: int
    count: int
    set_apart: tuple[str, ...] = ()
    """The messages whose calls the gate set apart, which are not on the group and not filed."""
    already_deleted: int = 0


@dataclass(frozen=True)
class RunEnded:
    end: RunEnd
    already_deleted: int = 0


type Filed = NotFiled | FiledOne | GroupAsked | RunEnded


@dataclass(frozen=True)
class FiledMany:
    """The result he is given where a request's run has ended: what happened to each message."""

    done: tuple[ItemDone, ...]
    waiting: tuple[ItemWaiting, ...]
    not_finished: tuple[ItemNotFinished, ...]
    not_reached: tuple[ItemNotFinished, ...]

_NOT_FINISHED = (*CALL_NOT_MADE, RepeatRefused, PromptNotBuilt)
"""The failures of one line's call after which the run goes on (`group-runs.md`, "When a step
fails"). A sign-in that needs him is not among them, because every later call would meet it too."""


def file_many(steps: FilingSteps, request: FileMany, asked_by: Asker) -> Filed:
    """Carries out the request: selects, builds every line, asks him once where R-93 or R-207 asks
    it, and submits each line. An error of a read or of building a call comes out before any change;
    a sign-in that needs him, or an error not foreseen, comes out once the run is reported. A move
    by a folder's ID first reads where each such folder sits (`read_place`), once, before any other
    call; where a read fails, or a later read that tells whether a message is already in Deleted
    Items or the same as another, the request is refused with the read's own kind of error."""
    places: dict[str, FolderPlace] = {}
    try:
        for part in request.parts:
            if isinstance(part, MoveMany) and needs_folder_ids(part.folder):
                if part.folder not in places:
                    places[part.folder] = read_place(steps.submit, part.folder, asked_by)
    except M365Error as error:
        raise not_checked(error, NOT_CHECKED.many) from error
    parts = tuple(_as_delete(_by_name(part, places)) for part in request.parts)
    refusal = _refused_before_any_call(parts)
    if refusal is not None:
        return NotFiled(refusal)
    destinations = {
        part.folder: get_folder(steps.submit, part.folder, asked_by).name
        for part in parts
        if isinstance(part, MoveMany)
    }
    selected: list[tuple[Filing, tuple[str, ...]]] = []
    for part in parts:
        messages = _selected(steps.submit, part.selection, asked_by)
        if messages is None:
            return NotFiled(SEARCH_CUT_SHORT)
        selected.append((part, messages))
    try:
        read = _read_messages(steps.submit, selected, places, asked_by)
    except M365Error as error:
        raise not_checked(error, NOT_CHECKED.many) from error
    lines, already_deleted = _lines(selected, read, destinations, places, asked_by)
    if lines is None:
        return NotFiled(TWO_WAYS)
    if not lines:
        return NotFiled(ALREADY_DELETED.many if already_deleted else NONE_SELECTED)
    if len(lines) == 1:
        # Work on one item is not a run (`group-runs.md`, Interface).
        return FiledOne(steps.submit(lines[0].call), lines[0].call, already_deleted)
    try:
        needed = _group_needed(lines, steps.gated, steps.group_from)
    except PromptNotBuilt:
        return NotFiled(NOT_SHOWN)
    return _carry_out(steps, parts, lines, needed, already_deleted, asked_by)


def _by_name(part: Filing, places: dict[str, FolderPlace]) -> Filing:
    """A move to Deleted Items' or Junk Email's ID, or a folder under either, as a move to the
    folder's well-known name, so that it is told as the move by name is."""
    if isinstance(part, MoveMany) and part.folder in places:
        within = places[part.folder].within
        if within in (DELETED_ITEMS, JUNK_EMAIL):
            return MoveMany(part.selection, within)
    return part


def _as_delete(part: Filing) -> Filing:
    """A move to Deleted Items is a delete (filing design, `mail.requests`)."""
    if isinstance(part, MoveMany) and part.folder.lower() == DELETED_ITEMS:
        return DeleteMany(part.selection)
    return part


def _refused_before_any_call(parts: tuple[Filing, ...]) -> str | None:
    """A move into Junk Email waits for 0.2, and a delete of Deleted Items itself would be a delete
    for good, which 0.1.0 does not offer (E4.4 outcome 4)."""
    for part in parts:
        if isinstance(part, MoveMany) and part.folder.lower() == JUNK_EMAIL:
            return NO_JUNK.many
        if (
            isinstance(part, DeleteMany)
            and isinstance(part.selection, InFolder)
            and part.selection.folder.lower() == DELETED_ITEMS
        ):
            return ALREADY_DELETED.many
    return None


def _selected(submit: Submit, selection: Selection, asked_by: Asker) -> tuple[str, ...] | None:
    """The IDs of the messages the selection names, each once, in the order read; None where a
    search may have stopped short of every message that matches."""
    match selection:
        case Named(messages=messages):
            return tuple(dict.fromkeys(messages))
        case InFolder(folder=folder):
            return _ids(list_folder_messages(submit, folder, asked_by))
        case Matching():
            found = search(
                submit,
                asked_by,
                words=selection.words,
                sender=selection.sender,
                recipient=selection.recipient,
                read=selection.read,
                after=selection.after,
                before=selection.before,
            )
            # Filing only part of what he asked for, while the prompt counted it as the whole,
            # would tell him less than he approves, so nothing is filed.
            return None if found.cut_short else _ids(found.messages)


def _ids(messages: Iterable[ListedMessage]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(message.item.item for message in messages))


@dataclass(frozen=True)
class _ReadMessages:
    """Each message's immutable ID and its folder as a read without `Prefer:` gives it, by the ID it
    was selected by, and Deleted Items' ID in the same form as the folder. Empty where the request
    neither deletes nor has two parts, since neither check is then needed."""

    keys: dict[str, str]
    """The immutable ID, which is the same whatever form of ID the message was selected by."""
    folders: dict[str, str]
    deleted_items: str | None


def _read_messages(
    submit: Submit,
    selected: list[tuple[Filing, tuple[str, ...]]],
    places: dict[str, FolderPlace],
    asked_by: Asker,
) -> _ReadMessages:
    """Reads each selected message's folder and finds its immutable ID, where the request deletes or
    has two or more parts, so that a message is told the same under either form of its ID, and is
    told to be in Deleted Items by the folder it is in, never by its ID in a list (review j, fault
    7). A read answers the form of ID it is given, so the message's own ID in it does not tell the
    forms apart (Stevens probe T106); the immutable ID is found by translating the ID once the read
    has shown that it names a message. Deleted Items' ID is taken from a read of where a folder
    sits, or read alone."""
    deletes = any(isinstance(part, DeleteMany) for part, _ in selected)
    if not deletes and len(selected) < 2:
        return _ReadMessages({}, {}, None)
    deleted_items = None
    if deletes:
        known = next(iter(places.values()), None)
        deleted_items = (
            known.deleted_items
            if known is not None
            else _folder_id_in(_read(submit, Call(FOLDER_READS[0], asked_by)))
        )
    keys: dict[str, str] = {}
    folders: dict[str, str] = {}
    for _, messages in selected:
        for message in messages:
            if message not in keys:
                _, folders[message] = _message_in(_read(submit, _message_read(message, asked_by)))
                keys[message] = _immutable_id(submit, message, asked_by)
    return _ReadMessages(keys, folders, deleted_items)


def _message_read(message: str, asked_by: Asker) -> Call:
    """The read of a message's ID and folder, without `Prefer:`. Graph answers the ID in the form it
    is given, and the folder's ID in the form the folders' reads give, whichever form the message
    is read by (Stevens probe T106). Raises `NotFoundOrInvalid` for what cannot be a message's ID,
    because it goes into a Graph path."""
    if not is_graph_id(message) or message.startswith("-"):
        raise NotFoundOrInvalid("this is not the ID of a message")
    arguments = (
        *("GET", f"/me/messages/{message}"),
        *("--query", "$select=id,parentFolderId", "--json"),
    )
    return Call(Command(Route.MGRAPHCTL, "api", arguments), asked_by)


def _immutable_id(submit: Submit, message: str, asked_by: Asker) -> str:
    """The immutable ID of the message `message` names, whichever form `message` is in. Graph
    refuses to translate an immutable ID as a regular one with a 400, which mgraphctl raises as
    `NotFoundOrInvalid`, so `message` is then the immutable ID itself (Stevens probe T106). Any
    other error, a 404 or a refusal with no status among them, is raised as it is: a message moved
    since its read gives a 404 for its stale regular ID, which its other form never matches
    (reviewer's acceptance of E4.4's ID forms, low 1)."""
    try:
        answer = _read(submit, _id_translation(message, asked_by))
    except NotFoundOrInvalid as refusal:
        if refusal.status != 400:
            raise
        return message
    return _translated_in(answer)


def _id_translation(message: str, asked_by: Asker) -> Call:
    """The translation of one message's ID from its regular form to its immutable one, which reads
    and changes nothing. It is made for one ID alone, because Graph fails a list that holds both
    forms as a whole. Raises `NotFoundOrInvalid` for what cannot be a message's ID, as
    `_message_read` does."""
    if not is_graph_id(message) or message.startswith("-"):
        raise NotFoundOrInvalid("this is not the ID of a message")
    body = {
        "inputIds": [message],
        "sourceIdType": "restId",
        "targetIdType": "restImmutableEntryId",
    }
    arguments = ("POST", "/me/translateExchangeIds", "--body", json.dumps(body), "--json")
    return Call(Command(Route.MGRAPHCTL, "api", arguments), asked_by)


def _translated_in(answer: str) -> str:
    """The one ID a translation of one ID answers. Raises `ProgramFailed` where the answer gives
    none, such as where Graph answers the ID with `errorDetails`."""
    try:
        translation = json.loads(answer)
    except (ValueError, RecursionError):
        translation = None
    match translation:
        case {"value": [{"targetId": str(target)}]} if target:
            return target
        case _:
            raise ProgramFailed("mgraphctl's answer does not give the message's immutable ID")


def _message_in(answer: str) -> tuple[str, str]:
    """Raises `ProgramFailed` where the answer names no message or no folder."""
    try:
        message = json.loads(answer)
    except (ValueError, RecursionError):
        message = None
    match message:
        case {"id": str(identity), "parentFolderId": str(folder)} if identity and folder:
            return identity, folder
        case _:
            raise ProgramFailed("mgraphctl's answer does not say which message or folder it is")


def _folder_id_in(answer: str) -> str:
    try:
        folder = json.loads(answer)
    except (ValueError, RecursionError):
        folder = None
    match folder:
        case {"id": str(identity)} if identity:
            return identity
        case _:
            raise ProgramFailed("mgraphctl's answer does not give the folder's ID")


def _lines(
    selected: list[tuple[Filing, tuple[str, ...]]],
    read: _ReadMessages,
    destinations: dict[str, str],
    places: dict[str, FolderPlace],
    asked_by: Asker,
) -> tuple[tuple[Line, ...] | None, int]:
    """One line for each message, in order, and the number of messages left in Deleted Items. The
    lines are None where one message is filed in two ways, because its ID changes with the first
    move, so the second would fail or act on what he did not approve."""
    lines: list[Line] = []
    seen: set[str] = set()
    already_deleted = 0
    for part, messages in selected:
        for message in messages:
            identity = read.keys.get(message, message)
            if identity in seen:
                return None, already_deleted
            seen.add(identity)
            if (
                isinstance(part, DeleteMany)
                and read.deleted_items is not None
                and read.folders.get(message) == read.deleted_items
            ):
                already_deleted += 1
                continue
            lines.append(_line(part, message, destinations, places, asked_by))
    return tuple(lines), already_deleted


def _line(
    part: Filing,
    message: str,
    destinations: dict[str, str],
    places: dict[str, FolderPlace],
    asked_by: Asker,
) -> Line:
    """The line of one message. A move by a folder's ID takes the effect `writes` gives it once the
    reads before it answer as they did for `read_place` (review j, fault 4), so that an ordinary
    folder is not put to him as Deleted Items or Junk Email."""
    match part:
        case MoveMany(folder=folder):
            place = places.get(folder)
            above = () if place is None else place.above
            call, where = move_call(message, folder, asked_by, above), destinations[folder]
        case ArchiveMany():
            place, call, where = None, archive_call(message, asked_by), "Archive"
        case DeleteMany():
            place, call, where = None, delete_call(message, asked_by), "Deleted Items"
    effect = effect_of(call.command)
    if place is not None:
        effect = effect_after_read(replace(call, read=place.answers), effect)
    return Line(call, effect, f"moved to {where}", f"in {where}")


def _group_needed(lines: tuple[Line, ...], gated: Gated, group_from: int) -> bool:
    """R-93 and R-207 as `group-approval.md`, Data, "The count", sets them: the items are the
    distinct IDs of the lines' items, leaving out lines changed only as a step and deletions for
    good; the group is needed where they pass the number, where two or more lines are gated, or
    where any line asks him."""
    counted = {
        item.item
        for line in lines
        if not line.step_only and line.effect is not Effect.DELETING_FOR_GOOD
        for item in line.call.items
    }
    gated_lines = sum(1 for line in lines if line.asks_him or gated(line))
    return (
        len(counted) > group_from
        or gated_lines >= 2
        or any(line.asks_him for line in lines)
    )


def _carry_out(
    steps: FilingSteps,
    parts: tuple[Filing, ...],
    lines: tuple[Line, ...],
    needed: bool,
    already_deleted: int,
    asked_by: Asker,
) -> Filed:
    """Order of steps A: the run begins, the group is put to him where it is needed, and otherwise
    each line goes through the run. The work reports the run itself, except one handed to its group,
    which `Runs` ends once he answers."""
    run = steps.start_run(asked_by)
    ending = _Ending(run.id, asked_by)
    to_submit = lines
    if needed:
        try:
            answer = steps.confirm_group(lines, Scope(parts), (), run.id, None)
        except PromptNotBuilt as error:
            ending.not_reached_all(lines, error)
            steps.report_run(ending.end())
            return NotFiled(NOT_SHOWN)
        set_apart = {_item(line) for line in answer.set_apart}
        if isinstance(answer, GroupWaiting):
            run.wait_for(answer)
            return GroupAsked(
                answer.number,
                len(lines),
                tuple(_item(line) for line in answer.set_apart),
                already_deleted,
            )
        for line in answer.set_apart:
            ending.not_finished.append(ItemNotFinished(_item(line), _SET_APART))
        to_submit = tuple(line for line in lines if _item(line) not in set_apart)
    for at, line in enumerate(to_submit):
        try:
            result = run.submit(line)
        except _NOT_FINISHED as error:
            if isinstance(error, SignInNeedsHim):
                ending.not_reached_all(to_submit[at:], error)
                steps.report_run(ending.end())
                raise
            ending.not_finished.append(ItemNotFinished(_item(line), type(error).__name__))
            continue
        except BaseException as error:
            # The work ends on an error not foreseen; every item not yet done is not reached, its
            # reason the error's kind (`group-runs.md`, "When a step fails").
            ending.not_reached_all(to_submit[at:], error)
            steps.report_run(ending.end())
            raise
        ending.record(line, result)
    end = ending.end()
    steps.report_run(end)
    return RunEnded(end, already_deleted)


def _item(line: Line) -> str:
    """The message a filing line moves: each filing call names exactly one."""
    return line.call.items[0].item


class _Ending:
    """What happened to each item of the run, gathered for its `RunEnd`."""

    def __init__(self, run_id: str, asked_by: Asker) -> None:
        self.run_id = run_id
        self.asked_by = asked_by
        self.done: list[ItemDone] = []
        self.waiting: list[ItemWaiting] = []
        self.not_finished: list[ItemNotFinished] = []
        self.not_reached: list[ItemNotFinished] = []

    def record(self, line: Line, result: Result) -> None:
        match result:
            case Done():
                self.done.append(ItemDone(_item(line), line.counted_as))
            case AlreadyDone():
                self.done.append(ItemDone(_item(line), None))
            case Waiting(prompt=prompt):
                self.waiting.append(ItemWaiting(_item(line), prompt))

    def not_reached_all(self, lines: Iterable[Line], error: BaseException) -> None:
        reason = type(error).__name__
        self.not_reached.extend(ItemNotFinished(_item(line), reason) for line in lines)

    def end(self) -> RunEnd:
        return RunEnd(
            self.run_id,
            self.asked_by,
            done=tuple(self.done),
            waiting=tuple(self.waiting),
            not_finished=tuple(self.not_finished),
            not_reached=tuple(self.not_reached),
        )
