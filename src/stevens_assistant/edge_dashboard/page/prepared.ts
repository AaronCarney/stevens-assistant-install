// The prepared-work view's logic (Stevens project, docs/areas/dashboard/design/work-pages.md, "Data",
// "Prepared work", "The prepared-work view" and "When a step fails"): reading the edge's lists on
// /prepared, which list is shown, each entry's line, filters, content and controls, and what an open
// shows. Apart from page.ts, so that Node can test it.

import { isObject, refusedBySecret, type Answer, type Restarted } from "./history.js";
import { framedOf, placesFit, type Framed } from "./frame.js";
import { edgeReason, hasText, isolated, ITEM_AFTER_MALFORMED, notShowable, OPEN_ITEM, requestUnread, said } from "./messages.js";
import { isTime } from "./times.js";

/** A kind's or state's name as shown, made from the name the edge gives, so that one added later
 * needs no change here. */
export function shownName(name: string): string {
  const spaced = name.replaceAll("_", " ");
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

/** A marked place not yet filled: offsets into its body, and the label it is named by. */
export interface Place {
  readonly start: number;
  readonly end: number;
  readonly label: string;
}

/** A plain-text body with its marked places. */
export interface Body {
  readonly body: string;
  readonly places: readonly Place[];
}

export interface Span {
  readonly start: string;
  readonly end: string;
}

export interface Clash extends Span {
  readonly what: string;
  /** How his calendar shows him then. */
  readonly shows: "busy" | "oof" | "tentative" | "free" | "working elsewhere" | "unknown";
  /** Whether the clash is another request he has not answered. */
  readonly unanswered: boolean;
  /** Whether that request's item is marked unverified. */
  readonly unverified: boolean;
}

export interface Draft extends Body {
  readonly kind: "draft";
  readonly to: readonly string[];
  readonly cc: readonly string[];
  readonly bcc: readonly string[];
  readonly subject: string;
}

/** Which response a response is. */
export type Response = "accept" | "tentative" | "decline";

/** What the answer to a request is: a response to an invitation, which says which, or a reply. */
export type AnswerKind = { readonly kind: "response"; readonly as: Response } | { readonly kind: "reply" };

/** What the request asks. */
export interface Request {
  readonly kind: "invitation" | "proposed meeting" | "event notice";
  /** The request in words that code wrote. */
  readonly wording: string;
  /** Addresses. */
  readonly people: readonly string[];
  /** The times the request names. */
  readonly named: readonly Span[];
  /** The spans the request leaves open. */
  readonly open_within: readonly Span[];
  /** In minutes. */
  readonly length: number | null;
}

/** A raised scheduling request ("Data", the `scheduling_request` content). */
export interface SchedulingRequest {
  readonly kind: "scheduling_request";
  /** His mailbox's IANA time zone, in which every time of the request is shown. */
  readonly zone: string;
  readonly request: Request;
  readonly clashes: readonly Clash[];
  readonly proposed: Span | null;
  /** His own free spans to choose from. */
  readonly free: readonly Span[];
  /** The spans at which he and each person whose schedule was read are free. */
  readonly free_for_all: readonly Span[];
  /** Each person whose schedule could not be read. */
  readonly unread: readonly string[];
  /** Null for an event notice that expects no answer. */
  readonly answer: (Body & AnswerKind) | null;
  readonly note: string | null;
}

export interface Suggestion {
  readonly kind: "suggestion";
  readonly responses: readonly Body[];
  readonly from: string;
  readonly note: string | null;
}

export type Content = Draft | SchedulingRequest | Suggestion;

export interface Concerns {
  readonly item: string;
  readonly sender: string;
  readonly unverified: boolean;
}

export interface Entry {
  readonly number: number;
  readonly kind: string;
  readonly state: string;
  readonly made: string;
  readonly concerns: Concerns | null;
  readonly prompt: number | null;
  /** Null for a kind the page does not know. */
  readonly content: Content | null;
}

export interface Listed {
  readonly list: number;
  readonly entries: readonly Entry[];
}

function isText(given: unknown): given is string {
  return typeof given === "string";
}

function isListOf<T>(given: unknown, each: (one: unknown) => one is T): given is T[] {
  return Array.isArray(given) && given.every(each);
}

/** A place with whole-number offsets and a label that names it. A label with no letter or digit
 * (`hasText`) would show an insertion place as nothing and name no place in the line above the frame,
 * so the entry that holds it is malformed. */
function isPlace(given: unknown): given is Place {
  return (
    isObject(given) &&
    Number.isInteger(given.start) &&
    Number.isInteger(given.end) &&
    isText(given.label) &&
    hasText(given.label)
  );
}

/** A body whose places fit it by frame.ts's rule: each inside the body and none overlapping another,
 * so that every body accepted here gets a document there. Offsets count code points, as the edge's
 * Python does, so a character outside the Basic Multilingual Plane is one. */
function isBody(given: unknown): given is Record<string, unknown> & Body {
  return isObject(given) && isText(given.body) && isListOf(given.places, isPlace) && placesFit(given.body, given.places);
}

/** A start and an end, each a time in the form the design gives ("Data", the paragraph on times). */
function isSpan(given: unknown): given is Record<string, unknown> & Span {
  return isObject(given) && isTime(given.start) && isTime(given.end);
}

/** How his calendar shows him at a clash's time (assistant R-65). */
const SHOWS: readonly unknown[] = ["busy", "oof", "tentative", "free", "working elsewhere", "unknown"];

/** The responses an invitation takes (suggestions R-4). */
const RESPONSES: readonly unknown[] = ["accept", "tentative", "decline"];

/** A value that names something, such as a kind, a state, an address or what a clash is: one that
 * names nothing (`hasText`) makes the entry malformed, by the rule a place's label meets. */
function isName(given: unknown): given is string {
  return isText(given) && hasText(given);
}

/** A clash, whose `what` names it in its line. Only a request he has not answered has an item to be
 * unverified, so a clash marked unverified and not unanswered is out of form. */
function isClash(given: unknown): given is Clash {
  return (
    isSpan(given) &&
    isName(given.what) &&
    SHOWS.includes(given.shows) &&
    typeof given.unanswered === "boolean" &&
    typeof given.unverified === "boolean" &&
    (given.unanswered || !given.unverified)
  );
}

/** An answer's body with what it is: a response says which response it is, and a reply says none. */
function isAnswer(given: unknown): boolean {
  if (!isBody(given)) {
    return false;
  }
  return given.kind === "response" ? RESPONSES.includes(given.as) : given.kind === "reply" && !("as" in given);
}

function isNote(given: unknown): given is string | null {
  return given === null || isText(given);
}

/** A draft. Each address in `to`, `cc` and `bcc` names a person the draft goes to, so each must name
 * something. */
function isDraft(given: Record<string, unknown>): boolean {
  return (
    isListOf(given.to, isName) &&
    isListOf(given.cc, isName) &&
    isListOf(given.bcc, isName) &&
    isText(given.subject) &&
    isBody(given)
  );
}

/** What a request can be. */
const REQUESTS: readonly unknown[] = ["invitation", "proposed meeting", "event notice"];

/** A zone the browser can show a time in. Intl.DateTimeFormat throws a RangeError for any other name,
 * and takes a zone left undefined as the laptop's, so a zone that is not text is refused first. */
function isZone(given: unknown): given is string {
  if (!isText(given)) {
    return false;
  }
  try {
    new Intl.DateTimeFormat("en-US", { timeZone: given });
    return true;
  } catch {
    return false;
  }
}

/** A request's length: a whole number of minutes, or null. */
function isLength(given: unknown): given is number | null {
  return given === null || (Number.isInteger(given) && (given as number) >= 0);
}

/** What a request asks. Its wording and each person's address name something. */
function isRequest(given: unknown): given is Request {
  return (
    isObject(given) &&
    REQUESTS.includes(given.kind) &&
    isName(given.wording) &&
    isListOf(given.people, isName) &&
    isListOf(given.named, isSpan) &&
    isListOf(given.open_within, isSpan) &&
    isLength(given.length)
  );
}

/** A scheduling request. Only an event notice may have no answer. */
function isSchedulingRequest(given: Record<string, unknown>): boolean {
  const { request, answer } = given;
  return (
    isZone(given.zone) &&
    isRequest(request) &&
    isListOf(given.clashes, isClash) &&
    (given.proposed === null || isSpan(given.proposed)) &&
    isListOf(given.free, isSpan) &&
    isListOf(given.free_for_all, isSpan) &&
    isListOf(given.unread, isName) &&
    (answer === null ? request.kind === "event notice" : isAnswer(answer)) &&
    isNote(given.note)
  );
}

/** A suggestion. Its `from` names what it answers, so it must name something. */
function isSuggestion(given: Record<string, unknown>): boolean {
  return isListOf(given.responses, isBody) && isName(given.from) && isNote(given.note);
}

/** The item an entry concerns. Its sender names the item in the entry's line, so a sender that names
 * nothing (`hasText`) makes the entry malformed, by the rule a place's label meets. */
function isConcerns(given: unknown): given is Concerns {
  return (
    isObject(given) &&
    isText(given.item) &&
    isText(given.sender) &&
    hasText(given.sender) &&
    typeof given.unverified === "boolean"
  );
}

/** An entry as the page holds it, or null where it is not in the design's form. */
function entryOf(given: unknown): Entry | null {
  if (!isObject(given)) {
    return null;
  }
  const { number, kind, state, made, concerns, prompt, content } = given;
  if (
    !Number.isInteger(number) ||
    !isName(kind) ||
    !isName(state) ||
    !isTime(made) ||
    !(concerns === null || isConcerns(concerns)) ||
    !(prompt === null || Number.isInteger(prompt))
  ) {
    return null;
  }
  const forms: Record<string, (content: Record<string, unknown>) => boolean> = {
    draft: isDraft,
    scheduling_request: isSchedulingRequest,
    suggestion: isSuggestion,
  };
  // A kind the page does not know keeps its content unread, so that the view can still list it.
  const known = Object.hasOwn(forms, kind);
  if (known && (!isObject(content) || !forms[kind]?.(content))) {
    return null;
  }
  return {
    number: number as number,
    kind,
    state,
    made,
    concerns,
    prompt: prompt as number | null,
    content: known ? ({ ...(content as object), kind } as Content) : null,
  };
}

const UNREADABLE = "The prepared work could not be read";
/** What he can do when the edge said the list could not be read: its store may answer again. */
const COMES_BACK = "The list comes back when the assistant sends it again; a reload asks for it now.";

/** A message from /prepared read: its list and number, or the line that says it could not be. A list
 * with one entry out of form is refused whole, never shown in part. The edge's `{"error"}` is "The
 * prepared list cannot be read", which passes; a message out of form would come the same way again,
 * as where the page and the edge disagree on the form, so its line names a reload, as the other list
 * reads do, and not the list coming back. */
export function readMessage(message: string): Listed | { failed: string } {
  let given: unknown;
  try {
    given = JSON.parse(message);
  } catch {
    given = null;
  }
  if (isObject(given) && Number.isInteger(given.list) && Array.isArray(given.entries)) {
    const entries = given.entries.map(entryOf);
    // The numbers of one list's entries are distinct ("Data"), as the view finds an entry by its number.
    const distinct = new Set(entries.map((each) => each?.number)).size === entries.length;
    if (distinct && entries.every((each) => each !== null)) {
      return { list: given.list as number, entries };
    }
  }
  if (isObject(given) && isText(given.error)) {
    return { failed: said(UNREADABLE, given.error, COMES_BACK) };
  }
  return { failed: notShowable("the prepared work", "Reload the page to ask for it once more.") };
}

export interface View {
  /** The number of the list shown, or null before the first. */
  readonly list: number | null;
  /** The list's entries, newest first. */
  readonly entries: readonly Entry[];
  /** Why the latest message could not be read, or null. */
  readonly failed: string | null;
  /** The number of the entry shown open, or null. */
  readonly open: number | null;
  /** The line that says the open entry, or the entry whose item is shown, was closed because it left
   * the list, or that the item was closed because its entry no longer concerns it, or null. */
  readonly closed: string | null;
  /** The number of the entry whose item the item pane shows ("Open the item", step 5), or null. The
   * pane belongs to that entry, so it closes when the entry leaves the list or another entry is
   * opened. */
  readonly item: number | null;
  /** The ID of the item opened, or null. The pane closes when its entry comes to concern another item
   * or none, so that neither the item shown nor the mark beside it is taken for another's. */
  readonly itemId: string | null;
}

export const EMPTY: View = { list: null, entries: [], failed: null, open: null, closed: null, item: null, itemId: null };

const GONE = "This entry was used or withdrawn.";
/** Step 4's line where the entry that left is the one whose item was shown, and not the entry open
 * beneath it, so that the line does not read as if it were about the open entry. */
const ITEM_GONE = "The entry whose item was shown was used or withdrawn, so its item was closed.";

/** The line where a new list gives the entry another item, or none, than the one shown: the first
 * where that entry is the open one, the second where it is not; past, to stay true if the item returns. */
const MOVED = "This entry stopped concerning the item shown, so its item was closed.";
const ITEM_MOVED = "The entry whose item was shown stopped concerning that item, so its item was closed.";

/** Newest first by when each was made, and by the higher number where two were made at once. */
function newestFirst(first: Entry, second: Entry): number {
  return Date.parse(second.made) - Date.parse(first.made) || second.number - first.number;
}

/** The view after one message from /prepared. A list numbered below the one shown arrived late. */
export function received(view: View, message: string): View {
  const read = readMessage(message);
  if ("failed" in read) {
    return { ...view, failed: read.failed };
  }
  if (view.list !== null && read.list < view.list) {
    return view;
  }
  const gone = (number: number | null) => number !== null && !read.entries.some((entry) => entry.number === number);
  const left = gone(view.open);
  const itemLeft = gone(view.item);
  const itemEntry = read.entries.find((entry) => entry.number === view.item);
  const moved = itemEntry !== undefined && (itemEntry.concerns?.item ?? null) !== view.itemId;
  // Step 4's line shows for the entry whose item is shown as it does for the open entry; where that
  // entry is not the open one, the line names it as the item's entry.
  const open = view.item === view.open;
  const lines = [
    left ? GONE : null,
    itemLeft && !open ? ITEM_GONE : null,
    moved ? (open ? MOVED : ITEM_MOVED) : null,
  ].filter((line) => line !== null);
  return {
    list: read.list,
    entries: [...read.entries].sort(newestFirst),
    failed: null,
    open: left ? null : view.open,
    closed: lines.length === 0 ? view.closed : lines.join(" "),
    item: itemLeft || moved ? null : view.item,
    itemId: itemLeft || moved ? null : view.itemId,
  };
}

/** The view once he taps an entry's line to open it. Opening another entry closes the item of the one
 * before, so that the pane never shows an item beside an entry it does not belong to. */
export function tapped(view: View, number: number): View {
  const same = view.item === number;
  return { ...view, open: number, closed: null, item: same ? view.item : null, itemId: same ? view.itemId : null };
}

/** The view once he taps the open entry's line to shut it. Its item stays open. */
export function shut(view: View): View {
  return { ...view, open: null, closed: null };
}

/** The view once "Open the item" is tapped on the entry numbered `number`, its item-closed line gone. */
export function itemOpened(view: View, number: number): View {
  const entry = view.entries.find((each) => each.number === number);
  return { ...view, closed: null, item: number, itemId: entry?.concerns?.item ?? null };
}

/** The view once the item pane is closed. */
export function itemClosed(view: View): View {
  return { ...view, closed: null, item: null, itemId: null };
}

/** An entry's line as its parts, each a value to be set as text in its own element, so
 * that a bidirectional control in one reorders no other. */
export function partsOf(entry: Entry, time: (when: Date) => string): string[] {
  const parts = [
    shownName(entry.kind),
    shownName(entry.state),
    time(new Date(entry.made)),
    entry.concerns?.sender ?? "",
    entry.concerns?.unverified ? "unverified sender" : "",
  ];
  return parts.filter((part) => part !== "");
}

/** The kind and state chosen, each null where none is. */
export interface Filter {
  readonly kind: string | null;
  readonly state: string | null;
}

/** The kinds and states the filters offer, by the names the edge gives; shownName makes each as shown.
 * They are those the list holds, and the current filter's own, so that a kept filter whose value no
 * entry has any more still shows that value in its control, and he sees why the list is empty (step 4). */
export function choicesOf(entries: readonly Entry[], filter: Filter): { kinds: string[]; states: string[] } {
  const each = (values: string[], chosen: string | null) =>
    [...new Set(chosen === null ? values : [...values, chosen])].sort();
  return {
    kinds: each(entries.map((entry) => entry.kind), filter.kind),
    states: each(entries.map((entry) => entry.state), filter.state),
  };
}

/** The entries a chosen kind and state leave. A choice no entry has still applies. */
export function filtered(entries: readonly Entry[], filter: Filter): Entry[] {
  return entries.filter(
    (entry) =>
      (filter.kind === null || entry.kind === filter.kind) &&
      (filter.state === null || entry.state === filter.state),
  );
}

/** A body as the view shows it: as given, for the sandboxed frame, with the line above the frame. */
export interface ShownBody extends Body {
  readonly line: string | null;
}

export type ShownContent =
  | (Pick<Draft, "kind" | "to" | "cc" | "bcc" | "subject"> & { readonly body: ShownBody })
  | (Omit<SchedulingRequest, "answer" | "clashes"> & {
      readonly clashes: readonly (Omit<Clash, "shows"> & { readonly shows: string })[];
      readonly answer: (ShownBody & AnswerKind) | null;
    })
  | (Omit<Suggestion, "responses"> & { readonly responses: readonly ShownBody[] })
  | { readonly kind: "unknown"; readonly line: string };

function shownBody({ body, places }: Body): ShownBody {
  if (places.length === 0) {
    return { body, places, line: null };
  }
  // Each label is the edge's value in a line of the page's words, so each is isolated: a bidirectional
  // control in one reorders no other label and none of the line.
  const labels = [...places].sort((first, second) => first.start - second.start).map((each) => isolated(each.label));
  const counted = `${places.length} place${places.length === 1 ? "" : "s"}`;
  return { body, places, line: `${counted} to fill: ${labels.join(", ")}` };
}

/** How he shows at a clash's time, in words: `oof` is the edge's short name for the state assistant
 * R-65 calls out of office, and "unknown" alone would not say what is unknown. */
const SHOWN_AS: Partial<Record<Clash["shows"], string>> = { oof: "out of office", unknown: "state unknown" };
const showsAs = (shows: Clash["shows"]) => SHOWN_AS[shows] ?? shows;

/** An answer as shown: which it is, with its body. */
function shownAnswer(answer: Body & AnswerKind): ShownBody & AnswerKind {
  const which: AnswerKind = answer.kind === "response" ? { kind: answer.kind, as: answer.as } : { kind: answer.kind };
  return { ...which, ...shownBody(answer) };
}

/** What an entry shows when open, every value to be set as text. `time` writes a time, in the zone
 * named where one is given and else in the laptop's. */
export function contentOf(entry: Entry, time: (when: Date, zone?: string) => string): ShownContent {
  const content = entry.content;
  if (content === null) {
    return { kind: "unknown", line: "The page cannot show this yet." };
  }
  if (content.kind === "draft") {
    const { kind, to, cc, bcc, subject } = content;
    return { kind, to, cc, bcc, subject, body: shownBody(content) };
  }
  if (content.kind === "suggestion") {
    const { kind, note, from, responses } = content;
    return { kind, note, from, responses: responses.map(shownBody) };
  }
  const { kind, note, zone, request, clashes, proposed, free, free_for_all, unread, answer } = content;
  // Every time was checked to name one instant when the list was read, so each is shown as one.
  const span = ({ start, end }: Span) => ({ start: time(new Date(start), zone), end: time(new Date(end), zone) });
  return {
    kind,
    note,
    zone,
    request: {
      kind: request.kind,
      wording: request.wording,
      people: request.people,
      named: request.named.map(span),
      open_within: request.open_within.map(span),
      length: request.length,
    },
    clashes: clashes.map(({ what, shows, unanswered, unverified, ...when }) => ({
      what,
      ...span(when),
      shows: showsAs(shows),
      unanswered,
      unverified,
    })),
    proposed: proposed === null ? null : span(proposed),
    free: free.map(span),
    free_for_all: free_for_all.map(span),
    unread,
    answer: answer === null ? null : shownAnswer(answer),
  };
}

/** The mark beside the shown item: it shows apart from its entry's line, which a filter or a scroll
 * may take from sight, so the item pane marks an unverified one itself (arrivals R-120). */
export function itemMarkOf(view: View): string {
  const entry = view.entries.find((each) => each.number === view.item);
  return entry?.concerns?.unverified ? "Unverified sender" : "";
}

export type Control = typeof OPEN_ITEM | "Show its prompt";

/** An entry's controls. None approves, sends or picks: that is done on the prompt (approvals R-143). */
export function controlsOf(entry: Entry): Control[] {
  const controls: Control[] = [];
  if (entry.concerns !== null) {
    controls.push(OPEN_ITEM);
  }
  if (entry.prompt !== null) {
    controls.push("Show its prompt");
  }
  return controls;
}

/** The count on the view bar, or null before the first list. */
export function countOf(view: View): number | null {
  return view.list === null ? null : view.entries.length;
}

/** The body /prepared/open is posted. It names the entry, not the item, so that the page cannot ask
 * for an item by its ID. */
export function openBody(entry: Entry): { number: number } {
  return { number: entry.number };
}

/** What "Open the item" shows: the item, or the message that says why it is not shown. /prepared/open
 * answers as /history/open does; the messages are this view's own, so that each names what he can do. */
export function openedBy(answer: Answer): Framed | { reason: string } | Restarted {
  if (refusedBySecret(answer)) {
    return { restarted: true };
  }
  const body = answer?.status === 200 && isObject(answer.body) ? answer.body : {};
  const framed = framedOf(body);
  if (framed !== null) {
    return framed;
  }
  // The chat cannot open what the edge refused either, so the message sends him nowhere else.
  if (isText(body.refused)) {
    return { reason: said("The item was refused", body.refused, "Nothing on this page can open it.") };
  }
  if (answer?.status === 200) {
    return { reason: notShowable("this item", ITEM_AFTER_MALFORMED) };
  }
  return { reason: requestUnread(answer) ?? said("The item could not be opened", edgeReason(answer), `Tap "${OPEN_ITEM}" to try again.`) };
}
