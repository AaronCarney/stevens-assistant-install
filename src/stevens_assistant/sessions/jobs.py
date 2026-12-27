"""The background jobs a session hands on (Stevens project, `docs/design/claude-code-edge.md`,
"`work.start` and `work.status`"). `running.py` holds the queue that starts them."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from stevens_assistant.records import Work
from stevens_assistant.sessions.limits import Go

WHY_FAILED = "The background job failed."
WHY_STOPPED = "The core stopped while the background job ran."
WHY_NEVER_STARTED = "The core stopped before the queued background job started."
WHY_REFUSED = "Anthropic refused the background job's session for its content, so it was ended."
WHY_HELD = "The limits on Claude use stopped unasked work, so the background job was not started."
"""The `why` of a job's not-done work entry, in code's words."""


class JobState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    ENDED = "ended"
    FAILED = "failed"
    DROPPED = "dropped"
    """Still queued when the core stopped, so never started."""
    REFUSED = "refused"
    """Anthropic refused its session for content in it, so it was ended. Never also `FAILED`."""
    HELD = "held"
    """A chain's job the limits on Claude use refused, so not started (E6.2b outcome 8); its items
    are left waiting. A later `start` of the same work queues it again."""


@dataclass(frozen=True)
class RequestJob:
    """Work he asked for."""

    request: str
    """The ID of the words of his the job is bound to."""
    words: str
    """His words as the hook recorded them (arrivals R-117)."""
    instructions: str = ""
    """Fixed text the code that starts the job gives. Never text from an item."""
    material: tuple[str, ...] = ()
    """Text others wrote that the work needs, such as the mail a summary is of, one entry per
    message, as `read_arrival` gave it (arrivals R-114). Marked in the task prompt as others' text,
    and given to no session but the job's own."""
    schema: str | None = None
    """A JSON schema, given by the code that starts the job, which Claude Code checks the session's
    answer against (`--json-schema`); that answer is then kept as `Job.structured`, the one part of
    the run code reads. None for a job whose answer is free text only."""
    own_job: bool = False
    """Started by a step of a chain, such as `draft_message`'s drafting, and not by a tool call: it
    is a job of its own each time, never another job of the same request, and never given back to a
    later start of that request."""


@dataclass(frozen=True)
class ChainJob:
    """Work a chain hands on under a setting. It holds no words of his.

    All its items are of one kind: a chain whose items are of more than one kind starts one job per
    kind, so that each item a held job leaves waiting is recorded with its own kind."""

    chain: str
    """The chain's name, one the core can start by name: the `left_by` of each item the job leaves
    waiting, so that `take_up_left_items` starts it again."""
    setting_run: str
    """The ID of the setting's run."""
    items: tuple[str, ...]
    """The items' IDs."""
    kind: str
    """The kind of all its items, as the records name it (`Records.leave_item`)."""
    instructions: str
    """Fixed text the chain gives. Never text from an item, because it goes into the task prompt."""
    setting: str
    """The setting's ID, which keys the run's writes against repeats (`docs/design/writes.md`, Data,
    the idempotency key) under the setting, so that the setting's next run finds them. A run that
    names no setting may still write, keyed by its run, with only him to approve it (lane-h's
    security review of E6.4, fault 9; the lead's ruling 4 on the merge of main). Last, so that the
    fields before keep their places."""


BackgroundJob = RequestJob | ChainJob


@dataclass(frozen=True)
class Job:
    """The queue's record of a job. The type of `work` is its kind."""

    number: int
    work: BackgroundJob
    state: JobState
    said: str | None = None
    """The session's final text, once its run has ended with one. Kept only in the core's memory,
    given to the session he types in, and read by no code as a decision (sessions design, "What a
    session's text decides")."""
    structured: object = None
    """For a request's job given a schema, the run's `structured_output`, which Claude Code checked
    against it, where the run ended well and gave one; None otherwise. It is what code reads of such
    a run (sessions design, "What a session's text decides")."""

    @property
    def request(self) -> str | None:
        """The ID of the words of his the job is bound to; None for a chain's job."""
        return self.work.request if isinstance(self.work, RequestJob) else None

    @property
    def words(self) -> str | None:
        return self.work.words if isinstance(self.work, RequestJob) else None


class Jobs(Protocol):
    """Safe to use from several threads."""

    def start(self, job: BackgroundJob, *, go: Go | None = None) -> Job:
        """Queues the job. A request that has a job already gets that job again, so that a repeated
        tool call starts nothing twice, except that a job marked `own_job` is always a job of its
        own and is never the one a later start gets again; so does a setting's run for the same items, except that a
        `HELD` job is queued again, with the `go` given now if any. A chain's job asks the limits on Claude use before it starts, unless the caller passes
        the `go` it took from them already; a request's job is his own asked work and asks nothing
        (E6.2b outcome 8)."""
        ...

    def all(self) -> tuple[Job, ...]:
        """Every job since the core's start, the oldest first."""
        ...

    def ended_by_last_stop(self) -> tuple[Work, ...]:
        """The not-done entries of the jobs that a stop of the core ended or dropped, from the last
        stop before this start that ended or dropped any, until one run of the core has asked."""
        ...

    def work_of(self, session: str) -> BackgroundJob | None:
        """The work a background session's job is bound to; None for any other session."""
        ...
