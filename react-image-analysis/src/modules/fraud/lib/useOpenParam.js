import { useCallback, useEffect, useRef } from "react";
import { useSearchParams } from "react-router-dom";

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
  const [params, setParams] = useSearchParams();
  const id = params.get(name) || "";
  const setId = useCallback(
    (next) =>
      setParams(
        (current) => {
          const query = new URLSearchParams(current);
          if (next) query.set(name, String(next));
          else query.delete(name);
          return query;
        },
        { replace: true },
      ),
    [name, setParams],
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
