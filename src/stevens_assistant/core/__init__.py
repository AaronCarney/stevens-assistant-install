"""The core: the one long-running process that builds the stores, the gate, `writes`, the routes and
the edge once, runs `start_core`, and serves its pipe endpoints until it stops (Stevens project,
`docs/design/core.md`).

Its folder holds `core.toml`, `stores/`, `secrets/` and `sessions/`, and the programs' own state.
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
import tomllib
import uuid
from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, Protocol, cast

from starlette.routing import BaseRoute

from stevens_assistant import deciding
from stevens_assistant.arrivals import HiddenTextUnchecked, mark_from_others, visible_text
from stevens_assistant.calendar.operations.categories import (
    find_category_parts,
    skip_event_category,
)
from stevens_assistant.calendar.operations.check_scheduling_request import (
    LEFT_WORK,
    RAISED_WORK,
    SchedulingSteps,
    check_scheduling_request,
    scheduling_steps,
)
from stevens_assistant.calendar.operations.judging import JUDGE_STEP as SCHEDULING_JUDGEMENT
from stevens_assistant.calendar.operations.scheduling import RequestItem, RequestKind
from stevens_assistant.calendar.primitives.reads import (
    event_changes,
    read_event_by_immutable_id,
    see_range_by_immutable_id,
)
from stevens_assistant.calls import Asker, Call, Effect, Hidden
from stevens_assistant.chains import Chain, Step, run
from stevens_assistant.chains import Kind as ChainKind
from stevens_assistant.chains import leave_for_him as leaving
from stevens_assistant.chains.alert_him import Alert, Dropped, Sent, alert_him
from stevens_assistant.chains.alert_him import Settings as AlertSettings
from stevens_assistant.chains.draft_message import (
    Answered,
    AnsweredAs,
    Asked,
    Change,
    DraftParts,
    DraftSteps,
    Kept,
    Latest,
    MarkedSent,
    NotADraft,
    NotDrafted,
    NotSent,
    Order,
    PlacesOpen,
    Sends,
    SentWent,
    check_revisable,
    draft_message_parts,
    entry_gone,
    revising,
    sending,
)
from stevens_assistant.chains.draft_steps import revise_draft, write_draft
from stevens_assistant.chains.find_changes import CONTACTS_READER, TAKE_UP, NewMail, find_changes
from stevens_assistant.chains.important import run_cut_short_alert
from stevens_assistant.chains.new_mail import (
    FIRST_FLOOD_LIMIT,
    WORK,
    Arrived,
    MessageGone,
    NewMailSteps,
    new_mail,
)
from stevens_assistant.chains.put_categories_on_events import ROW as CATEGORIES_ROW
from stevens_assistant.chains.put_categories_on_events import (
    CategoryWork,
    EventHappened,
    Put,
    Skipped,
    put_categories_on_events,
    run_asker,
)
from stevens_assistant.chains.put_categories_on_events import shown as shown_event
from stevens_assistant.chains.put_categories_on_existing_events import existing_events_starter
from stevens_assistant.chains.tag_people import NAME as TAG_PEOPLE
from stevens_assistant.chains.tag_people import (
    TAG_ROW,
    TagHappening,
    existing_people_starter,
    tag_people,
)
from stevens_assistant.chains.offer_setting import NotOffered, offer_setting
from stevens_assistant.chains.read_arrival import read_arrival
from stevens_assistant.chains.runs import CALL_NOT_MADE, Run, RunEnd, RunKind, Runs, Stopped
from stevens_assistant.chains.take_in_account import take_in_account
from stevens_assistant.chains.take_in_account.calendar import from_change
from stevens_assistant.chains.take_in_account.types import (
    ChangeFound,
    CoreStart,
    FollowOn,
    FollowOns,
    ItemKind,
    Setup,
)
from stevens_assistant.chains.take_in_account.types import Source as IntakeSource
from stevens_assistant.chains.take_in_account.types import Reads as IntakeReads
from stevens_assistant.chains.guard_unasked_claude import WHY_REFUSED as STEP_REFUSED
from stevens_assistant.chains.guard_unasked_claude import (
    ClaudeStep,
    Guarded,
    Ran,
    guard_unasked_claude,
)
from stevens_assistant.chains.change_setting_on_dashboard import change_setting_on_dashboard
from stevens_assistant.chains.confirm_after_update import settings_update_step, update_answered
from stevens_assistant.chains.set_up_product import FirstRun, SetUp, set_up_product
from stevens_assistant.chains.start_core import SET_UP_ENDED, start_core
from stevens_assistant.chains.store_setting_change import (
    StartRun,
    record_ends_first,
    record_unrecorded,
    start_pending_runs,
    setting_answered,
    store_setting_change,
)
from stevens_assistant.chains.stop_alerts import Stop as AlertStop
from stevens_assistant.chains.stop_alerts import stop_alert
from stevens_assistant.chains.take_up_left_items import (
    NEW_MAIL,
    CheckCouldNotComplete,
    take_up_left_items,
)
from stevens_assistant.edge_dashboard.app import dashboard_app
from stevens_assistant.edge_dashboard.bodies import Bodies
from stevens_assistant.edge_dashboard.codes import Codes
from stevens_assistant.contacts.operations import changes_since, list_all_contacts
from stevens_assistant.contacts.primitives.reads import Contact
from stevens_assistant.edge_dashboard.contacts import Contact as ShownContact
from stevens_assistant.edge_dashboard.contacts import ContactsView, ListContacts
from stevens_assistant.edge_dashboard.history import HistoryView
from stevens_assistant.edge_dashboard.items import ReadFailed
from stevens_assistant.edge_dashboard.lookups import LookupsView
from stevens_assistant.edge_dashboard.named_change import NamedChange
from stevens_assistant.edge_dashboard.prepared import (
    PreparedView,
    Stamp,
    concerns_in,
    subjects_in,
)
from stevens_assistant.edge_dashboard.prompts import PromptsView
from stevens_assistant.edge_dashboard.reports import ReportsView
from stevens_assistant.edge_dashboard.secret import new_secret
from stevens_assistant.edge_dashboard.secrets import SavedNotRecorded, SecretEntry
from stevens_assistant.edge_dashboard.settings import SettingsView
from stevens_assistant.edge_dashboard.signins import SignInsView, Stopping
from stevens_assistant.edge_dashboard.server import Serving, serve as serve_dashboard
from stevens_assistant.edge_dashboard.terminal import Panel
from stevens_assistant.edge_dashboard.listen import Listen
from stevens_assistant.edge_mcp.chat_text import ChatText
from stevens_assistant.edge_mcp.pipes import Fields, Pipes, Refused, serve
from stevens_assistant.edge_mcp.news import SessionNews
from stevens_assistant.edge_mcp.prompts import Prompts
from stevens_assistant.edge_mcp.server import ToolServer
from stevens_assistant.edge_mcp.tools import (
    DraftNotMade,
    Drafting,
    KeptDraft,
    OfferMade,
    OfferRefused,
    SummariseMail,
    Tools,
    Unfilled,
)
from stevens_assistant.edge_triggers import KINDS, Kind, setting_kinds
from stevens_assistant.edge_triggers.changes import INTERVAL_VALUE, Polling
from stevens_assistant.edge_triggers.timers import LOOK_EVERY_SECONDS, RecordsLastRuns, Timers
from stevens_assistant.gate import Gate, Line, Shown, UnknownOutcome
from stevens_assistant.gate import Waiting as Held
from stevens_assistant.gate.words import WordMatcher
from stevens_assistant.judgement import MODELS, OTHER, REFUSED, Judgement
from stevens_assistant.m365.config import Programs
from stevens_assistant.m365.errors import (
    M365Error,
    NoPermission,
    NotFoundOrInvalid,
    OutcomeUnknown,
    ProgramFailed,
    SignIn,
    SignInMayBeUndone,
)
from stevens_assistant.m365.routes import Routes
from stevens_assistant.m365.signins import SignIns
from stevens_assistant.mail.operations.triage import (
    MARKETING_FOLDER,
    MarketingKind,
    NewMessage,
    TriageSteps,
    move_marketing_out_of_inbox,
    shown_message,
    sort_by_need,
)
from stevens_assistant.mail.operations.summarise import (
    NamedMail,
    NotMade,
    StartSession,
    SummaryRequest,
    summarise_mail,
)
from stevens_assistant.mail.primitives import Submit
from stevens_assistant.mail.primitives.changes import folder_changes, folder_list_changes
from stevens_assistant.mail.primitives.filing import move as move_message
from stevens_assistant.mail.primitives.finding import list_messages
from stevens_assistant.mail.primitives.folders import get_folder, list_folders, make_top_folder_call
from stevens_assistant.mail.operations import draft_then_send
from stevens_assistant.mail.primitives.message import HtmlMessage, get_html
from stevens_assistant.mail.primitives.message import get as read_message
from stevens_assistant.mail.primitives.sends import after_the_create, forward, reply, reply_all
from stevens_assistant.other.operations import mailbox_zone, own_addresses
from stevens_assistant.prepared import (
    Draft,
    KeptSend,
    NotKept,
    NotPrepared,
    Prepared,
    PreparedEntry,
    RaisedRequest,
    State,
)
from stevens_assistant.records import (
    IMMUTABLE_ID,
    NONE_NEEDED,
    ItemShown,
    LeftForHimReason,
    LeftItem,
    LeftReason,
    NotRemoved,
    Outcome,
    Records,
    RecordsFloodCounts,
    Removed,
    ShownKind,
    Work,
    WorkEntry,
)
from stevens_assistant.records.happenings import Happening
from stevens_assistant.records.lookups import Span
from stevens_assistant.records.marks import RecordsMarks
from stevens_assistant.requests import (
    AlreadyDone,
    Answer,
    Done,
    MayHaveHappened,
    NotDone,
    Reason,
    Requests,
    Waiting,
    in_his_drafts,
    sent_note,
)
from stevens_assistant.requests.answers import PRODUCT_ERRORS, answer_to
from stevens_assistant.requests.find_changes_reads import find_changes_reads
from stevens_assistant.secrets import Protector, SecretsFolder
from stevens_assistant.sessions.jobs import WHY_REFUSED as JOB_REFUSED
from stevens_assistant.sessions.jobs import ChainJob, Job, Jobs
from stevens_assistant.settings.changes import needs_prompt
from stevens_assistant.settings.sentences import sentences
from stevens_assistant.settings.store import StoreRefused
from stevens_assistant.sessions.launch import Endpoints, Launches
from stevens_assistant.sessions.limits import ClaudeLimits, Go, Stop, StopNow
from stevens_assistant.sessions.pipe import Listener, listen, new_pipe_name, pipe_name
from stevens_assistant.sessions.processes import SessionProcesses
from stevens_assistant.sessions.running import Sessions
from stevens_assistant.settings import (
    Current,
    NamedValue,
    Setting,
    SettingsStore,
    UnknownSetting,
    load_named_values,
)
from stevens_assistant.settings.records import ItemFacts
from stevens_assistant.workfolder import WorkFolder
from stevens_assistant.writes import AlreadyDone as MadeBefore
from stevens_assistant.writes import Done as Made
from stevens_assistant.writes import Barred, Result, Writes, draft_sent, fields_hash_as_kept
from stevens_assistant.writes.effects import effect_after_read, effect_of
from stevens_assistant.writes.unknown_send import NotFound, Went

_log = logging.getLogger(__name__)

_RESUMED: ContextVar[object | None] = ContextVar("resumed", default=None)
"""What started the take-up run in this context, for its guard (`Core._may_take_up`). A context
variable, not a thread's, because the chain library runs each step in a worker thread, which is
given a copy of the context the run began in."""
_DEFERRED: ContextVar[list[tuple[str, object]] | None] = ContextVar("deferred", default=None)
"""Inside a take-up's run, each `new_mail` run that run started and that has let go, kept in the
core's held chains in its place until the take-up's run returns (`_let_go`, `_run_named`). Its
message counts as going until then, so that a take-up started meanwhile on another thread is
refused its row and started again once the take-up's run returns: the two do not overlap, and the
take-up does not read the `CHECK` row of a run the other started as its own failed check (reviews
FS's F3 and FT's 2). The list is shared with the worker threads the chain runs steps in, which copy
the context, and is changed under `Core._held_lock`."""

MINUTE = 60.0
"""In seconds: how often the core sweeps the gate, records the settings not yet recorded and renews
the sign-ins that need him."""

_PARTS = ("launcher", "relay", "hooks")

_NAMED_CHANGES = ("light-or-dark",)
"""The named values he changes from the dashboard in 0.1.0: light or dark alone (dashboard CH-12)."""

# `TAKE_UP`, `find_changes`' own, is the name the take-up chain is started by. `NEW_MAIL`, the take-up
# chain's own, is the name `new_mail` is started by, as `find_changes` and `take_up_left_items` start
# it, and the `left_by` of an item new mail or the triage chains leave for their check, so that
# take-up starts it again.

TAKE_IN = "take_in_account"
"""The name `take_in_account` is started by, as `edge_triggers.KINDS` and `find_changes` start it."""

SET_UP = "set_up_product"
"""The name `start_core`'s step 11 starts the first run by (`start-core.md`)."""

CATEGORIES = "put_categories_on_events"
"""The name `take_in_account`'s follow-on starts `put_categories_on_events` by
(`intake_follow_ons`). Take-up starts the same work by the setting's ID, `CATEGORIES_ROW`, with the
event's ID alone."""

BACKFILL = "start_account_backfill"
"""The name of setup's step that starts the whole-account backfill (`set-up-product.md`, step 3),
which the core looks for among a run's failed starts (`start-core.md`, extension 10a)."""

TIMERS_ASKED_BY = Asker(setting_run="timers")
"""Who asks for his zone, which the timers read before their first look: no request of his and no
one chain's run, so the timers'."""

MOVE_MARKETING = "move_marketing_out_of_inbox"
SORT_BY_NEED = "sort_by_need"
"""The names `new_mail`'s step 12 runs the triage chains by (`chains.new_mail.WORK`)."""

CHECK_SCHEDULING = "check_scheduling_request"
"""The name `new_mail`'s step 12 runs `check_scheduling_request` by (`chains.new_mail.WORK`)."""

SCHEDULING_ENDED_AT_JUDGEMENT = frozenset(
    {RequestKind.NONE.value, RequestKind.MARKETING_DATE.value, OTHER, REFUSED}
)
"""The answers of `check_scheduling_request`'s step 2, as `Judgement.ask` records them, after which
the check has ended: closed with nothing raised (extension 2a), left for him as unclear (2b), or left
for him as refused for its content (unasked-work R-201)."""

JUDGEMENT = "judgement"
"""The action of a judgement's work entry, as `judgement.Judgement` records it."""
MARKETING_JUDGEMENT = "judge_marketing_kind"
"""The step `move_marketing_out_of_inbox` records its marketing judgement under."""

NEW_MAIL_ASKED_BY = Asker(setting_run=NEW_MAIL)
"""Who asks for new mail's reads and the triage chains' calls: no request of his and no one
setting's run, since the two chains share one `TriageSteps` built at the start, so the run of
`new_mail`, as `find_changes` names its own. A write it makes names no setting, so `writes` keys
it by this run and makes it with no setting's approval: a mark, which is not gated, is made; a
gated call waits for him. The marketing move alone names its setting beside this run
(`Core._triage_steps`), so that the gate checks that the setting approves it."""

FLOOD_LIMIT = "sender-messages-per-hour"
"""The named value of the flood number (R-198), read at each message."""

INTAKE_ASKED_BY = Asker(setting_run=TAKE_IN)
"""Who asks for `take_in_account`'s reads: no request of his, so the chain's run, as
`find_changes` and `put_categories_on_events` name theirs."""

_ALERT_STOPS: dict[Stop, AlertStop] = {
    Stop.ON_HOLD: AlertStop.ON_HOLD,
    Stop.USAGE_LIMIT: AlertStop.USAGE_LIMIT,
}
"""The limits' stops that alert him (R-202). `Stop.WARNING` has no counterpart in `stop_alerts`,
because CH-130 sets no alert for it."""


def _left_reason(why: StopNow | SignIn) -> LeftReason:
    """Why an item is left waiting, in the records' words (the lead's decision 1)."""
    if isinstance(why, SignIn):
        return LeftReason.SIGN_IN
    return LeftReason.WARNING if why.stop is Stop.WARNING else LeftReason.LIMIT


TAKE_UP_FAILED_AGAIN = "resume_item_work"
"""The step ID `take_up_left_items` gives `leave_for_him` for an item whose check failed again
(`leave_resumed_item`). The chain names it in a local `Step` and exports no constant, so it is held
here; a test through the core fails where the two part."""

LEFT_FOR_HIM_REASONS: Mapping[str, LeftForHimReason] = {
    STEP_REFUSED: LeftForHimReason.REFUSED_FOR_CONTENT,
    JOB_REFUSED: LeftForHimReason.JOB_STOPPED_FOR_CONTENT,
    TAKE_UP_FAILED_AGAIN: LeftForHimReason.CHECK_FAILED_TWICE,
}
"""The why each caller of the core's `leave_for_him` gives, as the records' reason: the guard's
refusal of one item's step for content, `Sessions`' stop of a whole job for content, and take-up's
second failed check."""

def _offer_setting_not_built(setting_id: str) -> None:
    """A stand-in for `Runs`' `offer_setting`, which offers, as his stop of a setting's run takes
    effect, to make the setting ask him or turn it off (many-items R-212). No part makes that offer
    yet, so it offers nothing, sends nothing and changes nothing; it logs the setting's ID alone."""
    _log.info("a run of the setting %s was stopped; offering a change to it is not built", setting_id)


def _report_run_not_built(end: RunEnd) -> None:
    """`Runs`' `report_run`, a stub that does nothing: the run's report is E8.4's, in 0.2."""


def _report_categories_not_built(put: Put) -> None:
    """`put_categories_on_events`' step 6, a stub that does nothing, as `_report_run_not_built`:
    `report_run` is E8.4's, in 0.2 (E8.6 outcome 6)."""


def _by_categories_setting(approved_by: str) -> bool:
    """Whether a work entry's `approved_by` names the setting for categories on events, by any
    version, part or its own level (`records.setting_part`, `records.setting_level`)."""
    return approved_by.startswith(f"setting {CATEGORIES_ROW} version ")


def _not_own_write(_happening: Happening) -> bool:
    """Step 1 for a run no happening started: no change started it, so none is this work's own."""
    return False


def _category_asker(event: EventHappened) -> Asker:
    """Who asks for the reads the core makes before the chain's run on `event`: the run its
    happening started, as the chain names it (`run_asker`), or the run named on the event."""
    if event.number is not None:
        return run_asker(event.number)
    return Asker(setting=CATEGORIES_ROW, setting_run=event.run)


class CannotLeaveForHim(Exception):
    """An item that the records cannot show, of a kind no mark can show, cannot be marked left for
    him. Raised, not logged and dropped, because every caller reads a return as the item marked."""


def _left_for_him_reason(why: str | LeftForHimReason) -> LeftForHimReason:
    """The reason for a caller's why. A why not in `LEFT_FOR_HIM_REASONS` is logged as an error and
    taken as could be important, so that the item is still left."""
    if isinstance(why, LeftForHimReason):
        return why
    reason = LEFT_FOR_HIM_REASONS.get(why)
    if reason is None:
        _log.error(
            "leave_for_him was given a why it does not know (%r); left as could be important", why
        )
        return LeftForHimReason.COULD_BE_IMPORTANT
    return reason


def _stamp_of(entry: PreparedEntry) -> Stamp:
    """What the screen's line shows of a prepared entry itself."""
    return Stamp(entry.state, entry.made)


def named_or_default(store: SettingsStore, name: str) -> NamedValue:
    """The named value as the store holds it. Nothing fills a new store yet, so one that holds no
    value gives the first default. Raises `UnknownSetting` for an ID neither stored nor a default."""
    try:
        return store.named(name)
    except UnknownSetting:
        defaults = [default for default in load_named_values() if default.id == name]
        if not defaults:
            # Neither stored nor a default: `UnknownSetting`, a `LookupError`, which `alert_him`
            # counts as off.
            raise
        return defaults[0]


def stored(store: SettingsStore, change: Setting | NamedValue) -> bool:
    """Whether `store` already holds the setting or named value, which a second run of setup leaves
    as it is (project R-131). A setting is looked for among the IDs `all_current` lists, those it
    could not read included. The store has no such list of named values, so a named value is asked
    for, and only `UnknownSetting`, which `named` raises where none is held, reads as not held."""
    if isinstance(change, Setting):
        held = store.all_current()
        return change.id in {each.id for each in held.settings} or change.id in held.unreadable
    try:
        store.named(change.id)
    except UnknownSetting:
        return False
    return True


def background_sessions_at_once(store: SettingsStore) -> int:
    """The named value `background-sessions-at-once`, or its first default."""
    value = named_or_default(store, "background-sessions-at-once").value
    assert isinstance(value, int)
    return value


def background_session_max_turns(store: SettingsStore) -> int:
    """The named value `session-max-turns`, or its first default."""
    value = named_or_default(store, "session-max-turns").value
    assert isinstance(value, int)
    return value


def open_records(folder: Path, key: Hidden[bytes] | bytes) -> Records:
    """The records as the core opens them, whose text for a model leaves hidden characters out
    with the hidden-text step's character pass (arrivals R-114)."""
    return Records.open(folder, key, visible=visible_text)


class StoresRefused(Exception):
    """The start refused one store or more; each file is left as it was. Its text, for the log,
    names each store's path and why; `words`, for him, name each store and no path."""

    def __init__(self, refused: tuple[StoreRefused, ...]) -> None:
        super().__init__("; ".join(str(each) for each in refused))
        self.refused = refused
        self.words = f"The assistant did not start. {StoreRefused.told(refused)}"


class _Closes(Protocol):
    def close(self) -> None: ...


class _WithDefaults:
    """The settings store as `alert_him` reads it: a named value the store does not hold yet is its
    first default, so that a new store does not turn the stop alert off (R-202)."""

    def __init__(self, store: SettingsStore) -> None:
        self._store = store

    def named(self, value_id: str) -> NamedValue:
        return named_or_default(self._store, value_id)

    def current(self, setting_id: str) -> Setting:
        return self._store.current(setting_id)


def _ran(chain: Chain[None, Any]) -> None:
    """Runs a chain that takes nothing, for a caller that wants nothing back."""
    run(chain, None)



ZONE_RETRY_CAP_SECONDS = 900
"""The longest wait before the timers read his zone again after reads that failed: 15 minutes."""

_ZONE_READ_FAILED = object()
"""What `Core._timers_in_his_zone` gives where the zone read failed, beside None for a read his
sign-in holds."""


def zone_retry_wait(failed: int) -> float:
    """The wait before the next read of his zone after `failed` reads in a row failed:
    `LOOK_EVERY_SECONDS`, doubled for each failure after the first, up to `ZONE_RETRY_CAP_SECONDS`."""
    return float(min(LOOK_EVERY_SECONDS * 2 ** min(failed - 1, 16), ZONE_RETRY_CAP_SECONDS))


class CoreStopping(Exception):
    """Raised by `run_chain` once the core's stop has begun: no chain starts then, so that the caller,
    such as `take_up_left_items`, leaves its item again while the stores are still open."""


class AlreadyRunning(Exception):
    """The launcher's name for this folder is taken, by another core or another program."""


@dataclass(frozen=True)
class Config:
    """`core.toml` in the core's folder, written by setup."""

    client_id: str
    tenant: str
    address: str
    work_folder: Path
    dashboard_port: int
    """The port on 127.0.0.1 where `edge_dashboard` serves the screen."""
    claude: Path
    programs: Programs

    @classmethod
    def read(cls, folder: Path) -> Config:
        """Raises `OSError`, `tomllib.TOMLDecodeError` or `KeyError`."""
        with (folder / "core.toml").open("rb") as file:
            given = tomllib.load(file)
        paths = given["programs"]
        return cls(
            client_id=given["client_id"],
            tenant=given["tenant"],
            address=given["address"],
            work_folder=Path(given["work_folder"]),
            dashboard_port=int(given["dashboard_port"]),
            claude=Path(paths["claude"]),
            programs=Programs(
                mgraphctl=Path(paths["mgraphctl"]),
                node=Path(paths["node"]),
                softeria=Path(paths["softeria"]),
                powershell=Path(paths["powershell"]),
            ),
        )


def dashboard_contacts(submit: Callable[[Call], Result]) -> ListContacts:
    """The contacts view's reader: every contact of his account, each with the details stored for
    it, read at his tap on the dashboard (dashboard R-58)."""

    def listed() -> tuple[ShownContact, ...]:
        contacts = list_all_contacts(submit, Asker())
        return tuple(ShownContact(each.item.item, _name(each), _details(each)) for each in contacts)

    return listed


def dashboard_set_up_ended(setup: Path) -> Callable[[], bool]:
    """The contacts view's check that setup's first run has ended well: whether `SET_UP_ENDED` is in
    `setup`, read at each call, since `_mark_set_up_ended` writes it while the core runs. Where
    `setup` cannot be read, setup is not known to have ended, as at the core's start."""

    def ended() -> bool:
        try:
            return (setup / SET_UP_ENDED).exists()
        except OSError:
            return False

    return ended


def _name(contact: Contact) -> str:
    """Its display name, or else what it holds that names it."""
    if contact.display_name:
        return contact.display_name
    names = " ".join(each for each in (contact.given_name, contact.surname) if each)
    return names or next((each.address for each in contact.emails), "")


def _details(contact: Contact) -> tuple[tuple[str, str], ...]:
    """Each stored detail with its field's name, in the order of Outlook's contact card."""
    emails = (
        each.address if each.name is None else f"{each.name} <{each.address}>"
        for each in contact.emails
    )
    fields: list[tuple[str, str | None]] = [
        ("Given name", contact.given_name),
        ("Surname", contact.surname),
        *(("Email", each) for each in emails),
        ("Mobile phone", contact.mobile_phone),
        *(("Business phone", each) for each in contact.business_phones),
        *(("Home phone", each) for each in contact.home_phones),
        ("Company", contact.company),
        ("Job title", contact.job_title),
        *_other_details(contact.whole),
    ]
    return tuple((name, value) for name, value in fields if value)


_OTHER_DETAILS = (
    ("title", "Name title"),
    ("middleName", "Middle name"),
    ("generation", "Name suffix"),
    ("nickName", "Nickname"),
    ("initials", "Initials"),
    ("fileAs", "File as"),
    ("yomiGivenName", "Phonetic given name"),
    ("yomiSurname", "Phonetic surname"),
    ("yomiCompanyName", "Phonetic company"),
    ("department", "Department"),
    ("officeLocation", "Office location"),
    ("profession", "Profession"),
    ("manager", "Manager"),
    ("assistantName", "Assistant"),
    ("businessHomePage", "Business web page"),
    ("imAddresses", "IM address"),
    ("businessAddress", "Business address"),
    ("homeAddress", "Home address"),
    ("otherAddress", "Other address"),
    ("birthday", "Birthday"),
    ("spouseName", "Spouse"),
    ("children", "Child"),
    ("categories", "Category"),
    ("personalNotes", "Notes"),
)
"""Graph's name and his of each detail a contact holds that `Contact` has no typed field for."""


_ADDRESS_PARTS = ("street", "city", "state", "postalCode", "countryOrRegion")


def _other_details(whole: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Each detail of `_OTHER_DETAILS` that `whole` holds: a list as one line for each value, an
    address as its parts joined, and a birthday as its day."""
    found: list[tuple[str, str]] = []
    for field, name in _OTHER_DETAILS:
        value: Any = whole.get(field)
        match value:
            case str() if field == "birthday":
                found.append((name, value[:10]))
            case str():
                found.append((name, value))
            case list():
                found.extend((name, str(each)) for each in cast(list[object], value) if each)
            case dict():
                address = cast(dict[str, object], value)
                parts = (str(part) for key in _ADDRESS_PARTS if (part := address.get(key)))
                found.append((name, ", ".join(parts)))
            case _:
                pass
    return found


class KeptAddresses:
    """His mailbox's addresses, which the gate (R-182's test) and `writes` (R-349's sender check)
    both take. They are read through `read` the first time either needs them, not at the start,
    where the sign-in may not be ready, and then kept, so that no send makes a read of its own. A
    read that fails or answers none gives none, which each part treats as no address known, and is
    not kept, so that it is made again the next time they are needed (the review of E4.3 outcomes 3
    to 5, fault 1)."""

    def __init__(self, read: Callable[[], Sequence[str]]) -> None:
        self._read = read
        self._kept: tuple[str, ...] | None = None
        self._lock = threading.Lock()

    def __call__(self) -> tuple[str, ...]:
        with self._lock:
            if self._kept is None:
                try:
                    read = tuple(self._read())
                except Exception:
                    _log.exception("his own addresses could not be read")
                    return ()
                if not read:
                    _log.warning("his own addresses were read as none")
                    return ()
                self._kept = read
            return self._kept


def _each_once(addresses: Sequence[str]) -> tuple[str, ...]:
    """`addresses` in their order, each kept once where it is written in any case."""
    seen: set[str] = set()
    kept: list[str] = []
    for address in addresses:
        if address.casefold() not in seen:
            seen.add(address.casefold())
            kept.append(address)
    return tuple(kept)


def dashboard_store_secret(
    folder: SecretsFolder, records: Records, clock: Callable[[], datetime]
) -> Callable[[str, Hidden[str]], None]:
    """The edge's `store_secret(name, value)`: writes the value, replacing any older one, then
    records the save as a finished `work` entry that names the secret and holds no value
    (`dashboard-settings.md`, "Interface" and "Order of steps" 8; records R-62). A write that raises
    records nothing, and its error goes out unchanged. Where the write succeeds and the record fails,
    it raises `SavedNotRecorded`, since the secret is stored and the older value already gone."""

    def store_secret(name: str, value: Hidden[str]) -> None:
        # `Hidden` so that no traceback shows the value; it is taken out only in the write's call.
        folder.write(name, value.revealed())
        try:
            number = records.start_work(
                WorkEntry(time=clock(), action="save secret", approved_by=NONE_NEEDED, secret=name)
            )
            records.finish_work(number, Outcome.DONE, clock())
        except Exception as failure:
            raise SavedNotRecorded(name) from failure

    return store_secret


def dashboard_reverse_tag(
    records: Records, clock: Callable[[], datetime]
) -> Callable[[int], Removed | NotRemoved]:
    """The edge's `reverse(number)`: takes off the tag that work entry `number` put on, at the
    clock's time, so that the core and not the edge changes the entry `tag_people` wrote
    (`docs/design/chains/reverse-from-history.md`, extension 2a; CH-153). The records end the tag
    and write the reversal's work entry in one transaction, and refuse any entry that put on no
    tag."""

    def reverse(number: int) -> Removed | NotRemoved:
        return records.remove_person_tag(number, time=clock())

    return reverse


SIGN_INS_LOOK_WAIT = 50.0
"""In seconds: the longest a reading of the sign-ins waits for the core's look at them at its start,
less than the page's minute between readings, so that readings do not pile up while a slow look
runs."""


def dashboard_needs_him(
    sign_ins: SignIns, looked: threading.Event, wait: float = SIGN_INS_LOOK_WAIT
) -> Callable[[], tuple[tuple[str, str], ...]]:
    """Each sign-in marked as needing him, by name with R-245's message for it alone, as
    `GET /signins` gives them (`dashboard-settings.md`, "Data" and "Order of steps" 6). Until
    `looked` is set, once the core's look at the sign-ins at its start has ended (`SignIns.look`),
    a reading waits for it, up to `wait`, because before it no sign-in is marked, and an empty
    answer would hide the lines until the page's next reading, a minute later (rehearsal run 3,
    step 10). A look that runs past the wait leaves the reading with what is marked so far."""

    def needing() -> tuple[tuple[str, str], ...]:
        looked.wait(wait)
        return tuple(
            (each.value, sign_ins.message(each)) for each in SignIn if sign_ins.needs_him(each)
        )

    return needing


SIGN_INS_ANSWER_CEILING = 50.0
"""In seconds: the longest the launcher endpoint's `sign_ins` request, asked after a count, holds
its answer for a change, so that a client that has gone does not hold a thread for ever. At it the
answer is unchanged, and the client asks again at once (lane-d, E9.3)."""


def launcher_sign_ins(
    sign_ins: SignIns,
    looked: threading.Event,
    ceiling: float = SIGN_INS_ANSWER_CEILING,
    *,
    clock: Callable[[], float] = time.monotonic,
) -> Callable[[Fields], Fields]:
    """The launcher endpoint's `sign_ins` request, which `stevens_assistant.launcher.sign_ins` asks
    for the one-command installer (lane-d, E9.3). It first waits for `looked`, set once the core's
    look at the sign-ins at its start has ended, because before it no sign-in is marked and an
    answer would pass over each that needs him. Then without `after` it answers at once; with
    `after`, a change counter, once the sign-ins' counter differs from it (`SignIns.changes`), at
    the core's stop, or at `ceiling`. The answer is `{"counter": n, "needs_him": [names], "events":
    [...], "start": token, "not_known": [...]}`, each event `{"sign_in", "outcome", "reason",
    "counter"}`, each not known `{"sign_in", "reason"}`, a sign-in whose last try could not tell
    whether it works, with the try's reason (review fault 1), `start`
    being the token of this start of the sign-ins (`SignIns.start`). The client sends it back with
    `after`, and one from another start answers at once, since its count is of an earlier core
    (review F3). `within`, a number of seconds above 0, is how long the client has left before its
    own ceiling: the request then waits at most that, where it is less than `ceiling` (review F5).
    The look and the wait for a change share that one bound: the change gets what the look left,
    as `clock` measures it.
    The answer comes with `"not_ready"` and why
    added where the look has not ended by the bound or the core is stopping. The client asks again
    at once on the first while its own ceiling has time left, and takes the second as the core not
    answering, so that it neither reads unfinished marks nor asks again and again while the stop
    runs. A count that is not a whole number from 0 up is refused, which ends
    the connection, as is a `within` that is not a finite number above 0 or a `start` that is no
    string."""

    def answer(fields: Fields) -> Fields:
        after, within, start = fields.get("after"), fields.get("within"), fields.get("start")
        if after is not None and (type(after) is not int or after < 0):
            raise Refused("It asked for the sign-ins after a count that is no whole number.")
        if within is not None and (
            type(within) not in (int, float)
            or not math.isfinite(cast(float, within))
            or cast(float, within) <= 0
        ):
            raise Refused("It asked for the sign-ins within a time that is no number above 0.")
        if start is not None and not isinstance(start, str):
            raise Refused("It asked for the sign-ins of a start that is no string.")
        bound = ceiling if within is None else min(cast(float, within), ceiling)
        began = clock()
        if not looked.wait(bound):
            not_ready = "has not ended its look at the sign-ins"
            changes = sign_ins.changes()
        else:
            left = max(0.0, bound - (clock() - began))
            changes = sign_ins.changes(after, left, start=start)
            not_ready = "is stopping" if changes.released else None
        told: Fields = {
            "counter": changes.counter,
            "needs_him": [each.value for each in changes.needs_him],
            "events": [
                {
                    "sign_in": event.sign_in.value,
                    "outcome": event.outcome,
                    "reason": event.reason,
                    "counter": event.counter,
                }
                for event in changes.events
            ],
            "start": changes.start,
            "not_known": [
                {"sign_in": sign_in.value, "reason": reason}
                for sign_in, reason in changes.not_known
            ],
        }
        if not_ready is not None:
            told["not_ready"] = not_ready
        return told

    return answer


def intake_reads(
    submit: Callable[[Call], Result],
    own_addresses: Callable[[], Sequence[str]] = lambda: (),
    records: Records | None = None,
) -> IntakeReads:
    """`take_in_account`'s reads, each bound to `submit` and `INTAKE_ASKED_BY`. `read_event` reads
    his mailbox's zone at each call, because no store holds it; the chain does not call it now. The
    message list and the folders' deltas give each message's headers, for the sender check
    (extension 6a), whose own domain is that of the first of `own_addresses`, his own address
    (arrivals R-120); all of `own_addresses` name his sent copies, which are not checked (the
    reviewer's M3). A message's time received is read from `records` by its Graph ID, for the move
    pairing (records Q-193), and the product's move that gave a message its ID, which the pairing
    names (records R-161); with no records nothing is paired."""
    asked = INTAKE_ASKED_BY
    return IntakeReads(
        list_messages=lambda: list_messages(
            submit, asked, with_headers=True, immutable_ids=True
        ),
        folder_list_changes=lambda mark: folder_list_changes(submit, mark, asked),
        folder_changes=lambda folder, mark: folder_changes(
            submit, folder, mark, asked, with_headers=True, immutable_ids=True
        ),
        sent_items_folder=lambda: get_folder(submit, "sentitems", asked).id,
        read_message=lambda message: read_message(submit, message, asked),
        event_changes=lambda state, start, end: event_changes(
            submit, asked, state, start=start, end=end, immutable_ids=True
        ),
        see_range=lambda start, end: see_range_by_immutable_id(submit, start, end, asked),
        read_event=lambda event: read_event_by_immutable_id(
            submit, event, mailbox_zone(submit, asked).key, asked
        ),
        contact_changes=lambda marks: changes_since(submit, CONTACTS_READER, marks, asked),
        own_domains=lambda: _own_domain(own_addresses()),
        own_addresses=lambda: tuple(own_addresses()),
        arrival_time=(lambda _: None)
        if records is None
        else lambda message: records.find_arrival_time(ItemKind.MESSAGE, IMMUTABLE_ID, message),
    )


class WellKnownFolders:
    """The IDs of his well-known folders (`records.folders`), for the tools and the dashboard's
    lookups view. A folder's ID is read from his account by its well-known name, which reads no
    item of it (lookups CH-15), only when a query names that folder, so a lookup that names none
    reads nothing; and once, since a folder's ID does not change. One that could not be read is
    read again when a query next names it. Safe to use from several threads."""

    def __init__(self, submit: Callable[[Call], Result]) -> None:
        self._submit = submit
        self._held: dict[str, str] = {}
        self._lock = threading.Lock()

    def held(self) -> Mapping[str, str]:
        with self._lock:
            return dict(self._held)

    def read(self, name: str) -> str | None:
        with self._lock:
            if name not in self._held:
                try:
                    self._held[name] = get_folder(self._submit, name, Asker()).id
                except M365Error:
                    return None
            return self._held[name]


def _own_domain(addresses: Sequence[str]) -> tuple[str, ...]:
    """The domain of his own address, the first of `addresses`, lowercased; none where there is
    none."""
    if not addresses or "@" not in addresses[0]:
        return ()
    return (addresses[0].rsplit("@", 1)[1].lower(),)


def new_mail_steps(
    submit: Callable[[Call], Result],
    records: Records,
    settings: AlertSettings,
    alert: Callable[[Alert], Sent | Dropped],
    run_chain: Callable[[str, object], None],
    own_addresses: Sequence[str],
    clock: Callable[[], datetime],
    *,
    reader: Callable[[HtmlMessage], str] = read_arrival,
    limit: Callable[[], int] = lambda: FIRST_FLOOD_LIMIT,
    work: Mapping[str, Callable[[Arrived], object | None]] | None = None,
) -> NewMailSteps:
    """What `new_mail` is built from (`docs/design/chains/new-mail.md`). Its record, flood counts and
    flood mark are all `records`', as lane-d ruled (2026-12-22, note 1817, point 2), so that step 6
    reads the mark that step 3's write and extension 6a's set. Its read is asked by
    `NEW_MAIL_ASKED_BY`, and the sender check is given the domain of his own address alone (arrivals
    R-120). `reader` reads the arrival, and `limit` gives the flood number at each message; the core
    passes its own of both, and the defaults are `read_arrival` and `FIRST_FLOOD_LIMIT`.

    `work` makes step 12's input for each chain of `WORK`. Where it is not given, each builder gives
    None, nothing to do, rather than an input that `run_chain` would refuse as a name it does not
    know, logged as a failure for every message."""
    counts = RecordsFloodCounts(records)
    return NewMailSteps(
        submit=submit,
        asked_by=NEW_MAIL_ASKED_BY,
        get_html=partial(get_html, immutable_ids=True),
        read_arrival=reader,
        record_happening=records.record_happening,
        own_domains=_own_domain(own_addresses),
        settings=settings,
        alert=alert,
        flood_counts=counts.for_item,
        is_flood_item=records.is_flood_item,
        flood_limit=limit,
        run_chain=run_chain,
        work=dict(work) if work is not None else {name: _not_built for name in WORK},
        stopping=CoreStopping,
        now=clock,
        leave=lambda message: records.leave_item(
            "message", message, LeftReason.CHECK, NEW_MAIL, clock()
        ),
        take_up=lambda number: records.take_up_left_item(number, clock()),
    )


def _not_built(_: Arrived) -> None:
    """Step 12's builder for a chain the core has not built: nothing to do."""


def intake_follow_ons(start: Callable[[str, object], object]) -> FollowOns:
    """`take_in_account`'s follow-ons. `put_categories_on_events` and `tag_people` are started by
    name, `tag_people` with the happening's ID (E9.2 F24). `withdraw_answered_request` has no chain
    on main, so it is the function that does nothing, as `FollowOns` sets. `on_existing` is read only for a start at setup, which the core never
    gives; it is off, the settings' first default for an unread field (settings R-99)."""

    def nothing(_happening: Happening, _number: int) -> None:
        return None

    def put_categories(happening: Happening, number: int) -> None:
        start("put_categories_on_events", EventHappened(happening, number))

    def tag(_happening: Happening, number: int) -> None:
        start(TAG_PEOPLE, TagHappening(number))

    def off(_follow_on: FollowOn) -> bool:
        return False

    return FollowOns(
        tag_people=tag,
        withdraw_answered_request=nothing,
        put_categories_on_events=put_categories,
        on_existing=off,
    )


@dataclass(frozen=True)
class _SummaryNotMade:
    """`mail.operations.summarise.NotMade` with the reason the core adds, as `edge_mcp`'s
    `SummaryNotMade` asks: the read's sign-in needs him (chain `summarise_mail`, extension 3a)."""

    reason: Reason
    text: str


def summarise_join(submit: Submit, start_session: StartSession) -> SummariseMail:
    """The chain `summarise_mail` as `edge_mcp`'s `Tools` takes it (E9.6, the `edge_mcp` row):
    step 3 reads through `submit`, the core's `Writes.submit`; step 4 takes from each message by
    the sub-chain `read_arrival`; step 5 starts the background session by `start_session`, the
    sessions' `start`. His preference for a summary's form is not yet found (E8.2), so none is
    given."""
    chain = summarise_mail(submit, read_arrival, start_session)

    def summarise(
        *,
        words: str,
        asked_by: Asker,
        folder: str | None,
        senders: tuple[Span, ...],
        after: datetime | None,
        before: datetime | None,
    ) -> Job | _SummaryNotMade:
        named = NamedMail(folder=folder, senders=senders, after=after, before=before)
        made = run(chain, SummaryRequest(words, named, asked_by))
        if isinstance(made, NotMade):
            return _SummaryNotMade(Reason.SIGN_IN, made.text)
        return made

    return summarise


def delta_interval(settings: Current) -> timedelta:
    """The named value `delta-query-interval-seconds`, store or first default."""
    value = settings.named_value(INTERVAL_VALUE).value
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{INTERVAL_VALUE} holds {value!r}, not a whole number")
    return timedelta(seconds=value)


RENEWAL_FAILED = "The sign-in did not finish. Try again; the assistant's log says why it failed."
"""What he is shown where a renewal fails. The route's own text, a program's stderr, mgraphctl's
`error_text()` or MSAL's, is written to the log alone: it is not written for him."""

SIGNED_IN_MAY_BE_UNDONE = (
    "You signed in, but an earlier copy of the contacts program may still be running and could"
    " undo this sign-in. Restart the computer to end it; then, if the assistant asks you to sign"
    " in again, please do."
)
"""What he is shown where his softeria sign-in worked but an earlier server of it may still run
and write its old sign-in over the new one: the route then raises `SignInMayBeUndone`. He is sent
to restart the computer, not the assistant, because such a server outlived the MCP SDK's kill and
outlives the assistant too; a restart of the computer ends it, and the assistant then starts with
its marks, kept in memory only, clear (reviewer's review of E4.3's round 6, item 2, and its round
7, item 2)."""


class _SignsIn(Protocol):
    """A route's own sign-in, which he finishes (`route-mgraphctl.md`, `route-softeria.md`,
    `route-exchange.md`, "Interface"). A protocol, because `core` imports no route module
    (CH-153, `.importlinter`'s routes contract)."""

    def sign_in(self) -> None: ...


class RenewalStops:
    """How many renewals of each sign-in his second press of **Sign in again** has stopped, shared
    by `dashboard_stop_renewal` and `dashboard_renew`, so that a renewal that fails because it was
    stopped is not told as failed (lane-d, E9.3). The core may not import the route modules, whose
    stopped sign-in fails as any other does (CH-153), so the stop is counted here. A stop is counted
    under the lock while the route stops, and a failure is looked at under it, so that a renewal the
    stop ended always sees it counted."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts: dict[str, int] = {}

    def count(self, name: str) -> int:
        with self._lock:
            return self._counts.get(name, 0)

    def stopping(self, name: str, stop: Callable[[], bool]) -> bool:
        """Runs the route's `stop`, and counts a stop where it answers that one was running."""
        with self._lock:
            stopped = stop()
            if stopped:
                self._counts[name] = self._counts.get(name, 0) + 1
            return stopped


def _no_failure_told(_sign_in: SignIn, _reason: str) -> None:
    pass


def dashboard_renew(
    mgraphctl: _SignsIn,
    softeria: _SignsIn,
    exchange: _SignsIn,
    *,
    failed: Callable[[SignIn, str], None] = _no_failure_told,
    stops: RenewalStops | None = None,
) -> Callable[[str], None]:
    """The renewal `POST /signins/renew` calls: the named sign-in's route runs its `sign_in()`, the
    `Exchange`'s for `broker` (`dashboard-settings.md`, "Order of steps" 7). Raises `ValueError` for
    any other name, and `ReadFailed` with `RENEWAL_FAILED` where its sign-in fails, the route's own
    reason going to the log ("When a step fails"), or with `SIGNED_IN_MAY_BE_UNDONE` where the
    route raises `SignInMayBeUndone`, since he did sign in. A failure is told to `failed`
    (`SignIns.failed`) with those words, unless `stops` counted a stop of this sign-in while the
    renewal ran, as his second press of **Sign in again** brings (lane-d, E9.3)."""
    stops = stops or RenewalStops()
    routes = {
        SignIn.MGRAPHCTL.value: mgraphctl,
        SignIn.SOFTERIA.value: softeria,
        SignIn.BROKER.value: exchange,
    }

    def renew(name: str) -> None:
        route = routes.get(name)
        if route is None:
            raise ValueError(f"no sign-in is named {name!r}")
        stopped_before = stops.count(name)
        try:
            route.sign_in()
        except M365Error as failure:  # The edge shows him only a `ReadFailed`'s text.
            _log.warning("renewing the %s sign-in failed: %s", name, failure)
            words = (
                SIGNED_IN_MAY_BE_UNDONE if isinstance(failure, SignInMayBeUndone) else RENEWAL_FAILED
            )
            if stops.count(name) == stopped_before:
                failed(SignIn(name), words)
            raise ReadFailed(words) from failure
        except Exception:  # The edge tells him something went wrong; the wait is told it failed.
            if stops.count(name) == stopped_before:
                failed(SignIn(name), RENEWAL_FAILED)
            raise

    return renew


class _StopsSignIn(Protocol):
    """A route whose own browser sign-in can be stopped while it waits for him
    (`dashboard-settings.md`, "Order of steps" 7)."""

    def stop_sign_in(self) -> bool: ...


def dashboard_stop_renewal(
    mgraphctl: _StopsSignIn, softeria: _StopsSignIn, *, stops: RenewalStops | None = None
) -> Callable[[str], Stopping]:
    """What `POST /signins/renew` calls where the named sign-in is still being renewed: it stops
    the browser sign-in of mgraphctl or softeria, which cannot tell that he closed its page and
    would wait out its time limit, so that the edge starts it again once the first has ended. It
    answers `STOPPED` where the route had a sign-in running, and `NOT_RUNNING` where it had none
    yet, as when the first renewal has not reached the route, so that the edge asks again. The
    broker's window on Windows ends its renewal when he closes it, so it is not stopped: the answer
    is `CANNOT`. Raises `ValueError` for any other name. A stop is counted in `stops`, which
    `dashboard_renew` shares."""
    routes = {SignIn.MGRAPHCTL.value: mgraphctl, SignIn.SOFTERIA.value: softeria}
    counted = stops or RenewalStops()

    def stop(name: str) -> Stopping:
        if name == SignIn.BROKER.value:
            return Stopping.CANNOT
        route = routes.get(name)
        if route is None:
            raise ValueError(f"no sign-in is named {name!r}")
        stopped = counted.stopping(name, route.stop_sign_in)
        return Stopping.STOPPED if stopped else Stopping.NOT_RUNNING

    return stop


def _said_in_log(_told: str) -> None:
    """`Telling.said` where the caller gives none. The text is not logged, as it may name a
    recipient of his mail."""
    _log.warning("to tell him: a draft was not made (the text is not logged)")


@dataclass(frozen=True)
class CutOffDraft(UnknownOutcome):
    """A send the last stop cut off of a draft in his prepared work, as `Telling.cut_off` is given
    it, with the entry's number and its subject, which may hold others' text, as a reply's does
    (reviewer's round-4 low 3 on E4.3b). With `unchecked`, it is no send a stop cut off but a kept
    send whose outcome the start could not check, in Sent Items or the records, which he is told
    in words of its own (round-6 high 1). With `withdrawn`, it is no send a stop cut off but a send
of the draft that the start found had gone, for which it withdrew the send of it held over the
restart, so that no second copy goes; he is told in words of their own (round-7 medium 1). With
`not_withdrawn`, it is such a send the start could not withdraw, which is refused if he approves
it; he is told in words of their own (lane-e's ruling on the reviewer's round-10 medium 1). With
`approved` beside `not_withdrawn`, he had approved that send, so it was not made. With `retried`,
any of these three comes not from the start but from a later retry of the start's read of the kept
sends, whose words do not say the assistant started (reviewer's round-12 lows 3 and 6)."""

    entry: int = 0
    subject: str = ""
    unchecked: bool = False
    withdrawn: bool = False
    not_withdrawn: bool = False
    approved: bool = False
    retried: bool = False


def cut_off_draft(prepared: Prepared, cut_off: UnknownOutcome) -> UnknownOutcome:
    """`cut_off` as a `CutOffDraft` where it is the send of a draft whose prepared entry the store
    keeps bound to it (`Prepared.kept_sends`); as it is otherwise, or where that cannot be read,
    which is logged."""
    if cut_off.effect is not Effect.SENDING or len(cut_off.items) != 1:
        return cut_off
    try:
        kept = [each for each in prepared.kept_sends() if each.draft == cut_off.items[0]]
        if not kept:
            return cut_off
        entry = prepared.get(kept[0].number)
    except NotPrepared:
        return cut_off
    except Exception:
        _log.exception("the prepared entry of a send the stop cut off could not be read")
        return cut_off
    if not isinstance(entry.content, Draft):
        return cut_off
    return CutOffDraft(
        cut_off.effect,
        cut_off.items,
        cut_off.approved_by,
        cut_off.went,
        entry=entry.number,
        subject=entry.content.subject,
    )


def unchecked_draft(prepared: Prepared, kept: KeptSend, unknown: UnknownOutcome) -> CutOffDraft:
    """The notice of `kept`, a send of a draft in his prepared work whose outcome the start could
    not check (reviewer's round-6 high 1 on E4.3b), as `Telling.cut_off` is given it, from
    `unknown`, the gate's record of its approval: named by its entry and subject, or with no
    subject where the entry cannot be read, which is logged."""
    subject = ""
    try:
        content = prepared.get(kept.number).content
        if isinstance(content, Draft):
            subject = content.subject
    except NotPrepared:
        pass
    except Exception:
        _log.exception("the prepared entry of a send the start could not check could not be read")
    return CutOffDraft(
        Effect.SENDING,
        (kept.draft,),
        unknown.approved_by,
        False,
        entry=kept.number,
        subject=subject,
        unchecked=True,
    )


def withdrawn_draft(prepared: Prepared, kept: KeptSend, unknown: UnknownOutcome) -> CutOffDraft:
    """The notice of `kept`, a send of a draft in his prepared work that the start found had gone,
    for which it withdrew the send of it held over the restart (reviewer's round-7 medium 1 on
    E4.3b), as `Telling.cut_off` is given it, from `unknown`, the gate's record of its approval:
    named by its entry and subject, read before the entry is marked, or with no subject where the
    entry cannot be read, which is logged."""
    told = unchecked_draft(prepared, kept, unknown)
    return replace(told, went=True, unchecked=False, withdrawn=True)


def not_withdrawn_draft(
    prepared: Prepared, kept: KeptSend, unknown: UnknownOutcome
) -> CutOffDraft:
    """As `withdrawn_draft`, for a send of a draft that the start found had gone whose send held
    over the restart it could not withdraw, so that it is refused if he approves it (lane-e's
    ruling on the reviewer's round-10 medium 1 on E4.3b)."""
    told = unchecked_draft(prepared, kept, unknown)
    return replace(told, went=True, unchecked=False, not_withdrawn=True)


class SendsAtStart:
    """What the core's start does with the sends of drafts in his prepared work, between the gate's
    marking of the calls the stop cut off and the hand-back of the calls he approved: each call cut
    off told through `tell` (`tell_cut_off`), and each send the prepared store keeps read and
    marked (`mark_again`). The test harness starts the same way."""

    def __init__(
        self, writes: Writes, gate: Gate, prepared: Prepared, tell: Callable[[UnknownOutcome], None]
    ) -> None:
        self._writes = writes
        self._gate = gate
        self._prepared = prepared
        self._tell = tell
        self.went: list[str] = []
        """The drafts of the sends the last stop cut off whose copy Sent Items holds."""
        self._looked: set[str] = set()
        """The drafts of the sends the last stop cut off, whose copy the start has looked for and
        of which he has been told."""
        self._at_start = True
        """Whether `mark_again` is still under way: once it has returned, a notice of a kept send
        comes from a retry of its read (`Prepared.unread_at_start`; reviewer's round-12 low 3 on
        E4.3b)."""

    def tell_cut_off(self, cut_off: UnknownOutcome) -> None:
        """Tells him of `cut_off`, a call the last stop cut off, once Sent Items is read for it. A
        send whose kept row records that it ended unknown in the last run is no send a restart cut
        off, though the gate left its approval in use: he is not told of it here, and `mark_again`
        reads it as any other send of unknown outcome (reviewer's round-7 high 1 on E4.3b). Where
        the prepared store could not keep that record, the gate's is read (round-8 medium 2)."""
        if cut_off.effect is Effect.SENDING and len(cut_off.items) == 1:
            draft = cut_off.items[0]
            if cut_off.went:
                self.went.append(draft)
            if self._prepared.ended_unknown(draft) or self._gate_recorded_unknown(draft):
                return
            self._looked.add(draft)
        self._tell(cut_off_draft(self._prepared, cut_off))

    def _gate_recorded_unknown(self, draft: str) -> bool:
        """`Gate.send_recorded_unknown`; False where the gate cannot read it, which is logged."""
        try:
            return self._gate.send_recorded_unknown(draft)
        except Exception:
            _log.exception("the gate could not say whether a send cut off had ended unknown")
            return False

    def look(self, draft: str) -> bool | None:
        """Whether Sent Items holds the copy of the send of `draft`, whose approval ended with its
        outcome unknown before the last stop, read as the start reads one the stop cut off
        (reviewer's round-4 medium 2 on E4.3b), once the records are asked whether it went: None
        where neither can tell, as where the read fails or runs past one page, or the gate or the
        records do not give the send (round-5 medium 4, round-6 high 1). False for a send the stop
        cut off, which he has been told of."""
        if draft in self._looked:
            return False
        unknown = self._gate.draft_send_unknown(draft)
        if unknown is not None and self._writes.records_say_went(unknown):
            return True  # What the records keep of its work says it went (round-6 high 1).
        found = None if unknown is None else self._writes.sent_items_say(unknown)
        if isinstance(found, Went):
            return True
        return False if isinstance(found, NotFound) else None

    def _unknown(self, kept: KeptSend) -> UnknownOutcome:
        return self._gate.draft_send_unknown(kept.draft) or UnknownOutcome(
            Effect.SENDING, (kept.draft,), ""
        )

    def tell_unknown(self, kept: KeptSend) -> None:
        """Tells him at the start that Sent Items could not be checked for the kept send `kept`,
        whose outcome neither it nor the records can tell, and that it may have gone, in words of
        its own, naming its entry and subject (reviewer's round-5 medium 4, round-6 high 1 on
        E4.3b); raises where the notice was refused (round-6 low 4)."""
        self._tell(
            replace(
                unchecked_draft(self._prepared, kept, self._unknown(kept)),
                retried=not self._at_start,
            )
        )

    def tell_withdrawn(self, kept: KeptSend) -> None:
        """Tells him at the start that the send `kept` of a draft had gone, so that the send of it
        held over the restart was withdrawn (reviewer's round-7 medium 1 on E4.3b)."""
        self._tell(
            replace(
                withdrawn_draft(self._prepared, kept, self._unknown(kept)),
                retried=not self._at_start,
            )
        )

    def tell_not_withdrawn(self, kept: KeptSend, approved: bool) -> None:
        """Tells him at the start that the send `kept` of a draft had gone, and that the send of it
        held over the restart could not be withdrawn, so that it will be refused if he approves it
        (lane-e's ruling on the reviewer's round-10 medium 1 on E4.3b); or, where he had
        `approved` it, that it was not made (reviewer's round-12 low 6 on E4.3b). Whether he had
        is the start's held call's row, an approval's, or his approval in this run, as `Requests`
        keeps it, not a second read of the open prompts (reviewer's round-13 medium 2). Its hold
        has ended by then (round-13 medium 1)."""
        self._tell(
            replace(
                not_withdrawn_draft(self._prepared, kept, self._unknown(kept)),
                approved=approved,
                retried=not self._at_start,
            )
        )

    def withdraw(self, prompt: int) -> None:
        """Withdraws the held call at `prompt`, as the gate withdraws one: an open prompt closes
        unmade, and an approval not yet used lapses."""
        self._gate.withdraw([prompt])

    def mark_again(self, requests: Requests) -> None:
        """`Requests.mark_again` with what the start found of the calls cut off. Each notice it
        gives from then on comes from a retry of its read of the kept sends (`retried`)."""
        try:
            requests.mark_again(
                self._gate.draft_send_ended,
                self.went,
                self.look,
                self.tell_unknown,
                withdraw=self.withdraw,
                tell_withdrawn=self.tell_withdrawn,
                tell_not_withdrawn=self.tell_not_withdrawn,
                # His approval known from its commit, and a held send's prompt read from the gate
                # (reviewer's round-15 mediums 1 and 2 on E4.3b).
                approved_at=self._gate.approved_at,
                held_calls=self._gate.held_calls,
            )
        finally:
            self._at_start = False


class _NamedValues:
    """The core's settings reader as `alert_him`'s `Settings` reads it, a named value by its ID, so
    that `new_mail` reads `alert-senders` through the one reader (E9.6 outcome 5)."""

    def __init__(self, reader: Current) -> None:
        self._reader = reader

    def named(self, value_id: str) -> NamedValue:
        return self._reader.named_value(value_id)

    def current(self, setting_id: str) -> Setting:
        return self._reader.current(setting_id)


class _SettingOffers:
    """The settings as the offer tools read them (`edge_mcp.tools.SettingOffers`): the setting or
    named value as stored, or None where it was never stored, and `offer_setting` run on a change
    over the core's settings store, records, gate and clock, its ends mapped to the tools' answers
    (the lead's settlement of W12 T1, item 1)."""

    def __init__(
        self, store: SettingsStore, records: Records, gate: Gate, clock: Callable[[], datetime]
    ) -> None:
        self._store = store
        self._chain = offer_setting(store, records, gate, clock)

    def current(self, setting_id: str) -> Setting | None:
        try:
            return self._store.current(setting_id)
        except UnknownSetting:
            return None

    def named(self, value_id: str) -> NamedValue | None:
        try:
            return self._store.named(value_id)
        except UnknownSetting:
            return None

    def offer(self, change: Setting | NamedValue) -> OfferMade | OfferRefused:
        ended = run(self._chain, change)
        if isinstance(ended, NotOffered):
            return OfferRefused(ended.reason)
        return OfferMade(ended.prompt)


def flood_limit(settings: Current) -> int:
    """The named value `sender-messages-per-hour` once, logging a bad value each time: see
    `FloodLimit`."""
    return FloodLimit(settings)()


class FloodLimit:
    """The named value `sender-messages-per-hour`, store or first default, read at each call;
    `FIRST_FLOOD_LIMIT` where neither holds it, or where the store holds a value that is not a whole
    number of 1 or more (`bool` included), so that a bad value does not stop the core (reviews FL's
    F7 and FQ's F5). A bad value is logged by the value's ID and its type only, never the value.
    It is read at each message, so a bad value is logged once for each type of bad value in turn:
    the type last logged is kept, and a good value forgets it, as does a read that finds no value
    (`LookupError`), so that a bad value after either is logged again."""

    def __init__(self, settings: Current) -> None:
        self._settings = settings
        self._lock = threading.Lock()
        self._logged: str | None = None

    def __call__(self) -> int:
        try:
            value = self._settings.named_value(FLOOD_LIMIT).value
        except LookupError:
            with self._lock:
                self._logged = None
            return FIRST_FLOOD_LIMIT
        if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
            with self._lock:
                self._logged = None
            return value
        kind = type(value).__name__
        with self._lock:
            logs, self._logged = self._logged != kind, kind
        if logs:
            _log.warning(
                "the named value %s holds a %s, not a positive whole number; the first default is"
                " used",
                FLOOD_LIMIT,
                kind,
            )
        return FIRST_FLOOD_LIMIT


def triage_message(arrived: Arrived) -> NewMessage:
    """The message as both triage chains read it, from what `new_mail` found of it. What a model
    reads of its body and subject is `Arrived.text`, marked by `read_arrival` (R-114). The subject is
    kept as the settings' subject words and the item's title read it, with `visible_text`'s pass
    applied, so that the raw subject goes nowhere: `triage_questions.message_text` still puts it,
    so passed, inside the judgement's own mark."""
    message = arrived.message
    return NewMessage(
        item=message.item,
        subject=visible_text(message.subject),
        sender=message.sender,
        to=message.to,
        cc=message.cc,
        text=arrived.text,
        received=message.received,
        categories=message.categories,
        flood=arrived.flood,
    )


def request_item(arrived: Arrived) -> RequestItem:
    """`check_scheduling_request`'s input for a new message, from what `new_mail` found of it. The
    subject is passed as `triage_message` passes it, and the text is `Arrived.text`, the subject and
    visible body `new_mail` read with hidden text left out (R-114), so that the raw subject goes
    nowhere. `meeting_message_type` and `event` stay at their defaults, None: `new_mail`'s read
    (`mail.primitives.get_html`) selects neither a meeting message's `meetingMessageType` nor its
    `event` (`message._READ_FIELDS`), and no design names a further read for them. So step 2 never
    tells an invitation by code, the model judges every message, and step 6 never carries one out
    by a setting, until a read gives them. The flood mark is new_mail's (extension 1a)."""
    message = arrived.message
    return RequestItem(
        item=message.item,
        subject=visible_text(message.subject),
        sender=message.sender,
        to=message.to,
        cc=message.cc,
        text=arrived.text,
        received=message.received,
        flood=arrived.flood,
    )


def scheduling_check_ended(records: Records, prepared: Prepared | None, message: str) -> bool:
    """Whether `check_scheduling_request`'s check of the message has ended, by what the chain leaves
    in the records, read in one look-up of the message's done work: the check's own durable trace,
    a work entry the real steps record where they raise the request (`RAISED_WORK`) or leave the
    message for him (`LEFT_WORK`), which stays once he has answered, used or withdrawn the request;
    or its latest step 2 judgement of the message done and answered so that the check ended there
    (`SCHEDULING_ENDED_AT_JUDGEMENT`). Prepared work still holding a raised request for the message
    also counts, for a stop between the keep and its trace.

    No left mark is read: a mark does not say which chain made it, so a mark the triage chains made
    in a later run was once taken as the check's own; the check's own `LEFT_WORK` tells it. A stop
    between leaving the message for him and its trace lets the take-up check it again, which may
    leave it for him a second time.

    Not seen: work not done or barred by step 6, and a response carried out or held by a setting,
    which leave no trace. Step 6 decides only an invitation, which code tells by
    `meetingMessageType`, and carries out only one whose event is read: `request_item` gives
    neither, so neither ending is reached in 0.1.0."""
    done = records.item_work(message)
    if any(work.entry.action in (RAISED_WORK, LEFT_WORK) for work in done):
        return True
    judged = [
        work
        for work in done
        if work.entry.action == JUDGEMENT
        and work.judged is not None
        and work.judged.step == SCHEDULING_JUDGEMENT
    ]
    if not judged:
        return False
    latest = judged[0].judged
    if latest is not None and latest.answer in SCHEDULING_ENDED_AT_JUDGEMENT:
        return True
    return prepared is not None and bool(prepared.list(RaisedRequest, concerns=message))


class MovedOut:
    """The messages the marketing move moved out of his inbox, by the ID each had in the inbox,
    until step 12 of the same `new_mail` run asks for each. A move gives the message a new ID, which
    `move_marketing_out_of_inbox` does not pass on, so `sort_by_need` would judge it again and mark
    it by its old ID, which Graph answers with 404 (review FL's suspected fault 1). Kept from the
    move's own result, not from the records, because the records keep a judged kind for a message
    the chain did not move too (left for him, not done, or waiting for him)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: set[str] = set()

    def note(self, message: str) -> None:
        with self._lock:
            self._items.add(message)

    def take(self, message: str) -> bool:
        """Whether the message was moved out, forgetting it: each move is asked about once."""
        with self._lock:
            if message not in self._items:
                return False
            self._items.discard(message)
            return True


def new_mail_work(
    moved_out: Callable[[str], bool] = lambda _message: False,
    records: Records | None = None,
    prepared: Prepared | None = None,
) -> dict[str, Callable[[Arrived], object | None]]:
    """For each chain of `WORK`, what makes its input. `move_marketing_out_of_inbox` and
    `sort_by_need` take the `NewMessage`, and `check_scheduling_request` the `RequestItem`
    (`request_item`), and `tag_people` the arrival's happening ID, where step 3 newly recorded it
    (E9.2 F24). `withdraw_answered_follow_up` has no chain on main, so nothing is started for it.
    `sort_by_need` starts nothing for a message `moved_out` says the run's marketing move moved out
    of his inbox: marketing moved out needs no need mark. Step 12 calls each builder just before its
    chain, so the move has ended by the time `sort_by_need`'s builder asks.

    A take-up starts the whole of `new_mail` again, so, given the `records`, neither triage chain is
    started again where its work on the message is done (review FQ's F4): `sort_by_need` where the
    triage's own need mark of the message is done (`_triage_mark`; not a mark he asked for, review
    FW's F1), and `move_marketing_out_of_inbox` where its marketing judgement is
    done, whatever it answered. A failed judgement is not done, so a check that failed runs again.
    Each is looked up by the ID the message is read under, which is the ID both judgements and the
    mark record: `new_mail` and a take-up of it read the message by the ID it arrived under in his
    inbox, and `sort_by_need` never marks a message the move moved out. Given the `records`,
    `check_scheduling_request` is not started again where its check of the message has ended
    (`scheduling_check_ended`, with `prepared`), so that a request is not raised twice (R-63)."""

    def done(
        arrived: Arrived,
        *,
        action: str,
        step: str | None = None,
        counts: Callable[[Work], bool] = lambda _work: True,
    ) -> bool:
        if records is None:
            return False
        found = records.item_work(arrived.message.item.item, action=action, step=step)
        return any(counts(work) for work in found)

    def needs_moving(arrived: Arrived) -> NewMessage | None:
        if done(arrived, action=JUDGEMENT, step=MARKETING_JUDGEMENT):
            return None
        return triage_message(arrived)

    def needs_sorting(arrived: Arrived) -> NewMessage | None:
        if moved_out(arrived.message.item.item):
            return None
        if done(arrived, action=Effect.MARKING_A_MESSAGE.value, counts=_triage_mark):
            return None
        return triage_message(arrived)

    def needs_checking(arrived: Arrived) -> RequestItem | None:
        message = arrived.message.item.item
        if records is not None and scheduling_check_ended(records, prepared, message):
            return None
        return request_item(arrived)

    def needs_tagging(arrived: Arrived) -> TagHappening | None:
        # A happening already recorded had its people tagged when it was recorded.
        return None if arrived.number is None else TagHappening(arrived.number)

    built: dict[str, Callable[[Arrived], object | None]] = {
        MOVE_MARKETING: needs_moving,
        SORT_BY_NEED: needs_sorting,
        CHECK_SCHEDULING: needs_checking,
        TAG_PEOPLE: needs_tagging,
    }
    return {name: built.get(name, _not_built) for name in WORK}


def _triage_mark(work: Work) -> bool:
    """Whether a done mark of a message is the triage's own need mark and not one he asked for
    (review FW's F1). `MARKING_A_MESSAGE` also covers marking read or unread, the flag, the
    reminder, Focused or Other and his category list, so a mark he makes through the chat while the
    message's need judgement waits for its check is the same action. The need mark is asked for by
    `NEW_MAIL_ASKED_BY`, which names no request and no session, and `writes` records both from the
    call's asker; a mark he asks for always names his session, since every tool call of a chat or
    background session comes with it (`edge_mcp`'s asker), and a request of his names the request.
    The work entry keeps neither the setting's run nor the command, so this is the narrowest test
    it allows; in 0.1.0 no other chain the core runs with no session marks a message."""
    return work.entry.request is None and work.entry.session is None


def kept_kind(records: Records, message: NewMessage) -> MarketingKind | None:
    """The marketing kind the records keep by the item, or None where none, or one no longer a
    kind, is kept."""
    kept = records.marketing_kind(message.item)
    return MarketingKind(kept) if kept in tuple(MarketingKind) else None


def marketing_folder(submit: Callable[[Call], Result], name: str, asked_by: Asker) -> str:
    """The ID of the folder of that name at the top level of his mailbox. Raises
    `NotFoundOrInvalid` where there is none: the move does not make it in 0.1.0, so the move's
    chain leaves the item for him; only the install makes it (`launcher_marketing_folder`)."""
    found = _top_folder(submit, name, asked_by)
    if found is None:
        raise NotFoundOrInvalid(f"his mailbox has no folder {name!r} at its top level")
    return found[0]


def _top_folder(
    submit: Callable[[Call], Result], name: str, asked_by: Asker
) -> tuple[str, str] | None:
    """The ID and name, as he wrote it, of the folder of that name at the top of his mailbox."""
    # Outlook's folder names do not differ by case, and Exchange refuses a second such folder.
    wanted = name.casefold()
    for folder in list_folders(submit, asked_by):
        if folder.name.casefold() == wanted:
            return folder.id, folder.name
    return None


MARKETING_FOLDER_RUN = "install's marketing folder"
"""The start of the run ID each `marketing_folder` request's calls are asked by: the core's own work,
named by no setting. Each request is a run of its own, so `writes`' key never answers a later
install as done before (a folder he deleted is made again) or refuses it after an outcome not known."""


def launcher_marketing_folder(submit: Callable[[Call], Result]) -> Callable[[Fields], Fields]:
    """The launcher endpoint's `marketing_folder` request, which
    `stevens_assistant.launcher.marketing_folder` asks for the install's newsletter folder step
    (lane-d, E9.3). It finds "Marketing and notifications" at the top of his mailbox, or makes it
    there, through `submit`, which is `writes.submit`, so that the make passes the gate and is
    recorded like every other write (meta, 2026-12-24 about 22:08; project R-122). Making a mail
    folder is `moving-a-message-or-folder`, which his first defaults do not gate, so it is made at
    once. The answer is `{"found": name}` with the name as he wrote it, `{"created": name}`, or
    `{"failed": reason}` in one line, since the endpoint answers nothing to an error it raises."""

    def answer(_fields: Fields) -> Fields:
        asked = Asker(setting_run=f"{MARKETING_FOLDER_RUN} {uuid.uuid4().hex}")
        try:
            found = _top_folder(submit, MARKETING_FOLDER, asked)
            if found is not None:
                return {"found": found[1]}
            result = submit(make_top_folder_call(MARKETING_FOLDER, asked))
            if not isinstance(result, Made | MadeBefore):
                raise RuntimeError("the gate holds the folder's making for his approval")
        except Exception as error:  # noqa: BLE001 - every failure is answered in its one line
            return {"failed": " ".join(str(error).split()) or type(error).__name__}
        return {"created": MARKETING_FOLDER}

    return answer


def _no_report(_setting: str, _run: object) -> None:
    """`report_run`, a stub: the day's report is E8.4's, moved to 0.2."""
    return None


def _no_suggestions(_message: NewMessage) -> None:
    """`prepare_suggestions`, a step that prepares none: E8.1 moved to 0.2."""
    return None


def held_ended(
    news: Callable[[Call, Answer], None], tell: Callable[[Call, Answer], None]
) -> Callable[[Call, Answer], None]:
    """`Requests`' `tell_him`: the session that asked keeps the end as news for his next prompt
    (rehearsal run 3, item 2), and he is told by `tell`, `Telling.held_ended`. A fault in the news is
    logged and does not stop the notice; `tell` logs a notice refused, and is called last, so that
    neither can stop the other (reviewer-2's review of item 2, fix 1)."""

    def ended(call: Call, answer: Answer) -> None:
        try:
            news(call, answer)
        except Exception:
            _log.exception("a held call's end could not be kept as the session's news")
        tell(call, answer)

    return ended


@dataclass(frozen=True)
class Telling:
    """What reaches him before the dashboard can show it (E3.6). `cut_off` tells him of a call the
    last stop cut off; `held_ended` of a call held for his approval, once it has ended; and `said`
    tells him, in plain words, of work that failed after
    its tool had answered, such as a draft not made (E4.3b, w8's decision 3). A send of a prepared
    draft comes to `cut_off` as a `CutOffDraft`, as does a kept send whose outcome the start could
    not check (`CutOffDraft.unchecked`), for which `cut_off` raises where he was not told, so that
    its mark is kept untold (reviewer's round-6 low 4 on E4.3b). `said` has a default so that a caller that predates it still starts."""

    cut_off: Callable[[UnknownOutcome], None]
    held_ended: Callable[[Call, Answer], None]
    said: Callable[[str], None] = _said_in_log


def read_answered(
    submit: Callable[[Call], Result], read_arrival: Callable[[HtmlMessage], str] = read_arrival
) -> Callable[[str, AnsweredAs, Asker], Answered]:
    """The read of the message a draft answers or carries: `mail.primitives.message.get_html`
    through `submit`, for the request that asks, then `read_arrival` on it, by default E6.5's
    `chains.read_arrival.read_arrival`, which gives the subject and the visible body marked as from
    others (arrivals R-86, R-114). Raises `HiddenTextUnchecked` where `read_arrival` does."""

    def read(message: str, kind: AnsweredAs, asked_by: Asker) -> Answered:
        whole = get_html(submit, message, asked_by)
        text = read_arrival(whole)
        read = whole.message
        return Answered(kind, read.sender or "", read.subject, read.received, text, message)

    return read


def _match_not_built(_words: object) -> Asked:
    """Step 1, `match_his_words`, which is not built: the write tool's fields stand for it, so no
    part the core runs reaches it."""
    raise NotImplementedError("match_his_words is not built; the write tool's fields stand for it")


def _his_next_words_by_tool(_kept: Kept) -> None:
    """Step 5 as the parts run it: his next words come as a tool call, so the part ends here."""
    return None


def draft_parts(
    prepared: Prepared,
    submit: Callable[[Call], Result],
    jobs: Jobs,
    changed: Callable[[], None],
    *,
    order: Order,
    latest: Latest,
) -> DraftParts:
    """`draft_message`'s parts, built once: `write_draft` and `revise_draft` bound to the queue,
    step 6's sends, `show_unfilled_place` bound to the prepared-work view's `changed`, and his
    requests numbered by `order`, `Requests.order_of`, with `latest`, `Requests.last_number`, the
    highest number given so far (reviewer's round-4 and round-5 mediums 1 on E4.3b).
    `prepared` takes no preference yet, so both drafting steps are bound with none; E8.2 brings
    them."""
    steps = DraftSteps(
        match_his_words=_match_not_built,
        write_draft=lambda asked: write_draft(jobs, asked),
        show_unfilled_place=lambda _kept: changed(),
        his_next_word=_his_next_words_by_tool,
        revise_draft=lambda kept, change: revise_draft(jobs, kept, change),
    )
    sends = Sends(new=draft_then_send, reply=reply, reply_all=reply_all, forward=forward)
    return draft_message_parts(prepared, submit, steps, sends, order=order, latest=latest)


_NOT_CHECKED = (
    "The draft was not made, because the message it answers or carries could not be checked for"
    " hidden text"
)
_NOT_READ = "The draft was not made, because the message it answers or carries could not be read"


class DraftRuns:
    """The draft tools' `DraftRuns`: each part run with its input made from the tool's fields, and
    what it ends in, or raises, put in the tools' terms."""

    def __init__(
        self,
        parts: DraftParts,
        prepared: Prepared,
        read: Callable[[str, AnsweredAs, Asker], Answered],
    ) -> None:
        self._parts = parts
        self._prepared = prepared
        self._read = read

    def write(
        self,
        *,
        words: str,
        asked_by: Asker,
        names: tuple[tuple[str, str], ...],
        message: str | None,
        kind: AnsweredAs | None,
    ) -> None:
        answered = None
        if message is not None and kind is not None:
            answered = self._read_or_refuse(message, kind, asked_by)
        with _not_made():
            run(self._parts.write, Asked(words, asked_by, names, answered))

    def revise(
        self,
        *,
        number: int,
        words: str,
        asked_by: Asker,
        names: tuple[tuple[str, str], ...],
        removes: tuple[str, ...],
    ) -> None:
        def read(message: str, kind: AnsweredAs) -> Answered:
            return self._read_or_refuse(message, kind, asked_by)

        order = self._parts.order(asked_by.request)
        with _not_made(number):
            # First with `latest`, so that the refusal of a mark the start kept untold moves it
            # (reviewer's round-6 low 4 on E4.3b).
            check_revisable(self._prepared, number, order, self._parts.latest)
            directed = revising(
                self._prepared,
                number,
                Change(words, asked_by, names, removes),
                read,
                order=order,
            )
            run(self._parts.revise, directed)

    def kept(self) -> tuple[KeptDraft, ...]:
        """Each kept draft with its subject and recipients marked as from others, an empty Cc or
        Bcc left out (meta's ruling B, 2026-12-23), and the label of each place he has not filled,
        marked the same way, since it may echo the message the draft answers."""
        kept: list[KeptDraft] = []
        for entry in self._prepared.list(Draft):
            draft = cast(Draft, entry.content)
            fields = [("subject", draft.subject), ("to", ", ".join(draft.to))]
            copies = (("cc", draft.cc), ("bcc", draft.bcc))
            fields += [(name, ", ".join(held)) for name, held in copies if held]
            fields += [("place", place.label) for place in draft.unfilled()]
            ready = entry.state is State.READY
            kept.append(KeptDraft(entry.number, ready, draft.answered_as, mark_from_others(fields)))
        return tuple(kept)

    def send(self, *, number: int, asked_by: Asker) -> Answer | Unfilled:
        try:
            sent = run(self._parts.send, sending(self._prepared, number, asked_by))
        except NotPrepared as error:
            return NotDone(Reason.NOT_FOUND_OR_INVALID, _gone(error))
        except NotSent as refused:
            return NotDone(Reason.NOT_FOUND_OR_INVALID, f"The draft was not sent: {refused}.")
        except PRODUCT_ERRORS as error:
            if after_the_create(error):  # He is told where the draft is (reviewer's medium 7).
                return in_his_drafts(answer_to(error), error)
            answer = answer_to(error)
            note = sent_note(error.marked) if isinstance(error, SentWent) else None
            if note is not None and isinstance(answer, MayHaveHappened):
                # It went, and its entry was marked as a done send's (round-3 medium 1).
                return replace(answer, text=f"{answer.text} {note}")
            return answer
        match sent:
            case PlacesOpen(places=places):
                return Unfilled(tuple(place.label for place in places))
            case Held(prompt=prompt, changed=changed):
                return Waiting(prompt, changed)
            case MarkedSent(result=MadeBefore(work=work), marked=marked):
                return AlreadyDone(None if work is None else work.finished, note=sent_note(marked))
            case MarkedSent(marked=marked):
                return Done(None, sent_note(marked))
            case MadeBefore(work=work):
                return AlreadyDone(None if work is None else work.finished)
            case Made():
                return Done(None)

    def _read_or_refuse(self, message: str, kind: AnsweredAs, asked_by: Asker) -> Answered:
        try:
            return self._read(message, kind, asked_by)
        except M365Error as error:
            raise DraftNotMade(f"{_NOT_READ}: {error}") from error
        except HiddenTextUnchecked as error:
            raise DraftNotMade(f"{_NOT_CHECKED}: {error}.") from error
        except NotImplementedError as error:
            raise DraftNotMade(f"{_NOT_CHECKED}, which cannot be done yet.") from error


def _gone(error: NotPrepared) -> str:
    """Why the entry `error` names is not a draft to send or revise: gone, or a scheduling request
    (reviewer's low 5 on E4.3b), which is answered at its own prompt, never sent as a draft."""
    if isinstance(error, NotADraft):
        return (
            f"Prepared work {error.number} is a scheduling request waiting for his answer, not a"
            " draft."
        )
    return entry_gone(error.number)


class _not_made:
    """Puts what a part raises in plain words for him, as `DraftNotMade`."""

    def __init__(self, number: int | None = None) -> None:
        self._number = number

    def __enter__(self) -> None:
        return None

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None, _: object) -> None:
        match error:
            case NotDrafted():
                raise DraftNotMade(f"The draft could not be made: {error}.") from error
            case NotKept():
                raise DraftNotMade(str(error)) from error
            case NotPrepared():
                raise DraftNotMade(_gone(error) + " So it was not revised.") from error
            case _:
                return None


class Core:
    """Made by `start`. The modules are its attributes so that the tests can reach them."""

    records: Records
    gate: Gate
    prepared: Prepared
    writes: Writes
    requests: Requests
    sessions: Sessions
    codes: Codes
    """The screen's secret and its one-use codes, made at each start."""
    prepared_view: PreparedView
    """The screen's prepared work, whose `changed` sends each open screen the list again."""
    limits: ClaudeLimits
    """The limits on unasked Claude use (E6.3), which `sessions` and the guard ask."""
    guard: Chain[ClaudeStep, Guarded]
    """`guard_unasked_claude`, built once for the chains of unasked work that will take it."""
    runs: Runs
    """The one `Runs`, built at the start: the runs in progress, which the stop word stops. A part
    that starts runs is given this one (group-runs design, Interface)."""
    setting_runs: dict[str, StartRun]
    """By a setting's ID, the starter of its run over items already on his account
    (`store_setting_change.StartRun`): S1's for the setting for categories on events (E8.6, part B), and
    `tag_people`'s over the people already in the records for the tag setting. A run of a setting with no starter here stays pending until one is added."""
    chains: dict[str, Chain[Any, Any]]
    """The chains the core can start by name (`start_chain`, `run_chain`). A chain built later is
    added here by its name, with no change to how it starts."""

    def __init__(self, folder: Path, routes: Routes, launcher: Listener) -> None:
        self._folder = folder
        self._routes = routes
        self._listeners: dict[str, Listener] = {"launcher": launcher}
        self._serving: list[threading.Thread] = []
        self._calls: list[threading.Thread] = []
        self._calls_lock = threading.Lock()
        self._existing_runs: list[Run] = []
        """S1's runs, which the stop stops; under `_calls_lock`. An ended one is kept, since
        `Runs.stop` does nothing to it, and there is one for each version of the setting that
        reaches existing items."""
        self._held: list[tuple[str, object]] = []
        """Each chain queued or running, by name with its input: a list, since one pair can be there
        twice and an input need not be hashable."""
        self._held_lock = threading.Lock()
        self._after_new_mail: dict[str, list[object]] = {}
        """For each message, what each take-up its guard refused while `new_mail` ran on it was
        started by, so that the take-up is started again once that run lets go (`_may_take_up`).
        Held under `_held_lock`."""
        self._stopping = threading.Event()
        self._clock: Callable[[], datetime] = lambda: datetime.now(UTC)
        self._timer: threading.Thread | None = None
        self._triggers: list[threading.Thread] = []
        """The delta pass's thread and the timers', which the stop ends before the stores close."""
        self._closers: list[Callable[[], None]] = []
        """Each store's `close`, in the order opened."""
        self._sessions_close: Callable[[], None] | None = None
        self._writes_close: Callable[[], None] | None = None
        """`Writes.close`, set once the writes exist, so that a failed start's stop runs without
        it."""
        self._dashboard: Serving | None = None
        self._own_addresses: tuple[str, ...] = ()
        self._his_addresses: Callable[[], tuple[str, ...]] = lambda: self._own_addresses
        """His mailbox's addresses as the gate and `deciding` take them: those `start` was given,
        then those read from his mailbox. `_build` sets it; `CategoryWork` is given its answer."""
        self._release_sign_ins: Callable[[], None] = lambda: None
        """`SignIns.release`, set once the launcher's `sign_ins` request is served, so that the stop
        ends each of its waits."""
        self._sign_ins_looked = threading.Event()
        """Set once the look at the sign-ins at the start has ended, or none is made, and set by the
        stop as well, so that no reading of the sign-ins holds up the dashboard's stop."""
        self._served = threading.Event()
        """Set once `_build` has started serving the pipes and the dashboard, which the first run's
        steps 5 and 6 need (`set-up-product.md`), and set by the stop as well, so that nothing waits
        for it past the stop."""
        self._start_triggers: Callable[[], None] = lambda: None
        """Starts the delta pass and the timers, once at most and not once the stop has begun.
        `_build` sets it; it starts nothing where the core is started without its triggers."""
        self._backfill_ended: threading.Event | None = None
        """Set once the account backfill setup started at this start has ended, however it ended;
        None where setup has started none."""
        self._catch_up_ended: threading.Event | None = None
        """Set once the catch-up this start began has ended, however it ended; None where it began
        none."""
        self.chains = {}

    @classmethod
    def start(
        cls,
        folder: Path,
        *,
        routes: Routes,
        protector: Protector,
        claude: Path,
        python: Path,
        work_folder: Path,
        dashboard_port: int,
        telling: Telling,
        inherited: Mapping[str, str],
        own_addresses: Sequence[str] = (),
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        triggers: bool = True,
    ) -> Core:
        """Takes `routes` over, and closes them where the start fails. Raises `AlreadyRunning` where
        the launcher's name for `folder` is taken, or the error that stopped the start, once all it
        opened is closed. `own_addresses` are his mailbox's addresses, which the gate gives
        `deciding` for R-182's test of whether an address is outside his organisation. With
        `triggers` false, the catch-up at the start, the delta pass and the timers do not start, so
        that nothing but what a test asks for reaches his account; the journeys start a core so."""
        folder.mkdir(parents=True, exist_ok=True)
        try:
            # Opened first, so that a second core goes no further; served only after `start_core`.
            launcher = listen(pipe_name(folder, "launcher"))
        except OSError as taken:
            routes.close()
            raise AlreadyRunning(
                f"the launcher's name for {folder} is taken, by another core or another program"
            ) from taken
        core = cls(folder, routes, launcher)
        core._own_addresses = tuple(own_addresses)
        try:
            core._build(
                protector,
                claude,
                python,
                work_folder,
                dashboard_port,
                telling,
                inherited,
                clock,
                triggers,
            )
        except BaseException:
            core.stop()
            raise
        return core

    def _build(
        self,
        protector: Protector,
        claude: Path,
        python: Path,
        work_folder: Path,
        dashboard_port: int,
        telling: Telling,
        inherited: Mapping[str, str],
        clock: Callable[[], datetime],
        triggers: bool,
    ) -> None:
        routes, closers = self._routes, self._closers
        stores = self._folder / "stores"
        stores.mkdir(exist_ok=True)
        # Only the owners may open a store, so a store exists where the folder holds any file.
        stores_exist = any(stores.iterdir())
        secrets_folder = SecretsFolder(self._folder / "secrets", protector)
        # Hidden from here down, so that no traceback prints the key (store engine design).
        key = Hidden(secrets_folder.store_key(stores_exist=stores_exist))
        refused: list[StoreRefused] = []

        def opened[T: _Closes](open_store: Callable[[], T]) -> T | None:
            """Each store is opened before any refusal is raised, so that he is told of every
            refused store at once (meta's review of E6.7 round 4, "Refused stores")."""
            try:
                store = open_store()
            except StoreRefused as refusal:
                refused.append(refusal)
                return None
            closers.append(store.close)
            return store

        # Read through `writes`, which is made below, and only once first needed.
        read_addresses = KeptAddresses(lambda: own_addresses(self.writes.submit, Asker()))

        def his_addresses() -> tuple[str, ...]:
            """The addresses `start` was given, then those read from his mailbox, each once."""
            return _each_once((*self._own_addresses, *read_addresses()))

        self._his_addresses = his_addresses
        records = opened(lambda: open_records(stores, key))
        settings_store = opened(lambda: SettingsStore.open(stores, key, clock, widens=needs_prompt))
        if settings_store is not None:
            # Before anything reads it, so that a new store holds every first default and an
            # update's comparison sees every value (settings decisions 2026-12-22-2, second
            # entry); `_record_settings` below records them.
            settings_store.fill_if_new()
        settings_read = None if settings_store is None else Current(settings_store)
        # The gate only keeps the records and settings it is given until a call: where either
        # store is refused, the gate's own store is still opened to check it, and is closed with
        # the rest.
        gate = opened(
            lambda: Gate.open(
                stores,
                key,
                records or cast(Records, None),
                clock,
                self._start_call,
                settings=settings_read,
                own_addresses=his_addresses,
                named_values=settings_read,
            )
        )
        prepared = opened(lambda: Prepared.open(stores, key, clock=clock))
        if (
            records is None
            or settings_store is None
            or settings_read is None
            or gate is None
            or prepared is None
        ):
            raise StoresRefused(tuple(refused))
        self.records, self.gate, self.prepared = records, gate, prepared
        # Where the prepared store cannot keep that a send ended unknown, the gate keeps it for the
        # next start (reviewer's round-8 medium 2 on E4.3b).
        prepared.keep_unknown_with(gate.record_send_unknown)
        self.settings = settings_store
        """The one settings store the core opens; a part that needs it is given this one."""
        self.setting_runs = {}
        self.settings_read = settings_read
        """The one reader of his settings and named values: the store's, or the first default for a
        row an update adds until settings' update step stores it. It reaches `deciding` through the
        gate, the gate's own named values, the word matcher, the chat's text and the dashboard."""
        processes = SessionProcesses()
        secret = new_secret()
        endpoints = Endpoints(
            relay=new_pipe_name(self._folder, "relay"), hooks=new_pipe_name(self._folder, "hooks")
        )
        launches = Launches.write(
            claude=claude,
            python=python,
            core_folder=self._folder,
            work_folder=work_folder,
            endpoints=endpoints,
            secret=secret,
            inherited=inherited,
            waiting_model=MODELS["waiting_session"],
            background_model=MODELS["background_session"],
        )
        # Opened once the check that it lies apart from the core's folder has passed. Which of its
        # files are saved attachments is kept in the core's folder, where no session writes.
        files = WorkFolder(work_folder, saves=self._folder / "saved-attachments.json")
        self.writes = Writes(
            gate=self.gate,
            records=self.records,
            signins=routes.signins,
            mgraphctl=routes.mgraphctl,
            softeria=routes.softeria,
            exchange=routes.exchange,
            clock=clock,
            work_folder=files,
            settings=self.settings_read,
            # Apart, so that a sender that is not the configured address is refused as not his only
            # where his mailbox's addresses were read (reviewer's review of E4.3's round 5, item 1).
            own_addresses=read_addresses,
            configured_addresses=self._own_addresses,
            # No `unasked_action` yet: nothing maps a setting's run to its setting or reads an
            # item's facts, so `submit_unasked` prompts him for a gated write and refuses any other.
            # Once it is wired, a setting whose row covers DELETE approves an unasked delete of an
            # event alone with no prompt, as settings approve gated rows by design; until then such
            # a delete waits for him (meta's review of 393597c, item 3).
            decide=lambda action: deciding.decide(action, self.settings_read, his_addresses()),
        )
        # mgraphctl's and softeria's renewals are `writes.renew`, which the routes' `SignIns`, made
        # before `Writes`, takes late (sign-ins design, Interface, `renewals`).
        routes.program_renewals.bind(self.writes.renew)
        self._writes_close = self.writes.close
        # `sessions` is made below; it is asked only once a held call ends.
        self.news = SessionNews(
            he_types_in=lambda session: self.sessions.he_types_in(session), effect_of=effect_of
        )
        self.requests = Requests(
            submit=self.writes.submit,
            prepared=self.prepared,
            tell_him=held_ended(self.news.held_ended, telling.held_ended),
            work_folder=files,
            sends_a_draft=lambda command: draft_sent(command) is not None,
            submit_unasked=self.writes.submit_unasked,
            marks=RecordsMarks(self.records, clock),
        )
        # A held send whose prompt closes unmade ends its hold on the draft (reviewer's high 2).
        self.gate.on_unmade(self.requests.held_call_unmade)
        # A held send the sweep asks anew waits at its new prompt (reviewer's round-2 low 1).
        self.gate.on_asked_anew(self.requests.held_call_asked_anew)
        # His approval of a held send is known before its hand-over (reviewer's round-14 medium 1).
        self.gate.on_approved(self.requests.held_call_approved)
        self._clock = clock
        self.limits = ClaudeLimits(on_stop=self._on_stop, on_clear=self._on_clear, clock=clock)
        self._record_settings()
        self.sessions = Sessions(
            launches=launches,
            processes=processes,
            records=self.records,
            at_once=background_sessions_at_once(self.settings),
            clock=clock,
            limits=self.limits,
            max_turns=background_session_max_turns(self.settings),
            leave_waiting=self._leave_job_waiting,
            leave_for_him=self.leave_for_him,
        )
        self.guard = guard_unasked_claude(
            limits=self.limits,
            needs_him=routes.signins.needs_him,
            leave_waiting=self._leave_step_waiting,
            leave_for_him=self.leave_for_him,
        )
        self.chains[TAKE_UP] = take_up_left_items(
            self.records,
            guard=self._may_take_up,
            start=self._run_for_take_up,
            leave_for_him=self.leave_for_him,
            clock=clock,
        )
        self.chains[TAKE_IN] = take_in_account(
            intake_reads(self.writes.submit, lambda: self._own_addresses, self.records),
            self.records,
            intake_follow_ons(self.start_chain),
            clock=clock,
        )
        self.judgement = Judgement(
            sessions=self.sessions,
            records=self.records,
            clock=clock,
            limits=self.limits,
            settings_read=self.settings_read,
        )
        """The one `Judgement`, which the triage chains ask (E9.6 outcome 2)."""
        self._moved_out = MovedOut()
        triage = self._triage_steps()
        self.chains[MOVE_MARKETING] = move_marketing_out_of_inbox(triage)
        self.chains[SORT_BY_NEED] = sort_by_need(triage)
        self.scheduling: SchedulingSteps = self._scheduling_steps()
        """`check_scheduling_request`'s steps over the core's parts, built once (E9.2 batch 1)."""
        self.chains[CHECK_SCHEDULING] = check_scheduling_request(self.scheduling)
        self.new_mail_work = new_mail_work(self._moved_out.take, self.records, self.prepared)
        """Step 12's builders, one per chain of `WORK`."""
        self.chains[NEW_MAIL] = new_mail(self._new_mail_steps())
        self.chains[TAG_PEOPLE] = tag_people(
            lambda: self.settings_read.setting(TAG_ROW), self.records, clock
        )
        changes = find_changes(
            find_changes_reads(self.writes.submit),
            self.records,
            self.start_chain,
            self.chain_running,
            clock,
            contacts_held=partial(routes.signins.needs_him, SignIn.SOFTERIA),
        )
        delta = Polling(
            lambda: _ran(changes),
            delta_interval(self.settings_read),
            needs_him=routes.signins.needs_him,
        )
        self._sessions_close = self.sessions.close
        # `release` is not given to `gate.on_release`: groups are off in 0.1.0 (`GROUPS_ON`), and
        # it is 0.2's. No maker has a check or a hook yet, so `checks` and `answered` are empty.
        self.runs = Runs(
            submit=self._run_submit,
            gate=self.gate,
            records=self.records,
            alert=self._alert_now,
            offer_setting=_offer_setting_not_built,
            report_run=_report_run_not_built,
            clock=clock,
            read=self.writes.read_before,
            alert_due=self._setting_alert_due,
        )
        runs = self.runs
        # Each start opens a setting's run of `self.runs`, so they are registered once it exists.
        self.chains[CATEGORIES] = Chain(
            CATEGORIES,
            Step(
                "categorise_event_in_a_setting_run",
                "run put_categories_on_events on the event in a setting's run",
                self._categorise,
                ChainKind.SUB_CHAIN,
            ),
            {},
        )
        self.chains[CATEGORIES_ROW] = Chain(
            CATEGORIES_ROW,
            Step(
                "categorise_left_event_again",
                "read the event left for its check again and categorise it",
                self._categorise_left_event,
                ChainKind.SUB_CHAIN,
            ),
            {},
        )
        # S1: a stored version of the setting that reaches existing items starts one run over the
        # events already on his calendars (E8.6, part B). Its claims live in the settings store.
        self.setting_runs[CATEGORIES_ROW] = self._in_own_thread(
            existing_events_starter(
                submit=self.writes.submit,
                open_run=self._open_existing_run,
                category_work=self._existing_events_work,
                own_addresses=self._read_own_addresses,
                started=self.settings,
                clock=clock,
            )
        )
        # The run over the people already in the records, for a version of the tag setting that
        # reaches existing items (meta's ruling of 2026-12-24 22:00 on lane-b's J4 finding).
        self.setting_runs[TAG_ROW] = self._in_own_thread(
            existing_people_starter(
                self.records, self.settings, clock, stopping=self._stopping.is_set
            )
        )
        self._alert_runs_cut_short()
        shown = Shown()
        words = WordMatcher(
            self.gate,
            self.records,
            shown,
            clock,
            stop=lambda: (
                len(s := runs.stop_all()),
                any(r.not_taken_back for r in s),
                tuple(item for r in s for item in r.under_way),
            ),
            words=self.settings_read,
        )
        chat_text = ChatText(self.gate.open_prompts, shown, words=self.settings_read)
        prompts = Prompts(
            words=words,
            requests=self.requests,
            he_types_in=self.sessions.he_types_in,
            follow=self.sessions.follow,
            moved_on=chat_text.moved_on,
            news=self.news,
        )
        parts = draft_parts(
            self.prepared,
            self.writes.submit,
            self.sessions,
            # Built below; looked up when a place is shown.
            lambda: self.prepared_view.changed(),
            order=self.requests.order_of,
            latest=self.requests.last_number,
        )
        drafting = Drafting(
            DraftRuns(parts, self.prepared, read_answered(self.writes.submit)),
            tell_him=telling.said,
            start=lambda work: self._start_thread(work, "core-draft", unless_stopping=True),
        )
        # His answer to FR-72's prompt for a setting or named value, from any route that opens one,
        # is stored by `setting_answered` (W12 T1: no part gave the gate this step).
        self.gate.on_setting_answer(
            setting_answered(
                self.settings, self.records, clock, gate=self.gate, runs=self.setting_runs
            )
        )
        # His answer to an update's prompt is stored and recorded by `confirm_after_update`'s
        # step 4; the gate then releases the calls it held (`setting-answers.md`).
        self.gate.on_update_answer(update_answered(self.settings, self.records, clock))
        folders = WellKnownFolders(self.writes.submit)
        tools = Tools(
            requests=self.requests,
            files=files,
            jobs=self.sessions,
            records=self.records,
            summarise=summarise_join(self.writes.submit, self.sessions.start),
            clock=clock,
            settings=_SettingOffers(self.settings, self.records, self.gate, clock),
            settings_read=self.settings_read,
            drafting=drafting,
            mailbox=self._own_addresses[0] if self._own_addresses else "",
            well_known_folders=folders,
        )
        pipes = Pipes(secret=secret, sessions=processes, records=self.records, clock=clock)

        setup = self._folder / "setup"
        self._register_set_up(setup, clock)
        self._start_triggers = self._triggers_once(delta) if triggers else lambda: None
        try:
            ended_before = (setup / SET_UP_ENDED).exists()
        except OSError:
            # `start_core` logs that `setup\` cannot be read; setup is then not known to have ended.
            ended_before = False
        first_run_started = False

        def start_set_up() -> bool:
            nonlocal first_run_started
            first_run_started = self.start_chain(SET_UP, FirstRun())
            return first_run_started

        writes, requests, gate = self.writes, self.requests, self.gate
        sends = SendsAtStart(writes, gate, self.prepared, telling.cut_off)

        def resume() -> None:
            """Hands back the calls he approved before the stop, and puts off again each read of a
            sent copy still pending then, which the records kept (`docs/design/sends.md`, step 4).
            First the held sends of prepared drafts are held again from the gate's held calls, and
            each other send the store keeps is marked from how the gate says it ended, before any
            is handed back and before any tool is served (reviewer's round-2 high 1, round-3
            mediums 2 and 3)."""
            requests.hold_again(gate.held_calls())
            sends.mark_again(requests)
            writes.resume_held(requests.held_call_ended, requests.refused_held)
            writes.resume_sent_copy_reads()

        chain = start_core(
            self.gate.mark_cut_off,
            sends.tell_cut_off,
            resume,
            setup=setup,
            start_set_up=start_set_up,
            update_settings=settings_update_step(self.settings, self.records, self.gate, clock),
            # Only where setup had ended before this start: on a first start the backfill is the
            # read, and a catch-up beside it would read his whole account again.
            start_catch_up_intake=self._start_catch_up_intake if triggers and ended_before else None,
            clock=clock,
            look_in_sent_items=writes.look_for_cut_off,
        )
        run(chain, None)

        self._release_sign_ins = self._routes.signins.release
        self._listeners["relay"] = listen(endpoints.relay)
        self._listeners["hooks"] = listen(endpoints.hooks)
        serves = {
            "launcher": pipes.launcher(
                {
                    "code": lambda _: {"code": self.codes.new_code(), "port": dashboard_port},
                    # Each client is served in a thread of its own (`pipes.serve`), so a request
                    # that waits holds up no other; the stop ends its wait (`SignIns.release`).
                    "sign_ins": launcher_sign_ins(self._routes.signins, self._sign_ins_looked),
                    # The install's newsletter folder, made through the gate (project R-122).
                    "marketing_folder": launcher_marketing_folder(self.writes.submit),
                }
            ),
            "relay": pipes.relay(ToolServer(tools).serve),
            "hooks": pipes.hooks(
                {"prompt": prompts.take, "tool_text": chat_text.take}
            ),
        }
        self.codes = Codes(clock)
        # One panel, so that the listen control types into the session the panel shows.
        panel = Panel(self.sessions)
        bodies = Bodies()
        self.prepared_view = PreparedView(
            self.prepared,
            bodies,
            stamp_of=_stamp_of,
            concern_of=concerns_in(self.records.find_item_concern),
            subject_of=subjects_in(self.records.find_item_subject),
        )
        prepared_view = self.prepared_view
        # Among the closers, which run last first, so it stops before `prepared` closes.
        closers.append(self.prepared.listen(lambda _: prepared_view.changed()))
        self._look_at_sign_ins(triggers)
        routes = [
            panel.route(),
            *PromptsView(self.gate, shown).routes(),
            *Listen(panel.type_in).routes(),
            # The item reader is passed in once its part exists (E7.2).
            *HistoryView(self.records, dashboard_reverse_tag(self.records, clock), bodies).routes(),
            *ContactsView(
                dashboard_contacts(self.writes.submit), set_up_ended=dashboard_set_up_ended(setup)
            ).routes(),
            # The item reader is passed in once its part exists (E7.2).
            *self.prepared_view.routes(),
            *LookupsView(self.records, well_known_folders=folders).routes(),
            *ReportsView().routes(),
            *self._settings_routes(secrets_folder, clock),
            bodies.route(),
        ]
        self._dashboard = serve_dashboard(
            dashboard_app(self.codes, dashboard_port, routes=routes), dashboard_port
        )
        for part in _PARTS:
            thread = threading.Thread(
                target=serve, args=(self._listeners[part], serves[part]), name=f"core-{part}"
            )
            thread.start()
            self._serving.append(thread)
        self._served.set()
        self._timer = threading.Thread(target=self._each_minute, name="core-minute", daemon=True)
        self._timer.start()
        if not triggers:
            return
        if ended_before:
            self._start_triggers_after_catch_up()
        elif first_run_started:
            _log.info(
                "the delta pass and the timers start once set_up_product's run returns and its"
                " account backfill ends"
            )
        else:
            _log.warning(
                "the delta pass and the timers do not start: setup's first run has neither ended well"
                " nor started at this start"
            )

    def _start_catch_up_intake(self) -> None:
        """Starts `take_in_account` with `CoreStart` for the time the product was not running, and
        returns at once (`start-core.md`, step 8; records R-70), keeping in `_catch_up_ended` the
        event set when that run ends. A start that starts nothing, as for the stop, or raises, is
        logged by its kind, and leaves no event, so that the triggers start at once and the delta
        pass reads from the marks kept."""
        ended = threading.Event()
        try:
            started = self.start_chain(TAKE_IN, CoreStart(), when_ended=ended.set)
        except Exception as error:  # noqa: BLE001 - the core goes on starting.
            _log.error("the catch-up could not be started (%s)", type(error).__name__)
            return
        if started:
            self._catch_up_ended = ended
        else:
            _log.warning("the catch-up started nothing")

    def _start_triggers_after_catch_up(self) -> None:
        """Starts the delta pass and the timers once the catch-up `_start_catch_up_intake` started
        has ended, whether well or not, so that the start and the pass never read from two marks of
        one thing (`docs/areas/records/design/take-in.md`, "The readers"); at once where none was
        started. The wait is in a thread of its own, so that the core's start goes on."""
        ended = self._catch_up_ended
        if ended is None:
            self._start_triggers()
            return

        def after() -> None:
            ended.wait()
            if self._stopping.is_set():
                _log.warning("the core is stopping; the delta pass and the timers do not start")
                return
            try:
                self._start_triggers()
            except Exception as error:  # noqa: BLE001 - only the triggers failed.
                _log.error(
                    "the delta pass and the timers could not be started after the catch-up (%s);"
                    " they stay off for this start",
                    type(error).__name__,
                )

        self._start_thread(after, "core-after-catch-up", unless_stopping=True)

    def _triggers_once(self, delta: Polling) -> Callable[[], None]:
        """Starts the delta pass and the timers at the first call, and nothing at a later one. The
        timers' kinds are read then, from his settings as they stand after the first run, and
        before either thread starts: a read that raises starts neither, and reaches the caller."""
        once = threading.Lock()
        started = False

        def start() -> None:
            nonlocal started
            with once:
                if started:
                    return
                started = True
            # Read before either thread starts, so that a failed read starts neither.
            timer_kinds = (*KINDS, *setting_kinds(self.settings_read.settings()))
            self._start_trigger(delta.run, "core-delta")
            self._start_trigger(lambda stop: self._run_timers(stop, timer_kinds), "core-timers")

        return start

    def _register_set_up(self, setup: Path, clock: Callable[[], datetime]) -> None:
        """Registers `set_up_product` under `SET_UP`, unless `store_setting_change` is not built
        yet; then `start_chain` starts nothing and no `SET_UP_ENDED` is written, so that a later
        start tries again (`start-core.md`, extension 11c)."""
        try:
            store_change = store_setting_change(
                self.settings, self.records, self.gate, clock, runs=self.setting_runs
            )
        except NotImplementedError:
            _log.warning(
                "setup is not wired: store_setting_change is not built; set_up_product is not"
                " registered"
            )
            return
        settings = self.settings
        self.chains[SET_UP] = self._first_run_chain(
            set_up_product(
                store_change,
                start_account_backfill=self._start_account_backfill,
                is_stored=lambda change: stored(settings, change),
            )
        )

    def _start_account_backfill(self, start: Setup) -> None:
        """Starts `take_in_account` on `start` and returns at once (`set-up-product.md` step 3;
        records R-69), and keeps in `_backfill_ended` the event set when that run ends. Raises where
        `start_chain` says it started nothing, as for the stop or a chain not registered, so that
        `set_up_product` lists the step among its failed starts and the core writes no
        `SET_UP_ENDED` (`start-core.md`, extension 10a)."""
        ended = threading.Event()
        if not self.start_chain(TAKE_IN, start, when_ended=ended.set):
            raise RuntimeError("the account backfill did not start")
        self._backfill_ended = ended

    def _run_timers(self, stop: threading.Event, kinds: Sequence[Kind]) -> None:
        """The timers' thread: `run_due` every `LOOK_EVERY_SECONDS` until `stop` is set. `Timers` is
        built at the first look at which his zone is read; until then no timer runs. A zone read
        that fails is tried again after `zone_retry_wait`, doubled on each failure up to a cap, so
        that a mailbox that keeps refusing it is not read every 30 seconds without end (E9.2's drift
        finding B9; triggers design, "When a step fails"). A wait for his sign-in makes no read, so
        it does not lengthen the wait."""
        timers: Timers | None = None
        failed = 0
        while not stop.is_set():
            wait = float(LOOK_EVERY_SECONDS)
            if timers is None:
                built = self._timers_in_his_zone(kinds)
                if built is _ZONE_READ_FAILED:
                    failed += 1
                    wait = zone_retry_wait(failed)
                elif isinstance(built, Timers):
                    timers = built
            if timers is not None:
                try:
                    timers.run_due()
                except Exception:
                    _log.exception("the timers could not look")
            stop.wait(wait)

    def _timers_in_his_zone(self, kinds: Sequence[Kind]) -> Timers | object | None:
        """`Timers` in his mailbox's zone; None where his sign-in holds the read; or
        `_ZONE_READ_FAILED`, logged by its kind only, where the read failed. No store holds the zone,
        so it is read from M1."""
        needs_him = self._routes.signins.needs_him
        if needs_him(SignIn.MGRAPHCTL):
            _log.warning("his zone cannot be read while a sign-in needs him; no timer runs yet")
            return None
        try:
            zone = mailbox_zone(self.writes.submit, TIMERS_ASKED_BY)
        except Exception as error:
            _log.warning("his zone could not be read (%s); no timer runs yet", type(error).__name__)
            return _ZONE_READ_FAILED
        return Timers(
            kinds,
            self.start_chain,
            RecordsLastRuns(self.records),
            clock=self._clock,
            zone=zone,
            needs_him=needs_him,
        )

    def _start_trigger(self, runs: Callable[[threading.Event], None], name: str) -> None:
        """Starts a trigger's loop in a core thread that returns once the stop has begun. Nothing
        starts once the stop has begun: looked at under the lock the stop takes to list the
        triggers, since the first run starts them from its own thread, so that a trigger is either
        in the stop's list or not started at all."""
        thread = threading.Thread(target=runs, args=(self._stopping,), name=name)
        with self._calls_lock:
            if self._stopping.is_set():
                _log.warning("the core is stopping; %s is not started", name)
                return
            self._triggers.append(thread)
            thread.start()

    def _first_run_chain(self, set_up: Chain[FirstRun, SetUp]) -> Chain[FirstRun, SetUp | None]:
        """`set_up` as the core registers it: its run waits until the pipes and the dashboard are
        served (`_served`), because `start_core` starts it before they are. A run that returns and
        is judged good writes `SET_UP_ENDED`; then the delta pass and the timers start once the
        account backfill it started has ended, so that the first pass reads his whole account
        neither before setup has run nor beside that backfill (E8.5; meta's ask, E9.4
        "Architecture notes"; `start-core.md`, extension 10a)."""

        def when_served(first: FirstRun) -> SetUp | None:
            self._served.wait()
            if self._stopping.is_set():
                # With no `SET_UP_ENDED`, the next start runs setup (`start-core.md`, 10a).
                _log.warning("the core is stopping; set_up_product runs nothing")
                return None
            try:
                done = run(set_up, first)
            except Exception as error:
                # `set_up_product` has logged the step by name. Raised again, so that `start_chain`
                # logs the chain's failure as it does any chain's.
                _log.error(
                    "set_up_product failed (%s); the delta pass and the timers stay off until setup"
                    " succeeds, and the next start runs setup again",
                    type(error).__name__,
                )
                raise
            if BACKFILL in done.failed_starts or self._stopping.is_set():
                # Without its backfill, or cut off by the stop, setup has not done its work, and a
                # second run is safe: `is_stored` keeps the defaults already stored
                # (`start-core.md`, extension 10a).
                _log.error(
                    "set_up_product's run %s; the delta pass and the timers stay off for this start,"
                    " and the next start runs setup again",
                    "did not start the account backfill"
                    if BACKFILL in done.failed_starts
                    else "was cut off by the stop",
                )
                return done
            # A run with another failure, such as a first default not stored, has returned too:
            # setup carries on past it, so it must not make every start rerun setup.
            self._mark_set_up_ended()
            # The delta pass, finding no marks, would read his whole account again beside a
            # backfill that still runs, so the triggers wait for its end, good or not.
            if self._backfill_ended is not None:
                self._backfill_ended.wait()
            if self._stopping.is_set():
                _log.warning("the core is stopping; the delta pass and the timers do not start")
                return done
            try:
                self._start_triggers()
            except Exception as error:  # noqa: BLE001 - setup succeeded; only the triggers failed.
                _log.error(
                    "set_up_product's run returned, but the delta pass and the timers could not be"
                    " started (%s); they stay off for this start",
                    type(error).__name__,
                )
            return done

        return Chain(
            SET_UP,
            Step("set_up_product_once_served", "set_up_product", when_served, ChainKind.SUB_CHAIN),
            {},
        )

    def _mark_set_up_ended(self) -> None:
        """Writes `SET_UP_ENDED` with the time, by a temporary file and `os.replace`, so that a
        start reads either the whole mark or none (`start-core.md`, extension 10a). A failure is
        logged by its kind, and by the mark's name alone, since the full path names him; setup
        ended well, so this start goes on, and the next one runs setup again."""
        mark = self._folder / "setup" / SET_UP_ENDED
        written = mark.with_name(f"{SET_UP_ENDED}.tmp")
        try:
            mark.parent.mkdir(parents=True, exist_ok=True)
            written.write_text(json.dumps({"at": self._clock().isoformat()}), encoding="utf-8")
            os.replace(written, mark)
        except OSError as error:
            _log.error(
                "%s could not be written (%s); the next start runs setup again",
                SET_UP_ENDED,
                type(error).__name__,
            )

    # The limits, the guard and the chains started by name (E6.3, wave 3).

    def start_chain(
        self, name: str, because: object, *, when_ended: Callable[[], None] | None = None
    ) -> bool:
        """Starts the chain of that name on `because` in a thread the stop waits for, and returns at
        once (`edge_triggers.StartChain`), saying whether the chain's thread started, which
        `start_core`'s step 11 reads (`start-core.md`, extension 11c). A chain the core does not know,
        one not built yet, is logged by name and skipped, as `StartChain` sets, so that a timer's loop
        goes on. A raise from the thread's start reaches the caller, with the hold let go, since
        callers such as `find_changes` and the timers read it as nothing started and try again;
        `start_core` reads it the same way. An error of the chain is logged by its kind only, because
        its text could hold an item's. `when_ended` is called in the chain's thread once its run has
        ended, whether it returned or raised, and never where no thread started."""
        if self._stopping.is_set():
            _log.warning("the core is stopping; the chain %s is not started", name)
            return False
        chain = self.chains.get(name)
        if chain is None:
            _log.warning("the chain %s is not built yet; not started", name)
            return False

        # Held before the thread starts, so that the caller's next `chain_running` sees it.
        held = self._hold(name, because)

        def runs() -> None:
            try:
                self._run_named(name, chain, because)
            except Exception as error:
                _log.error("the chain %s failed (%s)", name, type(error).__name__)
            finally:
                try:
                    self._let_go(held)
                finally:
                    # Called even where letting the hold go raises, since the first run waits on
                    # it before starting the triggers.
                    if when_ended is not None:
                        when_ended()

        started = False
        try:
            started = self._start_thread(runs, f"core-chain-{name}", unless_stopping=True)
        finally:
            if not started:  # Refused for the stop, or the thread's start raised.
                self._let_go(held)
        if not started:
            _log.warning("the core is stopping; the chain %s is not started", name)
        return started

    def run_chain(self, name: str, because: object) -> None:
        """Runs the chain of that name on `because` in the caller's thread, and lets its errors reach
        the caller, as `take_up_left_items` needs of its `start` (`CheckCouldNotComplete`). Raises
        `KeyError` for a name the core does not know, and `CoreStopping` once the core's stop has
        begun, so that take-up leaves the item again while the stores, closed last, are still open."""
        if self._stopping.is_set():
            raise CoreStopping(name)
        chain = self.chains[name]
        held = self._hold(name, because)
        try:
            self._run_named(name, chain, because)
        finally:
            self._let_go(held)

    def _run_named(self, name: str, chain: Chain[Any, Any], because: object) -> None:
        """Runs the chain, keeping what started a take-up run for its guard (`_RESUMED`). Once a
        take-up's run returns, the `new_mail` runs it started are let go (`_DEFERRED`), and each
        take-up refused meanwhile for their messages is started again. A `new_mail` run ended by
        `MessageGone` has taken up its row and logged the message's ID, so it returns as finished:
        `start_chain` logs no failure and take-up's `start` counts it started (lane-a's note 2251)."""
        if name != TAKE_UP:
            try:
                run(chain, because)
            except MessageGone:
                return
            return
        before = _RESUMED.set(because)
        kept: list[tuple[str, object]] = []
        held_back = _DEFERRED.set(kept)
        try:
            run(chain, because)
        finally:
            _DEFERRED.reset(held_back)
            _RESUMED.reset(before)
            again: list[object] = []
            for each in kept:  # `_let_go` adds none once the run's steps have returned.
                again.extend(cause for cause in self._release(each) if cause not in again)
            self._start_take_ups(again)

    def _run_for_take_up(self, name: str, because: object) -> None:
        """The take-up chain's `start`: `run_chain`, except that a run ended by hidden text that
        cannot be checked counts as started, since `_read_arrival` has left the message for him
        and taken up its row; take-up would otherwise leave it for him again as failed twice
        (review FS's F1)."""
        try:
            self.run_chain(name, because)
        except CheckCouldNotComplete as error:
            if isinstance(error.__cause__, HiddenTextUnchecked):
                return
            raise

    def chain_running(self, name: str, given: object) -> bool:
        """Whether a chain of that name, on an input equal to `given`, is queued or running, having
        been started by `start_chain` or `run_chain` (`find_changes`' `running`). `CatchUp`,
        `CoreStart` and `ChangeFound` are frozen dataclasses, so they compare by value. The start's
        catch-up (`_start_catch_up_intake`) runs as `CoreStart`.

        A `new_mail` run that a take-up started counts as running until that take-up returns, not
        only until the run itself ends: `_let_go` keeps an entry equal to it in its place, which
        `_run_named` lets go once the take-up's run returns (review FT's 2; review FW's F3)."""
        with self._held_lock:
            held = list(self._held)
        return any(each == name and because == given for each, because in held)

    def _hold(self, name: str, because: object) -> tuple[str, object]:
        """Adds the chain to those queued or running; returns the entry, for `_let_go`."""
        entry = (name, because)
        with self._held_lock:
            self._held.append(entry)
        return entry

    def _let_go(self, entry: tuple[str, object]) -> None:
        """Removes that entry itself, not one equal to it. Where it is the last `new_mail` run on a
        message whose row a take-up's guard refused meanwhile, that take-up is started again
        (`_may_take_up`): the stop's clearing or the sign-in's renewal that started it may not come
        again.

        A `new_mail` run inside a take-up's run is not removed but replaced by an entry equal to it,
        kept in `_DEFERRED`, which `_run_named` lets go once the take-up's run returns: until then
        its message counts as going (review FT's 2)."""
        name, because = entry
        kept = _DEFERRED.get()
        if kept is not None and name == NEW_MAIL and isinstance(because, NewMail):
            in_its_place = (name, because)  # Equal to `entry`, but not it.
            with self._held_lock:
                self._held[self._held_at(entry)] = in_its_place
                kept.append(in_its_place)
            return
        self._start_take_ups(self._release(entry))

    def _held_at(self, entry: tuple[str, object]) -> int:
        """Where that entry itself is in `_held`; called under `_held_lock`."""
        return next(at for at, each in enumerate(self._held) if each is entry)

    def _release(self, entry: tuple[str, object]) -> list[object]:
        """Removes that entry itself; returns what started each take-up to start again, where it was
        the last `new_mail` run on its message (`_let_go`)."""
        name, because = entry
        again: list[object] = []
        with self._held_lock:
            del self._held[self._held_at(entry)]
            if name == NEW_MAIL and isinstance(because, NewMail) and entry not in self._held:
                for resumed in self._after_new_mail.pop(because.message, []):
                    if resumed not in again:
                        again.append(resumed)
        return again

    def _start_take_ups(self, causes: Sequence[object]) -> None:
        """Starts the take-up chain on each cause; an error is logged by its kind."""
        for resumed in causes:
            try:
                self.start_chain(TAKE_UP, resumed)
            except Exception as error:
                _log.error("the take-up chain could not be started (%s)", type(error).__name__)

    def _on_stop(self, stop: StopNow) -> None:
        """`ClaudeLimits`' `on_stop`, called from a session's reading thread. An error is logged by its
        kind and does not reach the limits."""
        try:
            self._alert_in_thread(stop)
        except Exception as error:
            _log.error("the alert for a stop could not be started (%s)", type(error).__name__)

    def _on_clear(self, stop: StopNow) -> None:
        """`ClaudeLimits`' `on_clear`: the take-up chain takes up what the stop left (E6.3 check 7)."""
        try:
            self.start_chain(TAKE_UP, stop)
        except Exception as error:
            _log.error("the take-up chain could not be started (%s)", type(error).__name__)

    def leave_for_him(self, item: str, kind: str, why: str | LeftForHimReason) -> None:
        """The `leave_for_him` chain for the guard, `take_up_left_items` and `Sessions`, which give
        the item's identity, its kind as the records name it, and why. The why maps to a reason
        through `LEFT_FOR_HIM_REASONS`. The item is shown as its recorded happenings show it
        (`Records.find_item_shown`); where the records cannot show it, that is logged and it is
        shown with the kind the caller gave, no title and the clock's time, so that it is still
        left. Its kind is never made up (meta's review of the join, item 3): an item the records
        cannot show and whose kind is neither a message nor an event, the only kinds a mark can
        show, raises `CannotLeaveForHim`, so that take-up leaves it again and the guard and
        `Sessions` log it as any failed mark (meta's review of the join's fixes, item 3).

        These callers act outside a run, so the run ID is empty, and none gives a setting ID yet,
        so the setting ID is None: the item is marked left and no alert is sent. `alert` is built
        as the stop's alert is, so that it is right once a setting ID reaches here."""
        reason = _left_for_him_reason(why)
        shown = self.records.find_item_shown(item)
        if not isinstance(shown, ItemShown):
            _log.warning(
                "the records cannot show the item %s left for him (%s)",
                item,
                "no one such message or event with a time" if shown is None else shown.why,
            )
            if kind not in ShownKind:
                raise CannotLeaveForHim(f"an item of kind {kind!r} cannot be marked left for him")
            shown = ItemShown(ShownKind(kind), "", self._clock())
        leaving.leave_for_him(
            self.records,
            "",
            None,
            item,
            shown,
            reason,
            False,
            alert_field=False,
            alert=self._alert_now,
            clock=self._clock,
        )

    # `put_categories_on_events` (E8.6, "The core join's design", part A).

    def _categorise(self, event: EventHappened) -> Put | Skipped | None:
        """Started by name on a happening `take_in_account` recorded: reads his mailbox's zone, then
        runs the chain on the event in a setting's run of its own. Where the zone cannot be read,
        the check cannot complete, and the event is left waiting as the chain's 5b leaves it.

        Before the event's own run, it runs take-up by the setting's ID in this thread, so that an
        event an earlier run left waiting (5b) is taken up at the setting's next run (outcome 1).
        Take-up runs first and returns first, so an event this run leaves waiting waits for the
        next run, rather than failing again at once and going to him (R-200). A take-up that fails
        is logged by its kind and does not stop the event's run."""
        self._take_up_left_events()
        identity = event.happening.identity
        try:
            zone = mailbox_zone(self.writes.submit, _category_asker(event)).key
        except CALL_NOT_MADE as error:
            return self._category_check_not_completed(identity, error)
        return self._categorise_in_run(event, zone, self._own_category_write)

    def _take_up_left_events(self) -> None:
        """Runs the take-up chain on the events the setting left waiting (`_categorise`); an error
        is logged by its kind. A take-up the core's stop refuses is no failure, and is logged at
        debug level alone."""
        try:
            self.run_chain(TAKE_UP, CATEGORIES_ROW)
        except CoreStopping:
            _log.debug("the core is stopping; the take-up of events left waiting is not run")
        except Exception as error:
            _log.error("the take-up of events left waiting failed (%s)", type(error).__name__)

    def _categorise_left_event(self, identity: str) -> Put | Skipped | None:
        """`take_up_left_items`' start for an event the chain left waiting by the setting's ID
        (5b), given the event's ID alone: reads the event again by its ID, builds its happening as
        take-in does from a change it finds (`from_change`, so `CHANGED`), and runs the chain on it
        as `_categorise` does. It returns once the check has its answer, as take-up's `start`
        needs. An event whose own read Graph answers 404 is gone, and ends with nothing done. Any
        other failed read, his zone's whatever its status included, leaves the event waiting again,
        which take-up reads as a check that failed again, so it goes to him (R-200). No happening is
        recorded for it, so the run is named by the event, as S1 names its.

        No happening started this run, so step 1 is not asked: the event may hold the fields an
        earlier write of the same run kept, as where one category was written and another's write
        failed (5b), and step 1 would then end the run before the category still missing is put
        on. `writes` answers a write done before `AlreadyDone`, so nothing is written twice.

        A run his stop ends leaves nothing: the stop sends nothing further and ends that run of the
        work (many-items R-212), so the event is neither left waiting again nor left for him, and
        take-up counts it as started. The setting runs on the event again at its next change."""
        run_id = f"{CATEGORIES_ROW} left item {identity}"
        asked_by = Asker(setting=CATEGORIES_ROW, setting_run=run_id)
        submit = self.writes.submit
        try:
            zone = mailbox_zone(submit, asked_by).key
        except CALL_NOT_MADE as error:
            return self._category_check_not_completed(identity, error)
        try:
            detail = read_event_by_immutable_id(submit, identity, zone, asked_by)
        except NotFoundOrInvalid as error:
            if error.status != 404:
                return self._category_check_not_completed(identity, error)
            _log.info("the event %s left for its check is gone; nothing is done", identity)
            return None
        except CALL_NOT_MADE as error:
            return self._category_check_not_completed(identity, error)
        found = ChangeFound(IntakeSource.CALENDAR, detail.event)
        (happening,) = from_change(intake_reads(submit), found, self._clock())
        event = EventHappened(happening, None, run=run_id)
        return self._categorise_in_run(event, zone, _not_own_write)

    def _in_own_thread(self, start: StartRun) -> StartRun:
        """S1's starter, run in a core thread of its own that the stop waits for, so that neither a
        sweep in the minute loop nor his dashboard change waits for a pass over his calendars.
        Once the stop has begun nothing starts, and the start raises, so that the run stays
        pending for the next start (`start_pending_runs`)."""

        def in_thread(setting: Setting, entry: int | None) -> None:
            if not self._start_thread(
                lambda: start(setting, entry), "core-setting-run", unless_stopping=True
            ):
                raise RuntimeError("the core is stopping; the run over existing items waits")

        return in_thread

    def _alert_runs_cut_short(self) -> None:
        """At the start, before any run over existing items can begin, alerts him of each one a
        kill or crash cut short: a claim with no end mark (medium 2 of the review of 1063da79). Its
        end is then marked where the alert was sent or dropped as one already sent, so that the
        next start does not alert it again; otherwise it waits for the next start. A failure is
        logged by its kind and the start goes on."""
        try:
            cut_short = self.settings.claims_not_ended()
        except Exception as error:
            _log.error("the runs cut short could not be read: %s", type(error).__name__)
            return
        for setting_id, version in cut_short:
            try:
                sent = self._alert_now(run_cut_short_alert(setting_id, version))
                if isinstance(sent, Sent) or sent == Dropped("3a"):
                    self.settings.end_claim(setting_id, version)
            except Exception as error:
                _log.error("a run cut short was not alerted: %s", type(error).__name__)

    def _open_existing_run(self) -> Run:
        """Opens S1's setting's run and keeps it for the stop. Under the lock the stop takes, so
        that a run is either stopped by it or not opened at all; a run not opened raises
        `Stopped`, which S1 takes for a stopped run."""
        with self._calls_lock:
            if self._stopping.is_set():
                raise Stopped
            setting_run = self.runs.start(RunKind.SETTING, CATEGORIES_ROW)
            self._existing_runs.append(setting_run)
        return setting_run

    def _stop_existing_runs(self) -> None:
        """Stops each of S1's runs in progress, as his stop of a run does, so that the core's stop
        does not wait for a pass over his calendars; each ends as stopped, and its next change is
        not sent. A stop that fails is logged by its kind and the next is stopped all the same."""
        with self._calls_lock:
            open_runs = list(self._existing_runs)
        for setting_run in open_runs:
            try:
                self.runs.stop(setting_run.id)
            except Exception as error:
                _log.warning("a run over existing items was not stopped: %s", type(error).__name__)

    def _read_own_addresses(self, asked_by: Asker) -> tuple[str, ...]:
        """S1's `own_addresses`: those `start` was given and those read from his mailbox, each
        once, read with the run's asker. Unlike `KeptAddresses` it raises where the read fails or
        gives none, so that S1's run ends as failed and alerts him."""
        read = own_addresses(self.writes.submit, asked_by)
        addresses = _each_once((*self._own_addresses, *read))
        if not addresses:
            raise ProgramFailed("his own addresses were read as none")
        return addresses

    def _existing_events_work(
        self, setting_run: Run, asked_by: Asker, addresses: tuple[str, ...]
    ) -> Callable[[EventHappened], CategoryWork]:
        """S1's `category_work`: reads his mailbox's zone once, inside the run, so that a failed
        read ends the run as failed, then builds each event's work as `_categorise_in_run` does,
        shown as that event, with the addresses S1 read. No happening started S1's run, so step 1
        answers "not own write", as at take-up: an earlier done write on the event must not skip a
        category still missing; `writes` answers a write done before `AlreadyDone`."""
        zone = mailbox_zone(self.writes.submit, asked_by).key
        return lambda event: self._category_work(
            setting_run, event, zone, _not_own_write, addresses
        )

    def _category_check_not_completed(self, identity: str, error: Exception) -> None:
        """A read the core makes before the chain's run failed, or the run ended in an error: the
        event is left waiting by the setting's ID, as the chain's own `leave_waiting` leaves it
        (5b), so that a second failure at take-up reaches him. The log names the error by its kind
        alone, since its text could hold what is his (records CH-14)."""
        _log.warning(
            "the work on the event %s's categories failed (%s); it is left for the next run",
            identity,
            type(error).__name__,
        )
        self.records.leave_item(
            ItemKind.EVENT, identity, LeftReason.CHECK, CATEGORIES_ROW, self._clock()
        )

    def _categorise_in_run(
        self, event: EventHappened, zone: str, own_write: Callable[[Happening], bool]
    ) -> Put | Skipped | None:
        """Runs the chain on `event` in a setting's run of `self.runs`, so that his stop reaches
        each write and the run's end puts its held lines to him; `own_write` is its step 1. A
        stopped run ends with None, caught outside the `with` so that the run ends as stopped, as
        S1's start catches it. Any other error ends the run as failed and leaves the event waiting
        by the setting's ID, so that a second failure at take-up reaches him; it is logged by its
        kind alone (records CH-14)."""
        try:
            with self.runs.start(RunKind.SETTING, CATEGORIES_ROW) as setting_run:
                work = self._category_work(setting_run, event, zone, own_write)
                return run(put_categories_on_events(work), event)
        except Stopped:
            return None
        except Exception as error:
            self._category_check_not_completed(event.happening.identity, error)
            return None

    def _category_work(
        self,
        setting_run: Run,
        event: EventHappened,
        zone: str,
        own_write: Callable[[Happening], bool],
        addresses: tuple[str, ...] | None = None,
    ) -> CategoryWork:
        """What the chain reads and calls, bound to `setting_run` as `Bench.category_work` binds
        it: a write goes through `Run.submit` as a `Line` counted, undone and shown as the chain's
        own held line is (`_line`, which is not reused because it asks him), with `event`, the one
        event of the run; a read, which comes with no action, goes straight to `writes`; the hold is `Run.hold` and leaving the event for him is `Run.leave`.
        Leaving it waiting records it by the setting's ID, which take-up keys by; the chain's step
        ID is not kept, since `Records.leave_item` has no place for it."""
        records, clock = self.records, self._clock

        def submit(call: Call, action: deciding.Action | None) -> Result:
            if action is None:
                return self.writes.submit(call)
            line = Line(
                call=call,
                effect=effect_after_read(call, effect_of(call.command)),
                counted_as=f"category {action.category} put on",
                undo=f"the category {action.category} can be taken off the event",
                action=action,
                shown=shown_event(event.happening),
            )
            return setting_run.submit(line)

        def leave_for_him(left: EventHappened, shown: ItemShown, reason: LeftForHimReason) -> None:
            setting_run.leave(left.happening.identity, shown, reason, named_by_him=False)

        def leave_waiting(left: EventHappened, reason: LeftReason, _step: str) -> None:
            records.leave_item(
                ItemKind.EVENT, left.happening.identity, reason, CATEGORIES_ROW, clock()
            )

        return CategoryWork(
            settings=self.settings_read,
            own_addresses=self._his_addresses() if addresses is None else addresses,
            find_parts=find_category_parts,
            skip=skip_event_category,
            own_write=own_write,
            submit=submit,
            time_zone=zone,
            hold_for_group=setting_run.hold,
            leave_for_him=leave_for_him,
            leave_waiting=leave_waiting,
            report=_report_categories_not_built,
        )

    def _own_category_write(self, happening: Happening) -> bool:
        """Step 1: whether the change is this work's own write. It is where the newest done work
        on the event under the setting for categories kept field hashes, and each kept field
        hashes the same in the happening's fields now (`writes.fields_hash_as_kept`). The item is
        the subject alone, as the chain gives `deciding` and `writes` it (E8.6 outcome 1). With no
        such work, it is not."""
        for work in self.records.item_work(happening.identity):
            if _by_categories_setting(work.entry.approved_by):
                subject = happening.fields.get("subject")
                item = ItemFacts(subject=subject if isinstance(subject, str) else None)
                return fields_hash_as_kept(work.entry.fields, item)
        return False

    def _setting_alert_due(self, setting_id: str) -> bool:
        """`Runs`' `alert_due`: whether the setting's alert field and `setting-alerts` are both on,
        as `alert_him` decides a `SettingAlertOn` alert, with its settings read as the stop's alert
        reads them. A setting or named value that does not exist counts as off."""
        settings = _WithDefaults(self.settings)
        try:
            return (
                settings.current(setting_id).alert
                and settings.named("setting-alerts").value is True
            )
        except LookupError:
            return False

    def _run_submit(self, call: Call, action: deciding.Action | None) -> Result | Barred:
        """`Runs`' `submit`: `Writes.submit` with the line's action, where it has one, so that
        `deciding` can find the setting that approves it; with none, only he can (E8.3 wave 4's
        security read, finding 8)."""
        if action is None:
            return self.writes.submit(call)
        return self.writes.submit(call, action=action)

    def _alert_now(self, alert: Alert) -> Sent | Dropped:
        """`alert_him` with the alert, in the caller's thread, since `leave_for_him` reads whether
        it was sent; its settings as the stop's alert reads them."""
        return alert_him(alert, _WithDefaults(self.settings), self.records, now=self._clock)

    def _alert_in_thread(self, stop: StopNow) -> None:
        """`alert_him` with the stop's alert, in a core thread, for a stop other than the warning.
        `since` in ISO form is the stop's ID, so that every caller alerting for one stop sends one."""
        alerted = _ALERT_STOPS.get(stop.stop)
        if alerted is None:
            return

        def alerts() -> None:
            try:
                alert_him(
                    stop_alert(alerted, stop.since.isoformat()),
                    _WithDefaults(self.settings),
                    self.records,
                    now=self._clock,
                )
            except Exception as error:
                _log.error("the alert for a stop could not be given (%s)", type(error).__name__)

        self._start_thread(alerts, "core-alert")

    def _leave_job_waiting(self, job: ChainJob, stop: StopNow) -> None:
        """`Sessions`' `leave_waiting`: each item of a job the limits held, left with the job's kind
        and its chain as `left_by`. An item that cannot be left does not keep the others from it;
        the first error is raised once all are tried, for `Sessions` to log by its kind."""
        reason = _left_reason(stop)
        failed: Exception | None = None
        for item in job.items:
            try:
                self.records.leave_item(job.kind, item, reason, job.chain, self._clock())
            except Exception as error:
                failed = failed or error
        self._take_up_if_cleared(stop)
        if failed is not None:
            raise failed

    def _leave_step_waiting(self, step: ClaudeStep, why: StopNow | SignIn) -> None:
        """The guard's `leave_waiting`."""
        self.records.leave_item(step.kind, step.item, _left_reason(why), step.left_by, self._clock())
        if isinstance(why, StopNow):
            # A `SignIn` leave waits for the sign-in's renewal, whose take-up is E6.2b's.
            self._take_up_if_cleared(why)

    def _take_up_if_cleared(self, stop: StopNow) -> None:
        """Where the stop an item was just left for has already cleared, the take-up that its clear
        started may have listed before the item's row was written, so another is started for it.
        Take-up skips a row another run took up, so a second run does no harm."""
        if self.limits.current() is None:
            self.start_chain(TAKE_UP, stop)

    def _may_take_up(self, item: LeftItem) -> bool:
        """The take-up chain's `guard`: the guard run on a step for the item that runs nothing.

        Choices left open: the step ends its `Go` itself, since a callee that returns ends it (the
        guard's docstring) and a try never ended would hold the stop for good (R-202); and it names
        no sign-in, because the core does not know which sign-ins the item's chain goes through.

        A message new_mail left is refused while a new_mail run on it is still going, so that two
        runs never judge, mark or move it at once; a run a take-up started counts as going until
        that take-up's run returns (`_DEFERRED`, review FT's 2). A `CHECK` row is the run's own (its
        step 1) or its chains', and the next pass's take-up takes it (the reviewer's H1). A row left
        for a stop or a sign-in is taken up only when that stop clears or the sign-in renews, which
        may have happened during the run, as `_take_up_if_cleared` finds at once for a stop already
        cleared; so what started this take-up is kept, and `_let_go` starts it again once the run
        lets go (review FQ's F3)."""
        if item.left_by == NEW_MAIL:
            given = NewMail(item.identity)
            resumed = _RESUMED.get()
            with self._held_lock:
                going = any(each == NEW_MAIL and because == given for each, because in self._held)
                if going and item.reason is not LeftReason.CHECK and resumed is not None:
                    self._after_new_mail.setdefault(item.identity, []).append(resumed)
            if going:
                if item.reason is not LeftReason.CHECK and resumed is None:
                    _log.warning(
                        "a row new_mail left for %s was refused while its run goes, and waits for"
                        " the next take-up",
                        item.reason.value,
                    )
                return False

        def runs_nothing(go: Go) -> None:
            self.limits.ended(go)

        # `can_try=False`: a step that runs nothing cannot show the status that ends a stop, so it
        # must not take the stop's try (take-up extension 3a; `Limits.may_start`).
        step = ClaudeStep(
            item.identity, item.kind, item.left_by, frozenset(), runs_nothing, can_try=False
        )
        return isinstance(run(self.guard, step), Ran)

    # New mail and its triage (E9.6 outcome 2).

    def _triage_steps(self) -> TriageSteps:
        """Both triage chains' steps, with the real records, judgement, deciding and guard. The
        group is off in 0.1.0, so `confirm_group` moves nothing (lane-g's note of 16:46)."""
        submit, records, clock, asked = self.writes.submit, self.records, self._clock, NEW_MAIL_ASKED_BY

        def leave_waiting(message: NewMessage, reason: LeftReason, _step: str) -> None:
            # Left by `new_mail`, the chain take-up starts again, not by the step: take-up starts
            # the chain its row names (take-up chain, extension 4c).
            records.leave_item("message", message.item.item, reason, NEW_MAIL, clock())

        def moving_out(message: str, folder: str, action: deciding.Action) -> Result:
            def submit_decided(call: Call) -> Result:
                answer = self.writes.submit(call, action=action)
                if isinstance(answer, Barred):  # Only a send is barred, so never this move.
                    raise NoPermission(f"Not done: {answer.limit} barred it.")
                return answer

            # An end he gave the setting may be reached and not yet stored. Stored here, it gives the
            # gate a version to approve the move by; one read as ended names none and approves none.
            record_ends_first(self.settings, records, action.row.name, clock())
            # `writes` takes a setting's action only from a run that names that setting.
            asker = replace(asked, setting=action.row.name)
            try:
                result = move_message(submit_decided, message, folder, asker)
            except OutcomeUnknown:
                # It may have moved, so its inbox ID may be stale: `sort_by_need` neither judges
                # nor marks it by that ID, and the move's chain leaves it for its check (FQ's F6).
                self._moved_out.note(message)
                raise
            if not isinstance(result, Held):  # Moved, so out of his inbox.
                self._moved_out.note(message)
            return result

        return TriageSteps(
            submit=submit,
            judgement=self.judgement,
            decide=lambda action: deciding.decide(action, self.settings_read, self._own_addresses),
            guard=lambda step: run(self.guard, step),
            leave_for_him=self._leave_message_for_him,
            report_run=_no_report,
            prepare_suggestions=_no_suggestions,
            keep_kind=lambda message, kind: records.keep_marketing_kind(
                message.item, kind.value, clock()
            ),
            kept_kind=lambda message: kept_kind(records, message),
            find_folder=lambda name: marketing_folder(submit, name, asked),
            move=moving_out,
            confirm_group=self._group_is_off,
            leave_waiting=leave_waiting,
            asked_by=asked,
            mailbox=self._own_addresses[0] if self._own_addresses else "",
        )

    def _new_mail_steps(self) -> NewMailSteps:
        """`new_mail`'s parts, bound once: `new_mail_steps` with the core's own reader of the
        arrival, which leaves unchecked hidden text for him, its settings reader, its flood number
        read from his settings at each message, and step 12's triage builders."""
        return new_mail_steps(
            self.writes.submit,
            self.records,
            _NamedValues(self.settings_read),
            self._alert_now,
            self.run_chain,
            self._own_addresses,
            self._clock,
            reader=self._read_arrival,
            limit=FloodLimit(self.settings_read),
            work=self.new_mail_work,
        )

    def _scheduling_steps(self) -> SchedulingSteps:
        """`check_scheduling_request`'s real steps over the core's parts, as `_triage_steps` binds
        triage's: its calls are asked by `NEW_MAIL_ASKED_BY`, since `new_mail`'s step 12 runs it.
        His mailbox's zone is read at each step that needs it, as the core reads it for each piece
        of work elsewhere, since no store holds it. His preferences, working hours and the people he
        names keep `scheduling_steps`' defaults, none: the core reads none of them yet."""
        submit, records, clock, asked = self.writes.submit, self.records, self._clock, NEW_MAIL_ASKED_BY

        def leave_waiting(item: RequestItem, reason: LeftReason, _step: str) -> None:
            # Left by `new_mail`, which take-up starts again with the message, as triage's.
            records.leave_item("message", item.item.item, reason, NEW_MAIL, clock())

        return scheduling_steps(
            judgement=self.judgement,
            records=records,
            prepared=self.prepared,
            submit=submit,
            asked_by=asked,
            his_address=self._own_addresses[0] if self._own_addresses else "",
            time_zone=lambda: mailbox_zone(submit, asked).key,
            now=clock,
            guard=self._may_judge_request,
            decide=lambda action: deciding.decide(action, self.settings_read, self._own_addresses),
            leave_for_him=self._leave_request_for_him,
            leave_waiting=leave_waiting,
        )

    def _may_judge_request(self, item: RequestItem) -> bool:
        """The chain's guard, built as `_may_take_up` builds its check: the guard run on a step for
        the message that runs nothing and cannot be the limits' try. It names mgraphctl's sign-in,
        as `sort_by_need`'s judgement does, so that a sign-in that needs him leaves the message
        waiting before any model reads it (unasked-work R-247), left by `new_mail`."""

        def runs_nothing(go: Go) -> None:
            self.limits.ended(go)

        step = ClaudeStep(
            item.item.item,
            "message",
            NEW_MAIL,
            frozenset({SignIn.MGRAPHCTL}),
            runs_nothing,
            can_try=False,
        )
        return isinstance(run(self.guard, step), Ran)

    def _leave_request_for_him(self, item: RequestItem, reason: LeftForHimReason) -> None:
        """The chain's `leave_for_him`: the message shown as `_read_arrival` shows one, its subject
        with hidden text passed out, its time received and its sender."""
        shown = ItemShown(ShownKind.MESSAGE, visible_text(item.subject), item.received, item.sender)
        self._leave_shown_for_him(item.item.item, shown, reason, emergency=False)

    def _read_arrival(self, message: HtmlMessage) -> str:
        """`read_arrival`, which leaves for him an item whose hidden text cannot be checked before
        `HiddenTextUnchecked` ends `new_mail` at its step 4, so that no model reads it (E9.6
        outcome 2), with the reason that its hidden text could not be checked.

        Left for him, it is no longer left waiting: the open `CHECK` row `new_mail` left in its
        step 1 is taken up before the error is raised, so that no take-up reads it again and leaves
        it twice more, once as failed twice (review FQ's F2). Any open row `new_mail` left for it is
        taken up, whatever its reason, since the message is now his (review FS's F2)."""
        try:
            return read_arrival(message)
        except HiddenTextUnchecked:
            read = message.message
            shown = ItemShown(
                ShownKind.MESSAGE, visible_text(read.subject), read.received, read.sender
            )
            self._leave_shown_for_him(
                read.item.item, shown, LeftForHimReason.HIDDEN_TEXT_UNCHECKED, emergency=False
            )
            for left in self.records.left_items():
                if (left.kind, left.identity, left.left_by) == ("message", read.item.item, NEW_MAIL):
                    self.records.take_up_left_item(left.number, self._clock())
            raise

    def _leave_message_for_him(
        self, message: NewMessage, reason: LeftForHimReason, emergency: bool
    ) -> None:
        """The triage chains' `leave_for_him`: the message shown as `shown_message` builds it."""
        self._leave_shown_for_him(message.item.item, shown_message(message), reason, emergency)

    def _leave_shown_for_him(
        self, item: str, shown: ItemShown, reason: LeftForHimReason, emergency: bool
    ) -> None:
        """Marked as the core's `leave_for_him` marks an item: outside a run, by no setting, since
        `TriageSteps` is not built per setting."""
        leaving.leave_for_him(
            self.records,
            "",
            None,
            item,
            shown,
            reason,
            False,
            alert_field=False,
            alert=self._alert_now,
            clock=self._clock,
            emergency=emergency,
        )

    def _group_is_off(self, message: NewMessage, _folder: str) -> None:
        """`confirm_group` while the group is off in 0.1.0 (Aaron's tenth cut; lane-g's note of
        16:46): a move a part sets to ask him is not made and not put to him, so it is left for him
        and he sees it."""
        _log.warning("a marketing move set to ask him is not offered while the group is off")
        self._leave_message_for_him(message, LeftForHimReason.ASKING_NOT_BUILT, False)

    def _settings_routes(
        self, secrets_folder: SecretsFolder, clock: Callable[[], datetime]
    ) -> list[BaseRoute]:
        """The settings view's routes (`dashboard-settings.md`, "Data"). Of the taps, 0.1.0 serves
        light or dark's alone, through `change_setting_on_dashboard` (dashboard CH-12); the others
        wait for release 0.1.7 (R-225, R-228)."""
        m365, reads = self._routes, self.settings_read
        renewal_stops = RenewalStops()  # Shared by the renewal and its stop.
        chain = change_setting_on_dashboard(self.settings, self.records, self.gate, clock)
        return [
            *SettingsView(
                read_settings=reads.settings,
                read_named=reads.named,
                sentences=lambda setting: sentences(setting),  # Looked up at each call.
                setting_order=reads.setting_order(),
                named_order=reads.named_order(),
                named_changes=_NAMED_CHANGES,
            ).routes(),
            *NamedChange(
                reads.named_value, lambda change: run(chain, change), only=_NAMED_CHANGES
            ).routes(),
            *SignInsView(
                needs_him=dashboard_needs_him(m365.signins, self._sign_ins_looked),
                renew=dashboard_renew(
                    m365.mgraphctl,
                    m365.softeria,
                    m365.exchange,
                    failed=m365.signins.failed,
                    stops=renewal_stops,
                ),
                stop=dashboard_stop_renewal(m365.mgraphctl, m365.softeria, stops=renewal_stops),
            ).routes(),
            *SecretEntry(dashboard_store_secret(secrets_folder, self.records, clock)).routes(),
        ]

    def _look_at_sign_ins(self, triggers: bool) -> None:
        """Starts the look at the sign-ins (`SignIns.look`) in a thread of its own, which the stop
        waits for, before the dashboard is served, so that its first reading of the sign-ins waits
        for it. Each try reaches his account, so with `triggers` false none is made. A look that
        raises is logged, and each sign-in it did not mark is found at its first use."""
        looked = self._sign_ins_looked
        if not triggers:
            looked.set()
            return

        def look() -> None:
            try:
                self._routes.signins.look()
            except Exception:
                _log.exception("the sign-ins could not be tried at the start")
            finally:
                looked.set()

        if not self._start_thread(look, "core-sign-ins", unless_stopping=True):
            looked.set()

    def _start_call(self, work: Callable[[], None]) -> None:
        """Starts a call he approved in a thread of its own, which the stop waits for."""
        self._start_thread(work, "core-call")

    def _start_thread(
        self, work: Callable[[], None], name: str, *, unless_stopping: bool = False
    ) -> bool:
        """Starts `work` in a thread of its own, which the stop waits for, and returns whether it
        started. The thread is started before the lock is let go, so that the stop's join loop
        cannot pass over a thread added but not started. With `unless_stopping`, nothing starts once
        the stop has begun: looked at under the lock, so that a thread is either seen by the stop's
        join loop or not started at all. A call he approved keeps starting as before."""
        thread = threading.Thread(target=work, name=name)
        with self._calls_lock:
            if unless_stopping and self._stopping.is_set():
                return False
            self._calls = [each for each in self._calls if each.is_alive()]
            self._calls.append(thread)
            thread.start()
        return True

    def _record_settings(self) -> None:
        """Records each version of a setting or named value the settings store keeps as not yet
        recorded (records R-102; E6.7, review item 7), at the start and each minute, so that a
        version whose record raised is recorded soon though no change follows it, then starts each
        run over existing items kept as pending, so that a stop after its version committed does
        not lose it (meta's review of E6.7 round 2, open item 3). A failure is logged and the start
        goes on: what was not done stays kept for the next minute."""
        try:
            record_unrecorded(self.settings, self.records)
        except Exception:
            _log.exception("the settings not yet recorded could not be recorded")
        try:
            start_pending_runs(self.settings, self.setting_runs)
        except Exception:
            _log.exception("the runs over existing items left pending could not be started")

    def _each_minute(self) -> None:
        while not self._stopping.wait(MINUTE):
            for name, step in (
                ("the gate's sweep", self.gate.sweep),
                ("the recording of the settings", self._record_settings),
                ("the renewals", self._renew),
            ):
                try:
                    step()
                except Exception:
                    _log.exception("%s failed", name)

    def _renew(self) -> None:
        self._routes.signins.renew_due()

    def stop(self) -> None:
        """Stops in this order: S1's runs over existing items, the minute timer, the triggers' delta pass and timers, the dashboard,
        the endpoints, the sessions, the calls he approved, the look at the sign-ins and the chains,
        alerts included, that are under way, the reads of sent copies put off, the routes, the
        stores."""
        self._stopping.set()
        # Set after the stop's own event, so that the first run, once let go, sees the stop.
        self._served.set()
        # Ends each `sign_ins` request that waits for a change, before the endpoints' threads are
        # joined; before the look's event, so that a request it lets go is told the core stops.
        self._release_sign_ins()
        self._sign_ins_looked.set()
        self._stop_existing_runs()
        if self._timer is not None:
            self._timer.join()
        with self._calls_lock:
            triggers = list(self._triggers)
        for thread in triggers:
            thread.join()
        if self._dashboard is not None:
            self._quietly(self._dashboard.stop)
        for listener in self._listeners.values():
            listener.close()
        for thread in self._serving:
            thread.join()
        if self._sessions_close is not None:
            self._quietly(self._sessions_close)
        while True:
            with self._calls_lock:
                left = [each for each in self._calls if each.is_alive()]
            if not left:
                break
            for thread in left:
                thread.join()
        # No read of a sent copy put off runs once the stores have closed; its pending row stays,
        # so the next start puts it off again (`Writes.close`).
        if self._writes_close is not None:
            self._quietly(self._writes_close)
        self._quietly(self._routes.close)
        for close in reversed(self._closers):
            self._quietly(close)

    @staticmethod
    def _quietly(close: Callable[[], None]) -> None:
        """The stop goes on past a part that fails to close, so that the stores are closed."""
        try:
            close()
        except Exception:
            _log.exception("a part of the core did not close")
