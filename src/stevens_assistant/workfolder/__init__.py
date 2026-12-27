"""The sessions' working folder: the product's own file tools, which act inside it alone (Stevens
project, `docs/spec/choices.md`, CH-112).

An attachment saved into it (C22, Mail 10) holds text from others, so its text reaches a model only
through the hidden-text step, as the mail tools give a message's parts (arrivals R-114, R-86;
`mail.operations.reading`). The folder keeps which files were saved: `writes` names each before it
puts the file there, and a file a model writes with the folder's own `write` is its own again.
"""

from __future__ import annotations

import email
import email.policy
import json
import ntpath
import os
import tempfile
import threading
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from email.message import Message
from pathlib import Path, PureWindowsPath
from typing import cast

from stevens_assistant.arrivals import (
    HiddenTextUnchecked,
    is_invisible,
    mark_from_others,
    visible_html_text,
    visible_text,
)
from stevens_assistant.calls import UNCHECKED

_CONTROL_FILES = {"claude.md", "claude.local.md"}
"""The names, in lower case, of what sets what a Claude Code session may do. Those that begin with a
dot, such as .claude, .mcp.json and .git, are refused with every other such name."""

_DOCUMENTS = {".md", ".txt", ".csv"}
"""The endings of what may be written. Git and the programs a session starts run in the folder and
would take another kind of file there as their own, such as a bare repository's config or a script."""


_NOT_IN_A_NAME = '<>:"/\\|?*'
"""The characters Windows refuses in a file's name, beside the control characters."""


def safe_characters(name: str) -> str:
    """`name` with each character Windows refuses in a file's name, each control character and each
    character `arrivals.visible_text` removes as invisible, as `_`: the one rule by which C22 and
    Mail 10 name a saved attachment, so that no character he cannot see reaches a model in a name
    (CH-112; arrivals R-114)."""
    return "".join(
        "_"
        if c in _NOT_IN_A_NAME or unicodedata.category(c) in ("Cc", "Cs") or is_invisible(c)
        else c
        for c in name
    )


def _as_windows_compares(name: str) -> str:
    """`name` as Windows compares names: each character in upper case where that is one character,
    so case-insensitive but not casefolded, and `ß` and `ss`, or the Kelvin sign and `k`, stay two
    names."""
    return "".join(upper if len(upper := c.upper()) == 1 else c for c in name)


class Refused(Exception):
    """The path is outside the working folder, or names a file that controls a session or a program."""


@dataclass(frozen=True)
class Found:
    """A line that holds the text searched for."""

    path: str
    line: int
    text: str


class WorkFolder:
    """Paths are given and returned relative to the folder, returned ones with forward slashes."""

    def __init__(self, folder: Path, saves: Path | None = None) -> None:
        """`saves` is the file, outside the folder, that keeps which of its files are saved
        attachments, so that the next start knows them too; with none, only this one knows them."""
        self._folder = folder.resolve(strict=True)
        self._saves = saves
        self._lock = threading.Lock()
        self._saved = self._kept()

    def saved(self, path: str) -> None:
        """Keeps that the file `path` names is an attachment saved into the folder, or about to be,
        so that its text is given only through the hidden-text step. Raises `OSError` where `saves`
        cannot be written; the file is then known as saved until this folder is closed."""
        name = self.named(self.resolve(path))
        with self._lock:
            self._saved.add(name)
            self._keep()

    def read(self, path: str) -> str:
        """A saved attachment gives only what the hidden-text step gives of it (`_seen`), each text
        marked as from others or `UNCHECKED` in its place; any other file gives its text as it is.
        Raises `UnicodeDecodeError` where a file that was not saved is not text."""
        file = self.resolve(path)
        if not self._was_saved(file):
            return file.read_bytes().decode("utf-8")
        return "\n".join(
            UNCHECKED if text is None else mark_from_others([(field, text)])
            for field, text in _seen(file)
        )

    def write(self, path: str, text: str) -> None:
        """Replaces the file, and makes the folders above it. A saved attachment written over is
        the writer's own text, given back as written."""
        file = self.resolve(path)
        if file.suffix.casefold() not in _DOCUMENTS:
            raise Refused(f"{path!r} is not a document; its name must end in .md, .txt or .csv")
        written_over = self._saved_as(file)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(text.encode("utf-8"))
        if written_over:
            with self._lock:
                self._saved -= written_over
                self._keep()

    def list(self, path: str = ".") -> list[str]:
        """The names in one folder, with a slash after each folder's."""
        return sorted(
            entry.name + ("/" if entry.is_dir() else "") for entry in self.resolve(path).iterdir()
        )

    def search(self, text: str) -> list[Found]:
        """The lines of every text file that hold `text`, whatever its case. A saved attachment is
        searched only in the text the hidden-text step gives of it, and each line found is marked as
        from others; a text the step cannot check is never searched, so no answer tells what it
        holds."""
        wanted = text.casefold()
        return [
            Found(path, number, shown)
            for path, lines in self._texts()
            for number, (shown, searched) in enumerate(lines, start=1)
            if searched is not None and wanted in searched.casefold()
        ]

    def _texts(self) -> Iterator[tuple[str, list[tuple[str, str | None]]]]:
        """Each text file's lines, each as it is given and as it is searched."""
        for file in sorted(self._folder.rglob("*")):
            path = file.relative_to(self._folder).as_posix()
            try:
                if not file.is_file():
                    continue
                resolved = self.resolve(path)
                if self._was_saved(resolved):
                    yield path, _seen_lines(resolved)
                else:
                    content = resolved.read_bytes().decode("utf-8")
                    yield path, [(line, line) for line in content.splitlines()]
            except (Refused, UnicodeDecodeError):
                continue

    def _named_alike(self, file: Path) -> set[str]:
        """The saved attachments whose names Windows takes for the name of `file`, a path `resolve`
        gave."""
        name = _as_windows_compares(self.named(file))
        with self._lock:
            return {saved for saved in self._saved if _as_windows_compares(saved) == name}

    def _was_saved(self, file: Path) -> bool:
        return bool(self._named_alike(file))

    def _saved_as(self, file: Path) -> set[str]:
        """The saved attachments that are `file` itself, which is there now: a name alike that
        names another file, as where the folder keeps case apart, is not one."""
        return {saved for saved in self._named_alike(file) if _same_file(self._folder / saved, file)}

    def _kept(self) -> set[str]:
        """The saved attachments `saves` keeps. Where it is there but cannot be read, every file in
        the folder is taken as saved, so that none of them is read as it is."""
        if self._saves is None or not self._saves.exists():
            return set()
        try:
            kept: object = json.loads(self._saves.read_text(encoding="utf-8"))
            names = cast("list[object]", kept) if isinstance(kept, list) else None
            if names is not None and all(isinstance(name, str) for name in names):
                return {str(name) for name in names}
        except (OSError, ValueError, RecursionError):
            pass
        return {self.named(file) for file in self._folder.rglob("*") if file.is_file()}

    def _keep(self) -> None:
        """Writes the saved attachments to `saves` whole, by a replace, so that a failed write
        leaves the last one."""
        if self._saves is None:
            return
        handle, written = tempfile.mkstemp(prefix=".saves-", dir=self._saves.parent)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as kept:
                json.dump(sorted(self._saved), kept)
            os.replace(written, self._saves)
        except BaseException:
            Path(written).unlink(missing_ok=True)
            raise

    def named(self, file: Path) -> str:
        """The path the folder's tools take for `file`, a path `resolve` gave: relative to the
        folder, with forward slashes. Raises `ValueError` for a path outside it."""
        return file.relative_to(self._folder).as_posix()

    def resolve(self, path: str) -> Path:
        """The file or folder `path` names inside the folder, for any product tool that acts on a file
        he names. Raises `Refused` as the folder's own tools do."""
        # Read as Windows paths, so that the checks are the same wherever they run.
        given = PureWindowsPath(path)
        # Refused before it is resolved, because Windows would sign in to a server the path names.
        if given.anchor:
            raise Refused(f"{path!r} is not a path inside the working folder")
        # Checked as given too, because Windows resolves some spellings to another name.
        if ntpath.isreserved(path):
            raise Refused(f"{path!r} has a name that Windows reserves or reads as another")
        resolved = (self._folder / path).resolve()
        if not resolved.is_relative_to(self._folder):
            raise Refused(f"{path!r} is outside the working folder")
        inside = str(resolved.relative_to(self._folder))
        names = given.parts + PureWindowsPath(inside).parts
        if any(
            name.casefold() in _CONTROL_FILES or (name.startswith(".") and name != "..")
            for name in names
        ):
            raise Refused(f"{path!r} may control a session or a program")
        return resolved


def _same_file(one: Path, other: Path) -> bool:
    """Whether both are there and are one file; where either has gone, they are not."""
    try:
        return os.path.samefile(one, other)
    except OSError:
        return False


def _seen(file: Path) -> list[tuple[str, str | None]]:
    """What the hidden-text step gives of a saved attachment: each text from others with the name
    its mark takes, or None for a text the step cannot check. Only an attached message, saved as
    `.eml`, holds HTML that says what in it he would not see: each of its headers is given with the
    character pass, each HTML part that is its text as the text he would see, and each plain part as
    unchecked, as the mail tools give a message's source; an attached file in it is not read. Any
    other file, plain text, a PDF, a picture or a saved event or contact, is unchecked whole."""
    if file.suffix.casefold() != ".eml":
        return [("file", None)]
    message = email.message_from_bytes(file.read_bytes(), policy=email.policy.default)
    headers: list[tuple[str, str | None]] = [
        ("header", f"{name}: {_header_text(value)}") for name, value in message.items()
    ]
    return headers + list(_parts(message))


def _seen_lines(file: Path) -> list[tuple[str, str | None]]:
    """`_seen`'s texts line by line, each line as it is given, marked, and as it is searched, or
    `UNCHECKED` and never searched in place of a text the step cannot check."""
    lines: list[tuple[str, str | None]] = []
    for field, text in _seen(file):
        if text is None:
            lines.append((UNCHECKED, None))
        else:
            lines += [
                (mark_from_others([(field, line)]), line)
                for line in visible_text(text).splitlines()
            ]
    return lines


def _parts(part: Message) -> Iterator[tuple[str, str | None]]:
    if part.get_content_disposition() == "attachment":
        return
    if part.is_multipart():
        payload: object = part.get_payload()
        children: list[Message] = [
            cast("Message", child)
            for child in (cast("list[object]", payload) if isinstance(payload, list) else [])
            if isinstance(child, Message)
        ]
        for child in children:
            yield from _parts(child)
        return
    kind = part.get_content_type()
    content = part.get_payload(decode=True)
    data = content if isinstance(content, bytes) else b""
    if kind == "text/plain" and data:
        yield "part", None
    elif kind == "text/html":
        try:
            yield "part", visible_html_text(_decoded(data, part.get_content_charset()))
        except HiddenTextUnchecked:
            yield "part", None


def _header_text(value: object) -> str:
    """The header's value with its encoded words decoded, so that no text hides in them, and any
    byte that is not text replaced."""
    return str(value).encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def _decoded(data: bytes, charset: str | None) -> str:
    try:
        return data.decode(charset or "utf-8", errors="replace")
    except LookupError:
        return data.decode("utf-8", errors="replace")
