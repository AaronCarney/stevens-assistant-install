"""The mail operations (Stevens project, `docs/areas/assistant/areas/mail/design/mail.md`): each joins
primitives for work that takes more than one."""

from __future__ import annotations

from collections.abc import Sequence

from stevens_assistant.calls import Asker, Message
from stevens_assistant.gate import Waiting
from stevens_assistant.mail.primitives import (
    AddCategory,
    ListCategories,
    ListRules,
    RuleChange,
    Submit,
    categories_call,
    category_list,
    inbox_rules,
    message_send,
)
from stevens_assistant.writes import Result


def draft_then_send(
    submit: Submit, message: Message, asked_by: Asker, *, prepared: int | None = None
) -> Result:
    """Puts `message` in his Drafts and sends that draft, once he approves the send. `prepared` is
    the number of the prepared entry the send carries out. It is Mail 42's `message_send`, whose
    draft is made through `api` with an immutable ID and the product's mark, so that the same
    request repeated after the send went is already done, as for every send."""
    return message_send(submit, message, asked_by, prepared=prepared)


def put_new_category(
    submit: Submit,
    message: str,
    name: str,
    held: Sequence[str],
    asked_by: Asker,
    *,
    colour: str,
) -> Result:
    """Puts on `message` the category `name`, first adding it to his list in `colour` where the list
    lacks it (sorting R-356). `held` is every category the message holds now, because the whole list
    is sent. A name his list spells in another case is put as the list spells it. Where the add
    fails or waits for him, the message is not changed."""
    listed = category_list(submit, ListCategories(), asked_by)
    spelled = {category.name.casefold(): category.name for category in listed}
    put = spelled.get(name.casefold(), name)
    held_already = put.casefold() in (other.casefold() for other in held)
    # Built before the add, so that a message or a name it refuses leaves his list as it is.
    mark = categories_call(message, held if held_already else (*held, put), asked_by)
    if name.casefold() not in spelled:
        added = category_list(submit, AddCategory(name, colour), asked_by)
        if isinstance(added, Waiting):
            return added
    return submit(mark)


def change_rules(submit: Submit, change: RuleChange, asked_by: Asker) -> Result:
    """Lists his inbox rules and then makes `change`, which waits for his approval. The list plans
    the change's reads before it, carried in `Call.before`: the rule list, his profile and each
    folder the rule names as it is or will be (inbox rules design, Order of steps, `change_rules`).
    `submit` makes those reads again each time it takes the call, and the prompt and the effect are
    built from its answers, not from this list, so that he is shown his rules and their order as
    they are and as they will be (sorting R-363; many-items R-97 and R-210). Where the list cannot
    be read, nothing is changed. The rule's ID is not checked here: a change whose rule `submit`'s
    list does not hold gets no prompt and is not made."""
    listed = inbox_rules(submit, ListRules(), asked_by)
    return inbox_rules(submit, change, asked_by, listed=listed)
