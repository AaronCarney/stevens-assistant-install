// The contacts view's logic (Stevens project, docs/areas/dashboard/design/dashboard-screen.md, "The
// contacts view"). Apart from page.ts, so that Node can test it.

import { hasText, notShowable } from "./messages.js";
import { failure, isObject, refusedBySecret, type Answer, type Restarted } from "./history.js";

export interface Contact {
  readonly id: string;
  readonly name: string;
  /** Each stored detail, as its field's name and value. */
  readonly details: readonly (readonly [string, string])[];
}

/** A detail: its field's name and its value, each text. The name labels the value, so one that names
 * nothing (`hasText`) makes the answer malformed, by the rule a place's label meets. */
function isDetail(given: unknown): given is [string, string] {
  return (
    Array.isArray(given) &&
    given.length === 2 &&
    given.every((each) => typeof each === "string") &&
    hasText(given[0] as string)
  );
}

function isContact(given: unknown): given is Contact {
  return (
    isObject(given) &&
    typeof given.id === "string" &&
    typeof given.name === "string" &&
    Array.isArray(given.details) &&
    given.details.every(isDetail)
  );
}

/** By name with letter case set aside, then by ID so that equal names keep one order. */
function byName(first: Contact, second: Contact): number {
  return (
    first.name.toLowerCase().localeCompare(second.name.toLowerCase()) || first.id.localeCompare(second.id)
  );
}

/** A /contacts answer read and sorted, or the line that says it could not be. */
export function contactsOf(
  answer: Answer,
): { contacts: Contact[] } | { failed: string } | Restarted {
  if (refusedBySecret(answer)) {
    return { restarted: true };
  }
  const body = answer?.status === 200 ? answer.body : null;
  if (isObject(body) && Array.isArray(body.contacts) && body.contacts.every(isContact)) {
    return { contacts: [...body.contacts].sort(byName) };
  }
  // A 200 answer out of form would come back the same on a retry, so it names a reload, not a tap.
  if (answer?.status === 200) {
    return { failed: notShowable("your contacts", "Reload the page to ask for them once more.") };
  }
  return { failed: failure("Your contacts could not be read", answer, 'Tap "Read again" to ask for them once more.') };
}

/** A contact's line in the list, to be set as text. A name with no letter or digit shows as nothing or
 * as stray punctuation, so it is shown as none. */
export function lineOf(contact: Contact): string {
  return hasText(contact.name) ? contact.name : "(no name)";
}
