// The view "Settings" as a plain structure the page maps to elements (Stevens project,
// docs/areas/dashboard/design/dashboard-settings.md, "Order on the page", "Data" and "Order of
// steps" 1, 2 and 5; dashboard R-104, R-225, R-228 to R-230 and R-233). Apart from page.ts, so that
// Node can test it. Every text is one the page sets as text, never as markup (R-223, R-224).
export const APPROVES_AHEAD_HEADING = "Approved ahead of time";
export const OTHER_HEADING = "Other settings";
export const NAMED_HEADING = "Your words, times, limits and alerts";
export const PREFERENCES_HEADING = "Your stated preferences";
export const PREFERENCE_MARK = "A preference you stated";
export const ASK_CLAUDE = "To change any of these, ask Claude.";
/** Each mark the edge gives (`settings.sentences.Mark`), in the words he reads beside its sentence:
 * a default says what it is, set by the assistant and not by him (R-226, R-227, R-231; run 3). The
 * chat keeps the marks' own words. A mark not listed shows as given. */
export const MARK_WORDS = {
    default: "Set by assistant",
    "held stricter": "Stricter for some actions",
    "waiting for his confirmation": "Waits for you to confirm it",
};
const marksShown = (marks) => marks.map((mark) => (Object.hasOwn(MARK_WORDS, mark) ? (MARK_WORDS[mark] ?? mark) : mark));
/** The line where the edge serves no changes: the values he can tap here by name, and Claude for the
 * rest. */
function hintOf(tappable) {
    if (tappable.length === 0) {
        return ASK_CLAUDE;
    }
    const names = tappable.map((name) => name.charAt(0).toLowerCase() + name.slice(1)).join(" and ");
    const them = tappable.length === 1 ? "it" : "them";
    return `To change ${names}, tap ${them} below. To change anything else here, ask Claude.`;
}
/** The setting with no control at all, for an edge that serves no changes: a control that always fails
 * would mislead him. */
function withoutControls(view) {
    return { ...view, lines: view.lines.map((line) => ({ ...line, control: null, removePart: null })) };
}
function settingViewOf(setting) {
    const control = (part, field) => ({
        setting: setting.id,
        version: setting.version,
        part,
        field,
    });
    return {
        lines: setting.lines.map((line, place) => ({
            text: line.text,
            marks: marksShown(line.marks),
            control: line.field === null ? null : control(line.part, line.field),
            removePart: line.part !== null && setting.lines.findIndex((other) => other.part === line.part) === place
                ? control(line.part, "remove_part")
                : null,
        })),
        addPart: control(null, "add_part"),
    };
}
/** A named value's value in words (dashboard R-228). */
function valueShown(value) {
    if (value === null) {
        return "Not set";
    }
    if (typeof value === "boolean") {
        return value ? "On" : "Off";
    }
    return typeof value === "object" ? value.join(", ") : String(value);
}
function namedViewOf({ id, version, value, name, shown, marks, changeable }) {
    const words = id.replaceAll("-", " ");
    return {
        name: name ?? words.charAt(0).toUpperCase() + words.slice(1),
        value: shown ?? valueShown(value),
        marks: marksShown(marks),
        control: changeable === false ? null : { id, version },
    };
}
/** The answer as the view shows it, in the order the edge gave it. */
export function settingsViewOf(answer) {
    const served = answer.changes === true;
    const namedServed = new Set(answer.named_changes ?? []);
    const group = (heading, ahead) => ({
        heading,
        settings: answer.settings
            .filter((setting) => setting.approves_ahead === ahead)
            .map(settingViewOf)
            .map((view) => (served ? view : withoutControls(view))),
    });
    const groups = [group(APPROVES_AHEAD_HEADING, true), group(OTHER_HEADING, false)];
    const named = answer.named
        .map(namedViewOf)
        .map((view) => (served || namedServed.has(view.control?.id ?? "") ? view : { ...view, control: null }));
    return {
        groups: groups.filter((each) => each.settings.length > 0),
        named,
        preferences: answer.preferences.map(({ text }) => ({ text, mark: PREFERENCE_MARK })),
        hint: served ? null : hintOf(named.filter((each) => each.control !== null).map((each) => each.name)),
    };
}
