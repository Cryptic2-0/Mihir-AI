/**
 * Ingest check: take what Ingest takes, ask the corpus, and then join it.
 *
 * The input panel is Ingest's — the same window over `dealerhistory.selfieimage_s3`
 * or the same single link — because the point of the screen is that a reviewer can
 * describe a batch of visits the way they already know how, and get back what the
 * corpus already holds for it.
 *
 * **What one run writes, in the order it writes it.** This is the screen's whole
 * bargain and it is stated on every tile:
 *
 * 1. **The image file**, as soon as the link downloads. Nothing about the disk
 *    changes what the search returns, so the picture does not wait on a model
 *    call that might not answer.
 * 2. **The Pinecone vectors and the URL-log row**, after that image's own search
 *    and never before — an image indexed first comes back as its own nearest
 *    neighbour at 1.0 and pushes every real candidate one place down.
 * 3. **The match log**, last: after the run has also been compared against
 *    itself, so the recorded verdict is the one the reviewer was actually given
 *    rather than one that was then overturned.
 *
 * Three rules this screen exists to make visible:
 *
 * 1. **The run is checked against itself as well as against the corpus.** The
 *    window's own images are not in the corpus at the moment they are searched,
 *    so one photograph submitted for two visits inside the same window is
 *    invisible to the corpus search. Those are the `batch` rows, and they are
 *    counted in their own tile because a single "flagged" number would hide the
 *    half of the answer only this run can produce.
 * 2. **A repeated URL is not re-checked.** The same link twice in a window, or one
 *    the URL log has already seen, comes back as a `skipped` row and costs nothing.
 *    It is shown rather than dropped, because "ignored 40 of these" is a fact about
 *    the run and an absence cannot state it.
 * 3. **The bar is reported, not hidden.** Every row carries the threshold it was
 *    decided at, so a run at 0.90 and a run at 0.95 are never two rows that look
 *    the same.
 *
 * The estimate above the button comes from `GET /main/db/links`, priced with the
 * same code the ceiling then enforces — the ingest expectation, which is the
 * closest honest number for a check: the same vision probe and image embed, plus a
 * scene-comparison embed, and the second reading indexing costs.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import DataTable, { nextSort } from "../components/DataTable.jsx";
import {
  Badge,
  Chip,
  Endpoint,
  Eyebrow,
  Field,
  GhostButton,
  ImageFrame,
  Notice,
  PrimaryButton,
  Progress,
  SearchInput,
  Section,
  Segmented,
  Slider,
  Stat,
  StatRow,
  Toggle,
  areaClass,
  fieldClass,
} from "../components/ui.jsx";
import { getDbLinks, runDbCheck, runMatch } from "../api.js";
import { CHECK_COLUMNS } from "../lib/fields.js";
import { count, dayOnly, usd } from "../lib/format.js";

const MODES = [
  { value: "all", label: "Check all" },
  { value: "single", label: "Check single" },
];

const ALT_CHOICES = [3, 5, 10, 20].map((n) => ({ value: n, label: String(n) }));

function today(offsetDays = 0) {
  const date = new Date();
  date.setDate(date.getDate() + offsetDays);
  return date.toISOString().slice(0, 10);
}

/** Now, as a SQL `TIMESTAMP` literal — the spelling every timestamp in this app
 *  is in, so a stamped row and a logged one are the same string. */
function sqlNow() {
  return new Date().toISOString().replace("T", " ").slice(0, 19);
}

/**
 * One single-link match, flattened into the row the batch table draws.
 *
 * So the two modes produce one table rather than two. The server already returns
 * this shape for a batch; a single check returns the full `MainMatchResponse`, and
 * this is the narrowing — the same fields, read off the richer answer.
 */
function rowFromMatch(link, result) {
  const closest = result.primary_match || result.alternatives?.[0] || null;
  const comparison = closest?.comparison || null;
  // Same shape the batch returns: the primary first when there was one, then the
  // rest. `/main/match` splits them into two fields; the table wants one list.
  const ranked = result.primary_match
    ? [result.primary_match, ...(result.alternatives || [])]
    : result.alternatives || [];
  return {
    candidates: ranked.map((candidate, rank) => ({
      rank,
      image_id: candidate.image_id,
      url: candidate.url,
      score: candidate.score,
      is_primary: rank === 0 && !!result.primary_match,
      in_corpus: true,
      ingested_at: candidate.ingest?.ingested_at || null,
      scene_score: candidate.comparison?.scene_score ?? null,
      agreement: candidate.comparison?.agreement ?? null,
      combined_score: candidate.comparison?.combined_score ?? null,
    })),
    source_url: link,
    status: "checked",
    query_image_id: result.query?.image_id || "",
    verdict: result.primary_match_found ? "match" : "no_match",
    primary_match_found: !!result.primary_match_found,
    // A single check has no batch to compare against, so a match here is always
    // against something already indexed.
    matched_in: result.primary_match_found ? "corpus" : "",
    best_score: result.best_score ?? null,
    threshold: result.threshold ?? null,
    closest_image_id: closest?.image_id || "",
    closest_url: closest?.url || null,
    closest_ingested_at: closest?.ingest?.ingested_at || null,
    scene_score: comparison?.scene_score ?? null,
    agreement: comparison?.agreement ?? null,
    combined_score: comparison?.combined_score ?? null,
    total_candidates: result.total_candidates ?? 0,
    ranked_by: result.ranked_by || "",
    // `index_query` is never set on this screen, and a single match keeps no
    // file, so both saves are honestly false rather than absent — an empty cell
    // reads as "unknown", which is not what happened.
    indexed: false,
    stored_locally: false,
    match_id: result.match_id || null,
    usage: result.usage || null,
    message: result.message || "",
  };
}

export default function IngestCheckPage({ baseUrl, live, onChanged, onCheckRun, onOpenMatch }) {
  const [mode, setMode] = useState("all");

  // The window — the same fields, in the same order, as Ingest.
  const [dateFrom, setDateFrom] = useState(today(-7));
  const [dateTo, setDateTo] = useState(today());
  const [postUser, setPostUser] = useState("");
  const [limit, setLimit] = useState(100);
  const [maxCost, setMaxCost] = useState(0.5);
  const [concurrency, setConcurrency] = useState(3);

  // The single link.
  const [singleUrl, setSingleUrl] = useState("");

  // What the check itself is decided by.
  const [threshold, setThreshold] = useState(0.9);
  const [alternatives, setAlternatives] = useState(5);
  const [compareScene, setCompareScene] = useState(true);
  const [indexAfter, setIndexAfter] = useState(true);
  // On, and sent explicitly rather than left to STORE_IMAGE_FILES: a reviewer
  // opening a flagged row a month from now needs the picture, and the S3 links
  // these come from are the kind that expire.
  const [storeFiles, setStoreFiles] = useState(true);
  const [skipSeen, setSkipSeen] = useState(true);
  const [filterMeta, setFilterMeta] = useState("{}");
  const [dryRun, setDryRun] = useState(false);

  const [window_, setWindow] = useState(null);
  const [windowError, setWindowError] = useState("");
  const [running, setRunning] = useState(false);
  const [progress, setProgress] = useState(0);
  const [outcome, setOutcome] = useState(null);
  const [error, setError] = useState("");

  const [rows, setRows] = useState([]);
  const [filter, setFilter] = useState("");
  const [flaggedOnly, setFlaggedOnly] = useState(false);
  const [sort, setSort] = useState({ key: "best_score", dir: "desc" });
  // The row whose candidates are open below the table.
  const [selected, setSelected] = useState(null);

  const tick = useRef(null);

  // --- what the window holds ---------------------------------------------------

  useEffect(() => {
    if (!live || mode !== "all") return undefined;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      // `scene` prices the vision probe, which for a check is the scene
      // comparison. Same flag, same arithmetic as Ingest.
      getDbLinks(
        baseUrl,
        {
          date_from: dateFrom,
          date_to: dateTo,
          post_user: postUser,
          limit,
          scene: compareScene,
          // Indexing reads each image a second time, so it doubles the price. The
          // server applies that, not this screen, so the estimate and the ceiling
          // cannot disagree.
          index: indexAfter,
        },
        controller.signal
      )
        .then((body) => {
          setWindow(body);
          setWindowError("");
        })
        .catch((exc) => {
          if (controller.signal.aborted) return;
          setWindow(null);
          setWindowError(exc.message);
        });
    }, 300);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [baseUrl, live, mode, dateFrom, dateTo, postUser, limit, compareScene, indexAfter]);

  // --- running it -------------------------------------------------------------

  const batchSize = mode === "all" ? (window_ ? window_.selected : Number(limit) || 0) : 1;
  const perImage = window_?.cost_per_image_usd;
  const estimate = window_ ? window_.expected_cost_usd : perImage ? perImage * batchSize : null;

  const startTicking = useCallback(() => {
    setProgress(4);
    tick.current = setInterval(() => setProgress((p) => Math.min(96, p + 6)), 180);
  }, []);

  const stopTicking = useCallback(() => {
    if (tick.current) clearInterval(tick.current);
    tick.current = null;
    setProgress(100);
    setTimeout(() => {
      setRunning(false);
      setProgress(0);
    }, 400);
  }, []);

  useEffect(() => () => tick.current && clearInterval(tick.current), []);

  async function run() {
    if (running) return;
    setError("");
    setOutcome(null);
    // The open candidate rail belongs to the previous run's row.
    setSelected(null);
    setRunning(true);
    startTicking();
    try {
      if (mode === "all") {
        const body = await runDbCheck(baseUrl, {
          date_from: dateFrom,
          date_to: dateTo,
          post_user: postUser,
          limit,
          max_cost: maxCost,
          concurrency,
          alternatives,
          threshold,
          filter_metadata: filterMeta || "{}",
          compare_scene: compareScene,
          index: indexAfter,
          store_files: storeFiles,
          skip_seen: skipSeen,
          dry_run: dryRun,
        });
        setRows(body.results || []);
        setOutcome(body);
        // Handed to the shell so Fraud results can scope itself to this run.
        // Sent even for a dry run, whose `match_ids` are empty — that is the
        // honest handoff, and the other screen says "nothing was checked".
        //
        // `ran_at` is stamped here because the response carries no timestamp of
        // its own: the row it writes to the match log is where `checked_at` comes
        // from, and on an install with no record database that row does not
        // exist — which is exactly when the other screen falls back to these.
        onCheckRun?.({ ...body, ran_at: sqlNow() });
      } else if (dryRun) {
        setOutcome({
          dry_run: true,
          message: `One image would be checked at about ${usd(perImage || 0, 6)}. Nothing was fetched.`,
        });
      } else {
        const body = await runMatch(baseUrl, {
          url: singleUrl.trim(),
          alternatives,
          threshold,
          filter_metadata: filterMeta || "{}",
          compare_scene: compareScene,
          // Never on this screen. A check that indexed its own query would make
          // the next check of the same link a guaranteed duplicate.
          index_query: false,
        });
        const row = rowFromMatch(singleUrl.trim(), body);
        setRows([row]);
        // One check, reported in the shape a batch of one would have reported it,
        // so both modes hand the same object on and the other screen has no idea
        // which one produced it.
        const single = {
          dry_run: false,
          threshold: body.threshold,
          results: [row],
          total_checked: 1,
          total_flagged: body.primary_match_found ? 1 : 0,
          total_in_corpus: body.primary_match_found ? 1 : 0,
          total_batch_duplicates: 0,
          // One image is not a batch, so the question does not arise — and
          // `false` here would raise a warning about a comparison that was never
          // relevant.
          batch_compared: true,
          // A single check writes neither vector nor file — see `index_query`
          // below — and says so, rather than leaving the two tiles blank.
          indexed: false,
          total_indexed: 0,
          stored_files: false,
          total_stored: 0,
          total_clear: body.primary_match_found ? 0 : 1,
          total_failed: 0,
          duplicates_ignored: 0,
          match_ids: body.match_id ? [body.match_id] : [],
          usage: body.usage,
          message: body.message,
        };
        setOutcome(single);
        onCheckRun?.({ ...single, ran_at: sqlNow() });
      }
      onChanged();
    } catch (exc) {
      setError(exc.message);
    } finally {
      stopTicking();
    }
  }

  // --- the table ---------------------------------------------------------------

  const visible = useMemo(() => {
    let out = rows;
    if (flaggedOnly) out = out.filter((row) => row.primary_match_found);
    if (filter.trim()) {
      const needle = filter.trim().toLowerCase();
      out = out.filter((row) => JSON.stringify(row).toLowerCase().includes(needle));
    }
    return out;
  }, [rows, filter, flaggedOnly]);

  const buttonLabel = running
    ? "Checking…"
    : dryRun
      ? `Price ${count(batchSize)} check${batchSize === 1 ? "" : "s"}`
      : mode === "all"
        ? `Check ${count(batchSize)} image${batchSize === 1 ? "" : "s"}`
        : "Check 1 image";

  const overCeiling =
    mode === "all" && window_ && Number(maxCost) > 0 && window_.worst_case_cost_usd > Number(maxCost);

  const flagged = outcome?.total_flagged ?? 0;
  const batchDuplicates = outcome?.total_batch_duplicates ?? 0;

  return (
    <div className="flex flex-col gap-6">
      {/* `xl:` not `lg:` — see the note on the same grid in MatchPage. */}
      <div className="grid grid-cols-1 xl:grid-cols-[minmax(340px,380px)_minmax(0,1fr)] gap-6 items-start">
        <div className="flex flex-col gap-4">
          <Section
            title="Source"
            aside={<Endpoint>{mode === "all" ? "POST /main/db/check" : "POST /main/match"}</Endpoint>}
          >
            <Segmented options={MODES} value={mode} onChange={setMode} className="w-full" />

            {mode === "all" ? (
              <>
                <p className="m-0 text-xs text-muted-foreground leading-relaxed">
                  Reads <code className="font-mono">dealerhistory.selfieimage_s3</code> from the
                  visits DB, newest first, and checks each link against the corpus.{" "}
                  <strong className="font-semibold text-foreground">Nothing is indexed.</strong>
                </p>

                <div className="flex gap-2">
                  <Field label="From date">
                    <input
                      type="date"
                      value={dateFrom}
                      onChange={(event) => setDateFrom(event.target.value)}
                      className={fieldClass}
                    />
                  </Field>
                  <Field label="To date">
                    <input
                      type="date"
                      value={dateTo}
                      onChange={(event) => setDateTo(event.target.value)}
                      className={fieldClass}
                    />
                  </Field>
                </div>

                <Field label="post_user — blank for every user">
                  <input
                    value={postUser}
                    onChange={(event) => setPostUser(event.target.value)}
                    placeholder="all users"
                    spellCheck="false"
                    className={fieldClass}
                  />
                </Field>

                <div className="flex gap-2">
                  <Field label="limit">
                    <input
                      type="number"
                      min="1"
                      value={limit}
                      onChange={(event) => setLimit(Number(event.target.value))}
                      className={`${fieldClass} tabular-nums`}
                    />
                  </Field>
                  <Field label="max-cost $">
                    <input
                      type="number"
                      step="0.05"
                      min="0"
                      value={maxCost}
                      onChange={(event) => setMaxCost(Number(event.target.value))}
                      className={`${fieldClass} tabular-nums`}
                    />
                  </Field>
                  <Field label="concurrency">
                    <input
                      type="number"
                      min="1"
                      max="64"
                      value={concurrency}
                      onChange={(event) => setConcurrency(Number(event.target.value))}
                      className={`${fieldClass} tabular-nums`}
                    />
                  </Field>
                </div>

                <div className="flex items-center justify-between gap-2 px-3 py-2.5 rounded-md border border-border bg-subtle">
                  <span className="text-xs text-muted-foreground">Links matching this window</span>
                  <span className="font-mono tabular-nums text-[13px] font-semibold">
                    {window_ ? count(window_.total) : "—"}
                  </span>
                </div>

                {windowError && <Notice tone="warn">{windowError}</Notice>}
              </>
            ) : (
              <Field label="Image URL" hint="One link. It is embedded, compared and dropped.">
                <textarea
                  value={singleUrl}
                  onChange={(event) => setSingleUrl(event.target.value)}
                  rows={3}
                  spellCheck="false"
                  placeholder="https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/…"
                  className={areaClass}
                />
              </Field>
            )}
          </Section>

          <Section title="What counts as a duplicate">
            <Field
              label="Possible-duplicate threshold"
              hint="A link whose closest candidate scores at or above this is reported as already in the corpus. Sent as `threshold`, so it is also the bar written to the match log."
            >
              <Slider value={threshold} onChange={setThreshold} min={0} max={1} step={0.01} />
            </Field>

            <Field label="Candidates to consider per check">
              <Segmented
                options={ALT_CHOICES}
                value={alternatives}
                onChange={setAlternatives}
                className="w-full"
              />
            </Field>

            <Toggle
              label="Save each image to the corpus after checking it"
              note="index · checked first, then written to Pinecone — so it can never be its own match. This is what makes the check cumulative; without it the corpus stays empty and every window comes back clean. Reads each image twice, so it doubles the cost."
              checked={indexAfter}
              onChange={setIndexAfter}
            />
            <Toggle
              label="Keep a copy of each image on the server"
              note="store_files · written the moment the link downloads, before anything is searched, so an image survives a model call that fails. Costs disk, not API calls — and it is what a reviewer opens a month later, when the S3 link has expired."
              checked={storeFiles}
              onChange={setStoreFiles}
            />
            <Toggle
              label="Ignore links already checked or ingested"
              note="skip_seen · the same URL is the same picture; a repeat costs nothing and is reported as skipped"
              checked={skipSeen}
              onChange={setSkipSeen}
            />
            <Toggle
              label="Compare the scene answers"
              note="MATCH_COMPARE_SCENE · re-ranks candidates, one extra call per image"
              checked={compareScene}
              onChange={setCompareScene}
            />
            <Toggle
              label="Dry run"
              note="Price the run, make no API calls"
              checked={dryRun}
              onChange={setDryRun}
            />

            <span className="flex items-center gap-3 mt-1">
              <Eyebrow className="text-muted-foreground/70">Advanced</Eyebrow>
              <span className="flex-1 h-px bg-divider" />
            </span>

            <Field
              label="filter_metadata — optional JSON"
              hint="Narrows every check to vectors whose metadata matches."
            >
              <textarea
                value={filterMeta}
                onChange={(event) => setFilterMeta(event.target.value)}
                rows={2}
                spellCheck="false"
                className={areaClass}
              />
            </Field>
          </Section>

          <Section bodyless className="p-6 flex flex-col gap-3.5">
            <div className="flex items-center justify-between">
              <Eyebrow>Estimated cost</Eyebrow>
              <span className="font-mono tabular-nums text-xl font-bold tracking-tight">
                {dryRun ? "$0.0000" : estimate === null ? "—" : usd(estimate)}
              </span>
            </div>
            <span className="text-[11px] text-muted-foreground leading-relaxed">
              {perImage
                ? `${count(batchSize)} check${batchSize === 1 ? "" : "s"} × ${usd(perImage, 6)} measured` +
                  (compareScene ? " · the scene comparison is most of it" : " · vector only, no vision call")
                : "Connect to the API to price this run."}
              {skipSeen && " · links already seen are skipped before anything is spent"}
              {overCeiling &&
                ` · worst case ${usd(window_.worst_case_cost_usd)} is over the $${Number(maxCost).toFixed(2)} ceiling, so the run will stop early`}
            </span>
            <PrimaryButton
              onClick={run}
              busy={running}
              disabled={!live || (mode === "single" && !singleUrl.trim())}
              title={live ? undefined : "No API is answering at this address"}
            >
              {buttonLabel}
            </PrimaryButton>
            {error && <Notice>{error}</Notice>}
            {outcome?.message && (
              <Notice tone={outcome.dry_run || outcome.total_failed ? "warn" : flagged ? "flag" : "ok"}>
                {outcome.message}
              </Notice>
            )}
          </Section>
        </div>

        <div className="flex flex-col gap-6 min-w-0">
          {/* Counted over this run, not over the whole log: the whole point of the
              screen is what THIS window turned up, and the log's own totals are
              what Fraud results reports. */}
          {/* Two flagged tiles, not one, because they are two different findings:
              a picture indexed on an earlier day, and a picture submitted twice
              inside this one window. The second is invisible to the corpus search
              — a check indexes nothing — so a single "flagged" count would hide
              the half of the answer that only this run can produce. */}
          <StatRow min="150px">
            <Stat label="Checked" value={count(outcome?.total_checked ?? 0)} />
            <Stat label="Already in corpus" value={count(outcome?.total_in_corpus ?? 0)} />
            <Stat label="Reused in this window" value={count(batchDuplicates)} />
            <Stat label="Not found" value={count(outcome?.total_clear ?? 0)} tone="muted" />
            <Stat
              label="Indexed"
              value={count(outcome?.total_indexed ?? 0)}
              note={outcome?.indexed === false ? "index off" : undefined}
            />
            {/* Its own tile, not folded into "Indexed": the two saves happen at
                different moments and either can be off on its own, so one number
                covering both would be unreadable the moment they disagreed. */}
            <Stat
              label="Saved to disk"
              value={count(outcome?.total_stored ?? 0)}
              note={outcome?.stored_files === false ? "copies off" : undefined}
            />
            <Stat label="Repeats ignored" value={count(outcome?.duplicates_ignored ?? 0)} tone="muted" />
            <Stat
              label="Failed"
              value={count((outcome?.total_failed ?? 0) + (outcome?.total_index_failed ?? 0))}
              tone={outcome?.total_failed || outcome?.total_index_failed ? "danger" : "muted"}
            />
            <Stat label="Spend" value={usd(outcome?.usage?.cost_usd ?? 0)} />
          </StatRow>

          {flagged > 0 && (
            <Notice tone="flag">
              <strong className="font-semibold">
                {count(flagged)} of {count(outcome.total_checked)} already submitted
              </strong>{" "}
              at or above the {Number(outcome.threshold ?? threshold).toFixed(2)} bar
              {batchDuplicates > 0
                ? ` — ${count(outcome.total_in_corpus ?? 0)} against the corpus, ${count(batchDuplicates)} against another link in this same window`
                : ""}
              . Similarity is reported, not judged — open a row to see what it was compared
              against.
            </Notice>
          )}

          {outcome && outcome.batch_compared === false && (
            <Notice tone="warn">
              The images in this run were <strong className="font-semibold">not</strong> compared
              against each other — the run is larger than <code className="font-mono">BATCH_COMPARE_MAX</code>.
              A photograph submitted twice inside this window would not have been found. Lower the
              limit, or raise the ceiling.
            </Notice>
          )}

          {outcome?.stopped_early && (
            <Notice tone="warn">
              The ${Number(maxCost).toFixed(2)} ceiling ended this run with{" "}
              {count(outcome.skipped)} link(s) unattempted. Nothing beyond it was downloaded.
            </Notice>
          )}

          <Section
            bodyless
            title={
              <div className="flex items-center gap-2">
                <h2 className="m-0 text-sm font-semibold text-foreground/85">This run</h2>
                <Chip label="rows">{count(visible.length)}</Chip>
                {outcome?.dry_run && <Badge word="skipped">dry run</Badge>}
              </div>
            }
            aside={
              <div className="flex items-center gap-1.5 flex-wrap min-w-0">
                <GhostButton
                  active={flaggedOnly}
                  onClick={() => setFlaggedOnly((on) => !on)}
                  title="Only links the corpus already holds"
                >
                  Flagged only
                </GhostButton>
                <SearchInput
                  value={filter}
                  onChange={setFilter}
                  placeholder="Filter rows…"
                  className="w-44 min-w-0 max-w-full"
                />
              </div>
            }
          >
            {running && <Progress value={progress} />}
            <DataTable
              columns={CHECK_COLUMNS}
              rows={visible.map((row) => ({
                ...row,
                __selected: row.source_url === selected?.source_url,
              }))}
              sort={sort}
              onSort={(key) => setSort((current) => nextSort(current, key))}
              onSelectRow={(row) => setSelected(row)}
              rowKey={(row, index) => `${row.source_url || index}`}
              maxHeight="46vh"
              emptyMessage={
                live ? "Nothing has been checked yet." : "No API is answering at this address."
              }
            />
            {/* Every clause is a ternary rather than a `&&`: `{0 && "…"}` renders a
                literal 0 in JSX, and half of these test a count. */}
            <div className="px-6 py-3.5 border-t border-divider text-[11px] text-muted-foreground leading-relaxed">
              Click a row to see what it was compared against, below.
              {outcome?.match_ids?.length
                ? ` This run wrote ${count(outcome.match_ids.length)} check(s) to the match log; Fraud results reads them back.`
                : ""}
              {rows.some((row) => row.status === "skipped")
                ? " A skipped row was never fetched — the same URL had already been seen."
                : ""}
              {outcome?.window
                ? ` Window: ${outcome.window.date_from || "any"} to ${outcome.window.date_to || "any"}.`
                : ""}
            </div>
          </Section>

          {/* The evidence behind a row, and it is drawn for a clean row as readily
              as for a flagged one: the bar sets the flag, it does not decide what
              a reviewer is allowed to see. A row reported "not found" is exactly
              the one where "what DID it come closest to" matters. */}
          {selected && (
            <Section
              bodyless
              title={
                <div className="flex items-baseline gap-2.5 flex-wrap">
                  <h2 className="m-0 text-sm font-semibold text-foreground/85">
                    What this link was compared against
                  </h2>
                  <span className="text-xs text-muted-foreground">
                    {selected.candidates?.length
                      ? `${count(selected.candidates.length)} closest, nearest first`
                      : "no candidates — the corpus held nothing to compare"}
                  </span>
                </div>
              }
              aside={
                <div className="flex items-center gap-1.5 flex-wrap">
                  {selected.verdict ? <Badge word={selected.verdict} /> : null}
                  <GhostButton onClick={() => onOpenMatch?.(selected.source_url)}>
                    Open on Match
                  </GhostButton>
                  <GhostButton onClick={() => setSelected(null)}>Close</GhostButton>
                </div>
              }
            >
              <div className="scroll-thin flex gap-4 p-6 overflow-x-auto">
                {/* The query first, unranked and unscored, so the comparison has a
                    left-hand side. */}
                <div className="shrink-0 w-[152px] min-w-0 flex flex-col gap-1.5 p-2 rounded-lg border border-border bg-subtle">
                  <ImageFrame src={selected.source_url} alt="" tag="CHECKED" className="rounded-sm" maxHeight="none" />
                  <span className="font-mono text-[10px] text-muted-foreground truncate">
                    {selected.query_image_id || "—"}
                  </span>
                  {/* What became of this picture, both halves of it, because
                      "indexed" alone leaves the reviewer asking whether the
                      bytes are still reachable once the S3 link dies. */}
                  <span className="text-[10px] text-muted-foreground truncate">
                    {selected.indexed ? "indexed after the check" : "not indexed"}
                    {selected.stored_locally ? " · copy on server" : ""}
                  </span>
                </div>

                {(selected.candidates || []).length === 0 && (
                  <span className="self-center text-xs text-muted-foreground">
                    Nothing to compare against yet — the corpus is empty. Once this run has
                    indexed these images, later windows will have something to match.
                  </span>
                )}

                {(selected.candidates || []).map((candidate) => (
                  <button
                    key={`${candidate.rank}-${candidate.image_id}`}
                    type="button"
                    onClick={() => candidate.url && onOpenMatch?.(candidate.url)}
                    title={candidate.url || ""}
                    className={`shrink-0 w-[152px] min-w-0 overflow-hidden flex flex-col gap-1.5 text-left p-2 rounded-lg border cursor-pointer transition-colors ${
                      candidate.is_primary
                        ? "bg-primary/10 border-primary"
                        : "bg-card border-border hover:border-muted-foreground/40"
                    }`}
                  >
                    <div className="relative">
                      <ImageFrame src={candidate.url} alt="" className="rounded-sm" maxHeight="none" />
                      <span
                        className={`absolute top-1.5 left-1.5 px-1.5 py-0.5 rounded-sm text-[9.5px] font-semibold tracking-wide ${
                          candidate.is_primary
                            ? "bg-primary text-primary-foreground"
                            : "bg-black/55 text-white"
                        }`}
                      >
                        {candidate.is_primary ? "MATCH" : `#${candidate.rank + 1}`}
                      </span>
                    </div>
                    <div className="flex items-baseline justify-between gap-1.5">
                      <span className="font-mono tabular-nums text-base font-bold tracking-tight">
                        {candidate.score?.toFixed(3)}
                      </span>
                      <span className="text-[10px] uppercase tracking-wide text-muted-foreground">
                        similar
                      </span>
                    </div>
                    <div className="h-1 rounded-full bg-muted overflow-hidden">
                      <div
                        className="h-full rounded-full bg-primary"
                        style={{ width: `${((candidate.score || 0) * 100).toFixed(1)}%` }}
                      />
                    </div>
                    <div className="flex flex-col gap-px min-w-0 overflow-hidden">
                      <span className="block max-w-full font-mono text-[10px] text-muted-foreground truncate">
                        {candidate.image_id}
                      </span>
                      <span className="block max-w-full text-[10px] text-muted-foreground truncate">
                        {candidate.in_corpus
                          ? dayOnly(candidate.ingested_at)
                          : "this run, submitted earlier"}
                      </span>
                    </div>
                  </button>
                ))}
              </div>

              <div className="px-6 py-3.5 border-t border-divider text-[11px] text-muted-foreground leading-relaxed">
                {selected.message}
              </div>
            </Section>
          )}
        </div>
      </div>
    </div>
  );
}
