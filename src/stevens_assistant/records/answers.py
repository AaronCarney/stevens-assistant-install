"""The text the lookup and count tools give the waiting session for an answer (Stevens project,
`docs/design/chains/look-up-and-count.md`, steps 3 and 5; lookups R-75), and the person tools
give it for who someone is (`docs/design/chains/tell-who-someone-is.md`, steps 3 to 5).

The session words its answer around this text and leaves nothing in it out, so the text holds every
entry or number code found, each unverified mark, and code's statement of what it covered and what
the records do not hold. It names each person and item as the records hold them now: a name is the
person's latest, and a subject the item's latest.

A subject, a name, an address and a detail's value come from other people's mail, so each is quoted
as JSON: a line break or a quote in it cannot start a line of its own or end the quote, and so
cannot forge an entry, a number or a line of what was covered (arrivals FR-79). Each first goes
through the hidden-text step's character pass, which the records are given as `visible` (arrivals
`visible_text`), so that hidden characters are left out and not spelled out (arrivals R-114). An
entry's marks come before any such text.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime
from types import MappingProxyType

from stevens_assistant.records.counts import (
    ByDetail,
    ByField,
    ByKind,
    ByPerson,
    Count,
    Counted,
    Tally,
    Unit,
)
from stevens_assistant.records.happenings import SmallValue
from stevens_assistant.records.lookups import (
    Answer,
    BeforeFirstReached,
    Concerned,
    Covered,
    Entry,
    Gap,
    Missing,
    NoFirstReached,
    NotRecorded,
    Unreadable,
    Widened,
)
from stevens_assistant.records.people import (
    Contact,
    FoundPerson,
    Reading,
    WhoIs,
    read_words,
)
from stevens_assistant.store import Change, Store, StoreError

type Visible = Callable[[str], str]
"""The hidden-text step's character pass, `arrivals.visible_text`, given by a rank that may import
it (CH-153), so that the records do not import `arrivals`."""

type _Quote = Callable[[str], str]
"""Text from others with `Visible` applied, then quoted (`_quoted`)."""

type Folders = Mapping[str, str]
"""Graph's well-known name of each of his folders that has one, by the folder's ID, so that an
entry or a part of a count shows a folder as inbox rather than as its ID (meta's note of 2026-12-24
12:56). A folder not in it is shown by its ID."""

NO_FOLDERS: Folders = MappingProxyType({})


def _quoter(visible: Visible) -> _Quote:
    return lambda text: _quoted(visible(text))


def describe(
    store: Store, answer: Answer, visible: Visible, folders: Folders = NO_FOLDERS
) -> str | Unreadable:
    """The text for a lookup's answer, or `Unreadable` where the names and subjects it needs cannot
    be read. Each message's entry shows the folder it is in now."""
    quote = _quoter(visible)
    try:
        with store.transaction() as read:
            lines = [
                _found(len(answer.entries)),
                *(_entry(read, entry, quote, folders) for entry in answer.entries),
                *_covered(read, answer.covered, quote),
            ]
    except StoreError as error:
        return Unreadable(f"the records could not be read: {error}")
    return "\n".join(lines)


def describe_count(
    store: Store, count: Count, counted: Counted, visible: Visible, folders: Folders = NO_FOLDERS
) -> str | Unreadable:
    """The text for a count, given the count asked for, which names its breakdown and span, or
    `Unreadable` where the names it needs cannot be read."""
    quote = _quoter(visible)
    try:
        with store.transaction() as read:
            lines = [
                _counted(count, counted),
                *(_tally(read, count, tally, quote, folders) for tally in counted.parts),
                *_covered(read, counted.covered, quote),
            ]
    except StoreError as error:
        return Unreadable(f"the records could not be read: {error}")
    return "\n".join(lines)


def _items(number: int) -> str:
    return "1 item" if number == 1 else f"{number} items"


def _counted(count: Count, counted: Counted) -> str:
    """The distinct items in all, which is not the parts' sum where an item falls in several."""
    distinct = len({each.item for tally in counted.parts for each in tally.items})
    head = f"Counted {distinct} distinct {'item' if distinct == 1 else 'items'}"
    parts = len(counted.parts)
    bys = [_by(count)] if count.by is not None else []
    bys += [f"by {count.span}"] if count.span is not None else []
    if not bys:
        return f"{head}."
    return f"{head}, in {parts} {'part' if parts == 1 else 'parts'}, {' and '.join(bys)}."


def _by(count: Count) -> str:
    match count.by:
        case ByField():
            return f"by {count.by.field}"
        case ByDetail():
            return f"by {count.by.detail}"
        case ByPerson():
            return "by person"
        case ByKind() | None:
            return "by kind"


def _tally(read: Change, count: Count, tally: Tally, quote: _Quote, folders: Folders) -> str:
    labels: list[str] = []
    if count.span is not None and tally.start is not None:
        labels.append(_span_start(tally.start, count.span))
    if count.by is not None:
        labels.append(_key(read, count, tally.key, quote, folders))
    unverified = (
        f", {tally.unverified} with an unverified sender" if tally.unverified else ""
    )
    return f"- {', '.join(labels) or 'all'}: {_items(tally.number)}{unverified}"


def _span_start(start: date, unit: Unit) -> str:
    match unit:
        case Unit.DAY:
            return start.isoformat()
        case Unit.WEEK:
            return f"week from {start.isoformat()}"
        case Unit.MONTH:
            return start.strftime("%Y-%m")
        case Unit.QUARTER:
            return f"{start.year} Q{(start.month - 1) // 3 + 1}"
        case Unit.YEAR:
            return str(start.year)


_GRAPH_IDS = frozenset(("folder", "conversation", "booked_from_thread"))
"""The fields that hold Graph's IDs, of a folder or calendar and of a thread, which are Graph's and
not text from others. Each is quoted without the character pass, as an entry's identity is given
without it, since the pass takes Graph's full-form IDs for encoded text and would put its one line
in place of each (reviewer-2's review of 85580b27, medium 1)."""


def _key(
    read: Change, count: Count, key: SmallValue | None, quote: _Quote, folders: Folders
) -> str:
    match count.by:
        case ByPerson():
            if key is None:
                return "no person"
            return _held_now(read, int(str(key)), quote)
        case ByField(field="folder") if key is not None:
            return _folder(str(key), folders)
        case ByField(field=name) if name in _GRAPH_IDS:
            return f"no {name}" if key is None else _value(key, _quoted)
        case ByField(field=name) | ByDetail(detail=name):
            return f"no {name}" if key is None else _value(key, quote)
        case ByKind() | None:
            # A kind is the product's own word, not text from others.
            return "no kind" if key is None else str(key)


def _value(value: SmallValue, quote: _Quote) -> str:
    match value:
        case datetime():
            return _time(value)
        case str():
            return quote(value)
        case bool() | int():
            return str(value)


def _held_now(read: Change, person: int, quote: _Quote) -> str:
    """The person's name, with the addresses they hold now."""
    rows = read(
        "SELECT address FROM addresses WHERE person = ? AND until IS NULL ORDER BY since, id",
        (person,),
    )
    name = _name(read, person)
    named = quote(name) if name else f"person {person}"
    held = ", ".join(quote(str(row[0])) for row in rows)
    return f"{named} ({held})" if held else named


def _found(number: int) -> str:
    match number:
        case 0:
            return "Found no items."
        case 1:
            return "Found 1 item."
        case _:
            return f"Found {number} items."


def _entry(read: Change, entry: Entry, quote: _Quote, folders: Folders) -> str:
    subject = _subject(read, entry.item)
    happenings = ", ".join(
        f"{matched.happened} {_time(matched.time)}" for matched in entry.happenings
    )
    # A removed message is in no folder, so the folder it was last in is not shown as where it is.
    shown = entry.kind == "message" and entry.removed is None
    location = _location(read, entry.item) if shown else None
    if location is not None:
        happenings += f"; folder: {_folder(location, folders)}"
    people = ", ".join(_person(read, concerned, quote) for concerned in entry.people)
    marks = " (unverified sender)" if entry.unverified else ""
    if entry.removed is not None:
        marks += f" (removed {_time(entry.removed)})"
    named = f" {quote(subject)}" if subject else ""
    return (
        f"- {entry.kind}{marks}{named}: {happenings}; people: {people};"
        f" open: {entry.identity_type} {entry.identity}"
    )


def _folder(folder: str, folders: Folders) -> str:
    """The folder's well-known name, or else its ID, quoted without the character pass, as
    `_GRAPH_IDS` gives why."""
    return folders.get(folder) or _quoted(folder)


def _location(read: Change, item: int) -> str | None:
    """Where the item is now, as the records keep it: for a message, its folder's ID."""
    rows = read(
        "SELECT s.value FROM items i JOIN strings s ON s.id = i.location WHERE i.id = ?", (item,)
    )
    return str(rows[0][0]) if rows else None


def _subject(read: Change, item: int) -> str | None:
    """The item's latest subject. A later happening that emptied it leaves none."""
    rows = read(
        "SELECT s.value FROM happenings e JOIN happening_fields f ON f.happening = e.id"
        " LEFT JOIN strings s ON s.id = f.string WHERE e.item = ? AND f.field = 'subject'"
        " ORDER BY e.time DESC, e.id DESC LIMIT 1",
        (item,),
    )
    return None if not rows or rows[0][0] is None else str(rows[0][0])


def _name(read: Change, person: int) -> str | None:
    """The person's name now, or the last one held where none is held now."""
    rows = read(
        "SELECT s.value FROM person_details d JOIN strings s ON s.id = d.value"
        " WHERE d.person = ? AND d.detail = 'name'"
        " ORDER BY d.until IS NULL DESC, d.since DESC, d.id DESC LIMIT 1",
        (person,),
    )
    return str(rows[0][0]) if rows else None


def _person(read: Change, concerned: Concerned, quote: _Quote) -> str:
    name = _name(read, concerned.person)
    if name is None:
        return f"{quote(concerned.address)} ({concerned.part})"
    return f"{quote(name)} ({quote(concerned.address)}, {concerned.part})"


_HIDDEN = frozenset(("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"))
"""The Unicode categories written as their codes: control characters, and line and paragraph
separators, which split a line as a newline does. Format characters, such as direction and isolate
marks and tag characters, are left out by `Visible` before this, and stay here only as a
backstop."""


def _quoted(text: str) -> str:
    """The text, which `Visible` has already passed over so that hidden characters are left out
    (arrivals R-114), quoted as JSON, with each character of `_HIDDEN` left written as its code, so
    that nothing in it starts a line or reorders what is shown."""
    quoted = json.dumps(text, ensure_ascii=False)
    return "".join(_code(each) if unicodedata.category(each) in _HIDDEN else each for each in quoted)


def _code(character: str) -> str:
    number = ord(character)
    return f"\\u{number:04x}" if number <= 0xFFFF else f"\\U{number:08x}"


def _time(time: datetime) -> str:
    return time.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def _covered(read: Change, covered: Covered, quote: _Quote) -> list[str]:
    """Code's statement of what the answer covered and what the records do not hold (R-75)."""
    parts = [f"kinds: {', '.join(covered.kinds)}"]
    if covered.people:
        parts.append(
            f"people: {', '.join(_widened(read, each, quote) for each in covered.people)}"
        )
    if covered.addresses:
        parts.append(
            f"addresses: {', '.join(quote(each.address) for each in covered.addresses)}"
        )
    by = f"by {covered.on}" if covered.on else "by when they happened"
    parts.append(f"dates: {_span(covered.since, covered.until)}, {by}")
    if covered.verified_only:
        parts.append(
            "senders: verified only, each item from an unverified sender left out"
        )
    lines =[f"Searched: {'; '.join(parts)}."]
    if not covered.missing:
        return [*lines, "Not held: nothing within this search."]
    return [*lines, "Not held:", *(f"- {_missing(each)}" for each in covered.missing)]


def _widened(read: Change, widened: Widened, quote: _Quote) -> str:
    name = _name(read, widened.person)
    held = ", ".join(quote(span.address) for span in widened.held)
    return f"{quote(name) if name else f'person {widened.person}'} ({held})"


def _span(since: datetime | None, until: datetime | None) -> str:
    match since, until:
        case None, None:
            return "all dates"
        case _, None:
            return f"from {_time(since)} on"
        case None, _:
            return f"up to {_time(until)}"
        case _:
            return f"from {_time(since)} up to {_time(until)}"


def _missing(missing: Missing) -> str:
    match missing:
        case NotRecorded():
            return f"{missing.kind}: the product does not record this kind."
        case NoFirstReached():
            return f"{missing.kind}: the records cannot say from when they hold this kind."
        case BeforeFirstReached():
            return (
                f"{missing.kind} from {missing.source} before {_time(missing.first_reached)}:"
                f" held only as far as {missing.source} still held it when the product first"
                " reached it."
            )
        case Gap():
            return (
                f"{missing.kind} from {missing.source} {_span(missing.since, missing.until)}:"
                f" {missing.why}."
            )


def describe_people(words: str, found: tuple[FoundPerson, ...], visible: Visible) -> str:
    """The text for the people the words found (`docs/design/chains/tell-who-someone-is.md`, step 4
    and extension 4a): each with the ID the session passes on, or that no person held matches the
    words as read, which does not show that no such person is held (meta's review of 2bc44a7,
    low 2). The words are quoted, since the session wrote them from his and others' text."""
    quote = _quoter(visible)
    if not found:
        head = f"The records hold no person matching {quote(words)} as read."
    else:
        head = "Found 1 person." if len(found) == 1 else f"Found {len(found)} people."
    read = f"The words were read as {_READ[read_words(words)]}."
    return "\n".join([head, read, *(f"- {_found_person(each, quote)}" for each in found)])


_READ = {
    Reading.NAME: "a name: every word must match a name held, in any order",
    Reading.EMAIL: "an email address: it must match an address held, whole",
    Reading.NUMBER: "a phone number: its digits must match a number held",
}
"""How the words were read and what had to match, so that the session does not take "none" for
words that carried more than a bare name, address or number as proof that no such person is held
(meta's review of E7.1c outcome 3, medium 1)."""


def describe_who(store: Store, who: WhoIs, visible: Visible) -> str | Unreadable:
    """The text for who someone is (`docs/design/chains/tell-who-someone-is.md`, steps 3 and 5):
    the card, the details held now, the last contact, then the mail and the meetings, each with what
    its lookup covered (R-75). `Unreadable` where the names the coverage needs cannot be read."""
    quote = _quoter(visible)
    mail, meetings = who.mail, who.meetings
    last = who.last_contact
    details = [f"- {each.detail}: {quote(each.value)}" for each in who.details]
    try:
        with store.transaction() as read:
            lines = [
                f"About {_found_person(who.person, quote)}.",
                *(["Details held now:", *details] if details else ["Details held now: none."]),
                f"Last contact: {_contact(last, quote)}." if last else "Last contact: none found.",
                "Mail:",
                f"- first: {_contact(mail.first, quote)}",
                f"- last: {_contact(mail.last, quote)}",
                *_covered(read, mail.covered, quote),
                f"Meetings: {meetings.held} held, {meetings.to_come} to come.",
                f"- last held: {_contact(meetings.last_held, quote)}",
                f"- next to come: {_contact(meetings.next_to_come, quote)}",
                *_covered(read, meetings.covered, quote),
            ]
    except StoreError as error:
        return Unreadable(f"the records could not be read: {error}")
    return "\n".join(lines)


def _found_person(found: FoundPerson, quote: _Quote) -> str:
    """A person as the session tells them apart. The card's identity is Graph's ID, not text from
    others, as an entry's identity is."""
    named = quote(found.name) if found.name else "no name held"
    firm = f", of {quote(found.firm)}" if found.firm else ""
    held = ", ".join(quote(each.address) for each in found.addresses) or "none held now"
    card = f"contact card {found.contact}" if found.contact else "no contact card"
    return f"person {found.person}: {named}{firm}; addresses: {held}; {card}"


def _contact(contact: Contact | None, quote: _Quote) -> str:
    if contact is None:
        return "none"
    subject = f" {quote(contact.subject)}" if contact.subject else ""
    return f"{contact.kind} {_time(contact.time)}{subject}"
