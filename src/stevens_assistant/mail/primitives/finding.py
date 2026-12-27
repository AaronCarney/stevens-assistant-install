"""The primitives that find his messages (Stevens project,
`docs/areas/assistant/areas/mail/design/mail.md`, "Pieces": Mail 1, 3, 4 and 58): one function per
action.

Each has a function that builds its `Call` and one that reads its answer. The primitive joins them
around `submit`, which is `writes.submit` or a chain that ends in it.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from stevens_assistant.calls import Asker, Call, Command, Route
from stevens_assistant.m365.errors import NotFoundOrInvalid, ProgramFailed
from stevens_assistant.mail.primitives import (
    ListedMessage,
    Submit,
    UnreadableTime,
    folder_messages_call,
    folder_messages_in,
    listed_pages,
    read_time,
    with_smtp_senders,
)
from stevens_assistant.writes import Done

_PAGE_SIZE = 500

# Graph ends a `$search` over messages with no error and no next link. Others report it ending at
# 255 to 275 results, and 250 was once the documented limit
# (`docs/research/2026-12-22-r1-64-search-cap/findings.md`), so an answer this long may be short.
_SEARCH_MAY_STOP_AT = 250

_LISTED_FIELDS = (
    "id",
    "changeKey",
    "internetMessageId",
    "subject",
    "from",
    "toRecipients",
    "receivedDateTime",
    "isRead",
    "hasAttachments",
    "bodyPreview",
)

_NEWEST_FIRST = "receivedDateTime desc"

_EVER = "receivedDateTime ge 1900-01-01T00:00:00Z"
"""A clause every message meets, which puts the time received first in a filter that orders by it
and has no time of its own (`search_call`)."""


# Mail 1, every message


def list_messages(
    submit: Submit, asked_by: Asker, *, with_headers: bool = False, immutable_ids: bool = False
) -> tuple[ListedMessage, ...]:
    """Every message in all his folders, each once, the newest first. `with_headers` gives each
    message its internet headers, which the take-in's sender check reads (R-91, R-121), and
    `immutable_ids`, which needs it, names each by its immutable ID (records R-66)."""
    if immutable_ids and not with_headers:
        raise ValueError("Mail 1 asks for immutable IDs only by api, with headers")
    if with_headers:
        listed = listed_pages(
            submit,
            "/me/messages",
            "/me/messages",
            _MAIL_1_FIELDS,
            asked_by,
            immutable_ids=immutable_ids,
        )
    else:
        listed = folder_messages_in(_read(submit, list_messages_call(asked_by)))
    return with_smtp_senders(submit, listed, asked_by)


@dataclass(frozen=True)
class NewestMessages:
    """The newest of his messages, and how many older ones are left out."""

    messages: tuple[ListedMessage, ...]
    more: int


def list_newest_messages(submit: Submit, asked_by: Asker, newest: int) -> NewestMessages:
    """As `list_messages`, cut to the newest `newest` before any sender is read again, so that an
    older message left out costs no call (meta's review of E4.1b item 7, 2)."""
    listed = folder_messages_in(_read(submit, list_messages_call(asked_by)))
    kept = listed[:newest]
    return NewestMessages(with_smtp_senders(submit, kept, asked_by), more=len(listed) - len(kept))


def list_newest_folder_messages(
    submit: Submit, folder: str, asked_by: Asker, newest: int
) -> NewestMessages:
    """As `list_folder_messages` without headers, cut to the newest `newest` of `folder` before any
    sender is read again, as `list_newest_messages` cuts his mailbox (meta's open item 4)."""
    listed = folder_messages_in(_read(submit, folder_messages_call(folder, asked_by)))
    kept = listed[:newest]
    return NewestMessages(with_smtp_senders(submit, kept, asked_by), more=len(listed) - len(kept))


_MAIL_1_FIELDS = (
    *_LISTED_FIELDS,
    "parentFolderId",
    "ccRecipients",
    "sentDateTime",
    "conversationId",
)
"""Also where each message is, who was copied, when it was sent and its conversation, which taking
in his account records (Stevens `docs/areas/records/design/take-in.md`; records R-67)."""


def list_messages_call(asked_by: Asker) -> Call:
    return _list_call(asked_by, {"orderby": _NEWEST_FIRST}, _MAIL_1_FIELDS)


# Mail 3, search


@dataclass(frozen=True)
class Searched:
    messages: tuple[ListedMessage, ...]
    cut_short: bool
    """Whether messages that match may be missing, which only a search in KQL, one with words or a
    recipient, can leave (Stevens project, `mail-decisions/2026-12-22.md`, "A Mail 3 search by
    recipient goes in KQL, words or not")."""


def search(
    submit: Submit,
    asked_by: Asker,
    *,
    words: str | None = None,
    sender: str | None = None,
    recipient: str | None = None,
    read: bool | None = None,
    after: datetime | None = None,
    before: datetime | None = None,
    keep: Callable[[tuple[ListedMessage, ...]], int] | None = None,
) -> Searched:
    """The messages in all his folders that meet everything given, each once, in the order Graph
    sends them. `sender` and `recipient` are whole addresses; `after` and `before` bound the time
    received, both included. `keep`, given the messages found, says how many of the first of them
    the caller will use; the rest are left out before any sender is read again, and the result is
    then cut short (meta's open item 4)."""
    call = search_call(
        asked_by,
        words=words,
        sender=sender,
        recipient=recipient,
        read=read,
        after=after,
        before=before,
    )
    answer = _read(submit, call)
    found = searched_in(
        answer, words=words, recipient=recipient, read=read, after=after, before=before
    )
    if keep is not None:
        kept = found.messages[: keep(found.messages)]
        if len(kept) < len(found.messages):
            found = Searched(kept, cut_short=True)
    return replace(found, messages=with_smtp_senders(submit, found.messages, asked_by))


def searched_in(
    answer: str,
    *,
    words: str | None = None,
    recipient: str | None = None,
    read: bool | None = None,
    after: datetime | None = None,
    before: datetime | None = None,
) -> Searched:
    """The answer to the call `search_call` makes for the same criteria (the sender is not needed
    to read it). Graph filtered a search with neither words nor a recipient whole. One in KQL, with
    words or a recipient, is given less the messages that `read`, `after` and `before` leave out.
    Raises `ProgramFailed` where the answer is no list, or not the whole of one."""
    messages = folder_messages_in(answer)
    if words is None and recipient is None:
        return Searched(messages, cut_short=False)
    # Counted as Graph sent them, because its stop counts those that are left out here too.
    sent = len(json.loads(answer)["value"])
    kept = tuple(
        message
        for message in messages
        if (read is None or message.read == read)
        and (after is None or message.received >= after)
        and (before is None or message.received <= before)
    )
    return Searched(kept, cut_short=sent >= _SEARCH_MAY_STOP_AT)


def search_call(
    asked_by: Asker,
    *,
    words: str | None = None,
    sender: str | None = None,
    recipient: str | None = None,
    read: bool | None = None,
    after: datetime | None = None,
    before: datetime | None = None,
) -> Call:
    """With words or a recipient, every criterion but read state goes in KQL inside `$search`,
    because Graph refuses `$search` with `$filter` or `$orderby`, and KQL has no documented property
    for read state. A recipient goes there even without words, because Graph refused the `$filter`
    form of one, lambdas over `toRecipients`, `ccRecipients` and `bccRecipients`, in T86 (Stevens
    project, `mail-decisions/2026-12-22.md`, "A Mail 3 search by recipient goes in KQL, words or
    not"). With neither, every criterion goes in `$filter`, and the messages are asked for the
    newest first, so that a result cut short keeps the newest (review FD 10). Graph refuses
    `$orderby` with `$filter` unless each property ordered by is in the filter, before any that is
    not, in the same order (Microsoft Graph docs, `api-reference/v1.0/api/user-list-messages.md`,
    "Using filter and orderby in the same query": "InefficientFilter"), so the filter starts with
    the time received, which a search without a time bounds by `_EVER`. Raises `NotFoundOrInvalid`
    for words or an address that hold nothing to match, and `ValueError` for a time without its
    zone."""
    for time in (after, before):
        if time is not None and time.utcoffset() is None:
            raise ValueError("a time to search by needs its time zone")
    if words is not None or recipient is not None:
        return _list_call(asked_by, {"search": _kql(words, sender, recipient, after, before)})
    clauses: list[str] = []
    if after is not None:
        clauses.append(f"receivedDateTime ge {_utc(after)}")
    if before is not None:
        clauses.append(f"receivedDateTime le {_utc(before)}")
    if sender is not None:
        clauses.append(f"from/emailAddress/address eq {_literal(sender)}")
    if read is not None:
        clauses.append(f"isRead eq {'true' if read else 'false'}")
    if clauses and after is None and before is None:
        clauses.insert(0, _EVER)
    more: dict[str, object] = {"filter": " and ".join(clauses)} if clauses else {}
    return _list_call(asked_by, {**more, "orderby": _NEWEST_FIRST})


def _kql(
    words: str | None,
    sender: str | None,
    recipient: str | None,
    after: datetime | None,
    before: datetime | None,
) -> str:
    """The `$search` value, for words, a recipient or both. Each word is a quoted phrase of its
    own, so that none is read as a property or an operator, and each address is the quoted value of
    its property. The days are those that cover the times wherever Graph takes a day to begin, which
    it does not document: time zones run from 12 hours behind UTC to 14 ahead."""
    if words is None and recipient is None:
        raise ValueError("a search in KQL needs words or a recipient")
    clauses: list[str] = []
    if words is not None:
        found = _unquoted(words)
        if not found:
            raise NotFoundOrInvalid("there is no word to search for")
        clauses.append(" ".join(_phrase(word) for word in found))
    for name, address in (("from", sender), ("recipients", recipient)):
        if address is None:
            continue
        parts = _unquoted(address)
        if not parts:
            raise NotFoundOrInvalid("an address to search by is empty")
        clauses.append(f"{name}:{_phrase(' '.join(parts))}")
    if after is not None:
        first = (after.astimezone(UTC) - timedelta(hours=12)).date()
        clauses.append(f"received>={first.isoformat()}")
    if before is not None:
        last = (before.astimezone(UTC) + timedelta(hours=14)).date()
        clauses.append(f"received<={last.isoformat()}")
    return '"' + " AND ".join(clauses) + '"'


def _unquoted(value: str) -> list[str]:
    """The parts of `value` between spaces, quotes and backslashes. KQL has no escape for a quote
    inside a phrase, so none may stay, and the search does not match on either."""
    return value.replace('"', " ").replace("\\", " ").split()


def _phrase(text: str) -> str:
    """`text`, which holds no quote, as a KQL phrase inside the quoted `$search` value."""
    return f'\\"{text}\\"'


def _literal(address: str) -> str:
    """`address` as an OData string literal. Raises `NotFoundOrInvalid` for a blank one."""
    if not address.strip():
        raise NotFoundOrInvalid("an address to search by is empty")
    return _quoted(address)


def _quoted(value: str) -> str:
    """`value` as an OData string literal, which only a quote could end, and a doubled quote does
    not."""
    doubled = value.replace("'", "''")
    return f"'{doubled}'"


def _utc(time: datetime) -> str:
    return time.astimezone(UTC).isoformat().replace("+00:00", "Z")


# Mail 4, search ranked by Microsoft Search

# The most Graph gives of messages in one page of `POST /search/query`.
_RANKED_PAGE_SIZE = 25

# With `enableTopResults`, Graph ranks this many messages by relevance and sends them first on the
# first page. It marks none of them, so they are known by their place. The later pages then pass over
# as many messages (T83, `docs/research/2026-12-22-t83-search/findings.md`), so only the first page
# is asked for with it, and only its top results are kept.
_TOP_RESULTS = 3

# Graph refuses with status 400 a request whose `from` plus `size` passes this (T83).
_RANKED_CEILING = 1000

# Graph's message and the kinds of message derived from it.
_MESSAGE_TYPES = frozenset(
    f"#microsoft.graph.{kind}"
    for kind in ("message", "eventMessage", "eventMessageRequest", "eventMessageResponse")
)


@dataclass(frozen=True)
class FoundMessage:
    """A message as Microsoft Search gives it, which has no version marker, read state or
    recipients."""

    id: str
    internet_message_id: str | None
    subject: str
    sender: str | None
    received: datetime
    has_attachments: bool
    preview: str
    top_result: bool
    """Whether it is one of the three Microsoft Search ranks most relevant."""


@dataclass(frozen=True)
class Ranked:
    messages: tuple[FoundMessage, ...]
    """The top results first, the most relevant first, then the rest newest first."""
    more: bool
    """Whether messages that match may be missing."""
    ranked_by_relevance: int
    """How many messages, from the start, are in order of relevance: never more than three, since
    Microsoft Search ranks no more. The rest are in order of the time received."""


def search_ranked(submit: Submit, words: str, asked_by: Asker) -> Ranked:
    """His messages that match `words`: the three Microsoft Search ranks most relevant, then the
    rest newest first. One request gives the top results. The rest come from every page of the same
    query without them, which holds each match once, newest first. The paging ends where Graph says
    no more results are available, or at the last page Graph gives, where the result says that
    messages may be missing."""
    call = search_ranked_call(words, asked_by, top_results=True)
    top = search_ranked_in(_read(submit, call), top_results=True)
    messages = [message for message in top.messages if message.top_result]
    more, start = True, 0
    while more and start < _RANKED_CEILING:
        page = search_ranked_in(_read(submit, search_ranked_call(words, asked_by, start=start)))
        messages.extend(page.messages)
        more = page.more
        start += _RANKED_PAGE_SIZE
    return _ranked(messages, more)


def search_ranked_call(
    words: str, asked_by: Asker, *, start: int = 0, top_results: bool = False
) -> Call:
    """One page, from the match numbered `start`, of Microsoft Search's answer to `words`, which is
    its own query and which the entity type keeps to his messages. mgraphctl's `search` command
    cannot ask for the top results, so the request goes through its `api` command."""
    if not words.strip():
        raise NotFoundOrInvalid("there is no word to search for")
    query = {
        "entityTypes": ["message"],
        "query": {"queryString": words},
        "from": start,
        "size": _RANKED_PAGE_SIZE,
        "enableTopResults": top_results,
    }
    body = json.dumps({"requests": [query]})
    arguments = ("POST", "/search/query", "--body", body, "--json")
    return Call(Command(Route.MGRAPHCTL, "api", arguments), asked_by)


def search_ranked_in(answer: str, *, top_results: bool = False) -> Ranked:
    """One page of the search. `top_results` says that it is a first page asked for with them, whose
    first three hits they are. Raises `ProgramFailed` where the answer is no search result."""
    try:
        result: Any = json.loads(answer)
        container = result["value"][0]["hitsContainers"][0]
        # Graph's container holds no `hits` where nothing matched or past the end, which ends the
        # paging.
        more = bool(container["moreResultsAvailable"]) and "hits" in container
        messages: list[FoundMessage] = []
        for place, hit in enumerate(container.get("hits", [])):
            if hit["resource"]["@odata.type"] in _MESSAGE_TYPES:
                messages.append(_found(hit, top_result=top_results and place < _TOP_RESULTS))
    except UnreadableTime as error:
        raise ProgramFailed("mgraphctl's answer gives a time that cannot be read") from error
    except (ValueError, LookupError, TypeError, AttributeError, RecursionError) as error:
        raise ProgramFailed("mgraphctl's answer is not a search result") from error
    return _ranked(messages, more)


def _ranked(messages: Iterable[FoundMessage], more: bool) -> Ranked:
    # A message a later page sends again, as the pages send each top result again and as mail
    # arriving during the paging moves the pages on, keeps its first, higher place.
    once: dict[str, FoundMessage] = {}
    for message in messages:
        once.setdefault(message.id, message)
    top = sum(message.top_result for message in once.values())
    return Ranked(tuple(once.values()), more, ranked_by_relevance=top)


def _found(hit: Any, *, top_result: bool) -> FoundMessage:
    message = hit["resource"]
    match message.get("from"):
        case {"emailAddress": {"address": str(address)}}:
            sender = address
        case _:
            sender = None
    return FoundMessage(
        id=hit["hitId"],
        internet_message_id=message.get("internetMessageId"),
        subject=message.get("subject") or "",
        sender=sender,
        received=read_time(message["receivedDateTime"]),
        has_attachments=bool(message.get("hasAttachments")),
        preview=message.get("bodyPreview") or "",
        top_result=top_result,
    )


# Mail 58, a conversation


def get_conversation(
    submit: Submit, conversation: str, asked_by: Asker
) -> tuple[ListedMessage, ...]:
    """Every message of the conversation with the ID `conversation`, in whichever folder it sits,
    in the order sent."""
    listed = conversation_in(_read(submit, conversation_call(conversation, asked_by)))
    return with_smtp_senders(submit, listed, asked_by)


def conversation_call(conversation: str, asked_by: Asker) -> Call:
    """No `$orderby`, because Graph refuses as too complex one on a field the filter does not
    hold."""
    if not conversation:
        raise NotFoundOrInvalid("this is not the ID of a conversation")
    more: dict[str, object] = {"filter": f"conversationId eq {_quoted(conversation)}"}
    return _list_call(asked_by, more, (*_LISTED_FIELDS, "sentDateTime"))


def conversation_in(answer: str) -> tuple[ListedMessage, ...]:
    """Raises `ProgramFailed` where the answer is no list, or not the whole of one."""
    messages = folder_messages_in(answer)
    try:
        sent = {
            # A draft may give no time sent, and then stands at the time it was received.
            message["id"]: datetime.fromisoformat(
                message.get("sentDateTime") or message["receivedDateTime"]
            )
            for message in json.loads(answer)["value"]
        }
        return tuple(sorted(messages, key=lambda message: sent[message.item.item]))
    except (ValueError, TypeError) as error:
        raise ProgramFailed("softeria's answer gives a time that cannot be read") from error


def _list_call(
    asked_by: Asker, more: dict[str, object], fields: tuple[str, ...] = _LISTED_FIELDS
) -> Call:
    """softeria's list of `/me/messages`, which covers every folder, with every page fetched."""
    inputs = {"fetchAllPages": True, "top": _PAGE_SIZE, "select": ",".join(fields), **more}
    return Call(Command.of_inputs(Route.SOFTERIA, "list-mail-messages", inputs), asked_by)


def _read(submit: Submit, call: Call) -> str:
    """The answer to a read, which `submit` always makes at once."""
    result = submit(call)
    if not isinstance(result, Done):
        raise TypeError(f"a read was answered with {type(result).__name__}")
    return result.answer
