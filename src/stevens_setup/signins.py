"""The install's sign-in steps, after the core is installed and running (lane-d, E9.3; they replace
INSTALL.md section 3, steps 10 to 13 and 11a): the dashboard opened as his shortcut opens it, the
three Microsoft sign-ins he makes there, and the newsletter folder made through the first.

Each sign-in is read and waited on through the core, by
`python -m stevens_assistant.launcher.sign_ins <core folder> needs|wait <name>`, run with the venv's
Python as a program, since setup imports nothing from `stevens_assistant`. `wait` ends the moment the
sign-in is made, fails or reaches its ceiling, so no step here waits a set time.

No error raised here quotes what a program printed, or Windows' own error, since Stevens reads its
message in the window and either may hold a code: that goes in `CommandFailed.reason`, for the files
alone.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Sequence
from pathlib import PureWindowsPath

from stevens_setup.plan import CommandFailed, SetupConfig, Step, StillToMake
from stevens_setup.system import QUESTION_CEILING, Completed, System, no_answer

DASHBOARD_LINE = (
    "Sign in to Microsoft in the window that opened: press Sign in again on each line on the "
    "right, and pick your work account."
)
"""The one line Stevens reads once the dashboard has opened. The dashboard shows a line only for
each sign-in that needs him, so this names no number of lines (test's run T157: two showed where it
said three)."""

_SIGN_INS_MODULE = "stevens_assistant.launcher.sign_ins"
_NAMES = ("mgraphctl", "softeria", "broker")
"""The names `needs` may list."""
_FAILED = 3
"""`wait`'s exit code where a renewal from the dashboard failed: he may try once more."""
_TIMED_OUT = 4
"""`wait`'s exit code where he has not signed in by its ceiling."""
_NOT_KNOWN = 5
"""`wait`'s exit code where the core's try of the sign-in could not tell whether it works."""


_NEEDS_APPROVAL = re.compile(
    r"AADSTS(65001|90008|90093|90094|90095|900941|900981)(?!\d)|\bconsent_required\b"
)
"""Microsoft's codes for a sign-in an administrator of his organisation may have to approve first
(learn.microsoft.com, read 2026-12-25: `entra/identity-platform/reference-error-codes` and
`entra/identity/enterprise-apps/application-sign-in-unexpected-user-consent-error`), and the word
`consent_required`, which softeria's reason for the contacts sign-in gives in place of a code
(`stevens_assistant.m365.softeria`). He is told only that his organisation may have to approve,
because 65001 and 90008 say that the user or an administrator has not consented, and the word does
not say who has to. The code or word itself goes to `install-failure.txt` and `setup.log`, never to
the window.

Today the core passes either on only in a `not known` reason: where a sign-in made on the dashboard
fails, its reason is the core's own words, and Microsoft's go to the core's log."""


def _python(config: SetupConfig) -> PureWindowsPath:
    return config.app / ".venv" / "Scripts" / "python.exe"


def _pythonw(config: SetupConfig) -> PureWindowsPath:
    return config.app / ".venv" / "Scripts" / "pythonw.exe"


def _line(command: Sequence[str]) -> str:
    return subprocess.list2cmdline(list(command))


def _sign_ins(config: SetupConfig, *arguments: str) -> tuple[str, ...]:
    return (str(_python(config)), "-m", _SIGN_INS_MODULE, str(config.core), *arguments)


def _said(result: Completed) -> str:
    """The last line the command printed, as one line: on standard output, where each command run
    here prints its line, and on standard error where it printed nothing there, as the sign-ins
    command does on exit 2 and Python does on a crash. A warning on standard error is passed over."""
    for text in (result.out, result.err):
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if lines:
            return lines[-1]
    return f"it exited {result.code} and printed nothing"


def _failed(
    message: str, command: Sequence[str], result: Completed, reason: str
) -> CommandFailed:
    return CommandFailed(message, command, result.out, result.err, reason)


ANSWER_CEILING = 7 * 60.0
"""In seconds: the ceiling of `needs`, which reports by its own 5-minute one, and of the newsletter
folder, which the core makes over the network."""


def _run(
    system: System, config: SetupConfig, command: Sequence[str], ceiling: float
) -> Completed:
    try:
        return system.run(command, config.app, ceiling=ceiling)
    except TimeoutError as error:
        raise CommandFailed(
            f"the assistant's program {no_answer(ceiling)}", command, reason=str(error)
        ) from error
    except OSError as error:
        raise CommandFailed(
            "the assistant's program could not be started", command, reason=str(error)
        ) from error


class _NeedsApproval(CommandFailed):
    """A sign-in his organisation may have to approve the assistant for before he can make it."""


def _say(line: str) -> None:
    print(line, flush=True)


_UNREAD = "the assistant did not say which sign-ins are still to make"


def _needs(
    system: System, config: SetupConfig
) -> tuple[list[str], dict[str, str], Completed]:
    """The sign-ins that need him, and those not known with each reason, as the core reports them:
    a `needs:` line, then a `not known: <name>: <reason>` line for each sign-in whose try could not
    tell (review fault 1); then what the command printed."""
    command = _sign_ins(config, "needs")
    result = _run(system, config, command, ANSWER_CEILING)
    if result.code != 0:
        raise _failed(_UNREAD, command, result, _said(result))
    lines = result.out.strip().splitlines()
    head, colon, names = lines[0].partition(":") if lines else ("", "", "")
    listed = names.split()
    not_known: dict[str, str] = {}
    for line in lines[1:]:
        word, _, rest = line.partition("not known: ")
        name, colon_after, reason = rest.partition(": ")
        if word or name not in _NAMES or not colon_after or not reason.strip():
            break
        not_known[name] = reason.strip()
    else:
        if head == "needs" and colon and all(name in _NAMES for name in listed):
            return listed, not_known, result
    shown = " ".join(result.out.split()) or "nothing"
    raise _failed(
        _UNREAD,
        command,
        result,
        f"the core's list of sign-ins is not a needs: line of sign-in names ({shown})",
    )


def open_dashboard(config: SetupConfig) -> Step:
    launcher = (str(_pythonw(config)), "-m", "stevens_assistant.launcher", str(config.core))

    def done(system: System) -> bool:
        # A sign-in not known cannot be made on the dashboard: its own step fails with the reason.
        return not _needs(system, config)[0]

    def do(system: System) -> None:
        result = _run(system, config, launcher, QUESTION_CEILING)
        if result.code != 0:
            raise _failed(
                "the dashboard did not open", launcher, result, f"the launcher exited {result.code}"
            )
        _say(DASHBOARD_LINE)

    commands = (
        f"in {config.app}: {_line(_sign_ins(config, 'needs'))}, which must list a sign-in",
        f"in {config.app}: {_line(launcher)}, as the shortcut runs it",
        f'print in the window: "{DASHBOARD_LINE}"',
    )
    return Step("open the dashboard", done, do, commands)


SIGN_IN_CEILING_MINUTES = 10
"""The longest each sign-in step waits for him before the install goes on without it (meta,
2026-12-24 about 21:50 for Exchange, and note 2312 for every sign-in after test's run T157, where the
contacts sign-in reached its 20-minute ceiling and stopped the install 7 s before he made it): a
Microsoft sign-in with its second factor takes a minute or two and its code expires after about 15
minutes, and he is alone at the install, so a sign-in he skipped or missed costs him at most this.
A ceiling, not a wait: it only ends the step."""
WAIT_CEILING = (SIGN_IN_CEILING_MINUTES + 2) * 60.0
"""In seconds: the ceiling on `wait` itself, past its own, so that it is not ended before it has
reported: its clock starts only once Python has loaded it."""


def _sign_in(config: SetupConfig, step: str, name: str, what: str) -> Step:
    """A sign-in he makes on its line of the dashboard: done where the core neither lists it as
    needing him nor as not known; waited on once more where it failed, since he may press Sign in
    again. One not known, whose try could not tell, fails with the reason (review fault 1). It never
    stops the install (meta, note 2312): one not made by its ceiling is named as still to make,
    since the dashboard keeps its line and the core picks it up when he makes it. One that failed
    and was then not made by the ceiling is a failure, with the failed try's reason."""
    wait = _sign_ins(config, "wait", name, "--ceiling-minutes", str(SIGN_IN_CEILING_MINUTES))

    def told(error: Exception) -> None:
        """Tells him the sign-in is not made, and what he does about it."""
        if isinstance(error, StillToMake):
            _say(
                f"The {what} sign-in is not made yet: when you can, press Sign in again on its line "
                f"on the right of the dashboard. The install goes on."
            )
        elif isinstance(error, _NeedsApproval):
            _say(
                f"Your organisation may have to approve the assistant before you can make the "
                f"{what} sign-in. The install goes on."
            )
        else:
            _say(f"The {what} sign-in did not work. The install goes on.")

    def refused(
        said: str, reason: str, command: Sequence[str], result: Completed
    ) -> CommandFailed:
        """The sign-in's failure, with the reason for the files: what is said, or, where the reason
        holds a code or word of `_NEEDS_APPROVAL`, that his organisation may have to approve."""
        if _NEEDS_APPROVAL.search(reason):
            return _NeedsApproval(
                f"your organisation may have to approve the assistant before the {what} sign-in "
                f"can be made",
                command,
                result.out,
                result.err,
                reason,
            )
        return _failed(f"the {what} sign-in {said}", command, result, reason)

    def done(system: System) -> bool:
        try:
            needs, not_known, result = _needs(system, config)
            if name in not_known:
                raise refused(
                    "could not be checked", not_known[name], _sign_ins(config, "needs"), result
                )
            return name not in needs
        except Exception as error:
            told(error)
            raise

    def waited(system: System) -> None:
        result = _run(system, config, wait, WAIT_CEILING)
        if result.code == _NOT_KNOWN:
            raise refused("could not be checked", _said(result), wait, result)
        if result.code == _FAILED and not _NEEDS_APPROVAL.search(_said(result)):
            _say(
                f"The {what} sign-in did not finish: press Sign in again on its line on the right "
                f"and sign in once more."
            )
            failed, result = result, _run(system, config, wait, WAIT_CEILING)
            if result.code == _TIMED_OUT:
                raise refused("did not work", _said(failed), wait, failed)
        if result.code == _TIMED_OUT:
            raise StillToMake(
                f"the {what} sign-in is still to make: press Sign in again on its line of the "
                f"dashboard when you can (not made within {SIGN_IN_CEILING_MINUTES} minutes)"
            )
        if result.code != 0:
            raise refused("did not work", _said(result), wait, result)

    def do(system: System) -> None:
        try:
            waited(system)
        except Exception as error:
            told(error)
            raise

    commands = (
        f"in {config.app}: {_line(_sign_ins(config, 'needs'))}, which must list {name}; "
        f"where it lists {name} as not known, go on with the reason reported",
        f"in {config.app}: {_line(wait)}, until the sign-in is made on its line of the dashboard; "
        f"where it fails, say to press Sign in again and run it once more; where it times out, "
        f"say that it can be made later on the dashboard, or, after a failure, report that "
        f"failure; the install goes on either way",
    )
    return Step(step, done, do, commands, stops=False)


def newsletter_folder(config: SetupConfig) -> Step:
    command = (
        str(_python(config)),
        "-m",
        "stevens_assistant.launcher.marketing_folder",
        str(config.core),
    )

    def done(system: System) -> bool:
        # Always run: the command makes the folder only where it is missing, and its line is kept
        # for the report.
        return False

    def do(system: System) -> str:
        if "mgraphctl" in _needs(system, config)[0]:
            raise StillToMake(
                "the newsletter folder is not made yet, because the mail and calendar sign-in is "
                "not made; the install makes it when it is run again after that sign-in"
            )
        result = _run(system, config, command, ANSWER_CEILING)
        if result.code != 0:
            raise _failed("the newsletter folder was not made", command, result, _said(result))
        return _said(result)

    commands = (
        f"in {config.app}: {_line(_sign_ins(config, 'needs'))}; where it lists mgraphctl, go on "
        f"without the folder, which the next install run makes",
        f"in {config.app}: {_line(command)}, which asks the core to find or make the folder "
        f"Marketing and notifications in the mailbox, through the gate",
    )
    # It goes on where it fails, as the sign-ins do: the folder only sorts newsletters, and the
    # install's last line names it (meta, note 2312).
    return Step("newsletter folder", done, do, commands, stops=False)


def steps(config: SetupConfig) -> list[Step]:
    """The sign-in steps, in order."""
    return [
        open_dashboard(config),
        _sign_in(config, "mail and calendar sign-in", "mgraphctl", "mail and calendar"),
        newsletter_folder(config),
        _sign_in(config, "contacts sign-in", "softeria", "contacts"),
        _sign_in(config, "Exchange mailbox sign-in", "broker", "Exchange mailbox"),
    ]
