"""The processes Claude Code starts, which reach the core over its pipes: the relay (`__main__.py`)
and the chat's hook (`hook.py`) (Stevens project, `docs/design/claude-code-edge.md`)."""

from __future__ import annotations

import json
import os

from stevens_assistant.sessions.launch import SECRET, SESSION
from stevens_assistant.sessions.pipe import Connection, connect


def connect_to_core(endpoint: str) -> Connection:
    """Connects to the endpoint the variable `endpoint` names, and says whose client this is. Raises
    `OSError` where the core is not there. A core that refuses the client says nothing: the
    connection ends."""
    connection = connect(os.environ[endpoint])
    hello = {"secret": os.environ[SECRET], "session": os.environ[SESSION]}
    connection.write(json.dumps(hello).encode() + b"\n")
    return connection
