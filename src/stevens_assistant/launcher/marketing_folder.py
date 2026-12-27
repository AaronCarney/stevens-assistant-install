"""`python -m stevens_assistant.launcher.marketing_folder <core folder>`: what the one-command
installer runs, with the product's Python, for his "Marketing and notifications" folder (lane-d,
E9.3). It asks the running core, at the launcher endpoint's `marketing_folder` request, to find the
folder at the top of his mailbox or make it there; the core does so through the gate, so the make is
recorded like every other write (meta, 2026-12-24 about 22:08; project R-122). It makes no call on
his account itself.

It prints one line and exits 0 where the folder was found or made, 1 where it was not:

    marketing folder: found '<name as he wrote it>'
    marketing folder: created 'Marketing and notifications'
    marketing folder: failed: <the reason>
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

from stevens_assistant.sessions.pipe import LineTooLong, connect, pipe_name

_SAID = "marketing folder"
_LONGEST_ANSWER = 64 * 1024
"""In bytes. An answer holds one folder name or one reason."""
_NOT_THE_CORES = "the assistant's answer is not what it should be"


def main(arguments: list[str]) -> int:
    try:
        if len(arguments) != 1:
            raise _Failed("give the core folder, and nothing else")
        happened, name = _answer(_ask(Path(arguments[0])))
    except _Failed as failed:
        print(f"{_SAID}: failed: {failed}", flush=True)
        return 1
    print(f"{_SAID}: {happened} '{name}'", flush=True)
    return 0


class _Failed(Exception):
    """The folder was not found or made; the message, one line, says why."""


def _ask(folder: Path) -> object:
    """The core's answer to one `marketing_folder` request, one connection, as the endpoint takes."""
    try:
        connection = connect(pipe_name(folder, "launcher"))
        try:
            connection.write(json.dumps({"request": "marketing_folder"}).encode() + b"\n")
            line = connection.read_line(_LONGEST_ANSWER)
        finally:
            connection.close()
    except OSError:
        raise _Failed("the assistant is not running, or it did not answer") from None
    except LineTooLong:
        raise _Failed("the assistant's answer was longer than it can be") from None
    if not line:
        raise _Failed("the assistant gave no answer")
    try:
        return json.loads(line)
    except ValueError:
        raise _Failed("the assistant's answer is not JSON") from None


def _answer(given: object) -> tuple[str, str]:
    """`found` or `created` with the folder's name; raises `_Failed` with the core's reason, or
    where the answer is not the core's."""
    if not isinstance(given, dict) or len(given) != 1:  # pyright: ignore[reportUnknownArgumentType]
        raise _Failed(_NOT_THE_CORES)
    ((key, value),) = given.items()  # pyright: ignore[reportUnknownVariableType]
    if key not in ("found", "created", "failed") or not isinstance(value, str):
        raise _Failed(_NOT_THE_CORES)
    if key == "failed":
        raise _Failed(" ".join(value.split()) or "the assistant gave no reason")
    return key, value


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main(sys.argv[1:]))
