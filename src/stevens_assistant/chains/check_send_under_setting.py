"""`check_send_under_setting`, which holds a message sent under a setting to the safety limits before
it reaches `submit_call` (Stevens project, `docs/design/chains/check-send-under-setting.md`;
unasked-work R-90, R-204 to R-206; deciding R-172, R-181, R-183; E6.4 outcomes 1 and 2).

`check_send_under_setting_limits` is `decide_level` (or `check_level`) on the send's action, whose
`Action.send` carries what the send check reads. `deciding` runs every check of the chain file's
steps 1 to 5 inside it, in the order its step 4 sets: the constraints that ask him at most (copied
text, R-181, R-172) first, and the bar of R-90, R-204 and R-205 last, only on a send still done
without asking. So the chain draws them as one step and does not run them twice. R-203's header,
step 6, is deferred to 0.2 with E6.4 outcome 3.

A message the level or a constraint puts to him goes to `submit_call` as one done without asking
does, with its action, so that the gate decides by the same action (`writes.submit(call,
action=...)`): `deciding` answers the gate's question the same way, so the gate asks him (extension
6b) or takes the setting's approval (step 7). A barred message never reaches the gate, so it opens
no prompt (extension 6a). A level that sends nothing, not done or left for him, is returned to the
caller, which carries it out as `decide_level`'s extensions set.

`Writes.bar` is the one place a barred send is recorded as not done (lane-h's security review,
fault 2): `bar_message` hands it what `deciding` barred here, and `writes.submit` calls it itself
where the gate, deciding again at the moment of the call, bars a send that passed here, as after a
change of his settings in between. The chain reports either to the run's report, and records
neither itself, so that no barred send is recorded twice.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from stevens_assistant.calls import Call
from stevens_assistant.chains import Branch, Case, Chain, Kind, Step
from stevens_assistant.deciding import Action, Decision, Outcome
from stevens_assistant.writes import Barred, Result

__all__ = ["Barred", "ReportBarred", "Send", "check_send_under_setting"]


@dataclass(frozen=True)
class Send:
    """The message's send: the action `deciding` judges and the call that makes it."""

    action: Action
    call: Call


type ReportBarred = Callable[[Barred], None]
"""`report_run` (E8.4): adds the barred message to the run's report among the items not done
(many-items FR-80). Until E8.4 builds it, a stand-in."""


@dataclass(frozen=True)
class _Decided:
    send: Send
    decision: Decision


def check_send_under_setting(
    decide: Callable[[Action], Decision],
    submit: Callable[[Send], Result | Barred],
    bar: Callable[[Send, Decision], Barred],
    report_run: ReportBarred,
) -> Chain[Send, Result | Barred | Decision]:
    """`decide` is `decide_level` run; `submit` the `submit_call` chain run on the send's call with
    `writes.submit(call, action=send.action)`; `bar` `Writes.bar` on the send's call."""

    def check(send: Send) -> _Decided:
        return _Decided(send, decide(send.action))

    def send_it(decided: _Decided) -> Result | Barred:
        return submit(decided.send)

    def bar_it(decided: _Decided) -> Barred:
        barred = bar(decided.send, decided.decision)
        report_run(barred)
        return barred

    def report_barred(barred: Barred) -> Barred:
        report_run(barred)
        return barred

    def as_answered(answer: Result) -> Result:
        return answer

    def unsent(decided: _Decided) -> Decision:
        return decided.decision

    def outcome_is(*outcomes: Outcome) -> Callable[[_Decided], bool]:
        return lambda decided: decided.decision.outcome in outcomes

    checking = Step(
        "check_send_under_setting_limits",
        "decide_level",
        check,
        Kind.SUB_CHAIN,
    )
    sending = Step("send_under_setting", "submit_call", send_it, Kind.SUB_CHAIN)
    barring = Step("bar_message", "bar the message and give it to the report", bar_it)
    returning = Step("return_unsent_level", "return the level, which sends nothing", unsent)
    reporting = Step(
        "report_gate_barred", "give the message writes barred to the report", report_barred
    )
    answering = Step("return_sent_answer", "return what submit_call answered", as_answered)
    limits_state = Branch(
        "limits_state",
        "all checks pass?",
        (
            Case("yes, or put to him", outcome_is(Outcome.DONE, Outcome.ASKS), sending),
            Case("barred", outcome_is(Outcome.BARRED), barring),
            Case("not done or left for him", outcome_is(Outcome.NOT_DONE, Outcome.LEFT_FOR_HIM),
                 returning),
        ),
    )
    sent_state = Branch(
        "sent_state",
        "did writes bar it?",
        (
            Case("barred at the gate", lambda answer: isinstance(answer, Barred), reporting),
            Case("no", lambda answer: not isinstance(answer, Barred), answering),
        ),
    )
    return Chain(
        "check_send_under_setting", checking, {checking: limits_state, sending: sent_state}
    )
