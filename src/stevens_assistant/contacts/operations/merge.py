"""The merge's pieces that `find_duplicate_contacts` and `reverse_from_history` name (Stevens
project, `docs/design/chains/`; assistant R-187): save the set whole, load it, and list the changes
made to the merged contact since the merge.

Where the copy is kept is the caller's: it passes `MergeCopies`, apart from the record of the
product's work. A copy is never deleted and never replaced.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, cast

from stevens_assistant.calls import Asker
from stevens_assistant.contacts.primitives import Submit, read_contact
from stevens_assistant.contacts.primitives.changes import (
    ContactFields,
    change_contact_call,
)
from stevens_assistant.contacts.primitives.reads import Contact, contact_in
from stevens_assistant.contacts.primitives.shared import checked_id
from stevens_assistant.m365.errors import NotFoundOrInvalid, ProgramFailed


class MergeCopies(Protocol):
    """The copies saved before merges, each a text under the merge's name."""

    def copy(self, merge: str) -> str | None:
        """The text kept under `merge`, or None where none was."""
        ...

    def keep(self, merge: str, copy: str) -> None:
        """Keeps `copy` under `merge`. It is called once for a merge."""
        ...


@dataclass(frozen=True)
class SavedSet:
    """A set of contacts as each stood before its merge. `kept` is the ID of the contact the merge
    keeps, and `written` what the merge writes on it, under Graph's names."""

    merge: str
    kept: str
    contacts: tuple[Contact, ...]
    written: Mapping[str, Any]


@dataclass(frozen=True)
class FieldChange:
    """A field of the merged contact, under Graph's name: as the merge left it, and as it is."""

    field: str
    then: object
    now: object


@dataclass(frozen=True)
class MergedChanges:
    """The merged contact as it is now, and each change made to it since the merge."""

    contact: Contact
    changes: tuple[FieldChange, ...]


def save_contact_set(
    submit: Submit,
    copies: MergeCopies,
    merge: str,
    contact_ids: Sequence[str],
    kept: str,
    merged: ContactFields,
    asked_by: Asker,
) -> SavedSet:
    """Reads each contact of the set whole and saves them, before the merge named `merge` changes
    any. `kept` is the contact the merge keeps and `merged` what it writes on it. Where the copy
    cannot be saved whole, raises, and the contacts must not be merged. A merge already saved is
    given as it was saved. `contact_ids` and `kept` are Graph's ordinary IDs, as contact lists and
    `read_contact` give them, not the immutable IDs the records hold contacts under."""
    wanted = [checked_id(item, "a contact") for item in contact_ids]
    if len(set(wanted)) != len(wanted) or len(wanted) < 2 or kept not in wanted:
        raise NotFoundOrInvalid(
            "a merge takes two or more contacts, each once, and keeps one of them"
        )
    if copies.copy(merge) is not None:
        saved = load_contact_set(copies, merge)
        held = {contact.item.item for contact in saved.contacts}
        if held != set(wanted) or saved.kept != kept:
            raise NotFoundOrInvalid("another set of contacts is saved for this merge")
        return saved
    written = _written(kept, merged, asked_by)
    contacts = tuple(read_contact(submit, item, asked_by) for item in wanted)
    saved = SavedSet(merge, kept, contacts, written)
    copies.keep(
        merge,
        json.dumps(
            {
                "kept": kept,
                "contacts": [dict(contact.whole) for contact in contacts],
                "written": written,
            }
        ),
    )
    if load_contact_set(copies, merge) != saved:
        raise ProgramFailed("the copy of the contacts was not saved whole")
    return saved


def _written(kept: str, merged: ContactFields, asked_by: Asker) -> dict[str, Any]:
    """The body K5 sends for `merged`; nothing where the merge writes nothing."""
    if merged == ContactFields():
        return {}
    body = change_contact_call(kept, merged, asked_by).command.inputs()["body"]
    return cast("dict[str, Any]", body)


def load_contact_set(copies: MergeCopies, merge: str) -> SavedSet:
    """The set saved before the merge named `merge`."""
    text = copies.copy(merge)
    if text is None:
        raise NotFoundOrInvalid("no copy is saved for this merge")
    try:
        saved: Any = json.loads(text)
        contacts = tuple(contact_in(json.dumps(each)) for each in saved["contacts"])
        if saved["kept"] not in {contact.item.item for contact in contacts}:
            raise ValueError("the contact the merge keeps is not in the copy")
        return SavedSet(merge, saved["kept"], contacts, saved["written"])
    except (ValueError, LookupError, TypeError, ProgramFailed) as error:
        raise ProgramFailed("the saved copy of the contacts cannot be read") from error


_GRAPH_KEEPS = frozenset(
    {
        "id",
        "changeKey",
        "createdDateTime",
        "lastModifiedDateTime",
        # Graph's repeats of the email addresses, which change only with them.
        "primaryEmailAddress",
        "secondaryEmailAddress",
        "tertiaryEmailAddress",
    }
)
"""The fields Graph sets itself, which are no change of his."""


def changes_since_merge(
    submit: Submit, copies: MergeCopies, merge: str, asked_by: Asker
) -> MergedChanges:
    """Each field of the merged contact that differs from what the merge left: the kept contact as
    saved, with what the merge wrote on it (R-187). The saved set holds Graph's ordinary IDs, so
    `read_contact` reads the kept contact by one; an immutable ID from the records does not match
    it."""
    saved = load_contact_set(copies, merge)
    before = next(each for each in saved.contacts if each.item.item == saved.kept)
    left = {**before.whole, **saved.written}
    now = read_contact(submit, saved.kept, asked_by)
    changes = tuple(
        FieldChange(field, _value(left.get(field)), _value(now.whole.get(field)))
        for field in sorted(left.keys() | now.whole.keys())
        if field not in _GRAPH_KEEPS
        and not field.startswith("@odata.")
        and _compared(field, left.get(field)) != _compared(field, now.whole.get(field))
    )
    return MergedChanges(now, changes)


def _compared(field: str, value: object) -> object:
    """`value` as `_value` gives it, less what Graph rewrites of what K5 wrote (E5.2's live run,
    wave 1): a birthday is its day, since Graph reads one sent as midnight UTC back at 11:59; and an
    email address's name is left out where it is the address, which Graph gives as the name of an
    address written with none."""
    value = _value(value)
    if field == "birthday" and isinstance(value, str):
        return value[:10]
    if field == "emailAddresses" and isinstance(value, list):
        return [_without_own_name(each) for each in cast("list[object]", value)]
    return value


def _without_own_name(email: object) -> object:
    if not isinstance(email, dict):
        return email
    held = cast("dict[str, object]", email)
    if held.get("name") is not None and held.get("name") == held.get("address"):
        return {key: each for key, each in held.items() if key != "name"}
    return held


def _value(value: object) -> object:
    """`value`, with every empty one as None or left out, since Graph gives an empty field as
    null, "", [] or {}."""
    if isinstance(value, dict):
        held = cast("dict[str, object]", value)
        value = {
            key: found
            for key, each in held.items()
            if (found := _value(each)) is not None
        }
    elif isinstance(value, list):
        value = [_value(each) for each in cast("list[object]", value)]
    return None if value in ("", [], {}) else value
