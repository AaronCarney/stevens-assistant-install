"""The relay: Claude Code's MCP server, which copies each message between Claude Code and the core
unchanged, and checks none (Stevens project, `docs/design/claude-code-edge.md`, "The relay").
"""

from __future__ import annotations

import os
import sys
import threading

from stevens_assistant.relay import connect_to_core
from stevens_assistant.sessions.launch import RELAY_ENDPOINT
from stevens_assistant.sessions.pipe import Connection, LineTooLong


def main() -> int:
    """Runs until Claude Code closes its input, which gives 0, or the core ends the connection."""
    try:
        core = connect_to_core(RELAY_ENDPOINT)
    except OSError:
        return _failed("The assistant's core could not be reached.")
    claude_left = threading.Event()
    threading.Thread(target=_copy_to_core, args=(core, claude_left), daemon=True).start()
    try:
        for line in iter(core.read_line, b""):
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()
    except LineTooLong:
        return _failed("The assistant's core sent a message longer than the relay takes.")
    if claude_left.is_set():
        return 0
    return _failed("The assistant's core refused this session or has stopped.")


def _copy_to_core(core: Connection, claude_left: threading.Event) -> None:
    # Not through sys.stdin, whose lock a read that still waits would hold when Python shuts down.
    stdin = sys.stdin.fileno()
    try:
        while data := os.read(stdin, 65536):
            core.write(data)
    except OSError:
        return  # The core has gone, which ends the other direction too.
    claude_left.set()
    core.close()


def _failed(why: str) -> int:
    """Claude Code keeps what an MCP server writes to standard error in its log."""
    print(why, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
