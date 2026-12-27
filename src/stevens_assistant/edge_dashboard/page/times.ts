// The one check the work pages make on a time the edge gives (Stevens project,
// docs/areas/dashboard/design/work-pages.md, "Data", the paragraph on times): ISO 8601 with a date, a
// time and a zone. prepared.ts and reports.ts both use it, so that the views refuse the same forms.
// Apart from page.ts, so that Node can test it.

/** A date, a time with seconds and a fraction of a second if given, and "Z" or an offset. Each part
 * is captured so that its range can be checked. */
const ISO_TIME =
  /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?(?:Z|[+-](\d{2}):(\d{2}))$/;

/** Whether the year, month and day name a day that exists: a date such as 30 February is refused,
 * not rolled over into March as the Date constructor would. */
function isDay(year: number, month: number, day: number): boolean {
  const date = new Date(0);
  // Not Date.UTC, which reads a year below 100 as one of the 1900s.
  date.setUTCFullYear(year, month - 1, day);
  return date.getUTCFullYear() === year && date.getUTCMonth() === month - 1 && date.getUTCDate() === day;
}

/** Whether a value is a time in the form the design gives. Any other form, such as a date alone, a
 * time with no zone (which the browser would read in the laptop's zone) or text Date.parse happens to
 * read, makes the answer that holds it malformed. */
export function isTime(given: unknown): given is string {
  if (typeof given !== "string") {
    return false;
  }
  const parts = ISO_TIME.exec(given);
  if (parts === null) {
    return false;
  }
  const [year, month, day, hour, minute, second = "0", offsetHours = "0", offsetMinutes = "0"] = parts.slice(1);
  return (
    isDay(Number(year), Number(month), Number(day)) &&
    Number(hour) < 24 &&
    Number(minute) < 60 &&
    Number(second) < 60 &&
    Number(offsetHours) < 24 &&
    Number(offsetMinutes) < 60 &&
    !Number.isNaN(Date.parse(given))
  );
}
