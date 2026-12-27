// The sandboxed frame (Stevens project, docs/areas/dashboard/design/dashboard-screen.md, "Keeping
// everything else out"; work-pages.md, "Showing a body", "Data", on places and plain-text bodies, and
// "The prepared-work view", step 3; dashboard R-223 and R-224). Apart from the DOM, so that Node can
// test it.
//
// A plain-text body's document is built here, and the page gives it to an `<iframe sandbox="">`
// through `srcdoc`. An HTML body is served by the edge at a path of its own, which the page sets as the
// frame's `src`: framedOf reads the open answer that names it, and the page builds no HTML document.

/** A link as the list outside the frame gives it ("Links"): `shown`, the address to be set as text;
 * `open`, the address "Open" opens, or null where it has no "Open". Where `open` is set, `shown` is
 * the same address. */
export interface Link {
  readonly shown: string;
  readonly open: string | null;
}

/** An HTML body's open answer ("Showing a body"): its title, the edge's path for its document, its
 * links, and the addresses R-223's control lists. */
export interface Framed {
  readonly title: string;
  readonly frame: string;
  readonly links: readonly Link[];
  readonly remote: readonly string[];
}

/** Every control character, format character (zero-width characters, the soft hyphen, the
 * bidirectional marks and controls, the byte order mark) and line or paragraph separator, by Unicode
 * category rather than a list, so that none is missed. Set as text, each would show as nothing,
 * reorder what follows it or break the line; the edge writes each as "\u" and four hex digits. */
const UNSEEN = /[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/u;

/** The blanks no category above holds: the blank Braille pattern, the null notehead, the Khitan filler
 * and the Egyptian full and half blanks, the last two letters by category. */
const BLANKS = String.raw`\u2800\u{1D159}\u{16FE4}\u{13441}\u{13442}`;

/** One character that shows nothing where it stands: a control, format or separator character, a
 * default-ignorable code point, which the Hangul fillers U+115F, U+1160, U+3164 and U+FFA0 are, or a
 * blank. It is the source of a pattern, so that messages.ts finds the end of a reason by the same test. */
export const SHOWS_NOTHING = String.raw`[\p{Cc}\p{Cf}\p{Z}\p{DI}${BLANKS}]`;

/** A text made only of characters that show nothing, or of combining marks, which join the character before. */
const NOTHING_SHOWN = new RegExp(String.raw`^(?:${SHOWS_NOTHING}|\p{M})*$`, "u");

/** Whether a text shows anything where it stands: punctuation and emoji count, as letters and digits
 * do; controls, format characters, spaces of every kind and default-ignorable code points do not. A
 * value such as a subject of "?" shows by this, though it names nothing by `hasText`. */
export function showsSomething(given: string): boolean {
  return !NOTHING_SHOWN.test(given);
}

/** Whether a text holds a letter or a digit of any script that shows. A label, reason, title or name
 * without one shows as nothing or as stray punctuation (controls, format characters such as
 * zero-width spaces and bidirectional marks, spaces of every kind), so it names nothing. A letter or
 * digit that is a default-ignorable code point, such as the Hangul fillers U+3164, U+FFA0, U+115F and
 * U+1160, shows as nothing too, and does not count. The check is by what the text holds rather than a
 * list of what to strip, so that no unlisted invisible character gets past. It lives here, in the
 * module that imports nothing, so that frame.ts and messages.ts share one rule with no import cycle. */
export function hasText(given: string): boolean {
  return new RegExp(String.raw`(?![\p{DI}${BLANKS}])[\p{L}\p{N}]`, "u").test(given);
}

/** A host no path can name, so that a path that keeps it is known to stay on the page's own server. */
const HERE = "here.invalid";

/** Whether the frame's `src` set to `path` loads from the edge and nowhere else, and his tap on R-223's
 * control asks the edge for the remote content: a plain path, with no second slash or backslash at its
 * start that the browser reads as another host, no scheme, and no space or unseen character that the
 * parser strips or that hides what follows. It holds no `#`, which would take the `remote=1` his tap
 * adds into the fragment, so that nothing reloads; and its query names no `remote` parameter, in any
 * case or escaped, which would ask for the remote content before his tap. */
function samePath(path: unknown): path is string {
  if (typeof path !== "string" || !path.startsWith("/") || path.startsWith("//")) {
    return false;
  }
  if (path.includes("\\") || path.includes("#") || /\s/u.test(path) || UNSEEN.test(path)) {
    return false;
  }
  try {
    const url = new URL(path, `http://${HERE}/`);
    const names = [...url.searchParams.keys()].map((name) => name.toLowerCase());
    return url.host === HERE && !names.includes("remote");
  } catch {
    return false;
  }
}

/** Whether `open` is an address "Open" may open: one the URL parser, with no base, reads as http(s)
 * and writes back unchanged, so that the address he reads is exactly the one his tap opens. */
function opens(open: string): boolean {
  try {
    const url = new URL(open);
    return (url.protocol === "http:" || url.protocol === "https:") && url.href === open;
  } catch {
    return false;
  }
}

/** The link as the list gives it, or null where it is out of form: `shown` must name something
 * (`hasText`), `open` must be present, null or an address that opens and equals `shown`; a `shown`
 * with no "Open" holds no unseen character. */
function linkOf(given: unknown): Link | null {
  if (typeof given !== "object" || given === null) {
    return null;
  }
  const { shown, open } = given as { shown?: unknown; open?: unknown };
  if (typeof shown !== "string" || !hasText(shown)) {
    return null;
  }
  if (open === null) {
    return UNSEEN.test(shown) ? null : { shown, open: null };
  }
  return typeof open === "string" && open === shown && opens(open) ? { shown, open } : null;
}

/** An HTML body's open answer, or null where any part of it is out of form, so that none of it is shown
 * in part. An old-form `{title, body}` has no frame, and is null. The title, each link's address and
 * each remote address must name something (`hasText`), by the rule a place's label meets. */
export function framedOf(answer: unknown): Framed | null {
  if (typeof answer !== "object" || answer === null) {
    return null;
  }
  const { title, frame, links, remote } = answer as Record<string, unknown>;
  if (typeof title !== "string" || !hasText(title) || !samePath(frame) || !Array.isArray(links) || !Array.isArray(remote)) {
    return null;
  }
  const read = links.map(linkOf);
  if (read.some((link) => link === null)) {
    return null;
  }
  if (!remote.every((address) => typeof address === "string" && hasText(address) && !UNSEEN.test(address))) {
    return null;
  }
  return { title, frame, links: read as Link[], remote: remote as string[] };
}

/** The path his tap on R-223's control sets: the frame's path asking for the remote addresses. */
export function remoteFrame(path: string): string {
  return `${path}${path.includes("?") ? "&" : "?"}remote=1`;
}

function asText(text: string): string {
  return text.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
}

/** What comes before a plain-text body in its document: a policy that loads nothing remote, and a line
 * that stops the browser looking up names ahead of time (R-224). */
const HEAD =
  `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; ` +
  `base-uri 'none'; form-action 'none'">` +
  `<meta http-equiv="x-dns-prefetch-control" content="off">`;

/** A marked place not yet filled: offsets into the body, counted in characters as the edge counts
 * them, not in the two units JavaScript gives some characters. */
export interface Place {
  readonly start: number;
  readonly end: number;
  readonly label: string;
}

/** The places in order: by start, and by end where two start at once, so that an empty place comes
 * before one that starts where it is. */
function inOrder(places: readonly Place[]): Place[] {
  return [...places].sort((one, other) => one.start - other.start || one.end - other.end);
}

/** Whether the places fit the body: each a whole number of characters into it, none ending before it
 * starts, and none overlapping another, so that each starts at or after the end of the one before it
 * in order. A place whose start equals its end marks where something is to be put in. prepared.ts
 * reads a body by this rule too, so that every body it accepts gets a document here. */
export function placesFit(body: string, places: readonly Place[]): boolean {
  const length = Array.from(body).length;
  let done = 0;
  for (const { start, end } of inOrder(places)) {
    if (!Number.isInteger(start) || !Number.isInteger(end) || start < done || end < start || end > length) {
      return false;
    }
    done = end;
  }
  return true;
}

/** The document for a plain-text body's frame: the body as text, never as markup, with each place
 * shown marked. A place that is empty, or covers only characters that show nothing, is shown as its
 * label, marked, so that he sees where it is (suggestions R-24), in a `bdi` so that it reorders nothing
 * after it; the caller keeps each label to one paragraph (`oneParagraph`), where an isolate ends. Null where the places do not fit the body, so that none is shown in part. */
export function textDocument(body: string, places: readonly Place[]): string | null {
  if (!placesFit(body, places)) {
    return null;
  }
  const characters = Array.from(body);
  const part = (from: number, to?: number) => asText(characters.slice(from, to).join(""));
  let shown = "";
  let done = 0;
  for (const { start, end, label } of inOrder(places)) {
    const unseen = NOTHING_SHOWN.test(characters.slice(start, end).join(""));
    shown += `${part(done, start)}<mark>${unseen ? `<bdi>${asText(label)}</bdi>` : part(start, end)}</mark>`;
    done = end;
  }
  return `${HEAD}<div style="white-space:pre-wrap">${shown}${part(done)}</div>`;
}
