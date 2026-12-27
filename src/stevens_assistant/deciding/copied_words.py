"""The text half of the copied-words check (Stevens project,
`docs/areas/settings/areas/deciding/design/copied-words.md`; deciding R-183): a fingerprint by
winnowing (Schleimer and others, 2003) of a text, and whether two fingerprints share text.
"""

from __future__ import annotations

import re
import unicodedata
from hashlib import blake2b

K = 25
"""No shared run shorter than this many normalised characters is found."""

W = 16
"""The hashes in a window, of which the least is kept: any shared run of W + K - 1 = 40 normalised
characters holds a whole window in both texts, so it is always found."""

_REPEATED = re.compile(r"(.{1,4}?)\1{2,}", re.DOTALL)
"""A pattern of up to four characters said three or more times in a row, such as a separator line,
a laugh, a row of one emoji or "1234" over and over. It carries no words: a run of K characters
that keeps fewer than `_LEAST_LEFT` once each such pattern is kept once is never kept, because
otherwise two unrelated texts that hold one would be found to share text (review of E6.4's
fingerprint, 2026-12-22)."""

_LEAST_LEFT = 13

_NOT_KEPT = 1 << 64
"""Above every hash, so that a run with no words is the least of a window only where the whole
window is such runs, and is then left out. Whether a run is kept depends on the run alone, so both
texts' windows over a shared run still hold the same values, and the guarantee of W + K - 1
characters holds for any shared run with words in it."""

_DROPPED = frozenset("PZC")
"""Unicode's punctuation, separators, and control and format characters, such as line breaks and
the zero-width space."""

type Fingerprint = frozenset[int]


def fingerprint(text: str) -> Fingerprint:
    """The hashes by which `text` is compared: the least of each window of `W` hashes of its
    runs of `K` characters."""
    text = _normalise(text)
    grams = (text[i : i + K] for i in range(len(text) - K + 1))
    hashes = [_hash(g) if _has_words(g) else _NOT_KEPT for g in grams]
    # A text with fewer than W hashes is one window, so that a short text is still compared.
    windows = max(len(hashes) - W + 1, 1) if hashes else 0
    return frozenset(min(hashes[i : i + W]) for i in range(windows)) - {_NOT_KEPT}


def share_text(message: Fingerprint, item: Fingerprint) -> bool:
    """Whether the two texts fingerprinted share a run of text."""
    return not message.isdisjoint(item)


def _has_words(gram: str) -> bool:
    return len(_REPEATED.sub(r"\1", gram)) >= _LEAST_LEFT


def _hash(gram: str) -> int:
    """The same in every process, as `hash` is not, so a text always has the same fingerprint."""
    return int.from_bytes(blake2b(gram.encode("utf-8", "surrogatepass"), digest_size=8).digest())


def _normalise(text: str) -> str:
    """`text` without the differences of case, spaces and punctuation."""
    folded = unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", text).casefold())
    return "".join(c for c in folded if unicodedata.category(c)[0] not in _DROPPED)
