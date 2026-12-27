"""softeria's route (Stevens project, `docs/areas/assistant/design/route-softeria.md`): one server
process, called as an MCP client over stdio, one call at a time, its failures mapped into the
product's errors, and any plain key file it fell back to deleted. No retry is added here, so no write passes two retry layers.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from stevens_assistant.m365.config import ProgramCommand, SignInProcess
from stevens_assistant.m365.errors import (
    M365Error,
    NoPermission,
    NotFoundOrInvalid,
    OutcomeUnknown,
    ProgramFailed,
    SignIn,
    SignInMayBeUndone,
    Throttled,
)
from stevens_assistant.m365.signins import SignIns

# The MCP SDK and anyio take most of a second to import, so what uses them imports them: a module
# that only names this route, as most tests do, does not pay for them.
if TYPE_CHECKING:
    from anyio.from_thread import BlockingPortal
    from mcp import Client
    from mcp_types import CallToolResult

# In seconds. Longer than softeria's own four tries of a request at 100 s each and the waits of up
# to 60 s between them.
CALL_TIME_LIMIT = 600.0

# In seconds, for a server to start.
START_TIME_LIMIT = 60.0

# In seconds, for an idle server to show that it still answers.
PING_TIME_LIMIT = 5.0

_LOG_DIR = "MS365_MCP_LOG_DIR"
_LOG_FILE = "mcp-server.log"
# The start of the name of each server's log folder under softeria's log folder (`_new_log_folder`).
_SERVER_FOLDER = "server-"
# How many of the highest-numbered log folders are always kept, and how long since its last write
# a folder outside them waits before it is deleted (`_prune_log_folders`).
_FOLDERS_KEPT = 5
_FOLDER_IDLE = 86400.0
_TOKEN_CACHE = "MS365_MCP_TOKEN_CACHE_PATH"
_SELECTED_ACCOUNT = "MS365_MCP_SELECTED_ACCOUNT_PATH"
# What a sign-in's file is renamed to while his sign-in runs (`_set_aside`).
_ASIDE = ".before-sign-in"

# The key to its token cache, which softeria writes beside the cache where Credential Manager fails.
_KEY_FILE = ".cache-key"

# softeria's log lines. They alone tell what a failed write did and why a sign-in failed.
_CHANGING_REQUEST = re.compile(r"\[GRAPH CLIENT\] Request (?!GET|HEAD|OPTIONS)[A-Z]+ ")
_SENT_AGAIN_UNSURE = re.compile(r"Graph retry \d+/\d+ after (?!HTTP (?:429|503)\b)")
_SIGN_IN_FAILED = re.compile(r"Silent token acquisition failed: (?P<reason>.+?) \(correlationId")
_NOT_STARTED = re.compile(r"Startup error: (?P<reason>.+)")

# What he is told where the link to the server broke during a call. It is true of a read as of a
# write, and of an `OSError` as of the rest, whose own text may name where the program is.
_BROKEN_LINK = "the link to softeria's server broke during the call, so the server was stopped"

# What the log and the caller are told where a server may still run after its stop, because it
# can undo what the route did after the stop (reviewer's review of E4.3's round 5, item 4).
_KEY_MAY_RETURN = (
    "softeria's server did not stop after it left its key in a plain file, so it may write the"
    " file again after its delete"
)
_SIGN_IN_MAY_BE_UNDONE = (
    "softeria signed in, but its earlier server did not stop and may still write its old sign-in"
    " over the new one"
)
# Where `stop_sign_in` ended his sign-in, because he started it again.
_SIGN_IN_STOPPED = "softeria's sign-in was stopped, because he started it again"

# What the log is told where the system refuses the look for a key file (`_delete_key_files`).
_KEYS_NOT_LOOKED_FOR = "softeria's key files could not be looked for, so its server was stopped"
# What he is told where that look is refused after his sign-in, when a key may be left in plain.
_KEYS_NOT_LOOKED_FOR_AT_SIGN_IN = (
    "softeria's sign-in did not finish: its key files could not be looked for; sign in again"
)

# Answers given before any request to Graph, so the change was not made.
_NOT_AVAILABLE = "is not available in this server configuration"
_NOT_ALLOWED = "is not allowed"
_NOT_VALID = "Input validation error:"
_NO_SIGN_IN = "No accounts found"
_NO_TOKEN = "Failed to acquire token for account"
_BREAKER = "circuit breaker is open"

# Why softeria could not renew its sign-in, where he need not sign in again.
_PASSING = {
    "endpoints_resolution_error",
    "network_error",
    "no_network_connectivity",
    "openid_config_error",
    "post_request_failed",
    "server_error",
    "temporarily_unavailable",
}

_log = logging.getLogger(__name__)


def _stream_errors() -> tuple[type[Exception], ...]:
    """What anyio's streams raise where the other end is gone. They carry no text."""
    import anyio

    return (anyio.ClosedResourceError, anyio.BrokenResourceError, anyio.EndOfStream)


def _program_errors() -> tuple[type[Exception], ...]:
    """What the program, the SDK's link to it or the portal raise where the server fails or the
    link to it breaks: the client's own errors, anyio's stream errors, the portal's `RuntimeError`
    once its loop has ended, and a pipe the system refuses. The start, a call and a stop judge a
    failure by these through `_holds_only`, so that a fault in code, or a group that holds one, is
    raised as itself (meta's review of E4.3's third fix round, item 5; reviewer's review of its
    round 5, item 8)."""
    from mcp.shared.exceptions import MCPError

    return (MCPError, *_stream_errors(), RuntimeError, OSError)


def _holds_only(failure: BaseException, kinds: tuple[type[BaseException], ...]) -> bool:
    """Whether `failure`, and each failure inside the groups it is wrapped in, is one of `kinds`.
    A `RuntimeError` counts only as itself, not as a `RecursionError` or a `NotImplementedError`,
    which are faults in code (meta's review of E4.3's third fix round, item 5)."""
    # Read before the check, as `_innermost` reads it, because a group narrowed by the check has a
    # type that holds no kind for what is inside it.
    held: tuple[BaseException, ...] = getattr(failure, "exceptions", ())
    if isinstance(failure, BaseExceptionGroup):
        return all(_holds_only(inner, kinds) for inner in held)
    if isinstance(failure, RuntimeError) and type(failure) is not RuntimeError:
        return False
    return isinstance(failure, kinds)


class Softeria:
    """Made once, at the core's start; the server starts at the first call. The core calls `close`
    as it ends."""

    def __init__(
        self, program: ProgramCommand, signins: SignIns, time_limit: float = CALL_TIME_LIMIT
    ) -> None:
        for name in (_LOG_DIR, _TOKEN_CACHE):
            if name not in program.extra_env:
                raise ValueError(f"softeria's program entry must set {name}")
        self._program = program
        self._state = Path(program.extra_env[_TOKEN_CACHE]).parent
        # The files his sign-in writes. softeria will not overwrite one that no key it holds opens,
        # as after its key in Credential Manager is deleted, so they are set aside first (wave 39).
        self._sign_in_files = [
            Path(program.extra_env[name])
            for name in (_TOKEN_CACHE, _SELECTED_ACCOUNT)
            if name in program.extra_env
        ]
        self._logs = Path(program.extra_env[_LOG_DIR])
        # The log of the server running or last started. No server reads this first one, because
        # the first server takes a folder of its own (`_running`).
        self._log = _Log(self._logs / _LOG_FILE)
        self._signins = signins
        self._time_limit = time_limit
        self._turn = threading.Lock()
        self._signing_in = SignInProcess()
        self._server: _Server | None = None
        # Whether a server may still run that the route does not hold, so that the next one
        # started must log apart from it (`_running`): one let go by this process (`_stop`), or,
        # before this process's first server, one an earlier process of ours let go.
        self._stray = True
        # Whether this process has let go a server that may still run, at a stop that was not
        # clean or a start that failed. Nothing in the process clears it, because nothing in the
        # process ends that server: the MCP SDK abandons it only after its kill, and a restart of
        # the assistant leaves it running. A sign-in made while it is set may be undone
        # (reviewer's review of E4.3's round 7, item 1). It is apart from `_stray`, which a
        # server's clean start clears, because it says only where the next server logs.
        self._let_go = False

    def call(
        self, tool: str, arguments: Mapping[str, object], *, changes: bool, unasked: bool
    ) -> str:
        """Calls `tool` by its name and returns the text of its answer. Raises one of the product's
        errors. `changes` says whether the call changes anything, because only then can its outcome
        be unknown; `unasked`, whether unasked work makes it."""
        with self._turn:
            self._signins.check(SignIn.SOFTERIA)
            answer = self._ask(tool, arguments)
            error = _error(answer, changes=changes)
            left_a_key = self._delete_key_files()
            needs_him = left_a_key or isinstance(error, _NeedsHim)
            if needs_him:
                self._signins.mark(SignIn.SOFTERIA)
        if needs_him:
            # Only a sign-in error's own text tells the request; otherwise he is told directly.
            tells_the_request = isinstance(error, _NeedsHim) and not unasked
            found = self._signins.found(SignIn.SOFTERIA, unasked=not tells_the_request)
            if isinstance(error, _NeedsHim):
                raise found
        if error is not None:
            raise error
        return answer.text

    def sign_in(self) -> None:
        """Runs softeria's own browser sign-in, which he finishes, with the server stopped, because
        each process keeps its own copy of the sign-in and the last to write it wins. Where a
        server this process let go may still run, whether at this sign-in's own stop or at any
        earlier stop that was not clean or start that failed, the sign-in still runs, but is not
        told done and leaves any mark on, because that server may write its old sign-in over the
        new one (reviewer's review of E4.3's round 5, item 4, and its round 7, item 1): it raises
        `SignInMayBeUndone`, so that he can be told he signed in (its round 6, item 2). A server
        whose start fails after the sign-in started from the new sign-in, so it counts only for
        later sign-ins. Where `stop_sign_in` stops it before it ends, it fails, the mark left on."""
        with self._signing_in.running(), self._turn:
            was_running = self._server is not None
            self._stop()
            stopped = not self._let_go
            aside = _set_aside(self._sign_in_files)
            failure = _SIGN_IN_STOPPED if self._signing_in.stopped else self._run_sign_in()
            _settle(aside, signed_in=failure is None)
            left_a_key = self._delete_key_files()
            if left_a_key is not False:
                # A key left in a plain file, or a look the system refused, which may hide one: no
                # server is started on the sign-in (reviewer's review of E4.3's round 8, low 1).
                self._signins.mark(SignIn.SOFTERIA)
            elif was_running:
                with contextlib.suppress(_DidNotStart):  # The next call tries again, and says why.
                    self._running()
        if failure is not None:
            raise ProgramFailed(failure)
        if left_a_key is None:
            raise ProgramFailed(_KEYS_NOT_LOOKED_FOR_AT_SIGN_IN)
        if left_a_key:
            # The sign-in is lost with its key, so it is not told as signed in; but where the
            # earlier server may still run, the text says so too (reviewer's review of E4.3's round
            # 6, item 4).
            not_kept = "softeria could not keep its sign-in's key in Credential Manager"
            raise ProgramFailed(not_kept if stopped else f"{not_kept}; {_SIGN_IN_MAY_BE_UNDONE}")
        if not stopped:
            raise SignInMayBeUndone(_SIGN_IN_MAY_BE_UNDONE)
        self._signins.renewed(SignIn.SOFTERIA)

    def stop_sign_in(self) -> bool:
        """Stops the browser sign-in running, if any, because he started it again: softeria cannot
        tell that he closed its page and would wait out the route's time limit. Answers whether
        one was running, so that a stop asked before it started is asked again."""
        return self._signing_in.stop()

    def close(self) -> None:
        """Stops the server; a later call starts another."""
        with self._turn:
            self._stop()

    def _ask(self, tool: str, arguments: Mapping[str, object]) -> _Answer:
        from mcp.shared.exceptions import ConnectionClosedError, MCPError, RequestTimeoutError
        from mcp_types import INVALID_PARAMS

        try:
            server = self._running()
        except _DidNotStart as failure:
            return _Answer(str(failure), failed=True, sent=False)
        try:
            before = self._log.size()
        except OSError as refused:
            # Told as the link breaking, the server stopped, as for an `OSError` from the link
            # itself; the call was not given to the server, so a write is not unknown (reviewer's
            # review of E4.3's round 7, item 3).
            _log.warning(
                "softeria's log could not be read before the call %s", tool, exc_info=refused
            )
            self._stop()
            return _Answer(_BROKEN_LINK, failed=True, sent=False)
        try:
            result = server.call(tool, arguments, self._time_limit)
        except (ConnectionClosedError, RequestTimeoutError) as lost:
            timed_out = isinstance(lost, RequestTimeoutError)
            return self._lost(
                "softeria's server was stopped at the call's time limit"
                if timed_out
                else "softeria's server ended during the call",
                before,
            )
        except MCPError as refusal:
            logged = self._logged(before)
            if logged is None:
                return self._log_unread()
            return _Answer(
                refusal.message,
                failed=True,
                log=logged,
                not_valid=refusal.code == INVALID_PARAMS,
            )
        except Exception as broken:
            # A fault in code, as a group that holds one, is raised as itself, so that he is not
            # told the link broke (reviewer's review of E4.3's round 5, item 8).
            if not _holds_only(broken, _program_errors()):
                raise
            _log.warning(
                "the link to softeria's server broke during the call %s", tool, exc_info=broken
            )
            return self._lost(_BROKEN_LINK, before)
        text = "\n".join(block.text for block in result.content if block.type == "text")
        if not result.is_error:
            return _Answer(text)
        status = (result.meta or {}).get("http_status")
        logged = self._logged(before)
        if logged is None:
            return self._log_unread()
        return _Answer(
            _error_text(text),
            failed=True,
            status=status if isinstance(status, int) else None,
            log=logged,
            not_valid=text.startswith(_NOT_VALID),
        )

    def _logged(self, before: int) -> str | None:
        """What the server logged since the log had `before` bytes, or None where the system
        refuses the read, which is logged (reviewer's review of E4.3's round 7, item 3)."""
        try:
            return self._log.since(before)
        except OSError as refused:
            _log.warning("softeria's log could not be read", exc_info=refused)
            return None

    def _log_unread(self) -> _Answer:
        """A failed call whose log cannot be read, told as the link breaking: the server is
        stopped, and with no log to tell what it sent, a write is unknown (reviewer's review of
        E4.3's round 7, item 3)."""
        self._stop()
        return _Answer(_BROKEN_LINK, failed=True)

    def _lost(self, text: str, before: int) -> _Answer:
        """A call whose server ended, hung or lost its link. The server is stopped before its log
        is read, because until then it may still send the change (route-softeria rule 4). Where it
        did not stop cleanly, it may still be running, so its log is not read at all and a write
        is unknown (meta's review of E4.3's second fix round, fault B). The next call starts a
        fresh server."""
        if not self._stop():
            return _Answer(text, failed=True, stopped=False)
        # A log the system refuses to give tells nothing, so a write is unknown (reviewer's review
        # of E4.3's round 7, item 3).
        return _Answer(text, failed=True, log=self._logged(before) or "")

    def _running(self) -> _Server:
        """The server, replaced where it ended or hung since the last call, so that no write is sent
        to a dead one and then called unknown.

        The first server of this process, and one started after a server was let go while it may
        still run (`_stop`), logs in a new folder (`_new_log_folder`), so that no other server's
        lines are ever read as its own: they could fill an empty log, or show no changing request
        where the new one sent one. A server that outlived an earlier process of ours may still
        write that process's log, so the first server does not reuse it (meta's review of E4.3's
        third fix round, item 2; reviewer's review of its round 5, item 3). So does one started
        after a start that failed, and the mark is taken off only once a start succeeds (its round
        6, item 1)."""
        if self._server is not None and not self._server.answers():
            self._stop()
        if self._server is None:
            if self._stray:
                try:
                    folder = _new_log_folder(self._logs)
                except OSError as refused:
                    # The mark stays on, so the next start tries for a new folder again (reviewer's
                    # review of E4.3's round 6, item 1).
                    why = f"its log folder could not be made: {refused}"
                    raise _DidNotStart(f"softeria's server did not start: {why}") from refused
                self._log = _Log(folder / _LOG_FILE)
            program = ProgramCommand(
                self._program.argv,
                {**self._program.extra_env, _LOG_DIR: str(self._log.path.parent)},
            )
            try:
                before = self._log.size()
            except OSError as refused:
                # Before any server runs, so the start failed (reviewer's review of E4.3's round
                # 7, item 3).
                why = f"its log could not be read: {refused}"
                raise _DidNotStart(f"softeria's server did not start: {why}") from refused
            # Marked until the start succeeds, because a server from a start that fails in any way
            # may outlive its kill and still write its log, so the next server logs apart from it
            # (reviewer's review of E4.3's round 6, item 1). It may also write its sign-in over a
            # later one, so it is let go for good (its round 7, item 1).
            self._stray = True
            started = False
            try:
                self._server = _Server(program)
                started = True
            except Exception as failure:
                # A start that fails in the program, the SDK's link to it or the portal is the
                # program's failure, never an error raised raw. A fault in code, as a group that
                # holds one, is raised as itself, so that he is not told softeria failed (meta's
                # review of E4.3's third fix round, item 5); a stop of the process or of the task
                # is no `Exception`, so it passes.
                if not _holds_only(failure, _program_errors()):
                    raise
                # A log the system refuses to give does not replace the failed start (reviewer's
                # review of E4.3's round 7, item 3).
                logged = _NOT_STARTED.search(self._logged(before) or "")
                reason = logged["reason"].strip() if logged else _innermost(failure)
                raise _DidNotStart(f"softeria's server did not start: {reason}") from failure
            finally:
                if not started:
                    self._let_go = True
            self._stray = False
        return self._server

    def _run_sign_in(self) -> str | None:
        """Why the sign-in failed, or None where it succeeded. The program is handed to
        `_signing_in` once it starts, so that `stop_sign_in` can end it."""
        pipe = subprocess.PIPE
        try:
            process = subprocess.Popen(
                [*self._program.argv, "--login", "--auth-browser"],
                env=_environment(self._program),
                stdin=subprocess.DEVNULL,
                stdout=pipe,
                stderr=pipe,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as failure:
            return f"softeria's sign-in did not start: {failure}"
        with process:
            self._signing_in.started(process)
            try:
                output, errors = process.communicate(timeout=self._time_limit)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()  # As `subprocess.run` does, so that its pipes are drained.
                return "softeria's sign-in was stopped at its time limit"
            except BaseException:
                process.kill()
                raise
        if process.returncode != 0:
            if self._signing_in.stopped:
                return _SIGN_IN_STOPPED
            said = errors.decode("utf-8", errors="replace").strip()
            return said or f"softeria's sign-in ended with exit code {process.returncode}"
        # It exits with 0 even where the sign-in does not work; its last line tells.
        try:
            answer: Any = json.loads(output.splitlines()[-1])
            return None if answer["success"] is True else str(answer["message"])
        except (IndexError, KeyError, TypeError, ValueError):
            return "softeria's sign-in gave no answer"

    def _delete_key_files(self) -> bool | None:
        """Whether softeria left its key in a plain file, or a part-written one beside it. The
        server is then stopped, because it would write the key again, and because the sign-in it
        holds in memory would let a renewal take the mark off.

        Where the system refuses the look, whether a key was left cannot be told: as at a broken
        link, the server is stopped, the refusal logged and None returned. A call's answer stands,
        because a change that was made must not look undone; the next call looks again (reviewer's
        review of E4.3's round 7, item 3). A sign-in is not told done (`sign_in`)."""
        key = self._state / _KEY_FILE
        try:
            found = (key, *self._state.glob(f".{_KEY_FILE}.*.tmp"))
            left = [path for path in found if path.exists()]
        except OSError as refused:
            _log.warning(_KEYS_NOT_LOOKED_FOR, exc_info=refused)
            self._stop()
            return None
        if not left:
            return False
        try:
            stopped = self._stop()
        except BaseException:
            # A fault the stop raises is let out only after the file is deleted and the sign-in
            # marked, which the caller would otherwise do (reviewer's review of E4.3's round 6,
            # item 5).
            _unlink(left)
            self._signins.mark(SignIn.SOFTERIA)
            raise
        if not stopped:
            # A server that may still run can write the file again after the delete below, so
            # the delete is not taken as final (reviewer's review of E4.3's round 5, item 4).
            _log.warning(_KEY_MAY_RETURN)
        _unlink(left)
        return True

    def _stop(self) -> bool:
        """Whether the server's process is known to have ended, or none was running. One that may
        still run is let go, and the next server started logs apart from it (`_running`)."""
        server, self._server = self._server, None
        if server is None:
            return True
        # Marked before the stop, so that a stop that raises anything leaves the mark (reviewer's
        # review of E4.3's round 5, item 2).
        self._stray = True
        ended = False
        try:
            ended = server.stop()
        except Exception as broken:
            # A fault in code, as a group that holds one, is raised as itself (item 8 of the same
            # review), the server let go.
            if not _holds_only(broken, _program_errors()):
                raise
            # A server whose link broke can fail to close as well. It is let go, so the call
            # that stopped it is still told, and the next call starts a fresh one.
            _log.warning("softeria's server did not stop cleanly", exc_info=broken)
        finally:
            # A stop that returns False or raises anything lets the server go for good
            # (reviewer's review of E4.3's round 7, item 1).
            if not ended:
                self._let_go = True
        if ended:
            self._stray = False
        return ended


def _set_aside(files: list[Path]) -> list[Path]:
    """Renames each of `files` that is there to its name with `_ASIDE` added, and returns the
    files set aside. One it cannot rename is left in place, and the sign-in runs as before. Where
    a file is missing but its copy is there, as a process killed during a sign-in leaves it, the
    copy counts as set aside, so that `_settle` deletes or restores it (reviewer's review of
    `lane-e/softeria-stale-cache`, low 1)."""
    aside: list[Path] = []
    for file in files:
        copy = file.with_name(file.name + _ASIDE)
        try:
            file.replace(copy)
        except FileNotFoundError:
            with contextlib.suppress(OSError):  # A copy that cannot be looked for is left.
                if copy.exists():
                    aside.append(file)
            continue
        except OSError:
            _log.warning("softeria's file %s could not be set aside for the sign-in", file.name)
            continue
        aside.append(file)
    return aside


def _settle(aside: list[Path], *, signed_in: bool) -> None:
    """Deletes the earlier copies of `aside` after a sign-in that worked. After one that failed,
    puts each back where the sign-in wrote no new file, so that a closed browser page does not lose
    an earlier sign-in that may still work. A copy that cannot be put back stays beside it."""
    for file in aside:
        earlier = file.with_name(file.name + _ASIDE)
        try:
            if signed_in or file.exists():
                earlier.unlink()
            else:
                earlier.replace(file)
        except OSError:
            _log.warning("softeria's earlier file %s could not be settled", file.name)


def _unlink(paths: list[Path]) -> None:
    """Deletes each of `paths` that it can. One it cannot is deleted by the next call, and the mark
    stands meanwhile."""
    for path in paths:
        with contextlib.suppress(OSError):
            path.unlink()


def _new_log_folder(logs: Path) -> Path:
    """Makes and returns a log folder under `logs` that did not exist before, `server-<n>`, its
    number one past the highest there, so that no number is used again, whether by this process
    or another. Where another process makes the same folder first, the next number is taken."""
    logs.mkdir(parents=True, exist_ok=True)
    taken = [
        int(found.name.removeprefix(_SERVER_FOLDER))
        for found in logs.glob(f"{_SERVER_FOLDER}*")
        if found.name.removeprefix(_SERVER_FOLDER).isdecimal()
    ]
    number = max(taken, default=0)
    while True:
        number += 1
        folder = logs / f"{_SERVER_FOLDER}{number}"
        try:
            folder.mkdir()
        except FileExistsError:
            continue
        _prune_log_folders(logs)
        return folder


def _prune_log_folders(logs: Path) -> None:
    """Deletes each `server-<n>` folder under `logs` outside the `_FOLDERS_KEPT` numbered highest
    that nothing has written for `_FOLDER_IDLE` seconds, because the folders grow without bound, up
    to about 100 MB each, and a failed start leaves an empty one (reviewer's review of E4.3's round
    6, item 11, and round 7). The highest is always kept, so no number is freed for reuse. A server
    of another process, or one let go, may still write an older folder, so one written within that
    time is left; one the system will not delete, as Windows refuses a log a server holds open, is
    left and logged."""
    try:
        numbered = sorted(
            (int(found.name.removeprefix(_SERVER_FOLDER)), found)
            for found in logs.glob(f"{_SERVER_FOLDER}*")
            if found.name.removeprefix(_SERVER_FOLDER).isdecimal()
        )
        cutoff = time.time() - _FOLDER_IDLE
        idle = [
            folder
            for _, folder in numbered[:-_FOLDERS_KEPT]
            if max(
                (each.stat().st_mtime for each in (folder, *folder.rglob("*"))), default=0.0
            )
            < cutoff
        ]
    except OSError as refused:
        _log.warning("softeria's old log folders could not be looked over", exc_info=refused)
        return
    for folder in idle:
        try:
            shutil.rmtree(folder)
        except OSError:
            _log.warning(
                "an old log folder of softeria's servers could not be deleted: %s", folder.name
            )


class _Server:
    """softeria's running process and the MCP client that talks to it, on an event loop in a thread
    of its own."""

    def __init__(self, program: ProgramCommand) -> None:
        from anyio.from_thread import start_blocking_portal
        from mcp import Client, StdioServerParameters
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(
            command=program.argv[0],
            args=list(program.argv[1:]),
            env=_environment(program),
        )
        with contextlib.ExitStack() as opened:
            # softeria writes a line to standard error at every call; its log file holds the rest.
            sink = opened.enter_context(open(os.devnull, "w", encoding="utf-8"))
            self._portal: BlockingPortal = opened.enter_context(start_blocking_portal())
            client = Client(
                stdio_client(params, errlog=sink),
                mode="legacy",
                read_timeout_seconds=START_TIME_LIMIT,
                validate_tool_results=False,
            )
            self._client: Client = opened.enter_context(
                self._portal.wrap_async_context_manager(client)
            )
            self._abandoned = _Abandoned(self._portal.call(threading.get_ident))
            self._opened = opened.pop_all()
        _SDK_LOG.addHandler(self._abandoned)

    def answers(self) -> bool:
        """Whether it answers a ping."""
        from mcp.shared.exceptions import MCPError

        try:
            self._portal.call(self._ping)
        except Exception as failure:
            if _holds_only(failure, (MCPError, TimeoutError, *_stream_errors())):
                # A server that hung, ended or lost its link, which is what the ping is there to
                # find; a group is judged by all it holds.
                return False
            if not _holds_only(failure, _program_errors()):
                # A fault in code, as a group that holds one, is raised as itself, as at the start,
                # a call and a stop (reviewer's review of E4.3's round 6, item 3).
                raise
            # A `RuntimeError` or an `OSError` may still be a fault in the ping itself, which would
            # replace the server before every call, so it is logged (meta's review of E4.3's
            # second fix round, fault F, and of its third, item 6).
            _log.warning("softeria's server did not answer its ping", exc_info=failure)
            return False
        return True

    async def _ping(self) -> None:
        import anyio

        with anyio.fail_after(PING_TIME_LIMIT):
            await self._client.session.send_ping()

    def call(self, tool: str, arguments: Mapping[str, object], limit: float) -> CallToolResult:
        return self._portal.call(
            partial(self._client.call_tool, tool, dict(arguments), read_timeout_seconds=limit)
        )

    def stop(self) -> bool:
        """Stops it, and says whether its process is known to have ended. The MCP SDK kills a
        process that does not end once its input closes, and one that outlives the kill it logs
        as abandoned and lets go, returning normally: that server may still send a change (meta's
        review of E4.3's third fix round, item 1). Where the SDK's log is turned off, so that its
        word cannot be heard, the process is not taken to have ended."""
        heard = _SDK_LOG.isEnabledFor(logging.WARNING) and not _SDK_LOG.disabled
        try:
            self._opened.close()
        finally:
            _SDK_LOG.removeHandler(self._abandoned)
        return heard and not self._abandoned.seen


_SDK_LOG = logging.getLogger("mcp.client.stdio")
"""The MCP SDK's logger for the server processes it starts."""


class _Abandoned(logging.Handler):
    """Hears the MCP SDK say it abandoned a server process that outlived its kill, on the event
    loop of one server's own thread, so that no other server's stop is taken for it."""

    _SAID = "is still alive after the kill escalation"

    def __init__(self, thread: int) -> None:
        super().__init__(logging.WARNING)
        self._thread = thread
        self.seen = False

    def emit(self, record: logging.LogRecord) -> None:
        if record.thread == self._thread and self._SAID in record.getMessage():
            self.seen = True


class _DidNotStart(Exception):
    """Why the server did not start. It never leaves this module."""


class _Log:
    """softeria's log file. It is opened only to be read, because softeria renames it when it is
    full, which Windows refuses while it is open."""

    def __init__(self, path: Path) -> None:
        self._path = path

    @property
    def path(self) -> Path:
        return self._path

    def size(self) -> int:
        return self._path.stat().st_size if self._path.exists() else 0

    def since(self, start: int) -> str:
        """What was logged after the log had `start` bytes."""
        if self.size() < start:  # Renamed since, and a new one begun.
            renamed = self._path.with_name(f"{self._path.name}.1")
            logged = _read(renamed, start) + _read(self._path)
        else:
            logged = _read(self._path, start)
        return logged.decode("utf-8", errors="replace")


@dataclass(frozen=True)
class _Answer:
    """What came back from one call. `status` is Graph's, where Graph answered; `log`, what softeria
    logged for the call, kept only where it failed; `sent`, whether the server was given the call;
    `stopped`, whether a server stopped because of the call stopped cleanly, so that its log can be
    trusted."""

    text: str
    failed: bool = False
    status: int | None = None
    log: str = ""
    not_valid: bool = False
    sent: bool = True
    stopped: bool = True


class _NeedsHim(Exception):
    """In place of `SignInNeedsHim`, whose message only `SignIns` can write. It never leaves this
    module, so it is not one of the product's errors."""


def _environment(program: ProgramCommand) -> dict[str, str]:
    return {**os.environ, **program.extra_env, "LOG_LEVEL": "info"}


def _error(answer: _Answer, *, changes: bool) -> M365Error | _NeedsHim | None:
    if not answer.failed:
        return None
    if answer.not_valid:
        return NotFoundOrInvalid(answer.text)
    if answer.status is None:
        if _NOT_AVAILABLE in answer.text or _NOT_ALLOWED in answer.text:
            return NoPermission(answer.text)
        if answer.text.startswith(_NO_SIGN_IN):
            return _NeedsHim()
        if answer.text.startswith(_NO_TOKEN):
            return _no_token(answer.log)
    if changes and _may_have_changed(answer):
        return OutcomeUnknown(answer.text)
    return _kind(answer)(answer.text)


def _no_token(log: str) -> M365Error | _NeedsHim:
    """softeria gives one text for every failed renewal; only its log gives the reason. Its text also
    holds his address, so the reason stands in for it."""
    failed = _SIGN_IN_FAILED.search(log)
    reason = failed["reason"] if failed else ""
    text = f"softeria's server could not renew its sign-in: {reason}"
    codes = set(reason.split(" / "))
    if "consent_required" in codes:
        return NoPermission(text)
    if codes & _PASSING:
        return ProgramFailed(text)
    return _NeedsHim()


def _kind(answer: _Answer) -> type[M365Error | _NeedsHim]:
    status = answer.status
    if status is None:
        return Throttled if _BREAKER in answer.text else ProgramFailed
    if status == 401:
        return _NeedsHim
    if status == 403:
        return NoPermission
    if status in (429, 503):
        return Throttled
    return NotFoundOrInvalid if status < 500 else ProgramFailed


def _may_have_changed(answer: _Answer) -> bool:
    """Whether a call that failed may still have made its change, or part of it."""
    if not answer.sent:
        return False
    if not answer.stopped:  # It may still send the change, so its log does not tell.
        return True
    if not answer.log:
        return True
    requests = list(_CHANGING_REQUEST.finditer(answer.log))
    if not requests:
        return False
    if len(requests) > 1:  # An earlier one may have gone through.
        return True
    first = requests[0]
    if _SENT_AGAIN_UNSURE.search(answer.log, first.end()):
        return True
    if answer.status is None:
        # softeria logs a request before it asks the breaker, which then stops it.
        return _BREAKER not in answer.text
    return answer.status >= 500 and answer.status != 503


def _error_text(text: str) -> str:
    """The message in softeria's `{"error": ...}`, or the text as it is."""
    try:
        value: Any = json.loads(text)
        return str(value["error"])
    except (ValueError, TypeError, KeyError):
        return text


def _innermost(failure: Exception) -> str:
    """The text of the first failure inside the groups the MCP client's tasks wrap it in. `_running`
    has found each failure in them the program's (`_holds_only`), so the first stands for all."""
    inner: tuple[Exception, ...] = getattr(failure, "exceptions", ())
    if inner:
        return _innermost(inner[0])
    # anyio's stream errors carry no text, so their kind stands for them.
    return str(failure) or type(failure).__name__


def _read(path: Path, start: int = 0) -> bytes:
    try:
        with path.open("rb") as file:
            file.seek(start)
            return file.read()
    except FileNotFoundError:
        return b""
