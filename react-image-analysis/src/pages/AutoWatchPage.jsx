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
  ActivityBar,
  Badge,
  Chip,
  Field,
  GhostButton,
  Notice,
  Pager,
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
 * The five parts of one upload, in the words this screen uses for them.
 *
 * Keyed on `step`, which is a fixed vocabulary, and not read off `doing` — that
 * one is a sentence written for a person and reworded whenever it reads badly,
 * and a bar driven by parsing it would break the day somebody improved it.
 *
 * Two of the five carry a count on the right of the bar (`adding`, `comparing`);
 * the other three are one indivisible wait each, so the bar holds at that step's
 * floor while they run rather than inventing thirds of a model call.
 */
const STEP_WORD = {
  circle: "looking at what is filed nearby",
  adding: "adding the photographs nearby",
  picking: "picking what to compare against",
  comparing: "comparing the pairs",
  judging: "asking the model for a verdict",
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

  // The one end this screen ever has. `behind` is the gap between the newest upload
  // the CRM holds and the watermark, so a backlog IS a finite worklist and the bar
  // over it means something; caught up, there is no whole to be a fraction of and
  // the bar says "still turning" instead.
  //
  // Under-reads on purpose. `behind` counts ids, and ids include the uploads this
  // watcher will skip as the wrong account type — so the share shown is a floor on
  // the share actually done, never an overstatement of it.
  const behind = status?.behind || 0;
  const goneThrough = status?.processed || 0;
  const share = running && behind > 0 ? goneThrough / (goneThrough + behind) : null;
  const waiting = status?.doing === "idle";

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
              // Which table, whenever it is not the CRM's. A decoy session shown
              // as plain "running" would report a demonstration as production
              // surveillance, which is the one thing this screen must not do.
              <Badge word={status?.source === "decoy" ? "none" : "near"}>
                {status?.source === "decoy" ? "running on decoys" : "running"}
              </Badge>
            ) : (
              <span className="text-xs text-muted-foreground">stopped</span>
            )
          }
        >
          {/* The one thing a reviewer is really approving. Stated before the
              press, in the units that vary, because there is no second moment
              at which anybody is asked. */}
          <Notice tone="flag">
            Spends up to {usd(status?.max_cost_per_upload ?? 1, 2)} per upload, until stopped.
          </Notice>

          <div className="flex gap-2">
            <Field label="Metres around each photo">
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
                hint="Zero waits for the next upload."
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
                  {count(backlog)} photo(s) checked at once — up to{" "}
                  <strong>{usd(backlog * (status?.max_cost_per_upload ?? 1), 2)}</strong>.
                </Notice>
              )}

              <Toggle
                label="Go back through everything, not just new uploads"
                note="Millions of rows. Overrides the box above."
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
            {/* The one chip that says what is NOT looked at. Without it a
                reviewer reads an empty worklist as "nothing was filed" when it
                means "nothing of this kind was filed". */}
            {status?.account_type_id > 0 && (
              <Chip label="only">
                {status.account_type_title || `type ${status.account_type_id}`}
              </Chip>
            )}
          </div>

          {status && !status.judging && (
            <Notice tone="warn">
              Model off — the fixed thresholds decide. Set <strong>JUDGE_ENABLED</strong>.
            </Notice>
          )}
          {status && !status.saving && (
            <Notice tone="warn">No record database — nothing is kept.</Notice>
          )}
          {!live && <Notice tone="warn">Not answering — cannot be started.</Notice>}
          {error && <Notice tone="bad">{error}</Notice>}
          {status?.error && <Notice tone="bad">{status.error}</Notice>}
        </Section>

        <div className="flex flex-col gap-4 min-w-0">
          {/* What this session has done. Counters and not a bar: a session has no
              end to be a fraction of. The bar in the card below is over the
              backlog, which does — and only while there is one. */}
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

                {/* The card's only moving part, and the reason it moves: every
                    counter on this screen can sit still for a minute of honest
                    work — one upload with ten neighbours takes about that — and a
                    still card is indistinguishable from a dead loop.

                    Two bars because there are two questions and one bar cannot
                    answer both. The top one is the worklist and moves once per
                    upload; the bottom one is the upload in hand and moves several
                    times a minute. A watcher a long way behind and a watcher stuck
                    on one photograph both leave the top bar still — only the
                    bottom one tells them apart. The captions carry the backlog and
                    the step, so the chips that used to state them are gone rather
                    than repeated underneath. */}
                <div className="flex flex-col gap-3">
                  <ActivityBar
                    value={share}
                    quiet={waiting}
                    left={
                      behind > 0
                        ? `The worklist — up to ${count(behind)} still to go`
                        : waiting
                          ? "The worklist — caught up with the table"
                          : "The worklist — nothing queued behind this one"
                    }
                    right={share == null ? "" : `${Math.round(share * 100)}%`}
                  />

                  {/* Only while something is in flight. Between uploads there is
                      no second thing happening, and an empty bar left on screen
                      would be describing the last upload rather than this one. */}
                  {status?.step && (
                    <ActivityBar
                      value={status.step_share ?? null}
                      left={`This upload — ${STEP_WORD[status.step] || status.step}`}
                      right={
                        status.step_total > 0
                          ? `${count(status.step_done || 0)} / ${count(status.step_total)}`
                          : status.step_share == null
                            ? ""
                            : `${Math.round(status.step_share * 100)}%`
                      }
                    />
                  )}
                </div>

                <div className="flex flex-wrap gap-1.5">
                  <Chip label="checked">{count(status?.polls || 0)} times</Chip>
                  <Chip label="up to visit">{status?.watermark ?? EMPTY}</Chip>
                  {status?.failed > 0 && <Chip label="failed">{count(status.failed)}</Chip>}
                  {status?.skipped > 0 && (
                    <Chip label="not this kind">{count(status.skipped)} skipped</Chip>
                  )}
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
                    <span className="font-semibold">Nothing coming in.</span>{" "}
                    {status?.source === "decoy"
                      ? "Everything filed has been gone through. File another on Decoy upload."
                      : `Last photo the CRM received was ${shortDate(status.source_newest_at)}.`}
                  </Notice>
                )}
              </>
            ) : (
              <p className="m-0 text-xs text-muted-foreground">
                Not watching.
                {status?.source_newest_at
                  ? ` CRM last received a photo ${shortDate(status.source_newest_at)}.`
                  : ""}
              </p>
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
              ? "Nothing since this session started. Watching — new photos appear here as they're filed."
              : "Nothing yet. Start the watcher and photos filed from then on appear here."
          }
        />

        <div className="px-6 py-3.5 border-t border-divider flex items-center justify-between gap-3 flex-wrap">
          <span className="text-[11px] text-muted-foreground">
            One row per photo. The verdicts are on <strong>Verdict</strong>.
          </span>
          <span className="ml-auto mr-2 text-[11px] text-muted-foreground tabular-nums shrink-0">
            {total ? `${offset + 1}–${Math.min(offset + PAGE, total)} of ${count(total)}` : null}
          </span>
          <Pager total={total} limit={PAGE} offset={offset} onOffset={setOffset} />
        </div>
      </Section>
    </div>
  );
}
