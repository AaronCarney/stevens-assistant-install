"""The core's pipe endpoints, and the check of each client before anything it sends is acted on
(Stevens project, `docs/design/claude-code-edge.md`; dashboard R-219 and R-220).

A client's first line to the relay's or the hooks' endpoint is `{"secret": ..., "session": ...}`. The
relay's then carries MCP messages, one a line. The hooks' and the launcher's take one request, a line
`{"request": <name>, ...}`, and answer it with one line. A refused client is told nothing: its
connection ends.
"""

from __future__ import annotations

import hmac
import json
import logging
import threading
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import cast

from stevens_assistant.records import NONE_NEEDED, Records, WorkEntry
from stevens_assistant.sessions.pipe import Connection, LineTooLong, Listener
from stevens_assistant.sessions.processes import SessionProcesses, is_products_python

type Fields = dict[str, object]
type Serve = Callable[[Connection], None]
"""Serves one client, whose connection `serve` closes afterwards."""

_LONGEST_HELLO = 64 * 1024

_log = logging.getLogger(__name__)


class Refused(Exception):
    """The client is refused, which ends its connection. A request's own code may raise it too. Its
    message is code's own text and holds nothing the client sent."""


class Relayed:
    """A relay's connection once its client has passed the checks."""

    def __init__(self, connection: Connection, refuse: Callable[[str], None]) -> None:
        self._connection = connection
        self._refuse = refuse

    def read_line(self) -> bytes:
        """The next MCP message, or `b""` once the connection has ended. Any other line ends it."""
        try:
            line = _line(self._connection)
            if line and _fields(line).get("jsonrpc") != "2.0":
                raise Refused("It sent the relay's endpoint something other than an MCP message.")
        except Refused as refused:
            self._refuse(str(refused))
            self._connection.close()
            return b""
        return line

    def write(self, line: bytes) -> None:
        """Raises `OSError` where the relay has gone."""
        self._connection.write(line)


class Pipes:
    """Each method makes what `serve` runs for the clients of one endpoint."""

    def __init__(
        self,
        *,
        secret: str,
        sessions: SessionProcesses,
        records: Records,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._secret = secret.encode()
        self._sessions = sessions
        self._records = records
        self._clock = clock

    def relay(self, take: Callable[[str, Relayed], None]) -> Serve:
        """`take` gets the client's session and its connection, which ends when `take` returns."""

        def each(connection: Connection) -> None:
            session = self._session(connection)
            if session is not None:
                take(session, Relayed(connection, lambda why: self._refuse("relay", connection, why)))

        return self._refusing("relay", each)

    def hooks(self, requests: Mapping[str, Callable[[str, Fields], Fields]]) -> Serve:
        """Each request gets the client's session and the request's fields."""

        def each(connection: Connection) -> None:
            session = self._session(connection)
            line = b"" if session is None else _line(connection)
            if session is not None and line:
                fields = _fields(line)
                _answer(connection, _named(requests, fields)(session, fields))

        return self._refusing("hooks", each)

    def launcher(self, requests: Mapping[str, Callable[[Fields], Fields]]) -> Serve:
        """The launcher holds no secret, so no process of a session may ask here."""

        def each(connection: Connection) -> None:
            line = _line(connection)
            if not line:
                return
            _check_python(connection)
            if self._sessions.session_of(connection.client) is not None:
                raise Refused("A process of a session asked as the launcher.")
            fields = _fields(line)
            _answer(connection, _named(requests, fields)(fields))

        return self._refusing("launcher", each)

    def _session(self, connection: Connection) -> str | None:
        """The client's session, or None where it left without a word."""
        line = _line(connection, _LONGEST_HELLO)
        if not line:
            return None
        _check_python(connection)
        session = self._sessions.session_of(connection.client)
        if session is None:
            raise Refused("It belongs to no session the core started.")
        hello = _fields(line)
        secret = hello.get("secret")
        # surrogatepass, because JSON may hold half a character, which is no reason to fail.
        given = secret.encode(errors="surrogatepass") if isinstance(secret, str) else b""
        if not hmac.compare_digest(given, self._secret):
            raise Refused("It did not present the parts' secret.")
        if hello.get("session") != session:
            raise Refused("It named a session that is not its own.")
        return session

    def _refusing(self, part: str, each: Serve) -> Serve:
        def checked(connection: Connection) -> None:
            try:
                each(connection)
            except Refused as refused:
                self._refuse(part, connection, str(refused))

        return checked

    def _refuse(self, part: str, connection: Connection, why: str) -> None:
        """Recorded only where the client belongs to a session, because only then can it be a model's
        attempt (project R-132)."""
        _log.warning("the %s endpoint refused a client: %s", part, why)
        session = self._sessions.session_of(connection.client)
        if session is not None:
            entry = WorkEntry(
                time=self._clock(),
                action=f"a connection to the {part} endpoint",
                approved_by=NONE_NEEDED,
                session=session,
            )
            self._records.add_not_done(entry, why)


def serve(listener: Listener, each: Serve) -> None:
    """Serves each client in a thread of its own, until the listener is closed. It then ends the
    connections left, such as the chat's relay, and returns once each client's thread has ended, so
    that a tool call under way is carried to its end before the core stops."""
    served: dict[threading.Thread, Connection] = {}
    while (connection := listener.accept()) is not None:
        served = {thread: left for thread, left in served.items() if thread.is_alive()}
        thread = threading.Thread(target=_serve_one, args=(connection, each), daemon=True)
        served[thread] = connection
        thread.start()
    for left in served.values():
        left.close()
    for thread in served:
        thread.join()


def _serve_one(connection: Connection, each: Serve) -> None:
    try:
        each(connection)
    except Exception:
        _log.exception("a client of a pipe could not be served")
    finally:
        connection.close()


def _check_python(connection: Connection) -> None:
    if not is_products_python(connection.client):
        raise Refused("It is not the product's Python.")


def _line(connection: Connection, limit: int | None = None) -> bytes:
    try:
        return connection.read_line() if limit is None else connection.read_line(limit)
    except LineTooLong:
        raise Refused("It sent a line longer than the endpoint takes.") from None


def _fields(line: bytes) -> Fields:
    try:
        value = json.loads(line)
    except (ValueError, RecursionError):
        value = None
    if not isinstance(value, dict):
        raise Refused("It sent a line that is no JSON object.")
    return cast(Fields, value)


def _named[Answer](requests: Mapping[str, Answer], fields: Fields) -> Answer:
    name = fields.get("request")
    if not isinstance(name, str) or name not in requests:
        raise Refused("It asked for something the endpoint does not take.")
    return requests[name]


def _answer(connection: Connection, answer: Fields) -> None:
    connection.write(json.dumps(answer).encode() + b"\n")
