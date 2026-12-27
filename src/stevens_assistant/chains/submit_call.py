"""`submit_call`, the sub-chain every step that names a primitive runs (Stevens project,
`docs/design/chains/submit-call.md`)."""

from __future__ import annotations

from collections.abc import Callable

from stevens_assistant.calls import Call
from stevens_assistant.chains import Branch, Case, Chain, Step
from stevens_assistant.gate import Waiting
from stevens_assistant.writes import AlreadyDone, Barred, Done, Result


def submit_call[Answer: Result | Barred](submit: Callable[[Call], Answer]) -> Chain[Call, Answer]:
    """`submit` is `writes.submit`. The order inside it is not drawn as steps, because the gate finds an
    approval and marks it in use in one transaction (project R-127). A message the send check bars
    is answered `Barred`, recorded as not done, with no call made and no prompt (unasked-work
    R-206), which only a call submitted with its action can be: so a caller whose `submit` gives
    no action gets a chain that answers `Result` alone."""
    hand_over = Step("submit_to_writes", "submit the call through writes", submit)
    answer = Branch(
        "submit_answer",
        "what did writes answer?",
        (
            _case("done", Done, "return_done", "return what the call answered"),
            _case(
                "done before",
                AlreadyDone,
                "return_already_done",
                "return the entry of the work done before",
            ),
            _case(
                "held for his approval",
                Waiting,
                "return_waiting",
                "return the number of the open prompt",
            ),
            _case(
                "barred",
                Barred,
                "return_barred",
                "return the barred message, recorded as not done",
            ),
        ),
    )
    return Chain("submit_call", hand_over, {hand_over: answer})


def _case(name: str, answer: type[Result | Barred], step: str, text: str) -> Case:
    def is_it(result: Result | Barred) -> bool:
        return isinstance(result, answer)

    def as_it_is(result: Result | Barred) -> Result | Barred:
        return result

    return Case(name, is_it, Step(step, text, as_it_is))
