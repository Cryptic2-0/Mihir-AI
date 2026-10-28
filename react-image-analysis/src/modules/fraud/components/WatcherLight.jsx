/**
 * The queues, as a light in the console's sidebar. Read-only.
 *
 * It used to be the auto watcher's switch. The switches are in config-manager now
 * (queueIntakeEnabled, queueVerdictEnabled, queueStageEnabled), so this only
 * reports: green and blinking while any queue has work in hand, a red ring when a
 * queue is failing or its switch could not be read, a plain dot otherwise.
 *
 * `variant="rail"` is the 40px icon in the collapsed rail; `"menu"` is the
 * full-width row in the expanded menu.
 */
import { useCallback, useEffect, useRef, useState } from "react";

import { DEFAULT_BASE, getQueues } from "../api.js";
import { count } from "../lib/format.js";
import { STEPS, SWITCH_LINE, ageText, feederOn, queueTone, switchText } from "../lib/queues.js";

// Slower than the Pipeline screen's own poll: this is a light in the rail of
// every screen, and `GET /queues` reads our database.
const EVERY_MS = 15000;

function Light({ state }) {
  if (state === "on") {
    return (
      <span className="relative flex h-2.5 w-2.5 shrink-0" aria-hidden="true">
        <span className="absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-75 motion-safe:animate-ping" />
        <span className="relative inline-flex h-2.5 w-2.5 rounded-full bg-emerald-500 motion-safe:animate-pulse" />
      </span>
    );
  }
  if (state === "fault") {
    return (
      <span
        aria-hidden="true"
        className="inline-flex h-2.5 w-2.5 shrink-0 rounded-full bg-rose-500"
      />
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
  const [data, setData] = useState(null);

  const load = useCallback(
    (signal) =>
      getQueues(baseUrl, signal)
        .then(setData)
        .catch((exc) => {
          if (exc.name !== "AbortError") setData(null);
        }),
    [baseUrl],
  );

  const loadRef = useRef(load);
  loadRef.current = load;
  useEffect(() => {
    const controller = new AbortController();
    load(controller.signal);
    const timer = window.setInterval(() => {
      // A tab in the background is a tab nobody is reading the light on.
      if (document.visibilityState !== "hidden") loadRef.current();
    }, EVERY_MS);
    // Catches a change made while the tab was away, at the moment it matters.
    const refresh = () => {
      if (document.visibilityState === "visible") loadRef.current();
    };
    document.addEventListener("visibilitychange", refresh);
    return () => {
      controller.abort();
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [load]);

  const queues = data
    ? STEPS.map(([step, label]) => [label, data.queues?.[step]]).filter(([, queue]) => queue)
    : [];
  const tones = queues.map(([, queue]) => queueTone(queue));
  const fault = tones.some((tone) => tone === "failing" || tone === "unreachable");
  const busy = tones.some((tone) => tone === "busy");
  const anyOn = queues.some(([, queue]) => queue.switch?.enabled);
  const state = !data ? "unknown" : fault ? "fault" : busy ? "on" : anyOn ? "idle" : "off";

  const waiting = queues.reduce((sum, [, queue]) => sum + (Number(queue.waiting) || 0), 0);
  const lines = queues.map(
    ([label, queue]) =>
      `${label}: ${switchText(queue)}, ${queueTone(queue)}, ${count(queue.waiting)} waiting` +
      (queue.oldest_queued_at ? ` (oldest ${ageText(queue.oldest_queued_at)})` : "") +
      (Number(queue.failed) > 0 ? `, ${count(queue.failed)} failed` : ""),
  );
  const title = data
    ? ["Queues", `Feeder: ${feederOn(data) ? "on" : "off"}`, ...lines, SWITCH_LINE].join("\n")
    : "Queues: the fraud API is not answering";

  const word = !data ? "N/A" : fault ? "Check" : busy ? `${count(waiting)}` : anyOn ? "Idle" : "Off";

  if (variant === "menu") {
    return (
      <div
        title={title}
        className="w-full flex items-center gap-2.5 px-3 py-2 rounded-lg text-sm text-gray-600"
      >
        <Light state={state} />
        <span className="flex-1 text-left">Queues</span>
        <span
          className={`px-2 py-0.5 rounded-full border text-[10px] font-bold uppercase tracking-wider ${
            fault
              ? "border-rose-200 bg-rose-50 text-rose-700"
              : busy
                ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                : "border-slate-200 bg-slate-100 text-slate-500"
          }`}
        >
          {word}
        </span>
      </div>
    );
  }

  return (
    <div
      title={title}
      role="img"
      aria-label={`Queues: ${word}`}
      className={`w-10 h-10 flex items-center justify-center rounded-lg ${
        busy ? "bg-emerald-50" : ""
      } ${fault ? "ring-1 ring-rose-300" : ""}`}
    >
      <Light state={state} />
    </div>
  );
}
