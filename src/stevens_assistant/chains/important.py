"""What counts as important enough for an alert: the builders of the two alerts that do (Stevens
project, unasked-work spec R-218, many-items reports spec R-216). Their callers pass each to
`alert_him`."""

from __future__ import annotations

from stevens_assistant.chains.alert_him import Alert, SenderNamedOn, SettingAlertOn

__all__ = ["items_left_alert", "named_sender_alert", "run_cut_short_alert", "run_failed_alert"]


def named_sender_alert(sender: str, verified: bool, message_id: str, text: str) -> Alert:
    """The alert for new mail from a sender he named (R-218). It takes nothing of what the message
    says, so urgent wording changes nothing."""
    return Alert("named-sender", text, SenderNamedOn(sender, verified), message_id)


def items_left_alert(
    setting_id: str,
    run_id: str,
    items: tuple[str, ...],
    emergency: bool = False,
    failed: bool = False,
) -> Alert:
    """The alert for items a setting's run left for him, or did not finish because of an error, on
    where the setting's alert field asks for it (R-216). `failed`, for a run an error ended, adds
    that it stopped on an error (meta's ruling of 2026-12-22 23:07). It names no place where the
    items are listed: the dashboard's Reports page is always empty in 0.1.0 (fifth cut; meta's
    capability list of 0.1.0, fix 2)."""
    if not items:
        raise ValueError("an items-left alert names at least one item")
    # The error comes before the items, so a long list that Windows cuts short still says that the
    # run stopped.
    which = ", which stopped on an error" if failed else ""
    text = f"Waiting for you from {setting_id}{which}: {'; '.join(items)}"
    # The limit names the batch of items, not only the run, so items the same run leaves later
    # bring an alert of their own while the same items again bring none. alert_him hashes it.
    once_key = f"{setting_id} {run_id}\n" + "\n".join(items)
    return Alert("items-left", text, SettingAlertOn(setting_id), once_key, emergency)


def run_failed_alert(setting_id: str, changed: bool, once_key: str) -> Alert:
    """The alert for a setting's run an error ended with no item to name (meta's ruling of
    2026-12-22 23:07): it names the setting and says, in his words, that it did not run and that
    nothing was changed, or, where `changed`, that it stopped partway, since "nothing was changed"
    would then be false. It holds where the setting's alert field is off, as the items-left alert
    does. It points to no list of what was changed: the dashboard's Reports page is always empty in
    0.1.0, and History shows only tags and merged contacts, never a setting's run's writes
    (`records.work_lookup.HISTORY_ROWS`; meta's capability list of 0.1.0, fix 2)."""
    if changed:
        text = f"{setting_id} stopped partway because of an error."
    else:
        text = f"{setting_id} did not run because of an error, and nothing was changed."
    return Alert("items-left", text, SettingAlertOn(setting_id), once_key)


def run_cut_short_alert(setting_id: str, version: int) -> Alert:
    """The alert for a setting's run over existing items that a kill or crash cut short, found at
    the core's next start by its claim having no end mark (medium 2 of the review of 1063da79). Its
    run's report was never written, so it names none. It holds where the setting's alert field is
    off, as `run_failed_alert` does. The once key names the version, so a second start sends none."""
    text = (
        f"{setting_id} stopped partway because the assistant closed while it ran, so it may not"
        " have reached every item. Changing the setting again starts it over."
    )
    return Alert("items-left", text, SettingAlertOn(setting_id), f"{setting_id} {version} cut short")
