"""Code's text in the Claude Code chat: an open prompt as plain text, built from its `Prompt` value, which
the `PostToolUse` hook shows him as its `systemMessage` (Stevens project,
`docs/areas/dashboard/design/dashboard-edge.md`, "Code's text in the chat" and "When a step fails";
`docs/areas/approvals/design/approval-prompts.md`, "Against the forged and padded prompts").

The chat shows the text as plain text, line breaks kept, under the tool call, with Claude Code's
`PostToolUse:<tool> says: ` before the first line. Each line of a `Text` and of the assistant's
description begins with a mark, so that none can read as a field; a control character in one is shown
by its code, because the chat is a terminal, where one could move the cursor over a mark.

The core cannot see the chat, so a prompt whose text it has built is not yet in front of him. It is once
the hook says that it has written that text out, where he has given no request in that chat since the
text was asked for (approvals R-136).
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from typing import Protocol

from stevens_assistant.calls import Attachment
from stevens_assistant.edge_mcp.pipes import Fields, Refused
from stevens_assistant.gate import OpenPrompt, Shown
from stevens_assistant.gate.prompts import DESCRIPTION, Field, Text
from stevens_assistant.settings import Current
from stevens_assistant.settings.sentences import Sentences

LONGEST = 9_000
"""In UTF-16 units, as JavaScript counts characters. Past about 9,500 with the prefix, he sees only a
file path and the first 2,000 characters (`docs/reference/claude-code/hooks.json`, H4); the 500 left
cover the prefix, whose tool name may be long."""

MARK = "│ "

_CUT = "The prompt is cut here. The whole of it is on the dashboard."

_WHOLE_LIST = "The whole list is on the dashboard, one tap away."

_TOO_LONG = "It is too long to show here. The whole of it is on the dashboard."

_SENTENCES_CUT = "The sentences are cut here. The whole of them is on the dashboard."


class AnswerWords(Protocol):
    """What the chat's text reads of core's settings reader, `settings.Current`: the two words that
    answer a prompt (approvals R-146)."""

    def set_word(self) -> str: ...

    def refusing_word(self) -> str: ...


class ChatText:
    """The hooks' endpoint's `tool_text` request. Each text is built when asked, so none is kept. The
    hook asks a second time, with `"shown": true`, once it has written the text out, and the prompt is
    then in front of him in the chat (approvals R-136). A request he gives in the chat first makes the
    second request mark nothing. "Chat", in this name and in this module, means the waiting session in
    the dashboard's terminal panel."""

    def __init__(
        self,
        open_prompts: Callable[[], list[OpenPrompt]],
        shown: Shown,
        *,
        words: AnswerWords | None = None,
    ) -> None:
        """`words` is core's settings reader, read at each text so that a word he changes on the
        dashboard is the one named; with none, the first defaults are read, as `tools.Tools` does."""
        self._words = Current.first_defaults() if words is None else words
        self._open_prompts = open_prompts
        self._shown = shown
        self._lock = threading.Lock()
        """Held while a text is built and while a prompt is marked, so that a request he gives
        meanwhile takes effect after it, and undoes it."""
        self._given: set[tuple[str, int]] = set()
        """Each session and prompt number whose text was given and not yet said to be written out."""

    def take(self, session: str, fields: Fields) -> Fields:
        """For `{"request": "tool_text", "prompt": N}`: the text for prompt N, or None where it is no
        longer open. With `"shown": true` added: puts prompt N in front of him in the session's chat,
        where its text was given to that session, and answers with no field. A text that gives the
        whole prompt to the dashboard, as too long for the chat, does not show it, so it puts nothing
        in front of him."""
        number = fields.get("prompt")
        if type(number) is not int:
            raise Refused("It asked for a prompt's text without the prompt's number.")
        if "shown" in fields:
            if fields["shown"] is not True:
                raise Refused("It said something other than that a prompt's text was shown.")
            self._written(session, number)
            return {}
        with self._lock:
            for prompt in self._open_prompts():
                if prompt.number == number:
                    text, shows = _built(prompt, self._words)
                    if shows:
                        self._given.add((session, number))
                    return {"text": text}
        return {"text": None}

    def moved_on(self, session: str) -> None:
        """He gave a request in the session's chat. Forgets each text given to that chat and not yet
        said to be written out, and moves him away from its prompts, any marked a moment ago among
        them."""
        with self._lock:
            self._given = {given for given in self._given if given[0] != session}
            self._shown.moved_on(session)

    def _written(self, session: str, number: int) -> None:
        """Counts once for each text given, so that a repeat cannot bring back a prompt he has since
        moved away from."""
        with self._lock:
            if (session, number) in self._given:
                self._given.remove((session, number))
                self._shown.in_chat(session, number)


def prompt_text(prompt: OpenPrompt, words: AnswerWords | None = None) -> str:
    """With no `words`, names the first defaults' words."""
    return _built(prompt, words)[0]


def _built(prompt: OpenPrompt, words: AnswerWords | None = None) -> tuple[str, bool]:
    """The prompt's text, and whether it shows the prompt: False where what must be kept whole passes
    `LONGEST`, and the text gives the whole prompt to the dashboard and offers no set word. With no
    `words`, names the first defaults' words."""
    if words is None:
        words = Current.first_defaults()
    first = f"Prompt {prompt.number} is waiting for your approval."
    if prompt.changed:
        first += " It has changed since you were last asked about it."
    group = prompt.prompt.group
    # Many-items R-209: a group's approving control is named by its actions and counts.
    control = "Approve" if group is None else f'"{group.approve_label}"'
    answer = (
        f'Tap {control} or Refuse on the dashboard, or type "{words.set_word()}" or'
        f' "{words.refusing_word()}".'
    )
    fields = prompt.prompt.fields
    # A group's fields not marked `in_list` are what it places on the prompt itself (many-items R-208):
    # the head, then the lines up to the number shown, each with its own heads-up (project R-248). None
    # is ever cut; where they do not fit, the whole prompt goes to the dashboard. The lines past the
    # number shown are left out whole, one tap away there (group-approval design, Data).
    if group is None:
        head = [first]
        body = [line for field in fields for line in _field(field)]
    else:
        head = [first, *(line for field in fields if not field.in_list for line in _field(field))]
        body: list[str] = []
    if prompt.prompt.description is not None:
        body.append(f"{DESCRIPTION}, not checked by code:")
        body.extend(_marked(prompt.prompt.description))
    listed = [_WHOLE_LIST] if any(field.in_list for field in fields) else []
    # Kept whole beside the answer, so that no long text can push a warning out of the chat.
    tail = [*listed, *(f"Heads-up: {line}" for line in prompt.prompt.heads_up), answer]
    text = _capped(head, body, tail)
    if text is None:
        return "\n".join([first, _TOO_LONG, f"Tap {control} or Refuse on the dashboard."]), False
    return text, True


def setting_text(said: Sentences) -> str:
    """A setting's sentences as the chat shows them under the read tool's call (dashboard R-234):
    each sentence on its own line, in the order `settings.sentences` gives them, its words as the
    dashboard shows them, then its marks' words, sorted as the dashboard's `GET /settings` gives
    them, in brackets. A control character or line break within a sentence is shown by its code, so
    that one sentence is one line and none can move the cursor. Past `LONGEST`, the first whole
    sentences that fit are kept and the text says the whole is on the dashboard
    (`dashboard-edge.md`, "Code's text in the chat")."""
    lines: list[str] = []
    for line in said.lines:
        words = "".join(_coded_in_line(character) for character in line.text)
        marks = sorted(mark.value for mark in line.marks)
        lines.append(words + (f" [{', '.join(marks)}]" if marks else ""))
    whole = "\n".join(lines)
    if _length(whole) <= LONGEST:
        return whole
    room = LONGEST - _length(_SENTENCES_CUT) - 1
    kept: list[str] = []
    used = 0
    for line in lines:
        needed = _length(line) + 1
        if used + needed > room:
            break
        kept.append(line)
        used += needed
    return "\n".join([*kept, _SENTENCES_CUT])


def _coded_in_line(character: str) -> str:
    """Every control character but a tab, and each line or paragraph separator, by its code."""
    code = ord(character)
    if (code < 0x20 and character != "\t") or 0x7F <= code < 0xA0 or character in "\u2028\u2029":
        return f"[U+{code:04X}]"
    return character


def _field(field: Field) -> Iterator[str]:
    match field.values:
        case (str(value),):
            yield f"{field.name}: {value}"
        case values:
            yield f"{field.name}:"
            for value in values:
                match value:
                    case Text(words):
                        yield from _marked(words)
                    case Attachment(name=name, content=content):
                        yield f"  {name} ({len(content):,} bytes)"
                    case str():
                        yield f"  {value}"


def _marked(words: str) -> Iterator[str]:
    """Each line marked, split wherever a terminal or Python would break it."""
    shown = "".join(_coded(character) for character in words)
    for line in shown.splitlines() or [""]:
        yield MARK + line if line else MARK.rstrip()


def _coded(character: str) -> str:
    """A control character other than a tab or a line break, by its code."""
    code = ord(character)
    is_control = code < 0x20 or 0x7F <= code < 0xA0
    keeps = character in "\t\n\r\x0b\x0c\x1c\x1d\x1e\x85"
    return f"[U+{code:04X}]" if is_control and not keeps else character


def _capped(head: list[str], body: list[str], kept_whole: list[str]) -> str | None:
    """`head`, `body` and `kept_whole` within `LONGEST`, `body` cut where they do not fit, or None
    where `head` and `kept_whole` alone do not fit."""
    whole = "\n".join([*head, *body, *kept_whole])
    if _length(whole) <= LONGEST:
        return whole
    start = "\n".join(head)
    tail = "\n" + "\n".join([_CUT, *kept_whole])
    room = LONGEST - _length(start) - _length(tail)
    if room < 0:
        return None
    kept: list[str] = []
    used = 0
    for line in body:
        needed = _length(line) + 1
        if used + needed > room:
            if room - used > room // 4:
                # A line that would leave much room unused is cut within it.
                kept.append(_cut_to(line, room - used - 1))
            break
        kept.append(line)
        used += needed
    return "\n".join([start, *kept]) + tail


def _cut_to(line: str, room: int) -> str:
    """The start of `line`, at most `room` UTF-16 units, never half a character."""
    cut: list[str] = []
    used = 0
    for character in line:
        used += _length(character)
        if used > room:
            break
        cut.append(character)
    return "".join(cut)


def _length(text: str) -> int:
    return len(text.encode("utf-16-le", "surrogatepass")) // 2
