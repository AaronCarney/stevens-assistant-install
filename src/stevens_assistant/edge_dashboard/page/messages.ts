// The work pages' one writer of failure and refusal messages (Stevens project,
// docs/areas/dashboard/design/work-pages.md, "Data", on the edge's errors and status 400, and "When a
// step fails"): prepared.ts, lookups.ts and reports.ts each build their messages here, so that every
// message has one form. Apart from page.ts, so that Node can test it.

import { hasText, SHOWS_NOTHING, showsSomething } from "./frame.js";
import { isObject, type Answer } from "./history.js";

// The one rule for whether a label, reason or name holds text lives in frame.ts, which imports nothing,
// so that frame.ts can use it with no import cycle (frame.ts, messages.ts, history.ts); it is given on
// from here, where the view modules take it.
export { hasText, showsSomething };

/** The label of the prepared-work view's control that opens an entry's item, named in its messages. */
export const OPEN_ITEM = "Open the item";
/** The label of the reports view's control that repeats the request, named in its messages. */
export const TRY_AGAIN = "Try again";

/** A reason that ends its own sentence: a full stop, a question mark, an exclamation mark or an
 * ellipsis, followed or not by closing or quoting punctuation of any script. */
const ENDS_SENTENCE = /[.!?\u2026][\p{Pe}\p{Pf}\p{Pi}"']*$/u;

/** Characters that show nothing at the end of a text (frame.ts, SHOWS_NOTHING). They are passed over in
 * finding how a reason ends, so that a stop before them still counts. */
const UNSEEN_END = new RegExp(`${SHOWS_NOTHING}+$`, "u");

/** FIRST STRONG ISOLATE and POP DIRECTIONAL ISOLATE. */
const FSI = "\u2068";
const PDI = "\u2069";
/** The three characters that open an isolate, each closed by a PDI. */
const OPENS_ISOLATE = new Set(["\u2066", "\u2067", FSI]);

/** The characters that end a paragraph under the bidirectional algorithm (UAX #9, BD9, type B): the
 * paragraph separator, NEXT LINE, the information separators U+001C to U+001E, and a line feed or a
 * carriage return, which end one wherever white space is preserved. An isolate ends with its
 * paragraph (X8), so one of these in a value would end the isolate around it early. */
const PARAGRAPH_END = /[\u2029\u0085\u001C-\u001E\n\r]/gu;

/** A value from the edge kept to one paragraph: each character that would end a paragraph is made a
 * space, so that the value's isolate, or the isolated element it is set in, holds to the value's end
 * and a bidirectional control after the separator cannot reorder the page's words. Every place the
 * page sets an edge value in page text or in a `.value` element goes through here. */
export function oneParagraph(value: string): string {
  return value.replace(PARAGRAPH_END, " ");
}

/** A value from the edge made ready to share a string with the page's text: kept to one paragraph, and
 * set between FSI and PDI, so that a bidirectional control in it reorders only itself, never the page's
 * words around it. A PDI in the value that closes no isolate of its own is dropped, so that it cannot
 * close this one early; an isolate the value opens and leaves open is closed before this one's PDI, so
 * that this PDI closes this isolate and not one of the value's. */
export function isolated(value: string): string {
  let open = 0;
  let kept = "";
  for (const character of oneParagraph(value)) {
    if (OPENS_ISOLATE.has(character)) {
      open += 1;
    } else if (character === PDI) {
      if (open === 0) {
        continue;
      }
      open -= 1;
    }
    kept += character;
  }
  return `${FSI}${kept}${PDI.repeat(open)}${PDI}`;
}

/** A failure's or refusal's message ("When a step fails"): what failed, the reason where there is
 * one, and what he can do, in plain sentences. The reason is kept to one paragraph and trimmed, one with no letter or digit
 * counts as none, and one that ends its own sentence gets no second full stop. The reason, the edge's
 * value, is isolated from the page's words, so that a bidirectional control in it cannot reorder the
 * sentence that tells him what to do; every caller is covered here. */
export function said(what: string, reason: string | null, action: string): string {
  // Kept to one paragraph before it is trimmed, so that a separator at its end goes with the spaces.
  const given = oneParagraph(reason ?? "").trim();
  if (!hasText(given)) {
    return `${what}. ${action}`;
  }
  const shown = isolated(given);
  // Read without the isolate's marks, which are unseen and would hide the stop before them.
  const ended = ENDS_SENTENCE.test(shown.slice(1, -1).replace(UNSEEN_END, ""));
  return `${what}: ${shown}${ended ? "" : "."} ${action}`;
}

/** What he can do when an item's open answer came out of form, in the history and the prepared work: a
 * tap would get the same answer, so a reload is named, and Outlook, where the item can still be read. */
export const ITEM_AFTER_MALFORMED = "Reload the page and open it again to ask once more; the item can still be read in Outlook.";

/** The message for an answer that came but is not in the form the design gives, so that the page can
 * show none of it ("When a step fails"; the lead's ruling in fix 3 of the wiring review). Asking again
 * from the same page gets the same answer, so it does not tell him to tap again; `after` says what a
 * reload does and what still holds. `what` names the thing asked for, such as "this item". */
export function notShowable(what: string, after: string): string {
  return said(`The assistant's answer for ${what} was not in a form the page can show`, null, after);
}

/** The edge's reason for a failed request, where it gave one as `{"error": <reason>}`. */
export function edgeReason(answer: Answer): string | null {
  const given = answer !== null && isObject(answer.body) ? answer.body.error : undefined;
  return typeof given === "string" ? given : null;
}

/** The message for a status 400, or null for any other answer. A 400 means the edge could not read
 * what the page sent ("Data"), so asking again from the same page would fail the same way; a reload
 * gets the page afresh. */
export function requestUnread(answer: Answer): string | null {
  if (answer?.status !== 400) {
    return null;
  }
  return said("The page sent a request the assistant could not read", edgeReason(answer), "Reload the page and try again.");
}

/** What a plain-text body shows in its frame's place where frame.ts gives it no document: prepared.ts
 * accepts a body only where its places fit, so this is the malformed case, and a reload gets the list
 * afresh. */
export const BODY_MALFORMED = notShowable("this body", "Reload the page to ask for it once more.");
