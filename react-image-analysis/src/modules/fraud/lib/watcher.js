/**
 * What the two auto-watch switches share: the Stage rules screen's buttons and
 * the light in the console's sidebar.
 *
 * Both start the watcher, so both must start it under the same numbers — the
 * rules last saved in the Stage rules dialog, kept in this browser. And each has
 * to hear when the other flipped it: the sidebar light is always on screen, so a
 * session started from the Stage rules screen that left it dark for a poll
 * interval would be the light saying the opposite of the button beside it.
 */

/**
 * The most one watching session may spend, start to stop, in dollars. The server
 * enforces it — each upload runs under what is left, and the watcher stops itself
 * once nothing is — and refuses anything past the maximum.
 */
export const SESSION_USD_DEFAULT = 5;
export const SESSION_USD_MAX = 999;

/** The limit the next start would run under: the saved rule, else the server's. */
export function sessionLimit(rules, status) {
  const value = Number(rules?.max_session_usd ?? status?.max_session_usd ?? SESSION_USD_DEFAULT);
  return Number.isFinite(value) && value > 0 ? value : SESSION_USD_DEFAULT;
}

/** Where the last numbers typed are kept, so the dialog opens on them again. */
const KEPT = "fraud.watcher.rules";

/** Fired on `window` with the new status as `detail` whenever a switch learns one. */
export const WATCHER_EVENT = "fraud:watcher";

export function keptWatcherRules() {
  try {
    const held = window.localStorage.getItem(KEPT);
    return held ? JSON.parse(held) : null;
  } catch {
    // A browser that refuses storage is not a reason to refuse the buttons.
    return null;
  }
}

export function keepWatcherRules(rules) {
  try {
    window.localStorage.setItem(KEPT, JSON.stringify(rules));
  } catch {
    /* as above */
  }
}

export function announceWatcher(status) {
  window.dispatchEvent(new CustomEvent(WATCHER_EVENT, { detail: status }));
}

/** Calls `onStatus` with each status another switch announces; returns the unsubscribe. */
export function onWatcherAnnounced(onStatus) {
  const listen = (event) => onStatus(event.detail);
  window.addEventListener(WATCHER_EVENT, listen);
  return () => window.removeEventListener(WATCHER_EVENT, listen);
}
