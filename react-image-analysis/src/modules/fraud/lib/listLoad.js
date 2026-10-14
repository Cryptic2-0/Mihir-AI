import { useEffect, useRef } from "react";

/**
 * How long to wait before running a list's load: nothing the first time, and
 * `delay` after that.
 *
 * The lists used to wait 250 ms before EVERY load, including the first, so a
 * screen opened by a click sat empty for a quarter of a second before it even
 * asked. The wait exists for typing -- the dealer and search boxes change the
 * load on every keystroke -- and typing only ever comes after the first load.
 */
export function waitBeforeLoad(loadedBefore, delay = 250) {
  return loadedBefore ? delay : 0;
}

/**
 * Run `load(signal)` when it or `revision` changes: at once the first time,
 * debounced by `delay` afterwards. The previous request is aborted when a newer
 * one replaces it, as each page did on its own before.
 */
export function useListLoad(load, revision, delay = 250) {
  const loadedBefore = useRef(false);
  useEffect(() => {
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      loadedBefore.current = true;
      load(controller.signal);
    }, waitBeforeLoad(loadedBefore.current, delay));
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [load, revision, delay]);
}
