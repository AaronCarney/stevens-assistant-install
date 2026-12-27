"""stevens_assistant.arrivals: reads an item from others before any model or chain uses it: takes out
hidden text, marks text from others, checks the sender and counts floods (Stevens project,
`docs/areas/arrivals/design/arrivals.md`).

`is_flood` is in `floods`, `visible_text` in `hidden_chars`, the HTML pass in `hidden_html`,
`check_sender` in `sender`, `mark_from_others` and its instruction in `marking`."""

from __future__ import annotations

import bisect
import unicodedata
from dataclasses import dataclass

from stevens_assistant.arrivals import hidden_html
from stevens_assistant.arrivals._types import FloodCounts, HiddenTextUnchecked, SenderCheck
from stevens_assistant.arrivals.floods import is_flood
from stevens_assistant.arrivals.hidden_chars import is_invisible, visible_text
from stevens_assistant.arrivals.marking import (
    FROM_OTHERS_INSTRUCTION,
    mark_from_others,
    without_from_others_tags,
)
from stevens_assistant.arrivals.sender import check_sender, from_fields

__all__ = [
    "FROM_OTHERS_INSTRUCTION",
    "FloodCounts",
    "HiddenTextUnchecked",
    "SenderCheck",
    "VisibleHtml",
    "check_sender",
    "from_fields",
    "is_flood",
    "is_invisible",
    "mark_from_others",
    "read_visible_html",
    "visible_html_text",
    "visible_name",
    "visible_text",
    "without_from_others_tags",
]


def visible_name(name: str | None) -> str | None:
    """A display name others wrote, such as a sender's or an attendee's, with the character pass
    of `visible_text` applied, as addresses get it, before it is recorded (R-86, R-114); None where
    no name was given or nothing is left after the pass."""
    if name is None:
        return None
    return visible_text(name).strip() or None


def visible_html_text(html: str) -> str:
    """The text of an HTML body that he would see on opening it, with hidden text left out and the
    pass of `visible_text` applied (R-114). Raises `HiddenTextUnchecked` where it cannot tell.

    The character pass reads the text the HTML pass gives, so that markup breaking an encoding or
    an invisible character's neighbours into elements does not keep it from being found."""
    return visible_text(hidden_html.html_visible_text(html))


@dataclass(frozen=True)
class VisibleHtml:
    """An HTML body's text as `visible_html_text` gives it, and whether either pass left text out."""

    text: str
    hidden: bool
    """Whether the body holds text he would not see on opening it: a run the HTML pass leaves out
    as hidden, an invisible character that can carry text or a stretch of encoded text. The head,
    style blocks and comments, which every mail program's HTML carries, do not count, and nor do
    the characters `_carry_no_text_removed` takes out, though they are removed."""


# Extended_Pictographic, the property by which Unicode joins emoji into one character where a
# joiner stands between them (UAX #29, rule GB11), as the regex package 2026.12.19 gives it: the
# emoji other than the digits, `#`, `*`, the regional indicators and the skin tones, and the blocks
# Unicode keeps for emoji to come. Kana, box drawing and the other symbols of U+203C to U+3299 are
# not in it.
_PICTOGRAPHIC = tuple(
    (int(first, 16), int(last, 16))
    for first, _, last in (
        span.partition("-") if "-" in span else (span, "", span)
        for span in (
            "A9 AE 203C 2049 2122 2139 2194-2199 21A9-21AA 231A-231B 2328 23CF 23E9-23F3 "
            "23F8-23FA 24C2 25AA-25AB 25B6 25C0 25FB-25FE 2600-2604 260E 2611 2614-2615 2618 "
            "261D 2620 2622-2623 2626 262A 262E-262F 2638-263A 2640 2642 2648-2653 265F-2660 "
            "2663 2665-2666 2668 267B 267E-267F 2692-2697 2699 269B-269C 26A0-26A1 26A7 "
            "26AA-26AB 26B0-26B1 26BD-26BE 26C4-26C5 26C8 26CE-26CF 26D1 26D3-26D4 26E9-26EA "
            "26F0-26F5 26F7-26FA 26FD 2702 2705 2708-270D 270F 2712 2714 2716 271D 2721 2728 "
            "2733-2734 2744 2747 274C 274E 2753-2755 2757 2763-2764 2795-2797 27A1 27B0 27BF "
            "2934-2935 2B05-2B07 2B1B-2B1C 2B50 2B55 3030 303D 3297 3299 1F004 1F02C-1F02F "
            "1F094-1F09F 1F0AF-1F0B0 1F0C0 1F0CF-1F0D0 1F0F6-1F0FF 1F170-1F171 1F17E-1F17F "
            "1F18E 1F191-1F19A 1F1AF-1F1E5 1F201-1F20F 1F21A 1F22F 1F232-1F23A 1F23C-1F23F "
            "1F249-1F25F 1F266-1F321 1F324-1F393 1F396-1F397 1F399-1F39B 1F39E-1F3F0 "
            "1F3F3-1F3F5 1F3F7-1F3FA 1F400-1F4FD 1F4FF-1F53D 1F549-1F54E 1F550-1F567 "
            "1F56F-1F570 1F573-1F57A 1F587 1F58A-1F58D 1F590 1F595-1F596 1F5A4-1F5A5 1F5A8 "
            "1F5B1-1F5B2 1F5BC 1F5C2-1F5C4 1F5D1-1F5D3 1F5DC-1F5DE 1F5E1 1F5E3 1F5E8 1F5EF "
            "1F5F3 1F5FA-1F64F 1F680-1F6C5 1F6CB-1F6D2 1F6D5-1F6E5 1F6E9 1F6EB-1F6F0 "
            "1F6F3-1F6FF 1F7DC-1F7F0 1F80C-1F80F 1F848-1F84F 1F85A-1F85F 1F888-1F88F "
            "1F8AE-1F8AF 1F8BC-1F8BF 1F8C2-1F8CF 1F8D9-1F8FF 1F90C-1F93A 1F93C-1F945 "
            "1F947-1F9FF 1FA58-1FA5F 1FA6E-1FAFF 1FC00-1FFFD"
        ).split()
    )
)
_PICTOGRAPHIC_FIRSTS = tuple(first for first, _ in _PICTOGRAPHIC)
_SKIN_TONES = frozenset(map(chr, range(0x1F3FB, 0x1F400)))
_KEYCAP_BASES = frozenset("0123456789#*")
_SELECTORS = frozenset("\ufe0e\ufe0f")
_SOFT_HYPHEN, _JOINER, _EMOJI_STYLE, _KEYCAP = "\u00ad", "\u200d", "\ufe0f", "\u20e3"
# The letters a soft hyphen leaves on each side at least, as hyphenation does (TeX's least for
# English on the left, and Word's), so that no break splits off one letter.
_LEAST_LETTERS = 2


def _carry_no_text_removed(text: str) -> str:
    """`text` without the invisible characters that, each where it has its use, spell nothing: a
    soft hyphen where a word may break, at least two letters, each with its accents, either side of
    it and of the next soft hyphen; one presentation selector after an emoji, or before the keycap
    mark after a digit, `#` or `*`; and a joiner that joins two emoji into one sequence, the first
    with its selector or skin tone. Each is removed from the text shown, but none of them there says
    that he would not see some of the text. Anywhere else, and in any run, they count, since a run
    of them, one in every gap, or a zero-width space, a tag character or any other selector, can
    spell a message (the commit security review of afcf09bc; meta's review of f7c6debf, low 7)."""
    return "".join(c for i, c in enumerate(text) if not _carries_no_text(text, i))


def _carries_no_text(text: str, at: int) -> bool:
    character = text[at]
    before = text[at - 1] if at > 0 else ""
    after = text[at + 1] if at + 1 < len(text) else ""
    if character == _SOFT_HYPHEN:
        return _letters_before(text, at) >= _LEAST_LETTERS <= _letters_after(text, at)
    if character in _SELECTORS:
        if after in _SELECTORS:
            return False
        return _pictographic(before) or (
            character == _EMOJI_STYLE and before in _KEYCAP_BASES and after == _KEYCAP
        )
    if character == _JOINER:
        if before == _EMOJI_STYLE or before in _SKIN_TONES:
            before = text[at - 2] if at >= 2 else ""
        return _pictographic(before) and _pictographic(after)
    return False


def _pictographic(character: str) -> bool:
    if not character:
        return False
    code = ord(character)
    span = bisect.bisect_right(_PICTOGRAPHIC_FIRSTS, code) - 1
    return span >= 0 and code <= _PICTOGRAPHIC[span][1]


def _letters_before(text: str, at: int) -> int:
    """The letters, each with the combining marks after it, that run up to `at`, up to the least."""
    count, index = 0, at - 1
    while count < _LEAST_LETTERS:
        while index >= 0 and unicodedata.category(text[index]).startswith("M"):
            index -= 1
        if index < 0 or not unicodedata.category(text[index]).startswith("L"):
            break
        count, index = count + 1, index - 1
    return count


def _letters_after(text: str, at: int) -> int:
    """The letters, each with the combining marks after it, that follow `at`, up to the least."""
    count, index = 0, at + 1
    while count < _LEAST_LETTERS:
        if index >= len(text) or not unicodedata.category(text[index]).startswith("L"):
            break
        index += 1
        while index < len(text) and unicodedata.category(text[index]).startswith("M"):
            index += 1
        count += 1
    return count


def read_visible_html(html: str) -> VisibleHtml:
    """`visible_html_text`, and whether it left hidden text out, for a prompt that shows a body he
    wrote and tells him that it carries text he does not see (meta's ruling of 2026-12-22 on a
    draft's HTML in the approval prompt). Raises `HiddenTextUnchecked` as `visible_html_text` does."""
    text, hidden = hidden_html.html_visible_text_found(html)
    shown = visible_text(text)
    return VisibleHtml(shown, hidden or shown != _carry_no_text_removed(text))
