"""The `PostToolUse` hook, which Claude Code runs after each call of the product's tools: where the tool's
answer says a prompt waits for his approval, it asks the core for code's text for that prompt and
returns it word for word as `systemMessage`, which he sees under the tool call and the model does not
(Stevens project, `docs/areas/dashboard/design/dashboard-edge.md`, "Code's text in the chat"; dashboard
R-233, R-234).

Where the call was of the read tool `settings_read`, it returns the setting's sentences, which code
built with `settings.sentences` and the tool's answer carries, word for word, and asks the core
nothing (dashboard R-234). Only that tool's answer is read so, since only code writes it: another
tool's answer of the same shape, such as a file's text, shows nothing.

The prompt's number comes from the tool's own answer, `{"answer": "waiting", "prompt": N, ...}`, or
`settings_offer`'s `{"answer": "offered", "prompt": N}` (dashboard R-233), which the core wrote (`docs/design/claude-code-edge.md`, Q-165). Claude Code's hooks page does not say what
shape `tool_response` takes for an MCP tool, so the hook reads the answer as a JSON text, as MCP
content blocks, or as an object holding them.

Once it has written the text out, it tells the core so, and only then does the prompt count as in front
of him in the chat (approvals R-136). The core cannot see the chat, and writing the text is the last
step the hook can know of.

Where it fails before the text is written, the chat shows nothing, the dashboard still shows the prompt,
and nothing is blocked ("When a step fails"). Where the text is written and the core is not told, a
word in the chat does not reach the prompt.
"""

from __future__ import annotations

import json
import sys
import threading
from typing import Any, cast

from stevens_assistant.relay import connect_to_core
from stevens_assistant.sessions.launch import HOOKS_ENDPOINT, TOOL_HOOK_TIMEOUT

_WAIT = TOOL_HOOK_TIMEOUT / 2
"""In seconds. What is left covers the start of Python on a busy PC."""

_CONFIRM_WAIT = TOOL_HOOK_TIMEOUT / 10
"""In seconds, after `_WAIT`. Claude Code takes the text only once the hook has ended, so this is short."""

SETTING_READ = "mcp__assistant__settings_read"
"""The read tool's name in Claude Code: the server's name, as `sessions.launch` gives it to the hook's
matcher, and the tool's."""


def main() -> int:
    try:
        given: object = json.loads(sys.stdin.buffer.read())
        response = cast(dict[str, object], given).get("tool_response")
        if cast(dict[str, object], given).get("tool_name") == SETTING_READ:
            sentences = setting_sentences(response)
            if sentences is not None:
                sys.stdout.write(json.dumps({"systemMessage": sentences}))
                sys.stdout.flush()
            return 0
        number = _prompt_of(response)
        text = message(response)
        if text is not None:  # Anything else on standard output would be shown as the hook's.
            sys.stdout.write(json.dumps({"systemMessage": text}))
            sys.stdout.flush()
            assert number is not None
            # The core takes a client only while its process runs, so its answer is waited for.
            _within({"request": "tool_text", "prompt": number, "shown": True}, _CONFIRM_WAIT)
    except Exception:  # The tool call stands as it is.
        pass
    return 0


def message(response: object, wait: float = _WAIT) -> str | None:
    """Code's text for the tool call that answered `response`; None where there is none."""
    number = _prompt_of(response)
    if number is None:
        return None
    match _within({"request": "tool_text", "prompt": number}, wait):
        case [{"text": str(text)}]:
            return text
        case _:
            return None


def setting_sentences(response: object) -> str | None:
    """The sentences the read tool's answer `response` carries; None where it carries none."""
    match _answer_of(response):
        case {"answer": "setting", "sentences": str(sentences)}:
            return sentences
        case _:
            return None


def _prompt_of(response: object) -> int | None:
    match _answer_of(response):
        case {"answer": "waiting" | "offered", "prompt": int(number)} if type(number) is int:
            return number
        case _:
            return None


def _answer_of(response: object) -> dict[str, object] | None:
    """The tool's answer as the object the core wrote, from a JSON text, MCP content blocks or an
    object holding them; None where it is none of these."""
    match response:
        case {"content": list()}:
            return _answer_of(cast(dict[str, object], response)["content"])
        case dict() if "answer" in response:
            return cast(dict[str, object], response)
        case [{"type": "text", "text": str(text)}]:
            return _answer_of(text)
        case str(text):
            try:
                parsed: object = json.loads(text)
            except ValueError:
                return None
            # A text that holds only another text is read again, each time shorter.
            return _answer_of(parsed)
        case _:
            return None


def _within(request: dict[str, object], wait: float) -> list[dict[str, Any]]:
    """The core's answer to `request`, or nothing where none comes within `wait` seconds."""
    answers: list[dict[str, Any]] = []
    asking = threading.Thread(target=lambda: answers.extend(_ask(request)), daemon=True)
    asking.start()
    asking.join(wait)
    return answers


def _ask(request: dict[str, object]) -> list[dict[str, Any]]:
    """The core's answer, or nothing where it is not there or refuses this session."""
    try:
        core = connect_to_core(HOOKS_ENDPOINT)
        core.write(json.dumps(request).encode() + b"\n")
        line = core.read_line()
    except OSError:
        return []
    return [cast(dict[str, Any], json.loads(line))] if line else []


if __name__ == "__main__":
    sys.exit(main())
