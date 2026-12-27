// The dashboard's screen (Stevens project, docs/areas/dashboard/design/dashboard-screen.md). It calls
// only its edge, which serves it, and keeps no secret: the screen's cookie is HttpOnly.
//
// The terminal panel ("Order of steps" 2, "When a step fails"): /terminal takes the panel's size first,
// then keys and sizes, as JSON, and sends the session's screen as text. Its close code says why it
// closed, as edge_dashboard/terminal.py sets.
//
// The prompts ("Order of steps" 3 and 4): /prompts sends every open prompt as a numbered list at each
// change, and takes the number of the prompt shown in full, which is the
// dashboard's prompt in front of him (approvals R-136). The page sends that number, or none, naming the
// list, after every list and whenever it changes between lists, because the edge holds none from each
// change until the page has answered the new list. A
// tap posts to /answer, and its outcome takes the prompt's place until the list changes again or he
// picks one from the list. Each prompt in full is drawn from its view (promptview.ts; dashboard-prompts.md,
// "Order of steps" 3 and 4): its blocks in order and one control for each of the view's, a tap sending
// the control's choice where it has one; a field cut to five values has a control that shows it whole
// in place. A prompt the page cannot show is drawn from the view that says so, with "Refuse" alone.
// A request he gives in any chat, the panel's included, raises the number of requests the next list
// carries, and none of the prompts that list holds is shown in full until he picks it from the list.
// A greyed page tells the edge it shows none and closes /prompts, and its prompts and listen control
// are inert. Every
// value from a prompt is set as text, never as markup.
//
// The view bar and the two views ("The history view", "The contacts view"): "History" and "Contacts"
// each take the terminal panel's place, which is hidden and not closed, while the prompts and
// the listen control stay. Each view reads its answer again when it opens. Every value is set as text,
// and an item opened from the history goes into a sandboxed frame whose document frame.ts builds.
//
// The work pages (work-pages.md): "Prepared", "Lookups" and "Reports" take the panel's place in the same
// way. /prepared opens beside /terminal and /prompts and sends the whole list at each change, so the
// count on the view bar is current on every view; GET /reports is sent on load and each time the reports
// view opens, for the count of reports still new. No control here approves, sends or picks (approvals
// R-143): "Show its prompt" only shows the prompt, where he answers it. Every body goes into a sandboxed
// frame by frame.ts: a plain-text body with its places marked, an HTML body with its links listed
// outside the frame, each with "Open" where it opens. Each value from the edge in a line is an element
// of its own, isolated by page.css, so that a bidirectional control in one reorders no other.
//
// The settings view and the sign-in strip (dashboard-settings.md): "Settings" takes the panel's place
// as the work pages do, and reads GET /settings each time it opens, listed as settingsview.ts gives it.
// A tap on a sentence with a field, or on a named value, opens its control below it, as
// settingscontrols.ts gives it; light or dark's saves as soon as he picks a look, with no Save; a
// control left as it opened sends nothing, and clearing a destination
// has a control of its own. Saving posts the body it builds, and its answer is read there:
// the list is read again where it says so, and the line shows the "changed meanwhile" words or the
// reason; an answer that does not read it again sets the note on its line alone and closes no control
// (meta's review of 1149f5f). The secret's boxes stand in no form and its value box is a text box whose
// letters page.css hides, so that no password manager offers to save or fill its value; Save and Enter
// in either box post it. The boxes and Save are disabled while its request is out, its value box is
// emptied when the request ends, whether answered, refused or unanswered, and its value is set in no text (FR-47). The strip of sign-ins that need him, from signinsview.ts, is read on load and once a
// minute whatever view is shown, and stands above the prompts on every view; a renewal that does not
// finish leaves the line with signinsview.ts's fixed sentence, never the route's reason. A browser
// sign-in open can be tapped again, which the edge answers by starting it again; only the last tap's
// answer is read.
//
// The listen control ("Order of steps" 5): a tap posts to /listen, and the page shows under the control
// what the edge answers, as text, never as markup. Once a tap starts listening the control reads "Stop
// listening", whose tap stops listening and keeps his words unsent; the Send button beside it sends them
// (Aaron, 2026-12-24: "the send button needs to be separated from the listen and then stop listening
// button"). After a written stop his words stay in the prompt, where the voice key types a space rather
// than listening, so the next Listen tap writes nothing and says so (KEPT); the tap after it posts as usual.
// The page has no request box: he types in the terminal panel, whose chat's hook takes his words to the
// word matcher (dashboard CH-10).

import { FitAddon } from "./addon-fit.mjs";
import { KEPT, LISTEN, type Press, SEND, STOP_LISTENING, lineFor, listensAfter } from "./listen.js";
import { contactsOf, lineOf as contactLine, type Contact } from "./contacts.js";
import { remoteFrame, textDocument, type Framed, type Link } from "./frame.js";
import {
  added,
  controlsOf,
  failure,
  isObject,
  refusedBySecret,
  historyOf,
  historyPath,
  noneLine,
  partsOf as entryParts,
  olderBefore,
  rangeOf,
  openedBy,
  reversedBy,
  type Answer,
  type Entry,
  type History,
  type Range,
  type Restarted,
} from "./history.js";
import { keyHandler } from "./keys.js";
import * as controls from "./settingscontrols.js";
import * as settingsview from "./settingsview.js";
import * as signins from "./signinsview.js";
import * as lookups from "./lookups.js";
import {
  BODY_MALFORMED,
  hasText,
  isolated,
  oneParagraph,
  OPEN_ITEM,
  said,
  TRY_AGAIN,
} from "./messages.js";
import * as work from "./prepared.js";
import { inFull, isUnshowable, label, listOf, same, type Open } from "./prompts.js";
import { unshowableView, viewOf, type Block, type Control as PromptControl, type Line, type View as PromptView } from "./promptview.js";
import * as reports from "./reports.js";
import { Terminal } from "./xterm.mjs";

const ENDED = 4000;
const NOT_STARTED = 4001;
const TAKEN_OVER = 4002;

function element<T extends HTMLElement>(id: string, kind: new () => T): T {
  const found = document.getElementById(id);
  if (!(found instanceof kind)) {
    throw new Error(`the page has no ${id}`);
  }
  return found;
}

const panel = element("panel", HTMLElement);
const status = element("status", HTMLElement);
const statusLine = element("status-line", HTMLParagraphElement);
const again = element("again", HTMLButtonElement);
const outcomeLine = element("outcome", HTMLParagraphElement);
const promptsPane = element("prompts", HTMLElement);
const fullView = element("in-full", HTMLElement);
const listed = element("listed", HTMLUListElement);
const listening = element("listening", HTMLElement);
const listen = element("listen", HTMLButtonElement);
const sendButton = element("send", HTMLButtonElement);
const toldLine = element("told", HTMLParagraphElement);
const viewBar = element("views", HTMLElement);
const viewControls = {
  assistant: element("show-assistant", HTMLButtonElement),
  history: element("show-history", HTMLButtonElement),
  contacts: element("show-contacts", HTMLButtonElement),
  prepared: element("show-prepared", HTMLButtonElement),
  lookups: element("show-lookups", HTMLButtonElement),
  reports: element("show-reports", HTMLButtonElement),
  settings: element("show-settings", HTMLButtonElement),
};
const historyView = element("history", HTMLElement);
const historyTold = element("history-told", HTMLParagraphElement);
const historyRetry = element("history-retry", HTMLButtonElement);
const rangeForm = element("range", HTMLFormElement);
const rangeFrom = element("range-from", HTMLInputElement);
const rangeTo = element("range-to", HTMLInputElement);
const rangeClear = element("range-clear", HTMLButtonElement);
const rangeRefused = element("range-refused", HTMLParagraphElement);
const entryList = element("entries", HTMLUListElement);
const older = element("older", HTMLButtonElement);
const itemClose = element("item-close", HTMLButtonElement);
const contactsView = element("contacts", HTMLElement);
const readAgain = element("read-again", HTMLButtonElement);
const contactsTold = element("contacts-told", HTMLParagraphElement);
const contactList = element("contact-list", HTMLUListElement);
const preparedView = element("prepared", HTMLElement);
const preparedCount = element("prepared-count", HTMLElement);
const preparedKind = element("prepared-kind", HTMLSelectElement);
const preparedState = element("prepared-state", HTMLSelectElement);
const preparedTold = element("prepared-told", HTMLParagraphElement);
const preparedList = element("prepared-list", HTMLUListElement);
const preparedItemMark = element("prepared-item-mark", HTMLParagraphElement);
const preparedItemClose = element("prepared-item-close", HTMLButtonElement);
const lookupsView = element("lookups", HTMLElement);
const lookupForm = element("lookup", HTMLFormElement);
const lookupSubject = element("lookup-subject", HTMLInputElement);
const lookupAddress = element("lookup-address", HTMLInputElement);
const lookupFrom = element("lookup-from", HTMLInputElement);
const lookupTo = element("lookup-to", HTMLInputElement);
const lookupBy = element("lookup-by", HTMLSelectElement);
const lookupSpan = element("lookup-span", HTMLSelectElement);
const lookupCount = element("lookup-count", HTMLButtonElement);
const lookupTold = element("lookup-told", HTMLParagraphElement);
const lookupLines = element("lookup-lines", HTMLOListElement);
const reportsView = element("reports", HTMLElement);
const reportsCount = element("reports-count", HTMLElement);
const reportsTold = element("reports-told", HTMLParagraphElement);
const reportsRetry = element("reports-retry", HTMLButtonElement);
const reportList = element("report-list", HTMLUListElement);
const reportClose = element("report-close", HTMLButtonElement);
const settingsPane = element("settings", HTMLElement);
const settingsTold = element("settings-told", HTMLParagraphElement);
const settingsRetry = element("settings-retry", HTMLButtonElement);
const settingsList = element("settings-list", HTMLElement);
const secretName = element("secret-name", HTMLInputElement);
const secretValue = element("secret-value", HTMLInputElement);
const secretTold = element("secret-told", HTMLParagraphElement);
const signInsPane = element("signins", HTMLElement);
const signInLines = element("signin-lines", HTMLUListElement);

const terminal = new Terminal({ cursorBlink: true });
const fit = new FitAddon();
terminal.loadAddon(fit);
terminal.open(panel);

let socket: WebSocket | null = null;
/** Whether the open socket has had the panel's size, which must come before any keys. */
let sized = false;

function send(message: object): void {
  if (socket !== null && socket.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify(message));
  }
}

function sendKeys(keys: string): void {
  if (sized) {
    send({ keys });
  }
}

terminal.attachCustomKeyEventHandler(keyHandler(sendKeys));
terminal.onData(sendKeys);
/** In milliseconds: how long a size must stay unchanged before it is sent. Claude Code redraws at every
 * size it is sent, and other hosts wait this long (Stevens project,
 * `docs/research/2026-12-23-r1-86-embedded-claude-code/findings.md`, section 7, point 3). */
const RESIZE_SETTLES = 150;
let resizing: ReturnType<typeof setTimeout> | null = null;
terminal.onResize(({ rows, cols }) => {
  if (resizing !== null) {
    clearTimeout(resizing);
  }
  resizing = setTimeout(() => {
    resizing = null;
    if (sized) {
      send({ rows, columns: cols });
    }
  }, RESIZE_SETTLES);
});
// A hidden panel has no size to fit; it is fitted when it shows again.
new ResizeObserver(() => {
  if (!panel.hidden) {
    fit.fit();
  }
}).observe(panel);

function connect(): void {
  show(null);
  terminal.reset();
  fit.fit();
  sized = false;
  const opened = new WebSocket(`ws://${location.host}/terminal`);
  socket = opened;
  opened.onopen = () => {
    send({ rows: terminal.rows, columns: terminal.cols });
    sized = true;
    terminal.focus();
  };
  opened.onmessage = (event: MessageEvent) => {
    if (typeof event.data === "string") {
      terminal.write(event.data);
    }
  };
  opened.onclose = (event: CloseEvent) => {
    if (socket === opened) {
      socket = null;
      sized = false;
      // A session that ended listens no more, and keeps no words in a prompt.
      showListening(false);
      kept = false;
      closed(event);
    }
  };
}

function closed(event: CloseEvent): void {
  switch (event.code) {
    case ENDED: {
      // The exit code is the edge's text in a line of the page's words, so it is isolated. One without
      // text (`hasText`), by the label rule, counts as none, as an empty one does.
      const code = hasText(event.reason) ? ` with exit code ${isolated(event.reason)}` : "";
      show(`The session has ended${code}.`, true);
      break;
    }
    case NOT_STARTED:
      show("Claude Code could not be started. Why is in the assistant's log.", true);
      break;
    case TAKEN_OVER:
      gone("The screen was opened in another window, which now shows the session.");
      break;
    default:
      gone(RESTARTED);
  }
}

const RESTARTED =
  "The assistant was restarted or is not running. Open it again from the desktop shortcut.";

/** The line above the panel, or none; with the control that starts the session again. */
function show(line: string | null, startAgain = false): void {
  status.hidden = line === null;
  statusLine.textContent = line ?? "";
  again.hidden = !startAgain;
}

/** The timer that reads the sign-ins once a minute, which a greyed page stops. */
let signInsTimer: ReturnType<typeof setInterval> | undefined;

/** Greys the page: nothing on it works until it is opened again. */
function gone(line: string): void {
  document.body.classList.add("gone");
  // The prompts, the listen control, the views and their buttons leave the keyboard's reach too.
  viewBar.inert = true;
  historyView.inert = true;
  contactsView.inert = true;
  preparedView.inert = true;
  lookupsView.inert = true;
  reportsView.inert = true;
  settingsPane.inert = true;
  signInsPane.inert = true;
  promptsPane.inert = true;
  listening.inert = true;
  terminal.options.disableStdin = true;
  show(line);
  closePrompts();
  closePrepared();
  clearInterval(signInsTimer);
}

again.addEventListener("click", connect);
connect();

// The prompts.

let prompts: Open[] = [];
/** For each prompt, by number, the fields he asked to see whole, by their names as sent. */
const whole = new Map<number, Set<string>>();
/** The group prompts, by number, whose whole list he asked to see (many-items R-208). */
const wholeLists = new Set<number>();
/** The prompt he tapped in the list, kept in full while it is open. */
let tapped: number | null = null;
/** A tap's outcome, shown in place of the prompt while the list is still `list`. */
let outcome: { text: string; list: Open[] } | null = null;
/** The prompts he moved away from by a request in a chat, which only his tap in the list shows in full
 * again (approvals R-136). */
const left = new Set<number>();
/** The number of requests the last list carried; null before the first, which moves him away from
 * nothing, because a page just opened shows what it shows for the first time. */
let requestsSeen: number | null = null;
let promptsSocket: WebSocket | null = null;
/** The number of the last list received, which each report names. */
let listNumber = 0;
/** The number last sent as shown in full; undefined where the next render must send it. */
let sentShown: number | null | undefined;
/** The prompt last drawn in full, and when on the page's clock: its controls take no tap for
 * `TAP_DELAY_MS` after it was drawn, so that a prompt swapped in under his pointer is not approved
 * unread (security review of E7.4, finding 2). */
let drawn: { number: number | null; at: number } = { number: null, at: 0 };
/** As Firefox's security.dialog_enable_delay, its delay before a dialog's controls take a click. */
const TAP_DELAY_MS = 1000;

function time(when: Date): string {
  return when.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function made<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  text?: string,
  className?: string,
): HTMLElementTagNameMap[K] {
  const made = document.createElement(tag);
  if (text !== undefined) {
    made.textContent = text;
  }
  if (className !== undefined) {
    made.className = className;
  }
  return made;
}

/** A value from the edge set as the text of an element of its own, which page.css isolates (`.value`),
 * so that a bidirectional control in it reorders only itself. It is kept to one paragraph first,
 * because an isolate ends with its paragraph (UAX #9, X8), and a paragraph separator in the value would
 * end it early. Every edge value set as the text of a `.value` element goes through here. */
function valueSpan(value: string, className = "value"): HTMLSpanElement {
  return made("span", oneParagraph(value), className);
}

/** One value of a field, as its view gives it. */
function promptLineElement(line: Line): HTMLElement {
  const shown = made("dd");
  if (line.kind === "text") {
    // Set apart, each line marked as part of the Text, so that words of the content cannot pass for one
    // of the prompt's own lines.
    const text = made("div", undefined, "text");
    text.append(...line.lines.map((each) => made("div", each, "text-line")));
    shown.append(text);
  } else if (line.kind === "attachment") {
    // The name is the edge's, in an element of its own, so that it cannot reorder the size beside it.
    shown.append(valueSpan(line.name), made("span", ` (${line.size})`));
  } else {
    shown.append(valueSpan(line.text));
  }
  return shown;
}

/** One block of a prompt's view. `showWhole` shows the field whole, for a field block cut short, and
 * `showList` a group's whole list, for the block that stands in its place. */
function blockElement(block: Block, showWhole: () => void, showList: () => void): HTMLElement {
  switch (block.kind) {
    case "heading":
      return made("h2", block.text);
    case "field": {
      const field = made("dl");
      const name = made("dt");
      name.append(valueSpan(block.name));
      field.append(name, ...block.lines.map(promptLineElement));
      if (block.more > 0) {
        const more = made("dd");
        const control = made("button", `Show all ${block.lines.length + block.more}`, "whole");
        control.type = "button";
        control.addEventListener("click", showWhole);
        more.append(control);
        field.append(more);
      }
      return field;
    }
    case "heads_up": {
      const line = made("p", undefined, "heads-up");
      line.append(valueSpan(block.text));
      return line;
    }
    case "description": {
      const box = made("section", undefined, "text description");
      box.append(made("h3", block.heading), ...block.lines.map((each) => made("div", each, "text-line")));
      return box;
    }
    case "list": {
      const control = made("button", "Show the whole list", "whole-list");
      control.type = "button";
      control.addEventListener("click", showList);
      return control;
    }
    case "unshowable":
      return made("p", block.text, "unshowable");
  }
}

/** The prompt in full, drawn from its view and nothing else. */
function promptElement(prompt: Open): HTMLElement {
  const shown = made("article");
  if (isUnshowable(prompt)) {
    appendView(shown, prompt.number, unshowableView(), []);
    return shown;
  }
  const asked = whole.get(prompt.number) ?? new Set<string>();
  // A field block is made for each field, in order, so the field blocks name the fields as sent. A
  // group's folded lines are its last fields, so the blocks shown still name them in order.
  const view = viewOf(prompt, asked, wholeLists.has(prompt.number));
  appendView(shown, prompt.number, view, prompt.fields.map((each) => each.name));
  return shown;
}

/** Appends the view's blocks and one control for each of its controls. `fieldNames` are the prompt's
 * field names as sent, one for each field block in order, which the control that shows a field whole
 * adds to `whole`. */
function appendView(
  shown: HTMLElement,
  number: number,
  view: PromptView,
  fieldNames: readonly string[],
): void {
  let field = 0;
  for (const block of view.blocks) {
    const name = block.kind === "field" ? fieldNames[field++] : undefined;
    const showWhole = (): void => {
      if (name !== undefined) {
        whole.set(number, new Set([...(whole.get(number) ?? []), name]));
        render();
      }
    };
    const showList = (): void => {
      wholeLists.add(number);
      render();
    };
    shown.append(blockElement(block, showWhole, showList));
  }
  const controls = made("div", undefined, "controls");
  // No control is chosen in advance: none has the focus or a look of its own beyond its kind, and none
  // answers a key (approvals R-158).
  const buttons: HTMLButtonElement[] = [];
  for (const control of view.controls) {
    const button = made("button", control.label, control.approved ? "approve" : "refuse");
    button.type = "button";
    button.addEventListener("click", () => void tap(number, control, buttons));
    buttons.push(button);
  }
  controls.append(...buttons);
  shown.append(controls);
}

function render(): void {
  const full = inFull(prompts, tapped, outcome !== null, left);
  for (const number of whole.keys()) {
    if (!prompts.some((each) => each.number === number)) {
      whole.delete(number);
    }
  }
  for (const number of wholeLists) {
    if (!prompts.some((each) => each.number === number)) {
      wholeLists.delete(number);
    }
  }
  outcomeLine.hidden = outcome === null;
  outcomeLine.textContent = outcome?.text ?? "";
  const shownPrompt = prompts.find((each) => each.number === full);
  if (full !== drawn.number) {
    drawn = { number: full, at: performance.now() };
  }
  if (shownPrompt !== undefined) {
    fullView.replaceChildren(promptElement(shownPrompt));
  } else if (outcome === null) {
    const none =
      prompts.length === 0 ? "No prompt is waiting for your approval." : "Tap a prompt in the list to open it.";
    fullView.replaceChildren(made("p", none, "none"));
  } else {
    fullView.replaceChildren();
  }
  listed.replaceChildren(
    ...prompts
      .filter((each) => each.number !== full)
      .map((each) => {
        const pick = made("button", label(each, time));
        pick.type = "button";
        pick.addEventListener("click", () => {
          left.delete(each.number);
          tapped = each.number;
          outcome = null;
          render();
        });
        const item = made("li");
        item.append(pick);
        return item;
      }),
  );
  // A prompt the page cannot show, or a page he cannot see, holds nothing in front of him, so no typed
  // word approves it (approvals R-136, R-138; security review of E7.4, findings 1 and 3).
  const hidden = shownPrompt === undefined || isUnshowable(shownPrompt) || document.hidden;
  const report = hidden ? null : full;
  if (report !== sentShown && promptsSocket?.readyState === WebSocket.OPEN) {
    promptsSocket.send(JSON.stringify({ shown: report, list: listNumber }));
    sentShown = report;
  }
}

async function tap(number: number, control: PromptControl, controls: HTMLButtonElement[]): Promise<void> {
  if (number !== drawn.number || performance.now() - drawn.at < TAP_DELAY_MS) {
    return;
  }
  for (const each of controls) {
    each.disabled = true;
  }
  let text: string;
  let expected = prompts;
  try {
    const answer = await fetch("/answer", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(
        control.choice === null
          ? { prompt: number, approved: control.approved }
          : { prompt: number, approved: control.approved, choice: control.choice },
      ),
    });
    if (answer.status === 403) {
      // The edge refuses the page's cookie, Host or Origin: as for a restarted core.
      gone(RESTARTED);
      return;
    }
    const given: unknown = await answer.json();
    const done = typeof given === "object" && given !== null && "done" in given ? given.done : null;
    const reason = typeof given === "object" && given !== null && "reason" in given ? given.reason : null;
    if (done === "approved" || done === "refused") {
      text = `Prompt ${number} was ${done}.`;
      // The list that follows the answer lacks it, so the outcome stays until a later change.
      expected = prompts.filter((each) => each.number !== number);
    } else {
      text = typeof reason === "string" ? reason : TAP_LOST;
    }
  } catch {
    text = TAP_LOST;
  }
  tapped = null;
  outcome = { text, list: expected };
  render();
}

const TAP_LOST =
  "The tap may not have reached the assistant. Look at the prompts and at what you are told before you tap again.";

/** Tells the edge the page shows no prompt, and closes /prompts so that nothing later says otherwise.
 * The socket is let go first, so that its closing leaves the line above the panel as it is. */
function closePrompts(): void {
  const open = promptsSocket;
  promptsSocket = null;
  if (open?.readyState === WebSocket.OPEN) {
    open.send(JSON.stringify({ shown: null }));
  }
  open?.close();
}

function connectPrompts(): void {
  const opened = new WebSocket(`ws://${location.host}/prompts`);
  promptsSocket = opened;
  sentShown = undefined;
  opened.onmessage = (event: MessageEvent) => {
    const given = typeof event.data === "string" ? listOf(event.data) : null;
    if (given === null) {
      opened.close();
      return;
    }
    prompts = given.prompts;
    listNumber = given.list;
    if (requestsSeen !== null && given.requests > requestsSeen) {
      // He gave a request: none of the prompts open now is in front of him.
      for (const each of prompts) {
        left.add(each.number);
      }
      tapped = null;
    }
    requestsSeen = given.requests;
    if (outcome !== null && !same(outcome.list, prompts)) {
      outcome = null;
    }
    // Sent again even where it is unchanged.
    sentShown = undefined;
    render();
  };
  opened.onclose = (event: CloseEvent) => {
    if (promptsSocket === opened) {
      promptsSocket = null;
      gone(
        event.code === TAKEN_OVER
          ? "The screen was opened in another window, which now shows the session."
          : RESTARTED,
      );
    }
  };
}

render();
// A page shown again shows its prompt in full for the first time since it was hidden, so its controls
// take no tap for the delay from then (reviewer's medium on the E7.4 security fixes). A window that
// only gains focus was in view already, so focus does not restart it.
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) {
    drawn = { number: drawn.number, at: performance.now() };
  }
  render();
});
connectPrompts();

// The listen control.

/** Whether a tap's request has no answer yet, so that one press sends once. */
let listenWaiting = false;
/** Whether Claude Code listens, as far as the page's taps tell: the page sees nothing else of it. */
let listens = false;
/** Whether a written stop left his words in the prompt, where Claude Code's voice key types a space
 * rather than listening (voice-dictation.md, "send or clear the prompt first"). */
let kept = false;

function showListening(now: boolean): void {
  listens = now;
  listen.textContent = now ? STOP_LISTENING : LISTEN;
}

async function press(pressed: Press): Promise<void> {
  if (listenWaiting) {
    return;
  }
  if (pressed === "listen" && kept) {
    // One shown line is all the page can do: it cannot see him clear the prompt by typing.
    kept = false;
    toldLine.textContent = KEPT;
    return;
  }
  listenWaiting = true;
  // Emptied first, so that the same line is announced again when it comes back.
  toldLine.textContent = "";
  let given: unknown = null;
  try {
    const answer = await fetch("/listen", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(pressed === "listen" ? {} : { action: pressed }),
    });
    if (answer.status === 403) {
      gone(RESTARTED);
    } else if (answer.ok) {
      given = await answer.json();
    }
  } catch {
    // The request failed, or its answer could not be read.
  }
  const line = lineFor(given, pressed);
  toldLine.textContent = line;
  if (line === "" && pressed !== "listen") {
    // A written stop keeps his words in the prompt; a written Send empties it.
    kept = pressed === "stop";
  }
  // Enter sent stops any listening; a press not written changes nothing.
  showListening(pressed === "send" ? listens && line !== "" : listensAfter(listens, line));
  if (line === "") {
    // His words, and the answer to them once sent, appear in the panel, so it shows from any view.
    showView("assistant");
  }
  listenWaiting = false;
}

listen.addEventListener("click", () => void press(listens ? "stop" : "listen"));
sendButton.textContent = SEND;
sendButton.addEventListener("click", () => void press("send"));

// The view bar.

type View = keyof typeof viewControls;

/** Shows one view in the panel's place; the panel is hidden, not closed, behind the others. */
function showView(view: View): void {
  panel.hidden = view !== "assistant";
  historyView.hidden = view !== "history";
  contactsView.hidden = view !== "contacts";
  preparedView.hidden = view !== "prepared";
  lookupsView.hidden = view !== "lookups";
  reportsView.hidden = view !== "reports";
  settingsPane.hidden = view !== "settings";
  for (const [name, control] of Object.entries(viewControls)) {
    control.ariaCurrent = name === view ? "page" : null;
  }
  if (view === "assistant") {
    fit.fit();
    terminal.focus();
  }
}

/** A view's request and its answer, or null where the request failed. */
async function ask(path: string, body?: object): Promise<Answer> {
  try {
    const answer = await fetch(
      path,
      body === undefined
        ? undefined
        : { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) },
    );
    const given: unknown = await answer.json().catch(() => null);
    return { status: answer.status, body: given };
  } catch {
    return null;
  }
}

// What the views share: lines of values, a body's frame, the list of its links, and the item pane.

/** The time in a view's line or content: the date and the time of day, in the laptop's zone, or, for
 * a raised request's times, in the zone given, with the zone's short name, which also tells apart the
 * two hours of the same name when clocks go back. The fields are listed one by one there because
 * dateStyle and timeStyle take no timeZoneName. */
function longTime(when: Date, zone?: string): string {
  if (zone === undefined) {
    return when.toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  }
  return when.toLocaleString([], {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
    timeZone: zone,
    timeZoneName: "short",
  });
}

/** A line of a view: each part a value in an element of its own, which page.css isolates, so that a
 * bidirectional control in one value reorders none of the others. */
function lineElement<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  parts: readonly string[],
  className?: string,
): HTMLElementTagNameMap[K] {
  const line = made(tag, undefined, className);
  parts.forEach((part, at) => {
    if (at > 0) {
      line.append(made("span", " \u00b7 ", "separator"));
    }
    line.append(valueSpan(part));
  });
  return line;
}

/** A sandboxed frame, empty. The sandbox is set here, before any document or address, so that nothing
 * in the frame ever loads outside the sandbox. */
function sandboxed(title: string): HTMLIFrameElement {
  const frame = made("iframe");
  frame.setAttribute("sandbox", "");
  frame.title = title;
  return frame;
}

/** The list of an HTML body's links, as page text outside its frame (R-224), or null where it has
 * none. An address that opens has "Open", which opens it in a new window with no opener and no
 * referrer; nothing is fetched before that tap. */
function linksElement(links: readonly Link[]): HTMLElement | null {
  if (links.length === 0) {
    return null;
  }
  const list = made("ul", undefined, "links");
  for (const { shown, open } of links) {
    const item = made("li");
    item.append(valueSpan(shown, "value address"));
    if (open !== null) {
      const control = made("button", "Open");
      control.type = "button";
      control.addEventListener("click", () => {
        window.open(open, "_blank", "noopener,noreferrer");
      });
      item.append(control);
    }
    list.append(item);
  }
  const section = made("section", undefined, "links-in-item");
  section.ariaLabel = "Links in this item";
  section.append(made("h3", "Links in this item"), list);
  return section;
}

/** R-223's control: each address the body would load, as page text, and the button that reloads the
 * frame asking the edge to allow them. The edge serves the document behind its own policy either way,
 * so the tap allows only the addresses listed. The control goes once tapped. Null where the body loads
 * nothing remote. */
function remoteElement(remote: readonly string[], frame: HTMLIFrameElement, path: string): HTMLElement | null {
  if (remote.length === 0) {
    return null;
  }
  const list = made("ul", undefined, "remote");
  for (const address of remote) {
    const item = made("li");
    item.append(valueSpan(address, "value address"));
    list.append(item);
  }
  const section = made("section", undefined, "remote-in-item");
  section.ariaLabel = "Remote content in this item";
  const control = made("button", "Load these");
  control.type = "button";
  control.addEventListener("click", () => {
    frame.src = remoteFrame(path);
    section.hidden = true;
    section.replaceChildren();
  });
  section.append(made("h3", "Remote content in this item"), list, control);
  return section;
}

/** An HTML body as R-223's control where it loads anything remote, its frame on the edge's path for it
 * ("Showing a body"), and under the frame its links. */
function htmlShown({ title, frame: path, links, remote }: Framed): HTMLElement[] {
  const frame = sandboxed(title);
  frame.src = path;
  return [remoteElement(remote, frame, path), frame, linksElement(links)].filter((part) => part !== null);
}

/** A plain-text body as the line naming its places, and its frame. */
function textShown(body: work.ShownBody, title: string): HTMLElement[] {
  const shown: HTMLElement[] = [];
  if (body.line !== null) {
    shown.push(made("p", body.line, "places"));
  }
  // Each label is kept to one paragraph, so that the isolate textDocument sets it in holds to its end.
  const document = textDocument(body.body, body.places.map((place) => ({ ...place, label: oneParagraph(place.label) })));
  if (document === null) {
    shown.push(made("p", BODY_MALFORMED));
  } else {
    const frame = sandboxed(title);
    frame.srcdoc = document;
    shown.push(frame);
  }
  return shown;
}

/** A pane beside a list that shows one opened item or report, in its frame. */
interface Pane {
  readonly view: HTMLElement;
  readonly title: HTMLElement;
  readonly reason: HTMLParagraphElement;
  readonly frame: HTMLElement;
  /** Rises at each open or close, so that an earlier request's answer is dropped. */
  opening: number;
}

function paneOf(id: string): Pane {
  return {
    view: element(id, HTMLElement),
    title: element(`${id}-title`, HTMLElement),
    reason: element(`${id}-reason`, HTMLParagraphElement),
    frame: element(`${id}-frame`, HTMLElement),
    opening: 0,
  };
}

const itemPane = paneOf("item");
const preparedPane = paneOf("prepared-item");
const reportPane = paneOf("report");

function closePane(pane: Pane): void {
  pane.opening += 1;
  pane.view.hidden = true;
  pane.title.textContent = "";
  pane.reason.textContent = "";
  pane.frame.replaceChildren();
}

type Opened = Framed | { reason: string };

/** Opens `pane` on what posting `body` to `path` answers, read by `read`: the HTML body's frame, or the
 * reason it is not shown. Returns what was read, or null where the page greyed or a later open
 * or close came first. */
async function openPane(
  pane: Pane,
  path: string,
  body: object,
  read: (answer: Answer) => Opened | Restarted,
  opening: string,
): Promise<Opened | null> {
  closePane(pane);
  const mine = pane.opening;
  pane.view.hidden = false;
  pane.reason.textContent = opening;
  const given = read(await ask(path, body));
  if ("restarted" in given) {
    gone(RESTARTED);
    return null;
  }
  if (mine !== pane.opening) {
    return null;
  }
  if ("reason" in given) {
    pane.reason.textContent = given.reason;
    return given;
  }
  pane.reason.textContent = "";
  pane.title.textContent = given.title;
  pane.frame.replaceChildren(...htmlShown(given));
  return given;
}

/** A count on the view bar: none before it is known, and none at nought. */
function showCount(shown: HTMLElement, count: number | null): void {
  shown.textContent = count === null || count === 0 ? "" : String(count);
}

// The history view.

let past: History = { entries: [], more: false };
/** The range of dates in force: the one last shown, whatever the inputs hold since. */
let range: Range = {};
/** What a tap on "Reverse" said, by the number of the entry tapped. */
const notes = new Map<number, string>();
/** The entries whose reversal has no answer yet, so that one press sends once. */
const reversing = new Set<number>();
/** Rises at each reading from the first page, so that an earlier request's answer is dropped. */
let reading = 0;
/** What the last reading that failed asked before; the control beside its line repeats it. */
let failedBefore: number | undefined;

/** Reads the first page, or the one before the entry numbered `before` and adds it below. */
async function readHistory(before?: number): Promise<void> {
  const mine = before === undefined ? ++reading : reading;
  older.disabled = true;
  historyRetry.hidden = true;
  historyTold.textContent = "Reading the history\u2026";
  const given = historyOf(await ask(historyPath(range, before)));
  if ("restarted" in given) {
    gone(RESTARTED);
    return;
  }
  if (mine !== reading) {
    return;
  }
  older.disabled = false;
  if ("failed" in given) {
    failedBefore = before;
    historyTold.textContent = given.failed;
    historyRetry.hidden = false;
    return;
  }
  past = before === undefined ? given.history : added(past, given.history);
  renderHistory();
}

function renderHistory(): void {
  // A note whose entry the pages read again no longer reach is said above the list.
  const elsewhere = [...notes]
    .filter(([number]) => !past.entries.some((each) => each.number === number))
    .map(([, line]) => line);
  if (past.entries.length === 0) {
    elsewhere.push(noneLine(range));
  }
  historyTold.textContent = elsewhere.join(" ");
  entryList.replaceChildren(...past.entries.map(entryElement));
  older.hidden = olderBefore(past) === null;
}

/** Reads the history from the newest entry within `wanted`, with none of the entries shown before. */
function showRange(wanted: Range): void {
  range = wanted;
  past = { entries: [], more: false };
  renderHistory();
  void readHistory();
}


/** Marks the To date and says why, or takes both away where `line` is empty. */
function refuseRange(line: string): void {
  rangeTo.ariaInvalid = line === "" ? null : "true";
  rangeRefused.textContent = line;
}

/** Empties both dates, which also drops a date only partly typed, and any refusal. */
function emptyRange(): void {
  rangeForm.reset();
  refuseRange("");
}

function entryElement(entry: Entry): HTMLElement {
  const item = made("li");
  item.append(lineElement("p", entryParts(entry, longTime)));
  for (const name of controlsOf(entry)) {
    const control = made("button", name);
    control.type = "button";
    if (name === "Reverse") {
      control.disabled = reversing.has(entry.number);
      control.addEventListener("click", () => void reverse(entry.number, control));
    } else {
      control.addEventListener("click", () => void openItem(entry.number));
    }
    item.append(control);
  }
  const note = notes.get(entry.number);
  if (note !== undefined) {
    item.append(made("p", note, "note"));
  }
  return item;
}

async function reverse(number: number, control: HTMLButtonElement): Promise<void> {
  if (reversing.has(number)) {
    return;
  }
  reversing.add(number);
  control.disabled = true;
  const given = reversedBy(await ask("/history/reverse", { number }));
  reversing.delete(number);
  if ("restarted" in given) {
    gone(RESTARTED);
    return;
  }
  notes.set(number, given.line);
  renderHistory();
  await readHistory();
}

function closeItem(): void {
  closePane(itemPane);
}

async function openItem(number: number): Promise<void> {
  await openPane(itemPane, "/history/open", { number }, openedBy, "Opening the item\u2026");
}

// The contacts view.

let contactsReading = 0;

async function readContacts(): Promise<void> {
  const mine = ++contactsReading;
  // No list from an earlier reading stays: it could show a contact he has since changed.
  contactList.replaceChildren();
  contactsTold.textContent = "Reading your contacts\u2026";
  const given = contactsOf(await ask("/contacts"));
  if ("restarted" in given) {
    gone(RESTARTED);
    return;
  }
  if (mine !== contactsReading) {
    return;
  }
  if ("failed" in given) {
    contactsTold.textContent = given.failed;
    return;
  }
  contactsTold.textContent = given.contacts.length === 0 ? "You have no contacts." : "";
  contactList.replaceChildren(...given.contacts.map(contactElement));
}

function contactElement(contact: Contact): HTMLElement {
  const line = made("button", contactLine(contact));
  line.type = "button";
  line.ariaExpanded = "false";
  const details = made("dl");
  for (const [field, value] of contact.details) {
    details.append(made("dt", field), made("dd", value));
  }
  const shown = contact.details.length === 0 ? made("p", "No other details are stored.") : details;
  shown.hidden = true;
  line.addEventListener("click", () => {
    shown.hidden = !shown.hidden;
    line.ariaExpanded = String(!shown.hidden);
  });
  const item = made("li");
  item.append(line, shown);
  return item;
}

viewControls.assistant.addEventListener("click", () => showView("assistant"));
viewControls.history.addEventListener("click", () => {
  showView("history");
  notes.clear();
  closeItem();
  emptyRange();
  showRange({});
});
rangeForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const given = rangeOf(rangeFrom.value, rangeTo.value);
  if ("refused" in given) {
    refuseRange(given.refused);
    return;
  }
  refuseRange("");
  showRange(given.range);
});
rangeClear.addEventListener("click", () => {
  emptyRange();
  showRange({});
});
viewControls.contacts.addEventListener("click", () => {
  showView("contacts");
  void readContacts();
});
older.addEventListener("click", () => {
  const before = olderBefore(past);
  if (before !== null) {
    void readHistory(before);
  }
});
historyRetry.addEventListener("click", () => void readHistory(failedBefore));
itemClose.addEventListener("click", closeItem);
readAgain.addEventListener("click", () => void readContacts());

// The prepared-work view.

let prepared: work.View = work.EMPTY;
let preparedFilter: work.Filter = { kind: null, state: null };
let preparedSocket: WebSocket | null = null;

function connectPrepared(): void {
  const opened = new WebSocket(`ws://${location.host}/prepared`);
  preparedSocket = opened;
  opened.onmessage = (event: MessageEvent) => {
    if (typeof event.data === "string") {
      prepared = work.received(prepared, event.data);
      renderPrepared();
    }
  };
  opened.onclose = (event: CloseEvent) => {
    if (preparedSocket === opened) {
      preparedSocket = null;
      gone(
        event.code === TAKEN_OVER
          ? "The screen was opened in another window, which now shows the session."
          : RESTARTED,
      );
    }
  };
}

/** Closes /prepared, let go first so that its closing leaves the line above the panel as it is. */
function closePrepared(): void {
  const open = preparedSocket;
  preparedSocket = null;
  open?.close();
}

/** A filter's choices: one for every value, then each value by its shown name, `chosen` selected. */
function fillChoices(select: HTMLSelectElement, every: string, values: readonly string[], chosen: string | null): void {
  const option = (value: string, text: string) => {
    const choice = made("option", text);
    choice.value = value;
    return choice;
  };
  select.replaceChildren(option("", every), ...values.map((value) => option(value, work.shownName(value))));
  select.value = chosen ?? "";
}

function renderPrepared(): void {
  showCount(preparedCount, work.countOf(prepared));
  const { kinds, states } = work.choicesOf(prepared.entries, preparedFilter);
  fillChoices(preparedKind, "Every kind", kinds, preparedFilter.kind);
  fillChoices(preparedState, "Every state", states, preparedFilter.state);
  const shown = work.filtered(prepared.entries, preparedFilter);
  const lines = [prepared.failed, prepared.closed];
  if (prepared.list === null) {
    lines.push(prepared.failed === null ? "Reading the prepared work\u2026" : null);
  } else if (prepared.entries.length === 0) {
    lines.push("Nothing is prepared.");
  } else if (shown.length === 0) {
    lines.push("No prepared work has this kind and state. Choose another in the filters.");
  }
  // Each line here is the page's own or written by said, which isolates the edge's reason in it, so
  // joining them lets no value from the edge reorder another line.
  preparedTold.textContent = lines.filter((line) => line !== null).join(" ");
  preparedList.replaceChildren(...shown.map(preparedElement));
  preparedItemMark.textContent = work.itemMarkOf(prepared);
  // The item pane belongs to the entry it was opened for, and closes once the view holds none.
  if (prepared.item === null && !preparedPane.view.hidden) {
    closePane(preparedPane);
  }
}

/** What "Show its prompt" says where the prompt is not in the page's list of prompts. /prepared and
 * /prompts are separate sockets, so the entry may name a prompt whose list has not reached the page
 * yet, as well as one answered or closed; the line says each, and where a prompt waiting for him shows. */
const PROMPT_GONE =
  "That prompt is not open on this page: it was answered or closed, or has not reached the page yet. " +
  "A prompt waiting for you shows in the prompts list.";

function preparedElement(entry: work.Entry): HTMLElement {
  const item = made("li");
  const open = prepared.open === entry.number;
  const line = lineElement("button", work.partsOf(entry, longTime), "line");
  line.type = "button";
  line.ariaExpanded = String(open);
  line.addEventListener("click", () => {
    // Opening another entry closes the item of the one before (work.tapped); shutting this one keeps it.
    prepared = open ? work.shut(prepared) : work.tapped(prepared, entry.number);
    renderPrepared();
  });
  item.append(line);
  if (!open) {
    return item;
  }
  const content = made("div", undefined, "content");
  content.append(...contentElements(work.contentOf(entry, longTime)));
  item.append(content);
  /** The line that says the prompt is not open on the page: one, however often he taps, hidden again
   * when a later tap does show the prompt. */
  const promptGone = made("p", PROMPT_GONE, "note");
  promptGone.hidden = true;
  for (const name of work.controlsOf(entry)) {
    const control = made("button", name);
    control.type = "button";
    control.addEventListener("click", () => {
      if (name === OPEN_ITEM) {
        prepared = work.itemOpened(prepared, entry.number);
        renderPrepared();
        void openPane(preparedPane, "/prepared/open", work.openBody(entry), work.openedBy, "Opening the item\u2026");
      } else if (entry.prompt !== null) {
        promptGone.hidden = showPrompt(entry.prompt);
      }
    });
    item.append(control);
  }
  if (entry.prompt !== null) {
    item.append(promptGone);
  }
  return item;
}

/** Shows the prompt numbered `number` in full, as a tap on it in the list does, or returns false where
 * it is not in the page's list of prompts. Answering it is done there (approvals R-143). */
function showPrompt(number: number): boolean {
  if (!prompts.some((each) => each.number === number)) {
    return false;
  }
  left.delete(number);
  tapped = number;
  outcome = null;
  render();
  return true;
}

/** A list of fields, each with its values, every value set as text in its own element. */
function fieldsElement(rows: readonly (readonly [string, readonly string[]])[]): HTMLElement {
  const fields = made("dl");
  for (const [name, values] of rows) {
    fields.append(made("dt", name), ...values.map((value) => made("dd", value)));
  }
  return fields;
}

function noteElements(note: string | null): HTMLElement[] {
  return note === null ? [] : [made("p", note, "note")];
}

/** A list of spans of time, or the line for none. */
function spansElement(lines: readonly (readonly string[])[], none: string): HTMLElement {
  if (lines.length === 0) {
    return made("p", none);
  }
  const list = made("ul");
  list.append(...lines.map((parts) => lineElement("li", parts)));
  return list;
}

/** A raised request as the view shows it. */
type ShownRequest = Extract<work.ShownContent, { kind: "scheduling_request" }>;

const spanText = ({ start, end }: { start: string; end: string }) => `${start} \u2013 ${end}`;

/** A raised request's content ("The prepared-work view", step 3): the request, each clash, the proposed
 * time, his free times apart from those that take in others' schedules, and the answer. */
function requestElements(content: ShownRequest): HTMLElement[] {
  const { zone, request, clashes, proposed, free, free_for_all, unread, answer } = content;
  const rows: [string, readonly string[]][] = [
    ["Time zone", [zone]],
    ["Request", [work.shownName(request.kind)]],
    ["Asked", [request.wording]],
  ];
  if (request.people.length > 0) {
    rows.push(["People", request.people]);
  }
  if (request.named.length > 0) {
    rows.push(["Times named", request.named.map(spanText)]);
  }
  if (request.open_within.length > 0) {
    rows.push(["Open within", request.open_within.map(spanText)]);
  }
  if (request.length !== null) {
    rows.push(["Length", [`${request.length} minute${request.length === 1 ? "" : "s"}`]]);
  }
  // No time is proposed for a request that named its own, nor where none is left to propose, and only
  // the first is said to have named its time.
  const namedOnly = request.named.length > 0 && request.open_within.length === 0;
  const none = namedOnly ? "The request named its time, so no other time is proposed." : "No time is proposed.";
  rows.push(["Proposed time", [proposed === null ? none : spanText(proposed)]]);
  const elements = [
    ...noteElements(content.note),
    fieldsElement(rows),
    made("h3", "Clashes"),
    spansElement(
      clashes.map((clash) =>
        [
          clash.what,
          spanText(clash),
          clash.shows,
          clash.unanswered ? "unanswered request" : "",
          clash.unverified ? "unverified sender" : "",
        ].filter((part) => part !== ""),
      ),
      "Nothing else is at that time.",
    ),
    made("h3", "Free times"),
    spansElement(
      free.map((each) => [spanText(each)]),
      "No free time is listed.",
    ),
    made("h3", "Free times including others' schedules"),
    spansElement(
      free_for_all.map((each) => [spanText(each)]),
      "No time is listed.",
    ),
  ];
  if (unread.length > 0) {
    elements.push(fieldsElement([["Schedule not read", unread]]));
  }
  if (answer === null) {
    elements.push(made("p", "The request expects no answer."));
  } else {
    const name = answer.kind === "response" ? `The response: ${work.shownName(answer.as)}` : "The reply";
    elements.push(made("h3", name), ...textShown(answer, name));
  }
  return elements;
}

/** What an open entry shows ("The prepared-work view", step 3). */
function contentElements(content: work.ShownContent): HTMLElement[] {
  switch (content.kind) {
    case "unknown":
      return [made("p", content.line)];
    case "draft": {
      const rows: [string, readonly string[]][] = [["To", content.to]];
      if (content.cc.length > 0) {
        rows.push(["Cc", content.cc]);
      }
      if (content.bcc.length > 0) {
        rows.push(["Bcc", content.bcc]);
      }
      rows.push(["Subject", [content.subject]]);
      return [fieldsElement(rows), ...textShown(content.body, "The draft's body")];
    }
    case "suggestion":
      return [
        ...noteElements(content.note),
        fieldsElement([["Prepared from", [content.from]]]),
        ...content.responses.flatMap((response, at) => [
          made("h3", `Response ${at + 1}`),
          ...textShown(response, `Response ${at + 1}`),
        ]),
      ];
    case "scheduling_request":
      return requestElements(content);
  }
}

function filterChanged(): void {
  preparedFilter = {
    kind: preparedKind.value === "" ? null : preparedKind.value,
    state: preparedState.value === "" ? null : preparedState.value,
  };
  renderPrepared();
}

// The lookups view.

const SPANS: readonly lookups.Form["span"][] = ["", "day", "week", "month", "quarter", "year"];

/** The form's values as its inputs hold them. */
function lookupValues(): lookups.Form {
  const kinds = Array.from(lookupForm.querySelectorAll<HTMLInputElement>('input[name="kind"]:checked'), (each) => each.value);
  return {
    kinds,
    subject: lookupSubject.value,
    address: lookupAddress.value,
    from: lookupFrom.value,
    to: lookupTo.value,
    by: lookupBy.value === "kind" ? "kind" : "",
    span: SPANS.find((each) => each === lookupSpan.value) ?? "",
  };
}

/** Rises at each lookup or count, so that an earlier request's answer is dropped. */
let lookingUp = 0;

/** Sends a lookup or a count and shows its answer under the form, which keeps what he entered. */
async function lookUp(sent: lookups.Sent): Promise<void> {
  // Raised on a refusal too, so that the answer of a lookup still out cannot replace the refusal.
  const mine = ++lookingUp;
  lookupLines.replaceChildren();
  if ("refused" in sent) {
    lookupTold.textContent = sent.refused;
    return;
  }
  lookupTold.textContent = sent.path === "/lookups" ? "Looking up\u2026" : "Counting\u2026";
  const shown = lookups.shownBy(await ask(sent.path, sent.body), sent.path);
  if ("restarted" in shown) {
    gone(RESTARTED);
    return;
  }
  if (mine !== lookingUp) {
    return;
  }
  if ("reason" in shown) {
    lookupTold.textContent = shown.reason;
    return;
  }
  lookupTold.textContent = "";
  lookupLines.replaceChildren(...shown.lines.map((line) => made("li", line)));
}

// The reports view.

let reportsHeld: readonly reports.Report[] = [];
/** Rises at each reading, so that an earlier request's answer is dropped. */
let reportsReading = 0;
/** Whether a reading is out, its answer not yet come. */
let reportsOut = false;
/** Each report shown while a reading is out, by its ID, with what its open showed. The reading may have
 * been read by the edge before the open, so it may still hold the report as new; each is applied to
 * the list the reading brings, so that the mark and the count stay as the open left them (step 2),
 * while the reading's new reports and its failure are still shown (steps 1 and 3). */
const shownWhileOut = new Map<reports.Report["id"], ReturnType<typeof reports.openedBy>>();
/** Whether the last reading failed. Its line, the empty list and "Try again" stay until a reading
 * succeeds, so an open answered since changes the held list and the count, and nothing shown. */
let reportsFailed = false;

async function readReports(): Promise<void> {
  const mine = ++reportsReading;
  reportsOut = true;
  reportsRetry.hidden = true;
  reportsTold.textContent = "Reading the reports\u2026";
  const given = reports.reportsOf(await ask("/reports"));
  if ("restarted" in given) {
    gone(RESTARTED);
    return;
  }
  if (mine !== reportsReading) {
    return;
  }
  reportsOut = false;
  const shownSince = [...shownWhileOut];
  shownWhileOut.clear();
  if ("failed" in given) {
    reportsFailed = true;
    reportsTold.textContent = given.failed;
    reportsRetry.hidden = false;
    reportList.replaceChildren();
    return;
  }
  reportsFailed = false;
  reportsHeld = shownSince.reduce((list, [id, shown]) => reports.afterOpen(list, id, shown), given.reports);
  renderReports();
}

function renderReports(): void {
  showCount(reportsCount, reports.newCount(reportsHeld));
  reportsTold.textContent = reportsHeld.length === 0 ? "No reports yet." : "";
  reportList.replaceChildren(
    ...reportsHeld.map((report) => {
      const line = lineElement("button", reports.partsOf(report, longTime), "line");
      line.type = "button";
      line.addEventListener("click", () => void openReport(report.id));
      const item = made("li");
      item.append(line);
      return item;
    }),
  );
}

async function openReport(id: reports.Report["id"]): Promise<void> {
  const shown = await openPane(reportPane, "/reports/open", reports.openRequest(id), reports.openedBy, "Opening the report\u2026");
  if (shown !== null) {
    if ("frame" in shown && reportsOut) {
      // A reading still out may have been read before this open and hold the report as new, so the open
      // is recorded and applied to that reading's list when it comes.
      shownWhileOut.set(id, shown);
    }
    reportsHeld = reports.afterOpen(reportsHeld, id, shown);
    if (reportsFailed) {
      // The failure stays shown until a reading succeeds; the count still follows the open (step 2).
      showCount(reportsCount, reports.newCount(reportsHeld));
    } else {
      // A reading still out keeps its line, which only its answer replaces (step 1).
      const told = reportsTold.textContent;
      renderReports();
      if (reportsOut) {
        reportsTold.textContent = told;
      }
    }
  }
}

viewControls.prepared.addEventListener("click", () => {
  showView("prepared");
  // The item pane closes when the view opens, as the history's and the reports' do.
  prepared = work.itemClosed(prepared);
  renderPrepared();
});
preparedKind.addEventListener("change", filterChanged);
preparedState.addEventListener("change", filterChanged);
preparedItemClose.addEventListener("click", () => {
  prepared = work.itemClosed(prepared);
  closePane(preparedPane);
});
viewControls.lookups.addEventListener("click", () => showView("lookups"));
lookupForm.addEventListener("submit", (event) => {
  event.preventDefault();
  void lookUp(lookups.lookupRequest(lookupValues()));
});
lookupCount.addEventListener("click", () => void lookUp(lookups.countRequest(lookupValues())));
viewControls.reports.addEventListener("click", () => {
  showView("reports");
  closePane(reportPane);
  void readReports();
});
reportsRetry.textContent = TRY_AGAIN;
reportsRetry.addEventListener("click", () => void readReports());
reportClose.addEventListener("click", () => closePane(reportPane));

renderPrepared();
connectPrepared();
void readReports();

// The settings view.

/** The last reading's answer, kept for the named values' current values; null while none is shown. */
let settingsHeld: settingsview.SettingsAnswer | null = null;
/** Rises at each reading, so that an earlier request's answer is dropped. */
let settingsReading = 0;
/** Rises each time the view opens, so that a change's answer from an earlier opening sets no note. */
let settingsOpening = 0;
/** What a line shows under it after its change's answer, by its control's key: the "changed meanwhile"
 * words or the reason. Kept across a reading, so that the line shows it once the list is read again. */
const settingNotes = new Map<string, string>();
/** The controls whose change has no answer yet, by key, so that one save sends once. */
const changing = new Set<string>();
/** The place under each line or control that holds its note, by key, as the list now drawn has it, so
 * that an answer that does not read the list again sets the note on its line alone. */
const noteSlots = new Map<string, HTMLElement>();

const settingKey = ({ setting, part, field }: settingsview.Control): string =>
  JSON.stringify(["setting", setting, part, field]);
const namedKey = (id: string): string => JSON.stringify(["named", id]);

const isTexts = (given: unknown): given is string[] =>
  Array.isArray(given) && given.every((each) => typeof each === "string");
const isTextOrNull = (given: unknown): boolean => given === null || typeof given === "string";
const isKept = (each: unknown): each is Record<string, unknown> =>
  isObject(each) && typeof each.id === "string" && Number.isInteger(each.version);
const isLine = (each: unknown): boolean =>
  isObject(each) && typeof each.text === "string" && isTextOrNull(each.part) && isTextOrNull(each.field) && isTexts(each.marks);

/** Whether a 200 answer of GET /settings has the form "Data" gives, in every value the view reads. */
function isSettingsAnswer(given: unknown): given is settingsview.SettingsAnswer {
  return (
    isObject(given) &&
    Array.isArray(given.settings) &&
    given.settings.every(
      (each) => isKept(each) && typeof each.approves_ahead === "boolean" && Array.isArray(each.lines) && each.lines.every(isLine),
    ) &&
    Array.isArray(given.named) &&
    given.named.every(
      (each) =>
        isKept(each) &&
        (["string", "number", "boolean"].includes(typeof each.value) || each.value === null || isTexts(each.value)) &&
        (each.name === undefined || typeof each.name === "string") &&
        (each.shown === undefined || typeof each.shown === "string") &&
        isTexts(each.marks),
    ) &&
    Array.isArray(given.preferences) &&
    given.preferences.every((each) => isObject(each) && typeof each.text === "string") &&
    (given.changes === undefined || typeof given.changes === "boolean") &&
    (given.named_changes === undefined || isTexts(given.named_changes))
  );
}

/** Shows the look the settings hold: light where light or dark is "light", dark otherwise, as the page
 * opens before it reads them (dashboard CH-12; page.css). */
function showLook(answer: settingsview.SettingsAnswer): void {
  const held = answer.named.find((each) => each.id === controls.LOOK_ID)?.value;
  if (held === "light") {
    document.documentElement.dataset.look = "light";
  } else {
    delete document.documentElement.dataset.look;
  }
}

/** Reads the settings once at load for the look alone; an answer that cannot be read leaves it dark. */
async function readLook(): Promise<void> {
  const answer = await ask("/settings");
  if (answer?.status === 200 && isSettingsAnswer(answer.body)) {
    showLook(answer.body);
  }
}
void readLook();

async function readSettings(): Promise<void> {
  const mine = ++settingsReading;
  settingsRetry.hidden = true;
  settingsTold.textContent = "Reading your settings\u2026";
  const answer = await ask("/settings");
  if (refusedBySecret(answer)) {
    gone(RESTARTED);
    return;
  }
  if (mine !== settingsReading) {
    return;
  }
  if (answer?.status === 200 && isSettingsAnswer(answer.body)) {
    settingsHeld = answer.body;
    settingsTold.textContent = "";
    showLook(answer.body);
    renderSettings();
    return;
  }
  // "The settings cannot be read": no list from an earlier reading stays, and the control repeats it. A
  // 200 answer out of form gets the same line, so that its words match the "Try again" shown with it.
  settingsHeld = null;
  settingsList.replaceChildren();
  settingsTold.textContent = failure("Your settings could not be read", answer, `Tap "${TRY_AGAIN}" to ask for them once more.`);
  settingsRetry.hidden = false;
}

function renderSettings(): void {
  if (settingsHeld === null) {
    settingsList.replaceChildren();
    return;
  }
  const held = settingsHeld;
  const shown = settingsview.settingsViewOf(held);
  noteSlots.clear();
  // In 0.1.0 the edge serves no change, so the view opens with the one line telling him how to make one.
  const listed: HTMLElement[] = shown.hint === null ? [] : [made("p", shown.hint, "hint")];
  for (const group of shown.groups) {
    const settings = made("ul", undefined, "settings");
    settings.append(...group.settings.map(settingElement));
    listed.push(made("h2", group.heading), settings);
  }
  if (shown.named.length > 0) {
    const named = made("ul", undefined, "named");
    named.append(...shown.named.map((each, at) => namedElement(each, held.named[at]?.value ?? null)));
    listed.push(made("h2", settingsview.NAMED_HEADING), named);
  }
  if (shown.preferences.length > 0) {
    const preferences = made("ul", undefined, "preferences");
    preferences.append(
      ...shown.preferences.map(({ text, mark }) => {
        const item = made("li");
        item.append(valueSpan(text), made("span", mark, "mark"));
        return item;
      }),
    );
    listed.push(made("h2", settingsview.PREFERENCES_HEADING), preferences);
  }
  settingsList.replaceChildren(...listed);
}

/** The place for the note under a line or a control, holding the note its last change left, if any. */
function noteElement(key: string): HTMLElement[] {
  const slot = made("div", undefined, "note-slot");
  noteSlots.set(key, slot);
  showNote(key);
  return [slot];
}

/** Sets the note `key`'s last change left in its place, or empties the place where it left none. */
function showNote(key: string): void {
  const note = settingNotes.get(key);
  noteSlots.get(key)?.replaceChildren(...(note === undefined ? [] : [made("p", note, "note")]));
}

/** A control's place under the line that opens it: the form a tap opens, or none. */
function opener(item: HTMLElement, open: () => HTMLFormElement): () => void {
  let form: HTMLFormElement | null = null;
  return () => {
    if (form !== null) {
      form.remove();
      form = null;
      return;
    }
    form = open();
    item.append(form);
  };
}

function settingElement(setting: settingsview.SettingView): HTMLElement {
  const item = made("li", undefined, "setting");
  const lines = made("ul", undefined, "lines");
  for (const line of setting.lines) {
    const shown = made("li");
    const kind = line.control === null ? null : controls.controlOf(line.control.field);
    const words = valueSpan(line.text);
    const marks = line.marks.map((mark) => valueSpan(mark, "mark"));
    if (line.control !== null && kind !== null) {
      const control = line.control;
      const tap = made("button", undefined, "line-text");
      tap.type = "button";
      tap.append(words);
      tap.addEventListener("click", opener(shown, () => fieldForm(control, kind)));
      shown.append(tap, ...marks);
    } else {
      shown.append(words, ...marks);
    }
    if (line.removePart !== null) {
      const removal = line.removePart;
      const remove = made("button", "Remove this part");
      remove.type = "button";
      remove.addEventListener("click", () => void sendChange(settingKey(removal), "/settings/change", controls.changeBody(removal, null)));
      shown.append(remove, ...noteElement(settingKey(removal)));
    }
    if (line.control !== null) {
      shown.append(...noteElement(settingKey(line.control)));
    }
    lines.append(shown);
  }
  item.append(lines);
  // No "Add a part" control shows yet: the edge refuses every part added ("a part cannot be added here
  // yet") until lane-d's `Sentence.field` lands, and a control that always fails would mislead him.
  return item;
}

/** The blank first option a choice opens on, which cannot be sent. */
const CHOOSE = "Choose\u2026";

/** A select of a closed set's choices, opening on a blank first option, so that a Save without a
 * choice sends nothing; a choice's value is its place, the blank's is empty. */
function choiceSelect(choices: readonly controls.Choice[], label: string): HTMLSelectElement {
  const select = made("select");
  select.ariaLabel = label;
  const blank = made("option", CHOOSE);
  blank.value = "";
  select.append(blank);
  select.value = "";
  choices.forEach((choice, at) => {
    const option = made("option", choice.label);
    option.value = String(at);
    select.append(option);
  });
  return select;
}

/** The chosen choice's value, or undefined while the blank option is chosen. */
const chosen = (choices: readonly controls.Choice[], select: HTMLSelectElement): controls.Choice["value"] | undefined =>
  select.value === "" ? undefined : choices[Number(select.value)]?.value;

/** A form with a "Save" control, which gives `value()` to `save` when submitted; where `ready` says no
 * value is chosen yet, Save sends nothing. */
function savingForm(
  fields: readonly HTMLElement[],
  value: () => unknown,
  save: (value: unknown) => void,
  ready: () => boolean = () => true,
): HTMLFormElement {
  const form = made("form", undefined, "control");
  const submit = made("button", "Save");
  submit.type = "submit";
  form.append(...fields, submit);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (ready()) {
      save(value());
    }
  });
  return form;
}

/** The control a sentence's field opens (step 2), as settingscontrols.ts gives its kind. */
function fieldForm(control: settingsview.Control, kind: Exclude<controls.FieldControl, null>): HTMLFormElement {
  const save = (value: unknown): void =>
    void sendChange(settingKey(control), "/settings/change", controls.changeBody(control, value));
  switch (kind.kind) {
    case "choice": {
      const select = choiceSelect(kind.choices, "Choose");
      return savingForm([select], () => chosen(kind.choices, select), save, () => select.value !== "");
    }
    case "box": {
      // The box opens empty, so Save or Enter sends only words he typed; clearing has its own control.
      const box = made("input");
      box.type = "text";
      box.ariaLabel = "Destination";
      const clear = made("button", "Clear the destination");
      clear.type = "button";
      clear.addEventListener("click", () => save(null));
      return savingForm([box, clear], () => controls.destinationValue(box.value), save, () => controls.destinationValue(box.value) !== null);
    }
    case "start": {
      const select = choiceSelect(kind.choices, "How it starts");
      const box = made("textarea");
      const boxFor = (): void => {
        const which = kind.box[String(chosen(kind.choices, select))];
        box.hidden = which === undefined;
        box.ariaLabel = which === "times" ? "The times, one to a line" : "The happening";
      };
      select.addEventListener("change", boxFor);
      boxFor();
      return savingForm(
        [select, box],
        () => controls.startValue(String(chosen(kind.choices, select)), box.value),
        save,
        () => select.value !== "" && controls.startReady(String(chosen(kind.choices, select)), box.value),
      );
    }
  }
}

function namedElement(named: settingsview.NamedView, current: settingsview.Named["value"]): HTMLElement {
  const item = made("li");
  const kind = controls.namedControlOf(current, named.control?.id);
  const control = named.control;
  const line = lineElement(kind === null || control === null ? "p" : "button", [named.name, named.value], "line-text");
  if (line instanceof HTMLButtonElement && kind !== null && control !== null) {
    line.type = "button";
    line.addEventListener("click", opener(item, () => namedForm(control, current, kind)));
  }
  const notes = control === null ? [] : noteElement(namedKey(control.id));
  item.append(line, ...named.marks.map((mark) => valueSpan(mark, "mark")), ...notes);
  return item;
}

/** The control a named value opens (step 5), by the type of its current value. */
function namedForm(
  control: NonNullable<settingsview.NamedView["control"]>,
  current: settingsview.Named["value"],
  kind: Exclude<controls.NamedControl, null>,
): HTMLFormElement {
  const save = (entered: unknown): void =>
    void sendChange(namedKey(control.id), "/settings/named", controls.namedBody(control, controls.namedValueOf(current, entered)));
  /** A control opens on the current value, so one left as it opened, or set back to it, sends nothing. */
  const changed = (entered: () => unknown) => (): boolean => !controls.namedUnchanged(current, entered());
  if (kind.kind === "choice") {
    const select = choiceSelect(kind.choices, "Choose");
    const entered = (): unknown => chosen(kind.choices, select);
    const ready = (): boolean => select.value !== "" && changed(entered)();
    if (kind.atOnce === true) {
      // Light or dark is saved as soon as he picks it, with no Save (run 3); the look is the one
      // the reading after the change gives.
      const form = made("form", undefined, "control");
      form.append(select);
      form.addEventListener("submit", (event) => event.preventDefault());
      select.addEventListener("change", () => {
        if (ready()) {
          save(entered());
        }
      });
      return form;
    }
    return savingForm([select], entered, save, ready);
  }
  if (kind.kind === "lines") {
    const box = made("textarea");
    box.ariaLabel = "One to a line";
    box.value = Array.isArray(current) ? current.join("\n") : "";
    return savingForm([box], () => box.value, save, changed(() => box.value));
  }
  const box = made("input");
  box.type = kind.kind === "number" ? "number" : "text";
  box.ariaLabel = "Value";
  box.value = current === null ? "" : String(current);
  return savingForm([box], () => box.value, save, changed(() => box.value));
}

/** Posts a change and acts on its answer as settingscontrols.ts reads it (steps 3 to 5). */
async function sendChange(key: string, path: string, body: object): Promise<void> {
  if (changing.has(key)) {
    return;
  }
  changing.add(key);
  settingNotes.delete(key);
  const openedAt = settingsOpening;
  const answer = await ask(path, body);
  changing.delete(key);
  if (refusedBySecret(answer)) {
    gone(RESTARTED);
    return;
  }
  if (openedAt !== settingsOpening) {
    // No note from an earlier opening stays (step 1); the opening's own reading shows what now stands.
    return;
  }
  const read: controls.Answer =
    answer === null ? { kind: "error", reason: null, readAgain: false } : controls.answerOf(answer.status, answer.body);
  if (read.kind === "changed") {
    settingNotes.set(key, read.words);
  } else if (read.kind === "refused" || read.kind === "failed") {
    settingNotes.set(key, read.reason);
  } else if (read.kind === "error") {
    settingNotes.set(key, said("The change was not saved", read.reason, "Try it again."));
  }
  if (read.readAgain) {
    // The setting's version moved, so every open control is stale: the list read again closes them.
    void readSettings();
  } else {
    // Nothing moved: the note goes on this line alone, and every open control keeps what he typed.
    showNote(key);
  }
}

viewControls.settings.addEventListener("click", () => {
  showView("settings");
  // No list or note from an earlier opening stays (step 1).
  settingsOpening += 1;
  settingsHeld = null;
  settingNotes.clear();
  renderSettings();
  void readSettings();
});
settingsRetry.textContent = TRY_AGAIN;
settingsRetry.addEventListener("click", () => void readSettings());

// Storing a secret (step 8). Its value is set in no text, and is emptied once the request ends.

let secretOut = false;
const secretSave = element("secret-save", HTMLButtonElement);

/** Disables the secret's boxes and Save while its request is out, so that nothing typed meanwhile is
 * wiped and no Save is dropped without a word (meta's review of 1149f5f, fault 4). */
function secretShut(shut: boolean): void {
  for (const each of [secretName, secretValue, secretSave]) {
    each.disabled = shut;
  }
}

async function storeSecret(): Promise<void> {
  if (secretOut) {
    return;
  }
  const body = controls.secretBody(secretName.value, secretValue.value);
  if ("refused" in body) {
    secretTold.textContent = body.refused;
    return;
  }
  secretOut = true;
  secretShut(true);
  secretTold.textContent = "";
  const answer = await ask("/secrets", body);
  secretValue.value = "";
  secretOut = false;
  secretShut(false);
  if (refusedBySecret(answer)) {
    gone(RESTARTED);
    return;
  }
  const read: controls.Answer =
    answer === null ? { kind: "error", reason: null, readAgain: false } : controls.answerOf(answer.status, answer.body);
  if (read.kind === "stored") {
    secretTold.textContent = "Saved";
  } else if (read.kind === "refused" || read.kind === "failed") {
    secretTold.textContent = read.reason;
  } else {
    secretTold.textContent = said("The secret was not stored", read.kind === "error" ? read.reason : null, "Try again.");
  }
}

// No form holds the boxes and the value box is no password box, so that no password manager reads a
// sign-in in them and offers to save the value; Save and Enter in either box post as a form would.
secretSave.addEventListener("click", () => void storeSecret());
for (const box of [secretName, secretValue]) {
  box.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.isComposing) {
      event.preventDefault();
      void storeSecret();
    }
  });
}

// The sign-ins that need him (steps 6 and 7).

let signInsHeld: signins.SignInsAnswer = { needs_him: [] };
/** The sign-ins whose renewal is out. */
const opening = new Set<string>();
/** The sign-ins whose last renewal did not finish. */
const notFinished = new Set<string>();
/** The number of each sign-in's last tap, so that the answer of a renewal tapped again is dropped. */
const taps = new Map<string, number>();
/** Rises at each reading, so that an earlier request's answer is dropped. */
let signInsReading = 0;

function isSignInsAnswer(given: unknown): given is signins.SignInsAnswer {
  return (
    isObject(given) &&
    Array.isArray(given.needs_him) &&
    given.needs_him.every((each) => isObject(each) && typeof each.sign_in === "string" && typeof each.message === "string")
  );
}

/** Reads the sign-ins; an answer that cannot be read leaves the strip as it was, since a mark
 * stays until its sign-in is renewed. */
async function readSignIns(): Promise<void> {
  const mine = ++signInsReading;
  const answer = await ask("/signins");
  if (refusedBySecret(answer)) {
    gone(RESTARTED);
    return;
  }
  if (mine !== signInsReading || answer?.status !== 200 || !isSignInsAnswer(answer.body)) {
    return;
  }
  signInsHeld = answer.body;
  // A line gone takes its sentence with it: a later mark of the same sign-in is a new line.
  const listed = new Set<string>(signInsHeld.needs_him.map((each) => each.sign_in));
  [...notFinished].filter((each) => !listed.has(each)).forEach((each) => notFinished.delete(each));
  renderSignIns();
}

function renderSignIns(): void {
  const lines = signins.signInLinesOf(signInsHeld, opening);
  signInsPane.hidden = lines.length === 0;
  signInLines.replaceChildren(
    ...lines.map((line) => {
      const item = made("li");
      const control = made("button", line.label);
      control.type = "button";
      control.disabled = !line.tappable;
      control.addEventListener("click", () => void renew(line.signIn));
      item.append(made("p", oneParagraph(line.message), "value"), control);
      if (line.open !== null) {
        item.append(made("p", line.open, "note"));
      } else if (notFinished.has(line.signIn)) {
        item.append(made("p", signins.SIGN_IN_NOT_FINISHED, "note"));
      }
      return item;
    }),
  );
}

async function renew(signIn: signins.SignIn): Promise<void> {
  if (opening.has(signIn) && !signins.startsAgainWhileOpen(signIn)) {
    return;
  }
  const tap = (taps.get(signIn) ?? 0) + 1;
  taps.set(signIn, tap);
  opening.add(signIn);
  notFinished.delete(signIn);
  renderSignIns();
  const answer = await ask("/signins/renew", { sign_in: signIn });
  if (taps.get(signIn) !== tap) {
    // Tapped again meanwhile: the edge stopped this renewal for the later one, whose answer counts.
    return;
  }
  opening.delete(signIn);
  if (refusedBySecret(answer)) {
    gone(RESTARTED);
    return;
  }
  const read = answer === null ? null : controls.answerOf(answer.status, answer.body);
  if (read?.kind === "done") {
    // The route removed the mark: the line goes now, so that a second tap cannot open a second
    // sign-in before the list read again comes.
    signInsHeld = { needs_him: signInsHeld.needs_him.filter((each) => each.sign_in !== signIn) };
    renderSignIns();
    void readSignIns();
    return;
  }
  // The route's reason goes to the log alone ("When a step fails").
  notFinished.add(signIn);
  renderSignIns();
}

void readSignIns();
signInsTimer = setInterval(() => void readSignIns(), 60_000);
