"""The parts' secret (Stevens project, `docs/design/claude-code-edge.md`, "Data"; dashboard R-219)."""

from __future__ import annotations

import secrets


def new_secret() -> str:
    """256 random bits. The core asks for one at each start and keeps it in memory alone."""
    return secrets.token_hex(32)
