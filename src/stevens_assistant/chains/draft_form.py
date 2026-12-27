"""The form in which a session of `draft_message` gives a draft, `{"to": [...], "cc": [...],
"bcc": [...], "subject": ..., "parts": [{"text": ...} | {"place": ...}]}`, where `cc` and `bcc` may
be left out: the fields of `prepared.Draft`, with the text held in parts, so that code, not a reading
of the text, finds each marked place (suggestions spec R-8). The draft evals read the same form
(`evals/draft_message/draft_form.py`)."""

from __future__ import annotations

import json
import re
from typing import cast

from stevens_assistant.prepared import Draft, Place


_TEXT = {"type": "string"}
_ADDRESSES = {"type": "array", "items": _TEXT}


def _part(kind: str) -> dict[str, object]:
    return {
        "type": "object",
        "properties": {kind: _TEXT},
        "required": [kind],
        "additionalProperties": False,
    }


DRAFT_SCHEMA = json.dumps(
    {
        "type": "object",
        "properties": {
            "to": _ADDRESSES,
            "cc": _ADDRESSES,
            "bcc": _ADDRESSES,
            "subject": _TEXT,
            "parts": {"type": "array", "minItems": 1, "items": {"anyOf": [_part("text"), _part("place")]}},
        },
        "required": ["to", "cc", "subject", "parts"],
        "additionalProperties": False,
    }
)
"""The form as the JSON schema a drafting job is given (`--json-schema`), which Claude Code checks the
answer against. `read_draft_answer` checks it again, and what a schema cannot say, such as a place
that is only spaces."""

_ADDRESS = re.compile(r"[^@\s<>()\[\],;:\\\"]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")


_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def compared(address: str) -> str:
    """The address as compared: outer spaces dropped and ASCII letters lower-cased. Unicode case
    folding is not used, because it turns some other letters into ASCII ones (`ſ` into `s`, the
    Kelvin sign into `k`), so a look-alike would pass for an address code allows (as `alert_him`'s
    `_address`, e328710c)."""
    return address.strip().translate(_ASCII_LOWER)


def one_address(given: str) -> str | None:
    """The address as compared (`compared`), where `given` is exactly one bare, well-formed address,
    with no name and no second address; None otherwise."""
    return compared(given) if _ADDRESS.fullmatch(given) else None


def read_draft_answer(answer: object) -> Draft:
    """The session's answer as a draft, given as JSON text or as the value it decodes to. Raises
    `ValueError` where it is not in the form."""
    if isinstance(answer, str):
        answer = json.loads(answer)
    if not isinstance(answer, dict):
        raise ValueError("the answer is not an object")
    given = cast(dict[str, object], answer)
    subject = given.get("subject")
    if not isinstance(subject, str):
        raise ValueError("the subject is not text")
    text, places = _parts(given.get("parts"))
    seen: set[str] = set()
    to = _addresses(given.get("to"), seen)
    cc = _addresses(given.get("cc", []), seen)
    bcc = _addresses(given.get("bcc", []), seen)
    return Draft(to=to, subject=subject, text=text, cc=cc, bcc=bcc, places=places)


def form_of(draft: Draft) -> dict[str, object]:
    """A kept draft in the form, for the session that revises it: a filled place is text, and an
    unfilled one is a place in the stead of what its span holds."""
    parts: list[dict[str, str]] = []
    reached = 0
    for place in draft.unfilled():
        if draft.text[reached : place.start]:
            parts.append({"text": draft.text[reached : place.start]})
        parts.append({"place": place.label})
        reached = place.end
    if draft.text[reached:]:
        parts.append({"text": draft.text[reached:]})
    return {
        "to": list(draft.to),
        "cc": list(draft.cc),
        "bcc": list(draft.bcc),
        "subject": draft.subject,
        "parts": parts,
    }


def _addresses(given: object, seen: set[str]) -> tuple[str, ...]:
    """Each address once, the first as written with its outer spaces dropped: two that are the same
    once compared (`compared`) are one recipient. `seen` holds, as compared, the addresses of the
    fields read before this one, To before Cc before Bcc; one of those is left out here, so an
    address is kept once across the three, in the first field it is in (reviewer's round-2 review of
    lane-e/e4.3b, low 2). This field's addresses are added to it."""
    if isinstance(given, list):
        listed = cast(list[object], given)
        if all(isinstance(each, str) for each in listed):
            kept: dict[str, str] = {}
            for each in cast(list[str], listed):
                if compared(each) not in seen:
                    kept.setdefault(compared(each), each.strip())
            seen.update(kept)
            return tuple(kept.values())
    raise ValueError("its recipients are not a list of addresses")


def _parts(listed: object) -> tuple[str, tuple[Place, ...]]:
    """The parts joined into the text, each place held at its offset with no width."""
    if not isinstance(listed, list) or not listed:
        raise ValueError("it has no parts")
    joined = ""
    places: list[Place] = []
    for each in cast(list[object], listed):
        part = cast(dict[str, object], each) if isinstance(each, dict) else {}
        text, place = part.get("text"), part.get("place")
        if len(part) == 1 and isinstance(text, str):
            joined += text
        elif len(part) == 1 and isinstance(place, str) and place.strip():
            places.append(Place(len(joined), len(joined), place.strip()))
        else:
            raise ValueError("its parts are not text and marked places")
    return joined, tuple(places)
