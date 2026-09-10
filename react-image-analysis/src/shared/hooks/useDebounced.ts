import { useEffect, useState } from 'react';

/**
 * Returns `value` delayed until it stops changing for `delay` ms. A burst of
 * rapid updates collapses to a single settled value — used to throttle
 * search-as-you-type so one request fires instead of one per keystroke.
 *
 * Pass `delay = 0` to settle on the next tick (e.g. clearing the field should
 * take effect immediately, not after the typing delay).
 */
export function useDebounced<T>(value: T, delay = 350): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setDebounced(value), delay);
    return () => clearTimeout(t); // a new keystroke cancels the pending settle
  }, [value, delay]);
  return debounced;
}
