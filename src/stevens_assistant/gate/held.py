"""A held call as text, for the gate's store (Stevens project,
`docs/areas/approvals/design/gate.md`, "Data"), and beside it the action `deciding` rules it by, so
that a call held for an update's prompt is ruled again when it is released (R-151)."""

from __future__ import annotations

import json
from base64 import b64decode, b64encode
from dataclasses import asdict, replace
from datetime import datetime
from typing import Any, cast

from stevens_assistant import deciding
from stevens_assistant.calls import (
    Asker,
    Attachment,
    Call,
    Command,
    EventAfter,
    EventKind,
    FolderHolds,
    ItemVersion,
    Message,
    ReadText,
    RepliesNow,
    Route,
)
from stevens_assistant import settings
from stevens_assistant.settings.records import ItemFacts, Part, Setting
from stevens_assistant.settings.store import value_from_body, value_to_body


def to_text(call: Call) -> str:
    return json.dumps(asdict(call), default=_encoded)


def from_text(text: str) -> Call:
    held = json.loads(text)
    return Call(
        command=_command(held["command"]),
        asked_by=Asker(**held["asked_by"]),
        items=tuple(ItemVersion(**item) for item in held["items"]),
        content=None if held["content"] is None else _message(held["content"]),
        description=held["description"],
        prepared=held["prepared"],
        # A call held before a call had these nine has none of their keys.
        event=None if held.get("event") is None else _event(held["event"]),
        before=_reads_before(held.get("before")),
        read=_answers(held.get("read")),
        kind=held.get("kind"),
        zone=held.get("zone"),
        instead_of=held.get("instead_of"),
        folder_holds=None
        if held.get("folder_holds") is None
        else FolderHolds(**held["folder_holds"]),
        replies_now=None
        if held.get("replies_now") is None
        else RepliesNow(**held["replies_now"]),
        made_from=held.get("made_from"),
        from_his_account=_read_texts(held.get("from_his_account")),
    )


def _read_texts(held: Any) -> tuple[ReadText, ...]:
    """A call held before a call named its read texts with their places has none of them."""
    given = cast(list[object], held or [])
    named = [cast(dict[str, Any], each) for each in given if isinstance(each, dict)]
    return tuple(
        ReadText(tuple(cast(list[str | int], each["place"])), str(each["text"]), bool(each["end"]))
        for each in named
    )


def _command(held: dict[str, Any]) -> Command:
    return Command(Route(held["route"]), held["name"], tuple(held["arguments"]))


def _reads_before(held: Any) -> tuple[Command, ...]:
    """A call held when it had one read or none keeps it as one command or null."""
    if held is None:
        return ()
    if isinstance(held, dict):
        return (_command(cast(dict[str, Any], held)),)
    return tuple(_command(each) for each in cast(list[dict[str, Any]], held))


def _answers(held: Any) -> tuple[str, ...]:
    """A call held when it had one read keeps its answer as one string, or null."""
    if held is None:
        return ()
    if isinstance(held, str):
        return (held,)
    return tuple(cast(list[str], held))


def _event(held: dict[str, Any]) -> EventAfter:
    return EventAfter(
        kind=None if held["kind"] is None else EventKind(held["kind"]),
        gone=held["gone"],
        sends_update=held["sends_update"],
        also_to=tuple(held["also_to"]),
    )


def _message(held: dict[str, Any]) -> Message:
    return Message(
        to=tuple(held["to"]),
        cc=tuple(held["cc"]),
        bcc=tuple(held["bcc"]),
        subject=held["subject"],
        text=held["text"],
        quoted=held["quoted"],
        attachments=tuple(
            Attachment(file["name"], b64decode(file["content"]))
            for file in held["attachments"]
        ),
        # A message held before a message had these nine has none of their keys.
        body_type=held.get("body_type", "text"),
        importance=held.get("importance", "normal"),
        reply_to=tuple(held.get("reply_to", ())),
        sender=held.get("sender"),
        send_at=held.get("send_at"),
        deliver_at=held.get("deliver_at"),
        read_receipt=held.get("read_receipt", False),
        delivery_receipt=held.get("delivery_receipt", False),
        sent_by=held.get("sent_by"),
    )


def _encoded(value: object) -> str:
    """JSON has no form for an attachment's bytes, the one value in a call it cannot hold."""
    if isinstance(value, bytes):
        return b64encode(value).decode("ascii")
    raise TypeError(f"a call holds no {type(value).__name__}")


def action_to_text(action: deciding.Action) -> str:
    """The action as `deciding` takes it, as text."""
    item = action.item
    return json.dumps(
        {
            # By its name alone: the appendix gives the rest, and only `deciding` reads a level.
            "row": action.row.name,
            "effect": action.effect.value,
            "item": {
                "sender": item.sender,
                "recipients": list(item.recipients),
                "folder": item.folder,
                "subject": item.subject,
                "kind": item.kind,
                "tags": None if item.tags is None else sorted(item.tags),
                "at": None if item.at is None else item.at.isoformat(),
                "count": item.count,
                "days_in_folder": item.days_in_folder,
            },
            "asked_by": action.asked_by.value,
            "queued_at": action.queued_at.isoformat(),
            "recipients": list(action.recipients),
            "destination": action.destination,
            "sender_verified": action.sender_verified,
            "permitted": action.permitted,
            # The parts in the settings store's own form, carried by a setting that holds them.
            "request_parts": value_to_body(_carrier(action.request_parts))["parts"],
        },
        sort_keys=True,
    )


def action_from_text(text: str) -> deciding.Action:
    """The inverse of `action_to_text`."""
    body = json.loads(text)
    item = body["item"]
    parts = value_from_body({**_CARRIER, "parts": body["request_parts"]})
    assert isinstance(parts, Setting)
    return deciding.Action(
        row=settings.row(str(body["row"])),
        effect=deciding.Effect(body["effect"]),
        item=ItemFacts(
            sender=item["sender"],
            recipients=tuple(item["recipients"]),
            folder=item["folder"],
            subject=item["subject"],
            kind=item["kind"],
            tags=None if item["tags"] is None else frozenset(item["tags"]),
            at=None if item["at"] is None else datetime.fromisoformat(item["at"]),
            count=item["count"],
            days_in_folder=item["days_in_folder"],
        ),
        asked_by=deciding.Asker(body["asked_by"]),
        queued_at=datetime.fromisoformat(body["queued_at"]),
        recipients=tuple(body["recipients"]),
        destination=body["destination"],
        sender_verified=body["sender_verified"],
        permitted=body["permitted"],
        request_parts=parts.parts,
    )


_CARRIER: dict[str, Any] = {
    "named": False,
    "id": "request-parts",
    "version": 1,
    "source": {"kind": "first default", "update": None, "at": None},
    "gated": True,
    "start": {"kind": "request", "happening": None, "times": []},
    "action": "",
    "destination": None,
    "reach": "new only",
    "level": "asks",
    "alert": False,
    "end": None,
    "waiting": False,
    "parts": [],
}
"""A setting, in the settings store's text form, that only carries a request's parts through it."""


def _carrier(parts: tuple[Part, ...]) -> Setting:
    carrier = value_from_body(_CARRIER)
    assert isinstance(carrier, Setting)
    return replace(carrier, parts=parts)
