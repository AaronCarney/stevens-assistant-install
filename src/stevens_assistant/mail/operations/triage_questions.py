"""The questions the two new mail chains ask a model (Stevens project,
`docs/design/chains/sort-by-need.md`, step 3, `judge_need_from_him`;
`docs/design/chains/move-marketing-out-of-inbox.md`, step 3, `judge_marketing_kind`; E4.2 outcomes 2
and 6). Each question says what each answer means in plain words, so that the model reads the set
as a careful assistant to a busy professional would (unasked-work R-54 and R-55; assistant R-419).

`judgement.ask` adds "other" to each set and reads anything outside it as "other", which leaves the
item for him (assistant FR-77). Their evals are `evals/sort_by_need/` and
`evals/move_marketing_out_of_inbox/`.
"""

from __future__ import annotations

from stevens_assistant.judgement import FromOthers, Inputs
from stevens_assistant.mail.operations.triage import MARKETING_ANSWERS, Need, NewMessage

__all__ = [
    "MARKETING_ANSWER_SET",
    "MARKETING_QUESTION",
    "NEED_ANSWERS",
    "NEED_QUESTION",
    "marketing_inputs",
    "message_text",
    "need_inputs",
]

NEED_ANSWERS: tuple[str, ...] = tuple(need.value for need in Need if need is not Need.OTHER)
"""The fixed set of `judge_need_from_him`: Need's values but "other", which `judgement.ask` adds."""

NEED_QUESTION = f"""\
You sort a new message in the mailbox of Stevens, a busy professional, by what it needs from him, \
as a careful assistant to him would. The answers mean:

- "{Need.REPLY.value}": the sender asks him something that only his written answer settles, such \
as a question put to him, a request for his view, for his availability or for a yes or no.
- "{Need.SOMETHING_ELSE.value}": the sender needs him to act other than by writing back, such as \
to sign a document, approve or decide something, pay an invoice, fill in a form or meet a deadline. \
A request to sign a document needs something else from him even where it asks for no reply, as a \
signing service's message usually does.
- "{Need.INFORMATION.value}": nothing is asked of him, such as an update, a notice that something \
is done, a receipt, a newsletter, or a copy sent to him while what it asks is asked of someone else.

Where a message asks both for his reply and for something else, answer "{Need.REPLY.value}". The \
To and Cc lines show whether he is addressed or only copied."""
"""The question `judge_need_from_him` sends. The reply value is kept apart from the second because
suggestions R-57 prepares suggestions only for a message that needs his reply."""

MARKETING_ANSWER_SET: tuple[str, ...] = tuple(MARKETING_ANSWERS)
"""The fixed set of `judge_marketing_kind`: every kind joined with each screen, and none."""

MARKETING_QUESTION = """\
You check whether a new message in the mailbox of Stevens, a busy professional, is of a kind his \
assistant moves out of his inbox without asking him, and if it is, whether it should be left for \
him instead. The kinds mean:

- "marketing": a message sent to many people to sell, promote or announce, such as an offer, a \
sale, product news, a company's newsletter, or an invitation to an event or a webinar.
- "a cold pitch": a message written to him, unasked, by someone with whom he has no dealings, to \
sell him a product or a service or to win a meeting or his business.
- "an automatic notification": a message a system sends with no person writing it, such as a \
confirmation of a registration, an order or a booking, a delivery update, a receipt, a reminder, \
an alert or an account notice.
- "none": any other message, such as one a person wrote to him about his work or his life, or a \
reply in a conversation he is part of.

Where the message is of one of the three kinds, add one of these two after the kind, joined by a \
comma, where it applies, and give the kind alone where neither does:

- "could be important": though it is of the kind, he may need to see it or act on it soon, such \
as a security alert on one of his accounts, an invoice, a payment that failed or falls due, a \
deadline, or a notice from a court, a bank, a tax office or another public office.
- "not quite within the work": it is not plainly of the kind, so moving it may not be what the \
work is for, such as the newsletter of a professional body he belongs to that carries news he may \
need, a message from a supplier he deals with that mixes an offer with news about his account, or \
a note from a person he knows sent through a mailing service."""
"""The question `judge_marketing_kind` sends: the kind and, as one more answer of the same judgement,
R-419's screen, so that the judgement stays one call (the judgement design, Interface)."""


def message_text(message: NewMessage) -> str:
    """The message as the model reads it: its addresses and its text, all written by others. No
    `Subject:` line: the subject reaches the model inside `text`, which `read_arrival` marks, so that
    no model is given it raw (E9.6 outcome 2; lane-a's triage join review, item 4)."""
    lines = [f"From: {message.sender or 'no sender given'}", f"To: {', '.join(message.to)}"]
    if message.cc:
        lines.append(f"Cc: {', '.join(message.cc)}")
    return "\n".join(lines) + "\n\n" + message.text


def need_inputs(message: NewMessage, mailbox: str) -> Inputs:
    """What `judge_need_from_him` gives `judgement.ask`. His address is added to the question, as it
    is not others' text, so that the model can tell whether he is addressed or only copied."""
    return Inputs(
        question=f"{NEED_QUESTION}\n\nHis address: {mailbox}",
        given=(FromOthers(message_text(message)),),
        answers=NEED_ANSWERS,
        items=(message.item,),
    )


def marketing_inputs(message: NewMessage) -> Inputs:
    """What `judge_marketing_kind` gives `judgement.ask`."""
    return Inputs(
        question=MARKETING_QUESTION,
        given=(FromOthers(message_text(message)),),
        answers=MARKETING_ANSWER_SET,
        items=(message.item,),
    )
