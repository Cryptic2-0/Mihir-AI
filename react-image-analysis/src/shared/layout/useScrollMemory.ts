import { useEffect, useRef, type RefObject } from 'react';
import { useLocation, useNavigationType } from 'react-router-dom';

const STORE_KEY = 'console.scroll';
const MAX_ENTRIES = 50;
const RETRY_MS = 50;
const GIVE_UP_MS = 1500;

function readStore(): Record<string, number> {
  try {
    return JSON.parse(window.sessionStorage.getItem(STORE_KEY) || '{}') || {};
  } catch {
    return {};
  }
}

function writeStore(map: Record<string, number>) {
  try {
    const keys = Object.keys(map);
    const kept = keys.slice(Math.max(keys.length - MAX_ENTRIES, 0));
    window.sessionStorage.setItem(STORE_KEY, JSON.stringify(Object.fromEntries(kept.map((k) => [k, map[k]]))));
  } catch {
    /* storage blocked or full: the in-memory copy still covers Back */
  }
}

/**
 * Where the console's scrolling panel was, per history entry, put back on Back.
 *
 * The console scrolls its `<main>`, not the window, and the app uses a plain
 * BrowserRouter, so neither the browser's own scroll restoration nor React
 * Router's `ScrollRestoration` ever applies: Back used to land at the top of a
 * long list.
 *
 * Every scroll is noted against the entry it happened on, in memory and (for a
 * reload) in sessionStorage. Back restores it, waiting up to 1.5 s for a list
 * that is still loading to be tall enough. A new page starts at the top; a
 * change of the query alone (opening a row, paging) leaves the scroll where it is.
 */
export function useScrollMemory(ref: RefObject<HTMLElement | null>) {
  const location = useLocation();
  const navigation = useNavigationType();
  const keyRef = useRef(location.key);
  keyRef.current = location.key;
  const memory = useRef<Record<string, number>>(readStore());
  const lastPath = useRef(location.pathname);
  const lastKey = useRef(location.key);

  useEffect(() => {
    const node = ref.current;
    if (!node) return undefined;
    let pending: ReturnType<typeof setTimeout> | null = null;
    const onScroll = () => {
      memory.current[keyRef.current] = node.scrollTop;
      if (pending) return;
      pending = setTimeout(() => {
        pending = null;
        writeStore(memory.current);
      }, 100);
    };
    node.addEventListener('scroll', onScroll, { passive: true });
    return () => {
      node.removeEventListener('scroll', onScroll);
      if (pending) clearTimeout(pending);
    };
  }, [ref]);

  useEffect(() => {
    const node = ref.current;
    const samePage = lastPath.current === location.pathname;
    const leftKey = lastKey.current;
    lastPath.current = location.pathname;
    lastKey.current = location.key;
    if (!node) return undefined;
    if (navigation === 'REPLACE' && samePage) {
      // Opening a row or paging replaces the entry, and the router gives the
      // replacement a new key: carry the position over, or Back to it finds none.
      memory.current[location.key] = memory.current[leftKey] ?? node.scrollTop;
      return undefined;
    }
    if (navigation !== 'POP') {
      if (!samePage) node.scrollTop = 0;
      return undefined;
    }
    const saved = memory.current[location.key];
    if (saved === undefined) {
      // Nothing noted for this entry: its top, not wherever the page left was.
      if (!samePage) node.scrollTop = 0;
      return undefined;
    }
    const started = Date.now();
    let timer: ReturnType<typeof setTimeout> | null = null;
    const attempt = () => {
      const room = node.scrollHeight - node.clientHeight;
      if (room >= saved || Date.now() - started >= GIVE_UP_MS) {
        node.scrollTop = Math.min(saved, Math.max(room, 0));
        return;
      }
      timer = setTimeout(attempt, RETRY_MS);
    };
    attempt();
    return () => {
      if (timer) clearTimeout(timer);
    };
  }, [ref, location.key, location.pathname, navigation]);
}
