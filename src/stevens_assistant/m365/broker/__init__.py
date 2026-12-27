"""Exchange tokens from Windows' sign-in broker, as Stevens (Stevens project, assistant CH-21 and
CH-120; `docs/areas/assistant/design/route-exchange.md`). The broker holds his sign-in; the one file
kept here says which account it is, and holds no token.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Protocol, cast

from stevens_assistant.m365.errors import ProgramFailed

EXCHANGE_SCOPE = "https://outlook.office365.com/.default"

_AUTHORITY = "https://login.microsoftonline.com/"

# What a new process must give the broker to name an account. `account_source` keeps MSAL on the
# broker's path.
_ACCOUNT_FIELDS = (
    "home_account_id",
    "local_account_id",
    "username",
    "environment",
    "realm",
    "account_source",
)

# The broker's two answers that only he can put right; MSAL prompts on the same two. Any other, such
# as no network, is a failure that passes.
_NEEDS_HIM = ("Status_InteractionRequired", "Status_AccountUnusable")


class NoToken(Exception):
    """The broker gives no token until he signs in. It is not one of the product's errors, because
    only `m365.signins` can write the message; `m365.exchange` turns it into one."""


class Broker:
    """Made once, at the core's start. `username` is his address, and `account_file` lies outside
    the working folder."""

    def __init__(self, client_id: str, tenant: str, username: str, account_file: Path) -> None:
        self._client_id = client_id
        self._tenant = tenant
        self._username = username
        self._account_file = account_file
        self._app: _App | None = None
        self._making = threading.Lock()

    def token(self) -> str:
        """An Exchange token, with nothing shown to him. Raises `NoToken` or `ProgramFailed`."""
        app = self._loaded_app()
        account = self._account()
        if account is None:
            raise NoToken("he has not signed in through Windows yet")
        try:
            answer = app.acquire_token_silent_with_error(
                [EXCHANGE_SCOPE], account, force_refresh=True
            )
        except Exception as failure:  # MSAL raises errors of many unrelated types.
            raise ProgramFailed(f"Windows' broker failed: {failure}") from failure
        if answer is None:
            raise NoToken("Windows' broker does not know his account")
        if "error" in answer and _status(answer) in _NEEDS_HIM:
            raise NoToken(_text(answer))
        return _token(answer)

    def sign_in(self) -> None:
        """Shows the broker's own prompt, which he finishes. Raises `ProgramFailed`."""
        app = self._loaded_app()
        try:
            answer = app.acquire_token_interactive(
                [EXCHANGE_SCOPE],
                # Without it MSAL tries silently first, and the broker could answer with a token
                # Exchange has just refused.
                prompt="select_account",
                parent_window_handle=app.CONSOLE_WINDOW_HANDLE,
            )
        except Exception as failure:
            raise ProgramFailed(f"Windows' broker failed: {failure}") from failure
        if answer is None:
            raise ProgramFailed("Windows' broker gave no answer to the sign-in")
        _token(answer)
        username = str(answer.get("id_token_claims", {}).get("preferred_username", ""))
        if username.casefold() != self._username.casefold():
            raise ProgramFailed(f"the sign-in was made with another account, {username!r}")
        accounts = [
            account
            for account in app.get_accounts()
            if str(account.get("username", "")).casefold() == username.casefold()
        ]
        if not accounts:
            raise ProgramFailed("MSAL does not list the account he signed in with")
        kept = {field: accounts[0].get(field) for field in _ACCOUNT_FIELDS}
        self._account_file.write_text(json.dumps(kept), encoding="utf-8")

    def _loaded_app(self) -> _App:
        """The app, refused where MSAL would fall back to the browser (CH-21)."""
        import msal  # pyright: ignore[reportMissingTypeStubs]  # Slow, so only where it is used.

        with self._making:
            if self._app is None:
                try:
                    app = cast(
                        "_App",
                        msal.PublicClientApplication(
                            self._client_id,
                            authority=_AUTHORITY + self._tenant,
                            enable_broker_on_windows=True,
                        ),
                    )
                except Exception as failure:
                    raise ProgramFailed(f"Windows' broker is not loaded: {failure}") from failure
                # Private, and the only sign MSAL gives before a sign-in that it will use the broker.
                if getattr(app, "_enable_broker", None) is not True:
                    raise ProgramFailed("Windows' broker is not loaded")
                self._app = app
            return self._app

    def _account(self) -> Mapping[str, Any] | None:
        try:
            kept: object = json.loads(self._account_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(kept, dict) or not all(field in kept for field in _ACCOUNT_FIELDS):
            return None
        return cast("dict[str, Any]", kept)


class _App(Protocol):
    """What is used of `msal.PublicClientApplication`, which has no types."""

    CONSOLE_WINDOW_HANDLE: object

    def acquire_token_silent_with_error(
        self, scopes: list[str], account: Mapping[str, Any], force_refresh: bool
    ) -> dict[str, Any] | None: ...

    def acquire_token_interactive(
        self, scopes: list[str], *, prompt: str, parent_window_handle: object
    ) -> dict[str, Any] | None: ...

    def get_accounts(self) -> list[dict[str, Any]]: ...


def _token(answer: Mapping[str, Any]) -> str:
    if "access_token" not in answer:
        raise ProgramFailed(_text(answer))
    if answer.get("token_source") != "broker":
        raise ProgramFailed("the token came not from Windows' broker, so it is not used")
    return str(answer["access_token"])


def _status(answer: Mapping[str, Any]) -> str:
    return str(getattr(answer.get("_broker_status"), "name", ""))


def _text(answer: Mapping[str, Any]) -> str:
    return str(answer.get("error_description") or answer.get("error") or "no token and no reason")
