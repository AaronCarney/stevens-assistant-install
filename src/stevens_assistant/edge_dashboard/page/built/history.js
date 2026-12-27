// The history view's logic (Stevens project, docs/areas/dashboard/design/dashboard-screen.md, "The
// history view", "Data" and "When a step fails"): reading the edge's answers, the line and controls of
// each entry, the older pages, and what a reverse or an open shows. Apart from page.ts, so that Node
// can test it.
import { framedOf, hasText } from "./frame.js";
import { edgeReason, ITEM_AFTER_MALFORMED, notShowable, requestUnread, said, TRY_AGAIN } from "./messages.js";
import { isTime } from "./times.js";
/** The kind's name as shown, made from its row name, so that a new kind needs no change here. */
export function kindName(row) {
    const spaced = row.replaceAll("-", " ");
    return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}
export function refusedBySecret(answer) {
    return answer?.status === 401 || answer?.status === 403;
}
export function isObject(given) {
    return typeof given === "object" && given !== null && !Array.isArray(given);
}
/** A failure's message, by messages.ts's one writer: a status 400 as the page's own request the edge
 * could not read, any other with the edge's reason where it gave one and `action`, what he can do. */
export function failure(what, answer, action) {
    return requestUnread(answer) ?? said(what, edgeReason(answer), action);
}
/** A value that names something in an entry's line: text with a letter or digit that shows (`hasText`),
 * by the rule a place's label meets, so that a part of the line never shows as nothing. */
function isName(given) {
    return typeof given === "string" && hasText(given);
}
/** An entry in the design's form. Its kind, level and outcome (where it has one) each name something
 * in its line, so one that names nothing makes the answer malformed. Its subject is "" where the entry
 * names neither an item nor a person (the records' work lookup), so a subject that names nothing is
 * none, and `partsOf` leaves it out. */
function isEntry(given) {
    return (isObject(given) &&
        Number.isInteger(given.number) &&
        isTime(given.time) &&
        isName(given.kind) &&
        typeof given.action === "string" &&
        isName(given.level) &&
        typeof given.subject === "string" &&
        (given.outcome === null || isName(given.outcome)) &&
        (given.reversed_by === null || Number.isInteger(given.reversed_by)) &&
        typeof given.reversible === "boolean" &&
        typeof given.openable === "boolean" &&
        (given.unverified === undefined || typeof given.unverified === "boolean"));
}
/** A /history answer read, or the line that says it could not be. */
export function historyOf(answer) {
    if (refusedBySecret(answer)) {
        return { restarted: true };
    }
    const body = answer?.status === 200 ? answer.body : null;
    if (isObject(body) &&
        Array.isArray(body.entries) &&
        body.entries.every(isEntry) &&
        typeof body.more === "boolean") {
        return { history: { entries: body.entries, more: body.more } };
    }
    // A 200 answer out of form would come back the same on a retry, so it names a reload, not a tap.
    if (answer?.status === 200) {
        return { failed: notShowable("the history", "Reload the page to ask for it once more.") };
    }
    return { failed: failure("The history could not be read", answer, `Tap "${TRY_AGAIN}" to ask for it once more.`) };
}
/** What marks an item from an unverified sender, as text (arrivals R-120). */
const UNVERIFIED = "unverified sender";
/** An entry's line as its parts, each a value to be set as text in its own element, so that a
 * bidirectional control in one reorders no other. */
export function partsOf(entry, time) {
    const parts = [
        time(new Date(entry.time)),
        kindName(entry.kind),
        hasText(entry.subject) ? entry.subject : "",
        entry.unverified === true ? UNVERIFIED : "",
        entry.level,
        entry.outcome ?? "",
        entry.reversed_by === null ? "" : "reversed",
    ];
    return parts.filter((part) => part !== "");
}
export function controlsOf(entry) {
    const controls = [];
    if (entry.reversible) {
        controls.push("Reverse");
    }
    if (entry.openable) {
        controls.push("Open");
    }
    return controls;
}
/** The number "Older" asks before, or null where the control is not shown. */
export function olderBefore(shown) {
    return shown.more ? (shown.entries.at(-1)?.number ?? null) : null;
}
/** The entries shown once an older page is added below them. */
export function added(shown, older) {
    return { entries: [...shown.entries, ...older.entries], more: older.more };
}
/** The start of the day `later` days after a date input's `YYYY-MM-DD`, in the laptop's time zone. */
function dayStart(date, later) {
    const [year, month, day] = date.split("-").map(Number);
    const start = new Date();
    // Not the Date constructor, which reads a year below 100 as one of the 1900s.
    start.setFullYear(year, month - 1, day + later);
    start.setHours(0, 0, 0, 0);
    return start;
}
/** A time as ISO 8601 with the offset the laptop's time zone had then. */
function withOffset(when) {
    const two = (value) => String(value).padStart(2, "0");
    const ahead = -when.getTimezoneOffset();
    const offset = `${ahead < 0 ? "-" : "+"}${two(Math.trunc(Math.abs(ahead) / 60))}:${two(Math.abs(ahead) % 60)}`;
    const date = `${String(when.getFullYear()).padStart(4, "0")}-${two(when.getMonth() + 1)}-${two(when.getDate())}`;
    return `${date}T${two(when.getHours())}:${two(when.getMinutes())}:${two(when.getSeconds())}${offset}`;
}
/** The range the From and To date inputs give, either of them empty, or why the page refuses it. */
export function rangeOf(from, to) {
    // Compared as days, not as text: a date input can give a year of more than four digits.
    if (from !== "" && to !== "" && dayStart(to, 0) < dayStart(from, 0)) {
        return { refused: "The To date is before the From date." };
    }
    return {
        range: {
            ...(from === "" ? {} : { since: withOffset(dayStart(from, 0)) }),
            ...(to === "" ? {} : { until: withOffset(dayStart(to, 1)) }),
        },
    };
}
/** The path one reading asks: the entries before the number `before`, within the range. */
export function historyPath(range, before) {
    const query = new URLSearchParams();
    if (before !== undefined) {
        query.set("before", String(before));
    }
    for (const [name, value] of Object.entries(range)) {
        query.set(name, value);
    }
    return query.size === 0 ? "/history" : `/history?${query}`;
}
/** What an empty list says, so that a range with nothing in it does not read as no history at all. */
export function noneLine(range) {
    return Object.keys(range).length === 0 ? "No past work yet." : "No past work in these dates.";
}
/** What the reversed entry's line says after a tap on "Reverse". */
export function reversedBy(answer) {
    if (refusedBySecret(answer)) {
        return { restarted: true };
    }
    const body = answer?.status === 200 && isObject(answer.body) ? answer.body : {};
    if (Number.isInteger(body.done)) {
        return { line: "The tag was taken off." };
    }
    if (typeof body.refused === "string") {
        return { line: said("Not reversed", body.refused, "Nothing on this page can reverse it.") };
    }
    // The page reads the history again after every tap, so the entry's line then shows where it stands.
    return {
        line: failure("Whether the tag was taken off is not known", answer, "Look at the entry's line, read again below, before you tap again."),
    };
}
/** What a tap on "Open" shows: the item's open answer, as framedOf reads it ("Showing a body"), or the
 * reason it is not shown. */
export function openedBy(answer) {
    if (refusedBySecret(answer)) {
        return { restarted: true };
    }
    const body = answer?.status === 200 && isObject(answer.body) ? answer.body : {};
    const framed = framedOf(body);
    // The edge always sends `unverified` with a history open (the screen design, "Interface"), so an
    // answer without a boolean one falls to the malformed case below and is never shown as though its
    // sender were verified. The mark goes in the title, which the pane sets as text (arrivals R-120).
    if (framed !== null && typeof body.unverified === "boolean") {
        return body.unverified ? { ...framed, title: `${framed.title} \u00b7 ${UNVERIFIED}` } : framed;
    }
    if (typeof body.refused === "string") {
        return { reason: said("The item was refused", body.refused, "Nothing on this page can open it.") };
    }
    // A 200 answer out of form would come back the same on a retry, so it names a reload and Outlook,
    // where the item can still be read, and not "Open" again.
    if (answer?.status === 200) {
        return { reason: notShowable("this item", ITEM_AFTER_MALFORMED) };
    }
    return { reason: failure("The item could not be opened", answer, 'Tap "Open" to try again.') };
}
