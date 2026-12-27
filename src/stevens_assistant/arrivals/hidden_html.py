"""The text of an HTML body that he would see on opening it (arrivals R-114; arrivals design,
"Hidden text"). The character pass is `visible_text`'s and is not applied here."""

from __future__ import annotations

import re
from colorsys import hls_to_rgb
from dataclasses import dataclass

from justhtml import Element, JustHTML, Text

from stevens_assistant.arrivals._parse_process import CallNotCompleted, call_within
from stevens_assistant.arrivals._types import HiddenTextUnchecked

PARSE_BUDGET_SECONDS = 5
"""The parse budget: a body whose tree is not built within it is a check that cannot complete."""

_LEFT_OUT = frozenset(
    "head style script title template iframe noembed noframes datalist rp noscript".split()
)
"""The design's four, the elements whose content no mail reader shows, and `noscript`, whose
content Outlook on the web and the new Outlook hide, since they run script."""

_SHOWN_WITHOUT_SCRIPT = frozenset({"noscript"})
"""What `_LEFT_OUT` holds that a reader running no script, such as classic Outlook, shows to whoever
receives the message, so its text counts as hidden (reviewer's review of f349f7f5, high 1)."""

_NEVER_SHOWN = _LEFT_OUT - _SHOWN_WITHOUT_SCRIPT
"""The elements whose content no reader shows, with script or without."""

_BLOCKS = frozenset(
    "address article aside blockquote body caption center dd details dir div dl dt fieldset"
    " figcaption figure footer form h1 h2 h3 h4 h5 h6 header hr li main menu nav ol p pre section"
    " summary table tbody td tfoot th thead tr ul".split()
)

_STYLE_NAMESPACES = frozenset({"html", "svg"})
"""A `style` element of either applies to the whole document."""

_SPACES = re.compile(r"[ \t\r\n\f]+")


# Pixels in one of each absolute unit of CSS. A length in another unit, such as `em` or `%`, cannot
# be read without knowing what it is a share of, unless it is zero.
_PIXELS = {"px": 1.0, "pt": 4 / 3, "pc": 16.0, "in": 96.0, "cm": 96 / 2.54, "mm": 96 / 25.4}
_LENGTH = re.compile(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)([a-z]*|%)")

_CSS_COMMENT = re.compile(r"/\*.*?(?:\*/|$)|<!--|-->", re.DOTALL)
_STRING = r""""(?:\\.|[^"\\])*"?|'(?:\\.|[^'\\])*'?"""
_CSS_PIECE = re.compile(_STRING + r"""|[{};]|[^{};"']+""", re.DOTALL)
_PART = re.compile(_STRING + r"""|[();]|\s+|[^();"'\s]+""", re.DOTALL)
_SIMPLE_SELECTOR = re.compile(r"([.#]?)(-?[A-Za-z_][\w-]*)")
_UNCONDITIONAL_MEDIA = frozenset({"", "all", "screen", "only screen"})


# The named colours of CSS, and the two system colours Outlook writes.
_NAMED: dict[str, str] = {
    name: digits
    for name, _, digits in (
        pair.partition(":")
        for pair in (
            "aliceblue:f0f8ff antiquewhite:faebd7 aqua:00ffff aquamarine:7fffd4 azure:f0ffff"
            " beige:f5f5dc bisque:ffe4c4 black:000000 blanchedalmond:ffebcd blue:0000ff"
            " blueviolet:8a2be2 brown:a52a2a burlywood:deb887 cadetblue:5f9ea0 chartreuse:7fff00"
            " chocolate:d2691e coral:ff7f50 cornflowerblue:6495ed cornsilk:fff8dc crimson:dc143c"
            " cyan:00ffff darkblue:00008b darkcyan:008b8b darkgoldenrod:b8860b darkgray:a9a9a9"
            " darkgreen:006400 darkgrey:a9a9a9 darkkhaki:bdb76b darkmagenta:8b008b"
            " darkolivegreen:556b2f darkorange:ff8c00 darkorchid:9932cc darkred:8b0000"
            " darksalmon:e9967a darkseagreen:8fbc8f darkslateblue:483d8b darkslategray:2f4f4f"
            " darkslategrey:2f4f4f darkturquoise:00ced1 darkviolet:9400d3 deeppink:ff1493"
            " deepskyblue:00bfff dimgray:696969 dimgrey:696969 dodgerblue:1e90ff"
            " firebrick:b22222 floralwhite:fffaf0 forestgreen:228b22 fuchsia:ff00ff"
            " gainsboro:dcdcdc ghostwhite:f8f8ff gold:ffd700 goldenrod:daa520 gray:808080"
            " green:008000 greenyellow:adff2f grey:808080 honeydew:f0fff0 hotpink:ff69b4"
            " indianred:cd5c5c indigo:4b0082 ivory:fffff0 khaki:f0e68c lavender:e6e6fa"
            " lavenderblush:fff0f5 lawngreen:7cfc00 lemonchiffon:fffacd lightblue:add8e6"
            " lightcoral:f08080 lightcyan:e0ffff lightgoldenrodyellow:fafad2 lightgray:d3d3d3"
            " lightgreen:90ee90 lightgrey:d3d3d3 lightpink:ffb6c1 lightsalmon:ffa07a"
            " lightseagreen:20b2aa lightskyblue:87cefa lightslategray:778899"
            " lightslategrey:778899 lightsteelblue:b0c4de lightyellow:ffffe0 lime:00ff00"
            " limegreen:32cd32 linen:faf0e6 magenta:ff00ff maroon:800000 mediumaquamarine:66cdaa"
            " mediumblue:0000cd mediumorchid:ba55d3 mediumpurple:9370db mediumseagreen:3cb371"
            " mediumslateblue:7b68ee mediumspringgreen:00fa9a mediumturquoise:48d1cc"
            " mediumvioletred:c71585 midnightblue:191970 mintcream:f5fffa mistyrose:ffe4e1"
            " moccasin:ffe4b5 navajowhite:ffdead navy:000080 oldlace:fdf5e6 olive:808000"
            " olivedrab:6b8e23 orange:ffa500 orangered:ff4500 orchid:da70d6 palegoldenrod:eee8aa"
            " palegreen:98fb98 paleturquoise:afeeee palevioletred:db7093 papayawhip:ffefd5"
            " peachpuff:ffdab9 peru:cd853f pink:ffc0cb plum:dda0dd powderblue:b0e0e6"
            " purple:800080 rebeccapurple:663399 red:ff0000 rosybrown:bc8f8f royalblue:4169e1"
            " saddlebrown:8b4513 salmon:fa8072 sandybrown:f4a460 seagreen:2e8b57 seashell:fff5ee"
            " sienna:a0522d silver:c0c0c0 skyblue:87ceeb slateblue:6a5acd slategray:708090"
            " slategrey:708090 snow:fffafa springgreen:00ff7f steelblue:4682b4 tan:d2b48c"
            " teal:008080 thistle:d8bfd8 tomato:ff6347 turquoise:40e0d0 violet:ee82ee"
            " wheat:f5deb3 white:ffffff whitesmoke:f5f5f5 yellow:ffff00 yellowgreen:9acd32"
            " window:ffffff windowtext:000000"
        ).split()
    )
}

_Colour = tuple[float, float, float, float]
"""Red, green and blue out of 255, and alpha out of 1."""
_BLACK: _Colour = (0, 0, 0, 1)
_WHITE: _Colour = (255, 255, 255, 1)
_LINK_BLUE: _Colour = (0, 0, 0xEE, 1)

_HEX = re.compile(r"#([0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})")
_FUNCTION = re.compile(r"(rgb|hsl)a?\((.*)\)")
_NUMBER = re.compile(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+))(%|deg)?")

_IMAGE = re.compile(r"url\(|gradient\(|image")
# What a `background` shorthand may hold that says nothing of its colour.
_NOT_A_COLOUR = frozenset(
    "none repeat no-repeat repeat-x repeat-y space round scroll fixed local center top bottom"
    " left right cover contain auto / border-box padding-box content-box".split()
)


def _colour(value: str) -> _Colour | None:
    """A CSS colour, or `None` where it cannot be read."""
    if value == "transparent":
        return (0, 0, 0, 0)
    if value in _NAMED:
        value = "#" + _NAMED[value]
    hexadecimal = _HEX.fullmatch(value)
    if hexadecimal:
        digits = hexadecimal[1]
        if len(digits) < 6:
            digits = "".join(digit * 2 for digit in digits)
        red, green, blue, alpha = bytes.fromhex(digits.ljust(8, "f"))
        return (red, green, blue, alpha / 255)
    function = _FUNCTION.fullmatch(value)
    if not function:
        return None
    parts = [_NUMBER.fullmatch(part) for part in re.split(r"[\s,/]+", function[2].strip())]
    numbers = [(float(part[1]), part[2] == "%") for part in parts if part]
    if len(numbers) != len(parts) or len(numbers) not in (3, 4):
        return None
    alpha = 1.0
    if len(numbers) == 4:
        alpha = min(max(numbers[3][0] / (100 if numbers[3][1] else 1), 0), 1)
    if function[1] == "rgb":
        red, green, blue = (
            min(max(number * (2.55 if percent else 1), 0), 255) for number, percent in numbers[:3]
        )
    else:
        hue, saturation, lightness = (number for number, _ in numbers[:3])
        red, green, blue = (
            255 * part
            for part in hls_to_rgb(
                hue / 360 % 1,
                min(max(lightness / 100, 0), 1),
                min(max(saturation / 100, 0), 1),
            )
        )
    return (red, green, blue, alpha)


def _over(colour: _Colour, ground: _Colour) -> _Colour:
    """`colour` as it shows on the opaque `ground`."""
    alpha = colour[3]
    red, green, blue = (alpha * top + (1 - alpha) * under for top, under in zip(colour, ground[:3]))
    return (red, green, blue, 1)


def _luminance(colour: _Colour) -> float:
    """The relative luminance of an opaque colour, as WCAG defines it."""
    red, green, blue = (
        part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4
        for part in (channel / 255 for channel in colour[:3])
    )
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _unseen(colour: _Colour | None, background: _Colour | None) -> bool:
    """Whether text of `colour` on `background` is within a contrast ratio of 1.5 of it. A colour
    that could not be read keeps the text."""
    if colour is not None and colour[3] == 0:
        return True
    if colour is None or background is None:
        return False
    darker, lighter = sorted((_luminance(_over(colour, background)), _luminance(background)))
    return (lighter + 0.05) / (darker + 0.05) <= 1.5


def _text_colour(style: dict[str, str], inherited: _Colour | None) -> _Colour | None:
    value = style.get("color")
    if value is None or value in {"inherit", "unset"}:
        return inherited
    return _BLACK if value == "initial" else _colour(value)


def _background(style: dict[str, str], behind: _Colour | None) -> _Colour | None:
    """The background an element's text sits on, `behind` being its parent's."""
    if style.get("background-image", "none") not in {"none", "initial", "inherit"}:
        return None
    value = style.get("background-color")
    if value is None or value in {"inherit", "initial", "unset"}:
        return behind
    colour = _colour(value)
    if colour is None:
        return None
    if colour[3] == 1:
        return colour
    if colour[3] == 0:
        return behind
    return None if behind is None else _over(colour, behind)


def _background_longhands(parts: list[str]) -> list[tuple[str, str]]:
    colour, image, unread = "transparent", "none", ""
    for part in parts:
        if _IMAGE.search(part):
            image = part
        elif _colour(part) is not None:
            colour = part
        elif part not in _NOT_A_COLOUR and not _LENGTH.fullmatch(part):
            unread = part
    if unread and colour == "transparent":
        colour = unread
    return [("background-color", colour), ("background-image", image)]


_ATTRIBUTE_TAGS = frozenset("body table thead tbody tfoot tr td th".split())
"""The elements whose `bgcolor` and `background` a browser honours."""


def _legacy_colour(value: str) -> str:
    value = value.strip().lower()
    return "#" + value if re.fullmatch(r"[0-9a-f]{6}", value) else value


def _attribute_declarations(tag: str, attributes: dict[str, str]) -> tuple[_Declaration, ...]:
    """The colours an element's HTML attributes give it, where a browser honours them, which any
    style rule overrides."""
    found: list[_Declaration] = []
    honoured = {"font": ("color",), "body": ("text", "bgcolor")}.get(
        tag, ("bgcolor",) if tag in _ATTRIBUTE_TAGS else ()
    )
    for attribute in honoured:
        name = "background-color" if attribute == "bgcolor" else "color"
        value = _legacy_colour(attributes.get(attribute, ""))
        if value:
            found.append(_Declaration(name, value, False))
    if tag in _ATTRIBUTE_TAGS and attributes.get("background"):
        found.append(_Declaration("background-image", "url()", False))
    return tuple(found)


@dataclass(frozen=True)
class _Declaration:
    name: str
    value: str
    important: bool


@dataclass(frozen=True)
class _Rule:
    """The declarations a style block gives one simple selector."""

    specificity: int
    order: int
    declarations: tuple[_Declaration, ...]


_Rules = dict[tuple[str, str], list[_Rule]]
"""Rules by the kind of their selector (`""` a tag, `.` a class, `#` an ID) and its name."""


def _split(text: str, at: str) -> list[str]:
    """`text` split at `;`, or at white space, outside quotes and brackets."""
    parts = [""]
    depth = 0
    for piece in _PART.findall(text):
        depth += 1 if piece == "(" else -1 if piece == ")" and depth else 0
        if depth == 0 and (piece == ";" if at == ";" else piece.isspace()):
            parts.append("")
        else:
            parts[-1] += piece
    return [part.strip() for part in parts if part.strip()]


def _longhands(name: str, value: str) -> list[tuple[str, str]]:
    """A shorthand as the single properties it sets, so that the cascade weighs them together."""
    parts = _split(value, " ")
    if name == "margin" and 1 <= len(parts) <= 4:
        top = parts[0]
        right = parts[1] if len(parts) > 1 else top
        bottom = parts[2] if len(parts) > 2 else top
        left = parts[3] if len(parts) > 3 else right
        sides = zip(("top", "right", "bottom", "left"), (top, right, bottom, left))
        return [(f"margin-{side}", length) for side, length in sides]
    if name == "background":
        return _background_longhands(parts)
    if name == "font":
        for part in parts:
            size, slash, _ = part.partition("/")
            length = _LENGTH.fullmatch(size)
            if length and (length[2] or slash or size == "0"):
                return [("font-size", size)]
        return []
    return [(name, value)]


def _declarations(text: str) -> tuple[_Declaration, ...]:
    found: list[_Declaration] = []
    for part in _split(_CSS_COMMENT.sub(" ", text), ";"):
        name, _, value = part.partition(":")
        value, bang, priority = value.strip().lower().rpartition("!")
        important = bool(bang) and priority.strip() == "important"
        if not important:
            value = value + bang + priority
        for longhand, its_value in _longhands(name.strip().lower(), value.strip()):
            found.append(_Declaration(longhand, its_value, important))
    return tuple(found)


def _applies(media: str) -> bool:
    """Whether a media query holds wherever the message is opened."""
    return any(query.strip() in _UNCONDITIONAL_MEDIA for query in media.lower().split(","))


def _read_style_block(css: str, rules: _Rules, order: int) -> int:
    """Adds to `rules` each rule of one style block whose selector is a tag, a class or an ID."""
    prelude = body = ""
    # For each block open: whether it is a group whose rules apply (`@media screen`).
    groups: list[bool] = []
    depth = 0  # Braces open inside a rule, or inside a block that is passed over.
    for piece in _CSS_PIECE.findall(_CSS_COMMENT.sub(" ", css)):
        if depth:
            depth += 1 if piece == "{" else -1 if piece == "}" else 0
            if depth:
                body += piece
                continue
            order += 1
            _add_rule(prelude, body, rules, order)
            prelude = body = ""
        elif piece == "{":
            head = prelude.strip().lower()
            if head.startswith("@media") and _applies(head.removeprefix("@media")):
                groups.append(True)
                prelude = ""
            else:
                depth = 1
        elif piece == "}":
            if groups:
                groups.pop()
            prelude = ""
        elif piece == ";":
            prelude = ""
        else:
            prelude += piece
    if depth:  # A browser closes what the block leaves open.
        order += 1
        _add_rule(prelude, body, rules, order)
    return order


def _add_rule(selectors: str, body: str, rules: _Rules, order: int) -> None:
    if selectors.strip().startswith("@"):
        return
    declarations = _declarations(body)
    for selector in selectors.split(","):
        simple = _SIMPLE_SELECTOR.fullmatch(selector.strip())
        if simple:
            kind, name = simple[1], simple[2] if simple[1] else simple[2].lower()
            specificity = {"": 0, ".": 1, "#": 2}[kind]
            rule = _Rule(specificity, order, declarations)
            rules.setdefault((kind, name), []).append(rule)


def _elements(root: Element) -> list[Element]:
    """Every element of the tree, in document order. A `template`'s content is not among its
    children, so it is passed over, as a browser does."""
    found: list[Element] = []
    stack: list[Element] = [root]
    while stack:
        element = stack.pop()
        found.append(element)
        stack.extend(child for child in reversed(element.children) if isinstance(child, Element))
    return found


def _text_inside(element: Element) -> str:
    return "".join(
        child.data or "" for child in element.children if isinstance(child, Text)
    )


def _style_blocks(root: Element) -> _Rules:
    """The rules of the message's own style blocks, wherever in the tree they stand, for a block
    applies to text before it and to text inside an element that hides itself."""
    rules: _Rules = {}
    order = 0
    for element in _elements(root):
        if element.name == "style" and element.namespace in _STYLE_NAMESPACES:
            if _applies(element.attrs.get("media") or ""):
                order = _read_style_block(_text_inside(element), rules, order)
    return rules


def _style_of(tag: str, attributes: dict[str, str], rules: _Rules) -> dict[str, str]:
    """The value each property takes on an element, from the rules that match it and its inline
    style: important over not, then the more specific, then the later."""
    matching = [_Rule(-1, 0, _attribute_declarations(tag, attributes))]
    matching += rules.get(("", tag), ())
    for name in set(attributes.get("class", "").split()):
        matching += rules.get((".", name), ())
    matching += rules.get(("#", attributes.get("id", "")), ())
    matching.append(_Rule(3, 0, _declarations(attributes.get("style", ""))))
    weighed = [
        ((declaration.important, rule.specificity, rule.order), declaration)
        for rule in matching
        for declaration in rule.declarations
    ]
    weighed.sort(key=lambda pair: pair[0])
    return {declaration.name: declaration.value for _, declaration in weighed}


def _pixels(value: str) -> float | None:
    """A CSS length in pixels, or `None` where it cannot be read."""
    length = _LENGTH.fullmatch(value)
    if not length:
        return None
    number = float(length[1])
    if number == 0:
        return 0.0
    return number * _PIXELS[length[2]] if length[2] in _PIXELS else None


def _opacity(value: str) -> float | None:
    number = _LENGTH.fullmatch(value)
    if not number or number[2] not in {"", "%"}:
        return None
    return float(number[1]) / (100 if number[2] else 1)


def _font_size(value: str | None, inherited: float | None) -> float | None:
    """An element's computed font size in pixels, `inherited` being its parent's; `None` where it
    cannot be read, which keeps the text."""
    if value is None or value in {"inherit", "unset"}:
        return inherited
    length = _LENGTH.fullmatch(value)
    if length and length[2] in {"em", "%"} and float(length[1]) != 0:
        share = float(length[1]) / (100 if length[2] == "%" else 1)
        size = None if inherited is None else inherited * share
    else:
        size = _pixels(value)
    # A negative size is not valid CSS, and is passed over.
    return inherited if size is not None and size < 0 else size


def _visible(value: str | None, inherited: bool) -> bool:
    """An element's computed visibility, which a child inherits and can reset."""
    if value is None or value in {"inherit", "unset"}:
        return inherited
    if value in {"hidden", "collapse"}:
        return False
    # `visible`, `initial`, and a value that cannot be read, which keeps the text.
    return True


def _hides(style: dict[str, str], attributes: dict[str, str]) -> bool:
    """Whether an element leaves itself and all it holds unseen, whatever a child sets (the
    design's list)."""
    if "hidden" in attributes:
        return True
    if style.get("display") == "none" or style.get("mso-hide") == "all":
        return True
    overflows = (style.get(name, "") for name in ("overflow", "overflow-x", "overflow-y"))
    if any("hidden" in overflow.split() for overflow in overflows):
        sizes = (_pixels(style.get(name, "")) for name in ("width", "height", "max-height"))
        if any(size is not None and size < 2 for size in sizes):
            return True
    for name in ("left", "top", "text-indent", "margin-top", "margin-right", "margin-bottom",
                 "margin-left"):
        offset = _pixels(style.get(name, ""))
        if offset is not None and offset <= -1000:
            return True
    # Off the right, the left or the top. A large `top`, or a negative `bottom`, only moves text
    # down the page, where he can scroll to it. An offset counts whatever `position` says, since
    # Graph strips `position:absolute` from a body.
    left, right, bottom = (_pixels(style.get(name, "")) for name in ("left", "right", "bottom"))
    if left is not None and left >= 1000:
        return True
    if right is not None and abs(right) >= 1000:
        return True
    return bottom is not None and bottom >= 1000


@dataclass(frozen=True)
class _Element:
    """An open element, with what it takes from itself and its ancestors."""

    tag: str
    left_out: bool = False
    preformatted: bool = False
    colour: _Colour | None = _BLACK
    background: _Colour | None = _WHITE
    visible: bool = True
    opacity: float = 1.0
    """The product of its own opacity and its ancestors'."""
    font_size: float | None = None
    """In pixels; `None` where it cannot be read, as at the top, whose size the reader sets."""

    def hides_its_text(self) -> bool:
        """Whether a run of text in it is unseen by its computed values."""
        if not self.visible or self.opacity < 0.1:
            return True
        if self.font_size is not None and self.font_size < 2:
            return True
        return _unseen(self.colour, self.background)


class _Lines:
    """The text kept, one line for each block."""

    def __init__(self) -> None:
        self._lines: list[str] = []
        self._line: list[str] = []

    def add(self, data: str, preformatted: bool) -> None:
        if not preformatted:
            self._line.append(_SPACES.sub(" ", data))
            return
        first, *rest = data.split("\n")
        self._line.append(first)
        for line in rest:
            self.end()
            self._line.append(line)

    def end(self) -> None:
        line = re.sub(" {2,}", " ", "".join(self._line)).replace("\xa0", " ").strip(" ")
        if line:
            self._lines.append(line)
        self._line = []

    def text(self) -> str:
        self.end()
        return "\n".join(self._lines)


def _attributes(element: Element) -> dict[str, str]:
    return {name: value or "" for name, value in element.attrs.items()}


def _walk(
    root: Element, rules: _Rules, left_out: frozenset[str] = _LEFT_OUT
) -> tuple[str, bool]:
    """The text of the tree that he would see, judged run by run, and whether a run of text was left
    out because it is hidden: by its own computed values or by an element that hides itself. What no
    mail reader shows in any message, such as the head, a style block or a comment, does not count,
    since every mail program's HTML carries it. `left_out` is the elements whose content the reader
    shows none of: a reader that runs no script shows a `noscript`'s."""
    lines = _Lines()
    hidden = False
    link = _LINK_BLUE
    # Each node with what its parent takes from itself and its ancestors; `None` in place of a node
    # marks the end of a block.
    stack: list[tuple[Element | Text | None, _Element]] = [(root, _Element(""))]
    while stack:
        node, parent = stack.pop()
        if node is None:
            lines.end()
        elif isinstance(node, Text):
            data = node.data or ""
            if not parent.left_out and not (data.strip() and parent.hides_its_text()):
                lines.add(data, parent.preformatted)
            elif not parent.left_out:
                hidden = True
        else:
            tag = node.name
            attributes = _attributes(node)
            style = _style_of(tag, attributes, rules)
            if tag == "body" and attributes.get("link"):
                link = _colour(_legacy_colour(attributes["link"]))
            element = _element(tag, attributes, style, parent, link, left_out)
            if element.left_out:
                # What is left out takes no room on screen: none of its text and none of its
                # breaks, so a word around it stays whole.
                if not parent.left_out and _leaves_out_hidden_text(node, tag, left_out):
                    hidden = True
                continue
            block = tag in _BLOCKS or style.get("display") in {"block", "table", "list-item"}
            if block or tag == "br":
                lines.end()
            if block:
                stack.append((None, element))
            stack.extend(
                (child, element)
                for child in reversed(node.children)
                if isinstance(child, (Element, Text))
            )
    return lines.text(), hidden


def _leaves_out_hidden_text(element: Element, tag: str, left_out: frozenset[str]) -> bool:
    """Whether `element`, left out and under no left-out ancestor, leaves out text that counts as
    hidden, judged by the walk's `left_out`. The head is left out whole, but a `noscript` in it, as
    the parser places one met before any body, is judged as one in the body is; with script on, the
    parser keeps a head's `noscript` a child of the head. Where the walk does not leave `noscript`
    out, as in a script-off parse, a `noscript` is an ordinary element, judged by its own hiding."""
    shown_without_script = _SHOWN_WITHOUT_SCRIPT & left_out
    if tag in shown_without_script:
        return _shows_without_script(element)
    if tag == "head":
        return any(
            _shows_without_script(child)
            for child in element.children
            if isinstance(child, Element) and child.name in shown_without_script
        )
    return tag not in left_out and _holds_text(element, raw_noscript=bool(shown_without_script))


def _shows_without_script(element: Element) -> bool:
    """Whether a reader that runs no script shows text from `element`, a `noscript`. Parsed with
    script on, its content is one run of raw text, markup included, so it is parsed again as such a
    reader parses it, and judged by the same rules: text such a reader shows, or text it hides,
    which no reader shows. In that parse a `noscript` is an ordinary element whose children are
    parsed, so the walk shows its content."""
    raw = "".join(node.data or "" for node in element.children if isinstance(node, Text))
    if not raw.strip():
        return False
    document = JustHTML(raw, sanitize=False, scripting_enabled=False).root
    html_element = next(
        child for child in document.children or () if isinstance(child, Element)
    )
    text, hidden = _walk(
        html_element, _style_blocks(html_element), _LEFT_OUT - _SHOWN_WITHOUT_SCRIPT
    )
    return hidden or bool(text.strip())


def _holds_text(element: Element, raw_noscript: bool) -> bool:
    """Whether any text inside `element`, at any depth, is more than whitespace, leaving out what no
    reader shows, such as a style block or a script, whose text is no text hidden (reviewer-2, on
    lane-e's noscript fix, 2026-12-24). A `noscript` counts where a reader running no script shows
    text from it. `raw_noscript`: the tree was parsed with script on, so a `noscript`'s content is
    its markup as one run of text, judged as such a reader parses it (`_shows_without_script`;
    reviewer, 2026-12-24-2342); otherwise a `noscript` is an ordinary element."""
    stack: list[Element | Text] = [element]
    while stack:
        node = stack.pop()
        if isinstance(node, Text):
            if (node.data or "").strip():
                return True
        elif raw_noscript and node is not element and node.name in _SHOWN_WITHOUT_SCRIPT:
            if _shows_without_script(node):
                return True
        else:
            stack.extend(
                c
                for c in node.children
                if isinstance(c, Text) or (isinstance(c, Element) and c.name not in _NEVER_SHOWN)
            )
    return False


def _element(
    tag: str,
    attributes: dict[str, str],
    style: dict[str, str],
    parent: _Element,
    link: _Colour | None,
    left_out: frozenset[str],
) -> _Element:
    colour = _text_colour(style, parent.colour)
    if tag == "a" and "href" in attributes and "color" not in style:
        colour = link
    opacity = _opacity(style.get("opacity", ""))
    return _Element(
        tag,
        left_out=parent.left_out
        or tag in left_out
        or (tag == "dialog" and "open" not in attributes)
        or _hides(style, attributes),
        preformatted=parent.preformatted or tag == "pre",
        colour=colour,
        background=_background(style, parent.background),
        visible=_visible(style.get("visibility"), parent.visible),
        opacity=parent.opacity * (1.0 if opacity is None else min(max(opacity, 0), 1)),
        font_size=_font_size(style.get("font-size"), parent.font_size),
    )


def visible_text_of_tree(html: str) -> str:
    """Builds the tree a browser builds from `html`, as one whose mail reader runs script, and
    returns the text of it that he would see. Run in the parse's own process."""
    return visible_text_found_of_tree(html)[0]


def visible_text_found_of_tree(html: str) -> tuple[str, bool]:
    """`visible_text_of_tree`, and whether hidden text was left out (`_walk`). Run in the parse's
    own process."""
    document = JustHTML(html, sanitize=False, scripting_enabled=True).root
    html_element = next(
        child for child in document.children or () if isinstance(child, Element)
    )
    return _walk(html_element, _style_blocks(html_element))


def html_visible_text(html: str) -> str:
    """The text of `html` that he would see on opening it, one line for each block. Raises
    `HiddenTextUnchecked` where the parse raises or its tree is not built within the parse
    budget."""
    try:
        return call_within(visible_text_of_tree, html, PARSE_BUDGET_SECONDS)
    except CallNotCompleted as error:
        raise HiddenTextUnchecked("the HTML of the body was not parsed") from error


def html_visible_text_found(html: str) -> tuple[str, bool]:
    """`html_visible_text`, and whether hidden text was left out. Raises as it does."""
    try:
        return call_within(visible_text_found_of_tree, html, PARSE_BUDGET_SECONDS)
    except CallNotCompleted as error:
        raise HiddenTextUnchecked("the HTML of the body was not parsed") from error
