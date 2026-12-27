"""The finding steps of `find_duplicate_contacts` (Stevens project,
`docs/design/chains/find-duplicate-contacts.md`, main path steps 2 to 4 and extension 4a; assistant
spec R-186; contacts design, "Interface").

The near-match candidates of extension 3a are not found here (Q-117). Step 5's contact the merge
would leave is `merged_fields`, here because it compares values as the finding does. Asking him,
saving and merging are steps 5 to 7, and their other pieces are elsewhere.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, fields, replace
from datetime import date
from itertools import combinations
from typing import Any, Literal, Protocol, cast, get_args

from stevens_assistant.calls import Asker
from stevens_assistant.contacts.operations.folders import list_all_contacts
from stevens_assistant.contacts.primitives import Submit
from stevens_assistant.contacts.primitives.changes import (
    ContactFields,
    EmailAddress,
    PostalAddress,
)
from stevens_assistant.contacts.primitives.reads import Contact, Email


def read_all_contacts(submit: Submit, asked_by: Asker) -> tuple[Contact, ...]:
    """Step 2: every contact Graph lists, in every one of his contact folders, through the
    primitives' list of contacts. Nothing is left out, so a contact Outlook hides as a duplicate is
    included (R-187)."""
    return list_all_contacts(submit, asked_by)


MatchedOn = Literal["name", "email address", "phone number"]


@dataclass(frozen=True)
class Match:
    """One reason a set was found: the contacts, by ID, that have the same normalised `value`."""

    on: MatchedOn
    value: str
    contact_ids: tuple[str, ...]


@dataclass(frozen=True)
class ContactSet:
    """A set of contacts that appear to be one person, with what step 5's request shows: why it was
    found (`matches`), each contact whole, and the contact the merge would leave (`kept`)."""

    contacts: tuple[Contact, ...]
    matches: tuple[Match, ...]
    kept: Contact

    @property
    def contact_ids(self) -> tuple[str, ...]:
        """The IDs as `save_contact_set` takes them."""
        return tuple(contact.item.item for contact in self.contacts)


def _bare(name: str) -> str:
    """`name` without its punctuation and spaces, as placeholder names are compared."""
    return "".join(
        c for c in name if not (c.isspace() or unicodedata.category(c).startswith("P"))
    )


_PLACEHOLDER_NAMES = frozenset(
    map(_bare, ("n/a", "na", "none", "unknown", "tbd", "test", "no name", "noname"))
)


_SUFFIXES = frozenset("jr sr ii iii iv md phd esq dds dmd cpa mba cfa rn jd".split())
"""The name suffixes, without dots, that may follow a comma."""


def _visible(text: str) -> str:
    """`text` without its format characters (Unicode category Cf), the zero-width and bidi marks
    among them."""
    return "".join(c for c in text if unicodedata.category(c) != "Cf")


def _name(name: str) -> str:
    """A name as it is compared. Format characters are removed first (lead's decision, E8.5 review
    round). Then it is put in Unicode's compatibility form (NFKC), with case folded, no space at
    either end and each run of spaces as one. A name with exactly one comma is read as "last, first"
    and compared as "first last". A name suffix, as "Jr." or "M.D.", that ends what follows the
    comma stays at the end, so that where it is all that follows, only the comma is dropped (lead's
    decisions, E8.5 review round). Otherwise word order and punctuation are kept. One with no letter
    in it, as "-" or "?", is taken for a placeholder and gives an empty value, which matches nothing
    (lead's decision, E8.5 second fix round). So does one that, so normalised, is a word for no
    name, as "n/a" or "unknown", its punctuation and spaces not counted (lead's decisions, E8.5
    review round)."""
    name = unicodedata.normalize("NFKC", _visible(name)).casefold()
    if name.count(",") == 1:
        last, _, first = name.partition(",")
        words = first.split()
        suffix = words.pop() if words and words[-1].replace(".", "") in _SUFFIXES else ""
        name = " ".join((*words, last, suffix))
    name = " ".join(name.split())
    if _bare(name) in _PLACEHOLDER_NAMES or not any(c.isalpha() for c in name):
        return ""
    return name


def _initials(name: str) -> tuple[list[str], set[str]]:
    """A normalised name's words but for its middle initials, and those initials: the single
    letters, with or without a dot, that are neither its first nor its last word."""
    words = name.split()
    rest: list[str] = []
    initials: set[str] = set()
    for at, word in enumerate(words):
        letter = word.removesuffix(".")
        if 0 < at < len(words) - 1 and len(letter) == 1 and letter.isalpha():
            initials.add(letter)
        else:
            rest.append(word)
    return rest, initials


def _agree(one: str, other: str) -> bool:
    """Whether a shared address or number takes two normalised names for one person's: an empty
    one agrees with any, and two others where they are equal once their middle initials are dropped
    and one's initials are all among the other's. So "ann m. field" agrees with "ann field", and
    "john a. smith" not with "john b. smith" (lead's decision, E8.5 review round)."""
    (rest, initials), (other_rest, other_initials) = _initials(one), _initials(other)
    return not one or not other or (
        rest == other_rest and (initials <= other_initials or other_initials <= initials)
    )


def _two_names(names: Iterable[str]) -> bool:
    """Whether any two of the normalised names do not agree."""
    return not all(_agree(one, other) for one, other in combinations(names, 2))


_IN_ANGLE_BRACKETS = re.compile(r"[^<>]*<([^<>]*)>")
"""One address in angle brackets with a name, or nothing, before it."""


def _email(address: str) -> str:
    """An address as it is compared: without format characters, which are removed first (lead's
    decision, E8.5 review round), in lower case, with no space at either end. Microsoft 365
    delivers to an address whatever its case. One without a part before the `@`, and after it a dot
    with a label after the last one, is taken for a placeholder and gives an empty value, which
    matches nothing (lead's decisions, E8.5 fix rounds).

    A leading `mailto:` is dropped, and from a name followed by one address in angle brackets, as
    "John <a@b.com>", the address inside them is taken (lead's decision, E8.5 review round)."""
    address = _visible(address).strip().lower()
    if bracketed := _IN_ANGLE_BRACKETS.fullmatch(address):
        address = bracketed[1].strip()
    address = address.removeprefix("mailto:").strip()
    local, _, domain = address.rpartition("@")
    _, dot, label = domain.rpartition(".")
    return address if local and dot and label else ""


_EXTENSION = re.compile(
    r"(?:(?<![^\W\d_])(?:extension|extn|ext|xtn|x)|;ext=|[#,;])"  # the marker
    r"[\s.:()\[\]-]*(\d+)"  # the extension
    r"[^\w]*(?:[^\W\d_]+[^\w]*)?$"  # brackets, punctuation and a trailing word
)
"""An extension written after a number. A marker that is a word begins at a word boundary, so that
the `x` of "Box" marks none, though it may follow the number's last digit with no space."""


_TRAILING_LABEL = re.compile(r"(?:\s*(?:\([^()\d]*\)|\[[^\[\]\d]*\]))+\s*$")
"""Labels in brackets at the end of a number, as "(cell)". One that holds a digit is no label, since
it may be an extension or part of the number."""


_SPLIT = re.compile(
    r"\d[\s)\]]*"  # the end of one run of digits
    r"(/|[,;](?![\s(\[+]*\d{1,6}(?!\W*\d)))"  # a separator that marks no extension
    r"(?=[\s(\[+]*\d)"  # the start of another
)
"""Two runs of digits split by a separator. A `,` or `;` before one last run of up to six digits
marks an extension, as `_EXTENSION` reads it."""


def _two_numbers(text: str) -> bool:
    """Whether a separator splits `text` into two numbers. A `/` does only after seven or more
    digits, since one after fewer follows an area code."""
    return any(
        found[1] != "/" or len(_digits(text[: found.start(1)])) >= 7
        for found in _SPLIT.finditer(text)
    )


def _digits(text: str) -> str:
    return "".join(str(unicodedata.digit(c)) for c in text if c.isdigit())


def _phone(number: str) -> str:
    """A number as it is compared: its digits, after a `+` where it is foreign, and after an `x`
    those of an extension, where one is written after the number.

    His numbers are taken to be North American (lead's decision, E8.5 fix round: the mail domain is
    a US firm's and `client.conf` records no country). So a leading `011` or `00`, the
    international prefix, is dropped, and then the country code 1 of an 11-digit number, whether or
    not an extension follows. Every other country code is kept, since what a number is without it
    is not known here.

    Format characters are removed first, then labels in brackets at its end, as "(cell)". A field
    that holds two numbers, two runs of digits split by `/`, `,`, `;` or the word "or", matches
    nothing, because which one is his is not known, except that a `,` or `;` before one last run of
    up to six digits marks an extension, and that a `/` splits only after seven or more digits, as
    "212/555-0100" is one number. One split by "or" holds letters, so the check below leaves it out
    (lead's decisions, E8.5 review round).

    A number that still holds a letter once its extension is taken off matches nothing, as
    "1-800-FLOWERS" and "212-555-TAX1" do. Digits of any script are read by their value.

    One of more than 15 digits, the most a phone number holds (E.164), the extension's not counted,
    matches nothing, so two numbers split only by spaces are caught where together they are that
    long (lead's decision, E8.5 review round).

    A number of fewer than seven digits, or whose digits are all the same, the country code 1's
    and the extension's not counted, is taken for a placeholder and gives an empty value, which
    matches nothing. So is a ten-digit North American number whose area code or exchange (its first
    and fourth digits) starts 0 or 1. A number written with `+`, `00` or `011` and a country code
    other than 1 is foreign, and keeps its `+` so as not to match a North American number of the
    same digits. One where fewer than eight digits follow that prefix, or a 0, or a 1 and other than
    ten more, is no number dialled abroad, as "000-555-0100" is not, and matches nothing."""
    text = unicodedata.normalize("NFKC", _visible(number)).casefold()
    text = _TRAILING_LABEL.sub("", text)
    if _two_numbers(text):
        return ""
    extension = ""
    found = _EXTENSION.search(text)
    if found and _digits(text[: found.start()]):
        text, extension = text[: found.start()], _digits(found[1])
    if any(c.isalpha() for c in text):
        return ""
    digits = _digits(text)
    international = text.lstrip(" (").startswith("+") or digits.startswith(("00", "011"))
    digits = digits[3:] if digits.startswith("011") else digits.removeprefix("00")
    another_country = international and not digits.startswith("1")
    not_dialled_abroad = (
        len(digits) < 8 or digits[0] == "0" or (digits[0] == "1" and len(digits) != 11)
    )
    if international and not_dialled_abroad:
        return ""
    if len(digits) == 11 and digits[0] == "1":
        digits = digits[1:]
    if len(digits) == 10 and not another_country and {digits[0], digits[3]} & {"0", "1"}:
        return ""
    if not 7 <= len(digits) <= 15 or len(set(digits)) == 1:
        return ""
    digits = f"+{digits}" if another_country else digits
    return f"{digits}x{extension}" if extension else digits


def _text(value: object) -> str:
    """A name, address or number as the finding takes it: one that is not text, as Graph may give,
    is empty, so that it matches nothing (lead's decision, E8.5 review round)."""
    return value if isinstance(value, str) else ""


def _values(contact: Contact) -> Iterable[tuple[MatchedOn, str]]:
    """Each normalised value of the contact that can find a set; an empty one finds none."""
    phones = (contact.mobile_phone, *contact.business_phones, *contact.home_phones)
    values: list[tuple[MatchedOn, str]] = [
        ("name", _name(_text(contact.display_name))),
        *(("email address", _email(_text(email.address))) for email in contact.emails),
        *(("phone number", _phone(_text(number))) for number in phones),
    ]
    return ((on, value) for on, value in values if value)


def _matches(contacts: Iterable[Contact]) -> tuple[Match, ...]:
    """Each normalised value that is evidence two contacts are one person: names first, then
    addresses, then numbers. A name is evidence however many have it. An address or number is
    evidence only where no more than two contacts hold it, and those two have normalised names that
    agree (`_agree`) or one of them has none. So a switchboard number or info@ that three
    or more hold joins none, and a family phone two differently named people hold joins neither
    (lead's decision, E8.5 review round). A placeholder name, which `_name` leaves empty, counts as
    no name."""
    holders: dict[tuple[MatchedOn, str], dict[str, None]] = {}
    names: dict[str, str] = {}
    for contact in contacts:
        names[contact.item.item] = _name(_text(contact.display_name))
        for key in _values(contact):
            holders.setdefault(key, {})[contact.item.item] = None

    def could_be_one_person(ids: Collection[str]) -> bool:
        return len(ids) == 2 and not _two_names(names[item] for item in ids)

    order = get_args(MatchedOn)
    return tuple(
        Match(on, value, tuple(held))
        for (on, value), held in sorted(
            holders.items(), key=lambda each: order.index(each[0][0])
        )
        if len(held) > 1 and (on == "name" or could_be_one_person(held))
    )


def _joined(ids: Iterable[str], links: Iterable[Collection[str]]) -> list[set[str]]:
    """The IDs in groups: two are in one group where a chain of links among `ids` joins them, a
    link being IDs that match each other."""
    groups = [{item} for item in ids]
    wanted = {item for group in groups for item in group}
    for link in links:
        matched = wanted.intersection(link)
        touched = [group for group in groups if group & matched]
        if len(touched) > 1:
            groups = [group for group in groups if group not in touched]
            groups.append(set[str]().union(*touched))
    return groups


_NOT_A_DETAIL = frozenset(
    {
        # The item's bookkeeping.
        "id",
        "changeKey",
        "parentFolderId",
        "createdDateTime",
        "lastModifiedDateTime",
        # App data, and his picture.
        "singleValueExtendedProperties",
        "multiValueExtendedProperties",
        "extensions",
        "photo",
        # Graph's repeats of the email addresses.
        "primaryEmailAddress",
        "secondaryEmailAddress",
        "tertiaryEmailAddress",
    }
)
"""The fields that are no detail of the contact: the finding does not count them as filled, and the
merge neither copies nor names them (lead's decisions, E8.5 review round)."""


def _is_detail(name: str) -> bool:
    """Whether the field can hold a detail: none of `_NOT_A_DETAIL`, and no `@odata` annotation,
    as `birthday@odata.type`."""
    return name not in _NOT_A_DETAIL and "@odata" not in name


_PHONE_FIELDS = frozenset({"mobilePhone", "businessPhones", "homePhones"})
"""Graph's names of the numbers."""


def _filled(field: str, value: object) -> bool:
    """Whether the merge would take something in the field for a detail: of the email addresses, one
    that `_address_alone` leaves something of; of the numbers, one with more than format
    characters; and of any other field, some text."""
    if field == "emailAddresses" and (entries := _as_list(value)) is not None:
        return any(_has_address(entry) for entry in entries)
    if field in _PHONE_FIELDS:
        return any(_visible(leaf).strip() for leaf in _leaves(value))
    return bool(_folded(_plain(field, value)))


def _has_address(entry: object) -> bool:
    """Whether an entry of Graph's `emailAddresses` holds an address."""
    parts = _as_dict(entry)
    return _has_text(entry if parts is None else parts.get("address"))


def _has_text(address: object) -> bool:
    """Whether an email address, as Graph gave it, is a detail: one that is blank, of format
    characters only or a bare `mailto:` is not."""
    if isinstance(address, str):
        return bool(_address_alone(address))
    return bool(_folded(_plain("", address)))


def _keep_first(contact: Contact) -> tuple[int, bool, str, str]:
    """Sorts first the contact the merge keeps: the most details in `whole`, then the earliest
    made, then the lowest ID. A field counts where the merge would take it for a detail: not one
    `_is_detail` rules out, and `_filled`, so not blank text, an empty list, an address whose parts
    are all empty, a number of format characters or a bare `mailto:` (lead's decision, E8.5 review
    round)."""
    filled = sum(
        1
        for field, value in contact.whole.items()
        if _is_detail(field) and _filled(field, value)
    )
    made = str(contact.whole.get("createdDateTime") or "")
    return (-filled, not made, made, contact.item.item)


def _set(ids: Collection[str], known: Sequence[Contact], matches: Iterable[Match]) -> ContactSet:
    """The set of the contacts `ids`, in `known`'s order, with the matches among them."""
    contacts = tuple(contact for contact in known if contact.item.item in ids)
    among = tuple(
        replace(match, contact_ids=held)
        for match in matches
        if len(held := tuple(item for item in match.contact_ids if item in ids)) > 1
    )
    return ContactSet(contacts, among, kept=min(contacts, key=_keep_first))


def find_contact_sets(contacts: Sequence[Contact]) -> tuple[ContactSet, ...]:
    """Step 3: each set of two or more contacts with the same normalised name, email address or
    phone number, with each such value as a reason. An address or number counts only as `_matches`
    says, between two contacts who could be one person (lead's decision, E8.5 review round). Only
    exact matches of the normalised values are found. Contacts joined through different values are
    one set: where A and B share an address and B and C a number, the set is A, B and C, because B
    cannot be merged twice. The sets, and the contacts in each, are in the order given.

    A chain of matches joins no two names that do not agree (`_agree`). A set that holds two such
    names drops all its contacts with no name, and those left are grouped again by the same
    matches, so that the dropped ones are in no set. A set so grouped that still holds two such
    names is grouped by name matches alone (lead's decisions, E8.5 review round).

    The merge would leave (`kept`) the contact with the most fields filled in; among equals the one
    made first, one with no time made coming after those with one; and then the lowest ID."""
    once = list({contact.item.item: contact for contact in contacts}.values())
    matches = _matches(once)
    position = {contact.item.item: at for at, contact in enumerate(once)}
    names = {contact.item.item: _name(_text(contact.display_name)) for contact in once}
    links = [match.contact_ids for match in matches]
    name_links = [match.contact_ids for match in matches if match.on == "name"]
    groups: list[set[str]] = []
    for group in _joined(position, links):
        if not _two_names(names[item] for item in group):
            groups.append(group)
            continue
        for part in _joined([item for item in group if names[item]], links):
            if _two_names(names[item] for item in part):
                groups += _joined(part, name_links)
            else:
                groups.append(part)
    return tuple(
        _set(group, once, matches)
        for group in sorted(groups, key=lambda group: min(map(position.__getitem__, group)))
        if len(group) > 1
    )


class KnownSets(Protocol):
    """The sets already put to him, each as its contacts' IDs, which are Graph's ordinary IDs, as
    contact lists give them."""

    def waiting(self) -> Iterable[Collection[str]]:
        """Each set that waits for his approval."""
        ...

    def turned_down(self) -> Iterable[Collection[str]]:
        """Each set he turned down."""
        ...


@dataclass(frozen=True)
class SetsToPut:
    """What step 4 leaves: the sets to put to him, and the contacts held back, which appear to be
    one person with contacts he has said are not one person and so are put in no new request. One
    may already be in a request that waits for his approval."""

    sets: tuple[ContactSet, ...]
    held_back: tuple[Contact, ...] = ()


def drop_known_sets(sets: Sequence[ContactSet], known: KnownSets) -> SetsToPut:
    """Step 4: the sets to put to him. No set put joins two contacts of a set he turned down
    (R-186): a found set that would is split as `_apart` says, which leaves nothing of a set he
    turned down that is found again. Then each set that shares a contact with a set waiting for his
    approval is dropped, so that no contact is in two requests or put while it is in a waiting one
    (lead's decision, E8.5 fix round). A set that has grown since is found again once he has
    answered the waiting one."""
    turned_down = [set(each) for each in known.turned_down()]
    waiting = {item for each in known.waiting() for item in each}
    parts: list[ContactSet] = []
    held_back: list[Contact] = []
    for each in sets:
        split, held = _apart(each, turned_down)
        parts += split
        held_back += held
    return SetsToPut(
        tuple(part for part in parts if waiting.isdisjoint(part.contact_ids)),
        tuple(held_back),
    )


def _apart(
    found: ContactSet, turned_down: Sequence[set[str]]
) -> tuple[list[ContactSet], list[Contact]]:
    """`found`, or where it holds two contacts of a set he turned down, the sets it may be put as,
    no contact in two of them, and the contacts held back. The sets are the contacts that the
    matches still join once those between two contacts he turned down together are left out. So
    that none holds both, these are held back first, in this order:

    1. each contact that matches two contacts he turned down together;
    2. each group of contacts of no turned-down pair that match each other and, between them, two
       contacts he turned down together;
    3. every contact of what is then still joined and holds two such contacts, which happens only
       through contacts of further turned-down sets."""
    ids = found.contact_ids
    barred_pairs = {
        frozenset(pair) for old in turned_down for pair in combinations(old & set(ids), 2)
    }
    if not barred_pairs:
        return [found], []
    links = {
        frozenset(pair)
        for match in found.matches
        for pair in combinations(match.contact_ids, 2)
    } - barred_pairs
    held: set[str] = set()

    def left() -> list[frozenset[str]]:
        return [link for link in links if not link & held]

    def matches_a_pair(group: set[str]) -> bool:
        reached = {item for link in left() if link & group for item in link - group}
        return any(pair <= reached for pair in barred_pairs)

    held |= {item for item in ids if matches_a_pair({item})}
    barred = {item for pair in barred_pairs for item in pair}
    for group in _joined([item for item in ids if item not in barred | held], left()):
        if matches_a_pair(group):
            held |= group
    parts: list[set[str]] = []
    for part in _joined([item for item in ids if item not in held], left()):
        if any(pair <= part for pair in barred_pairs):
            held |= part
        elif len(part) > 1:
            parts.append(part)
    position = {item: at for at, item in enumerate(ids)}
    parts.sort(key=lambda part: min(map(position.__getitem__, part)))
    return (
        [_set(part, found.contacts, found.matches) for part in parts],
        [contact for contact in found.contacts if contact.item.item in held],
    )


@dataclass(frozen=True)
class NoNewSet:
    """The end of a finding with no new set: nothing is put to him."""


def close_duplicate_finding() -> NoNewSet:
    """Extension 4a: ends the run where `drop_known_sets` leaves no set."""
    return NoNewSet()


_ContactPoint = Literal["email address", "business phone", "home phone", "mobile phone"]


@dataclass(frozen=True)
class NotKept:
    """A detail of another contact in the set that the contact the merge leaves does not end up
    with, with the ID of the contact that holds it. Step 5's request names each. A field that only
    spells the name (`_NAME_SPELLINGS`) is none, since the request shows each contact by its name.

    `detail` is the field's name in words he reads: "email address", "business phone", "home
    phone", "mobile phone", or as `_WORDS` gives it, or else its Graph name split into words.
    `value` is plain text: a postal address on one line, its parts joined by ", " in the order
    street, city, state, postal code, country; a date as ISO; and of a list one value each. An
    email address is the address alone, without `mailto:` or a display form, and a number is as
    stored but for its format characters. Of an object or a list within a value the text leaves are
    joined by ", " (lead's decision, E8.5 review round)."""

    detail: str
    value: str
    contact_id: str


@dataclass(frozen=True)
class MergedFields:
    """What the merge writes on the contact it leaves (`fields`: what `merged_fields` adds, each
    list whole after the write, and None where nothing is added, so that nothing is written), and
    what of the other contacts' details it does not keep (lead's decision, E8.5 review round)."""

    fields: ContactFields
    not_kept: tuple[NotKept, ...]


_ROOM: dict[_ContactPoint, int] = {"email address": 3, "business phone": 2, "home phone": 2}
"""How many of each Outlook holds."""


_LIST_ROOM = {"im_addresses": 3}
"""How many of a list Exchange holds, where it limits one."""


_ADDRESS_PARTS = ("street", "city", "state", "postalCode", "countryOrRegion")
"""Graph's names for a postal address's parts, in the order of `PostalAddress`'s fields."""


_UNCONFIRMED = frozenset({"surname", "job_title", "mobile_phone", "personal_notes"})
"""The fields `ContactFields` sends through softeria's loose body, which Graph may not apply
(`softeria.F81`). Nothing reads the kept contact back after the merge, so a copy Graph dropped
would be lost unnamed once the others are deleted; they are named instead, until F81 is answered."""


_WRITABLE = frozenset(each.name for each in fields(ContactFields)) - {
    "email_addresses",
    "business_phones",
    "home_phones",
} - _UNCONFIRMED
"""The fields `ContactFields` writes, but for the addresses and numbers, which have their own
handling, and those it is not known that Graph applies."""


_WRITTEN_LISTS = frozenset({"im_addresses", "children", "categories"})
"""The lists among them, to which values are added."""


_CONTACT_POINTS = frozenset(
    {"emailAddresses", "businessPhones", "homePhones", "mobilePhone"}
)
"""Graph's names of the addresses and numbers."""


_NAME_SPELLINGS = frozenset(
    "displayName givenName surname middleName fileAs initials "
    "yomiGivenName yomiSurname yomiCompanyName".split()
)
"""The fields that only spell the contact's name, which are not named as not kept, since the
request shows each contact by its name."""


_WORDS = {
    "nickName": "nickname",
    "generation": "name suffix",
    "title": "name title",
    "companyName": "company",
    "businessHomePage": "business web page",
    "assistantName": "assistant",
    "spouseName": "spouse",
    "imAddresses": "IM address",
    "children": "child",
    "categories": "category",
}
"""The words he reads for the Graph names whose split words would say less."""


def merged_fields(contact_set: ContactSet) -> MergedFields:
    """Step 5: the contact the merge leaves, so that deleting the others loses as little as can be
    kept, and every detail of theirs that it does not end up with. These rules are the lead's
    decisions of the E8.5 review round.

    A detail is a field in a contact's `whole` with some text in it: not None, blank text, or a
    list or object with no text leaf, as an address with no parts. No detail is one of
    `_NOT_A_DETAIL` (the item's bookkeeping, app data, his picture, and Graph's repeats of the
    email addresses) or a key holding `@odata`. Email addresses and phone numbers are read from
    the contact's own fields, and a blank one, or one of format characters only, is no detail.

    Each email address and business or home number of the others that the kept contact lacks is
    added where Outlook has room (three addresses, two business and two home phones), in the set's
    order. A phone number keeps its kind. An address added is written alone, without `mailto:`, a
    display form or format characters, keeping its case and the email's name, a name that is blank
    or of format characters only as none; a number is written without format characters. Addresses
    and numbers are compared as the finding compares them, and one the finding takes for a
    placeholder, or a field holding two numbers, as written, with case folded and spaces run
    together. A number is new only where it is none of the kept contact's numbers, its mobile phone
    included.

    Another detail the kept contact lacks and `ContactFields` can write is copied from the first
    other contact that has it. To its IM addresses (three at most, as Exchange holds), children and
    categories is added each value of the others that it lacks. Text is compared with case folded
    and spaces run together, a birthday by its day, the date part of Graph's timestamp, and the
    kept contact's value wins. Personal notes are his own text and stay as written.

    `fields` holds only what `ContactFields` types. A value of another contact that cannot be read
    as its field's type is not copied but named, and no shape raises here: a birthday that is no
    date, text where a list is due or a list where text is, a list entry that is no text, or an
    address with a value outside its five parts or one that is no text, so that an address is
    copied or named whole. The kept contact's own value is written back as it is or not at all:
    where a list of its holds anything but text, or is no list, nothing is added to that field, and
    what the others hold for it is named. So too the email addresses where one of the kept
    contact's has an address or a name that is no text. A kept address or number that is no detail
    holds nothing he could lose, so it is dropped when its list is rewritten, and frees its slot.

    Every other detail is in `not_kept`, a value two others hold in one field once, under the
    first, except a field that only spells the name (`_NAME_SPELLINGS`), which is copied as above
    but never named. So named are: an address or number with no room, another contact's mobile
    phone that the kept contact lacks, a value that differs from the kept contact's, and one
    `ContactFields` cannot write or writes only through softeria's loose body (`_UNCONFIRMED`: the
    mobile phone, job title and personal notes, and the surname, which is copied nowhere)."""
    kept = contact_set.kept
    emails: list[Email] = []
    emails_as_they_are = True
    seen_emails: set[str] = set()
    for email in kept.emails:
        address, name = _as_read(email)
        if not _has_text(address):
            continue
        seen_emails.add(_key(_email, address))
        emails.append(email)
        if not isinstance(address, str) or not isinstance(name, str | None):
            emails_as_they_are = False
    phones: dict[_ContactPoint, list[str]] = {}
    seen_phones: set[str] = set()
    kept_numbers: tuple[tuple[_ContactPoint, str, tuple[str, ...]], ...] = (
        ("business phone", "businessPhones", kept.business_phones),
        ("home phone", "homePhones", kept.home_phones),
    )
    for detail, graph_name, typed in kept_numbers:
        numbers_held, listed = _numbers(kept, graph_name, typed)
        seen_phones |= {_key(_phone, number) for number in numbers_held}
        texts = [number for number in numbers_held if isinstance(number, str)]
        if listed and len(texts) == len(numbers_held):
            phones[detail] = [number for number in texts if _visible(number).strip()]
    seen_phones.add(_key(_phone, kept.mobile_phone))
    added: set[_ContactPoint] = set()
    not_kept: list[NotKept] = []
    for other in contact_set.contacts:
        if other is kept:
            continue
        for email in other.emails:
            address, name = _as_read(email)
            text = (
                _address_alone(address)
                if isinstance(address, str)
                else _plain("emailAddresses", address)
            )
            if not _folded(text):
                continue
            key = _key(_email, address)
            if key in seen_emails:
                continue
            seen_emails.add(key)
            writable = emails_as_they_are and isinstance(address, str)
            if writable and len(emails) < _ROOM["email address"]:
                emails.append(Email(text, name if isinstance(name, str) else None))
                added.add("email address")
            else:
                not_kept.append(NotKept("email address", text, other.item.item))
        numbers: list[tuple[_ContactPoint, object, bool]] = []
        others_numbers: tuple[tuple[_ContactPoint, str, tuple[str, ...]], ...] = (
            ("business phone", "businessPhones", other.business_phones),
            ("home phone", "homePhones", other.home_phones),
        )
        for detail, graph_name, typed in others_numbers:
            values, listed = _numbers(other, graph_name, typed)
            for value in values:
                numbers.append((detail, value, listed))
        numbers.append(("mobile phone", other.mobile_phone, True))
        for detail, number, listed in numbers:
            text = (
                _visible(number).strip()
                if isinstance(number, str)
                else _plain("phones", number)
            )
            key = _key(_phone, number)
            if not _folded(text) or key in seen_phones:
                continue
            seen_phones.add(key)
            held = phones.get(detail) if listed and isinstance(number, str) else None
            if held is not None and len(held) < _ROOM[detail]:
                held.append(text)
                added.add(detail)
            else:
                not_kept.append(NotKept(detail, text, other.item.item))
    details, lost = _other_details(contact_set)
    write = ContactFields(
        email_addresses=tuple(
            EmailAddress(
                email.address, email.name if _visible(email.name or "").strip() else None
            )
            for email in emails
        )
        if "email address" in added
        else None,
        business_phones=tuple(phones["business phone"]) if "business phone" in added else None,
        home_phones=tuple(phones["home phone"]) if "home phone" in added else None,
        **details,
    )
    return MergedFields(write, (*not_kept, *lost))


def _address_alone(stored: str) -> str:
    """`stored` as an address to write or name: without format characters, the display form or
    `mailto:`, in the case it was written. Empty where that leaves nothing, so that there is no
    address."""
    address = _visible(stored).strip()
    if bracketed := _IN_ANGLE_BRACKETS.fullmatch(address):
        address = bracketed[1].strip()
    if address[:7].lower() == "mailto:":
        address = address[7:].strip()
    return address


def _as_read(email: Email) -> tuple[object, object]:
    """The email's address and name, which hold what Graph gave, whatever its type."""
    return email.address, email.name


def _numbers(
    contact: Contact, graph_name: str, typed: tuple[str, ...]
) -> tuple[list[object], bool]:
    """The numbers of one kind the contact holds, and whether Graph's field is a list. Where it is
    not, it is one value that cannot be read, and not the characters `typed` then holds."""
    value = contact.whole.get(graph_name)
    if value is None or _as_list(value) is not None:
        return list(typed), True
    return [value], False


def _as_list(value: object) -> list[object] | None:
    return cast(list[object], value) if isinstance(value, list) else None


def _as_dict(value: object) -> dict[str, object] | None:
    return cast(dict[str, object], value) if isinstance(value, dict) else None


def _texts(value: object) -> list[str] | None:
    """A list field's value where it can be written back as it is: nothing, or a list of text."""
    items = [] if value is None else _as_list(value)
    if items is None:
        return None
    texts = [each for each in items if isinstance(each, str)]
    return texts if len(texts) == len(items) else None


def _key(normalised: Callable[[str], str], value: object) -> str:
    """An address or number as it is compared, one that is no text by its plain text."""
    if isinstance(value, str):
        return _seen(normalised, value)
    return "\0" + _folded(_plain("", value))


def _other_details(contact_set: ContactSet) -> tuple[dict[str, Any], list[NotKept]]:
    """What the other contacts' remaining fields add to the kept contact, by `ContactFields` name,
    and each of their values the kept contact does not end up with, named once a field, those of
    `_NAME_SPELLINGS` not named."""
    kept = contact_set.kept
    copied: dict[str, Any] = {}
    ends_up: dict[str, list[str]] = {}
    """By Graph name, the values the kept contact ends up with, folded."""
    named: set[tuple[str, str]] = set()
    not_kept: list[NotKept] = []
    for other in contact_set.contacts:
        if other is kept:
            continue
        for name, value in other.whole.items():
            if not _is_detail(name) or name in _CONTACT_POINTS:
                continue
            field = _words(name).replace(" ", "_")
            have = ends_up.setdefault(name, _folded_values(name, kept.whole.get(name)))
            items = _as_list(value)
            for each in [value] if items is None else items:
                text = _plain(name, each)
                key = _folded(text)
                if not key or key in have:
                    continue
                if field in _WRITTEN_LISTS:
                    mine = _texts(kept.whole.get(name))
                    if items is not None and isinstance(each, str) and mine is not None:
                        listed: tuple[str, ...] = copied.get(field, tuple(mine))
                        if len(listed) < _LIST_ROOM.get(field, len(listed) + 1):
                            copied[field] = (*listed, each)
                            have.append(key)
                            continue
                elif items is None and not have:
                    if (written := _written_value(field, each)) is not None:
                        copied[field] = written
                        have.append(key)
                        continue
                if name not in _NAME_SPELLINGS and (name, key) not in named:
                    named.add((name, key))
                    words = _WORDS.get(name) or _words(name)
                    not_kept.append(NotKept(words, text, other.item.item))
    return copied, not_kept


def _folded_values(name: str, value: object) -> list[str]:
    """Each value a field holds, as it is compared."""
    items = _as_list(value)
    values = [value] if items is None else items
    return [key for each in values if (key := _folded(_plain(name, each)))]


def _plain(name: str, value: object) -> str:
    """A field's value as plain text: text as written, but for a birthday, which is its day; and of
    anything else its text leaves on one line, joined by ", ". Empty where it has none."""
    if not isinstance(value, str):
        return _one_line(_leaves(value))
    if name == "birthday" and (day := _day(value)):
        return day.isoformat()
    return value


def _leaves(value: object) -> Iterable[str]:
    """The text leaves of a value of any shape. An object's address parts come first, in an
    address's order, and its `@odata` annotations are left out."""
    if (items := _as_list(value)) is not None:
        for each in items:
            yield from _leaves(each)
    elif (parts := _as_dict(value)) is not None:
        rest = (key for key in parts if key not in _ADDRESS_PARTS and "@odata" not in key)
        for key in (*_ADDRESS_PARTS, *rest):
            yield from _leaves(parts.get(key))
    elif value is not None:
        yield str(value)


def _one_line(parts: Iterable[str]) -> str:
    """The parts that hold something, as an address's, each on one line, joined by ", "."""
    return ", ".join(line for part in parts if (line := " ".join(part.split())))


def _folded(text: str) -> str:
    """`text` with case folded and spaces run together."""
    return " ".join(text.casefold().split())


def _day(value: str) -> date | None:
    """The day of a date and time as Graph writes it."""
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _written_value(field: str, value: object) -> str | date | PostalAddress | None:
    """Graph's value of a field as `ContactFields` takes it, or None where the field takes none or
    the value cannot be read as the field's type."""
    if field not in _WRITABLE:
        return None
    if field in ("business_address", "home_address"):
        return _postal_address(value)
    if not isinstance(value, str):
        return None
    return _day(value) if field == "birthday" else value


def _postal_address(value: object) -> PostalAddress | None:
    """Graph's address, where every key with a value is one of the five parts and holds text, so
    that nothing of it is lost; else None."""
    if (parts := _as_dict(value)) is None:
        return None
    given = [
        key for key, part in parts.items() if "@odata" not in key and _plain(key, part).strip()
    ]
    texts = {
        key: part
        for key in given
        if key in _ADDRESS_PARTS and isinstance(part := parts[key], str)
    }
    if len(texts) != len(given):
        return None
    return PostalAddress(*(texts.get(key) for key in _ADDRESS_PARTS))


def _words(name: str) -> str:
    """A Graph field name split into words, in lower case."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).lower()


def _seen(normalised: Callable[[str], str], value: str) -> str:
    """`value` as `merged_fields` compares it: normalised, or where that leaves nothing, as written
    with case folded and spaces run together, marked so it matches no normalised value."""
    return normalised(value) or "\0" + _folded(value)
