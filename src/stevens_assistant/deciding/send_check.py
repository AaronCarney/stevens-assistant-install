"""The send check: the limits every message sent under a setting meets before `submit_call`
(Stevens project, `docs/design/chains/check-send-under-setting.md`; unasked-work R-90, R-204 to
R-206; deciding R-172, R-181, R-183; E6.4 outcomes 1 and 2).

Code here decides from facts already gathered; it reads nothing. What gathers them, the answered
message's headers through `writes` and the counts from the records, is the caller's, so each
check is tested on recorded messages and records alone. Deciding's step 1
(`deciding.send_under_setting_bar`) asks `check_send` for a message sent under a setting.

E6.4's interface, committed before its build: the names and types are fixed; the bodies are the
build's.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import cast

__all__ = [
    "Copied",
    "Headers",
    "Limits",
    "SendCheck",
    "SendFacts",
    "Verdict",
    "bar_of",
    "check_send",
    "copied_limit",
    "unchecked_limit",
    "marked_automatic",
    "over_daily_limit",
    "over_thread_limit",
]


class Headers(StrEnum):
    """The state of the answered message's headers where none could be given."""

    UNREAD = "could not be read"
    """The message answers one whose headers the gatherer could not read, so R-90's check cannot
    run; it asks him (assistant R-200), and is never taken for a message with no mark."""


class Copied(StrEnum):
    """What the copied-words check found (R-183; `copied-words.md`)."""

    NONE = "none"
    """The message copies nothing, or the check found no shared text."""
    FOUND = "found"
    """The message carries words or an attachment copied from an item it may not copy from."""
    NOT_CHECKED = "not checked"
    """The check could not complete, such as an item the run read that cannot be read again
    (assistant R-200)."""


@dataclass(frozen=True)
class Limits:
    """The numbers R-204 and R-205 set, each first default three; his settings may change them
    (`settings/first_defaults.toml`)."""

    daily: int = 3
    """Messages sent under any setting to one address from midnight on his laptop's clock (R-204)."""
    thread: int = 3
    """Messages sent under a setting to one address in one conversation (R-205)."""


_FIRST_DEFAULTS = Limits()
"""The first defaults, three a day and three in a thread, for a caller that gives no limits."""


@dataclass(frozen=True)
class SendFacts:
    """What the send check reads for one message to be sent under a setting."""

    recipients: tuple[str, ...]
    """Every address in To, Cc and Bcc, as the message names them: bare addresses, which the
    gatherer takes from each recipient's `emailAddress.address`, with no display name. The counts
    are matched on each one stripped and in lower case."""
    answered_headers: tuple[tuple[str, str], ...] | Headers | None = None
    """The `internetMessageHeaders` of the message it answers, as (name, value) pairs in the order
    Graph gives them; `None` for a message that answers none; `Headers.UNREAD` where the gatherer
    could not read them, which asks him (assistant R-200; lane-h's security review, fault 1). Any
    other value is taken as headers that could not be read (`headers_unread`). A header not there
    is no mark."""
    sent_today: Mapping[str, int] = field(default_factory=dict[str, int])
    """For each address, the messages sent to it under any setting since midnight on his laptop's
    clock, from the records, keyed in lower case; an address not there has none."""
    sent_in_thread: Mapping[str, int] = field(default_factory=dict[str, int])
    """For each address, the messages sent to it under a setting in this message's conversation, by
    its conversation ID, from the records, keyed in lower case; empty for a new conversation."""
    copied: Copied = Copied.NONE


class Verdict(StrEnum):
    PASSES = "passes"
    BARRED = "barred"
    """Not sent, not put to him; the run's record holds it and the report gives it among the items
    not done (R-206; the send check, 6a)."""
    ASKS = "asks him"
    """Put to him as one he approves on its own (the send check, 6b)."""


@dataclass(frozen=True)
class SendCheck:
    """The send check's answer."""

    verdict: Verdict
    limit: str | None = None
    """The rule that decided, such as "R-90", "R-204", "R-205", "R-183" or "R-200"; `None` where it
    passes."""
    addresses: tuple[str, ...] = ()
    """For R-204 and R-205, each address that would pass its number."""
    mark: str | None = None
    """For R-90, the header that marks the answered message, such as "Auto-Submitted"."""


_Pairs = tuple[tuple[str, str], ...] | None
"""Answered headers that can be read: (name, value) pairs, or None where it answers none."""


def marked_automatic(headers: _Pairs) -> str | None:
    """The name of the first header, in Graph's order, that marks a message as sent automatically or
    as list mail by R-90's list (the send check, step 1), or None where none does. Header names are
    compared in any letter case."""
    for name, value in headers or ():
        text, start_unknown = _uncommented(value)
        if _marks(name.strip().casefold(), _words(text), text, start_unknown):
            return name
    return None


def _uncommented(value: str) -> tuple[str, bool]:
    """A header's value with its comments removed and its folding undone (RFC 5322 sections 3.2.1
    to 3.2.4), and whether an unclosed comment comes before its first word.

    Each whole parenthesised comment, nested or holding a backslash-quoted character, becomes a
    space; a quoted string gives its text without the quotes, and no comment opens inside it; a
    backslash-quoted character outside both is the character. What is not part of a whole comment
    is ordinary text: an unclosed `(`, a stray `)` and a trailing backslash each become a space, and
    the text after them is read. Each run of white space, line breaks included, becomes one space,
    and the ends are stripped. So `(robot) auto-replied` is read as `auto-replied`, `<> (bounce)`
    as `<>`, `(auto-replied` as `auto-replied` and `"bulk"` as `bulk`. An unclosed comment may end
    anywhere, so where one comes before the first word, which of the words after it are the value
    cannot be told, and `_marks` reads each of them."""
    ends = _comment_ends(value)
    kept: list[str] = []
    begun = start_unknown = False
    at = 0
    while at < len(value):
        char = value[at]
        if char == '"':
            text, at = _quoted(value, at + 1)
            kept.append(text)
            begun = begun or _has_word(text)
        elif char == "(":
            end = ends.get(at)
            start_unknown = start_unknown or (end is None and not begun)
            kept.append(" ")
            at = at + 1 if end is None else end
        elif char == "\\" and at + 1 < len(value):
            kept.append(value[at + 1])
            begun = begun or _has_word(value[at + 1])
            at += 2
        elif char in ")\\":
            kept.append(" ")
            at += 1
        else:
            kept.append(char)
            begun = begun or _has_word(char)
            at += 1
    return " ".join("".join(kept).split()), start_unknown


def _has_word(text: str) -> bool:
    """Whether `text` holds a character that `_words` keeps in a word, so that a first word has
    begun: not white space, a separator, a bracket, a quote or a backslash."""
    return any(not c.isspace() and c not in _NO_WORD for c in text)


_NO_WORD = frozenset(';,()"\\')


def _quoted(value: str, at: int) -> tuple[str, int]:
    """The text of the quoted string whose opening quote is just before `at`, without its quotes
    and with each backslash-quoted character as itself, and the index after its closing quote; an
    unclosed string runs to the end."""
    text: list[str] = []
    while at < len(value):
        char = value[at]
        if char == "\\" and at + 1 < len(value):
            text.append(value[at + 1])
            at += 2
            continue
        if char == '"':
            return "".join(text), at + 1
        text.append(char)
        at += 1
    return "".join(text), at


def _comment_ends(value: str) -> dict[int, int]:
    """For each `(` that a later `)` closes, counting nested comments and skipping backslash-quoted
    characters, the index after that `)`; a `(` never closed is absent. One pass, so that a value
    of many unclosed `(` is read in linear time."""
    ends: dict[int, int] = {}
    opened: list[int] = []
    at = 0
    while at < len(value):
        char = value[at]
        if char == "\\":
            at += 2
            continue
        if char == "(":
            opened.append(at)
        elif char == ")" and opened:
            ends[opened.pop()] = at + 1
        at += 1
    return ends




def _words(text: str) -> list[str]:
    """The words of a value without comments, in lower case, split on white space, `;` and `,`, with
    any bracket, quote or backslash left in them dropped, so that `(bulk` reads as `bulk` and a
    bracket standing alone is no word."""
    return [w for w in (_bare(t).casefold() for t in re.split(r"[\s;,]+", text)) if w]


def _bare(text: str) -> str:
    """The text without the brackets, quotes and backslashes `_uncommented` can leave in it."""
    return text.translate(_LEFT_BY_UNCOMMENTED)


_LEFT_BY_UNCOMMENTED = str.maketrans("", "", '()"\\')


_LIST_MAIL = frozenset({"bulk", "junk", "list"})
_SUPPRESSES_REPLIES = frozenset({"all", "autoreply"})


def _marks(name: str, words: list[str], text: str, start_unknown: bool) -> bool:
    """Whether one header, its name casefolded, is one of R-90's marks, read from its value's words
    without comments (`_words`) and, for `Return-Path`, its text. `Auto-Submitted` is read as RFC
    3834 section 5 writes it, a keyword with optional parameters after it, so that `no; x=1` is no
    mark and an empty value, which carries no keyword, is none; `Precedence` by its first word too;
    `X-Auto-Response-Suppress` as a list of words; `Return-Path` as empty where nothing but `<>`
    and space is left. Where `start_unknown`, an unclosed comment comes first and any word may be
    where the value begins, so each is read, erring toward a mark: any word but `no` for
    `Auto-Submitted`, any list-mail word for `Precedence`, and a last word of `<>` for
    `Return-Path`."""
    candidates = words if start_unknown else words[:1]
    if name == "auto-submitted":
        return any(word != "no" for word in candidates)
    if name.startswith("list-"):
        return True
    if name == "precedence":
        return any(word in _LIST_MAIL for word in candidates)
    if name == "x-auto-response-suppress":
        return not _SUPPRESSES_REPLIES.isdisjoint(words)
    if name == "return-path":
        empty = _bare("".join(text.split())) in ("", "<>")
        return empty or (start_unknown and words[-1:] == ["<>"])
    return False


def over_daily_limit(facts: SendFacts, limits: Limits) -> tuple[str, ...]:
    """Each recipient, in the message's order, whom this message would take past R-204's number."""
    return _over(facts.recipients, facts.sent_today, limits.daily)


def over_thread_limit(facts: SendFacts, limits: Limits) -> tuple[str, ...]:
    """Each recipient, in the message's order, whom this message would take past R-205's number in
    its conversation."""
    return _over(facts.recipients, facts.sent_in_thread, limits.thread)


def _over(recipients: tuple[str, ...], sent: Mapping[str, int], number: int) -> tuple[str, ...]:
    """Each recipient already sent `number` or more, once each however often, in whatever letter
    case or with whatever space around it the message or the counts name them, in the spelling the
    message first uses; counts kept under two spellings of one address are added; one message
    counts once."""
    counts: dict[str, int] = {}
    for address, count in sent.items():
        key = address.strip().lower()
        counts[key] = counts.get(key, 0) + count
    over: dict[str, str] = {}
    for each in recipients:
        key = each.strip().lower()
        if key not in over and counts.get(key, 0) >= number:
            over[key] = each
    return tuple(over.values())


def bar_of(facts: SendFacts, limits: Limits = _FIRST_DEFAULTS) -> SendCheck | None:
    """Steps 1, 4 and 5: R-90, R-204 and R-205, the first of them in that order that stops the
    message, whatever step 3 finds; None where none does. Deciding applies it last, only to a
    message still to go without asking him (R-206)."""
    headers = facts.answered_headers
    mark = None if headers_unread(headers) else marked_automatic(cast(_Pairs, headers))
    if mark is not None:
        return SendCheck(Verdict.BARRED, limit="R-90", mark=mark)
    for limit, over in (
        ("R-204", over_daily_limit(facts, limits)),
        ("R-205", over_thread_limit(facts, limits)),
    ):
        if over:
            return SendCheck(Verdict.BARRED, limit=limit, addresses=over)
    return None


def check_send(facts: SendFacts, limits: Limits = _FIRST_DEFAULTS) -> SendCheck:
    """The send check's steps 1, 3, 4 and 5 as one verdict. Copied text, a copied-words check that
    could not complete, or answered headers that could not be read (`unchecked_limit`) ask him
    first: a message put to him is one he approves on its own, so
    it is not sent under a setting and no bar reaches it (unasked-work spec, "Messages sent under a
    setting"). Only then do R-90, R-204 and R-205 bar (`bar_of`). Step 2, each recipient named in
    the covering part (R-181, R-172), is deciding's own and is not checked here."""
    limit = unchecked_limit(facts)
    if limit is not None:
        return SendCheck(Verdict.ASKS, limit=limit)
    barred = bar_of(facts, limits)
    return SendCheck(Verdict.PASSES) if barred is None else barred


def copied_limit(copied: Copied) -> str | None:
    """The rule by which step 3's answer asks him: R-183 for copied text, R-200 for a check that
    could not complete; None where it found nothing. Deciding gives it also where the covering part
    already asks him, so that R-200's word reaches the prompt."""
    if copied == Copied.FOUND:
        return "R-183"
    if copied == Copied.NONE:
        return None
    # `Copied.NOT_CHECKED`, or a value that is none of the three, such as a text a deserialising
    # gatherer gave: the check is not taken as passed (assistant R-200; lane-h's re-review of
    # E6.4's security fixes, finding 4).
    return "R-200"


def unchecked_limit(facts: SendFacts) -> str | None:
    """The rule by which facts the check cannot pass on ask him: step 3's word (`copied_limit`),
    then R-200 where the answered message's headers could not be read, since R-90's check could
    not run and is not taken as passed (assistant R-200); None where neither holds. Deciding gives
    it with its other asks, before the bar."""
    copied = copied_limit(facts.copied)
    if copied is not None:
        return copied
    return "R-200" if headers_unread(facts.answered_headers) else None


def headers_unread(headers: object) -> bool:
    """Whether the answered message's headers could not be read: `Headers.UNREAD`, compared by
    value so that the plain text "could not be read" counts, or any value that is neither a tuple
    of (name, value) pairs of texts nor None, such as a list or a text a deserialising gatherer
    gave. R-90's check cannot run on it, so it is not taken as passed and asks him (assistant
    R-200; lane-h's re-review of E6.4's security fixes, finding 4)."""
    if headers is None:
        return False
    if headers == Headers.UNREAD or not isinstance(headers, tuple):
        return True
    pairs = cast("tuple[object, ...]", headers)
    return not all(_is_pair(each) for each in pairs)


def _is_pair(header: object) -> bool:
    if not isinstance(header, tuple):
        return False
    parts = cast("tuple[object, ...]", header)
    return len(parts) == 2 and all(isinstance(part, str) for part in parts)
