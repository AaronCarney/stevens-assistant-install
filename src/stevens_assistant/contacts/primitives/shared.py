"""What every contacts primitive shares (Stevens project, E5.2; `docs/areas/assistant/areas/contacts/
design/contacts.md`). A slice uses no other slice, so this repeats the calendar's `answer_of`."""

from __future__ import annotations

import json
from collections.abc import Callable

from stevens_assistant.calls import Asker, Call, Command, ItemVersion, Route
from stevens_assistant.gate import Waiting
from stevens_assistant.m365.errors import (
    NotFoundOrInvalid,
    OutcomeUnknown,
    ProgramFailed,
)
from stevens_assistant.records import Work
from stevens_assistant.writes import AlreadyDone, Done, Result
from stevens_assistant.writes.effects import is_graph_id

type Submit = Callable[[Call], Result]
"""`writes.submit`, or a chain that ends in it."""


def answer_of(submit: Submit, call: Call) -> str:
    """The answer to a read, which `submit` always makes at once."""
    result = submit(call)
    if not isinstance(result, Done):
        raise TypeError(f"a read was answered with {type(result).__name__}")
    return result.answer


def checked_id(item: str, what: str) -> str:
    """`item`, where it can stand as one part of a Graph path (`..`, for one, would reach another)
    and, on mgraphctl's command line, is not read as an option."""
    if not is_graph_id(item) or item.startswith("-"):
        raise NotFoundOrInvalid(f"this is not the ID of {what}")
    return item


def made_in(answer: str, what: str) -> ItemVersion:
    """The item a write's answer names, by its ID and, where it has one, `changeKey`. Raises
    `OutcomeUnknown` where it names none."""
    try:
        named: object = json.loads(answer)
    except (ValueError, RecursionError):
        named = None
    match named:
        case {"id": str(item), "changeKey": str(version)}:
            return ItemVersion(item, version)
        case {"id": str(item)}:
            return ItemVersion(item)
        case _:
            raise OutcomeUnknown(
                f"softeria did not say which {what} it made or changed"
            )


def made(result: Result, what: str) -> ItemVersion:
    """The item a creation made, or the one the same request made before. Raises `OutcomeUnknown`
    where none is named, because it may have been made."""
    match result:
        case Done(answer=answer):
            return made_in(answer, what)
        case AlreadyDone(work=Work(items=items)):
            pass
        case AlreadyDone():
            items = ()
        case Waiting():
            raise TypeError(f"the {what} is held for his approval, and is not made yet")
    if not items:
        raise OutcomeUnknown(f"softeria did not say which {what} it made")
    return items[0]


def main_folder_call(asked_by: Asker) -> Call:
    """The read of his main Contacts folder by its well-known name, through mgraphctl's `api`
    (the contacts design, "When a step fails")."""
    return Call(
        Command(
            Route.MGRAPHCTL, "api", ("GET", "/me/contactFolders/contacts", "--json")
        ),
        asked_by,
    )


def main_folder(submit: Submit, asked_by: Asker) -> tuple[str, str]:
    """The Graph ID of his main Contacts folder and its name, as Graph gives it in his language, so
    that the folder list names it (contacts R-397; E9.2 F14). Raises `ProgramFailed` where the
    answer lacks either."""
    match _main_folder_read(submit, asked_by):
        case {"id": str(folder), "displayName": str(name)} if is_graph_id(folder):
            return folder, name
        case _:
            raise ProgramFailed(
                "mgraphctl did not give the ID and the name of his main Contacts folder"
            )


def main_folder_id(submit: Submit, asked_by: Asker) -> str:
    """The Graph ID of his main Contacts folder. Raises `ProgramFailed` where the answer names
    none."""
    match _main_folder_read(submit, asked_by):
        case {"id": str(folder)} if is_graph_id(folder):
            return folder
        case _:
            raise ProgramFailed(
                "mgraphctl did not give the ID of his main Contacts folder"
            )


def _main_folder_read(submit: Submit, asked_by: Asker) -> object:
    """The answer to `main_folder_call` as JSON, or None where it is not JSON."""
    answer = answer_of(submit, main_folder_call(asked_by))
    try:
        read: object = json.loads(answer)
    except (ValueError, RecursionError):
        return None
    return read
