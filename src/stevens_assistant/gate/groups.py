"""The group's count and prompt: `confirm_group`'s steps 1 to 5 (Stevens project,
`docs/areas/assistant/areas/many-items/design/group-approval.md`; many-items R-93, R-207 to R-209,
R-240), and a held line as text for the gate's store."""

from __future__ import annotations

import json
from base64 import b64decode, b64encode
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, cast

from stevens_assistant import deciding, settings
from stevens_assistant.calls import Attachment, Call, Effect
from stevens_assistant.gate import held
from stevens_assistant.gate.prompts import (
    Field,
    GroupAddress,
    GroupLeft,
    GroupLine,
    GroupShown,
    Prompt,
    PromptKind,
    PromptNotBuilt,
    Text,
    build_prompt,
    group_fields,
    plain,
)
from stevens_assistant.gate.reached import Untold, addresses_reached
from stevens_assistant.records import ItemShown, LeftForHimReason, ShownKind


@dataclass(frozen=True)
class Line:
    """One call of a run, built and not yet submitted (group-approval design, Data). A maker builds
    no line for an action that would change nothing (R-240)."""

    call: Call
    effect: Effect
    """The call's effect, as its maker gives it. `build_group_prompt` computes it again with the
    `effect_of` `core` gives, the effect `Writes.submit` computes (for a call carrying its reads,
    `writes.effects.effect_after_read(call, effect_of(call.command, work_folder))`), which `gate`
    cannot import (CH-153), and refuses a line whose effect differs, since the prompt names whom a call reaches by its effect
    and the approval's digest does not cover it."""
    counted_as: str
    """The kind of action R-240 counts the line under, such as "moved to Receipts", or the rule's
    text where code gives each item its own value by one rule. Required, so no count or approving
    label is blank."""
    undo: str
    """Where the item goes and how it can be reversed, or that it cannot be (R-208). Required, so no
    undo line is blank."""
    action: deciding.Action | None = None
    """What the call's maker gives `deciding`; None where no setting can approve it."""
    step_only: bool = False
    """The item changes only as a step of carrying out the request, such as a rule whose order a
    move shifts; it is not counted (R-93)."""
    asks_him: bool = False
    """A setting's part is set to ask him before this action though the gate does not gate it, such
    as a move to a folder (project R-129; `move-marketing-out-of-inbox`, extension 1b). Counted as
    gated, and it brings the group's prompt even alone."""
    shown: ItemShown | None = None
    """How the line's item is shown, for a run's end that lists it not finished (reports R-216,
    R-241); None for a line that names no item yet."""
    needs_earlier: bool = False
    """The line's change depends on the changes of the lines before it on the group, such as the
    deletion of a duplicate contact after the merge into the one kept: `release` takes it only where
    every earlier line was done (group-runs design, "Order of steps", A3)."""

    def __post_init__(self) -> None:
        if not self.counted_as.strip() or not self.undo.strip():
            raise ValueError("a line's counted_as and undo are never blank (R-208, R-240)")


@dataclass(frozen=True)
class Scope:
    """The scope R-208 sets: the folder, senders and age, as the setting gives it or as the
    assistant read his request."""

    text: str
    """Where `his_request_read`, a model's words, which the prompt holds as `Text`; otherwise built
    by code from the setting's parts alone, such as its folder, senders and age, which the prompt
    shows as a plain value."""
    his_request_read: bool
    """True where it is the assistant's reading of his request, which the prompt marks so."""


@dataclass(frozen=True)
class Left:
    """An item the run left for him, shown on the group's prompt as left and not counted."""

    item: str
    shown: ItemShown
    """The details that name it, typed (records `ItemShown`)."""
    reason: LeftForHimReason


@dataclass(frozen=True)
class NoGroup:
    """No group's prompt is needed: each line goes through `Run.submit` on its own."""

    set_apart: tuple[Line, ...] = ()
    """Lines whose call repeats one with an unknown outcome (approvals R-127): kept off the count,
    not submitted, and listed by the run as not finished."""
    not_offered: tuple[Line, ...] = ()
    """Lines that ask him (`Line.asks_him`) though their action is not gated, which 0.1.0 cannot put
    to him: only the group asks him about such a line, and the group path is off
    (`gate.approvals.GROUPS_ON`). Not submitted, and listed by the run as not finished,
    `NotDoneReason.NOT_SHOWN`. Always empty while groups are on."""


@dataclass(frozen=True)
class GroupWaiting:
    """The group's prompt is open and every line is held, committed in the gate's store; nothing is
    submitted."""

    prompt_number: int
    """The group's number, which is its prompt's number."""
    held: tuple[Line, ...]
    """The lines held on the group, in order, so that the run lists each item waiting on the group's
    prompt (`Run.wait_for`)."""
    deletions: int
    """How many deletions for good are held behind the group: none in 0.1.0, which offers no
    deletion for good (cut B, E8.3 outcome 4); kept for 0.2's warning after the group."""
    set_apart: tuple[Line, ...] = ()
    """As `NoGroup.set_apart`: not on the group, and listed by the run as not finished."""


@dataclass(frozen=True)
class GroupAnswer:
    """His answer to a group's prompt, as the gate hands it to `release` (group-approval design,
    Data), whether he answered it now or `hand_back` hands it back after a restart."""

    number: int
    """The group's number, which is its prompt's number."""
    run_id: str
    """The run that put the group to him, which may have ended since."""
    setting_id: str | None
    approved: bool
    lines: tuple[Line, ...] = ()
    """On approval, the held lines not yet taken, in order, none of them a deletion for good, which
    waits behind the group for its own warning (approvals R-156); none on a refusal."""
    lapses: datetime | None = None
    """On approval, when it lapses; `release` submits no line after it."""
    check: str | None = None
    """The name of the maker's check given to `confirm_group`, or None: `release` runs the check of
    that name among `Runs`'s checks before it takes the first line (group-runs design, "Order of
    steps", A3). A name, so that `hand_back` still gives it after a restart."""

    def __post_init__(self) -> None:
        if not self.approved and (self.lines or self.lapses is not None):
            raise ValueError("a refused group releases no line and has no lapse time")
        if self.approved and self.lapses is None:
            raise ValueError("an approved group has its lapse time")
        if any(line.effect is Effect.DELETING_FOR_GOOD for line in self.lines):
            raise ValueError("a group releases no deletion for good (approvals R-156)")


class Numbers(Protocol):
    """The two named values the group reads, as `settings.Current` gives them from his settings
    store, so that what he set holds (many-items R-93; approvals R-157). `core` gives the gate its
    `Current`; with none, the gate reads the first defaults through `settings`."""

    def confirm_once_above_count(self) -> int: ...

    def prompt_items_shown(self) -> int: ...


def count_items(lines: Sequence[Line]) -> int:
    """The items, not the changes, the lines would change, create, send or remove: distinct item
    IDs, leaving out `step_only` lines and deletions for good; a line naming no item counts one."""
    items: set[str] = set()
    unnamed = 0
    for line in lines:
        if line.step_only or line.effect is Effect.DELETING_FOR_GOOD:
            continue
        named = {each.item for each in line.call.items}
        if named:
            items |= named
        else:
            unnamed += 1
    return len(items) + unnamed


def group_needed(count: int, gated: int, asks_him: bool, above: int | None = None) -> bool:
    """Where the count passes the set number, two or more lines are gated and approved by no
    setting, a line with `asks_him` counted as gated, or any line has `asks_him`, since no other
    prompt would ask him about it (R-93, R-207). `above` is the set number as `Numbers` gives it;
    with none, the first default (`settings.confirm_once_above_count`)."""
    number = settings.confirm_once_above_count() if above is None else above
    return count > number or gated >= 2 or asks_him


def build_group_prompt(
    lines: Sequence[Line],
    scope: Scope | None,
    left: Sequence[Left],
    outside: Callable[[str], bool],
    contacts: Callable[[str], str | None],
    effect_of: Callable[[Call], Effect],
    shown_first: int | None = None,
) -> Prompt:
    """The group's prompt (R-208, R-209, R-240), deletions for good and set-apart lines already taken
    off. `outside` tells whether an address is outside his organisation (deciding R-182); `contacts`
    gives the name his contacts give an address, or None. `effect_of` is what `core` gives the gate,
    `lambda call: writes.effects.effect_of(call.command, work_folder)`, the effect `Writes.submit`
    computes, which `gate`, ranked below `writes`, cannot import (CH-153): a line
    whose `effect` differs from `effect_of(line.call)` raises `PromptNotBuilt` before anything else
    is built for it, since the prompt names whom a call reaches by its effect and the approval's
    digest does not cover the effect (group-approval design, Interface), and so does one for which
    `effect_of` raises. Its `fields` hold the whole group, flattened in the design's order, so that
    every place that shows or records a prompt shows it all; `Prompt.group` holds the same in parts. Each line is its call's own prompt with the names
    an action carries left out, and its heads-up its own. Raises `PromptNotBuilt` where a line's
    call cannot be shown, does not say whom it reaches (`gate.reached`), or has an own prompt with
    choices or one that cannot be put off, which the group's one approving control cannot stand for
    (R-209). `shown_first` is how many lines show before the whole list, as `Numbers` gives it;
    with none, the first default (`settings.prompt_items_shown`)."""
    if shown_first is None:
        shown_first = settings.prompt_items_shown()
    built: list[tuple[GroupLine, tuple[str, ...]]] = []
    for line in lines:
        try:
            computed = effect_of(line.call)
        except Exception as error:
            raise PromptNotBuilt(
                "a line whose effect cannot be computed is not put on a group"
            ) from error
        if computed != line.effect:
            raise PromptNotBuilt(
                "a line whose effect is not its call's is not put on a group, since the prompt"
                " names whom a call reaches by its effect (group-approval design, Interface)"
            )
        own = build_prompt(line.call, line.effect, carried_names=False)
        if own.choices or not own.can_put_off:
            raise PromptNotBuilt(
                "a call whose own prompt offers choices, or stays until he answers it, is not put"
                " on a group (many-items R-209)"
            )
        try:
            reached = addresses_reached(line.call, line.effect)
        except Untold:
            raise PromptNotBuilt("a call is put on a group only with whom it reaches") from None
        group_line = GroupLine(
            own.fields, plain(line.undo), any(map(outside, reached)), heads_up=own.heads_up
        )
        built.append((group_line, reached))
    built.sort(key=lambda each: not each[0].outside)  # Stable: outside first, else in order.
    counts = _counts(lines)
    group = GroupShown(
        scope=_scope_shown(scope),
        scope_is_his_request_read=scope is not None and scope.his_request_read,
        counts=counts,
        lines=tuple(each[0] for each in built),
        shown_first=shown_first,
        left=tuple(GroupLeft(plain(each.shown.text()), each.reason.value) for each in left),
        addresses=_addresses((a for each in built for a in each[1]), outside, contacts),
        approve_label=_approve_label(counts),
    )
    return Prompt(PromptKind.GROUP, group_fields(group), group=group)


def _scope_shown(scope: Scope | None) -> str | Text | None:
    """A request's scope as the assistant read it is a model's words, so it is `Text`; a setting's
    is built by code from the setting's parts, so a plain value."""
    if scope is None:
        return None
    return Text(scope.text) if scope.his_request_read else plain(scope.text)


def _counts(lines: Sequence[Line]) -> tuple[tuple[str, int], ...]:
    """One count for each `counted_as`, shown as a plain value, in the order first met: the distinct
    items its lines name, a line naming no item counting one, `step_only` lines left out (R-93,
    R-240)."""
    items: dict[str, set[object]] = {}
    for at, line in enumerate(lines):
        if line.step_only:
            continue
        named = {each.item for each in line.call.items} or {at}
        items.setdefault(plain(line.counted_as), set()).update(named)
    return tuple((kind, len(named)) for kind, named in items.items())


def _addresses(
    reached: Iterator[str], outside: Callable[[str], bool], contacts: Callable[[str], str | None]
) -> tuple[GroupAddress, ...]:
    """Each address once, whatever its case, with only the name his contacts give it, both shown as
    plain values, those outside his organisation first (deciding R-182)."""
    found: dict[str, str] = {}
    for address in reached:
        found.setdefault(address.casefold(), address)
    shown = [
        GroupAddress(plain(a), None if (name := contacts(a)) is None else plain(name), outside(a))
        for a in found.values()
    ]
    return tuple(sorted(shown, key=lambda each: not each.outside))


def _approve_label(counts: tuple[tuple[str, int], ...]) -> str:
    """The approving control's name, by its actions and counts (R-209), such as "Approve: 200 moved
    to Archive, 14 moved to Deleted Items"."""
    return "Approve: " + ", ".join(f"{count} {kind}" for kind, count in counts)



# A held line, and the group's prompt, as text for the gate's store (group-approval design, Data:
# "each held line whole, so that `hand_back` can rebuild it after a restart").


def line_to_text(line: Line) -> str:
    """The line whole: its call as `held` keeps a call, and every other field."""
    return json.dumps(
        {
            "call": held.to_text(line.call),
            "effect": line.effect.value,
            "counted_as": line.counted_as,
            "undo": line.undo,
            "action": None if line.action is None else deciding.action_body(line.action),
            "step_only": line.step_only,
            "asks_him": line.asks_him,
            "shown": None if line.shown is None else _shown_body(line.shown),
            "needs_earlier": line.needs_earlier,
        }
    )


def line_from_text(text: str) -> Line:
    body = json.loads(text)
    return Line(
        call=held.from_text(body["call"]),
        effect=Effect(body["effect"]),
        counted_as=body["counted_as"],
        undo=body["undo"],
        action=None if body["action"] is None else deciding.action_from(body["action"]),
        step_only=body["step_only"],
        asks_him=body["asks_him"],
        shown=None if body["shown"] is None else _shown_from(body["shown"]),
        needs_earlier=body["needs_earlier"],
    )


def group_to_text(group: GroupShown) -> str:
    """The group's prompt in parts, as he was shown it, so that `open_prompts` gives the same prompt
    after a restart and the record of his answer keeps what he saw."""
    return json.dumps(
        {
            "scope": None if group.scope is None else _value_body(group.scope),
            "scope_is_his_request_read": group.scope_is_his_request_read,
            "counts": [list(each) for each in group.counts],
            "lines": [
                {
                    "fields": [_field_body(each) for each in line.fields],
                    "undo": line.undo,
                    "outside": line.outside,
                    "heads_up": list(line.heads_up),
                }
                for line in group.lines
            ],
            "shown_first": group.shown_first,
            "left": [[each.shown_as, each.reason] for each in group.left],
            "addresses": [[each.address, each.name, each.outside] for each in group.addresses],
            "approve_label": group.approve_label,
        }
    )


def group_from_text(text: str) -> GroupShown:
    body = json.loads(text)
    scope = body["scope"]
    return GroupShown(
        scope=None if scope is None else cast(str | Text, _value_from(scope)),
        scope_is_his_request_read=body["scope_is_his_request_read"],
        counts=tuple((str(kind), int(count)) for kind, count in body["counts"]),
        lines=tuple(
            GroupLine(
                tuple(_field_from(each) for each in line["fields"]),
                line["undo"],
                line["outside"],
                tuple(line["heads_up"]),
            )
            for line in body["lines"]
        ),
        shown_first=body["shown_first"],
        left=tuple(GroupLeft(shown_as, reason) for shown_as, reason in body["left"]),
        addresses=tuple(
            GroupAddress(address, name, outside) for address, name, outside in body["addresses"]
        ),
        approve_label=body["approve_label"],
    )


def _field_body(field: Field) -> dict[str, Any]:
    return {
        "name": field.name,
        "values": [_value_body(each) for each in field.values],
        "in_list": field.in_list,
    }


def _field_from(body: dict[str, Any]) -> Field:
    return Field(body["name"], tuple(_value_from(each) for each in body["values"]), body["in_list"])


def _value_body(value: str | Text | Attachment) -> Any:
    """A plain value as a string; a `Text` and an attachment tagged, since each is shown its own
    way and the record keeps a hash of each."""
    match value:
        case Text(words):
            return {"text": words}
        case Attachment(name, content):
            return {"attachment": name, "content": b64encode(content).decode("ascii")}
        case str():
            return value


def _value_from(body: Any) -> str | Text | Attachment:
    if isinstance(body, str):
        return body
    tagged = cast(dict[str, str], body)
    if "text" in tagged:
        return Text(tagged["text"])
    return Attachment(tagged["attachment"], b64decode(tagged["content"]))


def _shown_body(shown: ItemShown) -> dict[str, Any]:
    return {
        "kind": shown.kind.value,
        "title": shown.title,
        "when": shown.when.isoformat(),
        "sender": shown.sender,
    }


def _shown_from(body: dict[str, Any]) -> ItemShown:
    return ItemShown(
        ShownKind(body["kind"]), body["title"], datetime.fromisoformat(body["when"]), body["sender"]
    )
