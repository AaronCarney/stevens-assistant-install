"""The prompts code shows in front of him now, for the word matcher (Stevens project,
`docs/areas/approvals/design/word-matcher.md`, "Interface"; approvals R-136). The gate keeps them,
told by both edges, so that neither edge holds the other's state (Q-162).
"""

from __future__ import annotations

import threading
from collections.abc import Callable


class Shown:
    """On the dashboard, the one prompt the page shows in full; in each chat, every prompt whose text
    that chat was given since his last request there, since text that scrolled away is still in front
    of him until he gives another request, and two there leave the word to a tap (R-138). A word in
    one chat sees that chat's prompts and the dashboard's, not another chat's.

    The dashboard's page is sent each list of open prompts with a number, and reports what it shows of
    that list. The number rises each time none is set, so that a report sent before then does not
    count. A request in any chat also moves him away from the dashboard's prompt (R-136; the dashboard
    has no request box, so his request there is typed in a chat, dashboard CH-10): it sets none, and
    raises a second number, of requests, which each list carries, so that the page moves him away from
    the prompts it lists too."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._screen: int | None = None
        self._list = 0
        self._requests = 0
        self._cleared: list[Callable[[], None]] = []
        self._chats: dict[str, set[int]] = {}

    def on_screen(self, number: int | None) -> None:
        """Sets the dashboard's prompt in front of him. None, which the dashboard's edge sets at a
        change of the open prompts and as a socket opens or ends, also
        raises the list's number and calls each `on_cleared` callback."""
        with self._lock:
            self._screen = number
            if number is not None:
                return
            self._list += 1
        for callback in self._cleared:
            callback()

    def on_cleared(self, callback: Callable[[], None]) -> None:
        """`callback` is called after each time the list's number rises, on the thread that raised it,
        so it hands any work on and returns at once."""
        self._cleared.append(callback)

    def list_number(self) -> int:
        """The number a list of the open prompts is sent with, read before the list is."""
        with self._lock:
            return self._list

    def requests(self) -> int:
        """How many requests he has given in any chat, which each list carries."""
        with self._lock:
            return self._requests

    def reported(self, number: int | None, list_number: int | None) -> None:
        """The page's report: the prompt it shows in full of the list numbered `list_number`. A report
        on any list but the current one counts as none."""
        with self._lock:
            self._screen = number if list_number == self._list else None

    def in_chat(self, session: str, number: int) -> None:
        """The session's chat was given the prompt's text. "Chat" here means the waiting session in
        the dashboard's terminal panel."""
        with self._lock:
            self._chats.setdefault(session, set()).add(number)

    def moved_on(self, session: str) -> None:
        """He gave another request in the session's chat, which moves him away from its prompts and
        from the dashboard's: none is set there, the list's number rises, as does the number of
        requests, and each `on_cleared` callback is called."""
        with self._lock:
            self._chats.pop(session, None)
            self._screen = None
            self._list += 1
            self._requests += 1
        for callback in self._cleared:
            callback()

    def numbers(self, session: str | None) -> frozenset[int]:
        """The prompts in front of him for a word from the session's chat; for None, the dashboard's
        alone."""
        with self._lock:
            chat = self._chats.get(session, set()) if session is not None else set[int]()
            screen = () if self._screen is None else (self._screen,)
            return frozenset((*chat, *screen))
