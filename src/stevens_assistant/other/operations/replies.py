"""`automatic_replies_now`, his automatic replies as they are (Stevens project,
`docs/areas/assistant/areas/account/design/account.md`, "Interface")."""

from __future__ import annotations

import re
from dataclasses import replace
from html.parser import HTMLParser

from stevens_assistant.calls import Asker
from stevens_assistant.other.primitives import Submit, read_automatic_replies
from stevens_assistant.other.primitives.mailbox import AutomaticReplies


def automatic_replies_now(submit: Submit, asked_by: Asker) -> AutomaticReplies:
    """His replies as they are, from M2, for an approval to show beside them as they will be
    (many-items spec R-210). Its times are in UTC; the gate shows them in `mailbox_zone`'s zone."""
    replies = read_automatic_replies(submit, asked_by)
    if replies.status != "scheduled":
        replies = replace(replies, start=None, end=None)
    return replace(
        replies,
        message=_words(replies.message),
        external_message=_words(replies.external_message),
    )


_LINES = frozenset(
    [
        "blockquote",
        "br",
        "div",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "li",
        "ol",
        "p",
        "table",
        "tr",
        "ul",
    ]
)
"""The elements that start and end a line."""

_UNSHOWN = frozenset({"script", "style", "title"})
"""The elements whose text Outlook does not show."""


_MARKUP = _LINES | frozenset(
    ["a", "b", "body", "em", "font", "head", "html", "i", "meta", "span", "strong", "u"]
)
"""The elements by which a reply is known to be HTML, so that <name@domain> in a plain one is not."""


class _Words(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.marked_up = False
        self.text: list[str] = []
        self._unshown = 0
        self._link: tuple[str, int] | None = None
        """The open link's address and where its words start in `text`."""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.marked_up = self.marked_up or tag in _MARKUP
        if tag in _UNSHOWN:
            self._unshown += 1
        elif tag in _LINES:
            self.text.append("\n")
        elif tag == "a" and (href := dict(attrs).get("href")):
            self._link = href, len(self.text)

    def handle_endtag(self, tag: str) -> None:
        if tag in _UNSHOWN:
            self._unshown -= 1
        elif tag in _LINES:
            self.text.append("\n")
        elif tag == "a" and self._link:
            href, start = self._link
            if "".join(self.text[start:]).strip() != href:
                self.text.append(f" ({href})")
            self._link = None

    def handle_data(self, data: str) -> None:
        if not self._unshown:
            # A line break in the source is a space to a reader.
            self.text.append(re.sub(r"[ \t\r\n]+", " ", data))


def _words(reply: str) -> str:
    """The words of a reply Graph holds as HTML, a line for each line of it, each link's address
    after its words; a reply with no element of HTML in it as it is."""
    parser = _Words()
    parser.feed(reply)
    parser.close()
    if not parser.marked_up:
        return reply
    lines = (line.strip() for line in "".join(parser.text).split("\n"))
    return "\n".join(line for line in lines if line)
