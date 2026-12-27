"""Finding a person by name, address or number, and the fixed set of lookups that tells who they
are (Stevens project, E7.1c outcomes 1 and 2; `docs/design/chains/tell-who-someone-is.md`, steps 2,
3 and 5; lookups R-73, R-75; arrivals R-121)."""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from stevens_assistant.records.counts import SERIES_OWN
from stevens_assistant.records.happenings import CONTACT, AddressKind, Happened
from stevens_assistant.records.lookups import (
    NUMBER,
    Address,
    Answer,
    Covered,
    Entry,
    PersonDetail,
    Query,
    Refusal,
    Unreadable,
    digits,
    item_latest,
    look_up_records,
    same_numbers,
    state_covered,
    widen_people,
)
from stevens_assistant.store import Change, Store, StoreError

class Reading(StrEnum):
    """How `find_people` reads the words it is given, so that the session can be told what had to
    match (meta's review of E7.1c outcome 3, medium 1)."""

    EMAIL = "email address"
    NUMBER = "phone number"
    NAME = "name"


def read_words(words: str) -> Reading:
    """Words holding an @ are an email address; words of only a number's digits and marks, seven
    digits or more, are a phone number; anything else is a name."""
    given = words.strip()
    if "@" in given:
        return Reading.EMAIL
    if NUMBER.fullmatch(given) and len(digits(given)) >= 7:
        return Reading.NUMBER
    return Reading.NAME


@dataclass(frozen=True)
class FoundPerson:
    """A person the records hold, as the session is to tell them apart: the name, firm and
    addresses held now, and the identity of the contact card that stands for them, if any."""

    person: int
    name: str | None
    firm: str | None
    addresses: tuple[Address, ...]
    contact: str | None


def find_people(store: Store, words: str) -> tuple[FoundPerson, ...] | Unreadable:
    """Each person the words name, in the order the records made them, or `Unreadable` where the
    records cannot be read. An email address finds each person who held it, in any span (lookups
    R-73); a number finds each who held it, matched on its digits; anything else is a name, which
    matches every word, in any order, with case and accents set aside, against a contact card's
    display name or the name the records kept for the person. The records keep no name from an
    unverified sender (arrivals R-121), so such a person is found by address alone. `read_words`
    says which of the three the words are read as."""
    given = words.strip()
    if not given:
        return ()
    try:
        with store.transaction() as read:
            match read_words(given):
                case Reading.EMAIL:
                    people = _by_address(read, AddressKind.EMAIL, given)
                case Reading.NUMBER:
                    people = _by_number(read, given)
                case Reading.NAME:
                    people = _by_name(read, given)
            return tuple(_found(read, person) for person in sorted(set(people)))
    except StoreError as error:
        return Unreadable(f"the records could not be read: {error}")


def _by_address(read: Change, kind: AddressKind, address: str) -> list[int]:
    rows = read(
        "SELECT DISTINCT person FROM addresses WHERE kind = ? AND address = ? COLLATE NOCASE",
        (kind.value, address),
    )
    return [int(str(row[0])) for row in rows]


def _by_number(read: Change, given: str) -> list[int]:
    same, values = same_numbers((given,))
    rows = read(f"SELECT DISTINCT person FROM addresses WHERE id IN ({same})", values)
    return [int(str(row[0])) for row in rows]


def _by_name(read: Change, given: str) -> list[int]:
    wanted = _words(given)
    if not wanted:
        return []
    rows = read(
        "SELECT d.person, s.value FROM person_details d JOIN strings s ON s.id = d.value"
        " WHERE d.detail = 'name' AND d.until IS NULL"
        f" UNION ALL SELECT i.person, {item_latest('s.value', 'display_name')} FROM items i"
        " WHERE i.kind = ? AND i.person IS NOT NULL",
        (CONTACT,),
    )
    return [
        int(str(person))
        for person, name in rows
        if name is not None and wanted <= _words(str(name))
    ]


def names_a_word(words: str) -> bool:
    """Whether the words hold a word `find_people` can match, a letter or digit; words with none,
    such as marks alone or characters that show nothing, would find no one and be told as matching
    no one (meta's review of 2bc44a7, low 1)."""
    return bool(_words(words))


def _words(text: str) -> frozenset[str]:
    """The words of a text, runs of letters and digits, with case and accents set aside; the
    underscore separates words, as in the search's tokenizer (meta's review of cb4c48d, low 2)."""
    plain = "".join(
        each
        for each in unicodedata.normalize("NFKD", text)
        if not unicodedata.combining(each)
    ).casefold()
    return frozenset(re.findall(r"[^\W_]+", plain))


def _found(read: Change, person: int) -> FoundPerson:
    card = read(
        f"SELECT i.identity, {item_latest('s.value', 'display_name')},"
        f" {item_latest('s.value', 'firm')} FROM items i"
        " WHERE i.kind = ? AND i.person = ? ORDER BY i.id LIMIT 1",
        (CONTACT, person),
    )
    kept = read(
        "SELECT s.value FROM person_details d JOIN strings s ON s.id = d.value"
        " WHERE d.person = ? AND d.detail = 'name' AND d.until IS NULL ORDER BY d.id LIMIT 1",
        (person,),
    )
    held = read(
        "SELECT address, kind FROM addresses WHERE person = ? AND until IS NULL ORDER BY since, id",
        (person,),
    )
    identity, shown, firm = card[0] if card else (None, None, None)
    name = shown if shown is not None else kept[0][0] if kept else None
    return FoundPerson(
        person=person,
        name=None if name is None else str(name),
        firm=None if firm is None else str(firm),
        addresses=tuple(
            Address(str(address), AddressKind(str(kind))) for address, kind in held
        ),
        contact=None if identity is None else str(identity),
    )


@dataclass(frozen=True)
class Contact:
    """A message or meeting that put him in touch with the person."""

    item: int
    kind: str
    time: datetime
    """For a message, when it arrived or was sent; for a meeting, its start."""
    subject: str | None


@dataclass(frozen=True)
class Mail:
    """The first and last message with the person, and what the lookup covered (lookups R-75)."""

    first: Contact | None
    last: Contact | None
    covered: Covered


@dataclass(frozen=True)
class Meetings:
    """The meetings with the person as their numbers, the last held and the next to come, so that a
    frequent contact's answer stays short and a further question goes to `look_up_and_count`. A
    meeting with no start recorded is in neither number. A recurring series is not a meeting of its
    own: its occurrences are (records-store design, Data, "Occurrences")."""

    held: int
    to_come: int
    last_held: Contact | None
    next_to_come: Contact | None
    covered: Covered


@dataclass(frozen=True)
class WhoIs:
    """What the records show of one person: the chain's fixed set of lookups (step 3, open point
    40), each leaving out every item whose sender is unverified (step 5, arrivals R-121)."""

    person: FoundPerson
    """The contact card and the name, firm and addresses held now."""
    details: tuple[PersonDetail, ...]
    """Every detail the records hold on the person now, each tag included."""
    mail: Mail
    meetings: Meetings

    @property
    def last_contact(self) -> Contact | None:
        """The later of the last message and the last meeting held, covered by both lookups."""
        held = [each for each in (self.mail.last, self.meetings.last_held) if each]
        return max(held, key=lambda each: each.time, default=None)


def who_is(
    store: Store, person: int, now: datetime
) -> WhoIs | Refusal | Unreadable | None:
    """The fixed set of lookups for one person, or None where the records hold no such person. Each
    lookup runs through `look_up_records` on the person widened to every address they held (lookups
    R-73), with unverified senders left out of the search, and says what it covered (R-75). `now`
    divides the meetings held from those to come."""
    try:
        with store.transaction() as read:
            if not read("SELECT 1 FROM people WHERE id = ?", (person,)):
                return None
            found = _found(read, person)
            details = tuple(
                PersonDetail(str(detail), str(value))
                for detail, value in read(
                    "SELECT d.detail, s.value FROM person_details d"
                    " JOIN strings s ON s.id = d.value"
                    " WHERE d.person = ? AND d.until IS NULL ORDER BY d.detail, d.id",
                    (person,),
                )
            )
    except StoreError as error:
        return Unreadable(f"the records could not be read: {error}")
    mail = _look(
        store,
        Query(
            kinds=("message",),
            happened=(Happened.ARRIVED, Happened.SENT),
            people=(person,),
            verified_only=True,
        ),
    )
    if not isinstance(mail, Answer):
        return mail
    events = _look(store, Query(kinds=("event",), people=(person,), verified_only=True))
    if not isinstance(events, Answer):
        return events
    try:
        with store.transaction() as read:
            messages = _contacts(read, mail.entries, now=None)
            meetings = _contacts(read, events.entries, now=now)
    except StoreError as error:
        return Unreadable(f"the records could not be read: {error}")
    held = [each for each in meetings if each.time < now]
    to_come = [each for each in meetings if each.time >= now]
    return WhoIs(
        person=found,
        details=details,
        mail=Mail(
            first=min(messages, key=lambda each: each.time, default=None),
            last=max(messages, key=lambda each: each.time, default=None),
            covered=mail.covered,
        ),
        meetings=Meetings(
            held=len(held),
            to_come=len(to_come),
            last_held=max(held, key=lambda each: each.time, default=None),
            next_to_come=min(to_come, key=lambda each: each.time, default=None),
            covered=events.covered,
        ),
    )


def _look(store: Store, query: Query) -> Answer | Refusal | Unreadable:
    """`look_up_records`, where a kind the records hold nothing of yet finds nothing, with what was
    searched, rather than being refused: a person with no mail is an answer, not a fault."""
    result = look_up_records(store, query)
    if not (isinstance(result, Refusal) and result.name in query.kinds):
        return result
    try:
        with store.transaction() as read:
            widened = widen_people(read, query.people)
            return Answer((), state_covered(read, query, widened))
    except StoreError as error:
        return Unreadable(f"the records could not be read: {error}")


def _contacts(
    read: Change, entries: tuple[Entry, ...], now: datetime | None
) -> list[Contact]:
    """Each entry as a contact with its subject. A message is placed at the happening the lookup
    matched; where `now` is given the entries are meetings, placed at their latest start, and a
    series' own item and a meeting with no start are left out."""
    if not entries:
        return []
    matched = {entry.item: entry for entry in entries}
    rows = read(
        f"SELECT i.id, {item_latest('s.value', 'subject')},"
        f" ifnull({item_latest('f.value', 'start')}, i.occurrence_start), {SERIES_OWN}"
        " FROM items i WHERE i.id IN (SELECT value FROM json_each(?)) ORDER BY i.id",
        (json.dumps(sorted(matched)),),
    )
    contacts: list[Contact] = []
    for item, subject, start, series_own in rows:
        entry = matched[int(str(item))]
        if now is None:
            time = min(each.time for each in entry.happenings)
        elif series_own or start is None:
            continue
        else:
            time = datetime.fromisoformat(str(start))
        contacts.append(
            Contact(
                entry.item,
                entry.kind,
                time,
                None if subject is None else str(subject),
            )
        )
    return contacts
