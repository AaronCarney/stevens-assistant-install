"""The word matcher: the set, refusing and stop words, matched in code before any model reads them
(Stevens project, `docs/areas/approvals/design/word-matcher.md`). Thin: the stop of work comes with
the work on more than one item (E8.3). A prompt with more than one approving choice is answered
only by a tap (approvals R-138).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import Enum, auto
from typing import Protocol

from stevens_assistant.gate.approvals import ChoiceNotTaken, ChoiceNotYet, Gate, NoOpenPrompt
from stevens_assistant.gate.shown import Shown
from stevens_assistant.records import NONE_NEEDED, Records, WorkEntry
from stevens_assistant.settings import fold_words


def _under_way(items: tuple[str, ...]) -> str:
    """Names the items whose approved change his stop did not undo (E8.3 wave 4, finding 4; meta's
    wording of 2026-12-22 21:00)."""
    named = "; ".join(items)
    if len(items) == 1:
        return (
            f" You approved this before you said stop, so it was already being done: {named}."
            " The dashboard's history shows how it went."
        )
    return (
        f" You approved these before you said stop, so they were already being done: {named}."
        " The dashboard's history shows how they went."
    )


# In 0.1.0 runs are started only for the categories-on-events setting, so that is all the stop word
# stops; sorting new mail and handed-off background work go on in every case, and he is told both
# (meta's capability list of 0.1.0, fix 4, 2026-12-26).
_GOES_ON = "Sorting new mail and work you handed off keep going."

_NOT_TAKEN_BACK = (
    " Some of its approval prompts could not be taken back, so they are still open:"
    " refuse them if you do not want them carried out."
)


class Did(Enum):
    APPROVED = auto()
    REFUSED = auto()
    STOPPED = auto()
    NOTHING = auto()


@dataclass(frozen=True)
class Matched:
    did: Did
    told: str
    """What he is told the word did."""


class WordValues(Protocol):
    """What the matcher reads of core's settings reader, `settings.Current`: the three words and
    the wait after a prompt changes (approvals R-138, R-146; many-items R-98)."""

    def set_word(self) -> str: ...

    def refusing_word(self) -> str: ...

    def stop_word(self) -> str: ...

    def changed_prompt_wait(self) -> timedelta: ...


class WordMatcher:
    """`shown` holds the prompts code shows in front of him now, since one that only waits in a list,
    or one he has moved away from, is not open to the words (approvals R-136)."""

    def __init__(
        self,
        gate: Gate,
        records: Records,
        shown: Shown,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        stop: Callable[[], tuple[int, bool, tuple[str, ...]]] = lambda: (0, False, ()),
        *,
        words: WordValues,
    ) -> None:
        """`stop` stops every run in progress and returns how many it stopped, whether any of them
        could not take back its prompts, and the items already being done: `core` gives it
        `lambda: (len(s := runs.stop_all()), any(r.not_taken_back for r in s), tuple(i for r in s for i in r.under_way))` (many-items R-98;
        CH-153, since `gate` ranks below `chains`). With none stopped, he is told that nothing the
        stop word stops was running (approvals R-140). Where a prompt could not be taken back, it is still open and
        he is told so (R-212). The third value names, each as a line of text, the items whose
        approved change was already being done, which the stop did not undo (finding 4).

        `words` is core's settings reader, read at each word so that a word he changes on the
        dashboard holds at once. It has no default: whoever builds the matcher says where the words
        come from."""
        self._words = words
        self._gate = gate
        self._records = records
        self._shown = shown
        self._clock = clock
        self._stop = stop

    def take(self, text: str, session: str) -> Matched | None:
        """Does what the word sets, where `text` is one of the three and nothing else. None means that
        it is not, so that `text` is a request, which approves nothing (approvals R-134) and moves
        him away from the prompts in the chat (R-136)."""
        arrived = self._clock()
        match fold_words(text):
            case ():
                self._shown.moved_on(session)
                return None
            case said if said == fold_words(self._words.set_word()):
                word, matched = "set word", self._answer(arrived, session, approved=True)
            case said if said == fold_words(self._words.refusing_word()):
                word, matched = "refusing word", self._answer(arrived, session, approved=False)
            case said if said == fold_words(self._words.stop_word()):
                word, matched = "stop word", self._stop_work()
            case _:
                self._shown.moved_on(session)
                return None
        if matched.did is Did.NOTHING:
            entry = WorkEntry(arrived, word, NONE_NEEDED, session=session)
            self._records.add_not_done(entry, matched.told)
        return matched

    def _stop_work(self) -> Matched:
        stopped, not_taken_back, under_way = self._stop()
        if stopped == 0:
            return _nothing(f"Nothing was running that the stop word stops. {_GOES_ON}")
        told = "Stopped putting categories on your events."
        if under_way:
            told += _under_way(under_way)
        if not_taken_back:
            told += _NOT_TAKEN_BACK
        return Matched(Did.STOPPED, f"{told} {_GOES_ON}")

    def _answer(self, arrived: datetime, session: str, *, approved: bool) -> Matched:
        shown = self._shown.numbers(session)
        prompts = [prompt for prompt in self._gate.open_prompts() if prompt.number in shown]
        if not prompts:
            return _nothing("No approval prompt is open, so nothing was approved or refused.")
        if len(prompts) > 1:
            return _nothing("More than one approval prompt is open. Please tap the one you mean.")
        prompt = prompts[0]
        if len(prompt.prompt.choices) > 1:
            return _nothing(
                "This approval prompt offers more than one choice. Please tap the one you mean."
            )
        if arrived - prompt.changed_at < self._words.changed_prompt_wait():
            return _nothing("The approval prompt has only just opened or changed. Please tap it.")
        try:
            self._gate.answer(prompt.number, approved=approved)
        except NoOpenPrompt:
            return _nothing("The approval prompt was answered or changed just now. Please tap it.")
        except ChoiceNotYet:
            # Only this raise keeps the set word from approving R-158's lone deletion for good. Before
            # E4.4 removes it, the matcher must check `set-word-approves-delete-warning` (approvals
            # R-142, off by default) and refuse that prompt by word while it is off.
            return _nothing("This kind of approval cannot be carried out yet, so nothing was done.")
        except ChoiceNotTaken:
            return _nothing("The approval prompt changed just now. Please tap it.")
        return Matched(Did.APPROVED, "Approved.") if approved else Matched(Did.REFUSED, "Refused.")


def _nothing(told: str) -> Matched:
    return Matched(Did.NOTHING, told)
