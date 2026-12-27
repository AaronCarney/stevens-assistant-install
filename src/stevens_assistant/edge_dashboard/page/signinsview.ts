// The lines of the sign-ins that need him, as plain values the page maps to elements (Stevens
// project, docs/areas/dashboard/design/dashboard-settings.md, "Data", "Order of steps" 6 and 7 and
// "When a step fails"; assistant R-245, R-246). Apart from page.ts, so that Node can test it. Every
// text is one the page sets as text, never as markup (dashboard R-223, R-224).

/** A sign-in the product uses on his account (`m365.signins`' `SignIn`). */
export type SignIn = "mgraphctl" | "softeria" | "broker";

/** What `GET /signins` gives: each sign-in that needs him, with R-245's message for it, written by
 * `core` (`m365.signins`' `SignIns.message`) so that the page holds no copy of its words. */
export interface SignInsAnswer {
  readonly needs_him: readonly { readonly sign_in: SignIn; readonly message: string }[];
}

export interface SignInLine {
  readonly signIn: SignIn;
  /** R-245's message, naming the sign-in and what he does to renew it. */
  readonly message: string;
  /** The control's label. */
  readonly label: string;
  /** Whether a tap on the control posts `/signins/renew`: not while the broker's window is open,
   * which ends its renewal when he closes it; a browser sign-in open can be tapped again, because
   * its program cannot tell that he closed the page, and the edge then starts it again. */
  readonly tappable: boolean;
  /** Where the sign-in is open while it runs, or null where it is not being opened. */
  readonly open: string | null;
}

export const SIGN_IN_AGAIN = "Sign in again";
export const OPEN_IN_BROWSER = "Open in your browser: finish signing in there.";
export const OPEN_ON_WINDOWS = "Open on Windows: finish signing in in the window Windows shows.";
/** The fixed sentence under a line whose renewal failed or whose window he closed ("When a step
 * fails"). The route's own reason goes to the log alone: it is not written for him and may hold paths
 * or account details. */
export const SIGN_IN_NOT_FINISHED = "The sign-in did not finish. Work that needs it still waits.";

/** Whether a tap starts the sign-in again while it is open: a browser sign-in's, not the broker's. */
export function startsAgainWhileOpen(signIn: string): boolean {
  return signIn !== "broker";
}

/** The line of each sign-in in the answer, in its order; `opening` holds those being renewed. */
export function signInLinesOf(answer: SignInsAnswer, opening: ReadonlySet<string>): SignInLine[] {
  return answer.needs_him.map(({ sign_in: signIn, message }) => {
    const isOpen = opening.has(signIn);
    return {
      signIn,
      message,
      label: SIGN_IN_AGAIN,
      tappable: !isOpen || startsAgainWhileOpen(signIn),
      open: isOpen ? (signIn === "broker" ? OPEN_ON_WINDOWS : OPEN_IN_BROWSER) : null,
    };
  });
}
