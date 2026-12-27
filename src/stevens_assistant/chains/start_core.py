"""`start_core`, the chain the core runs each time it starts (Stevens project,
`docs/design/chains/start-core.md`)."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from typing import cast

from stevens_assistant.chains import Chain, Kind, Step
from stevens_assistant.gate import UnknownOutcome

_log = logging.getLogger(__name__)

FIRST_RUN = "first-run.json"
"""Setup's `first-run` writes it in the core folder's `setup\\` to ask for `set_up_product`."""
SET_UP_ENDED = "set-up-ended.json"
"""Written by the core once a run of `set_up_product` has returned and been judged good. Until it is
there, each start where setup's `first-run` asked for the run starts it again (`start-core.md`,
extension 10a), and the delta pass and the timers do not start."""
UPDATE = "update.json"
"""Setup's step 12 writes it in `setup\\` where an install finds a new commit, with the commits
`from` and `to`; it asks for `settings`' update step, which the core passes the `to` commit, and the
core removes it once that step has committed."""


def _update_to(mark: Path) -> str | None:
    """The `to` commit `update.json` names, or None where the file is not JSON or names none."""
    try:
        written: object = json.loads(mark.read_text(encoding="utf-8"))
    except ValueError:  # Not JSON, or not UTF-8.
        return None
    if not isinstance(written, dict):
        return None
    to = cast("dict[str, object]", written).get("to")
    return to if isinstance(to, str) and to else None


def start_core(
    mark_cut_off: Callable[[], tuple[UnknownOutcome, ...]],
    tell_cut_off: Callable[[UnknownOutcome], None],
    resume_held: Callable[[], None],
    *,
    setup: Path,
    start_set_up: Callable[[], bool] | None,
    update_settings: Callable[[str], None] | None,
    alert_left_unalerted: Callable[[], None] | None = None,
    start_catch_up_intake: Callable[[], None] | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    look_in_sent_items: Callable[[UnknownOutcome], UnknownOutcome] = lambda call: call,
) -> Chain[None, None]:
    """`mark_cut_off` is the gate's; `tell_cut_off` tells him of one call the stop cut off; and
    `resume_held` is `writes.resume_held` with its `tell`. `setup` is the core folder's `setup\\`,
    and `start_set_up` starts `set_up_product` in the background and returns whether it started it;
    it is None until that chain is built. `update_settings` is `settings`' update step, called with
    the commit the update installed, which settings records as the update's ID (settings R-164);
    None until it is built. `look_in_sent_items` is `writes.look_for_cut_off`, which reads Sent
    Items for a send that was cut off and gives the call back with whether it went, before he is
    told of it (`docs/areas/approvals/design/gate.md`, "When a step fails"). `alert_left_unalerted`
    is `left_sweep.alert_left_unalerted` with its records, alert and time, None until
    the core passes it in. `start_catch_up_intake` starts `take_in_account` for the time the product
    was not running and returns at once (records R-70); the core passes it in only where setup had
    ended before this start, and None otherwise. A step that is not built yet, or not passed in,
    does nothing."""

    def mark(_: None) -> tuple[UnknownOutcome, ...]:
        return mark_cut_off()

    def tell_each(cut_off: tuple[UnknownOutcome, ...]) -> None:
        for call in cut_off:
            try:
                looked = look_in_sent_items(call)
            except Exception as error:  # He is still told, of an outcome unknown.
                _log.error("Sent Items was not read for a call the stop cut off (%s)", _kind(error))
                looked = call
            try:
                tell_cut_off(looked)
            except Exception as error:
                _log.error("a call the stop cut off could not be told (%s)", _kind(error))

    def update(_: None) -> None:
        asked = setup / UPDATE
        try:
            marked = asked.exists()
        except OSError as error:
            # Python 3.13 raises where `setup\` cannot be read; taken as 3c, so the core starts.
            _log.error(
                "%s could not be read (%s); the next start looks for the update again",
                _shown(setup), _kind(error),
            )
            return
        if not marked:
            return
        if update_settings is None:
            _log.warning("an update is marked, but settings' update step is not built; mark kept")
            return
        try:
            to = _update_to(asked)
        except OSError as error:
            _log.error(
                "%s could not be read (%s); kept, the next start runs settings' update step",
                _shown(asked), _kind(error),
            )
            return
        if to is None:
            # As 3c: kept, and the core starts (`start-core.md`, extension 3f).
            _log.error(
                "%s names no commit to update to; kept, settings' update step not run",
                _shown(asked),
            )
            return
        try:
            update_settings(to)
        except Exception as error:
            # Logged and not raised, so that the core still starts; the mark stays, so the next
            # start runs the step again (`start-core.md`, extension 3c).
            _log.error(
                "settings' update step failed (%s); %s kept, the next start runs it again",
                _kind(error), _shown(asked),
            )
            return
        # The step changes nothing when run again, so a mark left here only runs it again.
        if _remove(asked):
            _log.info("settings' update step ran; %s removed", _shown(asked))
        else:
            _log.error(
                "settings' update step ran; %s stays, so the next start runs the step again",
                _shown(asked),
            )

    def resume(_: None) -> None:
        resume_held()

    def sweep(_: None) -> None:
        if alert_left_unalerted is None:
            return
        try:
            alert_left_unalerted()
        except Exception as error:
            # Logged and not raised, so that the core still starts; the rows stay unalerted, so
            # the next start tries them again (`start-core.md`, extension 7a).
            _log.error(
                "the items left whose alert did not go could not be alerted (%s);"
                " the next start tries again",
                _kind(error),
            )

    def catch_up(_: None) -> None:
        if start_catch_up_intake is None:
            return
        try:
            start_catch_up_intake()
        except Exception as error:
            # Logged and not raised, so that the core still starts; the marks stay as kept, so the
            # delta pass reads from them (`start-core.md`, step 8).
            _log.error("the catch-up could not be started (%s)", _kind(error))

    def first_setup(_: None) -> None:
        try:
            asked = (setup / FIRST_RUN).exists() and not (setup / SET_UP_ENDED).exists()
        except OSError as error:
            # As in `update`: logged, and the core starts (`start-core.md`, extension 11c).
            _log.error(
                "%s could not be read (%s); the next start looks for the first run again",
                _shown(setup), _kind(error),
            )
            return
        if not asked:
            return
        if start_set_up is None:
            _log.warning("the first run is asked for, but set_up_product is not built; mark kept")
            return
        try:
            _log.info("the first run is asked for; starting set_up_product")
            started = start_set_up()
        except Exception as error:
            # Logged and not raised, so that the core still starts: Task Scheduler would only start
            # it again to fail the same way (`start-core.md`, extension 11c).
            _log.error(
                "set_up_product could not be started (%s); the next start tries again",
                _kind(error),
            )
            return
        if not started:
            _log.warning("the start of set_up_product started nothing; the next start tries again")

    steps = (
        Step("mark_in_use_unknown", "turn each approval in use into unknown", mark),
        Step("check_unknown_sends", "submit_call", tell_each, Kind.SUB_CHAIN),
        Step("run_update_step", "run settings' update step after an update", update),
        Step("resume_held_calls", "hand back each call he approved before the stop", resume),
        Step("reopen_open_prompts", "ask_his_approval", _not_built, Kind.SUB_CHAIN),
        Step("give_cut_off_reports", "report_run", _not_built, Kind.SUB_CHAIN),
        Step(
            "alert_left_unalerted",
            "alert him of each item left whose alert did not go",
            sweep,
        ),
        Step("start_catch_up_intake", "start taking in what was missed", catch_up),
        Step("start_left_work", "start taking up left work", _not_built),
        Step("start_triggers", "start the timers and the delta query", _not_built),
        Step("start_first_setup", "start set_up_product at the first run only", first_setup),
    )
    return Chain("start_core", steps[0], dict(pairwise(steps)))


def _remove(done: Path) -> bool:
    """Removes a mark, where it is there, and says whether it is gone; a failure is logged as an
    error, and the caller says what it leaves undone."""
    try:
        done.unlink(missing_ok=True)
    except OSError as error:
        _log.error("%s could not be removed (%s)", _shown(done), _kind(error))
        return False
    return True


def _kind(error: BaseException) -> str:
    """An error as logged: its kind, and an OS error's own words and the file it names, as `_shown`
    gives it, so that someone fixing the laptop can tell which file failed; never its message or
    its traceback, which can carry a path in his profile and so name him (`start-core.md`, 3e)."""
    kind = type(error).__name__
    if not isinstance(error, OSError):
        return kind
    if error.strerror:
        kind = f"{kind}: {error.strerror}"
    if isinstance(error.filename, str) and error.filename:
        kind = f"{kind} on {_shown(Path(error.filename))}"
    return kind


def _shown(path: Path) -> str:
    """`path` as logged: relative to his profile, which names him, or else its name alone."""
    try:
        return str(path.relative_to(Path.home()))
    except (ValueError, RuntimeError):
        return path.name


def _not_built(_: None) -> None:
    pass
