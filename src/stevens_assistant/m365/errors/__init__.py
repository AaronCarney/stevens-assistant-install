"""The product's errors, into which each route maps its program's failures (Stevens project,
`docs/areas/assistant/spec/choices.md`, CH-119). `str(error)` is the program's own text, except for
`SignInNeedsHim`, whose text is written for Stevens."""

from __future__ import annotations

from enum import StrEnum


class SignIn(StrEnum):
    """The product's three sign-ins on his account (`docs/areas/assistant/design/sign-ins.md`)."""

    MGRAPHCTL = "mgraphctl"
    SOFTERIA = "softeria"
    BROKER = "broker"


class M365Error(Exception):
    """A call that layer 0 did not carry out, or whose outcome it cannot tell. `status` is the HTTP
    status of Microsoft's last refusal, where the route can tell it, and None otherwise."""

    status: int | None = None


class SignInNeedsHim(M365Error):
    """Microsoft answers that he must sign in again; the call was not done."""

    def __init__(self, sign_in: SignIn, message: str) -> None:
        super().__init__(message)
        self.sign_in = sign_in


class NoPermission(M365Error):
    """No permission, or no route, for the action."""


class NotFoundOrInvalid(M365Error):
    """The item is not there, or the request is not valid."""


class Throttled(M365Error):
    """Microsoft still answered to slow down, or that it was unavailable, after the last retry."""


class OutcomeUnknown(M365Error):
    """A write that may or may not have been carried out."""


class ProgramFailed(M365Error):
    """The program failed in any other way."""


class SignInMayBeUndone(ProgramFailed):
    """His sign-in worked, but an earlier server of the route may still run and write its old
    sign-in over the new one, so the mark stays on. `core` tells him he signed in and to restart
    the computer, not the assistant: the MCP SDK reports a server as abandoned only after its kill,
    with its Job Object already closed, and where no job was made a server that survives the kill
    outlives the assistant too. A restart of the computer ends it, and starts the route's process
    with its flag that a server was let go clear (reviewer's review of E4.3's round 6, item 2, and
    its round 7, item 2; `route-softeria.md`, "When a step fails")."""


class NotStarted(ProgramFailed):
    """The route failed before it started the program, so the call did nothing. A route raises it
    only before the start, and never after it: once the program has started, a write may have made
    its change, whatever fails next (meta's review of E4.3's second fix round, fault A)."""
