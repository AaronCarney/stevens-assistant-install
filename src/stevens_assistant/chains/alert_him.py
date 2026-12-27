"""`alert_him`, one alert to him (Stevens project, `docs/design/chains/alert-him.md`)."""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Protocol

from stevens_assistant.chains import Branch, Case, Chain, Step, run
from stevens_assistant.notify import notify
from stevens_assistant.records import NONE_NEEDED, Outcome, Work, WorkEntry
from stevens_assistant.settings.records import NamedValue, Setting

__all__ = [
    "Alert",
    "Dropped",
    "NamedValueOn",
    "SenderNamedOn",
    "Sent",
    "SettingAlertOn",
    "alert_him",
    "limit_key",
]


@dataclass(frozen=True)
class NamedValueOn:
    """The alert is on while this named value is `True`."""

    value_id: str


@dataclass(frozen=True)
class SettingAlertOn:
    """The alert is on while this setting's alert field and `setting-alerts` are both on."""

    setting_id: str


@dataclass(frozen=True)
class SenderNamedOn:
    """The alert is on where this sender is verified and is one of `alert-senders`."""

    sender: str
    verified: bool


@dataclass(frozen=True)
class Alert:
    kind: str
    """A short code name of the kind of alert, with no space."""
    text: str
    turned_on_by: NamedValueOn | SettingAlertOn | SenderNamedOn
    once_key: str | None
    """The calling entry's limit: one alert is sent for each `(kind, once_key)`. None sets none."""
    emergency: bool = False
    """The mark the calling entry gives its kind of alert (FR-89)."""

    def __post_init__(self) -> None:
        if not self.kind or " " in self.kind:
            raise ValueError(f"an alert's kind holds no space: {self.kind!r}")


@dataclass(frozen=True)
class Sent:
    pass


@dataclass(frozen=True)
class Dropped:
    extension: str
    """"2a", the alert is off, or "3a", it is past its limit."""


class Settings(Protocol):
    def named(self, value_id: str) -> NamedValue: ...

    def current(self, setting_id: str) -> Setting: ...


class WorkRecords(Protocol):
    def start_work(self, entry: WorkEntry) -> int: ...

    def finish_work(self, number: int, outcome: Outcome, time: datetime) -> None: ...

    def done_work(self, key: str) -> Work | None: ...


def _utc_now() -> datetime:
    return datetime.now(UTC)


_ONE_AT_A_TIME = threading.Lock()
"""Held from the limit's check to the alert's entry, so two alerts of one key send one."""


def alert_him(
    alert: Alert,
    settings: Settings,
    records: WorkRecords,
    send: Callable[[str], None] | None = None,
    now: Callable[[], datetime] = _utc_now,
) -> Sent | Dropped:
    with _ONE_AT_A_TIME:
        return run(alert_him_chain(settings, records, send or notify, now), _Passing(alert))


@dataclass(frozen=True)
class _Passing:
    """One alert on its way through the chain, with what the steps have read of it."""

    alert: Alert
    on: bool = False
    within: bool = False


def alert_him_chain(
    settings: Settings,
    records: WorkRecords,
    send: Callable[[str], None],
    now: Callable[[], datetime],
) -> Chain[_Passing, Sent | Dropped]:
    def take(passing: _Passing) -> _Passing:
        return passing

    def check_on(passing: _Passing) -> _Passing:
        return replace(passing, on=_is_on(passing.alert.turned_on_by, settings))

    def check_limit(passing: _Passing) -> _Passing:
        key = limit_key(passing.alert)
        return replace(passing, within=key is None or records.done_work(key) is None)

    def drop(passing: _Passing) -> Dropped:
        return Dropped("3a" if passing.on else "2a")

    def send_notification(passing: _Passing) -> int:
        """The entry starts before the send, so that a refused or failed one is recorded as failed."""
        alert = passing.alert
        number = records.start_work(
            WorkEntry(
                time=now(),
                action=f"alert {alert.kind}",
                approved_by=NONE_NEEDED,
                key=limit_key(alert),
            )
        )
        try:
            send(alert.text)
        except Exception:
            records.finish_work(number, Outcome.FAILED, now())
            raise
        return number

    def record(number: int) -> Sent:
        records.finish_work(number, Outcome.DONE, now())
        return Sent()

    send_step = Step(
        "send_windows_notification", "send the Windows app notification", send_notification
    )
    record_step = Step("record_alert_sent", "record the alert", record)
    check_step = Step("check_alert_turned_on", "read whether this alert is on", check_on)
    drop_step = Step("drop_alert", "send nothing", drop)
    limit_step = Step(
        "check_alert_limit", "check the limit on this alert, such as once a day", check_limit
    )
    on_state = Branch(
        "alert_on_state",
        "on?",
        (
            Case("no", lambda passing: not passing.on, drop_step),
            Case("yes", lambda passing: passing.on, limit_step),
        ),
    )
    limit_state = Branch(
        "limit_state",
        "within the limit?",
        (
            Case("no", lambda passing: not passing.within, drop_step),
            Case("yes", lambda passing: passing.within, send_step),
        ),
    )
    take_step = Step("take_alert", "take the alert from the calling entry", take)
    is_emergency = Branch(
        "alert_is_emergency",
        "emergency?",
        (
            Case("yes", lambda passing: passing.alert.emergency, send_step),
            Case("no", lambda passing: not passing.alert.emergency, check_step),
        ),
    )
    then = {
        take_step: is_emergency,
        check_step: on_state,
        limit_step: limit_state,
        send_step: record_step,
    }
    return Chain("alert_him", take_step, then)


def limit_key(alert: Alert) -> str | None:
    """The idempotency key the limit is kept by, or None for an emergency (FR-89) or an alert with no
    `once_key`. It takes a digest of `once_key`, so that the record holds no address. The restart
    sweep reads it to tell whether a row's own alert went."""
    if alert.emergency or alert.once_key is None:
        return None
    digest = hashlib.sha256(alert.once_key.encode()).hexdigest()[:32]
    return f"alert {alert.kind} {digest}"


def _is_on(
    turned_on_by: NamedValueOn | SettingAlertOn | SenderNamedOn, settings: Settings
) -> bool:
    """A named value or setting that does not exist counts as off."""
    try:
        match turned_on_by:
            case NamedValueOn(value_id):
                return settings.named(value_id).value is True
            case SettingAlertOn(setting_id):
                return (
                    settings.current(setting_id).alert
                    and settings.named("setting-alerts").value is True
                )
            case SenderNamedOn(sender, verified):
                named = settings.named("alert-senders").value
                return (
                    verified
                    and isinstance(named, tuple)
                    and _address(sender) in map(_address, named)
                )
    except LookupError:
        return False


_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _address(written: str) -> str:
    """The address as compared: outer spaces dropped and ASCII letters lower-cased. Unicode case
    folding is not used, because it turns some other letters into ASCII ones (such as `ſ` into `s`),
    so a verified address on a look-alike domain would match a sender he named."""
    return written.strip().translate(_ASCII_LOWER)
