// The view "Settings" as a plain structure the page maps to elements (Stevens project,
// docs/areas/dashboard/design/dashboard-settings.md, "Order on the page", "Data" and "Order of
// steps" 1, 2 and 5; dashboard R-104, R-225, R-228 to R-230 and R-233). Apart from page.ts, so that
// Node can test it. Every text is one the page sets as text, never as markup (R-223, R-224).

/** One sentence of a setting. */
export interface Line {
  readonly text: string;
  /** The ID of the part the sentence belongs to, or null for the setting's own. */
  readonly part: string | null;
  /** The value the sentence states, or null where it states none he can change. */
  readonly field: string | null;
  /** The marks' words. */
  readonly marks: readonly string[];
}

export interface ShownSetting {
  readonly id: string;
  readonly version: number;
  readonly approves_ahead: boolean;
  readonly lines: readonly Line[];
}

export interface Named {
  readonly id: string;
  readonly version: number;
  readonly value: string | number | boolean | readonly string[] | null;
  /** Its name in his words, from the edge (`named_words`); absent from an older edge. */
  readonly name?: string;
  /** Its value in his words, such as "15 minutes" for 900 seconds; absent from an older edge. */
  readonly shown?: string;
  /** In the words `GET /settings` gives; "waiting for his confirmation" on a value not yet in force
   * (R-231, approvals R-142). */
  readonly marks: readonly string[];
  /** False for a value this version gives him no way to change (approvals R-142, until 0.1.7);
   * absent or true for every other. */
  readonly changeable?: boolean;
}

export interface Preference {
  readonly text: string;
  readonly stated: "chat" | "dashboard";
}

/** What `GET /settings` gives. */
export interface SettingsAnswer {
  readonly settings: readonly ShownSetting[];
  readonly named: readonly Named[];
  readonly preferences: readonly Preference[];
  /** True where the edge serves `/settings/change` and `/settings/named`; false or absent in 0.1.0,
   * where he changes settings by asking Claude (`docs/todo.md`, "Later", 0.1.7). */
  readonly changes?: boolean;
  /** The named values whose tap the edge serves even where `changes` is not true: light or dark in
   * 0.1.0 (dashboard CH-12). */
  readonly named_changes?: readonly string[];
}

/** What a tap on a control sends to the edge with the new value. */
export interface Control {
  readonly setting: string;
  readonly version: number;
  readonly part: string | null;
  readonly field: string;
}

export interface LineView {
  readonly text: string;
  readonly marks: readonly string[];
  readonly control: Control | null;
  readonly removePart: Control | null;
}

export interface SettingView {
  readonly lines: readonly LineView[];
  readonly addPart: Control;
}

export interface Group {
  readonly heading: string;
  readonly settings: readonly SettingView[];
}

export interface NamedView {
  readonly name: string;
  readonly value: string;
  readonly marks: readonly string[];
  /** Null where the edge gives the value as not changeable. */
  readonly control: { readonly id: string; readonly version: number } | null;
}

export interface PreferenceView {
  readonly text: string;
  readonly mark: string;
}

export interface SettingsView {
  readonly groups: readonly Group[];
  readonly named: readonly NamedView[];
  readonly preferences: readonly PreferenceView[];
  /** The line telling him what he can tap here and to ask Claude for the rest, where the edge serves
   * no changes; null where it does. */
  readonly hint: string | null;
}

export const APPROVES_AHEAD_HEADING = "Approved ahead of time";
export const OTHER_HEADING = "Other settings";
export const NAMED_HEADING = "Your words, times, limits and alerts";
export const PREFERENCES_HEADING = "Your stated preferences";
export const PREFERENCE_MARK = "A preference you stated";
export const ASK_CLAUDE = "To change any of these, ask Claude.";

/** Each mark the edge gives (`settings.sentences.Mark`), in the words he reads beside its sentence:
 * a default says what it is, set by the assistant and not by him (R-226, R-227, R-231; run 3). The
 * chat keeps the marks' own words. A mark not listed shows as given. */
export const MARK_WORDS: Readonly<Record<string, string>> = {
  default: "Set by assistant",
  "held stricter": "Stricter for some actions",
  "waiting for his confirmation": "Waits for you to confirm it",
};

const marksShown = (marks: readonly string[]): string[] =>
  marks.map((mark) => (Object.hasOwn(MARK_WORDS, mark) ? (MARK_WORDS[mark] ?? mark) : mark));

/** The line where the edge serves no changes: the values he can tap here by name, and Claude for the
 * rest. */
function hintOf(tappable: readonly string[]): string {
  if (tappable.length === 0) {
    return ASK_CLAUDE;
  }
  const names = tappable.map((name) => name.charAt(0).toLowerCase() + name.slice(1)).join(" and ");
  const them = tappable.length === 1 ? "it" : "them";
  return `To change ${names}, tap ${them} below. To change anything else here, ask Claude.`;
}

/** The setting with no control at all, for an edge that serves no changes: a control that always fails
 * would mislead him. */
function withoutControls(view: SettingView): SettingView {
  return { ...view, lines: view.lines.map((line) => ({ ...line, control: null, removePart: null })) };
}

function settingViewOf(setting: ShownSetting): SettingView {
  const control = (part: string | null, field: string): Control => ({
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
      removePart:
        line.part !== null && setting.lines.findIndex((other) => other.part === line.part) === place
          ? control(line.part, "remove_part")
          : null,
    })),
    addPart: control(null, "add_part"),
  };
}

/** A named value's value in words (dashboard R-228). */
function valueShown(value: Named["value"]): string {
  if (value === null) {
    return "Not set";
  }
  if (typeof value === "boolean") {
    return value ? "On" : "Off";
  }
  return typeof value === "object" ? value.join(", ") : String(value);
}

function namedViewOf({ id, version, value, name, shown, marks, changeable }: Named): NamedView {
  const words = id.replaceAll("-", " ");
  return {
    name: name ?? words.charAt(0).toUpperCase() + words.slice(1),
    value: shown ?? valueShown(value),
    marks: marksShown(marks),
    control: changeable === false ? null : { id, version },
  };
}

/** The answer as the view shows it, in the order the edge gave it. */
export function settingsViewOf(answer: SettingsAnswer): SettingsView {
  const served = answer.changes === true;
  const namedServed = new Set(answer.named_changes ?? []);
  const group = (heading: string, ahead: boolean): Group => ({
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
