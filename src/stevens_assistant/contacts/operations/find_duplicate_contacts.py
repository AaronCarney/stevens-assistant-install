"""`find_duplicate_contacts`, which finds the sets of his contacts that appear to be one person and
puts each to him through the gate as a group of its own, and `contact_set_recorder`, whose
`contact_set_answered` records what became of one (Stevens project,
`docs/design/chains/find-duplicate-contacts.md`; assistant R-186, R-187; many-items R-93, R-208;
E8.5 outcome 9).

The choices where the chain file and the lead's decisions leave them open are (E8.5):
- Extension 3a, the near-match candidates, is not built: how they are found is open (Q-117), so the
  chain goes from `find_contact_sets` to `drop_known_sets`.
- Each set is one run of his request and one group (`gate.confirm_group`), so that his approval
  reaches the gate and `Runs` carries the lines out. Its lines are the write on the kept contact,
  where the merge adds anything, then the deletion of each other contact. Each asks him, has no
  action, since no setting approves a merge, and carries the version the copy's read of its
  contact gave, so that the copy and the check read a contact by one route. The merge cannot be
  undone by the assistant yet.
- A set is recorded as waiting, then its copy saved, and only then is its group opened. A copy that
  cannot be saved, or holds a contact with no version, records the set as failed. A contact whose
  listed version differs from the copy's, or a group that cannot be opened, records it as lapsed.
  The next finding puts either again, and the other sets go on (5a).
- A set is carried out whole or not at all: a group that sets a line apart is withdrawn and the set
  lapses. Where it cannot be withdrawn the set stays waiting, so that his answer records it (5a).
- Before anything is taken, `contact_set_check` stops the whole set where the lines released are
  not exactly the waiting set's, or a contact changed or is gone since he was shown it.
- A set stays waiting until his answer, so that a finding meanwhile does not put it again. An
  approved set reads as approved only where every line has a done outcome; else it is failed.
- The copy of a set he turns down, or whose merge fails, stays.
- The runs, the gate, the copies and the reads are passed in, since the core wires them.
- The chain is here, not in `chains`, because its steps are `contacts.operations`', which ranks
  above `chains` (CH-153), as `move_marketing_out_of_inbox`'s are in `mail.operations`.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, fields
from datetime import date, datetime
from typing import Protocol, cast

from stevens_assistant.calls import Asker, Call
from stevens_assistant.chains import Branch, Case, Chain, Kind, Step
from stevens_assistant.chains.runs import (
    ItemOutcome,
    ItemState,
    NotDoneReason,
    RunKind,
)
from stevens_assistant.contacts.operations.merge import MergeCopies, save_contact_set
from stevens_assistant.contacts.operations.sets import (
    ContactSet,
    KnownSets,
    MergedFields,
    NoNewSet,
    SetsToPut,
    close_duplicate_finding,
    drop_known_sets,
    find_contact_sets,
    merged_fields,
)
from stevens_assistant.contacts.primitives import Submit, read_contact
from stevens_assistant.contacts.primitives.changes import (
    ContactFields,
    EmailAddress,
    PostalAddress,
    change_contact_call,
    delete_contact_call,
)
from stevens_assistant.contacts.primitives.reads import Contact
from stevens_assistant.gate import (
    GroupAnswer,
    GroupWaiting,
    Left,
    Line,
    NoGroup,
    Scope,
)
from stevens_assistant.m365.errors import NotFoundOrInvalid
from stevens_assistant.records import ContactSetAlreadyAnswered, ContactSetAnswer
from stevens_assistant.writes.effects import effect_of

__all__ = [
    "CONTACT_SET_CHECK",
    "ConfirmGroup",
    "ContactSetRecords",
    "Found",
    "SetRequest",
    "SetRun",
    "StartRun",
    "contact_set_check",
    "contact_set_recorder",
    "contact_set_scope",
    "find_duplicate_contacts",
]

_log = logging.getLogger(__name__)

CONTACT_SET_CHECK = "contact_set_unchanged"
"""The name of `contact_set_check`'s check, which a set's group keeps across a restart."""


class ContactSetRecords(Protocol):
    """The five methods of `Records` this module calls."""

    def put_contact_set(
        self,
        contact_ids: Collection[str],
        run_id: str,
        time: datetime,
        line_ids: Sequence[str],
    ) -> int: ...

    def contact_set_lines(self, run_id: str) -> tuple[str, ...]: ...

    def waiting_set_lines(self, contact_id: str) -> tuple[str, ...] | None: ...

    def answer_contact_set(
        self, run_id: str, answer: ContactSetAnswer, time: datetime
    ) -> None: ...

    def known_contact_sets(self) -> KnownSets: ...


class SetRun(Protocol):
    """What the finding uses of `chains.runs.Run`."""

    id: str

    def __enter__(self) -> SetRun: ...

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: object
    ) -> None: ...

    def wait_for(self, group: GroupWaiting) -> None: ...

    def not_finished(self, item: str, reason: NotDoneReason) -> None: ...


class StartRun(Protocol):
    """`Runs.start`."""

    def __call__(
        self, kind: RunKind, setting_id: str | None = None, scope: Scope | None = None
    ) -> SetRun: ...


class ConfirmGroup(Protocol):
    """`Gate.confirm_group`."""

    def __call__(
        self,
        lines: Sequence[Line],
        scope: Scope | None,
        left: Sequence[Left],
        run_id: str,
        setting_id: str | None = None,
        check: str | None = None,
    ) -> NoGroup | GroupWaiting: ...


@dataclass(frozen=True)
class SetRequest:
    """What step 5 puts to him for one set: the set, with its reason, its contacts and the contact
    the merge would leave, what the merge writes on that contact and what it does not keep, the
    set's number in the records, and who asked for the finding."""

    number: int
    contact_set: ContactSet
    merged: MergedFields
    asked_by: Asker


@dataclass(frozen=True)
class Found:
    """What a finding put to him: each request whose group waits for him, the contacts held back,
    which are in no request (step 4), and each set, by its contacts' IDs, that could not be put. A
    set whose group set a line apart and could not be withdrawn is in `not_put` too, though its
    group is still open and his answer is still recorded (extension 5a)."""

    put: tuple[SetRequest, ...] = ()
    held_back: tuple[Contact, ...] = ()
    not_put: tuple[tuple[str, ...], ...] = ()


@dataclass(frozen=True)
class _Read:
    asked_by: Asker
    contacts: tuple[Contact, ...]


@dataclass(frozen=True)
class _Sets:
    asked_by: Asker
    sets: tuple[ContactSet, ...]


@dataclass(frozen=True)
class _ToPut:
    asked_by: Asker
    to_put: SetsToPut


_FIELD_WORDS = {
    "generation": "name suffix",
    "title": "name title",
    "company_name": "company",
    "business_home_page": "business web page",
    "assistant_name": "assistant",
    "im_addresses": "IM addresses",
    "personal_notes": "note",
}
"""The words he reads for the `ContactFields` names whose own words would say less."""


def contact_set_scope(contact_set: ContactSet, merged: MergedFields) -> Scope:
    """What the set's group prompt shows as its scope (meta's review of E8.5, item 9): why the
    contacts were matched, each contact with its addresses and numbers, the one the merge keeps,
    what it writes on it and what it does not keep. Code builds it from the set alone, so it is not
    his request as read. It is one paragraph, because the prompt shows a plain value's line break as
    a code. Each value is quoted, so that one that reads as part of the text is not taken for it."""
    numbers = {each.item.item: at for at, each in enumerate(contact_set.contacts, 1)}
    kept = numbers[contact_set.kept.item.item]
    reasons = _listed(
        [
            f"the same {match.on} {_quoted(match.value)} (contacts "
            f"{_listed([str(numbers[item]) for item in match.contact_ids if item in numbers])})"
            for match in contact_set.matches
        ]
    )
    parts = [f"These contacts look like one person, by {reasons}."]
    for at, each in enumerate(contact_set.contacts, 1):
        emails = [email.address for email in each.emails]
        phones = [*each.business_phones, *each.home_phones]
        if each.mobile_phone is not None:
            phones.append(each.mobile_phone)
        name = _quoted(each.display_name) if each.display_name else "without a name"
        parts.append(
            f"Contact {at} is {name}, {_values('email address', 'email addresses', emails)},"
            f" {_values('phone number', 'phone numbers', phones)}."
        )
    deleted = [str(at) for at in numbers.values() if at != kept]
    noun = "contact" if len(deleted) == 1 else "contacts"
    parts.append(f"The merge keeps contact {kept} and deletes {noun} {_listed(deleted)}.")
    written = [
        f"{_FIELD_WORDS.get(field.name, field.name.replace('_', ' '))} {_written_value(value)}"
        for field in fields(merged.fields)
        if (value := getattr(merged.fields, field.name)) is not None
    ]
    if written:
        parts.append(
            f"Written on contact {kept}, each list whole as it will be: {'; '.join(written)}."
        )
    else:
        parts.append(f"Nothing is written on contact {kept}.")
    lost = [
        f"{each.detail} {_quoted(each.value)} of contact {numbers[each.contact_id]}"
        for each in merged.not_kept
    ]
    parts.append(f"Not kept: {'; '.join(lost) if lost else 'no other detail'}.")
    return Scope(" ".join(parts), his_request_read=False)


_LONGEST_VALUE = 300
"""The characters of one value the scope shows."""


def _quoted(value: object) -> str:
    """The value in quotes, one longer than `_LONGEST_VALUE` cut to its start and followed by its
    length (lead's ruling on the fix round), so that a long note neither goes whole into the gate's
    store nor pushes how to answer out of the chat."""
    text = str(value)
    shown = json.dumps(text[:_LONGEST_VALUE], ensure_ascii=False)
    if len(text) <= _LONGEST_VALUE:
        return shown
    return f"{shown} ({len(text)} characters in all; the whole is in the saved copy)"


def _listed(words: Sequence[str]) -> str:
    """The words as a sentence lists them."""
    return " and ".join((", ".join(words[:-1]), words[-1]) if len(words) > 1 else words)


def _values(one: str, many: str, values: Sequence[object]) -> str:
    if not values:
        return f"no {one}"
    return f"{one if len(values) == 1 else many} {_listed([_quoted(value) for value in values])}"


def _written_value(value: object) -> str:
    """A value of `ContactFields` as he reads it."""
    match value:
        case tuple():
            return _listed([_written_value(one) for one in cast(tuple[object, ...], value)])
        case EmailAddress(address=address, name=None):
            return _quoted(address)
        case EmailAddress(address=address, name=name):
            return f"{_quoted(address)} named {_quoted(name)}"
        case PostalAddress():
            parts = (getattr(value, part.name) for part in fields(value))
            return _quoted(", ".join(part for part in parts if part))
        case date():
            return value.isoformat()
        case _:
            return _quoted(value)


def contact_set_check(
    submit: Submit, records: ContactSetRecords
) -> Callable[[tuple[Line, ...]], NotDoneReason | None]:
    """The check `release` runs before it takes the first line of a set's group, registered among
    `Runs`'s checks as `CONTACT_SET_CHECK` (meta's review of E8.5, high 3; extensions 5a and 7b).

    It first gives `CHECK_NOT_COMPLETED`, reading no contact, unless the lines are exactly those
    of one waiting set, in its order, so that a group that set a line apart and could not be
    withdrawn deletes nothing (lead's ruling on the fix round). It then reads each line's contact
    fresh and gives `CHANGED` where one has another version than its line's call, or is gone (Graph
    answers 404). A read that fails otherwise, a 4xx refusal included, raises, which `release` takes as a check not completed."""

    def check(lines: tuple[Line, ...]) -> NotDoneReason | None:
        shown = tuple(item for line in lines for item in line.call.items)
        stored = records.waiting_set_lines(shown[0].item) if shown else None
        if stored != tuple(item.item for item in shown):
            _log.error("contact set check: the lines are not those of a waiting set")
            return NotDoneReason.CHECK_NOT_COMPLETED
        for line, item in zip(lines, shown, strict=True):
            try:
                now = read_contact(submit, item.item, line.call.asked_by)
            except NotFoundOrInvalid as error:
                if error.status == 404:
                    return NotDoneReason.CHANGED
                raise
            if now.item.version != item.version:
                return NotDoneReason.CHANGED
        return None

    return check


def _named(contact_set: ContactSet, merged: MergedFields) -> tuple[Contact, ...]:
    """The contacts the set's lines name, in their order: the kept contact where the merge adds
    anything, then each other contact."""
    kept = contact_set.kept
    others = (each for each in contact_set.contacts if each.item.item != kept.item.item)
    return (kept, *others) if merged.fields != ContactFields() else tuple(others)


def _lines(
    contact_set: ContactSet,
    merged: MergedFields,
    asked_by: Asker,
    versions: Mapping[str, str | None],
) -> tuple[Line, ...]:
    """The set's calls: the write on the kept contact, where the merge adds anything, then the
    deletion of each other contact, each with the version `versions` gives for its contact."""
    lines: list[Line] = []
    for each in _named(contact_set, merged):
        item = each.item.item
        if item == contact_set.kept.item.item:
            write = change_contact_call(item, merged.fields, asked_by, version=versions[item])
            lines.append(
                _line(
                    write,
                    "kept with the others' details added",
                    "its details before the merge are in a saved copy; the assistant cannot undo"
                    " the merge yet",
                )
            )
        else:
            delete = delete_contact_call(item, asked_by, version=versions[item])
            lines.append(
                _line(
                    delete,
                    "deleted as a duplicate",
                    "goes to Deleted Items, from which it can be restored",
                )
            )
    return tuple(lines)


def _line(call: Call, counted_as: str, undo: str) -> Line:
    """A line that asks him, so that a set of one line still brings the group's prompt (R-186)."""
    return Line(call, effect_of(call.command), counted_as, undo, asks_him=True)


def contact_set_recorder(
    *, records: ContactSetRecords, now: Callable[[], datetime]
) -> Callable[[GroupAnswer, tuple[ItemOutcome, ...]], None]:
    """Gives `contact_set_answered`, which records what became of the set whose run's group was
    answered (meta's review of E8.5, highs 1 and 2)."""

    def contact_set_answered(answer: GroupAnswer, outcomes: tuple[ItemOutcome, ...]) -> None:
        """Turned down where he refused, as `release` lists each line `REFUSED`; lapsed where a group
        not approved was withdrawn or stopped (meta's ruling on the outcome hook, point 4); approved where he approved, every outcome is done and
        each contact a line of the set names has one; else failed, as where a line was set apart or
        its outcome is missing. A run no set is of, and a set answered already, change nothing."""
        try:
            done = {each.item for each in outcomes if each.state is ItemState.DONE}
            if not answer.approved:
                refused = any(each.reason is NotDoneReason.REFUSED for each in outcomes)
                recorded = ContactSetAnswer.TURNED_DOWN if refused else ContactSetAnswer.LAPSED
            elif set(records.contact_set_lines(answer.run_id)) <= done and all(
                each.state is ItemState.DONE for each in outcomes
            ):
                recorded = ContactSetAnswer.APPROVED
            else:
                recorded = ContactSetAnswer.FAILED
            records.answer_contact_set(answer.run_id, recorded, now())
        except LookupError:
            _log.warning("no contact set is of the run %s", answer.run_id)
        except ContactSetAlreadyAnswered:
            _log.info("the contact set of the run %s was answered already", answer.run_id)

    return contact_set_answered


def find_duplicate_contacts(
    *,
    read_contacts: Callable[[Asker], Sequence[Contact]],
    records: ContactSetRecords,
    submit: Submit,
    copies: MergeCopies,
    start_run: StartRun,
    confirm_group: ConfirmGroup,
    withdraw: Callable[[Sequence[int]], object],  # `Gate.withdraw`; a group has no `taken`.
    now: Callable[[], datetime],
) -> Chain[Asker, Found | NoNewSet]:
    """Started with who asked: a setting's run at setup, or his request (step 1).
    `read_contacts` is `contacts.operations.sets.read_all_contacts` bound to `writes.submit`, and
    `submit` is `writes.submit`, which reads each contact for its copy. `copies` keeps the copies
    saved before merges, apart from the record of the product's work (R-187). `start_run` is
    `Runs.start`, `confirm_group` is `Gate.confirm_group` and `withdraw` is `Gate.withdraw`; none
    waits for his answer."""

    def begin(asked_by: Asker) -> Asker:
        return asked_by

    def read(asked_by: Asker) -> _Read:
        return _Read(asked_by, tuple(read_contacts(asked_by)))

    def find(done: _Read) -> _Sets:
        return _Sets(done.asked_by, find_contact_sets(done.contacts))

    def drop(done: _Sets) -> _ToPut:
        return _ToPut(done.asked_by, drop_known_sets(done.sets, records.known_contact_sets()))

    def close(done: _ToPut) -> NoNewSet:
        if done.to_put.held_back:
            _log.info(
                "duplicate finding: %d contacts held back, no new set",
                len(done.to_put.held_back),
            )
        return close_duplicate_finding()

    def put_each(done: _ToPut) -> Found:
        put: list[SetRequest] = []
        not_put: list[tuple[str, ...]] = []
        for each in done.to_put.sets:
            request = None
            try:
                merged = merged_fields(each)
                scope = contact_set_scope(each, merged)
                with start_run(RunKind.REQUEST, None, scope) as run:
                    request = put_one(run, scope, each, merged, done.asked_by)
            except Exception as error:  # noqa: BLE001 - one set must not stop the others.
                _log.error("duplicate finding: a set's run failed (%s)", type(error).__name__)
            if request is None:
                not_put.append(each.contact_ids)
            else:
                put.append(request)
        return Found(tuple(put), done.to_put.held_back, tuple(not_put))

    def put_one(
        run: SetRun,
        scope: Scope,
        contact_set: ContactSet,
        merged: MergedFields,
        asked_by: Asker,
    ) -> SetRequest | None:
        """The set's request where its group waits for him; None where it was not put."""
        line_ids = tuple(each.item.item for each in _named(contact_set, merged))
        put_at = now()
        number = records.put_contact_set(contact_set.contact_ids, run.id, put_at, line_ids)
        try:
            saved = save_contact_set(
                submit,
                copies,
                # The time keeps the name unique where the records store is rebuilt, restarting
                # its numbers, while the copies are kept (meta's review of E8.5, low 16).
                f"contact-set-{put_at:%Y%m%d%H%M%S%f}-{number}",
                contact_set.contact_ids,
                contact_set.kept.item.item,
                merged.fields,
                asked_by,
            )
        except Exception as error:  # noqa: BLE001 - a set without its copy is never put.
            _log.error("contact set %d: the copy was not saved (%s)", number, type(error).__name__)
            records.answer_contact_set(run.id, ContactSetAnswer.FAILED, now())
            # He is told, by the run's end listing each contact not finished (assistant R-187).
            # No `NotDoneReason` names a copy not saved; `ERROR` says the work ended in an error.
            for contact_id in contact_set.contact_ids:
                run.not_finished(contact_id, NotDoneReason.ERROR)
            return None
        # The copy read the contacts in the set's order.
        read = tuple(zip(contact_set.contacts, saved.contacts, strict=True))
        if any(copied.item.version is None for _, copied in read):
            _log.error("contact set %d: a contact has no version to check", number)
            records.answer_contact_set(run.id, ContactSetAnswer.FAILED, now())
            return None
        if any(listed.item.version not in (None, copied.item.version) for listed, copied in read):
            # Warned, not informed: were the list's and the read's versions ever to disagree, every
            # set would lapse here at every finding (lead's ruling on review 2).
            _log.warning("contact set %d: a contact changed since the finding", number)
            records.answer_contact_set(run.id, ContactSetAnswer.LAPSED, now())
            return None
        try:
            versions = {listed.item.item: copied.item.version for listed, copied in read}
            lines = _lines(contact_set, merged, asked_by, versions)
            group = confirm_group(lines, scope, (), run.id, None, check=CONTACT_SET_CHECK)
        except Exception as error:  # noqa: BLE001 - the next finding puts the set again.
            _log.error("contact set %d: no group opened (%s)", number, type(error).__name__)
            records.answer_contact_set(run.id, ContactSetAnswer.LAPSED, now())
            return None
        if isinstance(group, NoGroup):
            _log.error("contact set %d: the gate asked for no group", number)
            records.answer_contact_set(run.id, ContactSetAnswer.LAPSED, now())
            return None
        if group.set_apart:
            # A set is carried out whole or not at all: deleting without the write would lose
            # what it adds.
            _log.error("contact set %d: a line was set apart", number)
            try:
                withdraw((group.prompt_number,))
            except Exception as error:  # noqa: BLE001 - one set must not stop the others.
                # The group is still open, so the set stays waiting for his answer to record it.
                _log.error(
                    "contact set %d: its group was not withdrawn (%s)", number, type(error).__name__
                )
                return None
            try:
                records.answer_contact_set(run.id, ContactSetAnswer.LAPSED, now())
            except ContactSetAlreadyAnswered:
                # The withdrawal's answer reached `contact_set_answered` first (point 4).
                _log.info("contact set %d: its withdrawal was recorded already", number)
            return None
        try:
            run.wait_for(group)
        except Exception as error:  # noqa: BLE001 - the group is open, so the set stays waiting.
            _log.error(
                "contact set %d: the run did not take its group (%s)", number, type(error).__name__
            )
        return SetRequest(number, contact_set, merged, asked_by)

    first = Step("start_duplicate_finding", "start a finding of duplicate contacts", begin)
    reading = Step("read_all_contacts", "submit_call", read, Kind.SUB_CHAIN)
    finding = Step(
        "find_contact_sets", "find the sets with the same normalised name, email or phone", find
    )
    dropping = Step(
        "drop_known_sets",
        "drop sets waiting or turned down, and trim sets that touch them",
        drop,
    )
    closing = Step("close_duplicate_finding", "close the finding", close)
    putting = Step("put_contact_set_to_him", "confirm_group", put_each, Kind.SUB_CHAIN)
    any_set = Branch(
        "sets_state",
        "any new set?",
        (
            Case("no", lambda done: not done.to_put.sets, closing),
            Case("yes, for each set", lambda done: bool(done.to_put.sets), putting),
        ),
    )
    return Chain(
        "find_duplicate_contacts",
        first,
        {first: reading, reading: finding, finding: dropping, dropping: any_set},
    )
