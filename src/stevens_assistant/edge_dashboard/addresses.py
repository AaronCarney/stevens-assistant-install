"""The web addresses an HTML body holds, read as the browser reads them (Stevens project,
`docs/areas/dashboard/design/work-pages.md`, "Showing a body").

The standard library has no parser of the URL standard, so this reads only the `http:` and `https:`
addresses it can read exactly as the browser does, and gives None for every other: a host that is
not ASCII, or is percent-encoded, is one of those, so that an address shown is never another than
the one opened.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import quote

_DEFAULT_PORTS = {"http": 80, "https": 443}
_SCHEME = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*):(.*)", re.DOTALL)
_ENDS = "".join(map(chr, range(0x21)))
_DROPPED = str.maketrans("", "", "\t\n\r")
_HOST = re.compile(r"[a-z0-9._-]+")
_PLAIN_HOST = re.compile(r"[a-z0-9.-]+")
"""A host a policy source can name. The policy's grammar has no bracketed IPv6 address."""
_LOCAL_NAMES = frozenset(
    ("corp", "home", "internal", "intranet", "lan", "local", "localdomain", "localhost", "private")
)
"""Last labels that only a local network answers, those of RFC 6762, Appendix G, among them."""
_NUMBER = re.compile(r"0[xX][0-9a-fA-F]*|[0-9]+")

# The bytes the URL standard percent-encodes in each part, beside the controls, the space and all
# past "~".
_IN_PATH = frozenset('"#<>?^`{}')
_IN_USER = _IN_PATH | frozenset("/:;=@[\\]|")
_IN_QUERY = frozenset("\"#<>'")
_IN_FRAGMENT = frozenset('"<>`')


def _outside(marks: frozenset[str]) -> re.Pattern[str]:
    """A run of characters to percent-encode: the marks, and all that is not printing ASCII."""
    kept = "".join(chr(code) for code in range(0x21, 0x7F) if chr(code) not in marks)
    return re.compile(f"[^{re.escape(kept)}]+")


# Built once: an address may be nearly as long as a body, so it is not encoded byte by byte.
_ENCODE = {marks: _outside(marks) for marks in (_IN_PATH, _IN_USER, _IN_QUERY, _IN_FRAGMENT)}


@dataclass(frozen=True)
class Address:
    scheme: str
    userinfo: str
    """With its "@", or empty."""
    host: str
    port: int | None
    """None for the scheme's own."""
    path: str
    rest: str
    """The query and the fragment, each with its mark."""

    @property
    def href(self) -> str:
        return f"{self.scheme}://{self.userinfo}{self._server}{self.path}{self.rest}"

    @property
    def _server(self) -> str:
        return self.host if self.port is None else f"{self.host}:{self.port}"

    @property
    def source(self) -> str | None:
        """The address as a source in a policy, which names a server and a path, or None where its
        host is not one a source may name, or is this machine or one on his network."""
        if _PLAIN_HOST.fullmatch(self.host) is None or _is_near(self.host):
            return None
        # ";" and "," would end a directive or a policy, so nothing but a path's plain characters
        # stays; a "%" that starts no escape is escaped itself.
        path = re.sub(r"%(?![0-9a-fA-F]{2})", "%25", self.path)
        return f"{self.scheme}://{self._server}{quote(path, safe='/:@!$&()+=-._~%')}"


def absolute(text: str) -> Address | None:
    """The address as the browser reads it with no base, where that is `http:` or `https:`."""
    return _parsed(text, base=None)


def remote(text: str) -> Address | None:
    """The address as the browser would fetch it from the document, which the edge serves over
    `http:`, where that is from another machine than the edge's."""
    return _parsed(text, base="http")


def _parsed(text: str, *, base: str | None) -> Address | None:
    text = text.strip(_ENDS).translate(_DROPPED)
    text = text.encode("utf-8", "replace").decode()
    found = _SCHEME.fullmatch(text)
    if found is not None:
        scheme, after = found[1].lower(), found[2]
        if scheme not in _DEFAULT_PORTS:
            return None
        # With the base's own scheme and no "//", it is a path on the base's server.
        if scheme == base and re.match(r"[/\\]{2}", after) is None:
            return None
    else:
        if base is None or re.match(r"[/\\]{2}", text) is None:
            return None
        scheme, after = base, text
    after = after.lstrip("/\\")
    end = re.search(r"[/\\?#]", after)
    authority, tail = (after, "") if end is None else (after[: end.start()], after[end.start() :])
    userinfo, at, server = authority.rpartition("@")
    split = re.fullmatch(r"(\[[^\]]*\]|[^:\[\]]*)(?::([0-9]*))?", server)
    if split is None:
        return None
    host = _host(split[1])
    port = int(split[2].lstrip("0")[:6] or "0") if split[2] else None
    if host is None or (port is not None and port > 65535):
        return None
    parts = re.fullmatch(r"([^?#]*)(\?[^#]*)?(#.*)?", tail, re.DOTALL)
    assert parts is not None  # Every part is optional or may be empty.
    path, query, fragment = parts[1], parts[2], parts[3]
    rest = "" if query is None else "?" + _encoded(query[1:], _IN_QUERY)
    if fragment is not None:
        rest += "#" + _encoded(fragment[1:], _IN_FRAGMENT)
    if at:
        name, colon, password = userinfo.partition(":")
        given = _encoded(name, _IN_USER)
        if colon and password:
            given += ":" + _encoded(password, _IN_USER)
        userinfo = f"{given}@" if given else ""
    if port == _DEFAULT_PORTS[scheme]:
        port = None
    return Address(scheme, userinfo, host, port, _path(path), rest)


def _encoded(text: str, marks: frozenset[str]) -> str:
    return _ENCODE[marks].sub(lambda run: "%" + run[0].encode().hex("%").upper(), text)


def _path(path: str) -> str:
    """The path with its "." and ".." segments taken out."""
    segments = path.replace("\\", "/").split("/")[1:]
    kept: list[str] = []
    for position, segment in enumerate(segments):
        dots = segment.lower().replace("%2e", ".")
        if dots == "..":
            if kept:
                kept.pop()
        elif dots != ".":
            kept.append(_encoded(segment, _IN_PATH))
            continue
        if position == len(segments) - 1:
            kept.append("")
    return "/" + "/".join(kept)


def _host(given: str) -> str | None:
    if given.startswith("["):
        if "%" in given:
            return None
        try:
            address = ipaddress.IPv6Address(given[1:-1])
        except ValueError:
            return None
        if address.ipv4_mapped is not None:
            # The URL standard writes these in hex, where Python writes dots.
            number = int(address.ipv4_mapped)
            return f"[::ffff:{number >> 16:x}:{number & 0xFFFF:x}]"
        return f"[{address.compressed}]"
    if not given.isascii():
        return None
    host = given.lower()
    if _HOST.fullmatch(host) is None:
        return None
    labels = host.split(".")
    if len(labels) > 1 and labels[-1] == "":
        del labels[-1]
    if _NUMBER.fullmatch(labels[-1]) is None:
        return host
    return _ipv4(labels)


def _ipv4(labels: list[str]) -> str | None:
    """A host that ends in a number is an IPv4 address in any of its forms, or nothing."""
    if len(labels) > 4:
        return None
    numbers: list[int] = []
    for label in labels:
        if label.startswith("0x"):
            base, digits = 16, label[2:]
        elif len(label) > 1 and label.startswith("0"):
            base, digits = 8, label[1:]
        else:
            base, digits = 10, label
        if len(digits) > 40 or (not digits and base == 10):
            return None
        try:
            numbers.append(int(digits or "0", base))
        except ValueError:
            return None
    *first, last = numbers
    if any(number > 255 for number in first) or last >= 256 ** (4 - len(first)):
        return None
    for position, number in enumerate(first):
        last += number << (8 * (3 - position))
    return str(ipaddress.IPv4Address(last))


def _is_near(host: str) -> bool:
    """Whether the host is this machine or one on his network: loopback, private, link-local or
    `localhost`, by address or by a name only a local network answers."""
    try:
        address = ipaddress.IPv4Address(host)
    except ValueError:
        labels = host.rstrip(".").split(".")
        return len(labels) < 2 or labels[-1] in _LOCAL_NAMES or labels[-2:] == ["home", "arpa"]
    return not address.is_global or address.is_multicast
