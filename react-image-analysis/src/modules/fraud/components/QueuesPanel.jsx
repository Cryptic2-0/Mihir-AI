/**
 * The three step queues and the feeder, at the top of the Pipeline screen.
 *
 * Four things can be pressed: the feeder's Start and Stop, Clear on the intake and
 * verdict queues, Re-queue on a failed job, and Re-queue all on a queue's failed
 * jobs. The queue switches (queueIntakeEnabled, queueVerdictEnabled,
 * queueStageEnabled) live in config-manager and the page only shows what the
 * service read from there -- including when it could not read them:
 * `unreachable`, `stale` and `unset` are drawn as what they are and never as a
 * plain on or off.
 */
import { useCallback, useEffect, useRef, useState } from "react";

import { Badge, Btn, GhostButton, Notice, Section } from "./ui.jsx";
import {
  clearQueue,
  getQueueJobs,
  getQueues,
  requeueFailed,
  requeueJob,
  startFeeder,
  stopFeeder,
} from "../api.js";
import QueueJobs from "./QueueJobs.jsx";
import { EMPTY, count, shortUrl } from "../lib/format.js";
import {
  STEPS,
  SWITCH_LINE,
  ageText,
  feederOn,
  feederSwitchText,
  feederText,
  lastPassText,
  queueTone,
  spendText,
  switchText,
} from "../lib/queues.js";

/** How often the figures are re-read while a screen showing them is open. */
export const QUEUES_EVERY_MS = 10000;

/**
 * Polls `GET /queues` while the caller is mounted and the tab is in front.
 *
 * `data` is null until the first answer, and stays the last good answer through a
 * failed poll -- with `error` set -- so one dropped request does not blank a panel
 * somebody is reading.
 */
export function useQueues(baseUrl, live) {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const controller = useRef(null);

  const load = useCallback(() => {
    if (!live) return;
    controller.current?.abort();
    const mine = new AbortController();
    controller.current = mine;
    getQueues(baseUrl, mine.signal)
      .then((body) => {
        setData(body);
        setError("");
      })
      .catch((exc) => {
        if (exc.name !== "AbortError") setError(exc.message);
      });
  }, [baseUrl, live]);

  useEffect(() => {
    load();
    const timer = window.setInterval(() => {
      if (document.visibilityState !== "hidden") load();
    }, QUEUES_EVERY_MS);
    return () => {
      window.clearInterval(timer);
      controller.current?.abort();
    };
  }, [load]);

  return { data, error, reload: load };
}

// The badge tones this app already has: the fault red for `failing` and
// `unreachable`, the solid fill for work in hand, outlines for the ordinary.
const TONE_BADGE = {
  off: ["none", "off"],
  capped: ["near", "capped"],
  busy: ["near", "busy"],
  idle: ["clear", "idle"],
  failing: ["error", "failing"],
  unreachable: ["error", "unreachable"],
};

function SwitchCell({ queue }) {
  const source = queue?.switch?.source;
  const live = source === "config-manager";
  const word = switchText(queue);
  const cls = live
    ? queue.switch.enabled
      ? "text-foreground font-semibold"
      : "text-muted-foreground"
    : source === "unreachable"
      ? "text-destructive font-semibold"
      : "text-foreground italic";
  // Not on or off: the service could not say, and the row says that.
  const note =
    source === "unreachable"
      ? "config-manager could not be reached and no value was ever read"
      : source === "stale"
        ? "config-manager is not answering; this is the last value read"
        : source === "unset"
          ? "the key is not set in config-manager, which means off"
          : "read live from config-manager";
  return (
    <span className={`text-xs ${cls}`} title={note}>
      {word}
    </span>
  );
}

/**
 * The feeder's Start and Stop. Stopped, it reads nothing of the CRM; started, it
 * reads it every few seconds and queues each new IHB visit for intake.
 *
 * Two ways to start, because the gap matters: "Start from now" skips every visit
 * filed while it was stopped, "Catch up" queues all of them -- which, with intake
 * on, is a check paid for per visit, so it asks first.
 */
function FeederControl({ baseUrl, sw, crm, onChanged }) {
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const on = Boolean(sw?.enabled);
  const from = crm?.position;

  async function press(kind) {
    if (busy) return;
    if (
      kind === "catch-up" &&
      !window.confirm(
        `Queue every IHB visit filed since visit ${from ?? "the last one read"} for intake? ` +
          "While intake is on, each one is checked and paid for, up to intake's daily cap.",
      )
    ) {
      return;
    }
    setBusy(kind);
    setError("");
    try {
      if (kind === "stop") await stopFeeder(baseUrl);
      else await startFeeder(baseUrl, { fromNow: kind === "now" });
      onChanged?.();
    } catch (exc) {
      if (mounted.current) setError(exc.message);
    } finally {
      if (mounted.current) setBusy("");
    }
  }

  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center gap-x-3 gap-y-2 flex-wrap">
        <span className="text-sm font-bold text-foreground">Feeder</span>
        <Badge word={on ? "clear" : "none"}>{sw ? (on ? "on" : "off") : "—"}</Badge>
        <span className="flex-1 min-w-48 text-xs text-foreground/85">
          {feederSwitchText(sw)}
        </span>
        {sw &&
          (on ? (
            <Btn
              size="sm"
              busy={busy === "stop"}
              disabled={Boolean(busy)}
              onClick={() => press("stop")}
              title="Stop reading the CRM. Jobs already queued are left to the queue switches."
            >
              Stop
            </Btn>
          ) : (
            <span className="flex items-center gap-2 flex-wrap">
              <Btn
                kind="primary"
                size="sm"
                busy={busy === "now"}
                disabled={Boolean(busy)}
                onClick={() => press("now")}
                title="Start reading the CRM from its newest visit; nothing filed while stopped is queued"
              >
                Start from now
              </Btn>
              {from != null && (
                <Btn
                  size="sm"
                  busy={busy === "catch-up"}
                  disabled={Boolean(busy)}
                  onClick={() => press("catch-up")}
                  title={`Start where it stopped: every IHB visit filed since visit ${from} is queued`}
                >
                  Catch up from visit {from}
                </Btn>
              )}
            </span>
          ))}
      </div>
      {error && <Notice tone="bad">{error}</Notice>}
    </div>
  );
}

/** The queues that have a Clear: the two that spend per job as they are worked. */
const CLEARABLE = new Set(["intake", "verdict"]);

/**
 * Clear one queue: delete every waiting job, after asking. The job in hand
 * finishes and failed jobs keep their Re-queue; a cleared visit is checked only if
 * it is queued again from Dealer run.
 */
function ClearQueue({ baseUrl, step, label, waiting, onCleared }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  async function clear() {
    if (busy) return;
    const ask =
      `Delete the ${count(waiting)} waiting ${label.toLowerCase()} job(s)? ` +
      "The job in progress finishes and failed jobs stay. Cleared visits are not checked " +
      "unless they are queued again from Dealer run." +
      (step === "intake" ? " While the feeder is on, it keeps adding new visits." : "");
    if (!window.confirm(ask)) return;
    setBusy(true);
    setError("");
    try {
      await clearQueue(baseUrl, step);
      onCleared?.();
    } catch (exc) {
      if (mounted.current) setError(exc.message);
    } finally {
      if (mounted.current) setBusy(false);
    }
  }

  return (
    <span className="flex items-center gap-2">
      {error && <span className="text-destructive">{error}</span>}
      <Btn
        size="sm"
        busy={busy}
        onClick={clear}
        title={`Delete every waiting ${label.toLowerCase()} job; the one in progress finishes`}
      >
        Clear {count(waiting)} waiting
      </Btn>
    </span>
  );
}

/**
 * The failed jobs of one queue, each with a Re-queue, and a Re-queue all above
 * them. Loaded when it is opened.
 */
function FailedJobs({ baseUrl, step, label, failed, onRequeued }) {
  const [jobs, setJobs] = useState(null);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  // A job id while one Re-queue runs, "all" while Re-queue all runs.
  const [busy, setBusy] = useState(0);
  // Cleared on unmount so a Re-queue that outlives the panel sets no state.
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const load = useCallback(
    (signal) =>
      getQueueJobs(baseUrl, step, { state: "failed", limit: 20 }, signal)
        .then((body) => {
          if (!mounted.current) return;
          setJobs(body.jobs || []);
          setError("");
        })
        .catch((exc) => {
          if (exc.name !== "AbortError" && mounted.current) setError(exc.message);
        }),
    [baseUrl, step],
  );

  // Re-read whenever the count moves, so a job failing or being re-queued
  // elsewhere shows up here without a press.
  useEffect(() => {
    const controller = new AbortController();
    load(controller.signal);
    return () => controller.abort();
  }, [load, failed]);

  async function againAll() {
    if (busy) return;
    const ask =
      `Put all ${count(failed)} failed ${label.toLowerCase()} job(s) back in the queue, ` +
      "in their original places, with their attempts reset? While the queue is on, " +
      "each one is checked and paid for, up to the queue's daily cap.";
    if (!window.confirm(ask)) return;
    setBusy("all");
    setError("");
    setNote("");
    try {
      const body = await requeueFailed(baseUrl, step);
      if (mounted.current) {
        const left = Number(body.still_failed) || 0;
        setNote(
          `${count(body.requeued)} re-queued` +
            (left ? `; ${count(left)} left failed because the visit is already queued again.` : "."),
        );
      }
      await load();
      onRequeued?.();
    } catch (exc) {
      if (mounted.current) setError(exc.message);
    } finally {
      if (mounted.current) setBusy(0);
    }
  }

  async function again(job) {
    if (busy) return;
    setBusy(job.job_id);
    setError("");
    setNote("");
    try {
      await requeueJob(baseUrl, job.job_id);
      await load();
      onRequeued?.();
    } catch (exc) {
      if (mounted.current) setError(exc.message);
    } finally {
      if (mounted.current) setBusy(0);
    }
  }

  return (
    <div className="px-5 pb-4 flex flex-col gap-2">
      <div className="flex items-center gap-3 flex-wrap">
        <span className="text-[11px] text-muted-foreground">
          {count(failed)} failed
          {jobs && jobs.length < failed ? `, newest ${count(jobs.length)} shown` : ""}
        </span>
        {note && <span className="text-[11px] text-foreground/85">{note}</span>}
        <span className="ml-auto">
          <Btn
            size="sm"
            busy={busy === "all"}
            disabled={Boolean(busy)}
            onClick={againAll}
            title={`Put every failed ${label.toLowerCase()} job back in its queue, in its original place, with its attempts reset`}
          >
            Re-queue all {count(failed)}
          </Btn>
        </span>
      </div>
      {error && <Notice tone="bad">{error}</Notice>}
      {jobs === null && !error && (
        <span className="text-[11px] text-muted-foreground">Loading the failed jobs…</span>
      )}
      {(jobs || []).map((job) => (
        <div
          key={job.job_id}
          className="flex items-center gap-3 flex-wrap rounded-xl border border-border bg-subtle px-3 py-2"
        >
          <span className="font-mono text-[11px] text-muted-foreground">#{job.job_id}</span>
          <span
            className="font-mono text-[11px] text-foreground/85 truncate max-w-[16rem]"
            title={job.source_url || job.subject}
          >
            {job.source_url ? shortUrl(job.source_url) : job.subject || EMPTY}
          </span>
          <span className="text-[11px] text-muted-foreground">
            {count(job.attempts)} attempt(s)
            {job.finished_at ? `, failed ${ageText(job.finished_at)} ago` : ""}
          </span>
          <span
            className="flex-1 min-w-0 text-[11px] text-destructive truncate"
            title={job.last_error}
          >
            {job.last_error}
          </span>
          <GhostButton
            size="sm"
            disabled={Boolean(busy)}
            onClick={() => again(job)}
            title="Put this job back in its queue, in its original place, with its attempts reset"
          >
            {busy === job.job_id ? "Re-queuing…" : "Re-queue"}
          </GhostButton>
        </div>
      ))}
      {jobs && jobs.length === 0 && failed > 0 && (
        <span className="text-[11px] text-muted-foreground">
          The failed jobs are no longer listed — they were re-queued elsewhere.
        </span>
      )}
    </div>
  );
}

function QueueRow({ baseUrl, step, label, queue, onChanged, expanded, onNavigate }) {
  const tone = queueTone(queue);
  const [word, text] = TONE_BADGE[tone];
  const current = queue.current;
  const failed = Number(queue.failed) || 0;
  const worker = queue.worker || {};
  const lastPass = lastPassText(worker);
  return (
    <li className="border-b border-divider last:border-b-0">
      <div className="px-5 py-3.5 grid gap-x-4 gap-y-1.5 items-center md:grid-cols-[88px_104px_minmax(0,1fr)_minmax(0,1.2fr)_90px_150px]">
        <span className="text-sm font-bold text-foreground">{label}</span>
        <span className="flex items-center gap-2">
          <Badge word={word}>{text}</Badge>
        </span>
        <span className="flex flex-col min-w-0">
          <span className="text-[10px] uppercase tracking-wide text-muted-foreground">Switch</span>
          <SwitchCell queue={queue} />
        </span>
        <span className="flex flex-col min-w-0">
          <span className="text-[10px] uppercase tracking-wide text-muted-foreground">
            Waiting
          </span>
          <span className="text-xs text-foreground/85 tabular-nums">
            {count(queue.waiting)}
            {queue.oldest_queued_at ? ` · oldest ${ageText(queue.oldest_queued_at)}` : ""}
          </span>
        </span>
        <span className="flex flex-col min-w-0">
          <span className="text-[10px] uppercase tracking-wide text-muted-foreground">Failed</span>
          <span
            className={`text-xs tabular-nums ${failed ? "text-destructive font-semibold" : "text-foreground/85"}`}
          >
            {count(failed)}
          </span>
        </span>
        <span className="flex flex-col min-w-0">
          <span className="text-[10px] uppercase tracking-wide text-muted-foreground">
            Spent today
          </span>
          <span className="text-xs text-foreground/85 tabular-nums">{spendText(queue)}</span>
        </span>
      </div>
      <div className="px-5 pb-3 -mt-1 flex flex-wrap gap-x-5 gap-y-1 text-[11px] text-muted-foreground">
        <span>
          {current ? (
            <>
              In progress:{" "}
              <span className="font-mono text-foreground/85" title={current.source_url || ""}>
                {current.source_url
                  ? shortUrl(current.source_url)
                  : current.subject || `#${current.job_id}`}
              </span>
              {current.started_at ? `, for ${ageText(current.started_at)}` : ""}
            </>
          ) : (
            "Nothing in progress"
          )}
        </span>
        <span>
          Worker {worker.running ? "running" : "not running"}
          {lastPass ? `, ${lastPass}` : ""}
        </span>
        {worker.last_error && (
          <span className="text-destructive" title={worker.last_error}>
            Worker error: {worker.last_error}
          </span>
        )}
        {CLEARABLE.has(step) && Number(queue.waiting) > 0 && (
          <span className="ml-auto">
            <ClearQueue
              baseUrl={baseUrl}
              step={step}
              label={label}
              waiting={queue.waiting}
              onCleared={onChanged}
            />
          </span>
        )}
      </div>
      {failed > 0 && (
        <FailedJobs
          baseUrl={baseUrl}
          step={step}
          label={label}
          failed={failed}
          onRequeued={onChanged}
        />
      )}
      {expanded && <QueueJobs baseUrl={baseUrl} onNavigate={onNavigate} />}
    </li>
  );
}

/**
 * `queues` is what `useQueues` returned, passed in so the Pipeline screen, which
 * also needs the intake figures for its funnel, polls once and not twice.
 */
export default function QueuesPanel({ baseUrl, queues, onChanged, expandedStep, onNavigate }) {
  const { data, error, reload } = queues;
  const feeder = data?.feeder || {};
  const on = feederOn(data);
  return (
    <Section
      title="Queues"
      aside={
        <span className="text-xs text-muted-foreground">
          refreshed every {QUEUES_EVERY_MS / 1000} s
        </span>
      }
      bodyless
    >
      <div className="px-5 py-3 border-b border-divider flex flex-col gap-1">
        {data?.feeder_switch && (
          <div className="pb-2">
            <FeederControl
              baseUrl={baseUrl}
              sw={data.feeder_switch}
              crm={feeder.crm}
              onChanged={() => {
                reload();
                onChanged?.();
              }}
            />
          </div>
        )}
        {["crm"]
          .map((name) => (
            <span
              key={name}
              className={`text-xs ${on && feeder[name]?.last_error ? "text-destructive" : "text-foreground/85"}`}
            >
              {data ? feederText(name, feeder[name], on) : "Feeder: waiting for the first reading"}
            </span>
          ))}
        <span className="text-[11px] text-muted-foreground">{SWITCH_LINE}</span>
      </div>
      {error && (
        <div className="px-5 pt-3">
          <Notice tone="bad">{error}</Notice>
        </div>
      )}
      {data ? (
        <ul className="m-0 p-0 list-none">
          {STEPS.map(([step, label]) =>
            data.queues?.[step] ? (
              <QueueRow
                key={step}
                baseUrl={baseUrl}
                step={step}
                label={label}
                queue={data.queues[step]}
                expanded={expandedStep === step}
                onNavigate={onNavigate}
                onChanged={() => {
                  reload();
                  onChanged?.();
                }}
              />
            ) : null,
          )}
        </ul>
      ) : (
        !error && (
          <div className="px-5 py-4 text-xs text-muted-foreground">Reading the queues…</div>
        )
      )}
    </Section>
  );
}
