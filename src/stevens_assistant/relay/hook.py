"""The chat's hook, which Claude Code runs on each prompt before a model reads it: it has the core take
the prompt, and blocks it where the core says so or does not answer (Stevens project,
`docs/design/claude-code-edge.md`, "When a step fails").
"""

from __future__ import annotations

import json
import sys
import threading
from typing import Any, cast

from stevens_assistant.relay import connect_to_core
from stevens_assistant.sessions.launch import HOOK_TIMEOUT, HOOKS_ENDPOINT

_WAIT = HOOK_TIMEOUT / 3
"""In seconds. What is left covers the start of Python on a busy PC."""

# Neither says that nothing was done, because the core may have taken the prompt and not said so.
_LOST = "This session has lost the assistant. Please close it and open a new one."
_LATE = (
    "The assistant has not answered. What you typed may have been taken, so look at what is waiting for"
    " you before you type it again."
)


def main() -> int:
    """Any error it does not foresee ends it with one, on which Claude Code blocks the prompt."""
    given = json.loads(sys.stdin.buffer.read())
    decision = decide(given["prompt"], given["transcript_path"])
    if decision is not None:  # Anything else on standard output would be given to the model.
        sys.stdout.write(json.dumps(decision))
    return 0


def decide(prompt: str, transcript: str, wait: float = _WAIT) -> dict[str, object] | None:
    """What Claude Code is told to do with the prompt; None lets it pass."""
    answers: list[dict[str, Any]] = []
    asking = threading.Thread(target=lambda: answers.extend(_ask(prompt, transcript)), daemon=True)
    asking.start()
    asking.join(wait)
    match answers:
        # First, because a mapping pattern also matches a dict with more keys.
        case [{"block": False, "context": str(context)}]:
            # Given to the model with the prompt, as a reminder it reads.
            return {
                "hookSpecificOutput": {
                    "hookEventName": "UserPromptSubmit",
                    "additionalContext": context,
                }
            }
        case [{"block": False}]:
            return None
        case [{"block": True, "told": str(told)}]:
            return _block(told, hide=True)
        case _:
            # His own text is shown again, so that he can copy it.
            return _block(_LATE if asking.is_alive() else _LOST, hide=False)


def _ask(prompt: str, transcript: str) -> list[dict[str, Any]]:
    """The core's answer, or nothing where it is not there or refuses this session."""
    try:
        core = connect_to_core(HOOKS_ENDPOINT)
        request = {"request": "prompt", "text": prompt, "transcript": transcript}
        core.write(json.dumps(request).encode() + b"\n")
        line = core.read_line()
    except OSError:
        return []
    return [cast(dict[str, Any], json.loads(line))] if line else []


def _block(told: str, *, hide: bool) -> dict[str, object]:
    return {
        "decision": "block",
        "reason": told,
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "suppressOriginalPrompt": hide,
        },
    }


if __name__ == "__main__":
    sys.exit(main())
