"""Step 4 of `move_marketing_out_of_inbox`, `keep_marketing_kind`: keeps the judged kind on the
message's item in the records, so that a setting part's scope can name it (Stevens project,
`docs/design/chains/move-marketing-out-of-inbox.md`; settings spec R-163)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from stevens_assistant.calls import ItemVersion
from stevens_assistant.mail.operations.triage import MarketingKind, NewMessage


def keep_marketing_kind(
    keep: Callable[[ItemVersion, str, datetime], None], clock: Callable[[], datetime]
) -> Callable[[NewMessage, MarketingKind], None]:
    """The step, built from the records' `keep_marketing_kind` and the time now. The chain gives it
    only the three kinds that would be moved; "none" goes straight to the report."""

    def step(message: NewMessage, kind: MarketingKind) -> None:
        keep(message.item, kind.value, clock())

    return step
