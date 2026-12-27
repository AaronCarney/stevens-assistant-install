"""The happenings of unasked work (Stevens project, `docs/areas/assistant/areas/unasked-work/design/triggers.md`,
"Pieces"): Graph's delta query, run at the named interval through the chain `find_changes`, which
starts `new_mail` and `take_in_account` itself. No pass runs while the mail and calendar sign-in
needs him (unasked-work R-247).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import timedelta

from stevens_assistant.m365.signins import SignIn

_log = logging.getLogger(__name__)

INTERVAL_VALUE = "delta-query-interval-seconds"
"""The named value of the settings appendix that holds the interval, first default two minutes."""


class Polling:
    """Runs `find` once at once, and again each `interval` after the last run ended, until stopped. A
    run that raises is logged and the next runs at its time.

    A pass is skipped while mgraphctl's sign-in needs him. A skipped pass moves no mark, so the first
    one after the renewal reads what arrived meanwhile. Softeria's sign-in holds only the pass's
    contacts step, which `find_changes` skips while it needs him (`contacts_held`)."""

    def __init__(
        self,
        find: Callable[[], None],
        interval: timedelta,
        *,
        needs_him: Callable[[SignIn], bool] = lambda _: False,
    ) -> None:
        self._find = find
        self._needs_him = needs_him
        self._interval = interval

    def run(self, stop: threading.Event) -> None:
        """For the core's thread; returns once `stop` is set, without starting another run."""
        while not stop.is_set():
            try:
                if not self._needs_him(SignIn.MGRAPHCTL):
                    self._find()
            except Exception:
                _log.exception("the delta pass failed")
            stop.wait(self._interval.total_seconds())
