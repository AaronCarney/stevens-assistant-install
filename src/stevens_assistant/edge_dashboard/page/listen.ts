// The listen control's logic (Stevens project, docs/areas/dashboard/design/dashboard-screen.md,
// "Order of steps" 5 and "When a step fails"; voice.md): the line the page shows under the control for
// each of the edge's answers to /listen, and the controls' labels. Send is a button apart from Listen and
// Stop listening (Aaron, 2026-12-24: "the send button needs to be separated from the listen and then stop
// listening button"). The dashboard has no request box (dashboard CH-10).
// Apart from page.ts, so that Node can test it.

/** A press of Listen, Stop listening or Send, as /listen's `action` names it ("listen" sends `{}`). */
export type Press = "listen" | "stop" | "send";

const LOST: Record<Press, string> = {
  listen: "Listening did not start. Press Listen to try again.",
  stop: "Listening did not stop. Press Stop listening to try again.",
  send: "Your words were not sent. Press Send to try again.",
};

/** The line under the controls for the edge's answer to `press`, "" for none; null stands for a request
 * that failed or was refused. */
export function lineFor(answer: unknown, press: Press = "listen"): string {
  const given = typeof answer === "object" && answer !== null ? answer : {};
  const done = "done" in given ? given.done : null;
  const told = "told" in given && typeof given.told === "string" ? given.told : null;
  if (done === "sent") {
    return "";
  }
  if (done === "not_sent" && told !== null) {
    return told;
  }
  return LOST[press];
}

/** The control's label while Claude Code is not listening. */
export const LISTEN = "Listen";
/** Its label while Claude Code listens: the press edits the prompt, which stops listening and keeps his
 * words unsent (Claude Code's voice-dictation.md, "dictation stopped: the prompt changed"). */
export const STOP_LISTENING = "Stop listening";
/** The Send button's label: Enter, which sends what the prompt holds and stops any listening. */
export const SEND = "Send";
/** The line for the first Listen tap after a stop, which writes nothing: while the prompt holds his words,
 * Claude Code's voice key types a space rather than listening (voice-dictation.md, "send or clear the
 * prompt first"). */
export const KEPT =
  "Your words are kept in the panel. Press Send to send them. To speak again, send them or clear them first, then press Listen.";

/** Whether Claude Code listens after a press, from whether it listened before the press and the line
 * for the edge's answer, "" where the edge wrote the voice key. A key not written changes nothing. */
export function listensAfter(listened: boolean, line: string): boolean {
  return line === "" ? !listened : listened;
}
