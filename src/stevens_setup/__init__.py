"""Setup and updates of Stevens's assistant on his laptop (Stevens project,
`docs/design/setup-and-updates.md`). Not part of the product: Stevens's own Claude Code runs it from
the install steps, before any package is installed, so it imports the standard library only and no
module of `stevens_assistant`, and the product's ranks (CH-153) do not hold it.

Run from the laptop repository's folder:
`uv run --no-project --python 3.13 --directory src python -m stevens_setup <command>`.
"""

from __future__ import annotations

from stevens_setup.plan import Report, SetupConfig, Step, StepResult, run, steps

__all__ = ["Report", "SetupConfig", "Step", "StepResult", "run", "steps"]
