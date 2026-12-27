"""`offer_setting`, the offer of a setting a session proposes from his words (Stevens project,
`docs/design/chains/setting-changes.md`; assistant FR-78, settings R-168): steps 2 to 4 and extension
2a. Step 1, the session's offer tool, is `edge_mcp`'s; its field set carries only what a setting's
fields can.

The chain ends at the offer's prompt (`show_offer_sentences`), returning the gate's `Waiting`: every
offer waits for him, and one that widens gated work done without asking is FR-72's prompt
(confirmation R-149). His answer reaches `store_setting_change.setting_answered`, which the gate
runs, and the change is stored, or the setting kept as it was, there (R-150). The design's
`store_this_change` step is therefore `setting_answered`, not a step of this chain.

A change is offered once: it is kept as offered when its prompt has opened, whatever he then answers.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from stevens_assistant.chains import Branch, Case, Chain, Step
from stevens_assistant.chains.store_setting_change import record_ends_first
from stevens_assistant.gate import Gate, Waiting
from stevens_assistant.records import Records
from stevens_assistant.settings.changes import (
    ChangeRefused,
    NeedsConfirmation,
    check_change,
    widenings,
)
from stevens_assistant.settings.records import NamedValue, Route, Setting
from stevens_assistant.settings.store import (
    SettingsStore,
    UnknownSetting,
    fields_digest,
)

__all__ = ["NotOffered", "offer_setting"]


@dataclass(frozen=True)
class NotOffered:
    """No offer was made, and nothing was asked or stored (extension 2a)."""

    reason: str


OFFER = "offer"
"""The kind of asking an offer is kept under in the settings store's `asked` table."""


def offer_setting(
    store: SettingsStore, records: Records, gate: Gate, clock: Callable[[], datetime]
) -> Chain[Setting | NamedValue, Waiting | NotOffered]:
    """`records` takes only the ends written before the offer is judged: the gate records his
    answer and `setting_answered` the change."""

    def check_offer(change: Setting | NamedValue) -> Setting | NamedValue | NotOffered:
        try:
            check_change(change)
        except ChangeRefused as refused:
            return NotOffered(str(refused))
        if isinstance(change, NamedValue):
            reason = store.named_refusal(change)
            if reason is not None:
                return NotOffered(reason)
        if isinstance(change, Setting):
            # The offer is shown against a stored version that holds them, and without the parts
            # they ended, which it was built with where an end passed since (meta's review of
            # 4f24ac3c, item 1).
            at = clock()
            record_ends_first(store, records, change.id, at)
            built = change
            change, _ = store.ends_taken_out(change, at)
            # Where something of it had ended and nothing else of it is left, nothing is offered
            # (meta's note of 2026-12-22 1658 and review of e929663b, item 2).
            stood = _stored(store, change)
            if (
                fields_digest(built) != fields_digest(change)
                and stood is not None
                and fields_digest(stood) == fields_digest(change)
            ):
                return NotOffered("what it would change has already ended")
        if store.asked_before(OFFER, change):
            return NotOffered("this offer was made before")
        current = _stored(store, change)
        if current is not None and fields_digest(current) == fields_digest(change):
            return NotOffered("the setting already stands so")
        return change

    def no_offer(refused: NotOffered) -> NotOffered:
        return refused

    def show(change: Setting | NamedValue) -> Waiting:
        waiting = gate.ask_setting(_marked(store, change))
        store.record_asked(OFFER, change, clock())
        return waiting

    check_step = Step(
        "check_offer_fields",
        "check the fields and whether the offer was made",
        check_offer,
    )
    no_offer_step = Step("no_offer", "make no offer and say why", no_offer)
    show_step = Step(
        "show_offer_sentences",
        "show the offer with the setting as it would stand",
        show,
    )
    offer_fields_valid = Branch(
        "offer_fields_valid",
        "fields valid and offered once?",
        (
            Case("no", lambda checked: isinstance(checked, NotOffered), no_offer_step),
            Case("yes", lambda checked: not isinstance(checked, NotOffered), show_step),
        ),
    )
    return Chain("offer_setting", check_step, {check_step: offer_fields_valid})


def _stored(
    store: SettingsStore, change: Setting | NamedValue
) -> Setting | NamedValue | None:
    try:
        if isinstance(change, NamedValue):
            return store.named(change.id)
        return store.current(change.id)
    except UnknownSetting:
        return None


def _marked(
    store: SettingsStore, change: Setting | NamedValue
) -> NeedsConfirmation[Setting] | NeedsConfirmation[NamedValue]:
    """The offer against the value as it stands, or against none where it is not stored."""
    route = Route.GATE_CONFIRMATION
    if isinstance(change, NamedValue):
        value = _stored(store, change)
        assert value is None or isinstance(value, NamedValue)
        return NeedsConfirmation(change, route, value, widenings(value, change))
    setting = _stored(store, change)
    assert setting is None or isinstance(setting, Setting)
    return NeedsConfirmation(change, route, setting, widenings(setting, change))
