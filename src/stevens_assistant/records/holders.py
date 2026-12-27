"""Which person holds an address on an item, as SQL every read and the linking share (lookups
R-73). It imports nothing, so that `tags`, which may reach only the store, can read the holder."""


def people_time(item: str) -> str:
    """A subquery, given the SQL of an item's ID, for the time of the item's first happening that
    names people, or NULL where none does. An item's people are read at that time, for linking,
    lookups, counts and answers alike, so that each address on any of its happenings has one holder
    for the item (meta's ruling in its review of 623284d, item 2)."""
    return (
        f"(SELECT pf.time FROM happenings pf WHERE pf.item = {item}"
        " AND EXISTS (SELECT 1 FROM happening_people pp WHERE pp.happening = pf.id)"
        " ORDER BY pf.time, pf.id LIMIT 1)"
    )


def holder_at(kind: str, address: str, time: str) -> str:
    """A subquery, given the SQL of an address's kind, its text and a time, for the `addresses` row
    that holds the address then, letter case set aside, or NULL where none does. At any time an
    address has one holder, for linking, lookups, counts and answers alike: the earliest span
    covering the time whose card stands then, and only where no card stands, the earliest span
    (meta's ruling in its review of 1f49c7a). A span covers from its start, or from any time where
    it is the address's first, since the record knows of nobody who held it earlier (as
    `lookups.widen_people` reads it), up to its end. A card stands at a time where its latest
    happening by then is not its removal."""
    return (
        f"(SELECT ho.id FROM addresses ho WHERE ho.kind = {kind}"
        f" AND ho.address = {address} COLLATE NOCASE AND (ho.until IS NULL OR {time} < ho.until)"
        f" AND (ho.since <= {time} OR NOT EXISTS (SELECT 1 FROM addresses hb"
        " WHERE hb.kind = ho.kind AND hb.address = ho.address COLLATE NOCASE"
        " AND hb.since < ho.since))"
        " ORDER BY NOT EXISTS (SELECT 1 FROM items hc WHERE hc.person = ho.person"
        " AND (SELECT hr.happened FROM happenings hr WHERE hr.item = hc.id"
        f" AND hr.time <= {time} ORDER BY hr.time DESC, hr.id DESC LIMIT 1) <> 'removed'),"
        " ho.since, ho.id LIMIT 1)"
    )


HOLDER = f"coalesce({holder_at('a.kind', 'a.address', people_time('h.item'))}, a.id)"
"""The `addresses` row that holds the address `a` of a link `p` of the happening `h` at the item's
people time (`people_time`): the person on the happening, for a lookup, a count, an
answer, the dashboard's sender and the unverified check alike (lookups R-73; meta's review of
623284d, items 2 and 3). It is not always the linked span, since a link is not changed where a card
happening recorded late changes which card stands. Linking gives every link a span that covers the
item's people time, and every link of an address is linked again when any of its spans starts or
ends and when a fold moves its item's people time (meta's review of R-73 round 4, A). The linked
span stands in only where no span covers that time, which those steps leave to a link written
before them, in a store made before round 5 of R-73."""
