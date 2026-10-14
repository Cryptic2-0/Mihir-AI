import { useEffect, useState } from "react";

/**
 * How long a load runs before its skeleton is drawn.
 *
 * A warm screen answers in about 50 ms, and a skeleton drawn for 50 ms is a
 * flicker, not a help. So nothing is drawn for a fast load -- the rows simply
 * appear -- and the skeleton is kept for the slow ones: the first open after a
 * restart, or a database having a bad minute.
 */
export const SKELETON_AFTER_MS = 200;

/** Whether a load that has run for `elapsedMs` should show its loading state. */
export function showAfter(loading, elapsedMs, ms = SKELETON_AFTER_MS) {
  return Boolean(loading) && elapsedMs >= ms;
}

/**
 * `true` once `loading` has stayed true for `ms`, and `false` the moment it is
 * not -- so a load that finishes inside the grace period never shows anything.
 */
export function useDelayed(loading, ms = SKELETON_AFTER_MS) {
  const [shown, setShown] = useState(false);
  useEffect(() => {
    if (!loading) {
      setShown(false);
      return undefined;
    }
    const timer = window.setTimeout(() => setShown(true), ms);
    return () => window.clearTimeout(timer);
  }, [loading, ms]);
  return Boolean(loading) && shown;
}
