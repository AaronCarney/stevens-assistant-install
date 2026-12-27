// The lookups view's logic (Stevens project, docs/areas/dashboard/design/work-pages.md, "Data",
// "Lookups", "Order of steps", "The lookups view" and "When a step fails"): the request a form's
// values make, and what the view shows for the edge's answer. Apart from page.ts, so that Node can
// test it.

import {
  isObject,
  rangeOf,
  refusedBySecret,
  type Answer,
  type Restarted,
} from "./history.js";
import { edgeReason, notShowable, requestUnread, said } from "./messages.js";

/** The form's values as its inputs give them, each empty where he left it. */
export interface Form {
  readonly kinds: readonly string[];
  readonly subject: string;
  readonly address: string;
  readonly from: string;
  readonly to: string;
  readonly by: "" | "kind";
  readonly span: "" | "day" | "week" | "month" | "quarter" | "year";
}

/** The path of a lookup and of a count. */
export type Path = "/lookups" | "/lookups/count";

/** The request's name, as a sentence starts it and as one answer of it, and the words for asking it
 * again, for its messages. */
function asked(path: Path): { what: string; one: string; again: string } {
  return path === "/lookups"
    ? { what: "The lookup", one: "this lookup", again: "look up again" }
    : { what: "The count", one: "this count", again: "count again" };
}

/** What one tap sends, or why the page refuses it and sends nothing. */
export type Sent =
  | { readonly path: Path; readonly body: object }
  | { readonly refused: string };

/** The filters as `records_look_up` takes them, an empty field leaving its own out, or the message
 * that says the page refuses the dates. history.ts's message for a To before the From names nothing
 * he can do, so this view writes its own in its place. */
function queryOf(form: Form, path: Path): { query: object } | { refused: string } {
  const dates = rangeOf(form.from, form.to);
  if ("refused" in dates) {
    const { what, again } = asked(path);
    return { refused: `${what} was refused: the To date is before the From date. Change the dates and ${again}.` };
  }
  const subject = form.subject.trim();
  const address = form.address.trim();
  return {
    query: {
      ...(form.kinds.length === 0 ? {} : { kinds: [...form.kinds] }),
      ...(subject === "" ? {} : { fields_containing: [{ field: "subject", text: subject }] }),
      // The form has one address box and the tool asks which kind it is: only an email has an "@".
      ...(address === "" ? {} : { addresses: [{ address, kind: address.includes("@") ? "email" : "phone" }] }),
      ...(Object.keys(dates.range).length === 0 ? {} : { period: dates.range }),
    },
  };
}

/** What "Look up" sends. */
export function lookupRequest(form: Form): Sent {
  const read = queryOf(form, "/lookups");
  return "refused" in read ? read : { path: "/lookups", body: read.query };
}

/** What "Count" sends, shaped as `records_count` takes it. */
export function countRequest(form: Form): Sent {
  const read = queryOf(form, "/lookups/count");
  if ("refused" in read) {
    return read;
  }
  const body = {
    query: read.query,
    ...(form.by === "" ? {} : { breakdown: { by: form.by } }),
    ...(form.span === "" ? {} : { span: form.span }),
  };
  return { path: "/lookups/count", body };
}

/** What the view shows under the form: the answer's lines, or the reason there are none. */
export type Shown = { readonly lines: readonly string[] } | { readonly reason: string };

/** A /lookups or /lookups/count answer read, `path` naming which was asked so that a message names
 * the tap that asks again. Every line is as the edge gave it, to be set as text. An answer of neither
 * form is refused whole. */
export function shownBy(answer: Answer, path: Path): Shown | Restarted {
  if (refusedBySecret(answer)) {
    return { restarted: true };
  }
  const body = answer?.status === 200 && isObject(answer.body) ? answer.body : {};
  const { lines, refused } = body;
  if (refused === undefined && Array.isArray(lines) && lines.every((line) => typeof line === "string")) {
    return { lines };
  }
  const { what, one, again } = asked(path);
  if (lines === undefined && typeof refused === "string") {
    return { reason: said(`${what} was refused`, refused, `Change the form and ${again}.`) };
  }
  // A 200 answer out of form would come back the same on a retry from this page, so it names a reload.
  if (answer?.status === 200) {
    return { reason: notShowable(one, `Reload the page and ${again} to ask once more.`) };
  }
  const unread = requestUnread(answer);
  if (unread !== null) {
    return { reason: unread };
  }
  const reason = edgeReason(answer);
  return { reason: said("The records could not be read", reason, `The form keeps what was entered; ${again} to try once more.`) };
}
