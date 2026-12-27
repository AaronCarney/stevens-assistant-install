"""Which work is in the first pass (Stevens project, `docs/areas/assistant/PRD.md`, C-25;
`docs/design/chains/set-up-product.md`, extension 2a).

The first pass is the product's first work through what his account already holds. Setup's first
pass lasts from the start of setup until setup has read every source whole. This module is told of
both by its callers and imports no chain.

A first request of a kind across his whole account, a request or a setting stored to reach items
already on it (settings R-99), is in the first pass until its run ends. The caller names the kind
and says which work is across the whole account.

The first pass runs on normal working's values, and no named value is added for it (2a). Its values
are read from `FIRST_PASS_VALUES` alone, so that a later value of its own changes that place only.
"""

from __future__ import annotations

from typing import Protocol

from stevens_assistant.settings.first_defaults import load_named_values
from stevens_assistant.settings.records import NamedValueType, SourceKind
from stevens_assistant.settings.store import SettingsStore, UnknownSetting


FIRST_PASS_VALUES: dict[str, NamedValueType] = {}
"""The first pass's own values by named value ID. It is empty, so that each equals normal
working's."""


class FirstPassRecord(Protocol):
    """The facts about the first pass that are kept across a restart."""

    def setup_started(self) -> bool: ...

    def record_setup_started(self) -> None: ...

    def setup_read_whole(self) -> bool: ...

    def record_setup_read_whole(self) -> None: ...

    def first_run_ended(self, kind: str) -> bool: ...

    def record_first_run_ended(self, kind: str) -> None: ...


class FirstPass:
    """Tells first-pass work apart from normal working, from the facts its record keeps."""

    def __init__(self, record: FirstPassRecord) -> None:
        self._record = record

    def setup_started(self) -> None:
        """Begins setup's first pass; the record keeps it across a restart."""
        self._record.record_setup_started()

    def setup_read_whole(self) -> None:
        """Ends setup's first pass, once setup has read every source whole (2a)."""
        self._record.record_setup_read_whole()

    def setup_in_first_pass(self) -> bool:
        """Whether setup has started and has not yet read every source whole."""
        return self._record.setup_started() and not self._record.setup_read_whole()

    def request_in_first_pass(self, kind: str) -> bool:
        """Whether a run of this kind across his whole account, starting now, is in the first pass.
        The caller asks once, as the run starts, and keeps the answer until the run ends."""
        return not self._record.first_run_ended(kind)

    def request_ended(self, kind: str) -> None:
        """Marks that a run of this kind across his whole account has ended, so that a later one is
        normal working. The caller calls it only for a run that worked through the whole account:
        a run cut off by a failure, a cancel or a limit leaves the backlog, so the next run of the
        kind is still the first pass (C-25, "once it is done")."""
        self._record.record_first_run_ended(kind)


def value_for(store: SettingsStore, value_id: str, *, first_pass: bool) -> NamedValueType:
    """The named value a piece of work runs on. A value he set himself holds for all work, since
    the first pass's values are defaults and an update never changes what he set (R-165). Otherwise
    first-pass work takes its value in `FIRST_PASS_VALUES` where it has one, and all other work
    normal working's: the store's, or the first default where the store holds none."""
    try:
        stored = store.named(value_id)
    except UnknownSetting:
        stored = None
    if stored is not None and stored.source.kind is SourceKind.HIM:
        return stored.value
    if first_pass and value_id in FIRST_PASS_VALUES:
        return FIRST_PASS_VALUES[value_id]
    if stored is not None:
        return stored.value
    for default in load_named_values():
        if default.id == value_id:
            return default.value
    raise UnknownSetting(value_id)
