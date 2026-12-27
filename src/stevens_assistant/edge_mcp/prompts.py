"""What the chat's hook asks of the core: to take a prompt before any model reads it (Stevens project,
`docs/areas/approvals/design/word-matcher.md`, "Order of steps").
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from stevens_assistant.edge_mcp.news import SessionNews
from stevens_assistant.edge_mcp.pipes import Fields, Refused
from stevens_assistant.gate.words import WordMatcher
from stevens_assistant.requests import Requests

_log = logging.getLogger(__name__)


class Prompts:
    """Made once, at the core's start. `he_types_in` tells whether a session is one he types in,
    `follow` has `sessions` record the calls refused in a session's transcript, `moved_on` is told
    of a request he gave in a session's chat, which moves him away from its prompts, and `news`
    holds what the session's model is to learn of held calls it asked for that have ended."""

    def __init__(
        self,
        *,
        words: WordMatcher,
        requests: Requests,
        he_types_in: Callable[[str], bool],
        follow: Callable[[str, Path], None],
        moved_on: Callable[[str], None],
        news: SessionNews,
    ) -> None:
        self._words = words
        self._requests = requests
        self._he_types_in = he_types_in
        self._follow = follow
        self._moved_on = moved_on
        self._news = news

    def take(self, session: str, fields: Fields) -> Fields:
        """For the request `prompt`, whose text is in `text` and whose session's transcript is the file
        `transcript`. Answers whether the hook is to block the prompt and, where it is, what he is told
        in its place; a prompt that passes carries, in `context`, the session's news, which a
        blocked prompt leaves for the next."""
        if not self._he_types_in(session):
            raise Refused("It sent a prompt from a session he does not type in.")
        text, transcript = fields.get("text"), fields.get("transcript")
        if not isinstance(text, str) or not isinstance(transcript, str):
            raise Refused("It sent a prompt without its text or its transcript.")
        try:
            self._follow(session, Path(transcript))
            matched = self._words.take(text, session)
            if matched is None:
                self._moved_on(session)
                self._requests.record_words(text, session)
                news = self._news.take(session)
                return {"block": False} if news is None else {"block": False, "context": news}
        except Exception:
            # Answered, because the hook takes a connection that only ends for a lost core.
            _log.exception("a prompt could not be taken")
            # It may have been a request, so no prompt stays in front of him in this chat.
            self._moved_on(session)
            return {
                "block": True,
                "told": "Something went wrong in the assistant. What you typed may have been taken, so"
                " look at what is waiting for you before you type it again.",
            }
        return {"block": True, "told": matched.told}
