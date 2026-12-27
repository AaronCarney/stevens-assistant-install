"""mgraphctl's route (Stevens project, `docs/areas/assistant/design/route-mgraphctl.md`): one run of the
program per call and one run at a time, only the pinned version run, its failures mapped into the
product's errors, and any plain token file it fell back to deleted. No retry is added here, so no
write passes two retry layers.
"""

from __future__ import annotations

import contextlib
import os
import re
import subprocess
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from stevens_assistant.m365.config import ProgramCommand, SignInProcess
from stevens_assistant.m365.errors import (
    M365Error,
    NoPermission,
    NotFoundOrInvalid,
    NotStarted,
    OutcomeUnknown,
    ProgramFailed,
    SignIn,
    Throttled,
)
from stevens_assistant.m365.signins import SignIns

# The only mgraphctl that is run: the gate's time logic is copied from it and the error mapping
# rests on its texts. The same value as in the Stevens project's `docs/design/setup-and-updates.md`.
PINNED_VERSION = "0.6.0"

# In seconds. Longer than mgraphctl's own five tries of a request at 60 s each, and than the 300 s
# it gives him to sign in in the browser.
RUN_TIME_LIMIT = 600.0

_TOKEN_CACHE = "MGRAPHCTL_TOKEN_CACHE"

_SIGN_IN_STOPPED = "mgraphctl's sign-in was stopped, because he started it again"

# mgraphctl's log lines: a request with its answer's status, and a wait before another try. They are
# the only place it gives the status, and they hold URLs, so no log line goes into an error's text.
_ANSWERED = re.compile(r"^DEBUG (?P<method>[A-Z]+) \S+ -> (?P<status>\d{3}) ", re.MULTILINE)
_TRIED_AGAIN = re.compile(r"^DEBUG retry in \S+ after (?P<reason>\w+)", re.MULTILINE)
_ERROR = re.compile(r"^error\[(?P<code>[^\]]+)\]: (?P<message>.*)", re.MULTILINE)
# What `mgraphctl --version` prints.
_VERSION = re.compile(r"mgraphctl (?P<version>\d[\w.+-]*)")
_NOT_ITS_TEXT = re.compile(r"^(?:DEBUG |INFO |WARNING |warning: |  hint: )")

# The failures in which the request never left the PC.
_NOT_SENT = ("ConnectError", "ConnectTimeout", "PoolTimeout")
_READS = ("GET", "HEAD", "OPTIONS")


class Mgraphctl:
    """Made once, at the core's start."""

    def __init__(
        self, program: ProgramCommand, signins: SignIns, time_limit: float = RUN_TIME_LIMIT
    ) -> None:
        if _TOKEN_CACHE not in program.extra_env:
            raise ValueError(f"mgraphctl's program entry must set {_TOKEN_CACHE}")
        self._program = program
        self._token_cache = Path(program.extra_env[_TOKEN_CACHE])
        self._signins = signins
        self._time_limit = time_limit
        self._queue = threading.Lock()
        self._version: str | None = None
        self._signing_in = SignInProcess()

    def run(
        self, args: Sequence[str], text: str | None = None, *, changes: bool, unasked: bool
    ) -> str:
        """Runs `mgraphctl <args>` and returns what it printed. Raises one of the product's errors.
        `text` is what the program reads on standard input, such as a draft's text after
        `--body-file -`, because Windows caps a command line near 32,767 characters.
        `changes` says whether the call changes anything, because only then can its outcome be
        unknown; `unasked`, whether unasked work makes it."""
        with self._queue:
            self._require_pinned_version()
            self._signins.check(SignIn.MGRAPHCTL)
            ended = self._run_program(args, text)
            error = _error(ended, changes=changes)
            left_a_file = self._delete_token_files()
            needs_him = left_a_file or isinstance(error, _NeedsHim)
            if needs_him:
                self._signins.mark(SignIn.MGRAPHCTL)
        if needs_him:
            # Only a sign-in error's own text tells the request; otherwise he is told directly.
            tells_the_request = isinstance(error, _NeedsHim) and not unasked
            found = self._signins.found(SignIn.MGRAPHCTL, unasked=not tells_the_request)
            if isinstance(error, _NeedsHim):
                raise found
        if error is not None:
            raise error
        return ended.output

    def sign_in(self) -> None:
        """Runs mgraphctl's own browser sign-in, which he finishes. `--force`, because without it
        mgraphctl does nothing while it still holds a token, even one Graph refuses. Raises
        `ProgramFailed` where `stop_sign_in` stopped it before it ended, the mark left on."""
        with self._signing_in.running(), self._queue:
            self._require_pinned_version()
            if self._signing_in.stopped:
                raise ProgramFailed(_SIGN_IN_STOPPED)
            ended = self._run_program(("login", "--force"), started=self._signing_in.started)
            left_a_file = self._delete_token_files()
            if left_a_file:
                self._signins.mark(SignIn.MGRAPHCTL)
            stopped = self._signing_in.stopped
        if ended.exit_code != 0:
            # Only a run that did not end well counts as stopped: one that did signed him in.
            raise ProgramFailed(_SIGN_IN_STOPPED if stopped else ended.error_text())
        if left_a_file:
            raise ProgramFailed("mgraphctl could not keep the sign-in in Credential Manager")
        self._signins.renewed(SignIn.MGRAPHCTL)

    def stop_sign_in(self) -> bool:
        """Stops the browser sign-in running, if any, because he started it again: mgraphctl cannot
        tell that he closed its page and would wait out its 300 s. Answers whether one was
        running, so that a stop asked before it started is asked again."""
        return self._signing_in.stop()

    def _require_pinned_version(self) -> None:
        """Raises `NotStarted` where the installed mgraphctl is not the pinned one, because the
        call's run is then never started. Its version is asked for before the first run. A version
        that is read is kept; one that cannot be read, a program that will not start included,
        refuses this call only, and is asked for again on the next. The queue must be held."""
        if self._version is None:
            try:
                self._version = _version(self._run_program(("--version",)))
            except NotStarted:
                pass
        found = self._version
        if found != PINNED_VERSION:
            what = (
                "mgraphctl's version could not be read, and"
                if found is None
                else f"mgraphctl {found} is installed, but"
            )
            raise NotStarted(
                f"{what} version {PINNED_VERSION} is required. Setup installs the right one."
            )

    def _run_program(
        self,
        args: Sequence[str],
        text: str | None = None,
        *,
        started: Callable[[subprocess.Popen[bytes]], None] | None = None,
    ) -> _Ended:
        """Runs the program once, handing `started` the program once it starts. Raises `NotStarted`
        only where it fails before `Popen` has started the program, as for a command line the
        system will not take; every failure after the start ends the run as one stopped, so that a
        write's outcome is unknown, because the program may have made its change by then (meta's
        review of E4.3's second fix round, fault A)."""
        env = {
            **os.environ,
            **self._program.extra_env,
            "MGRAPHCTL_DEBUG": "1",
            "PYTHONUTF8": "1",
        }
        pipe = subprocess.PIPE
        try:
            given = b"" if text is None else text.encode("utf-8")
            process = subprocess.Popen(
                [*self._program.argv, *args],
                env=env,
                stdin=pipe,
                stdout=pipe,
                stderr=pipe,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, ValueError) as failure:
            raise NotStarted(
                f"mgraphctl could not be started, so nothing was done: {failure}"
            ) from failure
        with process:
            if started is not None:
                started(process)
            try:
                output, log = process.communicate(given, timeout=self._time_limit)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()  # As `subprocess.run` does, so that its pipes are drained.
                return _Ended(None, "", "")
            except OSError as failure:
                process.kill()
                broke_off = f"mgraphctl's run broke off after the program started: {failure}"
                return _Ended(None, "", "", broke_off)
            except BaseException:
                process.kill()
                raise
        return _Ended(process.returncode, _text(output), _text(log))

    def _delete_token_files(self) -> bool:
        """Whether the run left its token cache in a plain file, or a part-written one beside it."""
        cache = self._token_cache
        left = [path for path in (cache, *cache.parent.glob(f"{cache.name}.*.tmp")) if path.exists()]
        for path in left:
            with contextlib.suppress(OSError):  # The next run deletes it; the mark stands.
                path.unlink()
        return bool(left)


@dataclass(frozen=True)
class _Ended:
    """How a run ended; `exit_code` is None where it was stopped before its end, at its time limit
    or where the run broke off after the program started, and `stopped` then says which."""

    exit_code: int | None
    output: str
    log: str
    stopped: str = "mgraphctl was stopped at its time limit"

    def error_text(self) -> str:
        """The program's own error text, without its log lines, its hints or a traceback."""
        if self.exit_code is None:
            return self.stopped
        start = _ERROR.search(self.log)
        text = self.log[start.start() :] if start else self.log
        text = text.split("Traceback (most recent call last)")[0]
        lines = [line for line in text.splitlines() if not _NOT_ITS_TEXT.match(line)]
        return "\n".join(lines).strip() or f"mgraphctl ended with exit code {self.exit_code}"


class _NeedsHim(Exception):
    """In place of `SignInNeedsHim`, whose message only `SignIns` can write. It never leaves this
    module, so it is not one of the product's errors."""


def _version(ended: _Ended) -> str | None:
    """The version `mgraphctl --version` gave, or None where it gave none that can be read."""
    printed = _VERSION.fullmatch(ended.output.strip())
    return printed["version"] if printed and ended.exit_code == 0 else None


def _error(ended: _Ended, *, changes: bool) -> M365Error | _NeedsHim | None:
    if ended.exit_code == 0:
        return None
    error = _kind(ended, changes=changes)(ended.error_text())
    if isinstance(error, M365Error):
        error.status = _refused(ended)
    return error


def _kind(ended: _Ended, *, changes: bool) -> type[M365Error | _NeedsHim]:
    if changes and _may_have_changed(ended):
        return OutcomeUnknown
    error = _ERROR.search(ended.log)
    code = error["code"] if error else ""
    refused = _refused(ended)
    if code in ("NOT_LOGGED_IN", "UNAUTHORIZED") or refused == 401:
        return _NeedsHim
    if ended.exit_code == 3:
        return NoPermission
    if refused in (429, 503):
        return Throttled
    if ended.exit_code in (2, 4) or (refused is not None and refused < 500):
        return NotFoundOrInvalid
    return ProgramFailed


def _refused(ended: _Ended) -> int | None:
    """The status of Graph's last answer, where that answer refused the call."""
    answers = [int(answer["status"]) for answer in _ANSWERED.finditer(ended.log)]
    return answers[-1] if answers and answers[-1] >= 400 else None


def _may_have_changed(ended: _Ended) -> bool:
    """Whether a call that failed may still have made its change, or part of it."""
    if ended.exit_code is None:
        return True
    for answer in _ANSWERED.finditer(ended.log):
        status = int(answer["status"])
        done_or_unclear = status < 400 or (status >= 500 and status != 503)
        if answer["method"] not in _READS and done_or_unclear:
            return True
    for wait in _TRIED_AGAIN.finditer(ended.log):
        if wait["reason"] not in ("HTTP", *_NOT_SENT):
            return True
    error = _ERROR.search(ended.log)
    if error is None:
        return ended.exit_code != 2  # Exit 2 is a command line it did not take.
    return error["code"] == "NETWORK" and not error["message"].startswith(_NOT_SENT)


def _text(output: bytes) -> str:
    return output.decode("utf-8", errors="replace").replace("\r\n", "\n")
