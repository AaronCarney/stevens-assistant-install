"""Which setting decides an action, constraints first (Stevens project,
`docs/areas/settings/areas/deciding/design/deciding.md`; deciding R-100, R-169 to R-177, R-181,
R-182).

`decide` is the one place that reads a part's level to decide an action; `gate.authorise`, each
chain of unasked work and `requests` ask it. It never reads stated preferences. It is composed of
the functions `chains.decide_level`'s steps call, so the chain is no second decider.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from functools import cache
from typing import Any, Protocol, runtime_checkable

from stevens_assistant.calls.rules import is_outside
from stevens_assistant.deciding.send_check import (
    Limits,
    SendFacts,
    bar_of,
    unchecked_limit,
)
from stevens_assistant.records import setting_level, setting_part
from stevens_assistant.settings import Row, load_named_values
from stevens_assistant.settings.changes import ASKS_ALWAYS, SENDS, Effect, scope_names, widenings
from stevens_assistant.settings import row as appendix_row
from stevens_assistant.settings.store import part_body, part_from
from stevens_assistant.settings.records import (
    ConditionKind,
    ItemFacts,
    Level,
    NamedValue,
    Part,
    Setting,
)

_log = logging.getLogger(__name__)

__all__ = [
    "CATEGORISING_ROW",
    "Action",
    "Asker",
    "Cover",
    "Decision",
    "Effect",
    "NamedValues",
    "Outcome",
    "Ruling",
    "SettingsSource",
    "action_body",
    "action_from",
    "answer",
    "approval_of",
    "approving_setting",
    "constraint_before_parts",
    "cover_that_holds",
    "decide",
    "is_outside",
    "narrowed",
    "pick_strictest_part",
    "request_parts_that_decide",
    "send_limits",
    "send_under_setting_bar",
    "unknown_cover",
    "use_setting_level",
]


class Asker(StrEnum):
    """Who asked for the action: he, by a request, or a setting's run of unasked work."""

    REQUEST = "request"
    SETTING = "setting"


@dataclass(frozen=True)
class Action:
    """The deciding design's `Action` (Data)."""

    row: Row
    """The appendix row of the action's kind of work; its name is the setting's ID."""
    effect: Effect
    item: ItemFacts
    asked_by: Asker
    queued_at: datetime
    recipients: tuple[str, ...] = ()
    """Each address the action sends or forwards to, or grants access to."""
    destination: str | None = None
    """Where the action puts the item, such as a folder."""
    sender_verified: bool | None = None
    """Whether arrivals R-91 verifies the item's sender; `None` where not known."""
    permitted: bool = True
    """Whether the product holds the permission the action needs (assistant FR-48)."""
    request_parts: tuple[Part, ...] = field(default=())
    """An instruction he gave for this request alone, as extra parts of not done or asks him
    (R-175)."""
    send: SendFacts | None = None
    """For a message to be sent under a setting, what the send check reads
    (`deciding.send_check`); `None` for any other action."""
    category: str | None = None
    """For an action that puts one category on an item, such as `put_categories_on_events`' write
    (unasked-work R-235), that category: only the setting's parts whose `action` names it decide the
    action (R-169, R-170), so each category is decided alone wherever the action is decided, by the
    chain, `writes` and the gate alike (meta's review of b1c9b811, item 1). Only an action of
    `CATEGORISING_ROW` carries one (`narrowed`); the gate refuses a category on any other row's
    action. `None` for any other action, which every part decides."""


class Outcome(StrEnum):
    NOT_DONE = "not done"
    ASKS = "asks him"
    DONE = "done without asking"
    LEFT_FOR_HIM = "left for him"
    BARRED = "barred"


@dataclass(frozen=True)
class Decision:
    """The deciding design's `Decision` (Data)."""

    outcome: Outcome
    setting_id: str | None = None
    setting_version: int | None = None
    part_id: str | None = None
    """The part that holds; `None` where the setting's own level holds or no setting decided."""
    destination: str | None = None
    """Where the work puts the item: the own destination of the part that holds, else the
    setting's (R-99, R-168; `Setting.destination_for`); `None` where neither names one, or no
    setting decided. The parts of the level that holds agree on it, or the item is left for him
    (R-170)."""
    limit: str | None = None
    """For a constraint of step 1 that decided: which one, such as "permission" or "R-181"."""
    tell_him: bool = False
    """He is told the action was not done, as assistant FR-48 sets for a missing permission."""
    warning: bool = False
    """The action brings approvals R-156's warning before deleting for good."""
    held: bool = False
    """With `Outcome.ASKS`: a setting or part waiting for FR-72's prompt would have done it without
    asking, so the item is held for that prompt, and asks him alone only once he refuses
    (confirmation R-151, R-152)."""
    kind_unjudged: bool = False
    """The cover is unknown only because the item's kind is not yet judged, so a chain decides again
    once it is; False where the cover is unknown for good or is known."""
    parts_disagree: bool = False
    """The item is left for him because the covering parts of the strictest level would do different
    things (R-170), not because its cover cannot be told. A bool and not a reason, so that `deciding`
    does not import `records`' `LeftForHimReason`; the caller maps it."""


class SettingsSource(Protocol):
    """What `decide` reads of his settings."""

    def current(self, setting_id: str) -> Setting: ...

    def in_force(self, setting_id: str, at: datetime) -> Setting:
        """The version of the setting in force at `at`."""
        ...

    def in_force_as_now(self, setting_id: str, queued_at: datetime) -> Setting:
        """The version of the setting in force at `queued_at`, with the ends reached by now applied,
        at the time `current` applies them: a widening stored after `queued_at` does not reach the
        work (R-177), and a version or part that has lapsed since, by its own end or the setting's,
        is read as lapsed (R-162). `cover_that_holds` reads the queued version by it (meta's
        second-round review of E6.4, item 1)."""
        ...


@runtime_checkable
class NamedValues(Protocol):
    """What `decide` reads of his named values, where the settings source it is given also gives
    them, as `settings.Current` and `settings.SettingsStore` do: R-204's and R-205's numbers
    (`send_limits`). A source that
    gives none, such as a test's fake, leaves the first defaults; so `SettingsSource` itself does
    not grow the method, and every source made before it still serves."""

    def named_value(self, value_id: str) -> NamedValue:
        """Raises `LookupError` where the value is neither stored nor a first default."""
        ...


@dataclass(frozen=True)
class Cover:
    """What covers an action under one version of its setting."""

    action: Action
    setting: Setting | None
    """`None` where none is stored: the row's own level holds where no part covers."""
    parts: tuple[Part, ...] = ()
    unknown: bool = False
    """Some part's cover cannot be told."""
    kind_unjudged: bool = False
    """Each part whose cover cannot be told lacks only the item's kind, not yet judged."""
    limits: Limits = Limits()
    """R-204's and R-205's numbers, as his named values set them (`send_limits`)."""

    @property
    def known(self) -> bool:
        """False where what cannot be told could change the answer (R-173): a covering part of not
        done holds whatever the others would."""
        return not self.unknown or any(p.level is Level.NOT_DONE for p in self.parts)


@dataclass(frozen=True)
class Ruling:
    """What the setting and its parts say of an action, before `answer` applies R-174 and the
    constraints that ask him at most."""

    action: Action
    decision: Decision
    holding: tuple[Part, ...] = ()
    """Each covering part of the level that holds; empty where no part decided."""
    limits: Limits = Limits()
    """R-204's and R-205's numbers, carried from the cover for the bar (`answer`)."""


def decide(action: Action, settings: SettingsSource, own_addresses: Sequence[str]) -> Decision:
    """Decides `action` by the deciding design's steps 1 to 5.

    `own_addresses` are his mailbox's addresses, read when the test is made, for R-182's test;
    E5.2's `own_addresses` supplies them once it lands.
    """
    constrained = constraint_before_parts(action)
    if constrained is not None:
        return constrained
    cover = cover_that_holds(action, settings, own_addresses)
    return answer(_ruling(cover), own_addresses)


def constraint_before_parts(action: Action) -> Decision | None:
    """The constraint of step 1 that needs no part: the permission. Returns None where it does not
    decide. The send check's bar is not here: it binds only a message that would go without his
    approval (unasked-work spec, "Messages sent under a setting"), which the covering part decides,
    so `_capped` applies it."""
    if not action.permitted:
        return Decision(Outcome.NOT_DONE, limit="permission", tell_him=True)
    return None


def cover_that_holds(
    action: Action, settings: SettingsSource, own_addresses: Sequence[str]
) -> Cover:
    """The cover under the version of the setting that holds for `action`: a narrowing applies at
    once (R-176); a widening only to work queued after it (R-177). The version in force when the
    work was queued is read with the ends reached by now applied (`in_force_as_now`), so a version
    or part that has lapsed since approves nothing and is never named (R-162; meta's second-round
    review of E6.4, item 1). Where both rule alike, the present version holds, save where the change
    from the queued version to it widens the setting under confirmation R-154
    (`_queued_holds_a_tie`). Both readings of the queued version are `_unmarked`: a mark of what
    waited for FR-72's prompt then holds nothing now (confirmation R-151).

    His send numbers are read only for a message a setting sends, which alone the bar reads, so a
    store that fails reading them cannot stop the deciding of any other action (meta's review of
    E6.4's changes to other lanes' modules, item 12)."""
    limits = send_limits(settings) if _sent_by_setting(action) is not None else Limits()
    now = _cover(action, _setting(settings.current, action), limits)
    queued = _cover(
        action,
        _setting(lambda i: _unmarked(settings.in_force_as_now(i, action.queued_at)), action),
        limits,
    )

    def strictness(cover: Cover) -> tuple[int, int]:
        # First by the outcome after every constraint that asks him at most, so that a change of a
        # part's scope, which R-181 or R-172 reads, counts as a widening or a narrowing; then, where
        # those tie, by the setting's own answer, so that a widening whose send asks him anyway (for
        # copied text) still keeps the earlier version. The bar is left out: with it in, a version
        # at done would outrank one that asks him (R-176, R-177).
        ruling = _ruling(cover)
        own = _for_a_request(ruling.action, ruling.decision, ruling.holding)
        capped = _capped(ruling.action, own, ruling.holding, own_addresses)
        return _STRICTNESS[capped.outcome], _STRICTNESS[own.outcome]

    if strictness(queued) == strictness(now):
        return queued if _queued_holds_a_tie(queued, now) else now
    return queued if strictness(queued) > strictness(now) else now


def _queued_holds_a_tie(queued: Cover, now: Cover) -> bool:
    """Whether, where both versions rule alike, the version in force when the work was queued holds.
    Both readings have the ends reached by now applied (`cover_that_holds`).

    It holds only where the change from the queued version to the present one widens the setting
    under confirmation R-154 (`settings.changes.widenings`), such as a part added at the same level
    or a scope widened over a recipient already named: a widening reaches only work queued after it
    (R-177); R-154 counts a part's destination changed among them. Every other change applies when
    the work is carried out, so the present version holds, as for an alert turned off. It holds
    too where nothing was stored when the work was queued; where either reading has reached its own end, so
    that an ended setting approves nothing (R-162, R-101); and where the two differ only by an end
    reached since, which `record_ends` wrote as a version of its own and which widens nothing. So
    the work entry never names a version or part that has lapsed (meta's second-round review of
    E6.4, item 1)."""
    if queued.setting is None or now.setting is None:
        return False
    if queued.setting.ended or now.setting.ended:
        return False
    if queued.setting.version == now.setting.version:
        return False
    return bool(widenings(queued.setting, now.setting))


def unknown_cover(cover: Cover) -> Ruling:
    """R-173: a gated action asks him, and other work is left for him."""
    outcome = Outcome.ASKS if cover.action.row.gated else Outcome.LEFT_FOR_HIM
    decision = replace(_decision(cover, outcome), kind_unjudged=cover.kind_unjudged)
    return Ruling(cover.action, decision, limits=cover.limits)


def use_setting_level(cover: Cover) -> Ruling:
    """R-171: with no part covering, the setting's own level holds, or the row's where none is
    stored."""
    level = cover.action.row.level if cover.setting is None else cover.setting.level
    if level is Level.DONE and cover.setting is not None and cover.setting.waiting:
        held = replace(_decision(cover, Outcome.ASKS), held=True)
        return Ruling(cover.action, held, limits=cover.limits)
    return Ruling(cover.action, _decision(cover, _OUTCOME_OF[level]), limits=cover.limits)


def pick_strictest_part(cover: Cover) -> Ruling:
    """R-169: the strictest covering part holds. Where the parts of that level would do different
    things, the item is left for him (R-170), and only then is the outcome left for him."""
    level = max((p.level for p in cover.parts), key=_LEVEL_STRICTNESS.__getitem__)
    holding = tuple(p for p in cover.parts if p.level is level)
    if level is not Level.NOT_DONE and len({(p.action, p.destination) for p in holding}) > 1:
        decision = replace(_decision(cover, Outcome.LEFT_FOR_HIM), parts_disagree=True)
        return Ruling(cover.action, decision, limits=cover.limits)
    # The smallest ID, so the answer is the same in any order of the parts (R-169).
    named = min(_qualifying(cover.action, holding) or holding, key=lambda p: p.id)
    if level is Level.DONE and any(p.waiting for p in holding):
        held = replace(_decision(cover, Outcome.ASKS, named), held=True)
        return Ruling(cover.action, held, holding, cover.limits)
    decision = _decision(cover, _OUTCOME_OF[level], named)
    return Ruling(cover.action, decision, holding, cover.limits)


def answer(ruling: Ruling, own_addresses: Sequence[str]) -> Decision:
    """The ruling as answered: R-174 for his request, then the constraints that ask him at most,
    then, last, the send check's bar on what is still done without asking."""
    decision = _for_a_request(ruling.action, ruling.decision, ruling.holding)
    capped = _capped(ruling.action, decision, ruling.holding, own_addresses)
    if capped.held:
        # A held decision is judged as the "done" his confirmation would give it, as in `_capped`:
        # a send the bar would stop once released is barred now.
        confirmed = replace(capped, outcome=Outcome.DONE, held=False)
        barred = _barred(ruling.action, confirmed, ruling.limits)
        return capped if barred == confirmed else barred
    return _barred(ruling.action, capped, ruling.limits)


def send_under_setting_bar(action: Action, limits: Limits = Limits()) -> str | None:
    """The bar on a message a setting would send unasked: the limit, R-90, R-204 or R-205, that
    stops it, whatever its copied-words check found, or None. A send he asked for is not held to
    the check. `_barred` asks it only where the decision is still done without asking.

    R-204 and R-205 count the action's recipients, which the gate holds to the call's To, Cc and
    Bcc, not the send facts' own list: `_capped` has already put to him a send whose facts name
    others (lane-h's security review, fault 3)."""
    facts = _sent_by_setting(action)
    if facts is None:
        return None
    barred = bar_of(replace(facts, recipients=action.recipients), limits)
    return None if barred is None else barred.limit


def send_limits(settings: SettingsSource) -> Limits:
    """R-204's and R-205's numbers, the named values `sends-per-address-per-day` and
    `sends-per-thread`, as the settings source gives them where it gives named values
    (`NamedValues`), each else its first default (unasked-work R-204, R-205; lane-h's security
    review, fault 10)."""
    return Limits(
        daily=_number(settings, "sends-per-address-per-day"),
        thread=_number(settings, "sends-per-thread"),
    )


def _number(settings: SettingsSource, name: str) -> int:
    """The named value as a whole number: the source's, or the first default where the source gives
    none, cannot find it, holds a body that cannot be read, or holds one that is no whole number;
    the last three are logged (lane-h's re-review of E6.4's security fixes, finding 4)."""
    # A source with no `named_value` gives no named values, such as a test's fake that serves only
    # settings, so the first defaults apply. The core's sources, `SettingsStore` and
    # `settings.Current`, both have it (lane-h's re-review of E6.4's security fixes, finding 1).
    if isinstance(settings, NamedValues):
        try:
            value = settings.named_value(name).value
        except (LookupError, ValueError, TypeError):
            _log.warning(
                "the named value %s could not be found or read, so its first default applies",
                name,
                exc_info=True,
            )
            return _first_default(name)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        _log.warning("the named value %s is no whole number, so its first default applies", name)
    return _first_default(name)


@cache
def _first_default(name: str) -> int:
    [value] = [each.value for each in load_named_values() if each.id == name]
    assert isinstance(value, int)
    return value


def _sent_by_setting(action: Action) -> SendFacts | None:
    """The send facts of a message a setting sends or forwards unasked; None for any other action.
    The effect is read first, so send facts carried by an action that sends nothing, such as a mark,
    never bar it (meta's review of E6.4's changes to other lanes' modules, item 8)."""
    if action.effect not in _SENDS or action.asked_by is not Asker.SETTING:
        return None
    return action.send


_STRICTNESS = {
    Outcome.DONE: 0,
    Outcome.LEFT_FOR_HIM: 1,
    Outcome.ASKS: 2,
    Outcome.NOT_DONE: 3,
}
_LEVEL_STRICTNESS = {Level.DONE: 0, Level.ASKS: 1, Level.NOT_DONE: 2}
_OUTCOME_OF = {Level.DONE: Outcome.DONE, Level.ASKS: Outcome.ASKS, Level.NOT_DONE: Outcome.NOT_DONE}
_SENDS = SENDS
"""`settings.changes.SENDS`, which the widening test reads too (R-181)."""
_FORWARDS = frozenset({Effect.FORWARD, Effect.INBOX_RULE_FORWARD, Effect.MAILBOX_FORWARDING})
_BY_SENDER = frozenset({ConditionKind.SENDER_ADDRESS, ConditionKind.SENDER_DOMAIN})


def _unmarked(setting: Setting) -> Setting:
    """The version in force when the work was queued, without the marks of what waited for FR-72's
    prompt then: his answer since is the version as it stands, so a mark of then holds nothing
    (confirmation R-151); the version as it stands carries any mark still waiting."""
    parts = tuple(replace(p, waiting=False) for p in setting.parts)
    return replace(setting, waiting=False, parts=parts)


def _setting(read: Callable[[str], Setting], action: Action) -> Setting | None:
    try:
        return narrowed(read(action.row.name), action)
    except LookupError:
        return None


CATEGORISING_ROW = "categorising-an-event-by-a-part"
"""The one row whose setting `narrowed` narrows by the action's category: putting a category on an
event by a part he sets (unasked-work R-235), where each part's `action` names a category."""


def narrowed(setting: Setting, action: Action) -> Setting:
    """`setting` as it decides `action`: for an action of `CATEGORISING_ROW` that carries a
    category, with only the parts that name it (`Action.category`); otherwise as it is. Another
    row's parts do not name categories, so a category on its action narrows nothing here, and the
    gate refuses such an action (meta's review of db9102b8, item 1). A part whose cover cannot be
    told stays, so `deciding` still fails closed on it (R-173)."""
    if action.category is None or action.row.name != CATEGORISING_ROW:
        return setting
    return replace(setting, parts=tuple(p for p in setting.parts if p.action == action.category))


def request_parts_that_decide(action: Action) -> tuple[Part, ...]:
    """His request's parts that take part in deciding: a part at done is dropped (R-175), so its
    conditions are read by no decision. `writes` hashes the fields of these parts' conditions."""
    return tuple(p for p in action.request_parts if p.level is not Level.DONE)


def _cover(action: Action, setting: Setting | None, limits: Limits) -> Cover:
    stored = () if setting is None else setting.parts
    request_parts = request_parts_that_decide(action)  # R-175
    covering: list[Part] = []
    unknown = False
    kind_only = True
    for part in (*stored, *request_parts):
        cover = part.covers(action.item)
        if cover is None:
            unknown = True
            kind_only = kind_only and _lacks_only_the_kind(part, action.item)
        elif cover:
            covering.append(part)
    return Cover(action, setting, tuple(covering), unknown, unknown and kind_only, limits)


def _lacks_only_the_kind(part: Part, item: ItemFacts) -> bool:
    """Whether each condition of the part that cannot be told reads the item's kind, not yet
    judged."""
    return all(
        c.kind is ConditionKind.ITEM_KIND and item.kind is None
        for c in part.scope
        if c.matches(item) is None
    )


def _ruling(cover: Cover) -> Ruling:
    if not cover.known:
        return unknown_cover(cover)
    if not cover.parts:
        return use_setting_level(cover)
    return pick_strictest_part(cover)


def _decision(cover: Cover, outcome: Outcome, part: Part | None = None) -> Decision:
    """Names the version that decided (records R-101), and where the work puts the item: the part's
    own destination, else the setting's (R-99, R-168). The part is read itself, not looked up in the
    setting, because a part of his request (R-175) is in no setting. A setting read as its first
    default because its own end is reached (`Setting.ended`) names no version, as a row with nothing
    stored does: no stored version holds that default, so it approves nothing ahead."""
    part_id = None if part is None else part.id
    own = None if cover.setting is None else cover.setting.destination
    destination = (part.destination if part is not None else None) or own
    if cover.setting is None or cover.setting.ended:
        return Decision(
            outcome, setting_id=cover.action.row.name, part_id=part_id, destination=destination
        )
    return Decision(
        outcome, cover.setting.id, cover.setting.version, part_id, destination=destination
    )


def _for_a_request(action: Action, decision: Decision, holding: tuple[Part, ...]) -> Decision:
    """R-174: under a level of not done, a gated action he asks for asks him and other work is done.
    An instruction he gave for this request alone still holds (R-175)."""
    if action.asked_by is not Asker.REQUEST or decision.outcome is not Outcome.NOT_DONE:
        return decision
    if any(part in action.request_parts for part in holding):
        return decision
    return replace(decision, outcome=Outcome.ASKS if action.row.gated else Outcome.DONE)


def _capped(
    action: Action, decision: Decision, holding: tuple[Part, ...], own_addresses: Sequence[str]
) -> Decision:
    """The constraints read after the covering part that ask him at most: the send check's facts
    that cannot pass (`_unchecked`: R-183, or R-200), R-181, R-172 and the deletion for good's
    warning. Where the level already asks him, the send check's word still reaches the prompt.

    A held decision is judged as the "done" his confirmation would give it (R-151, R-152): where a
    constraint would still put the action to him then, it is an ordinary ASKS with that constraint,
    since releasing it on his confirmation would carry it out unseen; otherwise it stays held."""
    if decision.held:
        confirmed = replace(decision, outcome=Outcome.DONE, held=False)
        capped = _capped(action, confirmed, holding, own_addresses)
        return decision if capped == confirmed else capped
    # `settings.changes.ASKS_ALWAYS` and `SENDS` name the effects held here, and the widening test
    # reads them, with each row's effects (`ROW_EFFECTS`), by `held_to_asks`, so FR-72's prompt
    # never comes for work held wholly to asks.
    if action.effect is Effect.DELETE_FOR_GOOD:
        asks = Outcome.ASKS if decision.outcome is Outcome.DONE else decision.outcome
        return replace(decision, outcome=asks, warning=True)
    word = _unchecked(action)
    if decision.outcome is Outcome.ASKS:
        return decision if word is None else replace(decision, limit=word)
    if decision.outcome is not Outcome.DONE:
        return decision
    if word is not None:
        return replace(decision, outcome=Outcome.ASKS, limit=word)
    if action.effect in ASKS_ALWAYS:  # Granting access (R-181).
        return replace(decision, outcome=Outcome.ASKS, limit="R-181")
    if action.effect in _FORWARDS and (
        not action.recipients
        or any(is_outside(address, own_addresses) for address in action.recipients)
    ):
        # A forward whose recipients are not known may go outside, so it asks (R-181 fails closed).
        return replace(decision, outcome=Outcome.ASKS, limit="R-181")
    if action.effect in _SENDS and (not action.recipients or not _naming(action, holding)):
        # A send or forward whose recipients are not known is to someone not named, as far as
        # anyone can tell, so it asks (R-181 fails closed).
        return replace(decision, outcome=Outcome.ASKS, limit="R-181")
    if holding and not _qualifying(action, holding):
        return replace(decision, outcome=Outcome.ASKS, limit="R-172")
    return decision


def _unchecked(action: Action) -> str | None:
    """The rule by which a message a setting sends asks him because its send check cannot pass on
    what it was given, or None. Each is not taken as passed (assistant R-200), and comes with the
    other asks, before the bar (lane-h's security review, faults 1 and 3):
    - A send or forward with no send facts at all: the check could not run (R-200).
    - Step 3's word (R-183, or R-200 where it could not complete), or answered headers that could
      not be read (R-200), by `send_check.unchecked_limit`.
    - Send facts whose recipients, each stripped and in lower case, are not the same set as the
      action's, which the gate holds to the call's: their counts would be of other people (R-200).
    Only a send or forward is checked: send facts carried by any other action are not read, so they
    neither ask him nor bar it (meta's review of E6.4's changes to other lanes' modules, item 8).
    """
    if action.asked_by is not Asker.SETTING or action.effect not in _SENDS:
        return None
    facts = action.send
    if facts is None:
        return "R-200"
    limit = unchecked_limit(facts)
    if limit is not None:
        return limit
    if _addresses(facts.recipients) != _addresses(action.recipients):
        return "R-200"
    return None


def _addresses(addresses: Sequence[str]) -> frozenset[str]:
    return frozenset(address.strip().lower() for address in addresses)


def _barred(action: Action, decision: Decision, limits: Limits) -> Decision:
    """The send check's bar (R-90, R-204, R-205), applied last: only a send still done without
    asking after every constraint that asks him at most is sent under a setting (unasked-work spec,
    "Messages sent under a setting"), and only that one is barred, naming the setting, its version
    and the part (R-206)."""
    if decision.outcome is not Outcome.DONE:
        return decision
    barred = send_under_setting_bar(action, limits)
    return decision if barred is None else replace(decision, outcome=Outcome.BARRED, limit=barred)


def _naming(action: Action, parts: tuple[Part, ...]) -> tuple[Part, ...]:
    """The parts whose scope names every recipient of a send or forward (R-181); all of them for
    any other action."""
    if action.effect not in _SENDS:
        return parts
    return tuple(
        p for p in parts if all(scope_names(p.scope, address) for address in action.recipients)
    )


def _qualifying(action: Action, parts: tuple[Part, ...]) -> tuple[Part, ...]:
    """The parts an action can be done without asking under: those naming every recipient (R-181)
    and, for gated work with an unverified sender, not by sender (R-172)."""
    unverified = action.row.gated and action.sender_verified is not True
    return tuple(
        p
        for p in _naming(action, parts)
        if not (unverified and any(c.kind in _BY_SENDER for c in p.scope))
    )


def approving_setting(
    action: Action, settings: SettingsSource, own_addresses: Sequence[str]
) -> str | None:
    """The gate's question (submit-call.md, step 6): what approves `action` ahead of time, as its
    work entry names it, or None where he must be asked.

    Only a stored setting approves, by the version that decided (records spec R-101): a row with no
    setting stored approves nothing, though its own level would do the work.
    """
    return approval_of(decide(action, settings, own_addresses))


def approval_of(decision: Decision) -> str | None:
    """What a decision approves ahead of time, as its work entry names it, or None: only a decision
    done without asking under a stored setting approves. A barred one approves nothing, and the
    gate answers it without a prompt (unasked-work R-206)."""
    if decision.outcome is not Outcome.DONE or decision.setting_id is None:
        return None
    if decision.setting_version is None:
        return None
    if decision.part_id is None:
        return setting_level(decision.setting_id, decision.setting_version)
    return setting_part(decision.setting_id, decision.setting_version, decision.part_id)


def action_body(action: Action) -> dict[str, Any]:
    """`action` as a JSON object, as the gate's store keeps a held line's action (group-approval
    design, Data: each held line whole, so that `hand_back` can rebuild it after a restart).
    `action_from` reads it back."""
    item = action.item
    return {
        "row": [action.row.name, action.row.gated, action.row.level.value],
        "effect": action.effect.value,
        "item": {
            "sender": item.sender,
            "recipients": list(item.recipients),
            "folder": item.folder,
            "subject": item.subject,
            "kind": item.kind,
            "tags": None if item.tags is None else sorted(item.tags),
            "at": None if item.at is None else item.at.isoformat(),
            "count": item.count,
        },
        "asked_by": action.asked_by.value,
        "queued_at": action.queued_at.isoformat(),
        "recipients": list(action.recipients),
        "destination": action.destination,
        "sender_verified": action.sender_verified,
        "permitted": action.permitted,
        "request_parts": [part_body(each) for each in action.request_parts],
    }


def action_from(body: dict[str, Any]) -> Action:
    """The action `action_body` wrote. Raises `LookupError` where the appendix has no row of the
    stored row's name."""
    item = body["item"]
    at = item["at"]
    return Action(
        # From the appendix by its name, never as stored, so that a stored row that calls itself
        # ungated or of another level is not believed (the lead's review of task A, item 1).
        row=appendix_row(body["row"][0]),
        effect=Effect(body["effect"]),
        item=ItemFacts(
            sender=item["sender"],
            recipients=tuple(item["recipients"]),
            folder=item["folder"],
            subject=item["subject"],
            kind=item["kind"],
            tags=None if item["tags"] is None else frozenset(item["tags"]),
            at=None if at is None else datetime.fromisoformat(at),
            count=item["count"],
        ),
        asked_by=Asker(body["asked_by"]),
        queued_at=datetime.fromisoformat(body["queued_at"]),
        recipients=tuple(body["recipients"]),
        destination=body["destination"],
        sender_verified=body["sender_verified"],
        permitted=body["permitted"],
        request_parts=tuple(part_from(each) for each in body["request_parts"]),
    )
