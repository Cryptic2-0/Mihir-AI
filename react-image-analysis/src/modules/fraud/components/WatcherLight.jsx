/**
 * Auto watch, as a light in the console's sidebar that is also its switch.
 *
 * Blinking green while the watcher runs, a grey dot while it does not, and a
 * press flips it. It is in the sidebar rather than on one screen because the
 * watcher is the one thing in this app that keeps spending after you walk away —
 * whether it is on should be readable from every screen, not only from Stage
 * rules, where the full controls (and the rules dialog) still live.
 *
 * A press starts it under the rules last saved in that dialog, the same numbers
 * the Stage rules button would use, and the tooltip says what those are before
 * the press rather than after.
 *
 * `variant="rail"` is the 40px icon button in the collapsed rail; `"menu"` is the
 * full-width row in the expanded menu.
 */
import { useCallback, useEffect, useRef, useState } from "react";

import { DEFAULT_BASE, getWatcherStatus, startWatcher, stopWatcher } from "../api.js";
import { count, metres, usd } from "../lib/format.js";
import {
  announceWatcher,
  keptWatcherRules,
  onWatcherAnnounced,
  sessionLimit,
} from "../lib/watcher.js";

// Polled only while a session is running, and only while this tab is in front.
//
// It used to poll every 15s while STOPPED too, on the grounds that status is
// process state and therefore free. It is not: stopped, `GET /auto/status` calls
// `refresh_source()`, which reads the CRM's MySQL for when a photograph was last
// filed. This light sits in the rail of every screen, so that was one visit-database
// read per open tab, forever, whether or not anybody was watching anything — and
// when that database is slow to answer, each one occupies a worker for its whole
// connect timeout.
//
// A session started in another tab is still noticed: `onWatcherAnnounced` carries
// a press in this tab, and the visibility effect below re-reads when the tab comes
// back to the front, which is when the light is actually looked at.
const RUNNING_EVERY_MS = 3000;

const BUCKETS = [
  "candidate_same_dealer",
  "candidate_nearest_date",
  "candidate_nearest_place",
  "candidate_nearest_match",
];

function Light({ state }) {
  if (state === "on") {
    return (
      <span className="relative flex h-2.5 w-2.5 shrink-0" aria-hidden="true">
        <span className="absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-75 motion-safe:animate-ping" />
        <span className="relative inline-flex h-2.5 w-2.5 rounded-full bg-emerald-500 motion-safe:animate-pulse" />
      </span>
    );
  }
  return (
    <span
      aria-hidden="true"
      className={`inline-flex h-2.5 w-2.5 shrink-0 rounded-full ${
        state === "off" ? "bg-slate-300" : "border border-dashed border-slate-300"
      }`}
    />
  );
}

export default function WatcherLight({ variant = "rail", baseUrl = DEFAULT_BASE }) {
  const [status, setStatus] = useState(null);
  const [reachable, setReachable] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const running = Boolean(status?.running);
  const state = !reachable ? "unknown" : running ? "on" : "off";

  const load = useCallback(
    (signal) =>
      getWatcherStatus(baseUrl, signal)
        .then((body) => {
          setStatus(body);
          setReachable(true);
        })
        .catch((exc) => {
          if (exc.name !== "AbortError") setReachable(false);
        }),
    [baseUrl],
  );

  useEffect(() => {
    const controller = new AbortController();
    load(controller.signal);
    return () => controller.abort();
  }, [load]);

  const loadRef = useRef(load);
  loadRef.current = load;
  useEffect(() => {
    if (!running) return undefined;
    const timer = window.setInterval(() => {
      // A tab in the background is a tab nobody is reading the light on.
      if (document.visibilityState !== "hidden") loadRef.current();
    }, RUNNING_EVERY_MS);
    return () => window.clearInterval(timer);
  }, [running]);

  // Catches a session started or stopped elsewhere, at the one moment it matters.
  useEffect(() => {
    const refresh = () => {
      if (document.visibilityState === "visible") loadRef.current();
    };
    document.addEventListener("visibilitychange", refresh);
    return () => document.removeEventListener("visibilitychange", refresh);
  }, []);

  // The Stage rules buttons are the other switch; a press there lands here at once.
  useEffect(
    () =>
      onWatcherAnnounced((next) => {
        setStatus(next);
        setReachable(true);
      }),
    [],
  );

  async function toggle() {
    if (busy || !reachable) return;
    setBusy(true);
    setError("");
    try {
      const next = running
        ? await stopWatcher(baseUrl)
        : await startWatcher(baseUrl, keptWatcherRules() || {});
      setStatus(next);
      announceWatcher(next);
    } catch (exc) {
      setError(exc.message);
    } finally {
      setBusy(false);
    }
  }

  const kept = keptWatcherRules();
  const rules = kept || status || {};
  const compared = BUCKETS.reduce((sum, key) => sum + (Number(rules[key]) || 0), 0);
  const limit = running ? sessionLimit(null, status) : sessionLimit(kept, status);
  const title = !reachable
    ? "Auto watch: the fraud API is not answering"
    : running
      ? `Auto watch is on — ${status?.doing || "watching"} · ${count(status?.flagged)} flagged · ` +
        `${usd(status?.spent_usd, 2)} of ${usd(limit, 2)} spent. Click to stop.`
      : `Auto watch is off. Click to start: ${metres(rules.radius_m ?? 300)} circle, up to ` +
        `${count(compared)} photographs a verdict, stops at ${usd(limit, 2)}.` +
        (status?.error ? `
Last session: ${status.error}` : "");
  const fullTitle = error ? `${title}\n${error}` : title;

  if (variant === "menu") {
    return (
      <button
        type="button"
        onClick={toggle}
        disabled={busy || !reachable}
        title={fullTitle}
        aria-pressed={running}
        className="w-full flex items-center gap-2.5 px-3 py-2 rounded-lg text-sm text-gray-600 transition-colors hover:bg-gray-50 disabled:cursor-not-allowed disabled:opacity-60 cursor-pointer"
      >
        <Light state={state} />
        <span className="flex-1 text-left">Auto watch</span>
        <span
          className={`px-2 py-0.5 rounded-full border text-[10px] font-bold uppercase tracking-wider ${
            running
              ? "border-emerald-200 bg-emerald-50 text-emerald-700"
              : error
                ? "border-rose-200 bg-rose-50 text-rose-700"
                : "border-slate-200 bg-slate-100 text-slate-500"
          }`}
        >
          {busy ? "…" : !reachable ? "N/A" : running ? "On" : "Off"}
        </span>
      </button>
    );
  }

  return (
    <button
      type="button"
      onClick={toggle}
      disabled={busy || !reachable}
      title={fullTitle}
      aria-label={running ? "Stop auto watch" : "Start auto watch"}
      aria-pressed={running}
      className={`w-10 h-10 flex items-center justify-center rounded-lg transition-colors disabled:cursor-not-allowed cursor-pointer ${
        running ? "bg-emerald-50 hover:bg-emerald-100" : "hover:bg-gray-100"
      } ${error ? "ring-1 ring-rose-300" : ""}`}
    >
      <Light state={state} />
    </button>
  );
}
