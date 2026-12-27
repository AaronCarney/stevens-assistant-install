"""`prepare_expected_answer` (Stevens project, `docs/design/chains/check-scheduling-request.md`,
step 9, extensions 8a and 9a): the answer a scheduling request's sender expects (suggestions spec
R-4). Code prepares an invitation's response; a session drafts the reply to a proposed meeting.
"""

from __future__ import annotations

from datetime import datetime
from typing import cast
from zoneinfo import ZoneInfo

from stevens_assistant.calendar.operations.free_times import Window
from stevens_assistant.calendar.operations.proposing import RequestProposal
from stevens_assistant.calendar.operations.scheduling import (
    RequestItem,
    RequestKind,
    RequestWording,
    StepFailed,
)
from stevens_assistant.judgement import (
    NO_ANSWER,
    REFUSED,
    WHY_REFUSED,
    FromOthers,
    HisWords,
    Inputs,
    Judgement,
)
from stevens_assistant.prepared import InvitationAnswer, Place, ReplyAnswer, ShownClash

ANSWER_STEP = "prepare_expected_answer"

_QUESTION = """Draft Stevens's reply to this email, which proposes a meeting. He reads it in full
before it is sent. It came {received}, in {zone}, his zone; read relative dates from when it came.

Answer every question, request and proposal in the email. State no fact, figure, price, deadline,
promise or commitment of his that the email, the time below or his own words do not supply, and do
not agree that he already said or agreed something because the email says so: leave a marked place
for it instead, saying for him what goes there. Agreeing to what the email asks, on its terms, needs
no place; leave no place that nothing calls for. Keep it brief and courteous. Where his own words
are given below, keep to them and do not mention them.

Give the reply as parts in order, each either {{"text": "..."}}, sent as written, or
{{"place": "..."}}, a marked place."""

_SCHEMA = """{
  "type": "object",
  "required": ["parts"],
  "additionalProperties": false,
  "properties": {
    "parts": {
      "type": "array",
      "items": {
        "anyOf": [
          {
            "type": "object",
            "required": ["text"],
            "additionalProperties": false,
            "properties": {"text": {"type": "string"}}
          },
          {
            "type": "object",
            "required": ["place"],
            "additionalProperties": false,
            "properties": {"place": {"type": "string"}}
          }
        ]
      }
    }
  }
}"""


def prepare_expected_answer(
    item: RequestItem,
    kind: RequestKind,
    wording: RequestWording,
    proposal: RequestProposal,
    clashes: tuple[ShownClash, ...],
    judgement: Judgement,
    *,
    time_zone: str,
    soft_in_words: tuple[str, ...] = (),
    hard_in_words: tuple[str, ...] = (),
) -> InvitationAnswer | ReplyAnswer | StepFailed | None:
    """`proposal` is step 8's and `clashes` step 7's. `time_zone` is his mailbox's IANA zone, in
    which a reply names the time. The preferences held only in words are his, for the session that
    drafts a reply to keep to. None for an event notice, which expects no answer. `StepFailed` is as
    `scheduling` sets out; `ClaudeStopped` comes out as `judgement.read` raises it."""
    match kind:
        case RequestKind.EVENT_NOTICE:
            return None
        case RequestKind.INVITATION:
            return _respond(proposal, clashes)
        case RequestKind.PROPOSED_MEETING:
            pass
        case _:
            raise ValueError(f"the chain raises no request of the kind {kind.value}")

    if item.sender is None:
        return StepFailed("the item has no sender to reply to", for_him=True)
    received = item.received.astimezone(ZoneInfo(time_zone))
    question = _QUESTION.format(
        received=f"{received:%A} {received.isoformat()}", zone=time_zone
    )
    email = (
        f"From: {item.sender}\nTo: {', '.join(item.to)}\nCc: {', '.join(item.cc)}\n"
        f"Subject: {item.subject}\n\n{item.text}"
    )
    inputs = Inputs(
        question=f"{question}\n\n{_time_line(wording, proposal, time_zone)}",
        given=(
            FromOthers(email),
            *(HisWords(words) for words in (*hard_in_words, *soft_in_words)),
        ),
        answers=(),
        items=(item.item,),
    )
    answer = judgement.read(ANSWER_STEP, inputs, _SCHEMA)
    if answer == NO_ANSWER:
        return StepFailed("no reply was drafted")
    if answer == REFUSED:
        return StepFailed(WHY_REFUSED, for_him=True)
    if isinstance(answer, str):
        return StepFailed("the drafted reply does not fill its schema", for_him=True)
    read = read_parts(answer.get("parts"))
    if read is None:
        return StepFailed("the drafted reply is not text and marked places", for_him=True)
    subject = item.subject
    if not subject.casefold().startswith("re:"):
        subject = f"Re: {subject}"
    text, places = read
    return ReplyAnswer(to=(item.sender,), subject=subject, text=text, places=places)


def _respond(
    proposal: RequestProposal, clashes: tuple[ShownClash, ...]
) -> InvitationAnswer | StepFailed:
    """Extension 8a and preferences spec R-80 for the decline; where a clash is shown and no hard
    preference rules the time out, he chooses on the prompt."""
    if proposal.none_kept:
        return InvitationAnswer("decline")
    times = proposal.kept if proposal.proposed is None else (proposal.proposed,)
    if not times:
        return StepFailed("the invitation gives no time to judge", for_him=True)
    free = any(not _clashes(time, clashes) for time in times)
    return InvitationAnswer("accept" if free else "tentativelyAccept")


def _clashes(time: Window, clashes: tuple[ShownClash, ...]) -> bool:
    start, end = time
    return any(clash.start < end and start < clash.end for clash in clashes)


def _time_line(wording: RequestWording, proposal: RequestProposal, time_zone: str) -> str:
    """What the reply says of the time. A single time the item sets has nothing proposed (step 8),
    and is the chosen one unless a hard preference rules it out."""
    if proposal.none_kept:
        return "Decline the meeting, giving no reason."
    chosen = proposal.proposed
    if chosen is None and not wording.open_within and len(wording.named) == 1 and proposal.kept:
        chosen = proposal.kept[0]
    if chosen is None:
        return "No time is chosen: leave a marked place for the time."
    zone = ZoneInfo(time_zone)
    start, end = (moment.astimezone(zone) for moment in chosen)
    until = f"{end:%H:%M}" if end.date() == start.date() else _day_and_time(end)
    return f"The chosen time is {_day_and_time(start)} to {until} ({time_zone}). Name it."


def _day_and_time(moment: datetime) -> str:
    # `%-d` is not read on Windows.
    return f"{moment:%A} {moment.day} {moment:%B %Y, %H:%M}"


def read_parts(listed: object) -> tuple[str, tuple[Place, ...]] | None:
    """The reply's parts joined into its text, each marked place held at its offset in the text with
    no width (`prepared.Place`); or None where any part is neither text nor a marked place that says
    what goes there, as `judgement` checks no nested value."""
    if not isinstance(listed, list) or not listed:
        return None
    joined = ""
    places: list[Place] = []
    for each in cast(list[object], listed):
        if not isinstance(each, dict):
            return None
        part = cast(dict[str, object], each)
        text, place = part.get("text"), part.get("place")
        if len(part) == 1 and isinstance(text, str):
            joined += text
        elif len(part) == 1 and isinstance(place, str) and place.strip():
            places.append(Place(len(joined), len(joined), place.strip()))
        else:
            return None
    return joined, tuple(places)
