/**
 * Fraud results: what the checks found.
 *
 * The Ingest check screen spends the money and reports the run; this screen reads
 * the answers back out of `image_matches` and sorts them into the three outcomes a
 * reviewer acts on. It is the second half of one screen pair, which is why the run
 * that just finished is the default scope — "the results for that" is the question
 * being asked, not "every check ever made".
 *
 * ─── Why this is not Match history ───────────────────────────────────────────
 * Both read the same table. History answers *what has run* — a log, newest first,
 * one row per check, no opinion. This answers *what was found*: the band leads, the
 * scores sit beside it, and the flagged rows can be isolated. The same row is in
 * both, and that is correct — the log is the record, and these are two questions
 * about it.
 *
 * ─── The bands ───────────────────────────────────────────────────────────────
 * Each check carries the bar it was decided at, so the band is read per row against
 * `threshold` rather than against one number chosen here. A run at 0.90 and a run at
 * 0.95 therefore band correctly in the same table.
 *
 *   flagged  at or above its own bar — the corpus already holds this picture
 *   near     within NEAR_MARGIN below the bar — close enough to look at
 *   clear    further below than that — nothing like it is indexed
 *
 * `near` exists because 0.88 against a 0.90 bar is not "not found", and a screen
 * that says so twice a day gets ignored. Nothing here is a verdict: the finding is
 * a similarity, and the call on what it means is the reviewer's.
 *
 * ─── When the log is not recording ───────────────────────────────────────────
 * `image_matches` is written whenever RECORD_DB_HOST *or* RECORD_DB_PATH is set —
 * the second is a local SQLite file and is the default, so most installs do record.
 * The log is off only when both are blank, which is legitimate: the service still
 * ingests and still matches, it simply keeps no record. A write can also just fail
 * — an unwritable file, a server that went away — and that is swallowed as a
 * warning by design. Either way the check happened, the answer came back, and
 * `GET /main/matches` has nothing to say about it.
 *
 * So the run's own response is the fallback: it already carries every row this
 * table draws. The log is preferred whenever it holds the run, because it is the
 * durable copy; the fallback is announced on screen rather than passed off as the
 * log, because rows that vanish on reload are not a record and must not look like
 * one.
 */
import { useCallback, useEffect, useMemo, useState } from "react";

import DataTable, { nextSort } from "../components/DataTable.jsx";
import {
  Chip,
  Endpoint,
  Eyebrow,
  GhostButton,
  MixBar,
  Notice,
  SearchInput,
  Section,
  Segmented,
  Stat,
  StatRow,
} from "../components/ui.jsx";
import { getMatches } from "../api.js";
import { FRAUD_COLUMNS } from "../lib/fields.js";
import { count, dayOnly, usd } from "../lib/format.js";

/** How far below its own bar a score is still worth surfacing. */
const NEAR_MARGIN = 0.05;

const BANDS = [
  { value: "all", label: "All" },
  { value: "flagged", label: "Flagged" },
  { value: "self", label: "Same link" },
  { value: "near", label: "Near" },
  { value: "clear", label: "Clear" },
  { value: "none", label: "No candidates" },
];

/** Which band one folded check falls in, against the bar it was decided at. */
function bandOf(row) {
  const score = row.best_score;
  // No candidate at all — an empty corpus, or a filter that matched nothing. Not
  // "clear", which asserts that something was looked at and did not match.
  if (score === null || score === undefined) return "none";
  // Its own band, and tested before "flagged": the check really did clear its bar,
  // so every score-based test below would call this a duplicate — but the thing it
  // matched was the query's own link, already in the corpus. That is the image
  // finding itself and it is not a finding at all. `same_url` comes off the API,
  // which derives it per row from the two stored URLs plus the score, so checks
  // logged before this existed band correctly too.
  if (row.same_url) return "self";
  const bar = row.threshold || 0;
  if (row.primary_match_found || score >= bar) return "flagged";
  if (score >= bar - NEAR_MARGIN) return "near";
  return "clear";
}

/**
 * One row per `match_id`, built from that check's rank-0 candidate.
 *
 * The same fold as the History screen's, for the same reason: the log's grain is
 * one row per candidate, which is what an auditor joins on, and the interesting
 * version of the data should not be the one you cannot get. The best candidate is
 * chosen rather than assumed — a filtered page can start mid-ranking.
 */
function foldChecks(records) {
  const checks = new Map();
  for (const row of records) {
    const key = row.match_id || row.match_row_id;
    const existing = checks.get(key);
    if (!existing || row.candidate_rank < existing.candidate_rank) checks.set(key, row);
  }
  return Array.from(checks.values()).map((row) => {
    const folded = {
      checked_at: row.checked_at,
      // Where the match was found, derived rather than stored: a batch sibling was
      // never ingested, so it is the one candidate with no ingest timestamp. The
      // API records the same fact in `metadata_json`, but this reads it off a
      // column instead of parsing JSON on every row.
      matched_in: row.same_url
        ? "self"
        : row.primary_match_found
          ? row.candidate_ingested_at
            ? "corpus"
            : "batch"
          : "",
      // Straight from the API, which derives it from the stored query_url,
      // candidate_url and score — so it is available for every row already logged.
      same_url: row.same_url,
      match_id: row.match_id,
      query_image_id: row.query_image_id,
      query_url: row.query_url,
      candidate_image_id: row.candidate_image_id,
      candidate_url: row.candidate_url,
      candidate_ingested_at: row.candidate_ingested_at,
      total_candidates: row.total_candidates,
      // A check that found nothing writes one row with no candidate, and the log's
      // score column is NOT NULL so that absence is stored as 0. Drawn as 0.0000 it
      // reads as "we compared it and it scored zero", which is a different and
      // false statement — an em dash is the honest one.
      best_score: row.candidate_image_id ? row.image_score : null,
      scene_score: row.scene_score,
      agreement: row.agreement,
      threshold: row.threshold,
      primary_match_found: row.primary_match_found,
      verdict: row.verdict,
      ranked_by: row.ranked_by,
      total_tokens: row.total_tokens,
      cost_usd: row.cost_usd,
      message: row.message,
    };
    return { ...folded, band: bandOf(folded) };
  });
}

/**
 * The run's own rows, in the same shape the fold produces.
 *
 * One mapping, not a second table: `VisitCheckResult` and a folded log row answer
 * the same questions under different names, so this renames and the rest of the
 * screen cannot tell which source it is drawing. Only checked links appear — a link
 * skipped as a repeat or one that would not download is a fact about the run, which
 * is the other screen's job to report, and neither is a finding.
 */
function fromRun(run) {
  if (!run?.results?.length) return [];
  return run.results
    .filter((row) => row.status === "checked")
    .map((row) => {
      const folded = {
        // Stamped by the screen that ran it. The response carries no timestamp of
        // its own, because the row it writes to the log is where `checked_at`
        // comes from — and that is exactly the row this stands in for.
        checked_at: run.ran_at || null,
        // Carried, not derived: the response says so outright.
        matched_in: row.matched_in || "",
        same_url: !!row.self_match,
        match_id: row.match_id || "",
        query_image_id: row.query_image_id,
        query_url: row.source_url,
        candidate_image_id: row.closest_image_id,
        candidate_url: row.closest_url,
        candidate_ingested_at: row.closest_ingested_at,
        total_candidates: row.total_candidates,
        best_score: row.best_score,
        scene_score: row.scene_score,
        agreement: row.agreement,
        threshold: row.threshold,
        primary_match_found: row.primary_match_found,
        verdict: row.verdict,
        ranked_by: row.ranked_by,
        total_tokens: row.usage?.total_tokens ?? 0,
        cost_usd: row.usage?.cost_usd ?? 0,
        message: row.message,
      };
      return { ...folded, band: bandOf(folded) };
    });
}

export default function FraudResultsPage({ baseUrl, live, revision, checkRun, onOpenMatch }) {
  const [records, setRecords] = useState([]);
  const [totals, setTotals] = useState(null);
  const [error, setError] = useState("");
  const [filter, setFilter] = useState("");
  const [band, setBand] = useState("all");
  const [sort, setSort] = useState({ key: "best_score", dir: "desc" });

  // A run this session is what "this run" means. Its `match_ids` narrow the log to
  // it; its `results` are what stands in when the log holds nothing. Either is
  // enough for the scope to mean something — which matters, because an install with
  // no record database at all returns no `match_ids`.
  const runIds = useMemo(() => new Set(checkRun?.match_ids || []), [checkRun]);
  const runRows = useMemo(() => fromRun(checkRun), [checkRun]);
  const hasRun = runIds.size > 0 || runRows.length > 0;
  const [scope, setScope] = useState(hasRun ? "run" : "all");

  // A fresh run re-points the scope at itself: the reviewer pressed the button on
  // the other screen and came here to see that result.
  useEffect(() => {
    if (hasRun) setScope("run");
  }, [checkRun, hasRun]);

  const load = useCallback(() => {
    if (!live) {
      setRecords([]);
      return;
    }
    getMatches(baseUrl, { limit: 1000 })
      .then((body) => {
        setRecords(body.records || []);
        setTotals(body.totals || null);
        setError("");
      })
      .catch((exc) => {
        setRecords([]);
        setError(exc.message);
      });
  }, [baseUrl, live]);

  useEffect(load, [load, revision]);

  const checks = useMemo(() => foldChecks(records), [records]);

  // The log first, always. It is only stood in for when it has nothing to say about
  // what is being asked — and `fromResponse` then says so on screen.
  const [scoped, fromResponse] = useMemo(() => {
    if (scope === "run" && hasRun) {
      const logged = runIds.size ? checks.filter((row) => runIds.has(row.match_id)) : [];
      if (logged.length) return [logged, false];
      return [runRows, runRows.length > 0];
    }
    if (!checks.length && runRows.length) return [runRows, true];
    return [checks, false];
  }, [checks, scope, hasRun, runIds, runRows]);

  const counts = useMemo(() => {
    const out = { flagged: 0, self: 0, near: 0, clear: 0, none: 0, batch: 0 };
    for (const row of scoped) {
      out[row.band] += 1;
      // Counted separately, not banded separately: a reuse inside one window is
      // the same finding as a corpus hit, found by a different route. Where it
      // was found is a column; how serious it is, is the band.
      if (row.matched_in === "batch") out.batch += 1;
    }
    return out;
  }, [scoped]);

  const visible = useMemo(() => {
    let out = scoped;
    if (band !== "all") out = out.filter((row) => row.band === band);
    if (filter.trim()) {
      const needle = filter.trim().toLowerCase();
      out = out.filter((row) => JSON.stringify(row).toLowerCase().includes(needle));
    }
    return out;
  }, [scoped, band, filter]);

  // The server's totals only when the whole log is what is on screen — usage is
  // stamped on every row of a check, so the log de-duplicates it per `match_id` and
  // counts the whole table rather than the 1,000 rows fetched here. Narrowed to one
  // run, or standing in for the log, the sum over what is on screen is the only
  // correct answer.
  const sum = (key) => scoped.reduce((total, row) => total + (row[key] || 0), 0);
  const wholeLog = scope === "all" && !fromResponse;
  const tokens = wholeLog ? (totals?.total_tokens ?? sum("total_tokens")) : sum("total_tokens");
  const spend = wholeLog ? (totals?.total_cost_usd ?? sum("cost_usd")) : sum("cost_usd");

  const total = scoped.length;
  const share = (n) => (total ? n / total : 0);
  const worst = useMemo(
    () =>
      scoped
        .filter((row) => row.band === "flagged")
        .sort((a, b) => (b.best_score || 0) - (a.best_score || 0))[0] || null,
    [scoped]
  );

  return (
    <div className="flex flex-col gap-4">
      <StatRow min="170px">
        <Stat label="Checks" value={count(total)} />
        <Stat label="Already submitted" value={count(counts.flagged)} />
        <Stat
          label="Reused in one window"
          value={count(counts.batch)}
          note={counts.batch ? "same photo, two visits" : undefined}
        />
        {/* Its own tile because it is neither a finding nor a clean result: the
            link found its own copy already in the corpus. Shown rather than
            hidden — "53 of these were the image itself" is a fact about the log,
            and silently dropping them would leave the totals not adding up. */}
        <Stat
          label="Same link"
          value={count(counts.self)}
          note={counts.self ? "found its own copy" : undefined}
          tone="muted"
        />
        <Stat label="Near the bar" value={count(counts.near)} tone="muted" />
        <Stat label="Not found" value={count(counts.clear)} tone="muted" />
        <Stat label="Tokens" value={count(tokens)} />
        <Stat label="Spend" value={usd(spend)} />
      </StatRow>

      {error && <Notice>{error}</Notice>}

      {counts.self > 0 && (
        <Notice tone="warn">
          <strong className="font-semibold">
            {count(counts.self)} check(s) matched their own link, not a duplicate.
          </strong>{" "}
          Each of these scored at or above its bar against a copy of <em>itself</em> already in
          the corpus — the same URL on both sides — so it is the image finding itself and is
          excluded from the flagged count. It happens when a link was indexed by an earlier
          run while the URL log was off, leaving <code className="font-mono">skip_seen</code>{" "}
          nothing to skip on. Use the <em>Same link</em> filter to see them.
        </Notice>
      )}

      {counts.flagged > 0 && (
        <Notice tone="flag">
          <strong className="font-semibold">
            {count(counts.flagged)} of {count(total)} checked selfies were already submitted
          </strong>
          {counts.batch > 0 ? (
            <>
              {" "}
              — {count(counts.batch)} of them reused inside a single window, which the corpus
              search cannot see on its own
            </>
          ) : null}
          {worst ? (
            <>
              {" "}
              — the closest is {worst.best_score?.toFixed(4)} against a{" "}
              {Number(worst.threshold || 0).toFixed(2)} bar, matching{" "}
              {worst.candidate_image_id || "an indexed image"} ingested{" "}
              {dayOnly(worst.candidate_ingested_at)}.
            </>
          ) : null}{" "}
          Similarity is reported, not judged; click a row to re-open the comparison.
        </Notice>
      )}

      {fromResponse ? (
        <Notice tone="warn">
          <strong className="font-semibold">These rows are the run's own answer, not the log.</strong>{" "}
          Nothing has been written to <code className="font-mono">image_matches</code> for them —
          either the log is switched off (both <code className="font-mono">RECORD_DB_PATH</code>{" "}
          and <code className="font-mono">RECORD_DB_HOST</code> blank) or the write failed, which
          the service reports as a warning rather than failing the check. The checks ran and the
          scores are real, but they are held in this page only and go when it reloads. Check the
          service log, or read these off the Ingest check screen before leaving it.
        </Notice>
      ) : scope === "run" && runIds.size ? (
        <Notice tone="ok">
          Showing the {count(runIds.size)} check(s) from the last Ingest check run
          {checkRun?.threshold !== undefined
            ? `, decided at a ${Number(checkRun.threshold).toFixed(2)} bar`
            : ""}
          . Switch to <em>All checks</em> for everything the match log holds.
        </Notice>
      ) : null}

      {total > 0 && (
        <Section title="How the checks came out" aside={<Eyebrow>share of {count(total)}</Eyebrow>}>
          <MixBar label="Already in corpus — at or above its own bar" share={share(counts.flagged)} />
          <MixBar
            label={`Near the bar — within ${NEAR_MARGIN.toFixed(2)} of it`}
            share={share(counts.near)}
          />
          <MixBar label="Not found — nothing indexed looks like it" share={share(counts.clear)} />
          {counts.self > 0 && (
            <MixBar label="Same link — the image found its own copy" share={share(counts.self)} />
          )}
        </Section>
      )}

      <Section
        bodyless
        title={
          <div className="flex items-center gap-2 flex-wrap">
            <Endpoint>GET /api/v1/main/matches</Endpoint>
            <Chip label="rows">{count(visible.length)}</Chip>
          </div>
        }
        aside={
          <div className="flex items-center gap-1.5 flex-wrap min-w-0">
            <Segmented
              options={[
                { value: "run", label: "This run" },
                { value: "all", label: "All checks" },
              ]}
              value={hasRun ? scope : "all"}
              onChange={(next) => hasRun && setScope(next)}
            />
            <Segmented options={BANDS} value={band} onChange={setBand} />
            <SearchInput
              value={filter}
              onChange={setFilter}
              placeholder="Filter by id or URL…"
              className="w-48 min-w-0 max-w-full"
            />
            <GhostButton onClick={load} title="Re-read the match log">
              Refresh
            </GhostButton>
          </div>
        }
      >
        <DataTable
          columns={FRAUD_COLUMNS}
          rows={visible}
          sort={sort}
          onSort={(key) => setSort((current) => nextSort(current, key))}
          onSelectRow={(row) => row.query_url && onOpenMatch?.(row.query_url)}
          rowKey={(row, index) => row.match_id || index}
          maxHeight="66vh"
          emptyMessage={
            !live
              ? "No API is answering at this address."
              : scope === "run" && hasRun
                ? "That run checked nothing — every link was a repeat, or none would download."
                : "No checks have run yet — start on the Ingest check screen."
          }
        />
        <div className="px-6 py-3.5 border-t border-divider text-[11px] text-muted-foreground leading-relaxed">
          One row per check, folded from the closest candidate of each. The band is read against
          that check's own <code className="font-mono">threshold</code>, so runs decided at
          different bars are comparable here. Click a row to reopen it on the Match screen, where
          every candidate it considered and all 55 metafields are.
          {fromResponse
            ? " Source: the run's response — the match log holds nothing for it."
            : hasRun
              ? ""
              : " No run has been made this session, so this is the whole log."}
        </div>
      </Section>
    </div>
  );
}
