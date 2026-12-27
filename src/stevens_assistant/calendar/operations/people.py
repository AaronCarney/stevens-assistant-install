"""`find_request_people` (Stevens project, `docs/design/chains/check-scheduling-request.md`,
step 3)."""

from __future__ import annotations

from stevens_assistant.calendar.operations.scheduling import RequestItem


def find_request_people(
    item: RequestItem, his_address: str, named_by_him: tuple[str, ...] = ()
) -> tuple[str, ...]:
    """The people a scheduling request is with (R-185): the item's sender, its To and Cc
    recipients, then `named_by_him`, the addresses of anyone he names, which the caller resolves.

    Each address comes once, compared without case, in the first spelling met, and `his_address`
    is left out. `item.text` is not read: anyone can write an address there to have the product
    send to it (R-185).
    """
    sender = () if item.sender is None else (item.sender,)
    once: dict[str, str] = {}
    for address in (*sender, *item.to, *item.cc, *named_by_him):
        once.setdefault(address.casefold(), address)
    once.pop(his_address.casefold(), None)
    return tuple(once.values())
