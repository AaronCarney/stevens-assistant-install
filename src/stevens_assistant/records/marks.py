"""The readers' marks, `reader_marks`, as one value with `mark(name)` and `keep(name, mark)`: the
shape of contacts' `ReaderMarks` (`contacts.operations.changes`) and of `take_in_account`'s `Marks`,
which `records` does not import, since it ranks below both (CH-153). The core's only use of it is
`Requests(marks=RecordsMarks(...))`, for his last look at his contacts' changes and his mail's
(Mail 59 and 60)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from stevens_assistant.records import Records


class RecordsMarks:
    """`Records.reader_mark` and `Records.keep_reader_mark`, each mark kept at the clock's time."""

    def __init__(self, records: Records, clock: Callable[[], datetime]) -> None:
        self._records = records
        self._clock = clock

    def mark(self, name: str) -> str | None:
        return self._records.reader_mark(name)

    def keep(self, name: str, mark: str) -> None:
        self._records.keep_reader_mark(name, mark, self._clock())
