"""`python -m stevens_assistant.core <folder>`: what the Task Scheduler task runs at his logon
(Stevens project, `docs/design/core.md`). It runs until it is stopped, and exits with 1 where the start
fails, so that the task starts it again."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import sys
import threading
import unicodedata
from logging.handlers import RotatingFileHandler
from pathlib import Path

from stevens_assistant.calls import Call, Effect
from stevens_assistant.core import Config, Core, CutOffDraft, StoresRefused, Telling
from stevens_assistant.gate import UnknownOutcome
from stevens_assistant.m365.broker import Broker
from stevens_assistant.m365.config import layer0_config
from stevens_assistant.m365.routes import broker_account_file, make_routes
from stevens_assistant.notify import NotificationRefused, notify
from stevens_assistant.requests import (
    AlreadyDone,
    Answer,
    Done,
    MayHaveHappened,
    NotDone,
    Reason,
    Waiting,
)
from stevens_assistant.secrets import Protector
from stevens_assistant.writes.effects import effect_of

_log = logging.getLogger("stevens_assistant.core")


def main(argv: list[str]) -> int:
    folder = Path(argv[0]).resolve()
    _log_to(folder / "logs")
    try:
        core = _start(folder)
    except StoresRefused as refused:
        # His to act on (a store to delete, say): one notification naming every store refused, and
        # one log line with each store's path, and no trace.
        _log.error("the core could not start: %s", refused)
        _tell(refused.words)
        return 1
    except Exception:
        _log.exception("the core could not start")
        return 1
    _log.info("the core has started")
    try:
        signal_started(folder)
        stopped = threading.Event()
        # A wait with a limit, which Ctrl+C can end on Windows.
        while not stopped.wait(1):
            pass
    except KeyboardInterrupt:
        _log.info("the core is stopping")
    finally:
        core.stop()
    return 0


def started_event_name(folder: Path) -> str:
    """The named event setup's step 13 waits on, made from the resolved core folder as `pipe_name`
    makes the launcher's pipe, so that setup works out the same name."""
    key = hashlib.sha256(str(folder).casefold().encode()).hexdigest()[:16]
    return rf"Local\stevens-assistant-{key}-started"


def signal_started(folder: Path) -> None:
    """Sets setup's started event, after the line "the core has started": a line appended to the
    log this process holds open raises no change notice on Windows (test's T157 run, 2026-12-24),
    so the event is setup's trigger. Auto-reset, as setup makes it; where setup does not wait, the
    event ends with its last handle. A failure is logged and the core goes on."""
    if sys.platform != "win32":
        return
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateEventW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_wchar_p)
    kernel32.CreateEventW.restype = ctypes.c_void_p
    kernel32.SetEvent.argtypes = (ctypes.c_void_p,)
    kernel32.SetEvent.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    kernel32.CloseHandle.restype = ctypes.c_int
    handle = kernel32.CreateEventW(None, False, False, started_event_name(folder))
    if not handle:
        _log.warning("setup's started event could not be made (Windows error %d)", ctypes.get_last_error())
        return
    try:
        if not kernel32.SetEvent(handle):
            _log.warning("setup's started event could not be set (Windows error %d)", ctypes.get_last_error())
    finally:
        kernel32.CloseHandle(handle)


def _start(folder: Path) -> Core:
    config = Config.read(folder)
    broker = Broker(config.client_id, config.tenant, config.address, broker_account_file(folder))
    broker_account_file(folder).parent.mkdir(parents=True, exist_ok=True)
    programs = layer0_config(
        client_id=config.client_id,
        tenant=config.tenant,
        username=config.address,
        folder=folder,
        programs=config.programs,
    )
    routes = make_routes(programs, broker, _tell_him)
    return Core.start(
        folder,
        routes=routes,
        protector=_protector(),
        claude=config.claude,
        python=_python(),
        work_folder=config.work_folder,
        dashboard_port=config.dashboard_port,
        # Until the dashboard shows prompts (E3.6, Q-162), none is in front of him, so no word of his
        # approves one.
        telling=Telling(
            cut_off=_tell_cut_off,
            held_ended=_tell_held_ended,
            said=_tell_said,
        ),
        inherited=os.environ,
        own_addresses=(config.address,),
    )


def _protector() -> Protector:
    if sys.platform != "win32":
        raise OSError("the core keeps its secrets with Windows' DPAPI, and runs on Windows alone")
    from stevens_assistant.secrets.dpapi import Dpapi

    return Dpapi()


def _python() -> Path:
    """The relay needs standard input and output, which `pythonw.exe` lacks."""
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe":
        return python.with_name("python.exe")
    return python


def _tell(words: str) -> None:
    """Words for him that the log already holds, by a Windows notification; a refusal is logged."""
    try:
        notify(words)
    except NotificationRefused as error:
        _log.warning("Windows refused the notification (%s)", error)


def _tell_him(message: str) -> None:
    """The sign-in message (assistant R-245), by a Windows notification. A refusal is logged and not
    raised, so the route that found the sign-in goes on. The log holds the message, which names
    sign-ins and never a sender: `SignIns.found` has already marked it told, so the log is the only
    record of which sign-in needed him."""
    try:
        notify(message)
    except NotificationRefused as error:
        _log.warning("Windows refused the sign-in notification (%s): %s", error, message)


# A stop's cut-off call and a held call's end reach him by a Windows notification, as the sign-in
# message does (Stevens project, E9.6c, the Telling task line; core-decisions of 2026-12-21, "What he
# is told before E3.6", logged these only until Windows notifications were built). Each names the
# effect and how the call ended, and never its content, a result or an answer's text, since any of
# them may quote his mail. The one exception is a cut-off send of a draft in his prepared work, named
# by its entry number and subject (reviewer's round-4 low 3 on E4.3b): its subject is marked as the
# dashboard marks a value from his mail in its own words, quoted and isolated, and a refusal of that
# notice is logged without its text.

_CHECK_OUTLOOK = "Check Outlook before asking for it again."

# The words he reads for each effect and each reason, written to him. The enums' own values speak of
# him ("his Outlook contacts", "a sign-in needs him") and stay as they are, since other code and the
# records use them (meta's review of 22aab95b). A test holds an entry for every member.
EFFECT_WORDS: dict[Effect, str] = {
    Effect.READING: "reading",
    Effect.WRITING_A_DRAFT: "writing a draft",
    Effect.SENDING: "sending",
    Effect.CHANGING_A_MESSAGE: "changing a message that is not a draft",
    Effect.SETTING_REPLIES_OR_FORWARDING: "setting your automatic replies or forwarding",
    Effect.DELETING_FOR_GOOD: "deleting for good",
    Effect.MARKING_A_MESSAGE: "marking, flagging or categorising a message",
    Effect.CHANGING_HOW_MAIL_IS_SORTED: "changing how your mail is sorted as it arrives",
    Effect.FORWARDING_OUTSIDE_BY_A_RULE: "forwarding your mail outside your organisation by a rule",
    Effect.LETTING_A_RULE_DELETE_FOR_GOOD: (
        "letting a rule that deletes your mail for good reach more of it"
    ),
    Effect.EVENT_WITHOUT_A_MESSAGE: "creating, moving or changing an event that sends no message",
    Effect.ADDING_OR_EDITING_A_CONTACT: (
        "adding a contact to your Outlook contacts, or editing a contact's card"
    ),
    Effect.CREATING_OR_RENAMING_A_FOLDER: "creating or renaming a calendar or a contact folder",
    Effect.MEETING: "creating or changing a meeting, or forwarding an event",
    Effect.ANSWERING: "answering an invitation",
    Effect.DELETING_AN_EVENT: "deleting an event",
    Effect.SHARING_HIS_CALENDAR: "sharing your calendar or changing who has access to it",
    Effect.DELETING_A_FOLDER_OR_ITEM: (
        "deleting a folder, a category, an attachment, a calendar, a contact or a contact folder"
    ),
    Effect.MOVING_A_MESSAGE: "moving, copying or archiving a message, or making or changing a folder",
    Effect.MOVING_TO_DELETED_ITEMS_OR_JUNK: (
        "moving, copying or importing a message, draft or folder into Deleted Items or Junk Email"
    ),
    Effect.CHANGING_AN_EVENT: "changing an event",
    Effect.UNKNOWN: "",
}

REASON_WORDS: dict[Reason, str] = {
    Reason.SIGN_IN: "you need to sign in again. Open the dashboard to renew it",
    Reason.NO_PERMISSION: "your assistant does not have the permission it needs",
    Reason.NOT_FOUND_OR_INVALID: "what it acts on was not found, or the action was not valid",
    Reason.BUSY: "Microsoft was busy. You can ask for it again later",
    Reason.NOT_SHOWN: "it could not be shown to you for approval",
    Reason.NO_WORDS: "there were no words of yours to act on",
    Reason.NOT_AVAILABLE: "your assistant cannot do this yet",
    Reason.FAILED: "it failed, and nothing was changed. You can ask for it again",
}


def _tell_cut_off(call: UnknownOutcome) -> None:
    """Project R-127: a send of unknown outcome is not repeated, and he is told; where Sent Items
    holds its copy, he is told it went. A send of a draft in his prepared work names the draft by
    its entry number, and its subject last, cut short so that the whole notice fits a toast, or as
    having none where it has no visible character (reviewer's round-4 low 3, round-5 low 7, round-6
    low 3 on E4.3b). A kept send whose outcome the start could not check gets words of its own,
    since no restart cut it off (round-6 high 1), and a refusal of that notice is raised, after it
    is logged, so that its mark is kept untold (round-6 low 4)."""
    if isinstance(call, CutOffDraft) and call.unchecked:
        _tell_unchecked(call)
        return
    if isinstance(call, CutOffDraft) and call.withdrawn:
        _tell_withdrawn(call)
        return
    if isinstance(call, CutOffDraft) and call.not_withdrawn:
        _tell_not_withdrawn(call)
        return
    if call.went:
        outcome = "It was done: its copy is in Sent Items, so it was not done again."
    else:
        outcome = f"It may already have been done, so it was not done again. {_CHECK_OUTLOOK}"
    action = f"Your assistant restarted part way through an action{_effect_words(call.effect)}"
    if not isinstance(call, CutOffDraft):
        _notify_or_log(f"{action}. {outcome}")
        return
    # A draft's own words, shorter than the general notice's, so that the subject that tells the
    # draft keeps room within the toast (lane-e's follow-up on the reviewer's round-6 low 3).
    if call.went:
        sent = "It went: its copy is in Sent Items, so it was not sent again."
    else:
        sent = f"It may have gone, so it was not sent again. {_CHECK_OUTLOOK}"
    message = _with_subject(
        f"Your assistant restarted part way through sending draft {call.entry} in your prepared"
        f" work. {sent}",
        call.subject,
    )
    try:
        notify(message)
    except NotificationRefused as error:
        # Without the text, whose subject may quote his mail.
        _log.warning(
            "Windows refused the notice of a cut-off send of prepared draft %s (%s); the text is"
            " not logged",
            call.entry,
            error,
        )


def _tell_unchecked(call: CutOffDraft) -> None:
    """A kept send whose outcome could not be checked, at the start or, without "started", by a
    later retry of the start's read (reviewer's round-12 low 3 on E4.3b)."""
    words = (
        f"Your assistant could not check your Sent Items for the send of draft {call.entry} in your"
        " prepared work, which may have gone. Check Outlook before sending it again."
        if call.retried
        else f"When your assistant started, it could not check your Sent Items for the send of"
        f" draft {call.entry} in your prepared work, which may have gone. Check Outlook before"
        " sending it again."
    )
    message = _with_subject(words, call.subject)
    try:
        notify(message)
    except NotificationRefused as error:
        _log.warning(
            "Windows refused the notice of a send of prepared draft %s whose outcome the start"
            " could not check (%s); the text is not logged",
            call.entry,
            error,
        )
        raise


def _tell_withdrawn(call: CutOffDraft) -> None:
    """A send of a draft that the start found had gone, for which it withdrew the send of it held
    over the restart (reviewer's round-7 medium 1 on E4.3b). Its words do not say where the start
    found it went, which may be the gate's used approval or the records, not Sent Items (round-8
    low 2). The draft is marked whether or not this notice is given, so a refusal is logged,
    without the text, and not raised. From a later retry of the start's read, its words do not say
    "started" (reviewer's round-12 low 3 on E4.3b)."""
    words = (
        f"Your assistant found that draft {call.entry} in your prepared work had already gone, so"
        " it withdrew the send of it you had asked for."
        if call.retried
        else f"When your assistant started, it found that draft {call.entry} in your prepared work"
        " had already gone, so it withdrew the send of it you had asked for."
    )
    message = _with_subject(words, call.subject)
    try:
        notify(message)
    except NotificationRefused as error:
        _log.warning(
            "Windows refused the notice of a send of prepared draft %s withdrawn at the start"
            " (%s); the text is not logged",
            call.entry,
            error,
        )


def _tell_not_withdrawn(call: CutOffDraft) -> None:
    """A send of a draft that the start found had gone, whose send held over the restart it could
    not withdraw, so that the held send is refused if he approves it (lane-e's ruling on the
    reviewer's round-10 medium 1 on E4.3b). As `_tell_withdrawn`, its words do not say where the
    start found it went, and the subject comes last; its words are short, so that the subject has
    room (reviewer's round-11 low 5 on E4.3b). The draft is marked whether or not this notice is
    given, so a refusal is logged, without the text, and not raised. Where he had approved the
    send, it says the send was not made; and from a later retry of the start's read, its words do
    not say "started" (reviewer's round-12 lows 3 and 6 on E4.3b)."""
    started = "" if call.retried else "When your assistant started, "
    draft = f"{'D' if call.retried else 'd'}raft {call.entry}"
    if call.approved:
        words = (
            f"{started}{draft} had already gone, so your send of it, which you had approved, was"
            " not made."
        )
    else:
        words = (
            f"{started}{draft} had already gone, and your send of it could not be withdrawn, so it"
            " will be refused if you approve it."
        )
    message = _with_subject(words, call.subject)
    try:
        notify(message)
    except NotificationRefused as error:
        _log.warning(
            "Windows refused the notice of a send of prepared draft %s not withdrawn at the start"
            " (%s); the text is not logged",
            call.entry,
            error,
        )


TOAST_TEXT = 220
"""The most characters, as he sees them, a notice holds: a Windows toast's text wraps to about four
lines of 50 to 55 characters before Windows cuts it short (`tests/store/test_store_versions.py`,
`TOAST_TEXT`)."""

_ELLIPSIS = "\u2026"


def _with_subject(words: str, subject: str) -> str:
    """`words`, then the subject last, ` (subject: "…")`, `_isolated` and cut between whole
    characters as he sees them so that the whole notice holds at most `TOAST_TEXT` of them, ended
    with an ellipsis where it was cut; or ` (no subject)` where it has no visible character
    (reviewer's round-6 low 3 on E4.3b). The characters before its first visible one are left out
    (its round-7 low 4)."""
    first = next((at for at, each in enumerate(subject) if _visible(each)), None)
    if first is None:
        return f"{words} (no subject)"
    # Leading invisible characters are left out, so that they take no room (reviewer's round-7
    # low 4 on E4.3b).
    clusters = _clusters(subject[first:])
    kept = min(len(clusters), TOAST_TEXT)  # No more can fit.
    cut = kept < len(clusters)
    while True:
        shown = _isolated("".join(clusters[:kept]) + (_ELLIPSIS if cut else ""))
        message = f'{words} (subject: "{shown}")'
        if seen_length(message) <= TOAST_TEXT or kept == 0:
            return message
        kept -= 1
        cut = True


def seen_length(text: str) -> int:
    """How many characters `text` shows him: its whole characters as he sees them (`_clusters`),
    each format character, such as an isolate, counted as one too."""
    return len(_clusters(text))


_ZWJ = "\u200d"


def _extends(character: str) -> bool:
    """Whether `character` belongs to the character before it as he sees it: a mark that joins
    another (a combining accent, a variation selector, a keycap's enclosing mark), an emoji's skin
    tone, or a tag of a subdivision flag."""
    code = ord(character)
    return (
        unicodedata.category(character).startswith("M")
        or 0x1F3FB <= code <= 0x1F3FF
        or 0xE0020 <= code <= 0xE007F
    )


def _regional(character: str) -> bool:
    return 0x1F1E6 <= ord(character) <= 0x1F1FF


_SARA_AM = frozenset(("\u0e33", "\u0eb3"))
"""Thai and Lao SARA AM, each drawn with the letter before it."""
_PREPENDS = frozenset(
    (
        *(chr(code) for code in range(0x0600, 0x0606)),
        "\u06dd",
        "\u070f",
        "\u0890",
        "\u0891",
        "\u08e2",
        "\u0d4e",
        "\U000110bd",
        "\U000110cd",
        "\U000111c2",
        "\U000111c3",
        "\U0001193f",
        "\U00011941",
        "\U00011a3a",
        *(chr(code) for code in range(0x11A84, 0x11A8A)),
        "\U00011d46",
        "\U00011f02",
    )
)
"""The marks drawn with the character after them: Unicode's `Grapheme_Cluster_Break=Prepend` for
15.1, the version of this Python's `unicodedata` (reviewer's round-8 low 1 on E4.3b)."""


def _spans(*spans: tuple[int, int]) -> frozenset[str]:
    return frozenset(chr(code) for first, last in spans for code in range(first, last + 1))


_CONJUNCTS = {
    "\u094d": _spans((0x0915, 0x0939), (0x0958, 0x095F), (0x0978, 0x097F)),
    "\u09cd": _spans(
        (0x0995, 0x09A8),
        (0x09AA, 0x09B0),
        (0x09B2, 0x09B2),
        (0x09B6, 0x09B9),
        (0x09DC, 0x09DD),
        (0x09DF, 0x09DF),
        (0x09F0, 0x09F1),
    ),
    "\u0acd": _spans(
        (0x0A95, 0x0AA8),
        (0x0AAA, 0x0AB0),
        (0x0AB2, 0x0AB3),
        (0x0AB5, 0x0AB9),
        (0x0AF9, 0x0AF9),
    ),
    "\u0b4d": _spans(
        (0x0B15, 0x0B28),
        (0x0B2A, 0x0B30),
        (0x0B32, 0x0B33),
        (0x0B35, 0x0B39),
        (0x0B5C, 0x0B5D),
        (0x0B5F, 0x0B5F),
        (0x0B71, 0x0B71),
    ),
    "\u0c4d": _spans((0x0C15, 0x0C28), (0x0C2A, 0x0C39), (0x0C58, 0x0C5A)),
    "\u0d4d": _spans((0x0D15, 0x0D3A)),
}
"""Unicode's `Indic_Conjunct_Break=Linker` for 15.1, the virama of Devanagari, Bengali, Gujarati,
Oriya, Telugu and Malayalam, each with its script's `Indic_Conjunct_Break=Consonant`."""
_CONSONANTS: frozenset[str] = frozenset[str]().union(*_CONJUNCTS.values())


def _conjoined(text: str, start: int, end: int) -> bool:
    """Whether `text[end]` joins the character `text[start:end]` by UAX #29's conjunct rule
    (GB9c) with a condition of lane-e's added, so stricter than UAX #29: a consonant, then marks
    with a virama among them that is a linker, then a consonant of the virama's own script, where
    GB9c takes a consonant of any script (reviewer's round-8 low 1, round-9 low 1 on E4.3b).
    Myanmar's asat, Tamil's pulli, Thai's phinthu and a virama before a letter of another script
    do not join."""
    linked = False
    at = end - 1
    while at > start and (_extends(text[at]) or text[at] == _ZWJ):
        linked = linked or text[end] in _CONJUNCTS.get(text[at], ())
        at -= 1
    return linked and text[at] in _CONSONANTS


def _jamo(character: str) -> str | None:
    """Which part of a Hangul syllable `character` is: a leading consonant (L), a vowel (V), a
    trailing consonant (T), a whole syllable with no trailing consonant (LV) or one with it (LVT);
    None where it is not Hangul."""
    code = ord(character)
    if 0x1100 <= code <= 0x115F or 0xA960 <= code <= 0xA97C:
        return "L"
    if 0x1160 <= code <= 0x11A7 or 0xD7B0 <= code <= 0xD7C6:
        return "V"
    if 0x11A8 <= code <= 0x11FF or 0xD7CB <= code <= 0xD7FB:
        return "T"
    if 0xAC00 <= code <= 0xD7A3:
        return "LV" if (code - 0xAC00) % 28 == 0 else "LVT"
    return None


_JAMO_FOLLOWS = {
    "L": frozenset(("L", "V", "LV", "LVT")),
    "V": frozenset(("V", "T")),
    "LV": frozenset(("V", "T")),
    "T": frozenset(("T",)),
    "LVT": frozenset(("T",)),
}
"""For each part of a Hangul syllable, the parts that may follow it within the syllable."""


def _same_syllable(before: str, after: str) -> bool:
    """Whether `after` continues the Hangul syllable `before` ends."""
    part = _jamo(before)
    return part is not None and _jamo(after) in _JAMO_FOLLOWS[part]


def _clusters(text: str) -> list[str]:
    """`text` split into whole characters as he sees them, by a rule over the cases a subject cut
    must not split, since the standard library has no grapheme splitter: a letter with its
    combining marks, an emoji with its variation selector, skin tone or tags, a ZWJ sequence, and
    the two regional indicators of a flag (reviewer's round-6 low 3 on E4.3b); a conjunct of two
    consonants joined by a virama, a run of Hangul jamo, Thai and Lao SARA AM with the letter
    before, and a prepended mark with the character after (its round-7 low 3); a prepended mark as
    UAX #29 has it, and a conjunct by its GB9c with a same-script condition added (`_conjoined`,
    `_PREPENDS`; its round-8 low 1 and round-9 low 1)."""
    clusters: list[str] = []
    at = 0
    while at < len(text):
        end = at
        while end + 1 < len(text) and text[end] in _PREPENDS:
            end += 1
        end += 1
        if _regional(text[end - 1]) and end < len(text) and _regional(text[end]):
            end += 1
        while end < len(text) and _same_syllable(text[end - 1], text[end]):
            end += 1
        while end < len(text):
            if _extends(text[end]) or text[end] in _SARA_AM:
                end += 1
            elif text[end] == _ZWJ:
                end += 2 if end + 1 < len(text) else 1
            elif _conjoined(text, at, end):
                end += 1
            else:
                break
        clusters.append(text[at:end])
        at = end
    return clusters


def _visible(character: str) -> bool:
    """Whether `character` shows on its own: not a space or a separator, a control, a format
    character such as a direction mark or a zero-width space, or a mark that only joins another. An
    emoji or a punctuation mark shows, and so does a code point this Python's Unicode does not
    assign yet (`Cn`), such as a newer emoji (reviewer's round-6 low 3 on E4.3b), and a private-use
    character (`Co`), which Windows draws in the font that defines it, and a prepended mark
    (`_PREPENDS`), some of them format characters that are drawn (its round-7 lows 3 and 4, and
    its round-8 low 1)."""
    category = unicodedata.category(character)
    return category in ("Cn", "Co") or category[0] not in "ZCM" or character in _PREPENDS


_FSI = "\u2068"
_PDI = "\u2069"
_OPENS_ISOLATE = frozenset(("\u2066", "\u2067", _FSI))
_PARAGRAPH_END = re.compile("[\u2029\u0085\u001c-\u001e\n\r]")


def _isolated(value: str) -> str:
    """A value from his mail made ready to share a line with the product's words, as the dashboard
    makes one (`edge_dashboard/page/messages.ts`, `isolated`): kept to one paragraph, and set
    between FIRST STRONG ISOLATE and POP DIRECTIONAL ISOLATE, so that a bidirectional control in it
    reorders only itself. A PDI that closes no isolate of its own is dropped, and an isolate it
    leaves open is closed before its own PDI."""
    opened = 0
    kept: list[str] = []
    for character in _PARAGRAPH_END.sub(" ", value):
        if character in _OPENS_ISOLATE:
            opened += 1
        elif character == _PDI:
            if opened == 0:
                continue
            opened -= 1
        kept.append(character)
    return f"{_FSI}{''.join(kept)}{_PDI * opened}{_PDI}"


def _tell_held_ended(call: Call, answer: Answer) -> None:
    """`docs/design/requests.md`, `tell_him`: the prompt that asked him has closed, so the end of
    the call he approved reaches him here. The call carries no prompt number, so the notice cannot
    name the prompt."""
    match answer:
        case Done() | AlreadyDone():
            ended = "is done."
        case NotDone(reason=reason):
            ended = f"was not done: {REASON_WORDS[reason]}."
        case MayHaveHappened():
            ended = f"may have been done, and was not tried again. {_CHECK_OUTLOOK}"
        # R-125 and `docs/design/chains/submit-call.md` step 2b: a draft he edited after
        # approving its send is put to him again, and he is told.
        case Waiting(changed=True):
            ended = "has changed since you approved it, and waits for your approval again."
        case Waiting():
            ended = "waits for your approval again."
    _notify_or_log(f"The action you approved{_effect_words(effect_of(call.command))} {ended}")


def _effect_words(effect: Effect) -> str:
    words = EFFECT_WORDS[effect]
    return f" ({words})" if words else ""


def _notify_or_log(message: str) -> None:
    """A refusal is logged with the message, which names an effect and never his mail, and is not
    raised, so the work that told him goes on."""
    try:
        notify(message)
    except NotificationRefused as error:
        _log.warning("Windows refused a notification (%s): %s", error, message)


def _tell_said(told: str) -> None:
    """`Telling.said`: work he asked for that failed after its tool answered, such as a draft not
    made (E4.3b, w8's decision 3). A refusal is logged without the text, which may name a
    recipient of his mail, and is not raised (lane-a's review of E4.3b's core part)."""
    try:
        notify(told)
    except NotificationRefused as error:
        _log.warning(
            "Windows refused a notification of failed work (%s); the text is not logged", error
        )


def _log_to(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        folder / "core.log", maxBytes=1_000_000, backupCount=5, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.INFO)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
