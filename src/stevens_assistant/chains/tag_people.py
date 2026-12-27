"""`tag_people`, which puts on each person a happening concerns each kind of tag he has asked for
(Stevens project, `docs/design/chains/tag-people.md`; settings R-163, R-180). `new_mail` and
`take_in_account` start it by name. It changes nothing on his account.

Step 1 is `settings.tags.find_tag_kinds` over the current `tagging-a-person` setting. Steps 2 to 4
are `records.tags.tag_people`, run for each person concerned. The level of step 2 is the level of the
part that names the kind, read in step 1, and not `decide_level`'s: `decide_level` judges an item's
work under its row, and a tag is judged on a person, whom no item stands for (E9.2 F24).

`existing_people_starter` is the setting's run over existing items: a version that reaches items
already on his account tags each person already in the records the same way, started by
`start_pending_runs` (meta's ruling of 2026-12-24 22:00 on lane-b's J4 finding)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from stevens_assistant.chains import Chain, Step
from stevens_assistant.records.tags import TAG_ROW, Level, TagKind
from stevens_assistant.settings.records import Reach, Setting
from stevens_assistant.settings.tags import find_tag_kinds

__all__ = ["NAME", "TAG_ROW", "TagHappening", "existing_people_starter", "tag_people"]

_log = logging.getLogger(__name__)

NAME = "tag_people"


@dataclass(frozen=True)
class TagHappening:
    """What starts the chain: the ID of the happening `record_happening` recorded."""

    happening: int


@dataclass(frozen=True)
class _Found:
    happening: int
    kinds: tuple[tuple[TagKind, Level], ...]


class TagRecords(Protocol):
    def tag_happening_people(
        self,
        happening: int,
        *,
        kinds: Sequence[TagKind],
        decide_level: Callable[[TagKind], Level],
        time: datetime,
    ) -> None: ...


def tag_people(
    read_setting: Callable[[], Setting],
    records: TagRecords,
    clock: Callable[[], datetime],
) -> Chain[TagHappening, None]:
    """`read_setting` gives the current `tagging-a-person` setting, read at each run so that a
    change he made since is applied."""

    def find(because: TagHappening) -> _Found:
        return _Found(because.happening, find_tag_kinds(read_setting()))

    def tag(found: _Found) -> None:
        if not found.kinds:
            return  # Extension 1a: no kind, nothing to do.
        levels: dict[int, Level] = {id(kind): level for kind, level in found.kinds}
        records.tag_happening_people(
            found.happening,
            kinds=tuple(kind for kind, _ in found.kinds),
            decide_level=lambda kind: levels[id(kind)],
            time=clock(),
        )

    find_step = Step("find_tag_kinds", "find the kinds of tag he has asked for", find)
    tag_step = Step(
        "tag_each_person", "tag each person the happening concerns with each kind", tag
    )
    return Chain(NAME, find_step, {find_step: tag_step})


class EveryPersonRecords(Protocol):
    def every_person(self) -> tuple[int, ...]: ...

    def tag_people(
        self,
        person_id: int,
        *,
        kinds: Sequence[TagKind],
        decide_level: Callable[[TagKind], Level],
        time: datetime,
    ) -> None: ...


class StartedRuns(Protocol):
    """The settings store's marks of the versions a run was started for
    (`put_categories_on_existing_events.StartedRuns`)."""

    def claim(self, setting_id: str, version: int) -> bool: ...

    def end_claim(self, setting_id: str, version: int) -> None: ...


def existing_people_starter(
    records: EveryPersonRecords,
    started: StartedRuns,
    clock: Callable[[], datetime],
    stopping: Callable[[], bool] = lambda: False,
) -> Callable[[Setting, int | None], None]:
    """The `StartRun` for `tagging-a-person`: where the version reaches existing items, tags each
    person already in the records with each kind the version names, at its part's level, as
    `tag_people` tags the people of a happening. The version is claimed first, so that it runs once
    though started again. Its claim is ended only once the run has gone through everyone. A run
    that fails, or that `stopping` (the core's stop) ends between people, leaves its claim open, as
    a kill does, so that the core's next start alerts him that it stopped partway; the people it
    did not reach are tagged as mail from them arrives. Nothing on his account changes."""

    def start(setting: Setting, entry: int | None) -> None:
        if setting.reach is not Reach.EXISTING_TOO:
            return
        kinds = find_tag_kinds(setting)
        if not kinds:
            return  # Extension 1a: no kind, nothing to do and nothing to claim.
        if not started.claim(setting.id, setting.version):
            return
        levels: dict[int, Level] = {id(kind): level for kind, level in kinds}
        only = tuple(kind for kind, _ in kinds)
        for person in records.every_person():
            if stopping():
                _log.warning("the run over existing people stopped partway with the core")
                return
            records.tag_people(
                person, kinds=only, decide_level=lambda kind: levels[id(kind)], time=clock()
            )
        try:
            started.end_claim(setting.id, setting.version)
        except Exception as error:
            # The next start then alerts him that it stopped partway, the safe side.
            _log.error("the run's end could not be kept: %s", type(error).__name__)

    return start
