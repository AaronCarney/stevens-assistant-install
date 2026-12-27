"""`set_up_product`, the product's first run on his account (Stevens project,
`docs/design/chains/set-up-product.md`, "Main path" steps 1 to 3, and extension 3a).

Step 4, the first finding of duplicate contacts, is deferred to version 0.2 with
`find_duplicate_contacts` (Aaron's ninth cut, 2026-12-22, Stevens `docs/plans/overview.md`,
"Version 0.1.0"), so the chain does not start it. Step 5, telling him that offers from his mail of
contacts to add or new details can be turned on, is not made in 0.1.0: the offers are not built
(Stevens `versions.md`, sixth cut) and the dashboard has no switch for them (ninth cut), so the
notice was untrue (meta's capability list of 0.1.0).

It stores each setting's and named value's first default through `store_setting_change` by the setup
route (project spec R-131, records R-102, settings R-178). Steps 6 and 7 and extension 6a, which ask
him to confirm the set word on the warning before deleting for good, are deferred to version 0.2.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from stevens_assistant.chains import Chain, Kind, Step, run
from stevens_assistant.chains.store_setting_change import Ended, Proposed, Refused, Stored
from stevens_assistant.chains.take_in_account.types import Setup
from stevens_assistant.gate import Waiting
from stevens_assistant.settings.first_defaults import load_named_values, load_settings
from stevens_assistant.settings.records import NamedValue, Route, Setting

__all__ = ["FirstRun", "NotStored", "SetUp", "set_up_product"]

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class FirstRun:
    """The start of the chain, which Aaron's install makes."""


@dataclass(frozen=True)
class NotStored:
    """A first default that was not stored, and why."""

    id: str
    ended: Refused | Waiting
    """A refusal with its reason, or a wait at the gate, which no first default should cause
    (settings R-178)."""


@dataclass(frozen=True)
class SetUp:
    """What the first run did."""

    stored: tuple[str, ...] = ()
    """The ID of each setting and named value whose first default was stored."""
    kept: tuple[str, ...] = ()
    """The ID of each one already stored by an earlier run, left as it is (project R-131)."""
    not_stored: tuple[NotStored, ...] = ()
    failed_defaults: tuple[str, ...] = ()
    """The ID of each first default whose check against the store, or whose storing, raised."""
    failed_starts: tuple[str, ...] = ()
    """The ID of each step after the first defaults that raised."""


def set_up_product(
    store_setting_change: Chain[Proposed, Ended],
    *,
    start_account_backfill: Callable[[Setup], object],
    is_stored: Callable[[Setting | NamedValue], bool],
    settings: Callable[[], Sequence[Setting]] = load_settings,
    named_values: Callable[[], Sequence[NamedValue]] = load_named_values,
) -> Chain[FirstRun, SetUp]:
    """`start_account_backfill` starts `take_in_account` and does not wait for it to end (records
    R-69). `is_stored` says whether the store already holds a setting or named value, which a
    second run leaves as it is, so that his changes since are not put back (project R-131)."""

    def begin(start: FirstRun) -> FirstRun:
        return start

    def store_defaults(_: FirstRun) -> SetUp:
        stored: list[str] = []
        kept: list[str] = []
        not_stored: list[NotStored] = []
        failed: list[str] = []
        for change in (*settings(), *named_values()):
            try:
                if is_stored(change):
                    kept.append(change.id)
                    continue
                ended = run(store_setting_change, Proposed(change, Route.SETUP))
            except Exception:  # noqa: BLE001 - one default must not leave setup undone.
                _log.exception("setup: checking or storing the first default of %s failed", change.id)
                failed.append(change.id)
                continue
            if isinstance(ended, Stored):
                stored.append(change.id)
            else:
                _log.error("setup did not store the first default of %s: %s", change.id, ended)
                not_stored.append(NotStored(change.id, ended))
        return SetUp(tuple(stored), tuple(kept), tuple(not_stored), tuple(failed))

    first = Step("start_first_run", "start the first run", begin)
    defaults = Step(
        "store_first_defaults",
        "store_setting_change",
        _logged_and_raised("store_first_defaults", store_defaults),
        Kind.SUB_CHAIN,
    )
    backfill = _carried_on(
        "start_account_backfill",
        "start reaching back into his account",
        lambda: start_account_backfill(Setup()),
    )
    return Chain(
        "set_up_product",
        first,
        {first: defaults, defaults: backfill},
    )


def _carried_on(step: str, text: str, does: Callable[[], object]) -> Step:
    """A step whose failure is logged and named in the result, so that it leaves the later steps of
    setup to run."""
    return Step(step, text, _named_on_failure(step, lambda done: (does(), done)[1]))


def _logged_and_raised[In, Out](step: str, does: Callable[[In], Out]) -> Callable[[In], Out]:
    """`does`, with a raise logged naming the step and raised again, so that the run fails: `run`
    raises the step's error with nothing that names the step (E8.5, meta's ask 2)."""

    def carry_out(given: In) -> Out:
        try:
            return does(given)
        except Exception:
            _log.exception("setup: %s failed", step)
            raise

    return carry_out


def _named_on_failure(step: str, does: Callable[[SetUp], SetUp]) -> Callable[[SetUp], SetUp]:
    """`does`, with a raise logged and the step's ID added to the result's failed starts."""

    def carry_out(done: SetUp) -> SetUp:
        try:
            return does(done)
        except Exception:  # noqa: BLE001 - one failed start must not leave setup undone.
            _log.exception("setup: %s failed", step)
            return replace(done, failed_starts=(*done.failed_starts, step))

    return carry_out
