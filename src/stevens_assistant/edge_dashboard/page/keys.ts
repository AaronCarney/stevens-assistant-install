// The panel's key handler (Stevens project, docs/areas/dashboard/design/dashboard-edge.md, "Keys in the
// panel"). xterm.js sends the same "\r" for Shift+Enter as for Enter, which submits Claude Code's line;
// ESC and Enter starts a new line instead. xterm.js turns Ctrl+V into the control character ^V and
// cancels the keydown, so the browser never pastes; refused here, Ctrl+V is the browser's paste, which
// xterm.js's paste handler sends on.

/** The parts of a KeyboardEvent the handler reads. */
export interface Key {
  readonly type: string;
  readonly key: string;
  readonly shiftKey: boolean;
  readonly ctrlKey: boolean;
  readonly altKey: boolean;
  readonly metaKey: boolean;
}

/** For xterm.js's attachCustomKeyEventHandler: false keeps xterm.js from handling the event, and leaves
 * it to the browser. Shift+Enter is sent once, on keydown, and refused for every event type, because
 * refusing keydown alone lets "\r" through on keypress. Ctrl+V is refused and sends nothing. */
export function keyHandler(send: (keys: string) => void): (event: Key) => boolean {
  return (event) => {
    const paste =
      event.key.toLowerCase() === "v" && event.ctrlKey && !event.shiftKey && !event.altKey && !event.metaKey;
    if (paste) {
      return false;
    }
    const shiftEnter =
      event.key === "Enter" && event.shiftKey && !event.ctrlKey && !event.altKey && !event.metaKey;
    if (!shiftEnter) {
      return true;
    }
    if (event.type === "keydown") {
      send("\x1b\r");
    }
    return false;
  };
}
