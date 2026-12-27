"""`judge_scheduling_request` (Stevens project, `docs/design/chains/check-scheduling-request.md`,
step 2): what a new item holds for his calendar."""

from __future__ import annotations

from stevens_assistant.calendar.operations.scheduling import (
    RequestItem,
    RequestKind,
    StepFailed,
)
from stevens_assistant.judgement import NO_ANSWER, REFUSED, WHY_REFUSED, FromOthers, Inputs, Judgement

JUDGE_STEP = "judge_scheduling_request"

_QUESTION = f"""What does this email to Stevens hold for his calendar?

"{RequestKind.PROPOSED_MEETING}": someone asks to meet him, at a time or within times, or confirms
a meeting with him. An invitation sent as a plain email is one.
"{RequestKind.EVENT_NOTICE}": the sender has him down for an event it holds, whether he signed up,
as in a webinar registration, or not, as in a summons or an appointment made for him.
"{RequestKind.MARKETING_DATE}": marketing names a date for its sender's own event, such as a sale.
"{RequestKind.NONE}": plainly nothing for his calendar: it names no meeting or event he might be
in, now or later. Dates that set no event for him, such as the days an office is closed, are none.
"{RequestKind.OTHER}": it fits none of these clearly, such as an ask that he attend something
whose time is not yet known, or a meeting it names without saying whether he is in it, as in a
forwarded note."""

_ANSWERS = tuple(
    kind.value for kind in RequestKind if kind not in (RequestKind.INVITATION, RequestKind.OTHER)
)


def judge_scheduling_request(item: RequestItem, judgement: Judgement) -> RequestKind | StepFailed:
    """Code tells an invitation by Graph's `meetingMessageType` (C-5); a model reads the other
    kinds from the sender, the subject and the text, all written by others; the sender's address,
    such as a shop's or a court's, helps tell a marketing date from a notice. `OTHER` leaves the
    item for him (FR-77). `StepFailed` is a check that could not complete, which the chain ends as
    assistant R-200 sets for its kind of work."""
    if item.meeting_message_type == "meetingRequest":
        return RequestKind.INVITATION
    sender = item.sender or "not given"
    inputs = Inputs(
        question=_QUESTION,
        given=(FromOthers(f"From: {sender}\nSubject: {item.subject}\n\n{item.text}"),),
        answers=_ANSWERS,
        items=(item.item,),
    )
    answer = judgement.ask(JUDGE_STEP, inputs)
    if answer == NO_ANSWER:
        return StepFailed("the model gave no answer")
    if answer == REFUSED:
        return StepFailed(WHY_REFUSED, for_him=True)
    return RequestKind(answer)
