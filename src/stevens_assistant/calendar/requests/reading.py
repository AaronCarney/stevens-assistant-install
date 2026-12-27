"""The read half of a calendar kind's `OneCall`, for a read that turns on the answer alone."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class answer_alone[Result]:  # noqa: N801 - read as a function where the tables use it.
    """`read` as `OneCall.read` takes it: given the request and the answer, it reads the answer.
    Every calendar kind reads its answer alone, since a held call is read with no request left
    (`OneCall.read`), and no calendar read needs the request (lane-b to lane-a, task 10). Two are
    equal where they wrap the same read, so a test can say which read a kind uses."""

    read: Callable[[str], Result]

    def __call__(self, _request: object, answer: str) -> Result:
        return self.read(answer)
