"""stevens_assistant.notify: sends him one Windows app notification from the core (Stevens project,
`docs/areas/assistant/areas/unasked-work/design/alerts.md`, "Interface"; ARCHITECTURE.md, section 2).

Its callers are `chains.alert_him` and, for the sign-in message, `m365.signins`.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Callable
from xml.sax.saxutils import escape

__all__ = [
    "APP_ID",
    "OPEN_URI",
    "TITLE",
    "NotificationRefused",
    "Show",
    "notify",
    "show_on_windows",
    "toast_xml",
]

TITLE = "Assistant"
"""The notification's heading, the name the launcher's message boxes carry."""

APP_ID = "StevensAssistant.Assistant"
"""The AppUserModelID that setup's Start-menu shortcut carries and registers
(`docs/reference/windows/notifications.json`, N2)."""

OPEN_URI = "stevens-assistant:open"
"""The URI a tap opens: a scheme setup registers under the current user to run the launcher with the
core folder, so the dashboard opens the launcher's way (alerts-decisions, 2026-12-22)."""

type Show = Callable[[str, str], None]
"""Shows a toast: takes the AppUserModelID and the toast's XML. Raises `OSError` where Windows refuses."""


class NotificationRefused(Exception):
    """Windows refused or failed to show a notification. Carries the error's class and code, never the
    notification's text, which can name a sender."""


_NOT_IN_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
"""The characters XML 1.0 forbids, which Windows would refuse the toast for."""


def toast_xml(text: str) -> str:
    """A `ToastGeneric` toast headed `TITLE` with `text` below it, each XML-escaped and each character
    XML forbids shown as a space, whose tap opens `OPEN_URI` by protocol activation."""
    quotes = {'"': "&quot;", "'": "&apos;"}
    text = _NOT_IN_XML.sub(" ", text)
    return (
        f'<toast launch="{escape(OPEN_URI, quotes)}" activationType="protocol">'
        '<visual><binding template="ToastGeneric">'
        f"<text>{escape(TITLE, quotes)}</text><text>{escape(text, quotes)}</text>"
        "</binding></visual></toast>"
    )


def show_on_windows(app_id: str, xml: str) -> None:
    """The PyWinRT call (`winrt-Windows.UI.Notifications`), imported only on Windows."""
    if sys.platform != "win32":
        raise OSError("notifications are sent on Windows alone")
    from winrt.windows.data.xml.dom import XmlDocument
    from winrt.windows.ui.notifications import ToastNotification, ToastNotificationManager

    document = XmlDocument()
    document.load_xml(xml)
    notifier = ToastNotificationManager.create_toast_notifier_with_id(app_id)
    notifier.show(ToastNotification(document))


def notify(text: str, show: Show = show_on_windows) -> None:
    """Sends one notification: hands `show` `APP_ID` and `toast_xml(text)`. Raises
    `NotificationRefused` where `show` raises `OSError`."""
    try:
        show(APP_ID, toast_xml(text))
    except OSError as error:
        code = getattr(error, "winerror", None) or error.errno
        name = type(error).__name__
        raise NotificationRefused(name if code is None else f"{name}, code {code}") from error
