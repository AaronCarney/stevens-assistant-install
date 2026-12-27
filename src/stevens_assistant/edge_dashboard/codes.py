"""The screen's secret and the one-use codes that buy it (Stevens project,
`docs/areas/dashboard/design/dashboard-edge.md`, "Data" and "Order of steps"; dashboard R-219,
R-221).

The secret is made when `Codes` is, once at each start of the core, and held in memory alone. The
launcher asks the core for a code over its pipe; the screen exchanges it at `/open?code=` for the
secret, held in a cookie. A code is good once, within 30 seconds of its making.
"""

from __future__ import annotations

import hmac
import secrets
import threading
from collections.abc import Callable
from datetime import datetime, timedelta

from stevens_assistant.edge_dashboard.secret import new_secret

GOOD_FOR = timedelta(seconds=30)


class Codes:
    def __init__(self, clock: Callable[[], datetime]) -> None:
        self._clock = clock
        self._secret = new_secret()
        self._made: dict[str, datetime] = {}
        """Each code not yet used, with when it was made."""
        self._lock = threading.Lock()

    def new_code(self) -> str:
        code = secrets.token_urlsafe(32)
        with self._lock:
            self._forget_late(self._clock())
            self._made[code] = self._clock()
        return code

    def exchange(self, code: str) -> str | None:
        """The screen's secret for a code made within 30 seconds and not used before, else `None`.
        The code is spent either way."""
        with self._lock:
            made = self._made.pop(code, None)
        if made is None or self._clock() - made > GOOD_FOR:
            return None
        return self._secret

    def is_screens(self, secret: str) -> bool:
        return hmac.compare_digest(secret.encode(), self._secret.encode())

    def _forget_late(self, now: datetime) -> None:
        for code in [code for code, made in self._made.items() if now - made > GOOD_FOR]:
            del self._made[code]
