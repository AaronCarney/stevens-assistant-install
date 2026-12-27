"""`mailbox_zone`, his mailbox's time zone from M1 (Stevens project,
`docs/areas/assistant/areas/account/design/account.md`, "Interface")."""

from __future__ import annotations

from zoneinfo import ZoneInfo, available_timezones

from stevens_assistant.calls import Asker
from stevens_assistant.m365.errors import ProgramFailed
from stevens_assistant.other.operations.windows_zones import WINDOWS_ZONES
from stevens_assistant.other.primitives import Submit, read_mailbox_settings


def mailbox_zone(submit: Submit, asked_by: Asker) -> ZoneInfo:
    """His mailbox's zone under its IANA name, which the calendar primitives and the effect table's
    zone check take; Graph may give a Windows name (E5.1b gap 15). Raises `ProgramFailed` for a name
    that is neither."""
    name = read_mailbox_settings(submit, asked_by).time_zone
    iana = WINDOWS_ZONES.get(name, name)
    if iana not in available_timezones():
        raise ProgramFailed(f"his mailbox's time zone is not known: {name!r}")
    return ZoneInfo(iana)
