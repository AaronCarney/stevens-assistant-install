"""His shortcut runs `pythonw -m stevens_assistant.launcher <core folder>` (Stevens project,
`docs/design/claude-code-edge.md`, "The launcher's request"). The only module outside `m365`
and `sessions` that starts a program, Edge, as `docs/spec/choices.md`, CH-153, allows.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from stevens_assistant.launcher import asker, launch

_TITLE = "Assistant"
NO_FOLDER = "The shortcut does not name the assistant's folder, so nothing was opened."


def main(arguments: list[str]) -> int:
    if len(arguments) != 1:
        _tell(NO_FOLDER)
        return 1
    return launch(asker(Path(arguments[0])), _open_in_edge, _tell)


def _open_in_edge(address: str) -> None:
    """Through the shell, which finds msedge by its App Paths entry, as the Run box does. Raises
    `OSError` where it cannot."""
    if sys.platform != "win32":
        raise OSError("Edge is opened only on Windows")
    os.startfile("msedge", arguments=f"--app={address}")


def _tell(message: str) -> None:
    """In a message box, because pythonw has no console; elsewhere, where only the tests run, on
    standard error."""
    if sys.platform != "win32":
        print(message, file=sys.stderr)
        return
    import ctypes

    warning, foreground = 0x30, 0x10000
    ctypes.windll.user32.MessageBoxW(None, message, _TITLE, warning | foreground)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
