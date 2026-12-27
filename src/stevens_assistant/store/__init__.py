"""The store engine: each of the core's four stores is its own SQLite file, encrypted with AES-256, in
WAL mode with full sync (Stevens project, `docs/design/store-engine.md`).

Only the module that owns a store opens it, and only this module imports the binding.
"""

from __future__ import annotations

from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from enum import StrEnum
from pathlib import Path
from threading import RLock

import apsw

from stevens_assistant.calls import Hidden

type Value = None | int | float | str | bytes
type Row = tuple[Value, ...]
type Change = Callable[..., list[Row]]
"""Runs one statement inside a transaction: `change(statement, values)`."""

StoreError = apsw.Error
"""The base of every error the binding raises, so that a caller of a `Store` can catch a failed read
or change without importing the binding."""

KEY_BYTES = 32


class StoreName(StrEnum):
    """The four stores; each is the file `<name>.db`."""

    GATE = "gate"
    PREPARED = "prepared"
    RECORDS = "records"
    SETTINGS = "settings"


class StoreRefused(Exception):
    """A store is not opened; its file is left as it was. Its text, for the log, names its path and
    why; `told` gives his words, which name each store refused and no path."""

    def __init__(self, name: StoreName, path: Path, logged: str) -> None:
        super().__init__(logged)
        self.name = name
        self.path = path

    @staticmethod
    def told(refused: Sequence[StoreRefused]) -> str:
        """His words for every store in `refused`, one sentence for each kind of refusal, in the
        order first met, naming its stores in theirs. Short and with no path or error text, so that
        a Windows notification shows them whole."""
        kinds: dict[type[StoreRefused], list[StoreName]] = {}
        for each in refused:
            kinds.setdefault(type(each), []).append(each.name)
        return " ".join(kind._sentence(names) for kind, names in kinds.items())

    @classmethod
    def _sentence(cls, names: Sequence[StoreName]) -> str:
        return f"{_stores(names)} cannot be opened: ask for help."


class StoreUnreadable(StoreRefused):
    """A store's file does not open with the key. A wrong key is not an old store, so he is not told
    to delete it."""

    def __init__(self, name: StoreName, path: Path, reason: str) -> None:
        super().__init__(name, path, f"the {name} store ({path}) does not open: {reason}")

    @classmethod
    def _sentence(cls, names: Sequence[StoreName]) -> str:
        verb, their = ("does", "its") if len(names) == 1 else ("do", "their")
        return (
            f"{_stores(names)} {verb} not open with {their} key: restore the assistant's folder"
            " from a backup, or get help."
        )


class StoreOutdated(StoreRefused):
    """A store was made at a lower schema version than its owner reads."""

    def __init__(self, name: StoreName, path: Path, found: int, version: int) -> None:
        super().__init__(
            name,
            path,
            f"the {name} store ({path}) was made at store version {found}; this version needs"
            f" {version}",
        )

    @classmethod
    def _sentence(cls, names: Sequence[StoreName]) -> str:
        files = _listed([f"{name}.db" for name in names])
        verb, its = ("is", "its") if len(names) == 1 else ("are", "their")
        return (
            f"{_stores(names)} {verb} out of date: delete {files} and {its} -wal and"
            " -shm files."
        )


class StoreNewer(StoreRefused):
    """A store was made at a higher schema version than its owner reads."""

    def __init__(self, name: StoreName, path: Path, found: int, version: int) -> None:
        super().__init__(
            name,
            path,
            f"the {name} store ({path}) was made at store version {found}; this version reads"
            f" {version}",
        )

    @classmethod
    def _sentence(cls, names: Sequence[StoreName]) -> str:
        verb = "is" if len(names) == 1 else "are"
        return f"{_stores(names)} {verb} from a newer version: start that version of the assistant."


def _stores(names: Sequence[StoreName]) -> str:
    """`The gate store`, or `The gate and records stores`."""
    return f"The {_listed(names)} store{'' if len(names) == 1 else 's'}"


def _listed(words: Sequence[str]) -> str:
    """`a`, `a and b`, or `a, b and c`."""
    if len(words) < 2:
        return "".join(words)
    return f"{', '.join(words[:-1])} and {words[-1]}"


class Store:
    """One open store. A change is made only inside `transaction`."""

    def __init__(self, connection: apsw.Connection, path: Path) -> None:
        self.path = path
        self._connection = connection
        self._lock = RLock()

    @contextmanager
    def transaction(self) -> Generator[Change]:
        """Commits every statement run in the block on leaving it, or none if the block raises."""

        def change(statement: str, values: Sequence[Value] = ()) -> list[Row]:
            return list(self._connection.execute(statement, tuple(values)))

        with self._lock, self._connection:
            yield change

    def rows(self, query: str, values: Sequence[Value] = ()) -> list[Row]:
        with self._lock:
            return list(self._connection.execute(query, tuple(values)))

    def close(self) -> None:
        with self._lock:
            self._connection.close()


def store_path(folder: Path, name: StoreName) -> Path:
    return folder / f"{name}.db"


def open_store(
    folder: Path,
    name: StoreName,
    key: Hidden[bytes] | bytes,
    schema: Sequence[str],
    *,
    version: int,
) -> Store:
    """Opens the store `name` in `folder`, and makes it with `schema` at schema `version` where it
    is new.

    Raises `StoreUnreadable` where its file does not open with `key`, and `StoreOutdated` or
    `StoreNewer` where it was made at another version: before 0.1.0 no store is migrated, so a store
    made before its schema changed is deleted before the assistant starts.
    """
    # A test may pass its throwaway key as bytes; the core never does.
    key = key if isinstance(key, Hidden) else Hidden(key)
    if version < 1:
        raise ValueError("a schema's version is 1 or more")
    if len(key) != KEY_BYTES:
        raise ValueError(f"a store key is {KEY_BYTES} bytes")
    path = store_path(folder, name)
    try:
        connection = apsw.Connection(str(path))
    except apsw.Error as error:
        raise StoreUnreadable(name, path, type(error).__name__) from error
    try:
        # AES-256 in SQLCipher 4's file form; the library's own default is ChaCha20.
        connection.pragma("cipher", "sqlcipher")
        connection.pragma("legacy", 4)
        _set_key(connection, name, path, key)
        found = connection.pragma("user_version")
        if found not in (0, version):
            connection.close()
            raise _refusal(name, path, int(found), version)
        connection.pragma("journal_mode", "wal")
        connection.pragma("synchronous", "FULL")
        # A temporary table or sort is not encrypted, so it is kept in memory, never in a file.
        connection.pragma("temp_store", "MEMORY")
        # SQLite enforces a schema's REFERENCES only on a connection that asks for it.
        connection.pragma("foreign_keys", "ON")
        store = Store(connection, path)
        if found == 0:
            with store.transaction() as change:
                for statement in schema:
                    change(statement)
                change(f"PRAGMA user_version = {int(version)}")
    except StoreRefused:
        connection.close()
        raise
    except (apsw.NotADBError, apsw.CorruptError, apsw.IOError, apsw.CantOpenError) as error:
        connection.close()
        raise StoreUnreadable(name, path, type(error).__name__) from error
    return store


def _refusal(name: StoreName, path: Path, found: int, version: int) -> StoreRefused:
    """The refusal of a store made at schema version `found`, where its owner reads `version`."""
    if found < version:
        return StoreOutdated(name, path, found, version)
    return StoreNewer(name, path, found, version)


def _set_key(connection: apsw.Connection, name: StoreName, path: Path, key: Hidden[bytes]) -> None:
    """Gives the connection the key. The binding's error for a failed key names the statement, key
    and all, so it is not raised or chained: `StoreUnreadable` is raised outside the `except`
    block, with only the error's type."""
    failed: str | None = None
    try:
        connection.pragma("hexkey", key.revealed().hex())
    except apsw.Error as error:
        failed = type(error).__name__
    if failed is not None:
        connection.close()
        raise StoreUnreadable(name, path, failed)
