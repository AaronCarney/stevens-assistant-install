"""The sender check: whether his own mail system's result passed for the domain of an item's From
address (Stevens project, `docs/areas/arrivals/design/arrivals.md`, "The sender check"; arrivals
R-91, R-119, R-120).

Parts of a result are what a sender chose, such as the address the SPF check names, so comments and
quoted strings are set aside before the header is split, and a header that cannot be read this way
passes nothing."""

from __future__ import annotations

import re
import string
from collections.abc import Sequence

from stevens_assistant.arrivals._types import SenderCheck

_AUTHSERV_ID = "mx.microsoft.com"
_METHOD_RESULT = re.compile(r"[A-Za-z][A-Za-z0-9-]*=[A-Za-z]+")
_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


def check_sender(
    headers: Sequence[tuple[str, str]], from_addresses: Sequence[str], own_domains: Sequence[str]
) -> SenderCheck:
    """The sender check of one item from its internet headers, in Graph's order, the addresses of
    its From field and his own domains, which R-120 makes the domain of his own address alone, so
    that mail from another domain of his firm is marked (R-91, R-119, R-120)."""
    domain = _from_domain(from_addresses)
    top = next((v for n, v in headers if _lower(n) == "authentication-results"), "")
    parts, readable = _split(top)
    verified = domain is not None and _taken(parts) and readable and _dmarc_passed(parts, domain)
    inside = domain in {_lower(own) for own in own_domains} and _stamped_internal(headers)
    # Mail from inside his organisation goes unmarked, and stays unverified (R-120).
    return SenderCheck(verified=verified, marked=not verified and not inside)


def from_fields(headers: Sequence[tuple[str, str]], sender: str | None) -> tuple[str, ...]:
    """The From addresses to give `check_sender`: Graph's `from` address, which names only one of an
    item's From fields, or each From header where the headers hold more than one, so that such an
    item is not verified (R-91)."""
    fields = tuple(value for name, value in headers if _lower(name) == "from")
    if len(fields) > 1:
        return fields
    return () if sender is None else (sender,)


def _stamped_internal(headers: Sequence[tuple[str, str]]) -> bool:
    """Whether the item carries exactly one `X-MS-Exchange-Organization-AuthAs` header, valued
    `Internal` (R-120). Exchange writes its own copy on every message, so a copy a sender wrote that
    Exchange left in place makes two."""
    stamps = [v for n, v in headers if _lower(n) == "x-ms-exchange-organization-authas"]
    return len(stamps) == 1 and stamps[0].strip() == "Internal"


def _lower(text: str) -> str:
    """`text` with ASCII letters lowercased and every other character as it is."""
    return text.translate(_ASCII_LOWER)


def _from_domain(from_addresses: Sequence[str]) -> str | None:
    """The domain of the item's one From address, or None where it has no one domain."""
    if len(from_addresses) != 1:
        return None
    _, at, domain = from_addresses[0].rpartition("@")
    return _lower(domain) if at and domain else None


def _taken(parts: list[list[str]]) -> bool:
    """Whether a header split into `parts` is his mail system's: its authserv-id is the one
    Microsoft writes, or it has none and begins straight with a method result."""
    if not parts[0]:
        return False
    first = parts[0][0]
    return bool(_METHOD_RESULT.fullmatch(first)) or _lower(first) == _AUTHSERV_ID


def _dmarc_passed(parts: list[list[str]], domain: str) -> bool:
    """Whether the parts of a result his mail system wrote hold one DMARC result, a pass for
    `domain`."""
    dmarc = [words for words in parts if words and _lower(words[0]).startswith("dmarc=")]
    if len(dmarc) != 1 or _lower(dmarc[0][0]) != "dmarc=pass":
        return False
    passed_for = [w for w in map(_lower, dmarc[0]) if w.startswith("header.from=")]
    return passed_for == [f"header.from={domain}"]


def _split(value: str) -> tuple[list[list[str]], bool]:
    """The words of each `;`-separated part of a header value, comments left out and each quoted
    string emptied, and whether every comment and quoted string is closed: the text after one left
    open is lost, the words before it kept."""
    parts: list[str] = [""]
    depth = 0
    quoted = escaped = False
    for char in value:
        if escaped:
            escaped = False
        elif char == "\\" and (quoted or depth):
            escaped = True
        elif quoted:
            quoted = char != '"'
            if not quoted:
                parts[-1] += '"'
        elif char == "(":
            depth += 1
            parts[-1] += " "
        elif depth:
            depth -= char == ")"
        elif char == '"':
            quoted = True
            parts[-1] += '"'
        elif char == ";":
            parts.append("")
        else:
            parts[-1] += char
    return [part.split() for part in parts], not (depth or quoted)
