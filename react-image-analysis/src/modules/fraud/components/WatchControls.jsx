/**
 * Auto watch, as two buttons on the Stage rules screen.
 *
 * The watcher used to be a screen of its own: a start panel, a live progress
 * bar, and a table of one row per upload it had picked up. The table is gone
 * because it was the same account the Pipeline screen already keeps — the
 * watcher's verdicts are ordinary saved comparisons, written by the same code as
 * the hand-made ones, and they were being listed twice.
 *
 * What is left is the part with no other home: the switch, and the numbers the
 * session runs under.
 *
 * ─── Why a line of text sits beside the switch ───────────────────────────────
 *
 * **It is the only control in this app that spends money after you walk away.**
 * Everywhere else one press buys one known quantity. Here one press buys an
 * open-ended commitment whose size is decided by when somebody comes back. So
 * what the next press would run under is written next to it — the circle and how
 * many photographs a verdict is set against — and, once it is running, what it
 * has spent so far.
 *
 * ─── Why the rules are a popup and not a form on the page ────────────────────
 *
 * They are read once, when start is pressed, and fixed for the whole session:
 * a circle or a bucket that changed size halfway through would make two rows of
 * one table mean different things. Editing them is therefore something done
 * *before* a session rather than during one, which is what a dialog says and an
 * always-open form does not.
 */
import { useCallback, useEffect, useRef, useState } from "react";

import {
  Field,
  GhostButton,
  Modal,
  Notice,
  PrimaryButton,
  Stat,
  StatRow,
  fieldClass,
} from "./ui.jsx";
import { getWatcherStatus, startWatcher, stopWatcher } from "../api.js";
import { count, metres, usd } from "../lib/format.js";
import {
  SESSION_USD_MAX,
  announceWatcher,
  keepWatcherRules,
  keptWatcherRules,
  onWatcherAnnounced,
  sessionLimit,
} from "../lib/watcher.js";

/** How often to ask what it is doing. Cheap: process state, no database. */
const STATUS_EVERY_MS = 2000;

/**
 * The editable rules, in the order the dialog lists them.
 *
 * The four buckets are the four ways `app/core/candidates.py` chooses what an
 * upload is judged against, each blind to what the others found. `nearest_match`
 * is the one that catches a photograph reused forty kilometres away, which no
 * radius can see — which is why it is named as its own line rather than folded
 * into a single "how many to compare against".
 */
const RULES = [
  ["radius_m", "Radius (metres)", "The circle drawn round each new upload."],
  ["candidate_same_dealer", "Same dealer", "This dealer's own recent visits."],
  ["candidate_nearest_date", "Nearest in time", "Filed closest to the same day."],
  ["candidate_nearest_place", "Nearest in place", "The closest photographs in the circle."],
  ["candidate_nearest_match", "Looks alike", "Nearest by vector, wherever it was filed."],
  [
    "max_session_usd",
    "Session spend limit ($)",
    `The watcher stops itself once this session has spent it. Up to $${SESSION_USD_MAX}.`,
  ],
];

/** The four buckets alone — what one verdict is set against. */
const BUCKETS = RULES.filter(([key]) => key.startsWith("candidate_"));

/** The one rule in dollars: cents allowed, bounded above by the server's maximum. */
const SPEND = "max_session_usd";

/** What the server says it would run under, for a dialog opened before any edit. */
function fromStatus(status) {
  return {
    radius_m: Math.round(Number(status?.radius_m ?? 300)),
    candidate_same_dealer: Number(status?.candidate_same_dealer ?? 10),
    candidate_nearest_date: Number(status?.candidate_nearest_date ?? 10),
    candidate_nearest_place: Number(status?.candidate_nearest_place ?? 10),
    candidate_nearest_match: Number(status?.candidate_nearest_match ?? 5),
    max_session_usd: sessionLimit(null, status),
  };
}

export default function WatchControls({ baseUrl, live, onChanged }) {
  const [status, setStatus] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [open, setOpen] = useState(false);
  // Null until the first status arrives or the dialog is opened: the defaults
  // belong to the server, and inventing them here would show one set of numbers
  // and start under another.
  const [rules, setRules] = useState(keptWatcherRules);
  const [draft, setDraft] = useState(null);

  const running = Boolean(status?.running);

  const loadStatus = useCallback(
    (signal) => {
      if (!live) return;
      getWatcherStatus(baseUrl, signal)
        .then((body) => {
          setStatus(body);
          // Cleared on success rather than only set on failure: this polls, so
          // a one-off failure left on screen describes a server that is no
          // longer the one answering.
          setError("");
        })
        .catch((exc) => {
          if (exc.name !== "AbortError") setError(exc.message);
        });
    },
    [baseUrl, live],
  );

  useEffect(() => {
    const controller = new AbortController();
    loadStatus(controller.signal);
    return () => controller.abort();
  }, [loadStatus]);

  // The sidebar light is the other switch; a press there lands here at once.
  useEffect(() => onWatcherAnnounced(setStatus), []);

  // Ticks only while it runs. Stopped, this is one fixed answer and polling for
  // it is asking a server the same question forever.
  const statusRef = useRef(loadStatus);
  statusRef.current = loadStatus;
  useEffect(() => {
    if (!running || !live) return undefined;
    const timer = window.setInterval(() => {
      // Nor while this tab is in the background, where the figures it refreshes
      // are not on anybody's screen.
      if (document.visibilityState !== "hidden") statusRef.current();
    }, STATUS_EVERY_MS);
    return () => window.clearInterval(timer);
  }, [running, live]);

  async function begin() {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      // Sent whole, so the session runs under exactly what the dialog showed.
      // Nothing kept means nothing sent, and the deployment's own numbers stand.
      const next = await startWatcher(baseUrl, rules || {});
      setStatus(next);
      announceWatcher(next);
    } catch (exc) {
      setError(exc.message);
    } finally {
      setBusy(false);
    }
  }

  async function end() {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const next = await stopWatcher(baseUrl);
      setStatus(next);
      announceWatcher(next);
      // Verdicts were written while it ran, so every other screen is stale.
      onChanged?.();
    } catch (exc) {
      setError(exc.message);
    } finally {
      setBusy(false);
    }
  }

  function edit() {
    setDraft({ ...fromStatus(status), ...(rules || {}) });
    setOpen(true);
  }

  function save() {
    const clean = Object.fromEntries(
      RULES.map(([key]) => {
        if (key === SPEND) {
          // Cents, and never 0: the server reads no limit as the default, but a
          // 0 typed here means "stop at once", which is not a session at all.
          const dollars = Math.round((Number(draft?.[key]) || 0) * 100) / 100;
          return [key, Math.min(SESSION_USD_MAX, Math.max(0.01, dollars || 0.01))];
        }
        const floor = key === "radius_m" ? 1 : 0;
        const value = Math.max(floor, Math.round(Number(draft?.[key]) || 0));
        return [key, value];
      }),
    );
    setRules(clean);
    keepWatcherRules(clean);
    setOpen(false);
  }

  // What one verdict is set against, under the rules a press would start with.
  const willRun = rules || fromStatus(status);
  const compared = BUCKETS.reduce((sum, [key]) => sum + (Number(willRun[key]) || 0), 0);
  // Running, the limit it was started with; stopped, what the next press would use.
  const limit = running ? sessionLimit(null, status) : sessionLimit(rules, status);

  return (
    <div className="flex flex-col items-start gap-2">
      {/* Small, and at the top left rather than in a card of its own: it is a
          switch, and the screen it sits on is about the stage wording. */}
      <div className="flex items-center gap-2 flex-wrap">
        {running ? (
          <GhostButton size="sm" onClick={end} disabled={busy || !live}>
            Stop auto watch
          </GhostButton>
        ) : (
          <GhostButton size="sm" onClick={begin} disabled={busy || !live}>
            Start auto watch
          </GhostButton>
        )}
        <GhostButton size="sm" onClick={edit} disabled={!live}>
          Edit watcher rules
        </GhostButton>
        <span className="text-[11px] text-muted-foreground">
          {running
            ? `${status?.doing || "watching"} · ${count(status?.flagged)} flagged · ` +
              `${usd(status?.spent_usd, 2)} of ${usd(limit, 2)} spent`
            : `${metres(willRun.radius_m)} circle, up to ${count(compared)} photographs a verdict, ` +
              `stops at ${usd(limit, 2)}`}
        </span>
      </div>

      {error && <Notice tone="bad">{error}</Notice>}
      {/* Why it stopped, when it stopped itself — the session limit, or a loop
          that died. A person's own Stop leaves this empty. */}
      {!running && status?.error && <Notice tone="warn">{status.error}</Notice>}
      {status && !status.saving && (
        <Notice tone="warn">
          No record database is configured, so nothing it finds is kept.
        </Notice>
      )}

      <Modal
        open={open}
        onClose={() => setOpen(false)}
        title="Watcher rules"
        maxWidth="560px"
      >
        <p className="m-0 text-[12px] text-muted-foreground leading-relaxed">
          Read when watching starts and fixed for that whole session. A session
          already running keeps the numbers it was started with.
        </p>

        <div className="grid grid-cols-2 gap-4">
          {RULES.map(([key, label, hint]) => (
            <Field key={key} label={label} hint={hint}>
              <input
                className={fieldClass}
                type="number"
                min={key === SPEND ? 0.01 : key === "radius_m" ? 1 : 0}
                max={key === SPEND ? SESSION_USD_MAX : key === "radius_m" ? 25000 : 50}
                step={key === SPEND ? 0.5 : 1}
                value={draft?.[key] ?? ""}
                onChange={(event) =>
                  setDraft((held) => ({ ...held, [key]: event.target.value }))
                }
              />
            </Field>
          ))}
        </div>

        <StatRow size="sm">
          <Stat
            label="Photographs a verdict"
            value={count(
              BUCKETS.reduce((sum, [key]) => sum + (Number(draft?.[key]) || 0), 0),
            )}
            note="the four buckets together, and what the model reads in one prompt"
          />
        </StatRow>

        <div className="flex items-center justify-end gap-2">
          <GhostButton onClick={() => setOpen(false)}>Cancel</GhostButton>
          <PrimaryButton onClick={save}>Save</PrimaryButton>
        </div>
      </Modal>
    </div>
  );
}
