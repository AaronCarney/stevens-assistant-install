"""The tool calls Claude Code refused, found in what it writes of a session: a background session's
stream-json or an interactive one's transcript (Stevens project, `docs/design/sessions.md`, "The
transcript reader"; project R-123 and R-132).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from importlib.resources import files
from typing import Any, cast

_DENIED = re.compile(r"Permission to use \S+ has been denied")
_ABSENT = re.compile(r"(?:<tool_use_error>)?(?:Error: )?No such tool available")
_OWN = "mcp__assistant__"


@dataclass(frozen=True)
class Refused:
    action: str
    """What was tried, in code's words, for the record."""


class Refusals:
    """Reads one session's lines, in order, and gives each refused call once."""

    def __init__(self) -> None:
        self._names: dict[str, str] = {}
        """The name of each tool called, by the call's ID."""
        self._found: set[str] = set()

    def of(self, line: bytes) -> list[Refused]:
        """The calls this line is the first to show as refused."""
        try:
            read = json.loads(line)
        except (ValueError, RecursionError):
            return []
        if not isinstance(read, dict):
            return []
        entry = cast(dict[str, Any], read)
        if entry.get("type") == "system" and entry.get("subtype") == "permission_denied":
            return self._refused(entry.get("tool_use_id"), entry.get("tool_name"))
        refused: list[Refused] = []
        for block in _blocks(entry):
            if block.get("type") == "tool_use":
                self._names[str(block.get("id"))] = str(block.get("name"))
            elif block.get("type") == "tool_result" and block.get("is_error") is True:
                refused += self._of_result(block, denied="toolDenialKind" in entry)
        return refused

    def _of_result(self, result: dict[str, Any], *, denied: bool) -> list[Refused]:
        call, text = result.get("tool_use_id"), _text(result.get("content"))
        name = self._names.get(str(call))
        if denied or _DENIED.match(text):
            return self._refused(call, name)
        if _ABSENT.match(text):
            # The model may have made the name up, out of an item's text too, so only a known one is kept.
            return self._refused(call, name if name in _BUILT_IN else None)
        return []

    def _refused(self, call: object, name: object) -> list[Refused]:
        if str(call) in self._found:
            return []
        self._found.add(str(call))
        if not isinstance(name, str):
            return [Refused("a tool")]
        return [Refused(f"the tool {name.removeprefix(_OWN)}")]


def _built_in() -> frozenset[str]:
    """The tools of Claude Code's own that the launch takes away."""
    limits = json.loads(files(__package__).joinpath("settings.json").read_text(encoding="utf-8"))
    return frozenset(rule.partition("(")[0] for rule in limits["permissions"]["deny"])


_BUILT_IN = _built_in()


def _blocks(entry: dict[str, Any]) -> Iterator[dict[str, Any]]:
    message = entry.get("message")
    content = cast(dict[str, Any], message).get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        for block in cast(list[object], content):
            if isinstance(block, dict):
                yield cast(dict[str, Any], block)


def _text(content: object) -> str:
    """A result's text, which Claude Code writes either as it is or as a list of blocks."""
    if isinstance(content, list):
        blocks = cast(list[object], content)
        return "".join(
            str(cast(dict[str, Any], block).get("text", "")) for block in blocks if isinstance(block, dict)
        )
    return content if isinstance(content, str) else ""
