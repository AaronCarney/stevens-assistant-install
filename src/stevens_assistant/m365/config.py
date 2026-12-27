"""Where each route module of layer 0 finds its program (ARCHITECTURE.md, section 2), and how a
browser sign-in's program is stopped for the one he starts again.

The core builds a `Layer0Config` at its start; the test harness builds another that points the same
route modules at recorded answers (Stevens project, `docs/design/test-harness.md`, Interface).
"""

from __future__ import annotations

import contextlib
import subprocess
import threading
from collections.abc import Generator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

# The script the Exchange route's program runs.
SCRIPT = Path(__file__).with_name("exchange") / "run.ps1"

# The Graph permissions each program asks for when he signs in: only those of the actions sent through
# it (assistant CH-24). One that needs an administrator's approval stays out until it is approved.
_MGRAPHCTL_SCOPES = (
    "Mail.ReadWrite",
    "Mail.Send",
    "MailboxSettings.ReadWrite",
    "MailboxFolder.Read",
    "MailboxItem.Read",
    "Calendars.ReadWrite",
    "Calendars.Read.Shared",
    "OnlineMeetings.ReadWrite",
    "Contacts.Read",
    "User.Read",
    "User.ReadBasic.All",
    "People.Read",
    "Tasks.ReadWrite",
)
_SOFTERIA_SCOPES = (
    "Mail.ReadWrite",
    "MailboxSettings.ReadWrite",
    "Calendars.ReadWrite",
    "Contacts.ReadWrite",
    "User.Read",
)

# softeria stops a list at 100 pages or 10,000 items unless told otherwise, and has no setting for no
# end, so these are numbers no mailbox reaches (mail spec R-420).
SOFTERIA_PAGING = {
    "MS365_MCP_MAX_PAGES": "1000000000",
    "MS365_MCP_MAX_ITEMS": "1000000000",
}


@dataclass(frozen=True)
class ProgramCommand:
    """How a route module starts its program.

    `argv` is the whole command line, the program first. `extra_env` holds the variables set on top
    of the core's own environment for that program, such as mgraphctl's replay folder in a test.
    """

    argv: tuple[str, ...]
    extra_env: Mapping[str, str] = field(default_factory=lambda: dict[str, str]())


@dataclass(frozen=True)
class Layer0Config:
    """The program each route module of layer 0 runs."""

    mgraphctl: ProgramCommand
    softeria: ProgramCommand
    exchange: ProgramCommand


@dataclass(frozen=True)
class Programs:
    """Where setup put each program: `softeria` is its server's `dist/index.js`, which `node` runs."""

    mgraphctl: Path
    node: Path
    softeria: Path
    powershell: Path


def layer0_config(
    *, client_id: str, tenant: str, username: str, folder: Path, programs: Programs
) -> Layer0Config:
    """The real programs, signing in as the product's app registration. `username` is his address, and
    `folder` the core's own, outside the working folder. It must stay the same, because mgraphctl's
    entries in Credential Manager are named from its cache path."""
    mgraphctl, softeria = folder / "mgraphctl", folder / "softeria"
    return Layer0Config(
        mgraphctl=ProgramCommand(
            (str(programs.mgraphctl),),
            {
                "MGRAPHCTL_CLIENT_ID": client_id,
                "MGRAPHCTL_TENANT_ID": tenant,
                "MGRAPHCTL_SCOPES": " ".join(_MGRAPHCTL_SCOPES),
                # So that no settings file in his profile changes how it runs.
                "MGRAPHCTL_CONFIG": str(mgraphctl / "config.toml"),
                "MGRAPHCTL_TOKEN_STORE": "keyring",
                "MGRAPHCTL_TOKEN_CACHE": str(mgraphctl / "token_cache.json"),
                "PYTHON_KEYRING_BACKEND": "keyring.backends.Windows.WinVaultKeyring",
            },
        ),
        softeria=ProgramCommand(
            (
                str(programs.node),
                str(programs.softeria),
                "--allowed-scopes",
                " ".join(_SOFTERIA_SCOPES),
            ),
            {
                "MS365_MCP_CLIENT_ID": client_id,
                "MS365_MCP_TENANT_ID": tenant,
                "MS365_MCP_LOG_DIR": str(softeria / "logs"),
                "MS365_MCP_TOKEN_CACHE_PATH": str(softeria / "token-cache.json"),
                "MS365_MCP_SELECTED_ACCOUNT_PATH": str(softeria / "selected-account.json"),
                # softeria asks Graph for a message's body as text unless this says otherwise, so
                # that an inherited value cannot change it (Mail 5).
                "MS365_MCP_BODY_FORMAT": "text",
                # With blob output on, softeria gives a download's bytes outside the answer's text,
                # which is all the route reads, so an inherited value cannot turn it on (Mail 10).
                "MS365_MCP_BLOB_OUTPUT": "false",
                **SOFTERIA_PAGING,
            },
        ),
        exchange=ProgramCommand(
            (
                str(programs.powershell),
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(SCRIPT),
                "-UserPrincipalName",
                username,
            )
        ),
    )


class SignInProcess:
    """The program of a route's own browser sign-in while it runs, so that a second "Sign in again"
    can stop it (Stevens project, `docs/areas/dashboard/design/dashboard-settings.md`, "Order of
    steps" 7). The program waits for the browser on a loopback port and cannot tell that he closed
    the page, so without a stop it would wait out its time limit (rehearsal run 3, steps 11 to 13).

    The route wraps its whole sign-in in `running()` and hands `started` the program once it starts;
    `stop` ends that program, or, asked before it starts, the program as it starts, and the route
    asks `stopped` before it starts one. `stop` answers whether a sign-in was running. One with
    none running does nothing, because the sign-in that `running()` starts next clears the stop
    and is the one he asked for; the caller, which may have asked before the sign-in it meant
    entered `running()`, asks again until it is stopped or has ended. The program is killed as one
    process; mgraphctl and node are each started directly, with no shell between."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running = False
        self._stopping = False
        self._process: subprocess.Popen[bytes] | None = None

    @contextlib.contextmanager
    def running(self) -> Generator[None]:
        with self._lock:
            self._running, self._stopping, self._process = True, False, None
        try:
            yield
        finally:
            with self._lock:
                self._running, self._stopping, self._process = False, False, None

    @property
    def stopped(self) -> bool:
        """Whether the sign-in running was stopped."""
        with self._lock:
            return self._stopping

    def started(self, process: subprocess.Popen[bytes]) -> None:
        with self._lock:
            self._process = process
            if self._stopping:
                _kill(process)

    def stop(self) -> bool:
        with self._lock:
            if not self._running:
                return False
            self._stopping = True
            if self._process is not None:
                _kill(self._process)
            return True


def _kill(process: subprocess.Popen[bytes]) -> None:
    with contextlib.suppress(OSError):  # It has ended already.
        process.kill()
