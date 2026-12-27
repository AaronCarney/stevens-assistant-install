"""What a chat session is told of a held call it asked for once the call has ended, given to its model
by the chat's hook at his next prompt (Stevens project, `docs/design/claude-code-edge.md`, the chat's
hook; `docs/design/requests.md`, `tell_him`). Without it the session knows only that the call was
waiting, and tells him so after he has approved it (rehearsal run 3, item 2).
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable

from stevens_assistant.calls import Call, Command, Effect
from stevens_assistant.requests import (
    WENT,
    AlreadyDone,
    Answer,
    Done,
    MayHaveHappened,
    NotDone,
    Waiting,
)


class SessionNews:
    """Made once, at the core's start, and fed beside the notice that tells him (`Telling.held_ended`).
    News is kept only for a session he types in, since only his prompt takes it, and each session
    keeps its latest `AT_MOST`. Its words are for the model, of him in the third person, and name the
    prepared entry or the effect and the reason, never what the mail holds. `effect_of` is the write
    module's, which the core hands in, since this rank may not import it."""

    AT_MOST = 20

    def __init__(
        self, *, he_types_in: Callable[[str], bool], effect_of: Callable[[Command], Effect]
    ) -> None:
        self._he_types_in = he_types_in
        self._effect_of = effect_of
        self._lock = threading.Lock()
        self._kept: dict[str, deque[str]] = {}

    def held_ended(self, call: Call, answer: Answer) -> None:
        session = call.asked_by.session
        words = self._words(call, answer)
        if session is None or not self._he_types_in(session):
            return
        with self._lock:
            self._kept.setdefault(session, deque(maxlen=self.AT_MOST)).append(words)

    def take(self, session: str) -> str | None:
        """The session's news, once; None where it has none."""
        with self._lock:
            kept = self._kept.pop(session, None)
        if not kept:
            return None
        told = " ".join(kept)
        return f"Since his last message: {told[0].lower()}{told[1:]}"

    def _words(self, call: Call, answer: Answer) -> str:
        match answer:
            case Done() | AlreadyDone():
                ended = "is done."
            case NotDone(reason=reason):
                ended = f"was not done: {reason.value}."
            # `requests` found its copy in Sent Items, and tells him so; only the fixed start is
            # read, since the rest of an answer's text may carry a route's words.
            case MayHaveHappened(text=text) if text.startswith(WENT):
                ended = "went: his Sent Items holds its copy."
            case MayHaveHappened():
                ended = "may have been done, and was not tried again; his Outlook shows whether it was."
            # R-125: a held call that changed after his approval is put to him again.
            case Waiting(prompt=prompt, changed=True):
                ended = (
                    "has changed since he approved it, and waits for his approval again at"
                    f" prompt {prompt}."
                )
            case Waiting(prompt=prompt):
                ended = f"waits for his approval again at prompt {prompt}."
        if call.prepared is not None:
            return f"The send of draft {call.prepared} in his prepared work, which he approved, {ended}"
        return f"The action he approved ({self._effect_of(call.command).value}) {ended}"
