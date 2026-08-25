/**
 * Auto watch: the same work as Side by side, with nobody pressing the button.
 *
 * Every other screen here waits for a person. Somebody types a dealer number,
 * reads a circle, picks two photographs and decides. This screen starts a loop
 * that does all four on its own, for every visit photograph the CRM files, as it
 * files it — so a reused selfie is a finding within a minute of being uploaded
 * rather than whenever somebody next thinks to look at that dealer.
 *
 * ─── Why the button is the whole top of the screen ───────────────────────────
 *
 * **It is the only control in this app that spends money after you walk away.**
 * Everywhere else the price is quoted, a person reads it, and one press buys one
 * known quantity. Here one press buys an open-ended commitment, and how long it
 * runs is decided by when somebody comes back. So the price is not small print
 * next to the button — it *is* the panel, stated before the press in the units
 * that actually vary: what one upload can cost, and how many uploads there might
 * be.
 *
 * The three ceilings are shown rather than hidden for the same reason. They are
 * what stands in for the judgement a reviewer would have made per circle, and a
 * reviewer who cannot see them cannot decide whether leaving it on overnight is
 * reasonable.
 *
 * ─── Why this screen polls and no other one does ─────────────────────────────
 *
 * Everything else here is request and response: press, wait, read. This is the
 * first screen whose subject keeps changing while nobody is touching it, so it
 * asks the server what it is doing every couple of seconds and stops asking the
 * moment it is not running. Two clocks, deliberately: the status is cheap and
 * ticks fast, the results list is a database read and ticks slowly.
 *
 * ─── What the results are, and where they are not ────────────────────────────
 *
 * One row per **upload**, not per verdict. The verdicts themselves are ordinary
 * saved comparisons — the same table, written by the same code, as the ones made
 * by hand — and they appear on the **Verdict** screen next to them, marked as
 * the watcher's. What this table answers is the question with no other home:
 * *what happened to the photograph that just came in.*
 *
 * Which is why `no_circle` is a row and not a silence. It means the watcher
 * looked and could not check — the visit carried no GPS fix, or nothing else is
 * filed near it — and an upload nobody could check has to be distinguishable
 * from one that was never seen.
 */
import { useCallback, useEffect, useRef, useState } from "react";

import {
  Badge,
  Chip,
  Field,
  GhostButton,
  Notice,
  PrimaryButton,
  Section,
  Segmented,
  Stat,
  StatRow,
  Toggle,
  fieldClass,
} from "../components/ui.jsx";
import DataTable, { nextSort } from "../components/DataTable.jsx";
import { getWatcherRuns, getWatcherStatus, startWatcher, stopWatcher } from "../api.js";
import { AUTO_COLUMNS } from "../lib/fields.js";
import { EMPTY, count, humanize, metres, shortDate, usd } from "../lib/format.js";

/** How often to ask what it is doing. Cheap: process state, no database. */
const STATUS_EVERY_MS = 2000;

/** And how often to re-read the results. A database query, so slower. */
const RUNS_EVERY_MS = 6000;

/** How many uploads to draw at once. */
const PAGE = 25;

/** The one filter, in the same words the Verdict screen uses for the same call. */
const FLAGS = [
  { value: "", label: "Everything" },
  { value: "fraud", label: "Flagged" },
  { value: "suspected", label: "Suspected" },
  { value: "no_evidence", label: "Nothing found" },
  { value: "indeterminate", label: "Cannot tell" },
];

/** The header tally, strongest first — this is a worklist. */
const FLAG_MIX = [
  ["fraud", "Flagged"],
  ["suspected", "Suspected"],
  ["no_evidence", "Nothing found"],
  ["indeterminate", "Cannot tell"],
  ["unknown", "Not judged"],
];

/**
 * What each fraud call looks like, on the badge vocabulary's own three weights.
 *
 * Identical to the Verdict screen's, and that is the point rather than a
 * duplication to be tidied away: a reviewer who learned to read a flag there
 * must not have to learn it again here. `no_evidence` is outlined and never a
 * tick — it means nothing said fraud, which is not a finding that the visit was
 * genuine.
 */
const FLAG_TONE = {
  fraud: "flagged",
  suspected: "near",
  no_evidence: "clear",
  indeterminate: "none",
  unknown: "none",
};

const FLAG_WORD = {
  fraud: "Flagged",
  suspected: "Suspected",
  no_evidence: "Nothing found",
  indeterminate: "Cannot tell",
};

/**
 * What became of one upload, as a word and a weight.
 *
 * `done` is deliberately not a badge at all — the pipeline running to the end is
 * the ordinary case, and a chip on every row saying "done" would be noise the
 * eye has to step over to find the three that are not.
 */
const STATUS_WORD = {
  no_circle: ["none", "nothing to compare"],
  stopped: ["near", "ceiling stopped it"],
  failed: ["flagged", "failed"],
};

/** One upload, flattened into the column names the table sorts by. */
function toRow(run) {
  return {
    ...run,
    // The table draws these two through its own `badge` kind, which wants a
    // word rather than a null: an unjudged upload has no fraud call, and
    // `unknown` is the honest name for that everywhere else in this app.
    worst_fraud: run.worst_fraud || "unknown",
    status: run.status || EMPTY,
    __run: run,
  };
}

export default function AutoWatchPage({ baseUrl, live, onChanged, revision }) {
  const [status, setStatus] = useState(null);
  const [runs, setRuns] = useState([]);
  const [total, setTotal] = useState(0);
  const [flagMix, setFlagMix] = useState([]);
  const [saving, setSaving] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  // The controls on the start panel. Read once, when start is pressed: the
  // watcher fixes them for the whole session, because a circle that changed size
  // halfway through would make two rows of one table mean different things.
  const [radius, setRadius] = useState(300);
  const [fromStart, setFromStart] = useState(false);
  // How far back to begin. Zero is "from now", which sees nothing at all until
  // the CRM files something — correct, and indistinguishable from broken on a
  // table that has been quiet for a day. See the panel below.
  const [backlog, setBacklog] = useState(0);

  // The filters on the results.
  const [flag, setFlag] = useState("");
  const [dealerId, setDealerId] = useState("");
  const [offset, setOffset] = useState(0);
  const [sort, setSort] = useState({ key: null, dir: "desc" });
  // Scope: the session somebody is watching, or everything the watcher has ever
  // found. `started_at` is what separates them — the watcher is continuous, so
  // "this session" is a span of time and not a set of ids.
  const [scope, setScope] = useState("session");

  const running = Boolean(status?.running);
  const startedAt = status?.started_at || null;

  const loadStatus = useCallback(
    (signal) => {
      if (!live) return;
      getWatcherStatus(baseUrl, signal)
        .then((body) => {
          setStatus(body);
          // Cleared on success, not only set on failure. This screen polls, so
          // a one-off failure that stays on screen while every later poll
          // succeeds describes a server that is no longer the one answering.
          setError("");
        })
        .catch((exc) => {
          if (exc.name !== "AbortError") setError(exc.message);
        });
    },
    [baseUrl, live],
  );

  const loadRuns = useCallback(
    (signal) => {
      if (!live) return;
      getWatcherRuns(
        baseUrl,
        {
          limit: PAGE,
          offset,
          fraud: flag || undefined,
          dealer_id: dealerId.trim() || undefined,
          since: scope === "session" && startedAt ? startedAt : undefined,
        },
        signal,
      )
        .then((body) => {
          setRuns(body.runs || []);
          setTotal(body.total || 0);
          setFlagMix(body.fraud_mix || []);
          setSaving(body.saving !== false);
          // The list carries the live status too, so a screen polling one is
          // not obliged to poll both to keep its header honest.
          if (body.watcher) setStatus(body.watcher);
          setError("");
        })
        .catch((exc) => {
          if (exc.name !== "AbortError") setError(exc.message);
        });
    },
    [baseUrl, live, offset, flag, dealerId, scope, startedAt],
  );

  // The first read, and any re-read a filter or another screen asks for.
  useEffect(() => {
    const controller = new AbortController();
    // Debounced, because the dealer box fires this on every keystroke.
    const timer = window.setTimeout(() => loadRuns(controller.signal), 250);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [loadRuns, revision]);

  useEffect(() => {
    const controller = new AbortController();
    loadStatus(controller.signal);
    return () => controller.abort();
  }, [loadStatus]);

  // ── The two clocks, and they only tick while it is running ────────────────
  //
  // Stopped, this screen is an ordinary list and polling it would be asking a
  // server the same question forever for an answer that cannot change.
  const statusRef = useRef(loadStatus);
  const runsRef = useRef(loadRuns);
  statusRef.current = loadStatus;
  runsRef.current = loadRuns;

  useEffect(() => {
    if (!running || !live) return undefined;
    const fast = window.setInterval(() => statusRef.current(), STATUS_EVERY_MS);
    const slow = window.setInterval(() => runsRef.current(), RUNS_EVERY_MS);
    return () => {
      window.clearInterval(fast);
      window.clearInterval(slow);
    };
  }, [running, live]);

  async function begin() {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const body = await startWatcher(baseUrl, {
        radius_m: radius,
        backlog: backlog > 0 ? backlog : undefined,
        from_start: fromStart ? true : undefined,
      });
      setStatus(body);
      // A new session is a new scope, and the results list has to point at it
      // rather than at the span the last one covered.
      setScope("session");
      setOffset(0);
      loadRuns();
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
      const body = await stopWatcher(baseUrl);
      setStatus(body);
      loadRuns();
      // Verdicts were written while it ran, so the other screens are stale.
      onChanged?.();
    } catch (exc) {
      setError(exc.message);
    } finally {
      setBusy(false);
    }
  }

  const byFlag = Object.fromEntries((flagMix || []).map((one) => [one.fraud, one.uploads]));
  const rows = runs.map(toRow);
  const anyFilter = Boolean(flag || dealerId.trim());

  // The columns, with the two that carry a finding drawn in this screen's own
  // register. The rest are the shared formatter's — a date is a date wherever it
  // is read.
  const columns = AUTO_COLUMNS.map((column) => {
    if (column[0] === "worst_fraud") {
      return [
        ...column.slice(0, 3),
        (row) => (
          <Badge word={FLAG_TONE[row.worst_fraud] || "none"}>
            {FLAG_WORD[row.worst_fraud] || "Not judged"}
          </Badge>
        ),
      ];
    }
    if (column[0] === "status") {
      return [
        ...column.slice(0, 3),
        (row) => {
          const found = STATUS_WORD[row.status];
          if (!found) {
            return <span className="text-[11px] text-muted-foreground">went through</span>;
          }
          return <Badge word={found[0]}>{found[1]}</Badge>;
        },
      ];
    }
    return column;
  });

  return (
    <div className="flex flex-col gap-6">
      {/* ── The button, and what pressing it commits to ───────────────────── */}
      <div className="grid grid-cols-1 xl:grid-cols-[minmax(340px,400px)_minmax(0,1fr)] gap-6 items-start">
        <Section
          title={running ? "It is watching" : "Start watching"}
          aside={
            running ? (
              <Badge word="near">running</Badge>
            ) : (
              <span className="text-xs text-muted-foreground">stopped</span>
            )
          }
        >
          <p className="m-0 text-xs text-muted-foreground leading-relaxed">
            Every new visit photograph filed in the CRM is picked up within a few seconds and
            put through what <strong>Side by side</strong> does by hand: the circle around
            where it was taken, an ingest of anything in that circle we have not read yet, a
            comparison against each photograph in it, and a verdict on each pair.
          </p>

          {/* The one thing a reviewer is really approving. Stated before the
              press, in the units that vary, because there is no second moment
              at which anybody is asked. */}
          <Notice tone="flag">
            <span className="font-semibold">This spends without asking again.</span> At most{" "}
            {usd(status?.max_cost_per_upload ?? 1, 2)} per upload, and it keeps going until
            somebody stops it. Nothing is spent until an upload arrives.
          </Notice>

          <div className="flex gap-2">
            <Field
              label="Metres around each photo"
              hint="Drawn around where the new photograph was taken — not around the dealer's usual spot, which is the point: a visit logged far from the usual place is exactly the one worth looking at."
            >
              <input
                type="number"
                min="50"
                step="50"
                value={radius}
                onChange={(event) => setRadius(Number(event.target.value))}
                disabled={running}
                className={`${fieldClass} tabular-nums`}
              />
            </Field>
          </div>

          {!running && (
            <>
              <Field
                label="Also go back over the last N photos"
                hint="Zero waits for the next photograph to be filed. Anything else starts that many uploads back, so it has work straight away — which is what you want when the CRM has been quiet, and how it catches up on what was filed while it was switched off. Each one is a full check at the price above."
              >
                <input
                  type="number"
                  min="0"
                  max="500"
                  step="5"
                  value={backlog}
                  onChange={(event) => setBacklog(Number(event.target.value))}
                  className={`${fieldClass} tabular-nums`}
                />
              </Field>

              {backlog > 0 && (
                <Notice tone="warn">
                  {count(backlog)} photograph(s) will be checked immediately — up to{" "}
                  <strong>{usd(backlog * (status?.max_cost_per_upload ?? 1), 2)}</strong> at the
                  ceiling, though the real figure is normally far lower. The ceiling is per
                  upload, not for the batch.
                </Notice>
              )}

              <Toggle
                label="Go back through everything, not just new uploads"
                note="Normally it watches from now on. This walks the whole visit table from the
                      beginning instead — millions of rows, each one with a photograph a circle
                      to fill in and pay for. It overrides the box above. Leave it off unless
                      that is genuinely what you want."
                checked={fromStart}
                onChange={setFromStart}
              />
            </>
          )}

          {running ? (
            <PrimaryButton onClick={end} busy={busy} disabled={!live}>
              {busy ? "Stopping…" : "Stop watching"}
            </PrimaryButton>
          ) : (
            <PrimaryButton onClick={begin} busy={busy} disabled={!live}>
              {busy ? "Starting…" : "Start watching"}
            </PrimaryButton>
          )}

          {running && (
            <p className="m-0 text-[11px] text-muted-foreground leading-relaxed">
              Stopping lets the upload it is on finish first — it has already paid for that
              one's readings, and dropping it halfway would spend the money and record
              nothing. Everything found so far is saved either way.
            </p>
          )}

          {status?.message && (
            <p className="m-0 text-xs text-foreground/85 leading-relaxed border-l-2 border-border pl-3">
              {status.message}
            </p>
          )}

          {/* The three ceilings. They stand in for the judgement a reviewer
              would make per circle, so they are shown rather than assumed. */}
          <div className="flex flex-wrap gap-1.5 pt-1">
            <Chip label="each upload">{usd(status?.max_cost_per_upload ?? 1, 2)} max</Chip>
            <Chip label="compared against">{count(status?.max_neighbours ?? 15)} at most</Chip>
            {/* The one that bounds how long an upload takes rather than what it
                costs — see AUTO_WATCHER_MAX_EMBEDS. Worth showing beside the
                money, because it is what decides whether the watcher keeps up. */}
            <Chip label="adds at most">{count(status?.max_embeds ?? 10)} photos</Chip>
            <Chip label="checks every">{status?.poll_interval_s ?? 5}s</Chip>
            <Chip label="circle">{metres(status?.radius_m ?? radius)}</Chip>
          </div>

          {status && !status.judging && (
            <Notice tone="warn">
              The model is not being asked, so the three fixed thresholds are deciding and
              nothing is spent on verdicts. Set <strong>JUDGE_ENABLED</strong> to turn the
              model on — without it there is no construction stage, no safety reading and no
              fraud call, only a similarity.
            </Notice>
          )}
          {status && !status.saving && (
            <Notice tone="warn">
              No record database is configured, so the watcher works and keeps nothing. The
              list below will stay empty.
            </Notice>
          )}
          {!live && <Notice tone="warn">Nothing is answering, so it cannot be started.</Notice>}
          {error && <Notice tone="bad">{error}</Notice>}
          {status?.error && <Notice tone="bad">{status.error}</Notice>}
        </Section>

        <div className="flex flex-col gap-4 min-w-0">
          {/* What this session has done. Counters rather than a progress bar:
              there is no end to be a fraction of. */}
          <StatRow min="150px">
            <Stat
              label="Picked up"
              value={count(status?.detected || 0)}
              note="new uploads this session"
            />
            <Stat
              label="Gone through"
              value={count(status?.processed || 0)}
              note="failures included"
            />
            <Stat
              label="Flagged"
              value={count(status?.flagged || 0)}
              note="fraud or suspected"
              tone={(status?.flagged || 0) > 0 ? "danger" : "default"}
            />
            <Stat
              label="Spent"
              value={usd(status?.spent_usd || 0)}
              note="this session"
            />
          </StatRow>

          <Section
            title="What it is doing"
            aside={
              running ? (
                <span className="text-xs text-muted-foreground">
                  checked {shortDate(status?.last_poll_at) || "—"}
                </span>
              ) : null
            }
          >
            {running ? (
              <>
                <div className="flex items-center gap-3 flex-wrap">
                  <span className="text-sm font-semibold text-foreground/85">
                    {status?.doing === "idle"
                      ? "Waiting for the next upload"
                      : status?.doing || "Starting up"}
                  </span>
                  {status?.current_dh_id && (
                    <Chip label="visit">{status.current_dh_id}</Chip>
                  )}
                </div>
                <div className="flex flex-wrap gap-1.5">
                  <Chip label="checked">{count(status?.polls || 0)} times</Chip>
                  <Chip label="up to visit">{status?.watermark ?? EMPTY}</Chip>
                  {status?.behind > 0 && (
                    <Chip label="still to go">up to {count(status.behind)}</Chip>
                  )}
                  {status?.failed > 0 && <Chip label="failed">{count(status.failed)}</Chip>}
                  {status?.judging ? (
                    <Chip label="deciding">the model</Chip>
                  ) : (
                    <Chip label="deciding">the fixed bars</Chip>
                  )}
                </div>

                {/* The thing this screen most has to say, and the reason it asks
                    the server when the CRM last filed anything. A watcher that
                    has found nothing because the table is quiet and one that has
                    found nothing because it is broken produce identical
                    counters, and only the first is fine. Without this the screen
                    sits on "waiting" and reads as stuck. */}
                {!status?.detected && !status?.behind && status?.source_newest_at && (
                  <Notice tone="warn">
                    <span className="font-semibold">Nothing is coming in.</span> The last visit
                    photograph the CRM received was{" "}
                    <strong>{shortDate(status.source_newest_at)}</strong>. This is watching
                    correctly — there is simply nothing to check until the next one is filed. To
                    see it work now, stop it and start again with a number in{" "}
                    <strong>Also go back over the last N photos</strong>.
                  </Notice>
                )}

                <p className="m-0 text-[11px] text-muted-foreground leading-relaxed">
                  It notices a new photograph within one check rather than the instant it is
                  filed — the CRM's table cannot tell us, so this asks it.
                </p>
              </>
            ) : (
              <>
                <p className="m-0 text-xs text-muted-foreground leading-relaxed">
                  Not watching. Press <strong>Start watching</strong> and every photograph filed
                  from that moment is checked on its own. What it has already found stays below.
                </p>
                {status?.source_newest_at && (
                  <p className="m-0 text-[11px] text-muted-foreground leading-relaxed">
                    The CRM last received a visit photograph{" "}
                    <strong className="text-foreground/85">
                      {shortDate(status.source_newest_at)}
                    </strong>
                    . If that is not recent, starting from now will sit and wait — put a number
                    in <strong>Also go back over the last N photos</strong> to give it something
                    to do.
                  </p>
                )}
              </>
            )}
          </Section>

          {/* The tally, over whichever scope the list is showing. */}
          <StatRow min="140px">
            {FLAG_MIX.map(([key, label]) => (
              <Stat
                key={key}
                label={label}
                value={count(byFlag[key] || 0)}
                note={key === "unknown" ? "no model verdict" : "uploads"}
                tone={
                  (key === "fraud" || key === "suspected") && (byFlag[key] || 0) > 0
                    ? "danger"
                    : key === "unknown"
                      ? "muted"
                      : "default"
                }
              />
            ))}
          </StatRow>
        </div>
      </div>

      {/* ── What it has found ────────────────────────────────────────────── */}
      <Section
        title="What it has found"
        aside={
          <span className="text-xs text-muted-foreground">
            {count(total)} upload(s){anyFilter ? " matching this" : ""}
          </span>
        }
        bodyless
      >
        <div className="px-6 py-3.5 border-b border-divider flex flex-wrap items-center gap-3">
          <Segmented
            options={[
              { value: "session", label: "This session" },
              { value: "all", label: "Everything found" },
            ]}
            value={scope}
            onChange={(next) => {
              setScope(next);
              setOffset(0);
            }}
          />
          <Segmented
            options={FLAGS}
            value={flag}
            onChange={(next) => {
              setFlag(next);
              setOffset(0);
            }}
          />
          <input
            value={dealerId}
            onChange={(event) => {
              setDealerId(event.target.value);
              setOffset(0);
            }}
            placeholder="dealer number"
            spellCheck="false"
            className={`${fieldClass} w-40`}
          />
          <GhostButton size="sm" onClick={() => loadRuns()}>
            Refresh
          </GhostButton>
        </div>

        <DataTable
          columns={columns}
          rows={rows}
          sort={sort}
          onSort={(key) => setSort((current) => nextSort(current, key))}
          rowKey={(row) => row.dh_id}
          maxHeight="60vh"
          emptyMessage={
            scope === "session" && startedAt
              ? "Nothing has come in since this session started. It is watching; new photographs appear here as they are filed."
              : "The watcher has not been through anything yet. Start it, and every photograph filed from then on is checked here."
          }
        />

        <div className="px-6 py-3.5 border-t border-divider flex items-center justify-between gap-3 flex-wrap">
          <span className="text-[11px] text-muted-foreground leading-relaxed max-w-[80ch]">
            One row per photograph that came in, not per comparison — the verdicts themselves
            are on the <strong>Verdict</strong> screen, recorded exactly like the ones made by
            hand and marked as this watcher's.{" "}
            <strong>Nothing to compare</strong> means it looked and could not: the visit was
            logged with no GPS fix, or nothing else is filed nearby. That is not the same as
            finding nothing wrong.
          </span>
          {total > PAGE && (
            <div className="flex items-center gap-2 shrink-0">
              <GhostButton
                size="sm"
                onClick={() => setOffset((current) => Math.max(0, current - PAGE))}
                disabled={offset === 0}
              >
                Newer
              </GhostButton>
              <span className="text-[11px] text-muted-foreground tabular-nums">
                {offset + 1}–{Math.min(offset + PAGE, total)} of {count(total)}
              </span>
              <GhostButton
                size="sm"
                onClick={() => setOffset((current) => current + PAGE)}
                disabled={offset + PAGE >= total}
              >
                Older
              </GhostButton>
            </div>
          )}
        </div>
      </Section>
    </div>
  );
}
