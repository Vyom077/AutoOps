/**
 * Tiny pub/sub so the API client (plain module) can tell the React tree "a request got 401".
 * Providers registers the handler: it marks the session as signed out and redirects to /login.
 */
let handler: (() => void) | null = null;
let last = 0;

export function setUnauthorizedHandler(fn: (() => void) | null) {
  handler = fn;
}

export function notifyUnauthorized() {
  // many requests fail at once when a session expires; react once
  const t = Date.now();
  if (t - last < 1500) return;
  last = t;
  handler?.();
}

/** Only same-origin absolute paths are valid post-login targets (no open redirects). */
export function safeNext(next: string | null | undefined): string {
  if (!next || !next.startsWith("/") || next.startsWith("//") || next.startsWith("/\\") || next.startsWith("/login")) return "/";
  return next;
}

/** A deliberate sign-out should land on a bare /login, without a "come back to" target. */
let deliberate = false;
export function markDeliberateLogout() {
  deliberate = true;
}
export function consumeDeliberateLogout() {
  const d = deliberate;
  deliberate = false;
  return d;
}
