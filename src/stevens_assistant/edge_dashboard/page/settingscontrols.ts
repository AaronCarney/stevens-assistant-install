// Each field's control, each request's body and each answer of the view "Settings", as plain
// values the page's DOM code uses (Stevens project, docs/areas/dashboard/design/dashboard-settings.md,
// "Data", "Order of steps" 2 to 5 and 8 and "When a step fails"; dashboard R-225, R-228, R-232;
// FR-46, FR-47). Apart from page.ts, so that Node can test it. Every text is one the page sets as
// text, never as markup (R-223, R-224).

import type { Control } from "./settingsview.js";

/** One choice of a closed set: the words shown and the value the edge takes. */
export interface Choice {
  readonly label: string;
  readonly value: string | boolean;
}

/** The control a tap on a value opens, or null where the page shows none. */
export type FieldControl =
  /** A choice among a closed set: a level, a reach, whether it alerts him. */
  | { readonly kind: "choice"; readonly choices: readonly Choice[] }
  /** A box he types in, and a control of its own that clears it: a destination. */
  | { readonly kind: "box"; readonly clear: true }
  /** A choice of how the work starts, with a box for the happening or the times where the kind
   * has one. */
  | {
      readonly kind: "start";
      readonly choices: readonly Choice[];
      readonly box: Readonly<Record<string, "happening" | "times">>;
    }
  | null;

/** The words a line shows where the setting changed since the page read it. */
export const CHANGED_MEANWHILE =
  "This setting changed meanwhile. What now stands is shown; change it again from there.";

const same = (value: string): Choice => ({ label: value, value });

/** The levels by the names settings R-99 gives them (dashboard R-232), with `Level`'s values. */
const LEVELS: readonly Choice[] = [
  { label: "automatic", value: "done" },
  { label: "ask first", value: "asks" },
  { label: "not done", value: "not done" },
];

const ON_OFF: readonly Choice[] = [
  { label: "On", value: true },
  { label: "Off", value: false },
];

const CONTROLS: Readonly<Record<string, Exclude<FieldControl, null>>> = {
  level: { kind: "choice", choices: LEVELS },
  reach: { kind: "choice", choices: ["new only", "existing too"].map(same) },
  alert: { kind: "choice", choices: ON_OFF },
  destination: { kind: "box", clear: true },
  start: {
    kind: "start",
    choices: ["unasked", "schedule", "request"].map(same),
    box: { unasked: "happening", schedule: "times" },
  },
};

/** The control a tap on the field's value opens (step 2), or null where the page shows none. */
export function controlOf(field: string): FieldControl {
  return Object.hasOwn(CONTROLS, field) ? (CONTROLS[field] ?? null) : null;
}

/** The body of `POST /settings/change` for a control and its new value. */
export function changeBody(control: Control, value: unknown): object {
  const { setting, version, part, field } = control;
  if (field === "remove_part") {
    return { setting, version, remove_part: part };
  }
  if (field === "add_part") {
    return { setting, version, add_part: value };
  }
  return { setting, version, part, field, value };
}

/** The lines of a box, each trimmed, blank ones left out: a list's words, a schedule's times. */
function linesOf(box: string): string[] {
  return box
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line !== "");
}

/** A start's value as the edge takes it, `{"kind", "happening", "times"}` (`settings.records.Start`),
 * from the kind chosen and its box: the happening for "unasked", one time to a line for "schedule",
 * no box for "request". An empty happening goes as null, for the edge or settings to judge. */
export function startValue(
  kind: string,
  box: string,
): { kind: string; happening: string | null; times: string[] } {
  const words = box.trim();
  if (kind === "unasked") {
    return { kind, happening: words === "" ? null : words, times: [] };
  }
  if (kind === "schedule") {
    return { kind, happening: null, times: linesOf(box) };
  }
  return { kind, happening: null, times: [] };
}

/** Whether a start's box holds what its kind needs: words for "unasked", at least one time for
 * "schedule"; "request" has no box. Save sends nothing until it does, since an empty happening or no
 * times would send nothing new (meta's review of c8b9222, low 2). */
export function startReady(kind: string, box: string): boolean {
  if (kind === "unasked") {
    return box.trim() !== "";
  }
  if (kind === "schedule") {
    return linesOf(box).length > 0;
  }
  return true;
}

/** A destination box's value: its words, or null where he emptied it, so that a part falls back to
 * the setting's own destination and no empty place is stored. */
export function destinationValue(box: string): string | null {
  const words = box.trim();
  return words === "" ? null : words;
}

/** The control a named value opens, by the JSON type of the value `GET /settings` gave: a choice for
 * true or false, a box for a whole number or for words, a box of one word to a line for a list;
 * light or dark, by its ID, a choice of its two looks, saved as soon as he picks one (`atOnce`), with
 * no Save (run 3). */
export type NamedControl =
  | { readonly kind: "choice"; readonly choices: readonly Choice[]; readonly atOnce?: true }
  | { readonly kind: "number" }
  | { readonly kind: "box" }
  | { readonly kind: "lines" }
  | null;

/** Light or dark's two looks, with the values the edge takes (dashboard CH-12, R-228). */
const LOOKS: readonly Choice[] = [
  { label: "Dark", value: "dark" },
  { label: "Light", value: "light" },
];

/** The ID of the named value that holds the dashboard's look. */
export const LOOK_ID = "light-or-dark";

export function namedControlOf(current: unknown, id?: string): NamedControl {
  if (id === LOOK_ID) {
    return { kind: "choice", choices: LOOKS, atOnce: true };
  }
  if (typeof current === "boolean") {
    return { kind: "choice", choices: ON_OFF };
  }
  if (typeof current === "number") {
    return { kind: "number" };
  }
  if (typeof current === "string") {
    return { kind: "box" };
  }
  if (Array.isArray(current)) {
    return { kind: "lines" };
  }
  return null;
}

/** The new named value of the kind `current` holds, from what its control gives: a choice's true or
 * false; a whole number from the number box; the box's words; a list of the box's lines. What does
 * not read as the kind goes as given, for the edge to refuse ("not a value of its kind"). */
export function namedValueOf(current: unknown, entered: unknown): unknown {
  if (typeof current === "number" && typeof entered === "string" && /^\s*-?\d+\s*$/.test(entered)) {
    return Number.parseInt(entered, 10);
  }
  if (Array.isArray(current) && typeof entered === "string") {
    return linesOf(entered);
  }
  return entered;
}

/** Whether what a named value's control gives is the value it opened with, once read as its kind, so
 * that Save on a control he left as it opened sends nothing (meta's review of 1149f5f, fault 1). */
export function namedUnchanged(current: unknown, entered: unknown): boolean {
  return JSON.stringify(namedValueOf(current, entered)) === JSON.stringify(current);
}

/** The body of `POST /settings/named` for a named value's control and its new value (R-228). */
export function namedBody(
  control: { readonly id: string; readonly version: number },
  value: unknown,
): { id: string; version: number; value: unknown } {
  return { id: control.id, version: control.version, value };
}

const STORE_KEY = "store-key";
const LONGEST_NAME = 64;
const NAME = /^[A-Za-z0-9_-]+$/;
/** The names Windows keeps for devices, with or without an extension (the edge's `_DEVICE`). */
const DEVICE = /^(?:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\..*)?$/i;

/** The body of `POST /secrets`, or the reason the edge would refuse it (step 8), in the edge's
 * order and words (`edge_dashboard/secrets.py`): a name longer than 64 characters, counted by
 * character as the edge counts them, with a reason that does not repeat it; a name not of letters,
 * digits, hyphens and underscores; an empty value; the stores' key in any case; a name Windows keeps
 * for a device, in any case. No reason holds the value (FR-47). */
export function secretBody(
  name: string,
  value: string,
): { readonly name: string; readonly value: string } | { readonly refused: string } {
  if ([...name].length > LONGEST_NAME) {
    return { refused: `A secret's name is at most ${LONGEST_NAME} characters.` };
  }
  if (!NAME.test(name)) {
    return { refused: "A secret's name is one or more letters, digits, hyphens and underscores." };
  }
  if (value === "") {
    return { refused: "The secret's value is empty or is not text." };
  }
  // Windows' disk does not tell case apart: any case of a name is the same file.
  if (name.toLowerCase() === STORE_KEY) {
    return {
      refused: "The stores' key cannot be replaced here: replacing it leaves the four stores unreadable.",
    };
  }
  if (DEVICE.test(name)) {
    return { refused: "Windows keeps that name for a device, so it cannot name a secret." };
  }
  return { name, value };
}

/** An answer of the edge, and whether the page reads the list again: after `waiting` too, so that
 * the change's sentences show marked as waiting (step 4; R-231). */
export type Answer =
  | { readonly kind: "stored"; readonly readAgain: true }
  | { readonly kind: "waiting"; readonly readAgain: true }
  | { readonly kind: "changed"; readonly readAgain: true; readonly words: string }
  | { readonly kind: "refused"; readonly reason: string; readonly readAgain: false }
  | { readonly kind: "failed"; readonly reason: string; readonly readAgain: false }
  | { readonly kind: "done"; readonly readAgain: false }
  | { readonly kind: "error"; readonly reason: string | null; readonly readAgain: false };

function given(body: unknown, key: string): unknown {
  return typeof body === "object" && body !== null && Object.hasOwn(body, key)
    ? (body as Record<string, unknown>)[key]
    : undefined;
}

/** What an answer of `/settings/change`, `/settings/named`, `/secrets` or `/signins/renew` is. */
export function answerOf(status: number, body: unknown): Answer {
  const text = (key: string): string | null => {
    const value = given(body, key);
    return typeof value === "string" ? value : null;
  };
  if (status !== 200) {
    return { kind: "error", reason: text("error"), readAgain: false };
  }
  const refused = text("refused");
  const failed = text("failed");
  if (given(body, "stored") === true) {
    return { kind: "stored", readAgain: true };
  }
  if (given(body, "waiting") === true) {
    return { kind: "waiting", readAgain: true };
  }
  if (given(body, "changed") === true) {
    return { kind: "changed", readAgain: true, words: CHANGED_MEANWHILE };
  }
  if (refused !== null) {
    return { kind: "refused", reason: refused, readAgain: false };
  }
  if (failed !== null) {
    return { kind: "failed", reason: failed, readAgain: false };
  }
  if (given(body, "done") === true) {
    return { kind: "done", readAgain: false };
  }
  return { kind: "error", reason: null, readAgain: false };
}
