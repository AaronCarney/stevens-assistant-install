"""What a write takes of the text the read tools give a model: no `from-others` mark and no line
given in place of unchecked text reaches his account (arrivals R-114; meta's review of
`lane-i/r114-request-tools`, high 1, and of its fix round, medium 1 and low 3; reviewer-2's review
of the second fix round, high 1 and lows 2 and 3).

The read tools give text others wrote inside the marks `arrivals.mark_from_others` writes, and a
text the hidden-text step cannot check as `UNCHECKED`. A model that reads an item and writes it
back, such as a contact's whole postal address or an event's whole text, gives the write those
marks and that line. `Writes.submit`, through which every call on his account passes, gives each
write to `as_written` before anything else: each mark is taken out and the text inside it kept,
since that text was checked before it was marked, and a write that holds the line is refused,
since it would put the line where text stands that was never read.

Only what a model or a chain gave is cleaned and checked. Text a primitive read from his account
and put in the call as read, such as a draft read back for its send or the part of a reply Graph
quoted, is named in `Call.from_his_account` with its place, and left as it is there: a sender may
have written the line or a tag into it, and his mailbox holds it so already. It counts as read only
at its place, as the whole value there or, for the plain rewrite's quoted part, as the end of the
body, so the same characters anywhere else, a short attachment name in a body the model gives
included, are the model's."""

from __future__ import annotations

import html
import json
import re
from collections.abc import Callable, Iterator
from dataclasses import fields, replace
from typing import cast

from stevens_assistant.arrivals import without_from_others_tags
from stevens_assistant.calls import UNCHECKED as UNCHECKED
from stevens_assistant.calls import Attachment, Call, Command, EventAfter, Message, ReadText
from stevens_assistant.m365.errors import NotFoundOrInvalid

# `UNCHECKED` is the one line a read tool gives in place of a text from others whose hidden text
# could not be checked; the mail and calendar reads take it from here, which they and `writes` both
# reach. It is defined in `calls`, which the working folder reaches too.

LEFT_OUT_REFUSED = (
    "This was not done: it holds the line given in place of text that was left out because its"
    " hidden text could not be checked, so it would write that line over text that was never"
    " read. Give the change without that line, leaving out the part it stands for."
)
"""What a write holding `UNCHECKED` is refused with."""


def as_written(call: Call) -> Call:
    """`call` with every `from-others` mark taken out of its command and its content, the text
    inside each kept; `call` itself where it holds none. Raises `NotFoundOrInvalid` with
    `LEFT_OUT_REFUSED` where its command or content holds `UNCHECKED` in the forms `_plain` reads:
    with other white space, `&nbsp;` or line breaks between its words, in other letter case
    (case folded, so a Kelvin sign stands for "k"), or written with HTML character references or
    JSON escapes; as given or as it will be written once the marks are out, so that a line broken
    up by mark tags is found. A line missing its comma or final period, with an invisible
    character such as a zero-width space or soft hyphen inside it, in full-width letters,
    percent-encoded, in base64 or split by tags other than the marks, `<br>` among them, is not
    found. Text named in `call.from_his_account` is left as it is where it stands at its own place,
    and the line inside it is not looked for there."""
    reads = call.from_his_account
    for place, text in _texts(call):
        if _holds_the_line(text, _read_end(reads, place, text)):
            raise NotFoundOrInvalid(LEFT_OUT_REFUSED)

    def clean(place: _Place, text: str) -> str:
        read = _read_end(reads, place, text)
        cleaned = _cleaned(text, read)
        # `_cleaned` keeps the read end as it was, so it is still the last `read` characters. An
        # event's `also_to` is not looked in, as `_texts` does not give it.
        if place[0] != "event" and _holds_the_line(cleaned, read):
            raise NotFoundOrInvalid(LEFT_OUT_REFUSED)
        return cleaned

    command = _command(call.command, clean)
    content = None if call.content is None else _message(call.content, clean)
    event = None if call.event is None else _event(call.event, clean)
    if (command, content, event) == (call.command, call.content, call.event):
        return call
    return replace(call, command=command, content=content, event=event)


def unmarked(text: str) -> str:
    """`text` with every `from-others` mark taken out and the text inside each kept, as
    `as_written` takes them out of a write, for a primitive that compares what it reads back with
    what it gave the write."""
    return without_from_others_tags(text)


def unmarked_before(text: str, read: str) -> str:
    """`text`, given, with its marks taken out as `as_written` takes them out where `read`, text
    read from his account, follows it in the same value, as the plain rewrite's quoted part follows
    his words: a tag the two would form across the join, such as half a tag at the end of `text`
    and the `>` a plain quote starts with, is taken out of `text` too."""
    cleaned = without_from_others_tags(text)
    head = _up_to_first_close(read)
    # `cleaned` holds no tag, and `head` no `<`, so a tag the two form ends at `head`'s `>` and the
    # remover takes out `head` and the end of `cleaned`; what is left may end in another half tag.
    while head and (once := without_from_others_tags(cleaned + head)) != cleaned + head:
        cleaned = once
    return cleaned


def texts_read(message: Message) -> tuple[ReadText, ...]:
    """Each text of `message` at its place in a call's content, for a primitive that puts a message
    read from his account in a call as its content, to name in `Call.from_his_account`."""
    return tuple(ReadText(place, text) for place, text in _message_texts(message) if text)


def _up_to_first_close(text: str) -> str:
    """`text` up to its first `>`, that included, where no `<` comes before it; empty otherwise,
    since a tag holds no `<` or `>` within it."""
    for at, character in enumerate(text):
        if character == "<":
            return ""
        if character == ">":
            return text[: at + 1]
    return ""


# Where text read from his account stands (reviewer-2's review of the second fix round, high 1)

type _Place = tuple[str | int, ...]


def _read_end(reads: tuple[ReadText, ...], place: _Place | None, text: str) -> int:
    """How many characters at the end of `text`, which stands at `place`, were read from his
    account: all of them where a text read for the same place is the whole of it, the read text's
    length where one read for the same place as an end is its end, and none otherwise."""
    longest = 0
    for read in reads:
        if read.place != place or not read.text:
            continue
        if text == read.text or (read.end and text.endswith(read.text)):
            longest = max(longest, len(read.text))
    return longest


def _cleaned(text: str, read: int) -> str:
    """`text` with the marks taken out of all but its last `read` characters, which are kept as
    they are."""
    given, kept = text[: len(text) - read], text[len(text) - read :]
    return unmarked_before(given, kept) + kept if read else without_from_others_tags(text)


# The line in other spacing and case, and through HTML references and JSON escapes (meta's review
# of the fix round, low 3)

_JSON_ESCAPE = re.compile(r"""\\(?:u([0-9a-fA-F]{4})|(["\\/bfnrt]))""")
_JSON_SHORT = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}


def _json_unescaped(text: str) -> str:
    def one(found: re.Match[str]) -> str:
        code, short = found.groups()
        if code is not None:
            return chr(int(code, 16))
        return _JSON_SHORT.get(short, short)

    return _JSON_ESCAPE.sub(one, text)


def _plain(text: str) -> str:
    """`text` as the line is looked for in it: HTML character references and JSON escapes read,
    each run of white space one space, `&nbsp;` and line breaks included, and case folded."""
    decoded = html.unescape(_json_unescaped(html.unescape(text)))
    return " ".join(decoded.split()).casefold()


_LINE = _plain(UNCHECKED)

def _holds_the_line(text: str, read: int) -> bool:
    """Whether `text` holds the line anywhere but within its last `read` characters, read from his
    account, both compared as `_plain` gives them, so that a line a model writes across the edge of
    the read end is found."""
    if read == len(text):
        return False
    seen = _plain(text)
    lines: list[int] = []
    at = seen.find(_LINE)
    while at >= 0:
        lines.append(at)
        at = seen.find(_LINE, at + 1)
    if not read or not lines:
        return bool(lines)
    tail = _plain(text[len(text) - read :])
    if not seen.endswith(tail):
        return True
    return any(at < len(seen) - len(tail) for at in lines)


# The texts of a call, each at its place


def _texts(call: Call) -> Iterator[tuple[_Place | None, str]]:
    """Every text of the call's command, each JSON input's texts read out of it with their places
    and its keys with none, and of its content."""
    for at, argument in enumerate(call.command.arguments):
        parsed = _json(argument)
        if parsed is None:
            yield ("command", at), argument
        elif isinstance(parsed, dict):
            for key, value in parsed.items():
                yield None, key
                yield from _strings(value, ("command", key))
        else:
            yield from _strings(parsed, ("command", at))
    if call.content is not None:
        yield from _message_texts(call.content)


def _json(argument: str) -> dict[str, object] | list[object] | None:
    try:
        parsed: object = json.loads(argument)
    except (ValueError, RecursionError):
        return None
    if isinstance(parsed, dict):
        return cast("dict[str, object]", parsed)
    if isinstance(parsed, list):
        return cast("list[object]", parsed)
    return None


def _strings(value: object, place: _Place) -> Iterator[tuple[_Place | None, str]]:
    match value:
        case str():
            yield place, value
        case dict():
            for key, each in cast("dict[str, object]", value).items():
                yield None, key
                yield from _strings(each, (*place, key))
        case list():
            for at, each in enumerate(cast("list[object]", value)):
                yield from _strings(each, (*place, at))
        case _:
            pass


def _message_texts(message: Message) -> Iterator[tuple[_Place, str]]:
    for field in fields(message):
        value: object = getattr(message, field.name)
        if isinstance(value, str):
            yield ("content", field.name), value
        elif isinstance(value, tuple):
            for at, each in enumerate(cast("tuple[object, ...]", value)):
                if isinstance(each, str):
                    yield ("content", field.name, at), each
                elif isinstance(each, Attachment):
                    yield ("content", field.name, at, "name"), each.name


# The call with its marks out

type _Clean = Callable[[_Place, str], str]


def _command(command: Command, clean: _Clean) -> Command:
    """Each argument with its marks out. An argument that is JSON, as each of softeria's and the
    Exchange cmdlets' inputs is, is read, each text in it unmarked, and written again in the form
    `Command.of_inputs` writes, so that no mark is cut out across JSON's own quotes."""
    arguments = tuple(
        _argument(at, argument, clean) for at, argument in enumerate(command.arguments)
    )
    return command if arguments == command.arguments else replace(command, arguments=arguments)


def _argument(at: int, argument: str, clean: _Clean) -> str:
    parsed = _json(argument)
    if parsed is None:
        return clean(("command", at), argument)
    if isinstance(parsed, dict):
        unmarked = {key: _unmarked(each, ("command", key), clean) for key, each in parsed.items()}
    else:
        unmarked = _unmarked(parsed, ("command", at), clean)
    if unmarked == parsed:
        return argument
    return json.dumps(unmarked, ensure_ascii=False)


def _unmarked(value: object, place: _Place, clean: _Clean) -> object:
    match value:
        case str():
            return clean(place, value)
        case dict():
            given = cast("dict[str, object]", value)
            return {key: _unmarked(each, (*place, key), clean) for key, each in given.items()}
        case list():
            given = cast("list[object]", value)
            return [_unmarked(each, (*place, at), clean) for at, each in enumerate(given)]
        case _:
            return value


def _message(message: Message, clean: _Clean) -> Message:
    changed: dict[str, object] = {}
    for field in fields(message):
        value: object = getattr(message, field.name)
        if isinstance(value, str):
            now: object = clean(("content", field.name), value)
        elif isinstance(value, tuple):
            given = cast("tuple[object, ...]", value)
            now = tuple(
                _part(each, ("content", field.name, at), clean) for at, each in enumerate(given)
            )
        else:
            continue
        if now != value:
            changed[field.name] = now
    return replace(message, **changed) if changed else message


def _part(value: object, place: _Place, clean: _Clean) -> object:
    if isinstance(value, str):
        return clean(place, value)
    if isinstance(value, Attachment):
        return replace(value, name=clean((*place, "name"), value.name))
    return value


def _event(event: EventAfter, clean: _Clean) -> EventAfter:
    also_to = tuple(
        clean(("event", "also_to", at), address) for at, address in enumerate(event.also_to)
    )
    return event if also_to == event.also_to else replace(event, also_to=also_to)
