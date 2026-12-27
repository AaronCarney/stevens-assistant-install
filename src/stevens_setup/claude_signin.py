"""The one-command install's claude.ai sign-in step (the Stevens project's setup design,
`docs/design/setup-and-updates.md`): where Claude Code is not signed in to claude.ai, the installer
runs `claude auth login` in the same window and, when it exits, checks again. It comes just before
the dashboard opens, whose chat panel starts Claude Code and would show Claude Code's own request to
sign in during the Microsoft sign-ins. No step before it needs Claude Code signed in, and it never
stops the install.

The check is `INSTALL.md` step 9's: `claude auth status --text` exits 0 where Claude Code is signed
in to claude.ai, and 1 where it is not. The login opens his browser, where he signs in, and the
browser normally hands the sign-in back by itself. Only where it cannot does the page show a code,
which he pastes into the same window (Claude Code's documentation, `authentication.md`). The step
waits on that process's exit, up to a ceiling. Where `claude` cannot be started, the window says so
plainly, and Windows' own error goes to the files alone.
"""

from __future__ import annotations

from stevens_setup.plan import CommandFailed, SetupConfig, Step, StillToMake
from stevens_setup.system import QUESTION_CEILING, Completed, System, no_answer

NAME = "claude.ai sign-in"
STATUS = ("claude", "auth", "status", "--text")
LOGIN = ("claude", "auth", "login")
CEILING_MINUTES = 10
"""The longest the step waits for him, as each Microsoft sign-in does (`signins.py`). A ceiling, not
a wait: it only ends the step."""

STARTS = (
    "Now you sign in to Claude. Your browser opens a page: sign in there with the account you use "
    "for Claude. If the page shows you a code, copy it, paste it into this window and press Enter. "
    "Any Microsoft sign-ins you still need to make come after this one."
)
STILL_TO_MAKE = (
    "You have not signed in to Claude yet. Claude will ask you to sign in when you first use it, in "
    "the dashboard's chat or in Claude Code. The install goes on."
)
DID_NOT_WORK = "The sign-in to Claude did not work. The install goes on."


def _not_started(command: tuple[str, ...], error: OSError) -> CommandFailed:
    return CommandFailed("Claude Code could not be started", command, reason=str(error))


def _status(system: System) -> Completed:
    try:
        return system.run(STATUS, ceiling=QUESTION_CEILING)
    except TimeoutError as error:
        raise CommandFailed(
            f"Claude Code {no_answer(QUESTION_CEILING)}", STATUS, reason=str(error)
        ) from error
    except OSError as error:
        raise _not_started(STATUS, error) from error


def _signed_in(system: System) -> bool:
    return _status(system).code == 0


def _sign_in(system: System) -> None:
    print(STARTS, flush=True)
    # Whether the sign-in took is what the status says after it, whatever the login's exit code, and
    # where the login was still open at the ceiling too.
    code = None
    try:
        code = system.run(LOGIN, interactive=True, ceiling=CEILING_MINUTES * 60.0).code
    except TimeoutError:
        pass
    except OSError as error:
        raise _not_started(LOGIN, error) from error
    status = _status(system)
    if status.code == 0:
        return
    if code is None:
        print(STILL_TO_MAKE, flush=True)
        raise StillToMake(
            "the claude.ai sign-in is still to make: Claude asks for it when it is first used "
            f"(not made within {CEILING_MINUTES} minutes)"
        )
    print(DID_NOT_WORK, flush=True)
    raise CommandFailed(
        "Claude Code is still not signed in to claude.ai",
        STATUS,
        status.out,
        status.err,
        reason=f"`{' '.join(LOGIN)}` ended with exit code {code}, and this is the status after it",
    )


def steps(config: SetupConfig) -> list[Step]:
    """The one step. `config` is taken to match the other parts' `steps`; the step does not use
    it."""
    del config
    return [Step(NAME, _signed_in, _sign_in, (" ".join(STATUS), " ".join(LOGIN)), stops=False)]
