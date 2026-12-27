"""The schema of the records store (Stevens project, `docs/areas/records/design/records-store.md`,
Data): every statement that makes a new store.

Shared details are stored once (records CH-16). No column takes an item's body, any part of it or an
attachment's content (records CH-14), or a secret's value (records R-62). Times are ISO 8601 text in
UTC, so that they sort as text.
"""

SCHEMA_VERSION = 5
"""The records schema's version, which `open_store` marks a new store with and checks an existing
one against. Raised with each change to `SCHEMA` (`tests/store/test_schema_versions.py`): main
raised it from 1 for the setting changes' columns and, apart, to 2 for `work_items`, the store that
holds both being 3; 4 adds items' `marked` and `flood`, and `flood_counts` (E6.5); 5 adds work's `destination` and
`happenings_by_work` (records R-66, R-161). Before 0.1.0 a
store made at an older version is refused at open and deleted first, since no upgrade is written
(`docs/design/store-engine.md`, "Schema versions and upgrades")."""

WORK_ITEMS = """CREATE TABLE work_items (
        item TEXT NOT NULL,
        work INTEGER NOT NULL REFERENCES work (number),
        PRIMARY KEY (item, work)
    ) STRICT, WITHOUT ROWID"""
"""Each item ID a work entry's `items` holds, one row each, so that an item's work is found by its
key rather than by reading every entry's JSON (lane-a's note of 2026-12-22 20:20, the triage join's
take-up). `Records.add_judgement` and `Records.finish_work` write it in the transaction that writes
`items`. It came with main's `SCHEMA_VERSION` 2 (3 with lane-d's), so a store made before it is refused by its version."""

SCHEMA = (
    # The product's work, each request, call and refusal (records R-101, R-102, R-109, R-145).
    # `preference` is the stated preference, by ID and version, that a case reached (preferences
    # design, Data). `subject` is the person's ID or the item's identity that work done in the
    # records alone concerns, such as a tag put on a person, and `reversed_by` the number of the
    # later entry that reversed this one, written in the reversal's transaction (records store
    # design, Data; dashboard screen design, "The history view"). `decides` is 1 for a judgement whose
    # answer is a value of its step's fixed set and 0 for a model run that filled a schema, which
    # reports do not count as a model's decision (reports R-236, R-237).
    # `fields` is, for a setting's write,
    # each item field its conditions read with its hash (writes design, "Pieces", the check against
    # the same write; C-24). It has no migration, as the columns before it had none: no store made
    # before this phase must survive, because the store is built fresh. `destination` is, for a move,
    # the folder the move's answer put the message in, so that the take-in names the move only where
    # it found the message in that folder (records R-161 under immutable IDs, R-66).
    """CREATE TABLE work (
        number INTEGER PRIMARY KEY AUTOINCREMENT,
        time TEXT NOT NULL,
        action TEXT NOT NULL,
        approved_by TEXT NOT NULL,
        row TEXT,
        key TEXT,
        request TEXT,
        session TEXT,
        secret TEXT,
        outcome TEXT,
        finished TEXT,
        items TEXT NOT NULL DEFAULT '[]',
        why TEXT,
        step TEXT,
        model TEXT,
        answer TEXT,
        cost REAL,
        decides INTEGER,
        preference TEXT,
        subject TEXT,
        reversed_by INTEGER REFERENCES work (number),
        fields TEXT,
        destination TEXT
    ) STRICT""",
    "CREATE INDEX work_by_key ON work (key)",
    WORK_ITEMS,
    # His answers to prompts (records R-101). `choice` is the approving choice he tapped, by its
    # label, and `choice_place` by its place among the prompt's choices, since two may share a label
    # (project R-124).
    """CREATE TABLE approvals (
        number INTEGER PRIMARY KEY AUTOINCREMENT,
        time TEXT NOT NULL,
        approved INTEGER NOT NULL,
        shown TEXT NOT NULL,
        digests TEXT NOT NULL,
        heads_up TEXT NOT NULL,
        lapses TEXT,
        choice TEXT,
        choice_place INTEGER
    ) STRICT""",
    # Each distinct subject, folder name, place and category, stored once (records CH-16).
    """CREATE TABLE strings (
        id INTEGER PRIMARY KEY,
        value TEXT NOT NULL UNIQUE
    ) STRICT""",
    # Text matching on those strings (records CH-16, R-72). It keeps no copy of them, so the three
    # triggers below keep it in step with the table.
    """CREATE VIRTUAL TABLE strings_search USING fts5 (
        value, content='strings', content_rowid='id'
    )""",
    """CREATE TRIGGER strings_added AFTER INSERT ON strings BEGIN
        INSERT INTO strings_search (rowid, value) VALUES (new.id, new.value);
    END""",
    """CREATE TRIGGER strings_removed AFTER DELETE ON strings BEGIN
        INSERT INTO strings_search (strings_search, rowid, value)
        VALUES ('delete', old.id, old.value);
    END""",
    """CREATE TRIGGER strings_changed AFTER UPDATE ON strings BEGIN
        INSERT INTO strings_search (strings_search, rowid, value)
        VALUES ('delete', old.id, old.value);
        INSERT INTO strings_search (rowid, value) VALUES (new.id, new.value);
    END""",
    # One row for each person (records R-72). Every detail on them is in `person_details`.
    """CREATE TABLE people (
        id INTEGER PRIMARY KEY
    ) STRICT""",
    # One row for each time span in which a person held an email address or phone number, so that an
    # address that passes to someone else has a row for each holder (records R-73). `until` is empty
    # while the person still holds it.
    """CREATE TABLE addresses (
        id INTEGER PRIMARY KEY,
        person INTEGER NOT NULL REFERENCES people (id),
        kind TEXT NOT NULL CHECK (kind IN ('email', 'phone')),
        address TEXT NOT NULL,
        since TEXT NOT NULL,
        until TEXT CHECK (until >= since)
    ) STRICT""",
    # Each detail on a person, such as a firm or a tag, with its source and the span it held for, so
    # that a lookup sees the details as they stood at a happening (records R-72).
    """CREATE TABLE person_details (
        id INTEGER PRIMARY KEY,
        person INTEGER NOT NULL REFERENCES people (id),
        detail TEXT NOT NULL,
        value INTEGER NOT NULL REFERENCES strings (id),
        source TEXT NOT NULL,
        since TEXT NOT NULL,
        until TEXT CHECK (until >= since)
    ) STRICT""",
    # One row for each item (records R-66, R-67). `identity` is what `docs/design/writes.md` names
    # for the kind, such as Graph's immutable ID, and `identity_type` says which of them it is: only
    # the names `records` defines, `IMMUTABLE_ID` for a message, event or contact.
    # `location` is the folder or place the item is in now. An occurrence of a recurring event is an
    # item of its own, so that it is counted on its own (records R-74): `series` is the recurring
    # event's item, and `occurrence_start` the start the series first gave it where the read gives
    # that, else the start it had when first recorded, since Graph's calendar-view delta gives no
    # `originalStart` (T76; records-store.md, "Occurrences"). `unverified` says the item's sender
    # was not verified (arrivals R-91, R-121), and `marked` that the item is marked so wherever it is
    # shown (R-120): mail from inside his organisation is unverified but not marked. Neither is ever
    # cleared. A store made before `marked` is deleted, not upgraded (records store decisions,
    # 2026-12-22, "How the schema changes before 0.1.0"); its rows would take `marked = unverified`.
    # `flood` marks a flood's item, which no model reads in unasked work, so that it is still known
    # as one when it is taken up again (unasked-work R-198, R-199; new_mail extension 6a). It is
    # never cleared either.
    # `person` is, for a contact, the person whose addresses the contact lists (lookups R-73), and
    # is empty for any other item and for a contact that has never listed one.
    """CREATE TABLE items (
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL,
        identity_type TEXT NOT NULL,
        identity TEXT NOT NULL,
        location INTEGER REFERENCES strings (id),
        series INTEGER REFERENCES items (id),
        occurrence_start TEXT CHECK (occurrence_start IS NULL OR series IS NOT NULL),
        unverified INTEGER NOT NULL DEFAULT 0 CHECK (unverified IN (0, 1)),
        person INTEGER REFERENCES people (id),
        marked INTEGER NOT NULL DEFAULT 0 CHECK (marked IN (0, 1) AND marked <= unverified),
        flood INTEGER NOT NULL DEFAULT 0 CHECK (flood IN (0, 1))
    ) STRICT""",
    # Occurrences that share an identity, such as an iCalUId, are told apart by their starts. An
    # identity type in `happenings.ONE_ITEM_EACH`, such as a Graph ID, names one item, so an item of
    # that type is found by its identity alone (the first made, where a store made two before).
    """CREATE UNIQUE INDEX items_by_identity
        ON items (kind, identity_type, identity, ifnull(occurrence_start, ''))""",
    # One row for each time an item arrives or is sent, created, changed, removed or moved, by
    # anyone (records R-66, R-71). `time` is when it happened or, with `time_found` set, when the
    # product first found it. `work` is the entry that took the product's own action (records
    # R-108, R-161).
    """CREATE TABLE happenings (
        id INTEGER PRIMARY KEY,
        item INTEGER NOT NULL REFERENCES items (id),
        happened TEXT NOT NULL
            CHECK (happened IN ('arrived', 'sent', 'created', 'changed', 'removed', 'moved')),
        time TEXT NOT NULL,
        time_found INTEGER NOT NULL DEFAULT 0 CHECK (time_found IN (0, 1)),
        source TEXT NOT NULL,
        work INTEGER REFERENCES work (number)
    ) STRICT""",
    # Only the fields a happening changed, so that an item's details at any time are its earlier
    # happenings read in order (records R-67). A field holds a string or a small value, or neither
    # where the change emptied it. A field with several values, such as categories, has a row for
    # each, numbered by `position`.
    """CREATE TABLE happening_fields (
        happening INTEGER NOT NULL REFERENCES happenings (id),
        field TEXT NOT NULL,
        position INTEGER NOT NULL DEFAULT 0,
        string INTEGER REFERENCES strings (id),
        value TEXT,
        PRIMARY KEY (happening, field, position),
        CHECK (string IS NULL OR value IS NULL)
    ) STRICT""",
    # The people a happening concerns, the address each used and the part each had (records R-67).
    # The second foreign key holds the address to be that person's.
    """CREATE TABLE happening_people (
        happening INTEGER NOT NULL REFERENCES happenings (id),
        person INTEGER NOT NULL REFERENCES people (id),
        address INTEGER NOT NULL REFERENCES addresses (id),
        part TEXT NOT NULL CHECK (part IN ('sender', 'recipient', 'organiser', 'attendee')),
        PRIMARY KEY (happening, address, part),
        FOREIGN KEY (address, person) REFERENCES addresses (id, person)
    ) STRICT""",
    """CREATE UNIQUE INDEX addresses_by_holder ON addresses (id, person)""",
    # Each first default and each change of a setting, a part or a named value (records R-102,
    # R-110). `version` is the setting's version the change made, so that work entries naming a
    # version can be matched to it (records R-101, R-112). `old_value` is empty for a first default
    # and `new_value` for a part whose end is reached. `approval` is the entry that confirmed the
    # change, where there was one.
    """CREATE TABLE setting_changes (
        id INTEGER PRIMARY KEY,
        target TEXT NOT NULL CHECK (target IN ('setting', 'part', 'named value')),
        setting TEXT NOT NULL,
        part TEXT CHECK ((part IS NOT NULL) = (target = 'part')),
        version INTEGER NOT NULL,
        old_value TEXT,
        new_value TEXT,
        took_effect TEXT NOT NULL,
        route TEXT NOT NULL,
        approval INTEGER REFERENCES approvals (number),
        work INTEGER NOT NULL REFERENCES work (number)
    ) STRICT""",
    # Each source's first-reached date for each kind of item it gives, from which an answer says
    # that the record holds the time before it only as far as the source still held it then
    # (lookups R-75).
    """CREATE TABLE coverage (
        source TEXT NOT NULL,
        kind TEXT NOT NULL,
        first_reached TEXT NOT NULL,
        PRIMARY KEY (source, kind)
    ) STRICT""",
    # Each span of a source's items the record has not yet taken in or could not, so that an answer
    # covering it says so rather than reading his account (lookups R-75).
    """CREATE TABLE coverage_gaps (
        id INTEGER PRIMARY KEY,
        source TEXT NOT NULL,
        kind TEXT NOT NULL,
        since TEXT NOT NULL,
        until TEXT NOT NULL CHECK (until >= since),
        why TEXT NOT NULL CHECK (why IN ('not yet taken in', 'could not be taken in'))
    ) STRICT""",
    # One row for each reader of changes: the reader's name, which says whose mark it is and over
    # what folder or list, the delta link or token Graph returned to it and the time it was kept
    # (mail spec R-316, R-317). A mark holds no content (records CH-14).
    """CREATE TABLE reader_marks (
        reader TEXT PRIMARY KEY,
        mark TEXT NOT NULL,
        time TEXT NOT NULL
    ) STRICT""",
    # Each item a run, or work on one item outside a run, left for him, numbered in the order it was
    # marked (assistant FR-77; group-runs design, Data). `run_id` is empty outside a run. How the
    # item is shown is `ItemShown`'s typed fields: its kind, its title through `strings`, its date or
    # start, and a message's sender as a person and the address they used, both empty where it has
    # none, so none holds content beyond the title and sender (records CH-14, CH-16). `reason` is one
    # of `LeftForHimReason`'s values, `setting_id` is empty for a run of his own request,
    # `emergency` is whether the item's alert is an emergency (unasked-work FR-89), `alert_due` is
    # whether an alert was due when it was left, which a later sweep reads in place of the setting's
    # alert field, and `alerted` is when its alert went, empty until then. An alert is due, and an
    # emergency kept, only for a setting's work: a row with no setting has neither.
    """CREATE TABLE left_for_him (
        number INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id TEXT NOT NULL,
        item INTEGER NOT NULL REFERENCES items (id),
        kind TEXT NOT NULL CHECK (kind IN ('message', 'event')),
        title INTEGER NOT NULL REFERENCES strings (id),
        shown_when TEXT NOT NULL,
        sender INTEGER REFERENCES people (id),
        sender_address INTEGER,
        reason TEXT NOT NULL,
        time TEXT NOT NULL,
        setting_id TEXT,
        alerted TEXT,
        emergency INTEGER NOT NULL CHECK (emergency IN (0, 1)),
        alert_due INTEGER NOT NULL CHECK (alert_due IN (0, 1)),
        CHECK ((sender IS NULL) = (sender_address IS NULL)),
        CHECK (setting_id IS NOT NULL OR (emergency = 0 AND alert_due = 0)),
        FOREIGN KEY (sender_address, sender) REFERENCES addresses (id, person)
    ) STRICT""",
    # A run leaves an item once; work outside a run has no run to hold it to (reports R-239).
    """CREATE UNIQUE INDEX left_for_him_once_in_a_run
        ON left_for_him (run_id, item) WHERE run_id <> ''""",
    # The kind `move_marketing_out_of_inbox` judged a message to be, one row per item, so that a
    # setting part's scope can name it (settings spec R-163; the chain, step 4): one of
    # `mail.operations.triage.MarketingKind`'s values, and when it was kept. A kind holds no content
    # (records CH-14).
    """CREATE TABLE marketing_kinds (
        item INTEGER PRIMARY KEY REFERENCES items (id),
        kind TEXT NOT NULL,
        time TEXT NOT NULL
    ) STRICT""",
    # A send's sent copy, read back after the send: its internetMessageId, the SHA-256 of its body,
    # of its text and of the text submitted, and when it was read; one row per send's work entry
    # (records R-108; sends design, step 4). A hash holds no content (records CH-14).
    """CREATE TABLE sent_copies (
        work INTEGER PRIMARY KEY REFERENCES work (number),
        internet_message_id TEXT NOT NULL,
        message_hash TEXT NOT NULL,
        text_hash TEXT NOT NULL,
        submitted_hash TEXT NOT NULL,
        read TEXT NOT NULL,
        mark TEXT
    ) STRICT""",
    # A send whose sent copy was not found after the bounded reads, with a reason in fixed words
    # and when the last read was made. A send has a row here or in `sent_copies`, never both.
    """CREATE TABLE missing_sent_copies (
        work INTEGER PRIMARY KEY REFERENCES work (number),
        reason TEXT NOT NULL,
        read TEXT NOT NULL
    ) STRICT""",
    # A read of a sent copy still to be made, kept across a restart: the draft's immutable ID, when
    # it is due and the submitted text's SHA-256. Recording the copy or its absence deletes the row.
    """CREATE TABLE pending_sent_copies (
        work INTEGER PRIMARY KEY REFERENCES work (number),
        item TEXT NOT NULL,
        due TEXT NOT NULL,
        submitted_hash TEXT NOT NULL
    ) STRICT""",
    # One row each time unasked work leaves an item, until it is taken up (records store design,
    # Data; `docs/design/chains/take-up-left-items.md`, step 2): the item, the reason, one of
    # `LeftReason`'s fixed words, what left it, a setting's ID or a chain's name, when it was left and
    # when it was taken up, empty while it is left. No item text is kept (records CH-14).
    """CREATE TABLE left_items (
        number INTEGER PRIMARY KEY AUTOINCREMENT,
        item INTEGER NOT NULL REFERENCES items (id),
        reason TEXT NOT NULL,
        left_by TEXT NOT NULL,
        left_at TEXT NOT NULL,
        taken_up TEXT
    ) STRICT""",
    # One row for each set of contacts `find_duplicate_contacts` put to him (the chain, steps 4
    # and 5). `contacts` holds the set's ordinary Graph IDs as a sorted JSON list, and `lines` holds
    # as a JSON list those among them that the lines of its group name, in the lines' order. `run_id` is the ID of the
    # run that put the set, by which his answer finds it. `put` is when it was put. `answer`, one of
    # `ContactSetAnswer`'s fixed words, says how it left waiting, and `answered` says when. Both are
    # empty while it waits. No contact's details are kept (records CH-14).
    """CREATE TABLE contact_sets (
        number INTEGER PRIMARY KEY AUTOINCREMENT,
        contacts TEXT NOT NULL,
        lines TEXT NOT NULL,
        run_id TEXT NOT NULL UNIQUE,
        put TEXT NOT NULL,
        answer TEXT CHECK (answer IN ('approved', 'turned down', 'lapsed', 'failed')),
        answered TEXT,
        CHECK ((answer IS NULL) = (answered IS NULL))
    ) STRICT""",
    # One row for each item `new_mail` counted for the flood check: the address the item shows, as
    # `arrivals.is_flood` gives it, whether its sender was verified and its received time
    # (unasked-work R-198; arrivals design, The flood count). Rows older than the sixty minutes the
    # check reads are deleted as items are counted. An address is no content (records CH-14).
    # `kind` and `identity` name the item counted, where the count was made for one, so that an item
    # new_mail is started on again (`take_up_left_items`) is not counted twice; the Graph ID and
    # the immutable ID are one name space (`happenings.ONE_ITEM_EACH`), so no identity type is kept.
    """CREATE TABLE flood_counts (
        id INTEGER PRIMARY KEY,
        address TEXT NOT NULL,
        verified INTEGER NOT NULL CHECK (verified IN (0, 1)),
        time TEXT NOT NULL,
        kind TEXT,
        identity TEXT,
        CHECK ((kind IS NULL) = (identity IS NULL))
    ) STRICT""",
    "CREATE INDEX flood_counts_by_address ON flood_counts (address, verified, time)",
    # An item is counted once (unasked-work R-198). Counts made for no item hold NULLs, which SQLite
    # never takes as equal, so any number of them may be kept.
    "CREATE UNIQUE INDEX flood_counts_once_an_item ON flood_counts (kind, identity)",
    # At most one row per item is still left.
    "CREATE UNIQUE INDEX left_items_still_left ON left_items (item) WHERE taken_up IS NULL",
    # The week's comparison finds a sent message by its internetMessageId (weekly comparison design).
    "CREATE INDEX sent_copies_by_message ON sent_copies (internet_message_id)",
    # A history is read by item and time, and lookups and counts go by time (records CH-16, R-72,
    # R-74). By kind and time is served through the item: `items_by_identity` starts with the kind,
    # and each item's happenings are found by `happenings_by_item`.
    """CREATE INDEX happenings_by_item ON happenings (item, time)""",
    """CREATE INDEX happenings_by_time ON happenings (time)""",
    # The happening that names a work entry, so that `Records.move_work` names a move once.
    """CREATE INDEX happenings_by_work ON happenings (work) WHERE work IS NOT NULL""",
    # By person and time, with each happening's time read from `happenings` (records CH-16, R-73).
    """CREATE INDEX happening_people_by_person ON happening_people (person, happening)""",
    # An address's holder is found by its text and start (`holders.holder_at`), a card by its
    # person, and the links of a span when it moves or ends (meta's review of 623284d, item 4).
    """CREATE INDEX IF NOT EXISTS addresses_by_address ON addresses (kind, address COLLATE NOCASE, since)""",
    """CREATE INDEX IF NOT EXISTS items_by_person ON items (person)""",
    """CREATE INDEX IF NOT EXISTS happening_people_by_address ON happening_people (address)""",
    # A person's spans, where the tags check starts (`tags.RESTS_ON_UNVERIFIED`), and an item's
    # occurrences, which tell a series from an occurrence (`counts.SERIES_OWN`) (meta's review of
    # R-73 round 4, B and C).
    """CREATE INDEX IF NOT EXISTS addresses_by_person ON addresses (person, kind)""",
    """CREATE INDEX IF NOT EXISTS items_by_series ON items (series)""",
)
