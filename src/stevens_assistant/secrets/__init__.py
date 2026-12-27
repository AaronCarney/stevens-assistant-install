"""The secrets folder: the one module that reads and writes the product's own secrets, each a file
`<name>.dat` holding the hex of a DPAPI blob over UTF-16LE text (Stevens project,
`docs/design/secrets.md`).

No error raised here holds a secret's value, in its text or in an exception it is chained to.
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from secrets import token_bytes
from typing import Protocol

STORE_KEY = "store-key"
STORE_KEY_BYTES = 32

_NAME = re.compile(r"[A-Za-z0-9_-]+")


class Protector(Protocol):
    """What encrypts a secret for the current user: `dpapi.Dpapi`, or a test's stand-in.

    `unprotect` raises `OSError` where the blob is damaged or another user's.
    """

    def protect(self, plain: bytes) -> bytes: ...

    def unprotect(self, blob: bytes) -> bytes: ...


class SecretMissing(Exception):
    """The folder holds no secret of this name."""

    def __init__(self, name: str) -> None:
        super().__init__(f"the secret {name} is not in the secrets folder")
        self.name = name


class SecretUnreadable(Exception):
    """The secret's file is there but gives no usable value. The file is left as it was."""

    def __init__(self, name: str, reason: str) -> None:
        super().__init__(f"the secret {name} cannot be read: {reason}")
        self.name = name


class SecretsFolder:
    def __init__(self, folder: Path, protector: Protector) -> None:
        self._folder = folder
        self._protector = protector

    def read(self, name: str) -> str:
        """Raises `SecretMissing` or `SecretUnreadable`, each naming the secret."""
        path = self._path(name)
        try:
            content = path.read_bytes()
        except FileNotFoundError:
            raise SecretMissing(name) from None
        except OSError as error:
            raise SecretUnreadable(name, type(error).__name__) from None
        try:
            blob = bytes.fromhex(content.decode("ascii"))
        except ValueError:
            raise SecretUnreadable(name, "its file is not hex") from None
        if not blob:
            raise SecretUnreadable(name, "its file is empty")
        try:
            plain = self._protector.unprotect(blob)
        except OSError:
            raise SecretUnreadable(name, "Windows does not decrypt it for this user") from None
        try:
            return plain.decode("utf-16-le")
        except UnicodeDecodeError:
            pass
        # Raised outside the `except`, because the decoding error holds the decrypted bytes and
        # `from None` would only hide it.
        raise SecretUnreadable(name, "it does not hold text")

    def write(self, name: str, value: str) -> None:
        """Puts `value` in place of any older one; a write cut short leaves the older one."""
        path = self._path(name)
        text = self._protector.protect(value.encode("utf-16-le")).hex()
        self._folder.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=self._folder, prefix=f"{name}-", suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="ascii") as file:
                file.write(text)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def store_key(self, *, stores_exist: bool) -> bytes:
        """The key the four stores are encrypted with, made on first use.

        A new key is made only where no store exists, because one made beside existing stores would
        leave them unreadable for good. Raises as `read` does.
        """
        try:
            text = self.read(STORE_KEY)
        except SecretMissing:
            if stores_exist:
                raise
            key = token_bytes(STORE_KEY_BYTES)
            self.write(STORE_KEY, key.hex())
            return key
        try:
            key = bytes.fromhex(text)
        except ValueError:
            key = b""
        if len(key) != STORE_KEY_BYTES:
            raise SecretUnreadable(STORE_KEY, f"it is not a key of {STORE_KEY_BYTES} bytes")
        return key

    def _path(self, name: str) -> Path:
        if not _NAME.fullmatch(name):
            raise ValueError("a secret's name is letters, digits, hyphens and underscores")
        return self._folder / f"{name}.dat"
