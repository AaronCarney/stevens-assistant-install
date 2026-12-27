// A prompt shown in full, as plain blocks the page maps to elements (Stevens project,
// docs/areas/dashboard/design/dashboard-prompts.md, "Order of steps" 3 and "When a step fails").
// Apart from page.ts, so that Node can test it. Every block holds text the page sets as text, never
// as markup; nothing here is a link, so nothing is fetched (dashboard R-223, R-224).

import type { Prompt } from "./prompts.js";

/** How many values of a field show before the control that shows the whole list (approvals R-157's
 * first default, until the warning's named value reaches the page with E4.4). A setting's prompt
 * shows every value. */
export const SHOWN_AT_FIRST = 5;

/** One value of a field. */
export type Line =
  /** A plain value, such as an address, a subject or a link, with each hidden character (one that
   * breaks a line, changes its direction or shows as nothing) shown by its code, as [U+202E]. The
   * page sets it isolated, so that its direction cannot reorder the line around it. */
  | { readonly kind: "plain"; readonly text: string }
  /** A Text of the action's content, as submitted, split at its line breaks; the page marks each
   * line as part of it. */
  | { readonly kind: "text"; readonly lines: readonly string[] }
  /** An attachment by its name, shown as a plain value is, and its size in words. */
  | { readonly kind: "attachment"; readonly name: string; readonly size: string };

export type Block =
  /** The prompt's own heading, such as FR-72's or the warning's. */
  | { readonly kind: "heading"; readonly text: string }
  /** A field, its name shown as a plain value is; `more` is how many of its values are not shown
   * until he asks for the whole list (0 where all are). */
  | { readonly kind: "field"; readonly name: string; readonly lines: readonly Line[]; readonly more: number }
  /** In the place of a group's lines past the number shown, the control that shows the whole list
   * in place (many-items R-208). */
  | { readonly kind: "list" }
  /** A heads-up line (project R-248). */
  | { readonly kind: "heads_up"; readonly text: string }
  /** The session's description, in its own box headed as the assistant's words (project R-87). */
  | { readonly kind: "description"; readonly heading: string; readonly lines: readonly string[] }
  /** What the page says in the place of a prompt it cannot show. */
  | { readonly kind: "unshowable"; readonly text: string };

/** A control on the prompt: a tap sends `approved` and, where not null, `choice` to /answer. */
export interface Control {
  readonly label: string;
  readonly approved: boolean;
  readonly choice: number | null;
}

export interface View {
  readonly blocks: readonly Block[];
  readonly controls: readonly Control[];
}

/** The heading of the description's box. */
export const DESCRIPTION_HEADING = "The assistant's description (its own words, not checked)";

/** What the page says in the place of a prompt it cannot show, and the line it has in the list. */
export const UNSHOWABLE =
  "The assistant sent a prompt this page cannot show. Nothing in it can be approved here; you can refuse it.";

const APPROVE: Control = { label: "Approve", approved: true, choice: null };
const REFUSE: Control = { label: "Refuse", approved: false, choice: null };

/** The characters that break a line, change its direction or show as nothing: the Unicode categories
 * Cc, Cf, Zl and Zp, every space but the plain one, and the fillers and selectors that draw nothing. */
const HIDDEN =
  /[\p{Cc}\p{Cf}\p{Zl}\p{Zp}\u034F\u115F\u1160\u17B4\u17B5\u180B-\u180F\u3164\uFE00-\uFE0F\uFFA0]|(?! )\p{Zs}/gu;

/** A Text or a description split at its line breaks, every other character kept. */
function linesOf(text: string): string[] {
  return text.split(/\r\n|\n|\r/);
}

function lineOf(value: Prompt["fields"][number]["values"][number]): Line {
  if ("plain" in value) {
    return { kind: "plain", text: plainShown(value.plain) };
  }
  if ("text" in value) {
    return { kind: "text", lines: linesOf(value.text) };
  }
  return { kind: "attachment", name: plainShown(value.attachment), size: sizeOf(value.bytes) };
}

/** What edge_dashboard/prompts.py's `_value` sends beside what prompts.ts reads: a group's approving
 * control's name, and whether a field is one of a group's lines past the number shown. */
type Sent = Prompt & { readonly approve_label?: unknown };

const inList = (field: Prompt["fields"][number]): boolean =>
  (field as { readonly in_list?: unknown }).in_list === true;

/** A prompt shown in full: the edge's note that it changed, its heading, fields, heads-up lines,
 * description and controls, in that order. `whole` names the fields he asked to see whole, and
 * `wholeList` is whether he asked for a group's whole list. */
export function viewOf(prompt: Prompt, whole: ReadonlySet<string>, wholeList = false): View {
  const sent: Sent = prompt;
  const group = prompt.kind === "group";
  // Many-items R-209: a group's approving control is named by its actions and counts. A group that
  // comes without that name is one the page cannot show.
  if (group && (typeof sent.approve_label !== "string" || sent.approve_label === "")) {
    return unshowableView();
  }
  const blocks: Block[] = [];
  // A setting's sentences are its terms, every one shown (dashboard R-233); the cut is for lists.
  const cuts = prompt.kind !== "setting";
  // He can reach the full view without passing the list line that says "(changed)".
  if (typeof prompt.changed_note === "string") {
    blocks.push({ kind: "heads_up", text: plainShown(prompt.changed_note) });
  }
  if (typeof prompt.heading === "string") {
    blocks.push({ kind: "heading", text: plainShown(prompt.heading) });
  }
  let listed = false;
  for (const field of prompt.fields) {
    // A group's head fields and its lines up to the number shown are on the prompt itself and show
    // whole; its lines past that number fold into the whole list, one tap away (many-items R-208).
    if (group && inList(field) && !wholeList) {
      if (!listed) {
        blocks.push({ kind: "list" });
        listed = true;
      }
      continue;
    }
    const folds = cuts && (!group || inList(field));
    const cut = folds && field.values.length > SHOWN_AT_FIRST && !whole.has(field.name);
    const values = cut ? field.values.slice(0, SHOWN_AT_FIRST) : field.values;
    blocks.push({
      kind: "field",
      name: plainShown(field.name),
      lines: values.map(lineOf),
      more: field.values.length - values.length,
    });
  }
  for (const line of prompt.heads_up) {
    blocks.push({ kind: "heads_up", text: plainShown(line) });
  }
  if (typeof prompt.description === "string") {
    blocks.push({ kind: "description", heading: DESCRIPTION_HEADING, lines: linesOf(prompt.description) });
  }
  const approving =
    group && typeof sent.approve_label === "string"
      ? [{ label: plainShown(sent.approve_label), approved: true, choice: null }]
      : prompt.choices.length === 0
      ? [APPROVE]
      : prompt.choices.map((choice, place) => ({ label: plainShown(choice), approved: true, choice: place }));
  return { blocks, controls: [...approving, REFUSE] };
}

/** The view in the place of a prompt the page cannot show: the message and "Refuse" alone. */
export function unshowableView(): View {
  return { blocks: [{ kind: "unshowable", text: UNSHOWABLE }], controls: [REFUSE] };
}

/** A plain value with each hidden character shown by its code, as [U+202E]. */
export function plainShown(value: string): string {
  return value.replace(
    HIDDEN,
    (hidden) => `[U+${(hidden.codePointAt(0) ?? 0).toString(16).toUpperCase().padStart(4, "0")}]`,
  );
}

/** An attachment's size in words, such as "12 KB". */
export function sizeOf(bytes: number): string {
  if (bytes === 1) {
    return "1 byte";
  }
  if (bytes < 1024) {
    return `${bytes} bytes`;
  }
  const kb = Math.max(1, Math.round(bytes / 1024));
  if (kb < 1024) {
    return `${kb} KB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
