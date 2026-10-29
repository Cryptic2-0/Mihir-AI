import { useCallback, useEffect, useRef } from "react";
import { useSearchParams } from "react-router-dom";
import { useSearchWriter } from "./searchWriter.js";

/**
 * Which row an overlay has open, kept in the URL (`?open=<id>`) so Back from
 * another screen, a reload and a shared link all reopen it.
 *
 * Written with `replace`, never a new history entry: opening a row, stepping
 * through twenty with the arrow keys and closing the overlay are one place on
 * the screen, and Back leaves the screen rather than replaying every row. Every
 * other param is left as it was; an empty id removes the param.
 */
export function useOpenParam(name = "open") {
  const [params] = useSearchParams();
  const write = useSearchWriter();
  const id = params.get(name) || "";
  // Stable, and always written against the query as it stands now -- see
  // `searchWriter.js`. Callers keep it in `useCallback(..., [])` handlers.
  const setId = useCallback(
    (next) =>
      write((query) => {
        if (next) query.set(name, String(next));
        else query.delete(name);
      }, { replace: true }),
    [name, write],
  );
  return [id, setId];
}

/**
 * Close an open row the loaded page does not hold -- a stale bookmark, or a row
 * since removed -- once the page has loaded, so the overlay is not left waiting
 * for a row that will never arrive. Asks once per id.
 */
export function useDropMissingOpen(id, ids, ready, setId) {
  const asked = useRef("");
  const present = Boolean(id) && ids.includes(id);
  useEffect(() => {
    if (!ready || !id || present || asked.current === id) return;
    asked.current = id;
    setId("");
  }, [id, present, ready, setId]);
}
