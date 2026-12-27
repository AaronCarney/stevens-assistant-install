"""Every change to a setting or named value goes through `propose`, which records its route (Stevens
project, `docs/areas/settings/design/settings.md`, Interface; project spec R-131).

A change that lets gated work be done without asking where it was not before is returned unstored,
marked for FR-72's prompt, which its caller hands to the gate (widening design, Interface).
"""

from __future__ import annotations

import functools
import json
from collections.abc import Mapping
from typing import Any, Literal
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from stevens_assistant.settings.first_defaults import load_named_values, load_settings
from stevens_assistant.settings.names import level_name
from stevens_assistant.settings.records import (
    fold_words,
    Condition,
    ConditionKind,
    Level,
    NamedValue,
    Part,
    Reach,
    Route,
    Setting,
    Source,
    SourceKind,
    Start,
    StartKind,
    TimeWindow,
)
from stevens_assistant.settings.tags import is_tag_kind
from stevens_assistant.settings.schedules import Schedule, ScheduleRefused
from stevens_assistant.settings.store import (
    fields_digest,
    SettingsStore,
    UnknownSetting,
    value_from_body,
    value_to_body,
)


class Effect(StrEnum):
    """What an action does, where `deciding`'s step 1 constraints or R-170's comparison need to know
    it. Kept here, in the settings rank, so that the widening test and `deciding` read one table
    (`ROW_EFFECTS`); `deciding` exports it as `deciding.Effect`."""

    READ = "read"
    MARK = "mark"
    MOVE = "move"
    DRAFT = "draft"
    SEND = "send"
    FORWARD = "forward"
    DELETE = "delete"
    DELETE_FOR_GOOD = "delete for good"
    GRANT_ACCESS = "grant access"
    INBOX_RULE_FORWARD = "inbox rule forward"
    MAILBOX_FORWARDING = "mailbox forwarding"
    OTHER = "other"


_E = Effect
ROW_EFFECTS: Mapping[str, frozenset[Effect]] = {
    "reading": frozenset({_E.READ}),
    "marking-flagging-or-categorising-a-message": frozenset({_E.MARK}),
    "moving-a-message-or-folder": frozenset({_E.MOVE}),
    "writing-a-draft": frozenset({_E.DRAFT}),
    "importing-items": frozenset({_E.OTHER}),
    "sending-a-message": frozenset({_E.SEND, _E.FORWARD}),
    "moving-to-deleted-items-or-junk": frozenset({_E.MOVE}),
    "deleting-a-message-for-good": frozenset({_E.DELETE_FOR_GOOD}),
    "deleting-a-folder-a-category-an-attachment-a-calendar-a-contact-or-a-contact-folder": (
        frozenset({_E.DELETE})
    ),
    "creating-or-changing-a-meeting-or-forwarding-an-event": frozenset(
        {_E.SEND, _E.FORWARD, _E.DELETE, _E.OTHER}
    ),
    "answering-an-invitation": frozenset({_E.SEND, _E.DELETE, _E.OTHER}),
    "sharing-his-calendar-or-changing-who-has-access-to-it": frozenset(
        {_E.GRANT_ACCESS, _E.DELETE, _E.OTHER}
    ),
    # Automatic replies are a send to whoever writes to him, whom no part can name (R-181).
    "setting-automatic-replies-or-forwarding": frozenset(
        {_E.SEND, _E.MAILBOX_FORWARDING, _E.INBOX_RULE_FORWARD, _E.OTHER}
    ),
    "creating-a-task": frozenset({_E.OTHER}),
    "creating-or-renaming-a-calendar-or-a-contact-folder": frozenset({_E.OTHER}),
    "changing-a-message": frozenset({_E.OTHER}),
    "changing-how-his-mail-is-sorted-as-it-arrives": frozenset({_E.OTHER}),
    "moving-marketing-out-of-the-inbox": frozenset({_E.MOVE}),
    "marking-new-mail-by-need": frozenset({_E.MARK}),
    # The suggestions are kept with his prepared work, in the product's records, and reach no one.
    "preparing-suggestions-unasked": frozenset({_E.OTHER}),
    "creating-moving-or-changing-an-event-that-sends-no-message": frozenset({_E.OTHER}),
    "deleting-an-event": frozenset({_E.SEND, _E.DELETE}),
    "categorising-an-event-by-a-part": frozenset({_E.OTHER}),
    "recording-a-person": frozenset({_E.OTHER}),
    "tagging-a-person": frozenset({_E.OTHER}),
    "adding-a-contact-to-his-outlook-contacts-or-editing-a-contacts-card": frozenset({_E.OTHER}),
    "offering-a-contact": frozenset({_E.OTHER}),
    "finding-duplicate-contacts": frozenset({_E.OTHER}),
    "merging-contacts": frozenset({_E.OTHER}),
    "synopsis": frozenset({_E.OTHER}),
    "report-of-a-settings-work": frozenset({_E.OTHER}),
}
"""The effects the calls of each row of the appendix "First defaults" can carry, by the row's name,
which is its setting's ID. `deciding` decides an action by its row and this effect, and never by a
setting's `action` words; the gate refuses an action whose effect its call's row does not carry
(`gate.approvals._ACTION_EFFECTS`, which must give each row it covers these same effects; a test
holds them equal). The widening test, the prompt and `check_change` read a setting's work from here,
so a setting cannot say one thing and do another. A row no call reaches yet takes the effects its
work will carry: moving into Deleted Items or Junk Email moves, deleting a message for good deletes
for good."""
del _E

_REACHES_PEOPLE = frozenset(
    {
        Effect.SEND,
        Effect.FORWARD,
        Effect.GRANT_ACCESS,
        Effect.INBOX_RULE_FORWARD,
        Effect.MAILBOX_FORWARDING,
    }
)
"""The effects by which work reaches people: sends, forwards and granting access (R-95)."""


def reaches_people(row: str) -> bool:
    """Whether some call of the row's work sends, forwards or grants access, so that it can reach
    people (confirmation R-95). A row whose effects are not known is taken as reaching them."""
    effects = ROW_EFFECTS.get(row)
    return effects is None or bool(effects & _REACHES_PEOPLE)


def reaches_anyone_inside(row: str) -> bool:
    """Whether some call of the row's work reaches people whom no part need name: a forward by an
    inbox rule or by the mailbox's forwarding, which R-181 holds to asks only where it goes outside
    his organisation. A row whose effects are not known is taken as reaching them."""
    effects = ROW_EFFECTS.get(row)
    return effects is None or bool(effects & (_REACHES_PEOPLE - SENDS - ASKS_ALWAYS))


def named_effects(action: str) -> frozenset[Effect]:
    """The effects an action's words name, each as a whole run of words, the longer names first,
    so that "delete for good" names no "delete". "other" names nothing."""
    words = list(fold_words(action))
    named: set[Effect] = set()
    for effect in sorted(Effect, key=lambda e: -len(e.value.split())):
        if effect is Effect.OTHER:
            continue
        name = effect.value.split()
        for start in range(len(words) - len(name) + 1):
            if words[start : start + len(name)] == name:
                named.add(effect)
                words[start : start + len(name)] = [""] * len(name)
    return frozenset(named)


class ChangeRefused(ValueError):
    """A change that cannot be stored, with the reason as its message: a scope only a model could
    apply (settings R-163), a deletion for good beyond items in Deleted Items for his period
    (deciding R-184), or a change by a route core does not list (project R-131). Nothing is
    stored."""


@dataclass(frozen=True)
class NeedsConfirmation[T: (Setting, NamedValue)]:
    """A change that waits for his confirmation, unstored: one that widens gated work done without
    asking, returned by `propose` for FR-72's prompt (confirmation R-150, R-154, R-155), or an offer
    (assistant FR-78), which waits whether or not it widens. Its caller hands it to the gate."""

    change: T
    route: Route
    current: T | None
    """The value as it stands, or None for a setting not stored before."""
    added: tuple[str, ...]
    """What the change adds, one plain line for each piece of the widening test that holds."""


def marked_to_text(marked: NeedsConfirmation[Setting] | NeedsConfirmation[NamedValue]) -> str:
    """A marked change as text, which the gate keeps until he answers FR-72's prompt (R-148)."""
    return json.dumps(
        {
            "change": value_to_body(marked.change),
            "route": marked.route.value,
            "current": None if marked.current is None else value_to_body(marked.current),
            "added": list(marked.added),
        },
        sort_keys=True,
    )


def marked_from_text(text: str) -> NeedsConfirmation[Setting] | NeedsConfirmation[NamedValue]:
    """The inverse of `marked_to_text`."""
    body: dict[str, Any] = json.loads(text)
    change = value_from_body(body["change"])
    current = None if body["current"] is None else value_from_body(body["current"])
    route, added = Route(body["route"]), tuple(map(str, body["added"]))
    if isinstance(change, NamedValue):
        assert current is None or isinstance(current, NamedValue)
        return NeedsConfirmation(change, route, current, added)
    assert current is None or isinstance(current, Setting)
    return NeedsConfirmation(change, route, current, added)


ASKS_NOT_OFFERED: Mapping[str, str] = {
    "categorising-an-event-by-a-part": (
        "Asking you before putting a category on an event is not offered in this version: it can be"
        " automatic, or not done."
    ),
    "moving-marketing-out-of-the-inbox": (
        "Asking you before moving marketing out of your inbox is not offered in this version: it can"
        " be automatic, or not done."
    ),
}
"""The rows 0.1.0 does not offer at "asks him", for the setting or any part, with the words he is
shown, which name no part, since he never sees a part's ID. Only the group would put their work to
him, and the group is switched off in 0.1.0 (E8.3, "The group's callers in 0.1.0"; lane-d's ruling,
E8.6). The table is keyed by the setting's ID, which is its row: `deciding` reads the setting that
judges an item by the row of the work (`action.row.name`), so a part judges only its own setting's
row, and a part's `action` holds words such as a category's name, not a row (meta's review of
721a3d71, item 1). The table is emptied when 0.2 switches the group on."""


_MARKETING = "moving-marketing-out-of-the-inbox"
_BY_NEED = "marking-new-mail-by-need"
_SUGGESTING = "preparing-suggestions-unasked"
_INVITING = "answering-an-invitation"
_TAGGING = "tagging-a-person"
_CATEGORISING = "categorising-an-event-by-a-part"

STARTS_ACTED_ON: Mapping[str, frozenset[StartKind]] = {
    # `chains.new_mail.WORK`'s chains run on each new message whatever the start says:
    # `move_marketing_out_of_inbox`, `sort_by_need` (both rows) and `tag_people`. No request names
    # these rows (`gate.rows`), so work on request is not theirs.
    _MARKETING: frozenset({StartKind.UNASKED}),
    _BY_NEED: frozenset({StartKind.UNASKED}),
    _SUGGESTING: frozenset({StartKind.UNASKED}),
    _TAGGING: frozenset({StartKind.UNASKED}),
    # The core's setting runs (`Core.setting_runs`) and `put_categories_on_events`, on a changed
    # event whatever the start says.
    _CATEGORISING: frozenset({StartKind.UNASKED}),
    # `check_scheduling_request` step 6 on new mail, and the gate on his request.
    _INVITING: frozenset({StartKind.UNASKED, StartKind.REQUEST}),
}
"""The starts some code acts on, by row; any row not here, on his request alone, through the gate.
A setting or part with another start would be confirmed and stored and never done as it says, so
`check_change` refuses it before any prompt (meta's capability list of 0.1.0, fix 3). The synopsis's
timer starts no chain (`make_synopsis` is not built), so a schedule is no start acted on."""

FIRST_DEFAULT_ONLY = frozenset(
    {"synopsis", "recording-a-person", "offering-a-contact", "report-of-a-settings-work"}
)
"""The rows no code reads in 0.1.0: `make_synopsis` is not built, the offers chain is 0.2's, the
day's report is the stub `_no_report`, and new mail records people whatever `recording-a-person`
says. Their first defaults are stored as they stand; any other change is refused, since none would
be done, nor would stopping or narrowing the recording (meta's corrections to fix 3, items 1, 2)."""

EXISTING_ACTED_ON = frozenset({_TAGGING, _CATEGORISING})
"""Of the rows a chain acts on unasked, those whose reach over items already on his account a run
honours (`take_in_account.on_existing`, `start_pending_runs`). The marketing, by-need and
suggestions chains run on new mail alone."""

ASKS_TAKEN_AS_NOT_DONE = frozenset({_BY_NEED, _SUGGESTING, _TAGGING})
"""Rows whose chain does nothing at "asks him": `sort_by_need` acts only on done, and
`records.tags` treats "asks" as "not done"."""

NO_DESTINATION = frozenset({_BY_NEED, _SUGGESTING, _INVITING, _TAGGING, _CATEGORISING})
"""Rows a chain acts on that put nothing in a place, so a destination does no work."""

NOT_A_SETTING_WORDS: Mapping[str, str] = {
    "moving-a-message-or-folder": (
        "I can't do that as a setting yet. I can make an Outlook inbox rule that moves this"
        " sender's mail, if you'd like."
    ),
}
"""What Claude is told of such a start, word for word, where a row has its own words."""

NOT_ON_ITS_OWN = "I can't do that on my own yet. Ask me each time and I'll do it then."
"""What Claude is told of such a start on any other row, word for word."""

NOT_READ_WORDS: Mapping[str, str] = {
    "recording-a-person": (
        "I can't change that yet. I keep a record of the people who write to you whatever this"
        " setting says."
    ),
}
"""What Claude is told of a change to a row of `FIRST_DEFAULT_ONLY`, word for word, where the row has
its own words. Asking each time would not get such work done either, so `NOT_ON_ITS_OWN` would be
untrue there (meta's review of fix 3)."""

NOT_READ = "I can't change that setting yet."
"""What Claude is told of a change to any other row of `FIRST_DEFAULT_ONLY`, word for word."""


def check_change(change: Setting | NamedValue) -> None:
    """Raises `ChangeRefused` where the change cannot be stored (store chain step 1, ext 1a). A scope
    only a model could apply cannot be built at all (`condition` raises, settings R-163), so the
    checks left here are these. A setting or part whose action's words name work its row's calls
    never carry (`ROW_EFFECTS`, `named_effects`): `deciding` does the row's work whatever the words
    say, so what is stored would not be what is done (the lead's ruling of 2026-12-22, E6.7).
    Deciding R-184's: work that starts unasked or on a schedule and deletes for good holds only
    items in Deleted Items for a period; work on request deletes only what he names. And meta's
    ruling of 2026-12-22: no setting or part that deletes for good is at "done", waiting for an
    update's confirmation or not, the one that starts on his request included, since a setting that
    deletes for good without asking is approvals R-159's path, which is not built, and every
    deletion for good asks him (`ASKS_ALWAYS`). Work at "not done" deletes nothing. Work deletes for
    good where its row's calls do; for a row whose effects are not known, where its words say so.
    A row of `ASKS_NOT_OFFERED` is refused at "asks him", for the setting or any part. A setting or
    part that no code would honour as it says (`_not_done_as_it_says`) is refused, since it would
    be confirmed and never done so. A start
    whose times `Schedule.parse` does not read is refused: its timer would never run, and the
    words could hold a last date, which no schedule takes (settings R-162)."""
    if isinstance(change, NamedValue):
        return
    workers: list[tuple[str, Start, str, Level, tuple[Condition, ...]]] = [
        ("the setting", change.start, change.action, change.level, ())
    ]
    workers += [
        (f"part {p.id}", p.start or change.start, p.action or change.action, p.level, p.scope)
        for p in change.parts
    ]
    not_offered = ASKS_NOT_OFFERED.get(change.id)
    if not_offered is not None and any(level is Level.ASKS for _, _, _, level, _ in workers):
        raise ChangeRefused(not_offered)
    for who, start, _, _, _ in workers:
        if not start.times:
            continue
        try:
            Schedule.parse(start.times)
        except ScheduleRefused:
            raise ChangeRefused(
                f"{who} has a schedule this version cannot run: a schedule is every so many days,"
                " or every day or a day of the week at a time such as 08:00, with no last date"
            ) from None
    carried = ROW_EFFECTS.get(change.id)
    for who, _, action, _, _ in workers:
        if carried is not None and named_effects(action) - carried:
            raise ChangeRefused(_says_other(who, change.id, action, carried))
    for who, start, action, level, scope in workers:
        effects = named_effects(action) if carried is None else carried
        if Effect.DELETE_FOR_GOOD not in effects or level is Level.NOT_DONE:
            continue
        if start.kind is not StartKind.REQUEST and not _only_old_deleted_items(scope):
            raise ChangeRefused(
                # deciding R-184
                f"{who} would delete for good, without your asking, items other than those in "
                "Deleted Items for a period you set"
            )
        if level is Level.DONE:
            raise ChangeRefused(
                # approvals R-159's path is not built.
                f"{who} would delete for good automatically: no setting can do that yet, and every "
                "deletion for good asks you first, with its warning"
            )
    # Last, so that a change refused for what it would do is told that first.
    if _not_done_as_it_says(change):
        if change.id in FIRST_DEFAULT_ONLY:
            raise ChangeRefused(NOT_READ_WORDS.get(change.id, NOT_READ))
        raise ChangeRefused(NOT_A_SETTING_WORDS.get(change.id, NOT_ON_ITS_OWN))


def _not_done_as_it_says(change: Setting) -> bool:
    """Whether some field of the change would be stored and confirmed and not honoured by any code,
    by the tables above (meta's capability list of 0.1.0, fix 3)."""
    row = change.id
    if row in FIRST_DEFAULT_ONLY:
        default = _first_default(row)
        return default is None or fields_digest(change) != fields_digest(default)
    acted_on = STARTS_ACTED_ON.get(row, frozenset({StartKind.REQUEST}))
    starts = [change.start, *(p.start or change.start for p in change.parts)]
    levels = [change.level, *(p.level for p in change.parts)]
    if any(start.kind not in acted_on for start in starts):
        return True
    if row in STARTS_ACTED_ON and row not in EXISTING_ACTED_ON | {_INVITING}:
        if change.reach is Reach.EXISTING_TOO:
            return True
    if row in ASKS_TAKEN_AS_NOT_DONE and Level.ASKS in levels:
        return True
    if row in NO_DESTINATION:
        default = _first_default(row)
        assert default is not None  # Each row of this table is a first default's.
        if change.destination != default.destination or any(
            p.destination is not None for p in change.parts
        ):
            return True
    if row == _TAGGING:
        return any(p.action is None or not is_tag_kind(p) for p in change.parts)
    if row == _CATEGORISING:
        return any(
            p.action is None or any(c.kind is not ConditionKind.SUBJECT_WORDS for c in p.scope)
            for p in change.parts
        )
    return False


@functools.cache
def _first_default(row: str) -> Setting | None:
    return next((s for s in load_settings() if s.id == row), None)


def _says_other(who: str, row: str, action: str, carried: frozenset[Effect]) -> str:
    named = ", ".join(sorted(named_effects(action) - carried))
    done = ", ".join(sorted(e.value for e in carried if e is not Effect.OTHER))
    if Effect.OTHER in carried:
        done = f"{done} and other work" if done else "other work"
    return (
        f"{who} says it does {named}, which no call of its kind of work, {row}, does: those calls "
        f"only {done}, so it would not do what it says"
    )


def _only_old_deleted_items(scope: tuple[Condition, ...]) -> bool:
    folders = [c for c in scope if c.kind is ConditionKind.FOLDER]
    return (
        any(c.kind is ConditionKind.DAYS_IN_FOLDER for c in scope)
        and bool(folders)
        and all({str(v).casefold() for v in c.values} == {"deleted items"} for c in folders)
    )


def widenings[T: (Setting, NamedValue)](current: T | None, change: T) -> tuple[str, ...]:
    """Each piece of the widening design's test that `change` meets against `current`, one plain
    line each, judged from the fields alone (confirmation R-154); empty for no widening. For a
    named value, only raising one that limits gated work done without asking is a widening."""
    return tuple(line for line, _ in _pieces(current, change))


def needs_prompt[T: (Setting, NamedValue)](current: T | None, change: T) -> bool:
    """Whether the change lets gated work be done without asking in a case where it was not
    before (confirmation R-155), or brings back from the default, marked waiting at "done", its
    own level or a part that was not so marked: by taking the setting from his value to its
    default, as a return does, or by his part's lapse inside a setting not his, which gives way to
    the default's part (`_brought_back`; Q-188, Q-189). No prompt stands for such a mark, so his
    is asked for it. Any other change to a value marked waiting lets nothing more be done without
    asking, since such a value asks (R-151). It is the store's `widens`, the one site where every
    read and the timer decide such an end, so a read holds it and the timer puts it to him alike,
    whatever runs of the timer came before. The work counts as gated where the setting as it stands
    is, as `deciding` reads that from the row and not from the change."""
    if isinstance(change, NamedValue):
        return bool(_pieces(current, change))
    gated = change.gated or (isinstance(current, Setting) and current.gated)
    return gated and any(unasked for _, unasked in _pieces(current, change))


LIMITS_ON_UNASKED_WORK = frozenset({"sends-per-address-per-day", "sends-per-thread", "most-follow-ups"})
"""The named values that limit gated work done without asking, where raising one widens it
(unasked-work R-204, R-205, R-56; the widening design's last piece)."""

_RANK = {Level.NOT_DONE: 0, Level.ASKS: 1, Level.DONE: 2}

type _Piece = tuple[str, bool]
"""A line saying what widens, and whether what widens is done without asking."""


def _pieces(current: Setting | NamedValue | None, change: Setting | NamedValue) -> list[_Piece]:
    if isinstance(change, NamedValue):
        assert current is None or isinstance(current, NamedValue)
        return _named_pieces(current, change)
    assert current is None or isinstance(current, Setting)
    if current is None:
        if _does_any_without_asking(change):
            return [("a new setting does work automatically", True)]
        return []
    return _setting_pieces(current, change) + _part_pieces(current, change)


def _named_pieces(current: NamedValue | None, change: NamedValue) -> list[_Piece]:
    if change.id not in LIMITS_ON_UNASKED_WORK:
        return []
    # A value not stored is its first default, as the chains read an unstored value.
    before = current or next((v for v in load_named_values() if v.id == change.id), None)
    if before is None:
        return []
    old, new = before.value, change.value
    if isinstance(old, int) and isinstance(new, int) and new > old:
        return [(f"{change.id} raised from {old} to {new}", True)]
    return []


def _does_any_without_asking(setting: Setting) -> bool:
    """Whether some item is done without asking under the setting, as `deciding` acts on it: its own
    level where it does not wait for an update's confirmation, or a part that acts (R-151, R-169),
    in each case where R-100's constraints do not hold all its work to asks (`held_to_asks`)."""
    return setting_acts(setting) or any(acts(p, setting) for p in setting.parts)


def setting_acts(setting: Setting) -> bool:
    """Whether the setting's own level does its items without asking: at "done", not waiting for an
    update's confirmation, which asks until he gives it (R-151, `deciding`), and not work that
    `deciding._capped` holds wholly to asks, judged by its row's effects (`held_to_asks`). Its own
    items are those no part covers, so no part's scope names whom they reach (R-181)."""
    return (
        setting.level is Level.DONE
        and not setting.waiting
        and not held_to_asks(setting.id, ())
    )


_NAMING_KINDS = frozenset(
    {ConditionKind.RECIPIENT, ConditionKind.SENDER_ADDRESS, ConditionKind.SENDER_DOMAIN}
)
"""The kinds of condition by which a scope names an address (R-181)."""


def scope_names(scope: tuple[Condition, ...], address: str) -> bool:
    """Whether the scope names the address, by address or by domain (deciding R-181). `deciding`
    reads a send's recipients by it, and `held_to_asks` reads a scope's work by the same kinds."""
    address = address.lower()
    domain = address.rpartition("@")[2]
    for condition in scope:
        if condition.kind not in _NAMING_KINDS:
            continue
        values = {str(v).lower() for v in condition.values}
        if condition.kind is ConditionKind.SENDER_DOMAIN:
            if domain in values:
                return True
        elif address in values:
            return True
    return False


def held_to_asks(row: str, scope: tuple[Condition, ...]) -> bool:
    """Whether the constraints `deciding._capped` applies hold every item of this row's work under
    this scope to asks at most, whatever its level, judged by the effects the row's calls carry
    (`ROW_EFFECTS`) as `deciding` judges them, never by a setting's or part's action words: each
    effect is in `ASKS_ALWAYS`, or in `SENDS` where the scope names no address, so that every send
    it covers is to someone not named (R-181). A row with some other effect, or whose effects are
    not known, is not held. The constraints that hold only some items, such as a forward outside
    his organisation or R-172's unverified sender, leave the rest done without asking, so they are
    not counted here."""
    effects = ROW_EFFECTS.get(row, frozenset())
    names = any(c.kind in _NAMING_KINDS and c.values for c in scope)
    return bool(effects) and all(
        effect in ASKS_ALWAYS or (effect in SENDS and not names) for effect in effects
    )


def held_level(part: Part) -> Level:
    """The level the part acts at: a part at "done" still waiting for an update's confirmation
    asks until he gives it (R-151, `deciding`)."""
    return Level.ASKS if part.level is Level.DONE and part.waiting else part.level


def acts(part: Part, setting: Setting) -> bool:
    """Whether the part, one of `setting`'s, decides some item done without asking (deciding R-169),
    as `deciding._capped` leaves it, judged by the row's effects (`held_to_asks`)."""
    return (
        held_level(part) is Level.DONE
        and not _inside_stricter(part, setting.parts)
        and not held_to_asks(setting.id, part.scope)
    )


def _disagrees(part: Part, change: Setting, setting: Setting) -> list[Part]:
    """The other parts of `change` done without asking that may cover some of `part`'s items and do
    another action or put them elsewhere, so that such an item is left for him (R-170). Their values
    are read as they took effect under `setting`."""
    return [
        other
        for other in change.parts
        if other.id != part.id
        and acts(other, change)
        and _effect_in(other, setting)[1:3] != _effect_in(part, setting)[1:3]
        and not _disjoint(part.scope, other.scope)
    ]


type _Field = Literal["start", "action", "destination", "end"]


def _takes_from_setting(change: Setting, field: _Field) -> bool:
    """Whether work done without asking takes `field` from the setting: the setting's own items
    at "done", or a part that acts with no value of its own."""
    return setting_acts(change) or any(
        acts(p, change) and getattr(p, field) is None for p in change.parts
    )


def _setting_pieces(current: Setting, change: Setting) -> list[_Piece]:
    pieces: list[_Piece] = []
    if _RANK[change.level] > _RANK[current.level]:
        pieces.append(
            (f"its level raised from {level_name(current.level)} to {level_name(change.level)}", setting_acts(change))
        )
    pieces += [
        (line, _takes_from_setting(change, field))
        for line, field in _common_pieces(_effect_of(current), _effect_of(change), "it")
    ]
    if current.reach is Reach.NEW_ONLY and change.reach is Reach.EXISTING_TOO:
        pieces.append(("it reaches items already on your account too", _does_any_without_asking(change)))
    if current.waiting and not change.waiting and change.level is Level.DONE:
        # The mark holds an update's change until FR-72's prompt confirms it (R-151, R-152).
        pieces.append(("it does automatically what an update changed, before you confirmed it", True))
    if change.level is Level.DONE and _brought_back(current, change)[0]:
        # A return to what an update marked waiting, such as after he refused the update's prompt,
        # brings back a mark that no prompt then stands for; his prompt is asked for it, and
        # every read holds the return until he gives it (R-151, R-162; Q-188).
        pieces.append((f"it {_BROUGHT_BACK}", True))
    return pieces


_BROUGHT_BACK = "returns to what an update set, which your approval puts in force"
"""The line for a member brought back marked waiting by a return or a lapse: the prompt it brings
is what puts the update's value in force (R-151; Q-188), and `confirm` stores it so
(`as_confirmed`). Its subject goes before it, as in the lines beside it."""


def _returns_from_him(current: Setting, change: Setting) -> bool:
    """Whether `change` takes the setting from a value of his to one not his: what a return to its
    default does when his end is reached (R-162), and no other route, since an update leaves his
    value and every other route's change is his (R-165)."""
    return current.source.kind is SourceKind.HIM and change.source.kind is not SourceKind.HIM


def _brought_back(current: Setting, change: Setting) -> tuple[bool, frozenset[str]]:
    """The waiting marks `change` brings back from the default that `current` did not hold, which
    no prompt stands for: whether the setting's own, where `change` is the return of a setting of
    his (R-162), and the IDs of the parts so marked, brought back by that return, or by his part's
    lapse, which gives way to a part not his of the same ID (Q-188, Q-189). An update leaves each
    value of his and every other route's change is his (R-165), so no other change brings one."""
    returning = _returns_from_him(current, change)
    before = {part.id: part for part in current.parts}
    parts: set[str] = set()
    for part in change.parts:
        old = before.get(part.id)
        if not part.waiting or part.source.kind is SourceKind.HIM:
            continue
        if old is None and returning or (
            old is not None
            and not old.waiting
            and (returning or old.source.kind is SourceKind.HIM)
        ):
            parts.add(part.id)
    return returning and change.waiting and not current.waiting, frozenset(parts)


type _Effect = tuple[Start, str, str | None, datetime | None]
"""What work does with the items it covers, as it takes effect: its start, action, destination
and end."""

_FIELDS: tuple[_Field, ...] = ("start", "action", "destination", "end")


def _effect_of(setting: Setting) -> _Effect:
    return (setting.start, setting.action, setting.destination, setting.end)


def _effect_in(part: Part, setting: Setting) -> _Effect:
    """A part's values as they take effect: its own, else the setting's (R-99, `Part`)."""
    return (
        part.start or setting.start,
        part.action or setting.action,
        part.destination or setting.destination,
        part.end if part.end is not None else setting.end,
    )


def _start_words(start: Start) -> str:
    match start.kind:
        case StartKind.UNASKED:
            return f"unasked, on {start.happening}"
        case StartKind.SCHEDULE:
            return f"on a schedule, {', '.join(start.times)}"
        case _:
            return "on request"


def _common_pieces(old: _Effect, new: _Effect, who: str) -> list[tuple[str, _Field]]:
    """The pieces a setting and a part share, judged from the values as they take effect before
    and after: a start other than on request that is new, a later or no end, and any other action
    or destination, since each lets the work do without asking what it did not before (R-154;
    R-152 names the same changes when an update makes them)."""
    (old_start, old_action, old_place, old_end) = old
    (new_start, new_action, new_place, new_end) = new
    lines: list[tuple[str, _Field]] = []
    if new_start != old_start and new_start.kind is not StartKind.REQUEST:
        if new_start.kind is StartKind.UNASKED and old_start.kind is not StartKind.UNASKED:
            lines.append((f"{who} starts unasked", "start"))
        else:
            lines.append(
                (f"{who} starts {_start_words(new_start)}, not {_start_words(old_start)}", "start")
            )
    if old_end is not None and (new_end is None or new_end > old_end):
        lines.append((f"{who} has no end" if new_end is None else f"{who} ends later", "end"))
    if new_action != old_action:
        if new_action == DELETE_FOR_GOOD:
            lines.append((f"{who} deletes for good", "action"))
        else:
            lines.append((f"{who} does {new_action}, not {old_action}", "action"))
    if new_place != old_place:
        lines.append((f"{who} puts items in {new_place}, not {old_place}", "destination"))
    return lines


def _part_effects(
    old: Part | None, new: Part, current: Setting, change: Setting
) -> tuple[_Effect, _Effect]:
    """What covered the part's items before (the old part as it took effect, or for a new part the
    setting's values), and the part as it takes effect now. A value the part takes from the
    setting both before and after changes only with the setting, whose own pieces report it, so
    it is judged unchanged here."""
    before = _effect_of(current) if old is None else _effect_in(old, current)
    now = list(_effect_in(new, change))
    for index, field in enumerate(_FIELDS):
        if getattr(new, field) is None and (old is None or getattr(old, field) is None):
            now[index] = before[index]
    start, action, place, end = now
    assert isinstance(start, Start) and isinstance(action, str)
    assert place is None or isinstance(place, str)
    assert end is None or isinstance(end, datetime)
    return before, (start, action, place, end)


DELETE_FOR_GOOD = Effect.DELETE_FOR_GOOD

ASKS_ALWAYS = frozenset({Effect.DELETE_FOR_GOOD, Effect.GRANT_ACCESS})
"""The effects no call does without asking, whatever its level: a deletion for good, which asks
with its warning until approvals R-159's path is built (meta's ruling of 2026-12-22), and granting
access (deciding R-181). `deciding._capped` holds these same effects."""
SENDS = frozenset({Effect.SEND, Effect.FORWARD})
"""The effects done without asking only to addresses the covering part's scope names (R-181);
`deciding._capped` holds these same effects, and asks for one whose recipients are not known."""


def _part_pieces(current: Setting, change: Setting) -> list[_Piece]:
    before = {part.id: part for part in current.parts}
    after = {part.id for part in change.parts}
    brought = _brought_back(current, change)[1]
    pieces: list[_Piece] = []
    for part in change.parts:
        old = before.get(part.id)
        who = f"part {part.id}"
        if (
            old is not None
            and held_level(old) is not Level.DONE
            and held_level(part) is not Level.DONE
            and _narrowed(old, part)
        ):
            # Items it no longer covers fall to what else covers them (deciding R-169).
            pieces.append(
                (f"{who}, which held its items to {level_name(held_level(old))}, covers fewer items",
                 _overlaps_done(old, change))
            )
        if old is not None and held_level(old) is Level.DONE and _narrowed(old, part):
            # Items it no longer covers leave a disagreement, and the other part acts (R-170).
            pieces += [
                (f"{who}, narrowed, no longer disagrees with part {other.id}", True)
                for other in _disagrees(old, change, current)
                if other.id in before
            ]
            if _frees_unverified(old, current, change):
                pieces.append(
                    (f"{who}, narrowed: mail from the senders it named that it no longer covers is "
                     "done automatically where the sender is not verified", True)
                )
        if part.level is Level.DONE and part.id in brought:
            # As for the setting's own level: a part brought back marked waiting, by his
            # setting's return or by his part's lapse inside a setting not his (Q-188, Q-189).
            pieces.append((f"{who} {_BROUGHT_BACK}", True))
        if part.level is Level.NOT_DONE:
            # It lets nothing be done, so how far it reaches or how long it lasts adds nothing.
            continue
        done = acts(part, change)
        lines = [line for line, _ in _common_pieces(*_part_effects(old, part, current, change), who)]
        if old is None and done:
            # A new part that acts widens unless what covered its items before already did that
            # same work without asking, as `deciding` decided it under `current` (R-155).
            if _already_done(part, current, change):
                lines = []
            else:
                lines.insert(0, f"a new {who} is {level_name(part.level)}")
        elif old is None:
            # It does nothing without asking; the line says only that it lets more be done or
            # asked than the strictest level that may have covered its items, as `deciding` held
            # each (R-154).
            before_level = min(
                (_setting_held_level(current), *(held_level(p) for p in current.parts)),
                key=_RANK.__getitem__,
            )
            if _RANK[part.level] > _RANK[before_level]:
                lines.insert(0, f"a new {who} is {level_name(part.level)}")
        else:
            lines += _scope_pieces(old, part, who)
            if _RANK[part.level] > _RANK[old.level]:
                lines.insert(0, f"{who} raised from {level_name(old.level)} to {level_name(part.level)}")
            if old.waiting and not part.waiting and part.level is Level.DONE:
                # The mark holds an update's change until FR-72's prompt confirms it (R-151, R-152).
                lines.append(f"{who} does automatically what an update changed, before you confirmed it")
            elif (
                done
                and not acts(old, current)
                and _RANK[part.level] <= _RANK[old.level]
            ):
                # Held wholly to asks before, as when raised to done while R-181 held it, and acting
                # now, such as by a scope that names someone: the change lets it act (R-155).
                lines.append(f"{who} now does its items automatically")
        pieces += [(line, done) for line in lines]
    for part_id, old in before.items():
        if part_id in after:
            continue
        # Its items now take the setting's values, or those of the parts that still cover them.
        removed = _falls_to_setting(old, change)
        held = held_level(old)
        if held is not Level.DONE:
            freed = removed or _overlaps_done(old, change)
            if _RANK[held] < _RANK[change.level] or freed:
                pieces.append((f"part {part_id}, which held its items to {level_name(held)}, removed", freed))
        else:
            # Two parts done without asking that disagree leave the item for him (R-170).
            pieces += [
                (f"part {part_id}, removed, no longer disagrees with part {other.id}", True)
                for other in _disagrees(old, change, current)
                if other.id in before
            ]
            if _frees_unverified(old, current, change):
                pieces.append(
                    (f"part {part_id}, removed: mail from the senders it named is done "
                     "automatically where the sender is not verified", True)
                )
        if _covered_by_another(old, change):
            # No item of its falls to the setting's values: the parts that cover them decide
            # them (R-169), and their own pieces report any change.
            continue
        # Its end is not compared: its items take the setting's values, as they would have once
        # its end was reached, so the setting's own end pieces report any change to theirs.
        old_start, old_action, old_place, _ = _effect_in(old, current)
        new_start, new_action, new_place, _ = _effect_of(change)
        effects = (old_start, old_action, old_place, None), (new_start, new_action, new_place, None)
        pieces += [
            (line, removed) for line, _ in _common_pieces(*effects, f"part {part_id}, removed,")
        ]
    return pieces


def _setting_held_level(setting: Setting) -> Level:
    """The level the setting's own items are decided at: "done" still waiting for an update's
    confirmation asks until he gives it (R-151, `deciding.use_setting_level`)."""
    return Level.ASKS if setting.level is Level.DONE and setting.waiting else setting.level


def _already_done(part: Part, current: Setting, change: Setting) -> bool:
    """Whether every item the new acting `part` does without asking was already done without
    asking, with the same work, under `current`, as `deciding` decided it: by the setting's own
    items where they act (`setting_acts`), or by an old part that acts (`acts`, so held levels,
    waiting marks and `_inside_stricter` all count) and covers every item `part` covers. On a row
    whose calls send, a part that names someone does sends that only a part naming the same people
    did before, since a send to someone no covering part names asks (R-181); the setting's own
    items name no one.

    The setting's own items count only where no old acting part by sender may cover some of
    `part`'s items while `part` has no sender condition: on gated work such a part held an
    unverified sender's item to asks (R-172), and `part`, beside it at the same level, now does it
    (`deciding._qualifying`). Where the values cannot show the two apart, `part` widens. An old
    part that covers every item `part` covers is by sender only where `part` is too (`_within`),
    so the second test needs no such check. Items an old stricter or waiting part held stay held
    while it stands unchanged beside `part` (R-169, R-151); a change to it is reported by its own
    pieces."""
    effects = ROW_EFFECTS.get(current.id)
    names = any(c.kind in _NAMING_KINDS and c.values for c in part.scope)
    by_naming = names and (effects is None or bool(effects & SENDS))
    if (
        setting_acts(current)
        and not by_naming
        and not _common_pieces(*_part_effects(None, part, current, change), "")
        and not _held_by_sender(part, current, change)
    ):
        return True
    now = _effect_in(part, change)
    return any(
        acts(old, current)
        and _covers_all(old, part)
        and (not by_naming or _names_all(old.scope, part.scope))
        and not _common_pieces(_effect_in(old, current), now, "")
        for old in current.parts
    )


def _by_sender(scope: tuple[Condition, ...]) -> bool:
    """Whether the scope covers an item by its sender or domain, which on gated work holds only
    where the sender is verified (deciding R-172, `deciding._qualifying`)."""
    return any(c.kind in _SENDER_KINDS for c in scope)


def _gated(current: Setting, change: Setting) -> bool:
    """Whether the work is gated, as `needs_prompt` reads it: R-172 holds only gated work."""
    return change.gated or current.gated


def _held_by_sender(part: Part, current: Setting, change: Setting) -> bool:
    """Whether, on gated work, an old part that acts and covers items by sender may cover some of
    the new `part`'s items while `part` covers them by no sender, so that an unverified sender's
    item it held to asks (R-172) is done without asking under `part` (`deciding._qualifying`).

    An old part at "done" that waits for an update's confirmation counts as acting here: it holds
    such an item to asks once he confirms it, as `deciding._capped` judges a held decision, and
    beside `part` his confirmation would release the item done without asking instead, which the
    update's prompt did not say (R-151, R-172)."""
    confirmed = _confirmed(current)
    return (
        _gated(current, change)
        and not _by_sender(part.scope)
        and any(
            acts(old, confirmed) and _by_sender(old.scope) and not _disjoint(old.scope, part.scope)
            for old in confirmed.parts
        )
    )


def _confirmed(setting: Setting) -> Setting:
    """The setting as it stands once he confirms every member that waits (R-151)."""
    return replace(
        setting, waiting=False, parts=tuple(replace(p, waiting=False) for p in setting.parts)
    )


def _frees_unverified(old: Part, current: Setting, change: Setting) -> bool:
    """Whether, on gated work, some items an old acting part by sender covered, and now covers no
    longer (removed or narrowed), fall to the setting's own level that acts: the part held an
    unverified sender's item to asks (R-172), and the setting's own level, which no part's scope
    holds, does it (deciding R-171).

    An item another part of `change` covers does not fall to the setting's own level: whatever
    that part's level, the parts covering the item decide it (R-169), as they did beside the old
    part, so an old and unchanged one leaves its outcome as it was (another part by sender at
    "done" holds it to asks before and after), and a new or changed one is judged by its own
    pieces. So the line is left out only where another part covers every item the old part
    covered; where the values cannot show that, it shows."""
    return (
        _gated(current, change)
        and acts(old, current)
        and _by_sender(old.scope)
        and _falls_to_setting(old, change)
    )


def _falls_to_setting(old: Part, change: Setting) -> bool:
    """Whether some item the old part covered, removed or narrowed, may fall to the setting's own
    level under `change`, and that level does it without asking (`setting_acts`). An item another
    part of `change` covers is decided by the parts that cover it (deciding R-169, R-171), so none
    falls where another part covers every item the old part covered; where the values cannot show
    that, some may."""
    return setting_acts(change) and not _covered_by_another(old, change)


def _covered_by_another(old: Part, change: Setting) -> bool:
    """Whether another part of `change` covers every item the old part covered, judged from the
    values alone, so that none of them falls to the setting's own level (deciding R-171)."""
    return any(other.id != old.id and _covers_all(other, old) for other in change.parts)


def _covers_all(outer: Part, inner: Part) -> bool:
    """Whether `outer` covers every item `inner` covers, judged from the values alone: each of
    `outer`'s conditions holds one of `inner`'s within it."""
    return all(any(_within(mine, theirs) for mine in inner.scope) for theirs in outer.scope)


def _names_all(outer: tuple[Condition, ...], inner: tuple[Condition, ...]) -> bool:
    """Whether `outer` names every address and domain `inner` names (`scope_names`, R-181)."""
    domains = {
        str(v).lower()
        for c in outer
        if c.kind is ConditionKind.SENDER_DOMAIN
        for v in c.values
    }
    for condition in inner:
        if condition.kind not in _NAMING_KINDS:
            continue
        for value in condition.values:
            if condition.kind is ConditionKind.SENDER_DOMAIN:
                if str(value).lower() not in domains:
                    return False
            elif not scope_names(outer, str(value)):
                return False
    return True


def _narrowed(old: Part, new: Part) -> bool:
    """Whether the part covers fewer items than before: some condition of the new scope holds no
    condition of the old one within it. The conditions of a scope all hold."""
    return any(not any(_within(was, now) for was in old.scope) for now in new.scope)


def _overlaps_done(held: Part, change: Setting) -> bool:
    """Whether work done without asking may cover some of the items `held` held back: the
    setting's own items at "done" where they fall to them (`_falls_to_setting`), or a part that
    acts and is not shown apart from it by sender."""
    return _falls_to_setting(held, change) or any(
        p.id != held.id and acts(p, change) and not _disjoint(p.scope, held.scope)
        for p in change.parts
    )


def _disjoint(first: tuple[Condition, ...], second: tuple[Condition, ...]) -> bool:
    """Whether no item can match both scopes, as far as their senders show it."""
    return any(_senders_apart(a, b) for a in first for b in second)


_SENDER_KINDS = frozenset({ConditionKind.SENDER_ADDRESS, ConditionKind.SENDER_DOMAIN})


def _senders_apart(a: Condition, b: Condition) -> bool:
    if a.kind not in _SENDER_KINDS or b.kind not in _SENDER_KINDS:
        return False
    if a.kind is b.kind is ConditionKind.SENDER_ADDRESS:
        return not ({str(v).lower() for v in a.values} & {str(v).lower() for v in b.values})
    # As `Condition.matches` reads a sender's domain: after the last `@`, in any case.
    def domains(c: Condition) -> set[str]:
        return {str(v).rpartition("@")[2].lower() for v in c.values}

    return not (domains(a) & domains(b))


def _scope_pieces(old: Part, new: Part, who: str) -> list[str]:
    """Each condition of the old scope that no condition of the new one keeps within it. The
    conditions of a scope all hold, so one inside the old condition is enough."""
    lines: list[str] = []
    for before in old.scope:
        if any(_within(after, before) for after in new.scope):
            continue
        if any(after.kind is before.kind or frozenset({after.kind, before.kind}) == _SENDER_KINDS for after in new.scope):
            lines.append(f"{who} covers more by {before.kind}")
        else:
            lines.append(f"{who} no longer limited by {before.kind}")
    return lines


def _within(inner: Condition, outer: Condition) -> bool:
    """Whether every item `inner` matches, `outer` matches too, judged from the values alone."""
    if inner.kind is ConditionKind.SENDER_ADDRESS and outer.kind is ConditionKind.SENDER_DOMAIN:
        # As `Condition.matches` reads a sender's domain: after the last `@`, in any case.
        domains = {str(v).lower() for v in outer.values}
        return all(str(v).rpartition("@")[2].lower() in domains for v in inner.values)
    if inner.kind is not outer.kind:
        # No other pair of kinds contains one another: each reads a different detail of the item.
        return False
    match inner.kind:
        case ConditionKind.TIME_WINDOW:
            return all(
                any(_window_within(i, o) for o in outer.values if isinstance(o, TimeWindow))
                for i in inner.values
                if isinstance(i, TimeWindow)
            )
        case ConditionKind.COUNT | ConditionKind.DAYS_IN_FOLDER:
            return _least(inner) >= _least(outer)
        case ConditionKind.SUBJECT_WORDS:
            # Each phrase of `inner` must hold every word of some phrase of `outer`.
            return all(
                any(_words(o) <= _words(i) for o in outer.values) for i in inner.values
            )
        case _:
            return {str(v).lower() for v in inner.values} <= {str(v).lower() for v in outer.values}


def _words(value: object) -> set[str]:
    return set(str(value).lower().split())


def _least(condition: Condition) -> int:
    return min(v for v in condition.values if isinstance(v, int))


def _minutes(window: TimeWindow) -> list[tuple[int, int]]:
    start = window.start.hour * 60 + window.start.minute
    end = window.end.hour * 60 + window.end.minute
    return [(start, end)] if start <= end else [(start, 24 * 60), (0, end)]


def _window_within(inner: TimeWindow, outer: TimeWindow) -> bool:
    return all(
        any(o_start <= i_start and i_end <= o_end for o_start, o_end in _minutes(outer))
        for i_start, i_end in _minutes(inner)
    )


def _inside_stricter(part: Part, parts: tuple[Part, ...]) -> bool:
    """A stricter part covers every item `part` covers, so `part` never decides (deciding R-169,
    R-155). Where the values cannot show it, the part is taken as not inside."""
    return any(
        other is not part
        and _RANK[held_level(other)] < _RANK[held_level(part)]
        and all(any(_within(mine, theirs) for mine in part.scope) for theirs in other.scope)
        for other in parts
    )


def confirm[T: (Setting, NamedValue)](
    store: SettingsStore, marked: NeedsConfirmation[T], at: datetime
) -> T:
    """Stores a change he confirmed on FR-72's prompt, by the route it was proposed on, and returns
    it as stored (confirmation R-150): as `as_confirmed` gives it, and as his where it came by his
    route (`as_made`)."""
    current = _current(store, marked.change)
    confirmed = with_unseen(as_confirmed(marked), _read(store, marked.change, marked.route), current)
    change = as_made(confirmed, current, marked.route, at)
    if isinstance(change, NamedValue):
        return store.write_named(change, marked.route, at)
    return store.write(change, marked.route, at)


def as_confirmed[T: (Setting, NamedValue)](marked: NeedsConfirmation[T]) -> T:
    """The change as `confirm` stores it, which FR-72's prompt shows (confirmation R-95): a return
    or a lapse from his value that brought a member back marked waiting (Q-188, Q-189) without
    that mark, since his confirmation is what it waits for (R-151); a mark the setting he was
    asked about already held stays, for the update's own prompt."""
    change = marked.change
    if isinstance(change, NamedValue) or marked.current is None:
        return change
    assert isinstance(marked.current, Setting)
    own, parts = _brought_back(marked.current, change)
    return replace(
        change,
        waiting=change.waiting and not own,
        parts=tuple(replace(p, waiting=False) if p.id in parts else p for p in change.parts),
    )


def held_return_stands(marked: NeedsConfirmation[Setting], now: Setting | None) -> bool:
    """Whether a held return or lapse, the timer's change `marked`, still stands, so that his
    answer to its prompt can apply (R-165; the third review of Q-187 to Q-189, item 1): what it
    would store equals what the return or lapse gives now, `now`, the timer's change for the
    setting's latest version from the one site (`settings.ends.setting_ends_reached`), or None
    where it gives none. Both are compared as `confirm` would store them (`as_confirmed`): the
    setting's own fields, and every part not his, without versions. A later update's kept default
    that changes either, or a version stored since that leaves no such change, makes it no longer
    stand."""
    if now is None:
        return False
    would = as_confirmed(marked)
    gives = as_confirmed(NeedsConfirmation(now, marked.route, marked.current, marked.added))
    return _stored_as(would) == _stored_as(gives)


def _stored_as(setting: Setting) -> tuple[Setting, tuple[Part, ...]]:
    """A return's or lapse's own fields and its parts not his, without versions: what is compared
    to tell whether it still stands."""
    parts = tuple(
        replace(p, version=0) for p in setting.parts if p.source.kind is not SourceKind.HIM
    )
    return _own_only(setting), parts


def _own_only(setting: Setting) -> Setting:
    """The setting's own fields, as a return takes them from its default: no version, end or
    part."""
    return replace(setting, version=0, end=None, parts=(), ended=False)


def propose[T: (Setting, NamedValue)](
    store: SettingsStore, change: T, route: Route, at: datetime
) -> T | NeedsConfirmation[T]:
    """Stores `change` at once with its route and time, and returns it as stored with its new
    version; or, for a change that lets gated work be done without asking where it was not before,
    stores nothing and returns it marked for FR-72's prompt (confirmation R-150, R-155). Raises
    `ChangeRefused`, and stores nothing, for a route that is not one of `Route`'s, the routes core
    lists (project R-131)."""
    if type(route) is not Route:  # a caller typed loosely may pass any string (R-131)
        raise ChangeRefused(f"{route!r} is not a route by which a setting changes")
    current = _current(store, change)
    change = with_unseen(change, _read(store, change, route), current)
    if needs_prompt(current, change):
        return NeedsConfirmation(change, route, current, widenings(current, change))
    change = as_made(change, current, route, at)
    if isinstance(change, NamedValue):
        return store.write_named(change, route, at)
    return store.write(change, route, at)


def as_made[T: (Setting, NamedValue)](
    change: T, current: T | None, route: Route, at: datetime
) -> T:
    """His change as stored: what it sets is his, with when he made it, whatever source the value
    it was built from carried (R-164, R-165; meta's reviews of 7763f0e9, item 1, and of 1d99ee6b,
    items 1 and 2). A change is his where it comes by the dashboard's route, which builds it from
    the value as read, or carries him as its source, as a session's offer does. What it leaves as
    stored keeps the stored source, so that an update still reaches it and a resend that changes
    nothing stores no new version: a setting's own fields, apart from its parts, and each part,
    judged apart. A part the stored setting holds and his change leaves out is his removal, and its
    ID goes into `removed` (its callers first add back, by `with_unseen`, each part stored since
    the version he read, which is not his removal), so that an update does not add it back; a part his change holds whose
    ID is in `removed` takes it out, since he added it again. A change that removes nothing and
    adds nothing back leaves `removed` as stored. The setting's own source is judged without
    `removed`, as without its parts, so that removing a part leaves the setting's own fields to
    updates (meta's review of 1d99ee6b, item 2). A named value is set whole, so it is his even
    where it sets the value stored, unless that is his already, as R-142's value set to its first
    default once was. Other routes' changes keep the source they carry, and add nothing to
    `removed`: setup, an update and the timer store values that are not his."""
    if route is not Route.DASHBOARD and change.source.kind is not SourceKind.HIM:
        return change
    # An offer carries when he made it; the dashboard's change, built from the value as read, does not.
    him = change.source if route is not Route.DASHBOARD else Source(SourceKind.HIM, at=at)
    if isinstance(change, NamedValue) or not isinstance(current, Setting):
        his = current is not None and current.source.kind is SourceKind.HIM
        return replace(change, source=_kept(change, current, him) if his else him)
    stored = {part.id: part for part in current.parts}
    parts = tuple(
        replace(p, source=_kept(p, stored.get(p.id), _his_source(p, route, him)))
        for p in change.parts
    )
    own = replace(change, parts=current.parts, removed=current.removed)
    held = {p.id for p in change.parts}
    removed = (set(current.removed) | (set(stored) - held)) - held
    return replace(
        change, source=_kept(own, current, him), parts=parts, removed=tuple(sorted(removed))
    )


def with_unseen[T: (Setting, NamedValue)](change: T, read: T | None, current: T | None) -> T:
    """His change with each part the stored setting holds that he did not see added back as stored:
    a part whose ID neither the version he read, `read`, nor his change holds, as one an update
    stored after his read (meta's review of bfc45188, item 1). His change neither removes nor
    keeps such a part, so it stays with its stored source; a part he read and left out is still
    his removal (`as_made`). Where the version he read is not known, `read` None, the change is
    left as it is, as built from the setting as it stands."""
    if not isinstance(change, Setting) or not isinstance(current, Setting):
        return change
    if not isinstance(read, Setting):
        return change
    seen = {p.id for p in read.parts} | {p.id for p in change.parts}
    unseen = tuple(p for p in current.parts if p.id not in seen)
    if not unseen:
        return change
    return replace(change, parts=(*change.parts, *unseen))


def _read[T: (Setting, NamedValue)](store: SettingsStore, change: T, route: Route) -> T | None:
    """The version of the setting his change was built from, the version it carries, or None where
    it is not his change (`as_made`'s routes) or that version is not stored."""
    if not isinstance(change, Setting):
        return None
    if route is not Route.DASHBOARD and change.source.kind is not SourceKind.HIM:
        return None
    try:
        return store.at_version(change.id, change.version)
    except UnknownSetting:
        return None


def _his_source(part: Part, route: Route, him: Source) -> Source:
    """The source a part his change sets is stored with: one that carries him keeps its own time,
    outside the dashboard's route, as an offer's parts do; else `him`."""
    if route is not Route.DASHBOARD and part.source.kind is SourceKind.HIM:
        return part.source
    return him


def _kept[V: (Setting, NamedValue, Part)](value: V, stored: V | None, him: Source) -> Source:
    """The stored source where `value` sets nothing `stored` does not hold already, else `him`."""
    if stored is not None and replace(value, source=stored.source, version=stored.version) == stored:
        return stored.source
    return him


def _current[T: (Setting, NamedValue)](store: SettingsStore, change: T) -> T | None:
    try:
        if isinstance(change, NamedValue):
            return store.named(change.id)
        return store.current(change.id)
    except UnknownSetting:
        return None
