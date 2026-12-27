// The prompts view's logic (Stevens project, docs/areas/dashboard/design/dashboard-screen.md, "Order of
// steps" 3 and 4; docs/areas/dashboard/design/dashboard-prompts.md, "Order of steps" 1 and "When a step
// fails"): the edge's numbered list on /prompts as edge_dashboard/prompts.py sends it, each prompt's line
// in the list, and which prompt is shown in full. A prompt that fails a check is kept in the list as
// unshowable, by its number alone, so that he can refuse it; a list not in the edge's form is no list.
// Each value from the edge in a line is isolated, so that a bidirectional control in it reorders only
// itself. Apart from page.ts, so that Node can test it.
import { hasText, isolated, showsSomething } from "./messages.js";
import { UNSHOWABLE } from "./promptview.js";
import { isTime } from "./times.js";
export function isUnshowable(open) {
    return "unshowable" in open;
}
function isObject(given) {
    return typeof given === "object" && given !== null && !Array.isArray(given);
}
function isStrings(given) {
    return Array.isArray(given) && given.every((each) => typeof each === "string");
}
function isValue(given) {
    if (!isObject(given)) {
        return false;
    }
    const keys = Object.keys(given).sort().join(",");
    return (
    // A value he is approving, such as a subject of "?", need only show; a name or line from the gate
    // must name something (`hasText`).
    (keys === "plain" && typeof given.plain === "string" && showsSomething(given.plain)) ||
        (keys === "text" && typeof given.text === "string") ||
        (keys === "attachment,bytes" &&
            typeof given.attachment === "string" &&
            showsSomething(given.attachment) &&
            Number.isInteger(given.bytes)));
}
function isField(given) {
    return (isObject(given) &&
        typeof given.name === "string" &&
        hasText(given.name) &&
        Array.isArray(given.values) &&
        given.values.every(isValue));
}
function isPrompt(given) {
    return (isObject(given) &&
        Number.isInteger(given.number) &&
        typeof given.kind === "string" &&
        typeof given.changed === "boolean" &&
        isTime(given.changed_at) &&
        Array.isArray(given.fields) &&
        given.fields.every(isField) &&
        isStrings(given.heads_up) &&
        given.heads_up.every(hasText) &&
        (given.description === null || typeof given.description === "string") &&
        isStrings(given.choices) &&
        given.choices.every(hasText) &&
        (given.heading === undefined || given.heading === null || (typeof given.heading === "string" && hasText(given.heading))) &&
        (given.can_put_off === undefined || typeof given.can_put_off === "boolean") &&
        (given.changed_note === undefined ||
            given.changed_note === null ||
            (typeof given.changed_note === "string" && hasText(given.changed_note))) &&
        // An entry that says it is unshowable is read as one, whatever else it holds.
        !("unshowable" in given));
}
/** An entry of the edge's list: the prompt as sent where it passes every check, unshowable by its
 * number where it has an integer one but fails another check, and null where it has none. */
function openOf(given) {
    if (!isObject(given) || typeof given.number !== "number" || !Number.isInteger(given.number)) {
        return null;
    }
    return isPrompt(given) ? given : { number: given.number, unshowable: true };
}
/** The list in a message from /prompts, or null where it is not in that form. */
export function listOf(message) {
    let given;
    try {
        given = JSON.parse(message);
    }
    catch {
        return null;
    }
    if (!isObject(given) ||
        typeof given.list !== "number" ||
        !Number.isInteger(given.list) ||
        typeof given.requests !== "number" ||
        !Number.isInteger(given.requests) ||
        !Array.isArray(given.prompts)) {
        return null;
    }
    const prompts = [];
    for (const entry of given.prompts) {
        const open = openOf(entry);
        if (open === null) {
            return null;
        }
        prompts.push(open);
    }
    return { list: given.list, requests: given.requests, prompts };
}
function plainOf(prompt, name) {
    const field = prompt.fields.find((each) => each.name === name);
    return (field?.values ?? []).flatMap((value) => ("plain" in value ? [value.plain] : []));
}
/** What the prompt would do, in a few words, from its fields, each value from the edge isolated. */
export function actionOf(prompt) {
    if (prompt.kind === "message") {
        const [first, ...rest] = [...plainOf(prompt, "To"), ...plainOf(prompt, "Cc"), ...plainOf(prompt, "Bcc")];
        const [subject] = plainOf(prompt, "Subject");
        const others = rest.length === 0 ? "" : ` and ${rest.length} other${rest.length === 1 ? "" : "s"}`;
        return `Send "${subject === undefined ? "" : isolated(subject)}" to ${first === undefined ? "no one" : isolated(first)}${others}`;
    }
    // A group's "Approving" is its approving control's label (gate/prompts.py, group_fields); "Instead"
    // says what is done in place of what he asked, so he must see it in the list.
    const [action] = [
        ...(prompt.kind === "group" ? plainOf(prompt, "Approving") : []),
        ...plainOf(prompt, "Instead"),
        ...plainOf(prompt, "Action"),
    ];
    return action === undefined ? "An action" : isolated(action);
}
/** The prompt's line in the list: its action, whether it changed, and when it was made or changed; for
 * one the page cannot show, what its place in full says, since nothing else in it is known. */
export function label(prompt, time) {
    if (isUnshowable(prompt)) {
        return UNSHOWABLE;
    }
    const changed = prompt.changed ? " (changed)" : "";
    return `${actionOf(prompt)}${changed} · ${time(new Date(prompt.changed_at))}`;
}
/** The number of the prompt shown in full: the one he tapped in the list while it is open, else the
 * newest of those he has not moved away from (`left`); none while a tap's outcome is shown in its
 * place. */
export function inFull(prompts, tapped, outcomeShown, left) {
    if (outcomeShown) {
        return null;
    }
    if (tapped !== null && prompts.some((each) => each.number === tapped)) {
        return tapped;
    }
    return prompts.filter((each) => !left.has(each.number)).at(-1)?.number ?? null;
}
/** Whether two lists hold the same prompts, each as it was last changed. An unshowable prompt has no
 * change time the page can trust, so it is the same while it keeps its number and stays unshowable. */
export function same(first, second) {
    return (first.length === second.length &&
        first.every((each, at) => {
            const other = second[at];
            if (other === undefined || each.number !== other.number) {
                return false;
            }
            if (isUnshowable(each) || isUnshowable(other)) {
                return isUnshowable(each) && isUnshowable(other);
            }
            return each.changed_at === other.changed_at;
        }));
}
