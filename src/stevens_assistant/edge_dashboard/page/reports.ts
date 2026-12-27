// The reports view's logic (Stevens project, docs/areas/dashboard/design/work-pages.md, "Data",
// "Reports", "Order of steps", "The reports view", and "When a step fails"; reports R-213): reading
// the edge's answers, each report's line, the "new" mark and the count of new reports. Apart from
// page.ts, so that Node can test it. The form of the answers is the one Q-175 still holds open.

import { isObject, refusedBySecret, type Answer, type Restarted } from "./history.js";
import { framedOf, type Framed } from "./frame.js";
import { edgeReason, hasText, notShowable, requestUnread, said, TRY_AGAIN } from "./messages.js";
import { isTime } from "./times.js";

export interface Report {
  readonly id: string | number;
  readonly title: string;
  readonly ended: string;
  readonly new: boolean;
}

/** What he can do when a report was not shown: the mark stays until it is shown (R-213). */
const MARK_KEPT = 'It keeps its "new" mark; tap it to try again.';

function isReport(given: unknown): given is Report {
  return (
    isObject(given) &&
    (typeof given.id === "string" || Number.isInteger(given.id)) &&
    typeof given.title === "string" &&
    // The title names the report in its line, so one that names nothing is malformed, by the label rule.
    hasText(given.title) &&
    isTime(given.ended) &&
    typeof given.new === "boolean"
  );
}

/** A /reports answer read, newest first, or the line that says it could not be. */
export function reportsOf(answer: Answer): { reports: readonly Report[] } | { failed: string } | Restarted {
  if (refusedBySecret(answer)) {
    return { restarted: true };
  }
  const body = answer?.status === 200 ? answer.body : null;
  if (isObject(body) && Array.isArray(body.reports) && body.reports.every(isReport)) {
    return { reports: [...body.reports].sort((a, b) => Date.parse(b.ended) - Date.parse(a.ended)) };
  }
  // A 200 answer out of form would come back the same on a retry, so it names a reload, not a tap.
  if (answer?.status === 200) {
    return { failed: notShowable("the reports", "Reload the page to ask for them once more.") };
  }
  const unread = requestUnread(answer);
  if (unread !== null) {
    return { failed: unread };
  }
  // "The reports cannot be read": the view shows a control that repeats the request, named here.
  return { failed: said("The reports could not be read", edgeReason(answer), `Tap "${TRY_AGAIN}" to ask for them once more.`) };
}

/** A report's line as its parts, each a value to be set as text in its own element, so
 * that a bidirectional control in one reorders no other. */
export function partsOf(report: Report, time: (when: Date) => string): string[] {
  const parts = [report.title, time(new Date(report.ended)), report.new ? "new" : ""];
  return parts.filter((part) => part !== "");
}

/** The body of the POST /reports/open request for a report. */
export function openRequest(id: Report["id"]): { id: Report["id"] } {
  return { id };
}

/** What a tap on a report shows: the report's open answer, as framedOf reads it ("Showing a body"), or
 * the reason it is not shown. */
export function openedBy(answer: Answer): Framed | { reason: string } | Restarted {
  if (refusedBySecret(answer)) {
    return { restarted: true };
  }
  const body = answer?.status === 200 && isObject(answer.body) ? answer.body : {};
  const framed = framedOf(body);
  if (framed !== null) {
    return framed;
  }
  if (typeof body.refused === "string") {
    return {
      reason: said("The report was refused", body.refused, 'It keeps its "new" mark; a reload shows the reports as they are now.'),
    };
  }
  // A 200 answer out of form would come back the same on a retry, so it names a reload, not a tap.
  if (answer?.status === 200) {
    return {
      reason: notShowable("this report", 'Reload the page and open it again to ask once more; the report keeps its "new" mark.'),
    };
  }
  return { reason: requestUnread(answer) ?? said("The report could not be opened", edgeReason(answer), MARK_KEPT) };
}

/** The count on the view bar: the reports still new. */
export function newCount(reports: readonly Report[]): number {
  return reports.filter((report) => report.new).length;
}

/** The list held once the report `id` was asked for: it loses its "new" mark only where the report is
 * shown, so a refused or failed open leaves the mark. */
export function afterOpen(
  reports: readonly Report[],
  id: Report["id"],
  shown: ReturnType<typeof openedBy>,
): readonly Report[] {
  if (!("frame" in shown)) {
    return reports;
  }
  return reports.map((report) => (report.id === id ? { ...report, new: false } : report));
}
