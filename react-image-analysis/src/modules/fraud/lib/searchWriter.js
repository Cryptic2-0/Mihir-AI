import { useCallback } from "react";
import { useSearchParams } from "react-router-dom";

// The query as it stands now, shared by every caller of `useSearchWriter`.
//
// React Router 7's own setter is rebuilt on every URL change and applies its
// update to the query of the render it came from. A callback memoised once kept
// the first render's setter for good, so opening a row wrote that old query and
// path back -- dropping the person History had open and the tab Verdict was on
// (review of 2026-10-29). And two writes in one click each started from the same
// render's query, so the second undid the first.
//
// So: refreshed on every render, advanced on every write, and read by a writer
// whose identity never changes.
const latest = { params: new URLSearchParams(), setParams: null };

/**
 * A stable `write(update, options)` for the query. `update` gets a copy of the
 * query as it stands -- including writes made earlier in the same event -- and
 * edits it in place or returns a new one. `options` go to the router
 * (`{ replace: true }` for writes that are not a new Back step).
 */
export function useSearchWriter() {
  const [params, setParams] = useSearchParams();
  latest.params = params;
  latest.setParams = setParams;
  return useCallback((update, options) => {
    const query = new URLSearchParams(latest.params);
    const next = update(query) || query;
    latest.params = next;
    latest.setParams?.(next, options);
  }, []);
}
