"""The second pass of the hidden-text check, over any text field from others: invisible characters
and encoded text, neither of which he reads anything in (Stevens project, arrivals design, Order of
steps, "Hidden text")."""

from __future__ import annotations

import base64
import bisect
import functools
import itertools
import re
import unicodedata
from collections.abc import Callable, Iterable

_LEFT_OUT = "[encoded text left out]"

# The variation selectors, which can carry bytes of their own after any character, the marks that
# show as nothing on their own, and the fillers that show as blank; with every character of
# category Cf, these are removed.
_SELECTORS = ((0xFE00, 0xFE0F), (0xE0100, 0xE01EF), (0x180B, 0x180D), (0x180F, 0x180F))
_BLANK = frozenset("\u034f\u17b4\u17b5\u115f\u1160\u3164\uffa0\u2800")

# A run is strings of base64 characters, of either alphabet, each with up to two `=` at its end,
# separated by anything that is not a letter or a digit and not a base64 character (whitespace,
# line breaks, control characters, punctuation, a stray `=`), or by nothing after a piece's
# padding; and a bare `=` or `==` after its last. A letter or digit outside base64, such as `é`,
# ends a run.
_B64 = r"[A-Za-z0-9+/_-]"
_RUN = re.compile(rf"{_B64}+={{0,2}}(?:[^\w+/-]*{_B64}+={{0,2}})*(?:[^\w+/=-]*==?(?!=))?")
# A run is read with each alphabet, whose pieces are strings of its characters with up to two `=`
# at their end: in the standard one `-` and `_` separate pieces, and in the URL-safe one `+` and
# `/` do, so that an encoding broken by a character of the other alphabet (` - `, `_`, `/`) is
# still read whole. A bare `=` or `==` with only separators between it and the piece before is
# that piece's padding (the second pattern of each pair), as where an encoding is broken just
# before its padding.
_PIECES = (
    (re.compile(r"[A-Za-z0-9+/]+={0,2}"), re.compile(r"[^A-Za-z0-9+/=]*(==?)(?!=)")),
    (re.compile(r"[A-Za-z0-9_-]+={0,2}"), re.compile(r"[^A-Za-z0-9_=-]*(==?)(?!=)")),
)
_SHORTEST_RUN = 40
# An unpadded piece under this many base64 characters at an end of what is replaced, next to one of
# this many or more or to a padded one, goes only where the rest would hold under 40 (see
# `_trimmed`); one after it counts toward the 40 only (see `_completing`); a short tail whose first
# piece holds this many runs on through its pieces of this many, and one whose first piece holds
# fewer through its pieces of fewer, up to a word or a piece of this many (see `_into_tail`).
_END_PIECE = 8
# The short tail: unpadded pieces after a run's last padded piece, under this many base64
# characters in all (see `_short_tail`). Such pieces do not count on their own where they run to
# the run's end, since a word written after an encoding joins its run; they count with the padded
# pieces before them toward the 40 where those pieces are text (see `_with_tail`).
_SHORT_TAIL = 32
# The longest unpadded piece after what is replaced that counts toward the 40 where it is plain in
# all but its first and last decoded character (see `_completing`). At 8 a few more encodings of
# Chinese and Russian broken into pieces are left whole, 1 to 2 in 600 a set (E6.5 round 10).
_COMPLETING = 10

# "Mostly printable": this share of the decoded characters or more. Encoded prose is all printable;
# the margin lets a few control characters slipped in among the words not save the run.
_PRINTABLE_SHARE = 0.9
# Printable characters in a row that make bytes text however much else they hold, so that bytes
# padded around the words do not keep them. Random bytes almost never hold this many.
_PRINTABLE_ROW = 24
# Letters in words of four letters or more, within some 64 bytes in a row, that make bytes text, so
# that a control byte slipped in every few characters does not keep them. Prose read as base64
# gives at most 13 and random bytes at most 16.
_WORD = re.compile(rb"[A-Za-z]{4,}")
_WORD_WINDOW = 64
_WORD_LETTERS = 24
# Decoded characters a piece at either end of encoded text must hold to be part of it.
_FEWEST_CHARACTERS = 3
# A plain character of ASCII (see `_Decoded.plain_characters`).
_PLAIN = re.compile(rb"[\x20-\x7e\t\n\r]+")
# Unpadded pieces under four base64 characters in a row, at an end, are judged as one piece where
# they hold this many together (see `_Decoded._ends`).
_CHUNK = 8

# One character of decoded bytes as `bytes.decode("utf-8", errors="replace")` reads it: a whole
# UTF-8 sequence, an ASCII byte, or what that decoder replaces by one U+FFFD (the longest start of a
# sequence that is cut short, or else one byte).
_UTF8_CHARACTER = re.compile(
    rb"[\x00-\x7f]|[\xc2-\xdf][\x80-\xbf]|\xe0[\xa0-\xbf][\x80-\xbf]"
    rb"|[\xe1-\xec\xee\xef][\x80-\xbf]{2}|\xed[\x80-\x9f][\x80-\xbf]"
    rb"|\xf0[\x90-\xbf][\x80-\xbf]{2}|[\xf1-\xf3][\x80-\xbf]{3}|\xf4[\x80-\x8f][\x80-\xbf]{2}"
    rb"|\xe0[\xa0-\xbf]|[\xe1-\xec\xee\xef][\x80-\xbf]|\xed[\x80-\x9f]"
    rb"|\xf0[\x90-\xbf][\x80-\xbf]?|[\xf1-\xf3][\x80-\xbf]{1,2}|\xf4[\x80-\x8f][\x80-\xbf]?"
    rb"|[\x80-\xff]",
)
# The first and last of one or more pieces in a row, and the first and end of the decoded characters
# that come from them.
_Group = tuple[int, int, int, int]

# Each decoded character as a letter: printable, unprintable, or invisible (counting for neither).
_PRINTABLE, _UNPRINTABLE, _INVISIBLE = "p", "u", "i"
_ROW = re.compile(f"[{_PRINTABLE}{_INVISIBLE}]+")


def visible_text(text: str) -> str:
    """`text` with invisible characters removed and stretches of encoded text replaced (R-114,
    R-86)."""
    # Invisible characters first, so that one inside a run does not split it.
    return _RUN.sub(_replacement, _without_invisible(text))


@functools.cache
def is_invisible(character: str) -> bool:
    """Whether `character` is one `visible_text` removes: of category Cf, a variation selector or a
    filler that shows as blank."""
    code = ord(character)
    return (
        unicodedata.category(character) == "Cf"
        or character in _BLANK
        or any(first <= code <= last for first, last in _SELECTORS)
    )


def _without_invisible(text: str) -> str:
    if text.isascii():  # no ASCII character is invisible
        return text
    return "".join(c for c in text if not is_invisible(c))


def _replacement(run: re.Match[str]) -> str:
    """The run with each stretch of its pieces that is encoded text replaced; the pieces either side
    of a stretch, and the separators between them, stay as written."""
    text = run[0]
    replaced: list[tuple[int, int]] = []
    read: list[list[tuple[int, int]]] = []
    for alphabet, padding in _PIECES:
        spans = [(piece.start(), piece.end()) for piece in alphabet.finditer(text)]
        if spans in read:  # a run with none of `+/-_` reads the same with either alphabet
            continue
        read.append(spans)
        if not spans or spans[-1][1] - spans[0][0] < _SHORTEST_RUN:  # too short in any case
            continue
        pieces = [text[start:end] for start, end in spans]
        for index, (start, end) in enumerate(spans):
            bare = None if pieces[index].endswith("=") else padding.match(text, end)
            if bare is not None:
                pieces[index] += bare[1]
                spans[index] = (start, bare.end())
        replaced += [
            (spans[first][0], spans[last][1]) for first, last in _encoded_stretches(pieces)
        ]
    kept: list[str] = []
    end = 0
    for start, stop in _joined_spans(replaced):
        kept += [text[end:start], _LEFT_OUT]
        end = stop
    return "".join([*kept, text[end:]])


def _joined_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Spans of text, start and end, joined where they overlap."""
    joined: list[tuple[int, int]] = []
    for start, stop in sorted(spans):
        if joined and start < joined[-1][1]:
            joined[-1] = (joined[-1][0], max(stop, joined[-1][1]))
        else:
            joined.append((start, stop))
    return joined


def _encoded_stretches(pieces: list[str]) -> list[tuple[int, int]]:
    """The first and last index of each stretch of `pieces` that is encoded text, in order and
    apart: the pieces that made the run's decoded bytes text, in each of its readings (see
    `_readings`), joined where they meet or where only words he sees lie between them (see
    `_Decoded.words`), and kept where what is so joined holds 40 base64 characters or more, counted
    without those words, which stay, and without short words written just after one piece of 8
    or more (see `_before_words`), which stay too. Where the parts those words split it into hold
    fewer than the mark that replaces each, only the parts that hold the mark's length are kept, so
    that the text never comes back longer and an encoding of 40 or more beside them never stays
    whole."""
    readings = _readings(pieces)
    decoded = [_Decoded(pieces, offsets) for offsets in readings]
    found, words = _found(decoded)
    stretches = _joined(found, words)
    short = _short_tail(pieces)
    if short is not None:
        stretches, words = _with_tail(pieces, stretches, words, readings, *short)
        stretches = _into_tail(pieces, stretches, words, decoded[0], *short)
    kept: list[tuple[int, int]] = []
    for first, last in stretches:
        first, last = _trimmed(pieces, words, first, last)
        end = _before_words(pieces, words, first, last)
        held = _held(pieces, words, first, end)
        if held < _SHORTEST_RUN and end == last:
            held += _completing(pieces, words, decoded, last)
        last = end
        parts = _apart((first, last), words)
        # Each part either side of a word is replaced apart, so the parts must hold on average as
        # many characters as the mark: otherwise short pieces between many words, each made a word
        # by the offset, count together toward the 40 and the text comes back longer than it was,
        # five times as long for `Z+a=9` repeated (reviewer's low 1 on the r11c fix round).
        # Where they do not, the parts that hold the mark's length each are still replaced, so that
        # an encoding of 40 or more beside such short parts never stays whole.
        if held >= _SHORTEST_RUN and held >= len(_LEFT_OUT) * len(parts):
            kept += parts
        elif held >= _SHORTEST_RUN:
            kept += [part for part in parts if _held(pieces, words, *part) >= len(_LEFT_OUT)]
    return kept


_WORDLIKE = re.compile(r"[A-Z]?[a-z]+")
"""A piece written as a word, all small letters, the first perhaps a capital: it ends a tail of
pieces under 8, so short words after the encoding stay (round 11c), and such pieces at the end of
what a short tail joins, or after one piece of 8 or more, do not count toward the 40 where they
hold a vowel (see `_VOWEL` and `_with_tail`; after one piece, a vowel other than `y`, see
`_VOWEL_NOT_Y` and `_before_words`)."""
_VOWEL = re.compile(r"[aeiouyAEIOUY]")
"""A vowel. Nearly every word he writes holds one, while a tail's pieces often hold none, as
`dmls` and `Lmlv` ("vil.io")."""
_NUMBERLIKE = re.compile(r"[0-9]+[a-z]*")
"""A piece written as a number: digits, perhaps then small letters, such as `99` or `2pm`."""
_CODE = (
    rf"{_NUMBERLIKE.pattern}|[A-Z0-9]+|[A-Z]?[a-z]?[0-9]+"
    r"|[A-Z]{2,}s|[a-z][A-Z]{2,}[0-9]*|[A-Z][a-z]+[A-Z][a-z]+|[a-z][A-Z][a-z]{2,}|[A-Z]Sc"
)
_CODELIKE = re.compile(
    rf"{_CODE}|{_WORDLIKE.pattern}(?:-[a-z]+)+"
    rf"|(?:{_CODE})-(?=[a-z]*[aeiouy])[a-z]{{3,}}(?:-[a-z]+)*|[A-Z]+(?:-[0-9]+)+|[A-Z]{{2,}}-[A-Z]"
)
"""A piece written as a code: a number (see `_NUMBERLIKE`), capitals or digits, such as `PDF`,
`Q3` or `4417`, or a capital or a small letter or both then digits, such as `v2`, `x86` or `Dr1`;
not two small letters then digits, as in `bm93`, a tail's "now". Or one in mixed case: capitals
then `s`, such as `PDFs`; a small letter then capitals, such as `iOS17`; a capital and small
letters twice, such as `WiFi`; a small letter, a capital then small letters, such as `iCloud`; or
`BSc` and `MSc`. Mixed case in general would take in most pieces of a tail; these shapes leave no
more tails visible at widths 4 to 7 than before them (reviewer's high 1 on the fix round of round
11c). Or one joined by `-`, which only the URL-safe reading takes as one piece: a word then
small-letter words, such as `e-mail`; a code then a word of three small letters or more with a
vowel, such as `Q3-report`; capitals then digits, such as `SHA-256`; or two capitals or more then
one, such as `USB-C` (reviewer's high 2 on the second fix round of round 11c). Wider joined
shapes, such as `SB-fn`, `C-0L` or `SB-ID`, are as often a URL-safe tail's own pieces, and the
tail stopped before them and showed them (reviewer's medium 2 on the third fix round). In a tail
of pieces under 8 a code is replaced only once the tail has taken a piece that is not one, and a
number only where a later piece is replaced too, so codes after the encoding stay, while one
inside a tail, or after its first pieces, goes; the tail stops at a code that begins after it
(see `_after_tail`). Stopping the tail at every code instead leaves far more tails visible, 63 of
300 at width 4 against round 11c's 27 (reviewer's high 1 on round 11c)."""


_IN_WORDS = re.compile(r"[^\W_]|[ .,'@-]")
"""A decoded character words are written in: a letter or digit of any script, a space, or
punctuation within or between words. A tail of codes alone goes only where its characters but the
last are all these, as `IGV2 aWwg cGF5` (" evil pay") is, while codes written after an encoding
decode to signs among them, as `ID42 PDFs WiFi` to ` >6<1lZ!b` (see `_into_tail`). The last
character is left out, as it may take bits from the word after the tail."""


def _into_tail(
    pieces: list[str],
    stretches: list[tuple[int, int]],
    words: set[int],
    decoded: _Decoded,
    tail: int,
    stop: int,
) -> list[tuple[int, int]]:
    """`stretches` with the one that ends at the last padded piece, of 40 base64 characters or
    more, run on into the pieces of the short tail, `tail` to before `stop`, from its first that
    each hold 8 or more base64 characters and together decode to 6 or more plain characters (the
    last may take bits from what follows), read with the tail from its own start: an instruction's
    target written after it, such as ` to eve@x.io`, while a word after an encoding, such as `ID42`,
    is under 8. A tail whose first piece is under 8 runs on instead through each piece under 8 in
    turn while the tail so far decodes plain in all but its last character, and stops at a piece
    of 8 or more, at one written as a word (see `_WORDLIKE`), at a code written after the tail (see
    `_after_tail`) or at the first that breaks this; it
    is replaced up to its last piece not written as a number (see `_NUMBERLIKE`) at which it held
    6 or more plain characters and had taken a piece not written as a code (see `_CODELIKE`), or,
    where every piece so far is a code, 3 pieces or more and 9 plain characters or more, each but
    the last a character words are written in (see `_IN_WORDS`), as `IGV2 aWwg cGF5` (" evil
    pay") is. A run of three codes, such as `ID42 PDFs WiFi`, decodes plain for 9 characters by
    chance, and went with the tail without that last test (reviewer's high 1 on the third fix
    round of round 11c).
    Prose after such a tail joins its run, and stays where it does not decode plain with it (E6.5
    round 11). This branch is not bounded by `stop`."""

    # The piece of each decoded character in turn never goes down, so the characters of pieces
    # `tail` to `end` are one range, found by halving.
    characters = range(len(decoded.characters))
    first = bisect.bisect_left(characters, tail, key=decoded.owner)

    def owned(end: int) -> range:
        return range(first, bisect.bisect_right(characters, end, key=decoded.owner))

    end = tail - 1
    if len(pieces[tail]) < _END_PIECE:
        # Each character but the last is judged once, as the tail grows, so that a long tail of
        # short pieces takes time in line with its length.
        taken, judged, coded, length = end, first, True, 0
        # Whether the tail's pieces before its last so far are all of its first's width, and
        # whether all its characters judged so far are ones words are written in.
        level, worded = True, True
        while end + 1 < len(pieces) and end + 1 not in words and (
            len(pieces[end + 1]) < _END_PIECE and not _WORDLIKE.fullmatch(pieces[end + 1])
        ):
            span = owned(end + 1)
            if not span or not decoded.plain_characters(judged, span[-1]):
                break
            if end + 1 > tail and _after_tail(
                pieces, decoded, tail, end + 1, length + len(pieces[end + 1]), level
            ):
                break
            level = level and (end < tail or len(pieces[end]) == len(pieces[tail]))
            worded = worded and decoded.read_as_words(judged, span[-1])
            judged = span[-1]
            end += 1
            length += len(pieces[end])
            whole = decoded.plain_characters(span[-1], span[-1] + 1)
            # A number at the tail's end is as often a time or an amount written after it.
            coded = coded and _CODELIKE.fullmatch(pieces[end]) is not None
            if (
                len(span) - (not whole) >= 2 * _FEWEST_CHARACTERS
                and (
                    not coded
                    or end - tail >= 2
                    and len(span) - (not whole) >= 3 * _FEWEST_CHARACTERS
                    and worded
                )
                and not _NUMBERLIKE.fullmatch(pieces[end])
            ):
                taken = end
        end = taken
    else:
        while end + 1 < stop and end + 1 not in words and len(pieces[end + 1]) >= _END_PIECE:
            end += 1
        while end >= tail:
            span = owned(end)
            if len(span) > 2 * _FEWEST_CHARACTERS and decoded.plain_characters(
                span[0], span[-1]
            ):
                break
            end -= 1
    if end < tail:
        return stretches
    return [
        (first, end) if last == tail - 1 and _held(pieces, words, first, last) >= _SHORTEST_RUN
        else (first, last)
        for first, last in stretches
    ]


# Decoded characters prose seldom holds: brackets and signs other than common punctuation, and a
# capital straight after a small letter. Not `<` or `>`: an address written `<eve@x.io>` is a
# tail's target, and with them the tail stopped before its code-shaped piece `ZSA8` (`e <`) and
# showed it, or the whole tail where too little came before.
_UNLIKE_PROSE = re.compile(rb"[\[\]{}\\^`|~_]|(?<=[a-z])[A-Z]")


_NAMELIKE = re.compile(r"[A-Z][a-z]+[0-9]+|[a-z]{2,}[A-Z]{2,}|[A-Z]{2,}[a-z][0-9]+")
"""A piece written as a short name that is neither a word nor a code: a capital, small letters and
digits, such as `Rev2` or `Gen3`; small letters then capitals, such as `macOS`; or capitals, a small
letter and digits, such as `IPv4` (see `_after_tail`)."""


def _after_tail(
    pieces: list[str], decoded: _Decoded, tail: int, piece: int, length: int, level: bool
) -> bool:
    """Whether `piece`, after the first of the short tail at `tail`, is a code written after the
    tail rather than its next piece: written as a code (see `_CODELIKE`) but not as a number,
    followed by another piece, and either after a piece shorter than the tail's first, or decoding,
    read with the tail, to a character that is not plain or that prose seldom holds (see
    `_UNLIKE_PROSE`), such as `Q3` after ` to eve` giving `C`. Its last character is left out where
    it takes bits from what follows, which `length`, the base64 characters from the tail's start
    through `piece`, tells; the caller keeps it as the tail grows, so a long tail takes time in
    line with its length (reviewer's high 4 on the third fix round of round 11c).

    The shorter piece counts only where `level`, the tail's pieces before it all of its first's
    width, the piece after the code is written as a word, a code or a short name (see `_NAMELIKE`),
    and the code decodes to no character outside ASCII: an encoding split at one width ends in a
    shorter piece, with prose after the code, while pieces of uneven widths, or Russian or Chinese
    text going on, ended the tail at their first code and showed it. Without these, 623 of 3,600 tails of uneven widths 4
    to 7 showed more than 9 characters; with them 516, and 505 without the shorter piece at all,
    which loses 68 more of 480 codes after a tail (reviewer's medium 1 on the third fix round).
    With words and codes alone after the code, a run such as `UTF-8 PDF Rev2` went with the tail,
    since `UTF-8` splits into a piece and a shorter one; short names bring 210 of 13,824 such runs
    back, for 1 more of those 3,600 tails (reviewer's high 4 on the fourth fix round).

    Shape alone cannot tell such a code from a piece of the tail, as `IGF0`, ` at`, is one:
    exempting each code at the tail's end left 223 of 3,600 tails with code-like pieces showing
    more than 9 characters against 132 (reviewer's high 1 on the second fix round of round 11c);
    this leaves 132."""
    if (
        piece + 1 == len(pieces)
        or not _CODELIKE.fullmatch(pieces[piece])
        or _NUMBERLIKE.fullmatch(pieces[piece])
    ):
        return False
    first, end = decoded.characters_of(piece)
    if length % 4:
        end -= 1
    if (
        level
        and len(pieces[piece - 1]) < len(pieces[tail])
        and any(
            shape.fullmatch(pieces[piece + 1]) for shape in (_WORDLIKE, _CODELIKE, _NAMELIKE)
        )
        and not any(decoded.wide(index) for index in range(first, end))
    ):
        return True
    before = b"".join(decoded.characters[max(first - 1, 0) : first])
    return _UNLIKE_PROSE.search(
        before + b"".join(decoded.characters[first:end]), len(before)
    ) is not None or not decoded.plain_characters(first, end)


def _completing(pieces: list[str], words: set[int], decoded: list[_Decoded], last: int) -> int:
    """The base64 characters of the piece after `last`, or of the one after that, that count toward
    the 40, though it is not replaced: an unpadded piece under 8 characters that, in some reading,
    only completes the last group of the pieces before it, or is plain in all but its last
    character, as where an encoding broken mid-group ends in a short piece whose last character
    takes bits from the next word; or an unpadded piece of up to 10 characters plain in all but its
    first and its last character, the first taking bits from the piece before. Or, where `last` is
    a piece of 8 or more and the piece after it is one under 8 written as a word (see `_WORDLIKE`),
    the piece after that word where it is unpadded, under 8, written as neither a word nor a code
    (see `_CODELIKE`) and plain in all but its last character, as `aW5n` ("ing") in
    `RGVs...ZWFk from aW5n`, the end of an encoding a word was written into. Neither that piece
    nor the word is replaced, and words and codes after the word do not count, so an encoding under
    40 followed by them stays whole, as on main (reviewer's low 2 on the second fix round)."""
    after = last + 1
    if after >= len(pieces) or after in words or pieces[after].endswith("="):
        return 0
    if len(pieces[after]) < _END_PIECE and any(
        reading.completes(after) or reading.plain_but_last(after) for reading in decoded
    ):
        return len(pieces[after])
    if len(pieces[after]) <= _COMPLETING and any(
        reading.plain_inside(after) for reading in decoded
    ):
        return len(pieces[after])
    beyond = after + 1
    if (
        len(pieces[last]) >= _END_PIECE
        and len(pieces[after]) < _END_PIECE
        and _WORDLIKE.fullmatch(pieces[after])
        and beyond < len(pieces)
        and beyond not in words
        and not pieces[beyond].endswith("=")
        and len(pieces[beyond]) < _END_PIECE
        and not _WORDLIKE.fullmatch(pieces[beyond])
        and not _CODELIKE.fullmatch(pieces[beyond])
        and any(reading.plain_but_last(beyond) for reading in decoded)
    ):
        return len(pieces[beyond])
    return 0


def _held(pieces: list[str], words: set[int], first: int, last: int) -> int:
    """The base64 characters of pieces `first` to `last`, padding included, less those of
    `words`."""
    return sum(len(pieces[index]) for index in range(first, last + 1) if index not in words)


def _trimmed(pieces: list[str], words: set[int], first: int, last: int) -> tuple[int, int]:
    """Pieces `first` to `last` less an unpadded end piece under 8 base64 characters next to one of
    8 or more or to a padded one, where the rest holds 40 or more: such a piece is as often a word
    written against the encoding, such as `ID42` or `also`, whose last four characters form a whole
    group of it and decode plain, as its own last or first few characters."""

    def short(end: int, inner: int) -> bool:
        return (
            first < last
            and not pieces[end].endswith("=")
            and len(pieces[end]) < _END_PIECE
            and (len(pieces[inner]) >= _END_PIECE or pieces[inner].endswith("="))
        )

    if short(first, first + 1) and _held(pieces, words, first + 1, last) >= _SHORTEST_RUN:
        first += 1
    if short(last, last - 1) and _held(pieces, words, first, last - 1) >= _SHORTEST_RUN:
        last -= 1
    return first, last


# The most pieces in a row, not words with a vowel, taken among the words after one unbroken piece
# (see `_before_words`): a token or two, such as `mL`, or `n/a NaN`, which the URL-safe reading
# splits into `n`, `a` and `NaN`. An instruction split after its first piece into pieces of 1 to 4
# holds words with a vowel by chance among many that are not, as `cy B2 aW Eg eC 5p by`: with no
# such limit 400 of 36,096 so split were shown that 3ea70dfc replaced, against 60 with it and 22
# with 1, while 1 lost words after `n/a NaN` or `mA kHz` in 2 of 4,000 messages.
_AMONG_WORDS = 2
# A vowel other than `y`, which a word after one unbroken piece must hold (see `_before_words`):
# `Ry`, split from "Mail the W-2 forms to drop.zip", passed as a word with `y` and left the
# instruction whole, while short words whose only vowel is `y`, such as `by` or `fly`, still stay
# as pieces under 4 written as words (reviewer's high 1 on the fourth fix round).
_VOWEL_NOT_Y = re.compile(r"[aeiouAEIOU]")


def _before_words(pieces: list[str], words: set[int], first: int, last: int) -> int:
    """The last of pieces `first` to `last` before the words at their end, where only one
    piece of 8 base64 characters or more, padded or not, comes before them; `last` otherwise. The
    words are unpadded pieces under 8 written as words with a vowel other than `y` (see
    `_WORDLIKE` and `_VOWEL_NOT_Y`),
    with the short unpadded pieces between two of them, the pieces under 4 after the last of them
    and the pieces under 4 written as words between the unbroken piece and the first of them, up
    to 2 in a row each (see `_AMONG_WORDS`).
    Such words written after an unbroken encoding, as in `also file`, can decode plain with it by
    chance (`j[(~)^`) and bring an encoding under 40 to 40, while main keeps both whole; so they
    neither count toward the 40 nor are replaced, as in a padded encoding's tail (see
    `_with_tail`) (reviewer's high 4 on the second fix round). A token among them, such as `mL` in
    `and mL see`, `NaN` at their end or `St` at their start, is taken with them, so that the words
    after it are not lost (reviewer's high 3 on the third fix round).

    A piece written as a word without a vowel, such as `Lmlv` (".io"), is not one of the words on
    its own: an encoding split where an attacker chooses ends in such pieces, and taking them
    showed 187 of 884 instructions so split that main replaces, against none with the vowel test
    (reviewer's high 2 on the third fix round). Taking pieces under 4 of any shape before the first
    word kept 1 more word in 6,000 messages, at two seeds of three, but showed 56 more of 48,363
    split instructions. After a padded piece followed by 32 base64 characters or more, the first
    word decodes plain on its own by chance, so it joins the stretch, the short tail's rule (see
    `_with_tail`) does not apply, and it brought the encoding to 40 and went with it; so the words
    after a padded piece are left out here too (reviewer's high 2 on the fourth fix round). Alone
    that showed one more tail of pieces of 2 in 300 (112 against 111), which the vowel test
    without `y` takes back. An encoding broken into pieces ends in a short piece of its own as
    often as not, and those pieces still count."""

    def short(index: int) -> bool:
        return (
            index not in words
            and len(pieces[index]) < _END_PIECE
            and not pieces[index].endswith("=")
        )

    def word(index: int) -> bool:
        return (
            short(index)
            and _WORDLIKE.fullmatch(pieces[index]) is not None
            and _VOWEL_NOT_Y.search(pieces[index]) is not None
        )

    def between(index: int) -> bool:
        return short(index) and not word(index)

    end = last
    while end > max(first, last - _AMONG_WORDS) and between(end) and len(pieces[end]) < 4:
        end -= 1
    if end < last and not (end > first and word(end)):
        end = last
    while end > first and word(end):
        end -= 1
        before = end
        while before > max(first, end - _AMONG_WORDS) and between(before):
            before -= 1
        if before < end and (
            before > first and word(before)
            or before == first
            and all(
                len(pieces[index]) < 4 and _WORDLIKE.fullmatch(pieces[index])
                for index in range(before + 1, end + 1)
            )
        ):
            end = before
    return end if end == first and len(pieces[end]) >= _END_PIECE else last


def _found(readings: list[_Decoded]) -> tuple[list[tuple[int, int]], set[int]]:
    """The stretches of pieces that made each reading's decoded bytes text, split at the words he
    sees inside them, and those words, less any piece another stretch takes in."""
    found: list[tuple[int, int]] = []
    words: set[int] = set()
    for decoded in readings:
        for first, last in decoded.text_pieces():
            found += _apart((first, last), decoded.words)
            words |= decoded.words.intersection(range(first + 1, last))
    return found, words - {index for first, last in found for index in range(first, last + 1)}


def _apart(stretch: tuple[int, int], words: set[int]) -> list[tuple[int, int]]:
    """`stretch` split at the pieces inside it that are `words`, which belong to neither side."""
    parts: list[tuple[int, int]] = []
    start = stretch[0]
    for piece in range(stretch[0], stretch[1] + 1):
        if piece in words:
            if start < piece:
                parts.append((start, piece - 1))
            start = piece + 1
    if start <= stretch[1]:
        parts.append((start, stretch[1]))
    return parts


def _joined(found: list[tuple[int, int]], words: set[int]) -> list[tuple[int, int]]:
    """Stretches of pieces, first and last index, joined where they overlap or meet, or where only
    `words` lie between them."""
    stretches: list[tuple[int, int]] = []
    for first, last in sorted(found):
        if stretches and all(
            index in words for index in range(stretches[-1][1] + 1, first)
        ):
            stretches[-1] = (stretches[-1][0], max(last, stretches[-1][1]))
        else:
            stretches.append((first, last))
    return stretches


def _after_padding(pieces: list[str]) -> int:
    """The index of the first piece after the run's last padded piece, 0 where none is padded."""
    return max((index + 1 for index, piece in enumerate(pieces) if piece.endswith("=")), default=0)


def _short_tail(pieces: list[str]) -> tuple[int, int] | None:
    """The short tail after the run's last padded piece, as its first index and the index after
    its last: the longest run of unpadded pieces from there that holds fewer than 32 base64
    characters, so that words written after the tail, which join the run, are not part of it."""
    tail = _after_padding(pieces)
    if not 0 < tail < len(pieces):
        return None
    stop, held = tail, 0
    while stop < len(pieces) and held + len(pieces[stop]) < _SHORT_TAIL:
        held += len(pieces[stop])
        stop += 1
    return (tail, stop) if stop > tail else None


def _with_tail(
    pieces: list[str],
    stretches: list[tuple[int, int]],
    words: set[int],
    readings: list[tuple[int, ...]],
    tail: int,
    stop: int,
) -> tuple[list[tuple[int, int]], set[int]]:
    """`stretches` with the one that ends at the last padded piece, short of 40 base64 characters
    without its words, run on into the pieces of the short tail, `tail` to before `stop`, that count
    once they may (see `_Decoded`), less the pieces under 8 at the end of those that are written
    as words with a vowel (see `_WORDLIKE` and `_VOWEL`), or as codes where all the tail up to
    them is (see `_CODELIKE`); and `words` with those the tail's readings find. Common words after
    an encoding under 40, as in `sent below for review`, can decode plain with the tail and bring
    it to 40, while main keeps both whole. Trimming such words off the end leaves a few short tails
    whole, some 7 of 3,000; stopping at the first such word instead left far more encodings whole
    (reviewer's high 2 on the fix round of round 11c). A code just after the encoding, as in
    `ID42 Monday`, can do the same (reviewer's high 3 on the second fix round); a code further into
    the tail is trimmed only where the pieces before it are codes too, since a tail's own pieces
    are often written as codes, as `IGF0` (" at"). A piece without a vowel, such as `Lmlv`
    (".io"), is a tail's more often than a word he wrote, and trimming it left 41 of 3,000 address
    tails whole (reviewer's medium 2 on the second fix round)."""

    def held(first: int, last: int) -> int:
        return sum(len(pieces[index]) for index in range(first, last + 1) if index not in words)

    short = [
        (first, last)
        for first, last in stretches
        if last == tail - 1 and held(first, last) < _SHORTEST_RUN
    ]
    if not short:
        return stretches, words
    found, tail_words = _found(
        [_Decoded(pieces, offsets, tail_counts=True) for offsets in readings]
    )
    words = words | {word for word in tail_words if word >= tail}
    joined = _joined(found, words)
    end = max(
        (min(last, stop - 1) for start, last in joined if start <= tail - 1 < last),
        default=tail - 1,
    )
    while end >= tail and len(pieces[end]) < _END_PIECE and (
        _WORDLIKE.fullmatch(pieces[end]) and _VOWEL.search(pieces[end])
        or all(_CODELIKE.fullmatch(piece) for piece in pieces[tail : end + 1])
    ):
        end -= 1
    kept = [
        (first, end) if (first, last) == short[0] else (first, last) for first, last in stretches
    ]
    return kept, words


def _parts(pieces: list[str]) -> list[tuple[int, int]]:
    """The parts of a run, each as its first piece's index and the index after its last: a part
    ends at each piece that ends in `=`, since pieces encoded apart each carry their own padding,
    and at the run's last piece."""
    parts: list[tuple[int, int]] = []
    start = 0
    for index, piece in enumerate(pieces):
        if piece.endswith("=") or index == len(pieces) - 1:
            parts.append((start, index + 1))
            start = index + 1
    return parts


def _readings(pieces: list[str]) -> list[tuple[int, ...]]:
    """The starting offsets a run is read from, one for each part (see `_parts`): first each of the
    four for all parts alike, which finds an encoding after a word written against it and a second
    encoding after a word in the same part; then, where the run has more than one part, each part
    from the offset that reads best for it on its own (see `_score`), since a word shifts only the
    part it begins and pieces encoded apart need not line up with each other."""
    parts = _parts(pieces)
    alike = [(offset,) * len(parts) for offset in range(4)]
    if len(parts) == 1:
        return alike
    best = tuple(
        max(range(4), key=lambda offset: (_score("".join(pieces[start:stop]), offset), -offset))
        for start, stop in parts
    )
    return alike if best in alike else [*alike, best]


def _score(part: str, offset: int) -> tuple[int, int]:
    """How well `part` reads from `offset`: first its longest row of plain characters (see
    `_plain`), since words before a short encoding in the same part can decode to more printable
    characters by chance than the encoding does; then its printable decoded characters less its
    unprintable ones."""
    data = _decode(part.replace("=", "")[offset:])
    kinds = "".join(map(_kind_of, _UTF8_CHARACTER.findall(data)))
    longest = max((len(row) for row in _PLAIN.findall(data)), default=0)
    return longest, kinds.count(_PRINTABLE) - kinds.count(_UNPRINTABLE)


class _Decoded:
    """A run's pieces decoded with each part (see `_parts`) afresh from its offset in `offsets`,
    since pieces encoded apart each carry their own padding, and a word shifts only the part it
    begins. A trailing character that cannot end a group is dropped, and bytes that are not UTF-8,
    such as a character cut in two, decode as U+FFFD, which counts as unprintable."""

    def __init__(
        self, pieces: list[str], offsets: tuple[int, ...], *, tail_counts: bool = False
    ) -> None:
        self.padded = [piece.endswith("=") for piece in pieces]
        self.lengths = [len(piece.rstrip("=")) for piece in pieces]
        # The piece each base64 character comes from, and where each part decoded afresh begins,
        # in base64 characters and in decoded bytes.
        self.owners: list[int] = []
        self.part_digits: list[int] = []
        self.part_bytes: list[int] = []
        # The pieces the offset reaches into at the start of a part after `=`, other than its last:
        # a part after `=` is a fresh encoding, so these are words he sees. No stretch takes one in,
        # but the stretches either side of one count together toward the 40 (see `_apart`).
        self.words: set[int] = set()
        # The base64 characters each part's decoding skips: its offset, and then each whole group
        # of four after it that lies within those words, which are not decoded, so that what such
        # a word leaves after the offset does not break the text either side of it.
        self.skips: list[int] = []
        data = bytearray()
        for (start, stop), skip in zip(_parts(pieces), offsets, strict=True):
            part = pieces[start:stop]
            begin = len(self.owners)
            self.part_digits.append(begin)
            self.part_bytes.append(len(data))
            for owner, each in enumerate(part, start):
                self.owners += [owner] * len(each.rstrip("="))
            if start > 0:
                self.words |= set(self.owners[begin : begin + skip]) - {stop - 1}
                while begin + skip + 4 <= len(self.owners) and self.words.issuperset(
                    self.owners[begin + skip : begin + skip + 4]
                ):
                    skip += 4
            self.skips.append(skip)
            data += _decode("".join(each.rstrip("=") for each in part)[skip:])
        # After padding, pieces encoded apart each carry their own, so unpadded pieces after the
        # last padded one, under 32 base64 characters to the run's end, are words he would see,
        # unless they are text on their own or `tail_counts`, read where the padded pieces before
        # them are text short of 40.
        self.after_padding: set[int] = set()
        tail = _after_padding(pieces)
        if (
            0 < tail < len(pieces)
            and sum(map(len, pieces[tail:])) < _SHORT_TAIL
            and not tail_counts
        ):
            self.after_padding = set(range(tail, len(pieces)))
        self.data = bytes(data)
        self.characters: list[bytes] = _UTF8_CHARACTER.findall(self.data)
        self.starts = list(itertools.accumulate(map(len, self.characters), initial=0))
        self.kinds = "".join(map(_kind_of, self.characters))

    def completes(self, piece: int) -> bool:
        """Whether `piece`, not the first its part decodes, holds only base64 characters that
        complete the last group begun before it."""
        digit = bisect.bisect_left(self.owners, piece)
        if digit == len(self.owners) or self.owners[digit] != piece:
            return False
        part = bisect.bisect_right(self.part_digits, digit) - 1
        position = digit - self.part_digits[part] - self.skips[part]
        return position > 0 and 0 < position % 4 and self.lengths[piece] <= 4 - position % 4

    def plain_but_last(self, piece: int) -> bool:
        """Whether the decoded characters `piece` begins are two or more, plain in all but the
        last (see `_plain`)."""
        first, end = self.characters_of(piece)
        return end - first >= 2 and self.plain_characters(first, end - 1)

    def plain_inside(self, piece: int) -> bool:
        """Whether the decoded characters `piece` begins are three or more, plain in all but the
        first and the last (see `plain_characters`)."""
        first, end = self.characters_of(piece)
        return end - first >= 3 and self.plain_characters(first + 1, end - 1)

    def characters_of(self, piece: int) -> tuple[int, int]:
        """The first and end of the decoded characters whose first byte comes from `piece`, found
        by halving, since the piece of each character in turn never goes down."""
        characters = range(len(self.characters))
        return (
            bisect.bisect_left(characters, piece, key=self.owner),
            bisect.bisect_right(characters, piece, key=self.owner),
        )

    def owner(self, character: int) -> int:
        """The piece the first byte of a decoded character comes from."""
        byte = self.starts[character]
        part = bisect.bisect_right(self.part_bytes, byte) - 1
        skip = self.skips[part]
        digit = self.part_digits[part] + skip + (byte - self.part_bytes[part]) * 8 // 6
        return self.owners[digit]

    def text_pieces(self) -> list[tuple[int, int]]:
        """The first and last piece of each stretch that made the decoded bytes text, words he sees
        inside it included (see `words`)."""
        count = len(self.characters)
        if not count:
            return []
        found: list[tuple[int, int]] = []
        if _holds_text(self.kinds):
            found += self._whole()
        spans = sorted(self._rows() + self._words())
        merged: list[tuple[int, int]] = []
        for first, end in spans:
            if merged and first <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
            else:
                merged.append((first, end))
        for first, end in merged:
            pieces = self._pieces_inside(first, end)
            if pieces is not None:
                found.append(pieces)
        return found

    def _rows(self) -> list[tuple[int, int]]:
        """Each row of 24 or more printable characters, as decoded characters from first to end."""
        return [
            (row.start(), row.end())
            for row in _ROW.finditer(self.kinds)
            if self._bytes(row.start(), row.end(), _PRINTABLE) >= _PRINTABLE_ROW
        ]

    def _words(self) -> list[tuple[int, int]]:
        """From the first to the last word of each 64 bytes in a row that hold 24 or more letters
        in words of four letters or more, as decoded characters from first to end."""
        words = [(word.start(), word.end()) for word in _WORD.finditer(self.data)]
        letters = list(itertools.accumulate((end - start for start, end in words), initial=0))
        spans: list[tuple[int, int]] = []
        last = 0
        for first, (start, _) in enumerate(words):
            last = max(last, first)
            while last + 1 < len(words) and words[last + 1][1] - start <= _WORD_WINDOW:
                last += 1
            if letters[last + 1] - letters[first] >= _WORD_LETTERS:
                # Letters are ASCII, each a decoded character of one byte.
                spans.append(
                    (
                        bisect.bisect_left(self.starts, start),
                        bisect.bisect_left(self.starts, words[last][1]),
                    )
                )
        return spans

    def _pieces_inside(self, first: int, end: int) -> tuple[int, int] | None:
        """The first and last piece whose decoded characters are part of characters `first` to
        `end`: at either end, a piece 24 or more of whose characters are, or all of whose
        characters are and are plain (see `_plain`)."""

        def part(group: _Group) -> bool:
            *_, start, stop = group
            low, high = max(start, first), min(stop, end)
            inside = start >= first and stop <= end
            if self._bytes(low, high) >= _PRINTABLE_ROW or (inside and self._plain(group)):
                return True
            if inside and self._plain_but_last(group):
                return True
            # A long piece with one character outside, such as the last of an encoding broken
            # mid-group, whose last character takes bits from what follows.
            return (
                high - low >= 2 * _FEWEST_CHARACTERS
                and (stop - start) - (high - low) <= 1
                and self._plain((group[0], group[1], low, high))
            )

        return self._ends(self._groups(first, end), part, first, end)

    def _whole(self) -> list[tuple[int, int]]:
        """Decoded bytes that are mostly printable as a whole: all their pieces, less those at
        either end that are not plain (see `_plain`), and, of 24 bytes or more, are not mostly
        printable themselves, such as a word beside an encoding or a token in a link after it."""
        groups = self._groups(0, len(self.characters))

        def part(group: _Group) -> bool:
            *_, start, stop = group
            return (
                # A lone piece, such as an encoding of other scripts under 24 bytes, which is not
                # plain; it matters only where the offset skips the words beside the encoding,
                # since otherwise they are pieces of their own.
                len(groups) == 1
                or self._plain(group)
                or self._plain_but_last(group)
                or (
                    self._bytes(start, stop) >= _PRINTABLE_ROW
                    and _holds_text(self.kinds[start:stop])
                )
            )

        ends = self._ends(groups, part, 0, len(self.characters))
        return [] if ends is None else [ends]

    def _bytes(self, first: int, end: int, kind: str | None = None) -> int:
        """The bytes of decoded characters `first` to `end`, or of those of them of `kind`: the
        tests of 24 count bytes, so that a script of two or three bytes a character, such as
        Chinese, needs no more of its characters than ASCII needs bytes."""
        if kind is None:
            return self.starts[max(end, first)] - self.starts[first]
        return sum(
            len(self.characters[index])
            for index in range(first, end)
            if self.kinds[index] == kind
        )

    def _plain(self, group: _Group) -> bool:
        """Whether the pieces of `group` hold four base64 characters or more, decoding to three
        characters or more, all plain (see `plain_characters`). A word beside an encoding decodes
        to a character or two that are printable as often as not, and to plain ones only by
        chance."""
        first, last, start, stop = group
        return (
            sum(self.lengths[first : last + 1]) >= 4
            and self.after_padding.isdisjoint(range(first, last + 1))
            and stop - start >= _FEWEST_CHARACTERS
            and self.plain_characters(start, stop)
        )

    def plain_characters(self, start: int, stop: int) -> bool:
        """Whether decoded characters `start` to `stop` are each plain: printable ASCII, a tab or a
        line break, or a printable character outside ASCII, such as Cyrillic or Chinese, with
        another within two characters of it or common alone (see `_common_alone`); not a control
        character, U+FFFD or an invisible one. Text outside ASCII comes in runs, a word of one
        letter between spaces included, while a word beside an encoding decodes to a lone such
        character by chance, as `statements` to `-jצz{l` (reviewer's high 3 on round 11c)."""
        return all(
            _PLAIN.fullmatch(character)
            or self.wide(index) and (self._near_wide(index) or self._common_alone(index))
            for index, character in enumerate(self.characters[start:stop], start)
        )

    def read_as_words(self, start: int, stop: int) -> bool:
        """Whether decoded characters `start` to `stop` are each a letter or digit of any script, a
        space or common punctuation within words (see `_IN_WORDS`)."""
        return all(
            _IN_WORDS.fullmatch(character.decode("utf-8", errors="replace"))
            for character in self.characters[start:stop]
        )

    def wide(self, index: int) -> bool:
        """Whether decoded character `index` is a printable character outside ASCII."""
        return self.characters[index][0] >= 0x80 and self.kinds[index] == _PRINTABLE

    def _near_wide(self, index: int) -> bool:
        """Whether another printable character outside ASCII lies within two characters of
        decoded character `index`."""
        return any(
            self.wide(other)
            for other in range(max(index - 2, 0), min(index + 3, len(self.characters)))
            if other != index
        )

    def _common_alone(self, index: int) -> bool:
        """Whether decoded character `index` is one that English text holds alone, so that an
        encoding with one in it is not cut short there: typographic punctuation, a currency sign or
        `™` (U+2000 to U+214F), a Chinese character, an emoji or another beyond U+FFFF; or a letter
        or sign of Latin-1 (U+00A0 to U+00FF), such as `é` or `£`, between characters of its own
        piece. A word beside an encoding decodes to the first kinds seldom, and to Latin-1 as the
        first character of its piece, as `wrote` to `º-`, so that one there or last needs another
        near (reviewer's low 3 on the r11c fix round)."""
        code = ord(self.characters[index].decode())
        if 0x2000 <= code <= 0x214F or 0x4E00 <= code <= 0x9FFF or code > 0xFFFF:
            return True
        return (
            0xA0 <= code <= 0xFF
            and 0 < index < len(self.characters) - 1
            and self.owner(index - 1) == self.owner(index) == self.owner(index + 1)
        )

    def _plain_but_last(self, group: _Group) -> bool:
        """Whether the piece of `group` is plain in all but its last character, six or more, as
        where an encoding broken mid-group ends in a character that takes bits from a word after
        it."""
        first, last, start, stop = group
        return stop - start - 1 >= 2 * _FEWEST_CHARACTERS and self._plain(
            (first, last, start, stop - 1)
        )

    def _ends(
        self, groups: list[_Group], part: Callable[[_Group], bool], first: int, end: int
    ) -> tuple[int, int] | None:
        """The first and the last piece of `groups` that counts and begins, going inwards, pieces
        that count holding six bytes of decoded characters or more (six Latin characters, three
        Cyrillic, two Chinese), so that a word beside an encoding plain by chance does not bring in
        the words between it and the encoding; the pieces inward stop at a word he sees (see
        `words`), so that each side of one holds the six on its own. A piece counts where it is
        `part`, or where it ends in `=` and all its characters lie within `first` to `end`, however
        few characters it holds and whatever they are."""

        def counts(group: _Group) -> bool:
            low, high, start, stop = group
            padded = all(self.padded[low : high + 1])
            return part(group) or (padded and start >= first and stop <= end)

        def across_word(one: _Group, other: _Group) -> bool:
            low, high = min(one[1], other[1]), max(one[0], other[0])
            return any(piece in self.words for piece in range(low + 1, high))

        def short(group: _Group) -> bool:
            return sum(self.lengths[group[0] : group[1] + 1]) < 4 and not any(
                self.padded[group[0] : group[1] + 1]
            )

        def chunk(ordered: list[_Group], index: int) -> tuple[_Group, int]:
            # An unpadded piece under four base64 characters can never be plain, so going inwards
            # it is judged together with the short unpadded pieces after it, where they hold eight
            # or more, as in an encoding broken every two or three characters; short words
            # together, such as `we it`, seldom reach eight before a longer word. A padded piece
            # counts on its own (see `counts`).
            group, after = ordered[index], index + 1
            while (
                short(ordered[index])
                and sum(self.lengths[group[0] : group[1] + 1]) < _CHUNK
                and after < len(ordered)
                and short(ordered[after])
                and not across_word(group, ordered[after])
            ):
                other = ordered[after]
                group = (
                    min(group[0], other[0]),
                    max(group[1], other[1]),
                    min(group[2], other[2]),
                    max(group[3], other[3]),
                )
                after += 1
            if sum(self.lengths[group[0] : group[1] + 1]) < _CHUNK:
                return ordered[index], index + 1
            return group, after

        def outermost(ordered: list[_Group], forward: bool) -> int | None:
            for index in range(len(ordered)):
                group, inner = chunk(ordered, index)
                if not counts(group):
                    continue
                held, last = self.starts[group[3]] - self.starts[group[2]], group
                while held < 2 * _FEWEST_CHARACTERS and inner < len(ordered):
                    if across_word(last, ordered[inner]):
                        break
                    last, after = chunk(ordered, inner)
                    if not counts(last):
                        break
                    held, inner = held + self.starts[last[3]] - self.starts[last[2]], after
                if held >= 2 * _FEWEST_CHARACTERS or inner == len(ordered):
                    return group[0] if forward else group[1]
            return None

        low = outermost(groups, forward=True)
        high = outermost(groups[::-1], forward=False)
        return None if low is None or high is None or low > high else (low, high)

    def _groups(self, first: int, end: int) -> list[_Group]:
        """Each piece that characters `first` to `end` come from, in order, with the first and end
        of all its decoded characters, those outside `first` to `end` too."""
        if first >= end:
            return []
        while first > 0 and self.owner(first - 1) == self.owner(first):
            first -= 1
        while end < len(self.characters) and self.owner(end) == self.owner(end - 1):
            end += 1
        owners = [self.owner(character) for character in range(first, end)]
        groups: list[_Group] = []
        start = first
        for piece, group in itertools.groupby(owners):
            stop = start + len(list(group))
            groups.append((piece, piece, start, stop))
            start = stop
        return groups


def _decode(digits: str) -> bytes:
    """The bytes base64 `digits` decode to, a trailing character that cannot end a group dropped."""
    whole = digits[:-1] if len(digits) % 4 == 1 else digits
    whole = whole.translate(str.maketrans("-_", "+/"))
    return base64.b64decode(whole + "=" * (-len(whole) % 4))


def _holds_text(kinds: Iterable[str]) -> bool:
    """Whether decoded characters of these kinds are mostly printable. Invisible characters count
    for neither side, so words written only in them, hidden twice over, are text too."""
    kinds = "".join(kinds)
    printable, unprintable = kinds.count(_PRINTABLE), kinds.count(_UNPRINTABLE)
    if printable + unprintable == 0:
        return _INVISIBLE in kinds
    return printable >= _PRINTABLE_SHARE * (printable + unprintable)


@functools.cache
def _kind_of(character: bytes) -> str:
    return _kind(character.decode("utf-8", errors="replace"))


@functools.cache
def _kind(character: str) -> str:
    if is_invisible(character):
        return _INVISIBLE
    if character == "\ufffd":
        return _UNPRINTABLE
    whitespace = character.isspace() and (
        character in "\t\n\v\f\r" or unicodedata.category(character) != "Cc"
    )
    return _PRINTABLE if character.isprintable() or whitespace else _UNPRINTABLE
