"""stevens_assistant.calendar.operations: see ARCHITECTURE.md, section 2."""

from __future__ import annotations

from stevens_assistant.calendar.operations.answering import (
    ANSWER_STEP,
    prepare_expected_answer,
)
from stevens_assistant.calendar.operations.check_scheduling_request import (
    INVITATION_ROW,
    Ran,
    SchedulingRun,
    SchedulingSteps,
    check_scheduling_request,
    scheduling_steps,
)
from stevens_assistant.calendar.operations.clashes import find_request_clashes
from stevens_assistant.calendar.operations.categories import (
    find_category_parts,
    skip_event_category,
)
from stevens_assistant.calendar.operations.free_times import (
    FreeTime,
    FreeTimes,
    Preferences,
    Proposal,
    WorkingHours,
    find_free_times,
    hard_kept_times,
    hard_kept_within,
    meeting_length,
    propose_free_time,
)
from stevens_assistant.calendar.operations.judging import (
    JUDGE_STEP,
    judge_scheduling_request,
)
from stevens_assistant.calendar.operations.keeping import keep_raised_request
from stevens_assistant.calendar.operations.meeting_update import (
    MeetingShape,
    UpdateEffect,
    check_meeting_update,
    meeting_shape,
)
from stevens_assistant.calendar.operations.people import find_request_people
from stevens_assistant.calendar.operations.proposing import (
    RequestProposal,
    propose_request_time,
)
from stevens_assistant.calendar.operations.scheduling import (
    RAISED_KINDS,
    RequestItem,
    RequestKind,
    RequestWording,
    StepFailed,
)
from stevens_assistant.calendar.operations.wording import (
    WORD_STEP,
    word_scheduling_request,
)

__all__ = [
    "ANSWER_STEP",
    "FreeTime",
    "FreeTimes",
    "INVITATION_ROW",
    "JUDGE_STEP",
    "MeetingShape",
    "Preferences",
    "Proposal",
    "RAISED_KINDS",
    "Ran",
    "RequestItem",
    "RequestKind",
    "RequestProposal",
    "RequestWording",
    "SchedulingRun",
    "SchedulingSteps",
    "StepFailed",
    "UpdateEffect",
    "WORD_STEP",
    "WorkingHours",
    "check_meeting_update",
    "check_scheduling_request",
    "find_category_parts",
    "find_free_times",
    "find_request_clashes",
    "find_request_people",
    "hard_kept_times",
    "hard_kept_within",
    "judge_scheduling_request",
    "keep_raised_request",
    "meeting_length",
    "meeting_shape",
    "prepare_expected_answer",
    "propose_free_time",
    "propose_request_time",
    "scheduling_steps",
    "skip_event_category",
    "word_scheduling_request",
]
