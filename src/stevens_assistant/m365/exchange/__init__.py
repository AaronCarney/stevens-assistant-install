"""The Exchange route (Stevens project, `docs/areas/assistant/design/route-exchange.md`): one Windows
PowerShell process and one Exchange Online connection per try, with a fresh token from Windows'
broker on its standard input. The product's only retries on this route are here; `run.ps1`, which the
process runs, switches off those of the Exchange module.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol, cast

from stevens_assistant.m365.broker import NoToken
from stevens_assistant.m365.config import ProgramCommand
from stevens_assistant.m365.errors import (
    M365Error,
    NoPermission,
    NotFoundOrInvalid,
    OutcomeUnknown,
    ProgramFailed,
    SignIn,
    Throttled,
)
from stevens_assistant.m365.signins import SignIns

# How many times a call is tried again: the Microsoft Graph SDKs' default, as is the first wait.
RETRIES = 3

# In seconds, where Exchange names no wait; doubled for each further one.
FIRST_WAIT = 3.0

# In seconds. Where Exchange asks for a longer wait, the call is given up at once.
LONGEST_WAIT = 60.0

# In seconds, for one try: a connection takes some tens of seconds, and a cmdlet seldom minutes.
RUN_TIME_LIMIT = 600.0

_MODULE_PATH = "PSMODULEPATH"


class Tokens(Protocol):
    """What is used of `m365.broker.Broker`."""

    def token(self) -> str: ...

    def sign_in(self) -> None: ...


class Exchange:
    """Made once, at the core's start."""

    def __init__(
        self,
        program: ProgramCommand,
        broker: Tokens,
        signins: SignIns,
        time_limit: float = RUN_TIME_LIMIT,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._program = program
        self._broker = broker
        self._signins = signins
        self._time_limit = time_limit
        self._sleep = sleep
        self._queue = threading.Lock()

    def run(
        self, cmdlet: str, parameters: Mapping[str, object], *, changes: bool, unasked: bool
    ) -> str:
        """Runs one cmdlet and returns the objects it gave, as a JSON array. Raises one of the
        product's errors. `changes` says whether the cmdlet changes anything, because only then can
        its outcome be unknown; `unasked`, whether unasked work makes the call."""
        request = json.dumps({"script": cmdlet, "parameters": dict(parameters)})
        return self._through_the_sign_in(lambda: self._with_retries(request, changes), unasked)

    def renew(self) -> None:
        """A silent renewal of the broker's sign-in, for `SignIns`."""
        self._through_the_sign_in(self._broker.token, unasked=False)

    def sign_in(self) -> None:
        """Shows him the broker's own prompt, which he finishes."""
        with self._queue:
            self._broker.sign_in()
        self._signins.renewed(SignIn.BROKER)

    def _through_the_sign_in(self, call: Callable[[], str], unasked: bool) -> str:
        with self._queue:
            self._signins.check(SignIn.BROKER)
            try:
                return call()
            except NoToken:
                self._signins.mark(SignIn.BROKER)
        raise self._signins.found(SignIn.BROKER, unasked=unasked)

    def _with_retries(self, request: str, changes: bool) -> str:
        wait = FIRST_WAIT
        for retries_left in range(RETRIES, -1, -1):
            fresh = self._broker.token()
            ended = self._run_program(fresh, request)
            if ended.answer.get("runner") == "done":
                return json.dumps(ended.answer["result"], ensure_ascii=False)
            asked_for = _seconds(ended.answer.get("retry_after"))
            pause = wait if asked_for is None else asked_for
            if not retries_left or pause > LONGEST_WAIT or not _may_repeat(ended, changes):
                raise _kind(ended, changes)(_without_the_token(ended.text, fresh))
            self._sleep(pause)
            wait *= 2
        raise AssertionError("the last try returns or raises")

    def _run_program(self, token: str, request: str) -> _Ended:
        # A `PSModulePath` inherited from PowerShell 7 stops Windows PowerShell loading its modules.
        inherited = {k: v for k, v in os.environ.items() if k.upper() != _MODULE_PATH}
        try:
            done = subprocess.run(
                self._program.argv,
                env={**inherited, **self._program.extra_env},
                input=f"{token}\n{request}\n".encode("ascii"),
                capture_output=True,
                timeout=self._time_limit,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as stopped:
            return _ended(stopped.stdout, "PowerShell was stopped at its time limit")
        except OSError as failure:
            return _ended(b"", f"PowerShell did not start: {failure}")
        said = done.stderr.decode("utf-8", errors="replace").strip()
        return _ended(
            done.stdout, said or f"PowerShell gave no answer (exit code {done.returncode})"
        )


@dataclass(frozen=True)
class _Ended:
    """How a try ended: the script's last word, empty where it gave none, and whether the cmdlet had
    been started."""

    answer: Mapping[str, Any]
    started: bool
    text: str


def _ended(output: bytes | None, otherwise: str) -> _Ended:
    """Reads the script's own lines; PowerShell writes warnings among them."""
    answer: Mapping[str, Any] = {}
    started = False
    for line in (output or b"").decode("utf-8", errors="replace").splitlines():
        try:
            said: object = json.loads(line)
        except ValueError:
            continue
        if not isinstance(said, dict):
            continue
        found = cast("dict[str, Any]", said)
        started = started or found.get("runner") == "started"
        if found.get("runner") in ("done", "failed"):
            answer = found
    return _Ended(answer, started, str(answer.get("text") or otherwise))


def _may_repeat(ended: _Ended, changes: bool) -> bool:
    """A 504 leaves open whether a change was made; a 429 and a 503 do not. A change is not tried
    again after a 504 even where the cmdlet had not started: that waits for 0.6 (the Exchange
    route, "Retries")."""
    status = ended.answer.get("status")
    return status in (429, 503) or (status == 504 and not changes)


def _kind(ended: _Ended, changes: bool) -> type[M365Error | NoToken]:
    answer = ended.answer
    stage, status = answer.get("stage"), answer.get("status")
    refused_at_connect = str(answer.get("type")).endswith("UnauthorizedAccessException")
    if status == 401 or (stage == "connect" and refused_at_connect):
        return NoToken
    if status == 403 or stage == "roles" or _not_in_his_roles(answer):
        return NoPermission
    if status in (429, 503):
        return Throttled
    if stage == "parameters" or _never_sent(answer) or (status is not None and 400 <= status < 500 and status != 408):
        return NotFoundOrInvalid
    return OutcomeUnknown if changes and ended.started else ProgramFailed


def _not_in_his_roles(answer: Mapping[str, Any]) -> bool:
    """Exchange leaves out of the module each cmdlet and parameter his roles do not give him."""
    unformed = str(answer.get("text")).startswith("Module could not be correctly formed")
    unknown_parameter = str(answer.get("id")).startswith("NamedParameterNotFound,")
    return (answer.get("stage") == "connect" and unformed) or (
        unknown_parameter and _never_sent(answer)
    )


def _never_sent(answer: Mapping[str, Any]) -> bool:
    """Whether PowerShell refused the cmdlet's own parameters, before the cmdlet ran. An error inside
    the cmdlet names another command in its ID. PowerShell's command names take any case, and the ID
    names the command as it is written."""
    command = str(answer.get("id")).rpartition(",")[2]
    called = str(answer.get("cmdlet"))
    return "ParameterBinding" in str(answer.get("type")) and command.casefold() == called.casefold()


# In characters: a part of the token shorter than this could be an ordinary word of the text.
_SHORTEST_PART = 8


def _without_the_token(text: str, secret: str) -> str:
    """PowerShell or the module may quote the token in an error, which then reaches logs and his
    screen. A JSON web token's header, claims and signature are each taken out as well."""
    for part in sorted({secret, *secret.split(".")}, key=len, reverse=True):
        if len(part) >= _SHORTEST_PART:
            text = text.replace(part, "[token]")
    return text


def _seconds(retry_after: object) -> float | None:
    try:
        return max(0.0, float(str(retry_after)))
    except ValueError:
        return None
