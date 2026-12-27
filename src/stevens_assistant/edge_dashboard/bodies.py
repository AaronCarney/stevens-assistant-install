"""Each HTML body at a route of its own (Stevens project,
`docs/areas/dashboard/design/work-pages.md`, "Showing a body"; dashboard R-223 and R-224).

An open request answers `{"title", "frame", "links", "remote"}` or `{"refused": reason}`, and the
page sets `frame` as its sandboxed frame's `src`. `GET /body/{name}` gives the document under its own
policy, which loads nothing; with `?remote=1` it also loads exactly the addresses in `remote` as
images, styles and fonts, and still runs no script. Only the latest `KEPT` bodies are held.

The body is not parsed into a tree and written again: the browser would read that as another
document. It is changed only by inserting "x-" or a prefix before a name, so that a tag or an
attribute loses its meaning, and each such name is found wherever it is written, in a comment or
another tag's attribute too, so that no reading of the body by the browser is missed. A `script`
keeps its name, so that its code stays hidden, and is given first a type no browser runs.
"""

from __future__ import annotations

import html
import itertools
import re
import secrets
import string
import threading
import unicodedata
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass
from html.entities import html5

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route

from stevens_assistant.edge_dashboard import addresses
from stevens_assistant.edge_dashboard.items import Opened

KEPT = 8
"""A few, so that a second tab or an earlier body still loads on his tap, with no time limit, which
would fail a tap on a body he has had open a while."""

_SOURCES_LENGTH = 60_000
"""The most the sources of one header hold together. The header repeats them three times, and a
browser refuses an answer whose headers pass about 256 KB."""

_LONGEST = 1_000_000
"""The most characters a body holds. A longer one is refused before any of it is read."""

_BUDGET = 6_000_000
"""The most one body's reading spends, in steps of about a tenth of a microsecond. A character of a
tag costs one, and a tag or an attribute `_PART_COST` more. A "&", which may start a reference to
decode, costs `_REFERENCE_COST`. An address to parse costs `_ADDRESS_COST` and `_CHARACTER_COST`
for each of its characters. Each reading of the whole body as CSS costs one for every
`_SCANNED` characters, and `_MARK_COST` for each escape or comment it may hold. A body of normal
mail at the longest spends less; one built to be slow to read is refused in well under a second."""
_PART_COST = 35
_REFERENCE_COST = 10
_ADDRESS_COST = 50
_CHARACTER_COST = 3
_SCANNED = 8
_MARK_COST = 4

_TOO_LARGE = "This item is too large to show here."
_TANGLED = "This item is too tangled to show safely."
_GONE = "This item is no longer held. Open it again."

_SPACE = "\t\n\f\r "
_END = r"(?![^\t\n\f\r />])"
"""A name ends at one of HTML's spaces, "/", ">" or the body's end."""

_TAG_START = re.compile(r"<([a-zA-Z][^\t\n\f\r />]*)")
_EVERY_TAG_START = re.compile(r"<(?=[a-zA-Z])")
# What parts one attribute from the last. It is read by itself, so that a long run is paid for
# where no attribute follows it.
_GAP = re.compile(r"[\t\n\f\r /]*+")
_UNQUOTED = re.compile(r"[^\t\n\f\r >]*+")
_SPACES = re.compile(r"[\t\n\f\r ]*+")
# A quote left open holds the rest of the body, as in the browser.
_ATTRIBUTE = re.compile(
    r"([^\t\n\f\r />][^\t\n\f\r />=]*)"
    r"""(?:[\t\n\f\r ]*=[\t\n\f\r ]*"""
    r"""(?:"([^"]*)(?:"|\Z)|'([^']*)(?:'|\Z)|([^\t\n\f\r >]*)))?"""
)
# What may stand before a doctype: a byte order mark, spaces and comments, the bogus ones too.
_BEFORE_DOCTYPE = re.compile(
    r"\ufeff?(?:[\t\n\f\r ]|<!--(?:-?>|[\s\S]*?--!?>)|<\?[^>]*>|</(?![a-zA-Z])[^>]*>"
    r"|<!(?!--|doctype)[^>]*>)*+<!doctype[^>]*>",
    re.IGNORECASE | re.ASCII,
)
_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)
_REFERENCE = re.compile(r"&(#[xX][0-9a-fA-F]+;?|#[0-9]+;?|[a-zA-Z][a-zA-Z0-9]*;?)")

# Tags that act with no tap or send the frame elsewhere: a `meta` refresh, a form, a frame whose
# own document holds either, and an animation that writes an address back onto a link, none of
# which the policy stops.
_ACTING = frozenset(
    ("meta", "iframe", "frame", "object", "embed", "form", "set", "animate")
    + ("animatemotion", "animatetransform")
)
_DEAD = "/type=x"
"""Written after a `script`'s name. The first of a repeated attribute counts, and a script of a type
the browser does not know never runs, though the policy stops every script too; renamed, its code
would show as text. It holds no space, since a `<script` read inside another tag's unquoted value
would otherwise end that value and give the tag the attributes after it."""
_NAVIGATING = frozenset(("action", "formaction"))
_HREFS = frozenset(("href", "xlink:href"))
_LOADS_BY_HREF = frozenset(("feimage", "image", "link", "use"))
"""The tags whose `href` is loaded, not followed."""
_LINKS = frozenset(("a", "area"))
_BACKGROUND = frozenset(("body", "table", "thead", "tbody", "tfoot", "tr", "td", "th"))
"""The tags whose `background` the browser loads."""
_IMAGE_HREF = frozenset(("feimage", "image"))
"""The tags whose `href` is an image. A `use` of another origin's document is not fetched."""
_IMAGE_SRC = frozenset(("image", "img"))
"""The tags whose `src` is an image, beside an `input` of type `image`. A media source is not one."""
_UNSEEN = frozenset(("Cc", "Cf", "Zl", "Zp"))

# A `url(` or `@import` and its address, as CSS tokenises them. An unquoted address holds no space,
# quote or parenthesis, and ends at its ")", at the body's end, or where an attribute or an element
# that holds the CSS ends; after `@import` an address is quoted.
_CSS_LOADS = re.compile(
    r"""(?:url\([ \t\n\f\r]*+|@import[ \t\n\f\r]*+(?=["']))"""
    r"""(?:"([^"\n\f\r]*)"|'([^'\n\f\r]*)'|([^ \t\n\f\r"'()]++)"""
    r"""(?=[ \t\n\f\r]*+(?:\)|\Z|</|["'](?=[ \t\n\f\r/>]|\Z))))""",
    re.IGNORECASE | re.ASCII,
)
_CSS_SET = re.compile(r"image-set\(((?:[^()]|\([^()]*\)){0,2000})\)", re.IGNORECASE | re.ASCII)
_CSS_STRING = re.compile(r""""([^"]*)"|'([^']*)'""")
_CSS_ESCAPE = re.compile(
    r"\\(?:([0-9a-fA-F]{1,6})(?:\r\n|[\t\n\f\r ])?|(\r\n|[\n\f\r])|([\s\S]))"
)
# An escaped character that the patterns above would take for a mark is held as a lone surrogate,
# which the body cannot hold, until the address is found.
_HIDDEN = {mark: chr(0xDC00 + ord(mark)) for mark in "\t\n\f\r \"'()@"}
_SHOWN = str.maketrans({hidden: mark for mark, hidden in _HIDDEN.items()})

# R-224's address, in view beside each link. The rules are in a layer with no name, which the body's
# own rules cannot join, and an important rule of the first layer beats every later one, so the
# body's styles cannot hide it. `all` comes first in its block, since it resets `content` too. An
# address reads left to right whatever characters it holds.
_STYLE = """<style>@layer {{
a[{name}] {{ color: LinkText; text-decoration: underline; }}
a[{name}]::after {{ all: initial !important; content: " (" attr({name}) ")" !important; \
font: 13px sans-serif !important; color: #000 !important; background: #fff !important; \
direction: ltr !important; unicode-bidi: bidi-override !important; word-break: break-all !important; }}
}}</style>"""


class _Tangled(Exception):
    """A body whose tags take too long to read, or cannot be made inert without changing how the
    browser reads them."""


@dataclass(frozen=True)
class _Attribute:
    name: str
    """Lowercase, as the browser reads it."""
    value: str
    raw: str
    """The value as written, its character references unread."""
    at: int
    """Where its name starts in the body."""
    end: int
    """Where it ends, its value included."""


@dataclass(frozen=True)
class _Tag:
    name: str
    start: int
    """Where its "<" is."""
    end: int
    """Where its name ends."""
    attributes: list[_Attribute]
    """In order, repeats included."""

    def first(self) -> dict[str, str]:
        """The attributes' values, the first of a repeated name, as in the browser."""
        values: dict[str, str] = {}
        for each in self.attributes:
            values.setdefault(each.name, each.value)
        return values

    @property
    def renamed(self) -> bool:
        """Whether the document holds it under another name, so that it does and loads nothing."""
        return self.name in _ACTING or (self.name == "link" and not _is_stylesheet(self))


class _Reader:
    """Reads a body's tags, at every "<name", in a comment or an attribute too. A tag may start
    inside another's text, so one stretch can be read many times over; the reading is bounded, so
    that no body holds the edge up."""

    def __init__(self, body: str) -> None:
        self.body = body
        self._left = _BUDGET
        self.tags: list[_Tag] = []
        for start in _EVERY_TAG_START.finditer(body):
            match = _TAG_START.match(body, start.start())
            assert match is not None  # The same "<" and letter.
            self.spend(len(match[1]) + _PART_COST)
            attributes = self._attributes(match.end())
            self.tags.append(_Tag(_lower(match[1]), start.start(), match.end(), attributes))

    def _attributes(self, at: int) -> list[_Attribute]:
        """Those of the tag whose name ends at `at`."""
        found: list[_Attribute] = []
        while True:
            gap = _GAP.match(self.body, at)
            assert gap is not None  # It may be empty.
            self.spend(gap.end() - at)
            match = _ATTRIBUTE.match(self.body, gap.end())
            if match is None:
                return found
            at = match.end()
            self.spend(at - gap.end() + _PART_COST)
            raw = next((each for each in match.group(2, 3, 4) if each is not None), "")
            found.append(_Attribute(_lower(match[1]), self.decoded(raw), raw, match.start(1), at))

    def spend(self, cost: int) -> None:
        self._left -= cost
        if self._left < 0:
            raise _Tangled

    def decoded(self, text: str) -> str:
        """The text with its character references read, as in an attribute."""
        self.spend(_REFERENCE_COST * text.count("&"))
        return _REFERENCE.sub(_reference, text)

    def spend_on_address(self, address: str) -> None:
        self.spend(_ADDRESS_COST + _CHARACTER_COST * len(address))

    def outer_tags(self) -> Iterator[_Tag]:
        """The tags that do not start inside another's name."""
        done = 0
        for tag in self.tags:
            if tag.start >= done:
                done = tag.end
                yield tag


def _lower(text: str) -> str:
    """Lowercase as the browser compares names: ASCII letters only."""
    return text.translate(_ASCII_LOWER)


def _reference(match: re.Match[str]) -> str:
    text = match[1]
    if text.startswith("#"):
        mark = text[:2] if text[1] in "xX" else "#"
        # Without its leading zeros: Python reads no number of thousands of digits.
        digits = text[len(mark) :].rstrip(";").lstrip("0")
        if len(digits) > 7:
            return "\ufffd"
        return html.unescape(f"&{mark}{digits or '0'};")
    if text.endswith(";"):
        return html5.get(text, match[0])
    # In an attribute, a name with no ";" counts only where no "=" or letter follows: "&copy=2" in
    # an address is not a copyright sign.
    following = match.string[match.end() : match.end() + 1]
    return match[0] if following == "=" else html5.get(text, match[0])


def _is_stylesheet(tag: _Tag) -> bool:
    """Whether a `link` is a stylesheet and nothing more, so that it opens no connection ahead."""
    for each in tag.attributes:
        if each.name == "rel":
            # One written with a character reference is not taken for a stylesheet.
            if "&" in each.raw:
                return False
            tokens = set(re.split(r"[\t\n\f\r ]+", _lower(each.value))) - {""}
            return "stylesheet" in tokens and tokens <= {"stylesheet", "alternate"}
    return False


def _followed(tag: str, attribute: _Attribute) -> bool:
    """Whether an `href` may be followed. On what is not a link, one that only points inside the
    body is left, since a drawing refers to its own parts so."""
    if tag in _LOADS_BY_HREF:
        return False
    return tag in _LINKS or not attribute.raw.lstrip(_SPACE).startswith("#")


def _type_is_apart(body: str, script: _Tag) -> bool:
    """Whether `_DEAD` after a script's name leaves what follows read as before, where the name
    stands inside another tag, among its attributes' names. There the type's value runs on to the
    next space or ">", which must not fall inside an attribute, nor stand before an "="."""
    run = _UNQUOTED.match(body, script.end)
    assert run is not None  # It may be empty.
    end = run.end()
    if any(each.at < end < each.end for each in script.attributes):
        return False
    after = _SPACES.match(body, end)
    assert after is not None  # It may be empty.
    return body[after.end() : after.end() + 1] != "="


def _inert(reader: _Reader, prefix: str) -> str:
    """The body with no tag that acts unasked, no handler and no attribute that a tap follows.
    Each link's address stays, under a name with `prefix`, which the body cannot guess."""
    body = reader.body
    inserted: dict[int, str] = {}
    for tag in reader.tags:
        if tag.renamed:
            inserted[tag.start + 1] = "x-"
        elif tag.name == "script":
            if not _type_is_apart(body, tag):
                raise _Tangled
            # A name ends at a space, "/", ">" or the body's end, where no attribute starts.
            inserted[tag.end] = _DEAD
        for each in tag.attributes:
            if (
                each.name in _NAVIGATING
                or each.name.startswith("on")
                or (each.name in _HREFS and _followed(tag.name, each))
            ):
                inserted[each.at] = prefix
    pieces: list[str] = []
    done = 0
    for at, text in sorted(inserted.items()):
        pieces += (body[done:at], text)
        done = at
    pieces.append(body[done:])
    return "".join(pieces)


def _srcset(value: str) -> Iterator[str]:
    """The addresses of a `srcset`: each a run without spaces, and what follows it up to the next
    comma describes it."""
    candidate = re.compile(r"[\s,]*(\S+)")
    at = 0
    while (match := candidate.match(value, at)) is not None:
        yield match[1].rstrip(",")
        at = match.end()
        if not match[1].endswith(","):
            comma = value.find(",", at)
            at = len(value) if comma == -1 else comma


def _tag_addresses(tag: _Tag) -> Iterator[str]:
    """The addresses a tag would load as an image or a style."""
    if tag.renamed:
        return
    name, attributes = tag.name, tag.first()
    if name == "link" and "disabled" in attributes:
        return
    # Read once, however many attributes follow.
    image_input = name == "input" and _lower(attributes.get("type", "")) == "image"
    for attribute, value in attributes.items():
        if attribute == "srcset" and (name in _IMAGE_SRC or name == "source"):
            yield from _srcset(value)
        elif (
            (attribute == "background" and name in _BACKGROUND)
            or (attribute == "poster" and name == "video")
            or (attribute == "src" and (name in _IMAGE_SRC or image_input))
            or (attribute in _HREFS and name in _IMAGE_HREF)
            # A `link` that is not renamed is a stylesheet, which loads its `href` alone.
            or (attribute == "href" and name == "link")
        ):
            yield value


def _uncommented(css: str) -> str:
    pieces: list[str] = []
    done = 0
    while (start := css.find("/*", done)) != -1:
        end = css.find("*/", start + 2)
        if end == -1:
            break
        pieces += (css[done:start], " ")
        done = end + 2
    pieces.append(css[done:])
    return "".join(pieces)


def _unescaped(match: re.Match[str]) -> str:
    if match[1] is not None:
        code = int(match[1], 16)
        if code > 0x10FFFF or 0xD800 <= code <= 0xDFFF or not code:
            return "\ufffd"
        character = chr(code)
    elif match[2] is not None:
        return ""
    else:
        character = match[3]
    return _HIDDEN.get(character, character)


def _css_addresses(reader: _Reader) -> Iterator[str]:
    """CSS is read in the whole body, in each way it may be read: as written, for a style element,
    or with references read, for a style attribute; and with comments, since "/" and "*" in
    ordinary text start none, or without."""
    body = reader.body
    for text in dict.fromkeys((body, reader.decoded(body))):
        reader.spend(_MARK_COST * text.count("/*"))
        for reading in dict.fromkeys((text, _uncommented(text))):
            reader.spend(len(reading) // _SCANNED + _MARK_COST * reading.count("\\"))
            css = _CSS_ESCAPE.sub(_unescaped, reading)
            for match in _CSS_LOADS.finditer(css):
                yield (match[1] or match[2] or match[3] or "").translate(_SHOWN)
            # `image-set` also takes a plain string as an image's address.
            for inside in _CSS_SET.finditer(css):
                for match in _CSS_STRING.finditer(inside[1]):
                    yield (match[1] or match[2] or "").translate(_SHOWN)


def _remote(reader: _Reader) -> tuple[list[str], list[str]]:
    """The addresses the body would load as an image, a style or a font, each once, and the policy
    sources that allow them."""
    written: dict[str, None] = {}
    tagged = (text for tag in reader.outer_tags() for text in _tag_addresses(tag))
    for text in itertools.chain(tagged, _css_addresses(reader)):
        if text not in written:
            reader.spend_on_address(text)
            written[text] = None
    listed: dict[str, None] = {}
    sources: dict[str, None] = {}
    length = 0
    for text in written:
        address = addresses.remote(text)
        if address is None or (source := address.source) is None:
            continue
        if source not in sources:
            if length + len(source) > _SOURCES_LENGTH:
                continue
            sources[source] = None
            length += len(source) + 1
        listed[address.href] = None
    return list(listed), list(sources)


def _visible(address: str) -> str:
    """An address that does not open, with each character that would show as nothing, reorder what
    follows it or break the line written as "\\u" and four hex digits, one past U+FFFF as its
    two UTF-16 units."""
    text = address.strip(_SPACE)
    # Each character is looked up once, however often the address holds it.
    numbers = {
        ord(each): _numbered(each) for each in set(text) if unicodedata.category(each) in _UNSEEN
    }
    return text.translate(numbers)


def _numbered(character: str) -> str:
    units = character.encode("utf-16-be")
    return "".join(f"\\u{units[at : at + 2].hex().upper()}" for at in range(0, len(units), 2))


def _links(reader: _Reader) -> list[dict[str, str | None]]:
    """Each link of the body once, in order."""
    links: dict[str, str | None] = {}
    seen: set[str] = set()
    for tag in reader.outer_tags():
        if tag.name not in _LINKS:
            continue
        for attribute, value in tag.first().items():
            if attribute not in _HREFS or not value.strip(_SPACE) or value in seen:
                continue
            seen.add(value)
            reader.spend_on_address(value)
            address = addresses.absolute(value)
            opened = None if address is None else address.href
            links.setdefault(_visible(value) if opened is None else opened, opened)
    return [{"shown": shown, "open": opened} for shown, opened in links.items()]


def _policy(sources: list[str]) -> str:
    """The document's policy, allowing `sources` for images, styles and fonts. It names no source
    for scripts, so `default-src` and `sandbox` each stop every one."""
    allowed = "".join(f" {source}" for source in sources)
    policy = (
        f"default-src 'none'; style-src 'unsafe-inline'{allowed}; base-uri 'none'; "
        "form-action 'none'; sandbox; frame-ancestors 'self'"
    )
    return f"{policy}; img-src{allowed}; font-src{allowed}" if sources else policy


@dataclass(frozen=True)
class _Body:
    document: bytes
    sources: list[str]


class Bodies:
    """Made once, for every view that opens an HTML body."""

    def __init__(self) -> None:
        self._held: OrderedDict[str, _Body] = OrderedDict()
        self._lock = threading.Lock()

    def route(self) -> BaseRoute:
        return Route("/body/{name}", self._serve)

    def answer(self, opened: Opened, *, unverified: bool | None = None) -> Response:
        """The open request's answer, carrying `unverified` where given. Called from any thread."""
        if len(opened.body) > _LONGEST:
            return JSONResponse({"refused": _TOO_LARGE})
        # A lone surrogate could be sent in neither the answer nor the document.
        text = opened.body.encode("utf-8", "replace").decode()
        # A new one each time, so that the body cannot hold the name its links are shown from.
        prefix = f"x{secrets.token_hex(8)}-"
        try:
            reader = _Reader(text)
            links = _links(reader)
            remote, sources = _remote(reader)
            shown = _inert(reader, prefix)
        except _Tangled:
            return JSONResponse({"refused": _TANGLED})
        # The meta stops the browser looking up the names in links before he opens one (R-224).
        head = '<meta http-equiv="x-dns-prefetch-control" content="off">'
        head += _STYLE.format(name=f"{prefix}href")
        # Anything before a doctype would leave the document in quirks mode.
        doctype = _BEFORE_DOCTYPE.match(shown)
        at = 0 if doctype is None else doctype.end()
        document = shown[:at] + head + shown[at:]
        name = secrets.token_urlsafe(32)
        with self._lock:
            self._held[name] = _Body(document.encode(), sources)
            while len(self._held) > KEPT:
                self._held.popitem(last=False)
        value: dict[str, object] = {
            "title": opened.title,
            "frame": f"/body/{name}",
            "links": links,
            "remote": remote,
        }
        if unverified is not None:
            value["unverified"] = unverified
        return JSONResponse(value)

    async def _serve(self, request: Request) -> Response:
        with self._lock:
            body = self._held.get(request.path_params["name"])
        if body is None:
            return _document(_GONE.encode(), [], status=404)
        # His tap, and nothing else of the query.
        loads = request.query_params.multi_items() == [("remote", "1")]
        return _document(body.document, body.sources if loads else [])


def _document(content: bytes, sources: list[str], *, status: int = 200) -> Response:
    return Response(
        content,
        status_code=status,
        media_type="text/html",
        headers={"content-security-policy": _policy(sources)},
    )
