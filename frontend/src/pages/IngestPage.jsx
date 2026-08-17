/**
 * Ingest: put images into the corpus, and read back what it cost.
 *
 * Two modes over one panel of options. "Ingest all" reads
 * `dealerhistory.selfieimage_s3` through the API's own visit-database route; "Ingest
 * single" posts one link. Both land in the same URL log, which is what the table
 * underneath shows.
 *
 * The estimate above the button is not this screen's arithmetic. It comes from
 * `GET /main/db/links`, which prices the window with the same code the ceiling then
 * enforces — so the number shown before the button and the number spent after it
 * cannot drift apart.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import DataTable, { nextSort } from "../components/DataTable.jsx";
import {
  Chip,
  Endpoint,
  Eyebrow,
  Field,
  Notice,
  PrimaryButton,
  Progress,
  SearchInput,
  Section,
  Segmented,
  Stat,
  StatRow,
  Toggle,
  areaClass,
  fieldClass,
} from "../components/ui.jsx";
import { getDbLinks, getUrls, runDbIngest, runIngest } from "../api.js";
import { URL_COLUMNS } from "../lib/fields.js";
import { count, usd } from "../lib/format.js";

const MODES = [
  { value: "all", label: "Ingest all" },
  { value: "single", label: "Ingest single" },
];

function today(offsetDays = 0) {
  const date = new Date();
  date.setDate(date.getDate() + offsetDays);
  return date.toISOString().slice(0, 10);
}

export default function IngestPage({ baseUrl, live, onChanged, revision }) {
  const [mode, setMode] = useState("all");

  // The window.
  const [dateFrom, setDateFrom] = useState(today(-7));
  const [dateTo, setDateTo] = useState(today());
  const [postUser, setPostUser] = useState("");
  const [limit, setLimit] = useState(250);
  const [maxCost, setMaxCost] = useState(0.5);
  const [concurrency, setConcurrency] = useState(3);

  // The single link.
  const [singleUrl, setSingleUrl] = useState("");
  const [singleId, setSingleId] = useState("");
  const [singleMeta, setSingleMeta] = useState('{"post_user": "", "dealer_id": ""}');

  // The options, shared by both modes. `reset` is only offered on the batch path —
  // emptying the index to add one image is never what anyone meant.
  const [withScene, setWithScene] = useState(true);
  const [storeFiles, setStoreFiles] = useState(false);
  const [dryRun, setDryRun] = useState(false);
  const [reset, setReset] = useState(false);

  const [window_, setWindow] = useState(null);
  const [windowError, setWindowError] = useState("");
  const [running, setRunning] = useState(false);
  const [progress, setProgress] = useState(0);
  const [outcome, setOutcome] = useState(null);
  const [error, setError] = useState("");

  const [rows, setRows] = useState([]);
  const [totals, setTotals] = useState(null);
  const [filter, setFilter] = useState("");
  const [sort, setSort] = useState({ key: "ingested_at", dir: "desc" });

  const tick = useRef(null);

  // --- what the window holds ---------------------------------------------------

  useEffect(() => {
    if (!live || mode !== "all") return undefined;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      getDbLinks(
        baseUrl,
        { date_from: dateFrom, date_to: dateTo, post_user: postUser, limit, scene: withScene },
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
  }, [baseUrl, live, mode, dateFrom, dateTo, postUser, limit, withScene]);

  // --- the URL log ------------------------------------------------------------

  const reload = useCallback(() => {
    if (!live) return;
    getUrls(baseUrl, { limit: 1000 })
      .then((body) => {
        setRows(body.records || []);
        setTotals(body.totals || null);
      })
      .catch(() => {
        setRows([]);
        setTotals(null);
      });
  }, [baseUrl, live]);

  useEffect(reload, [reload, revision]);

  const visible = useMemo(() => {
    if (!filter.trim()) return rows;
    const needle = filter.trim().toLowerCase();
    return rows.filter((row) => JSON.stringify(row).toLowerCase().includes(needle));
  }, [rows, filter]);

  // --- running it -------------------------------------------------------------

  const batchSize = mode === "all" ? (window_ ? window_.selected : Number(limit) || 0) : 1;
  const perImage = window_?.cost_per_image_usd;
  const estimate = window_ ? window_.expected_cost_usd : perImage ? perImage * batchSize : null;

  function startTicking() {
    setProgress(4);
    tick.current = setInterval(() => setProgress((p) => Math.min(96, p + 6)), 180);
  }

  function stopTicking() {
    if (tick.current) clearInterval(tick.current);
    tick.current = null;
    setProgress(100);
    setTimeout(() => {
      setRunning(false);
      setProgress(0);
    }, 400);
  }

  useEffect(() => () => tick.current && clearInterval(tick.current), []);

  async function run() {
    if (running) return;
    setError("");
    setOutcome(null);

    if (reset && mode === "all" && !dryRun) {
      // Deliberately a browser confirm and deliberately typed, not clicked. This
      // empties both Pinecone namespaces and cannot be undone; a checkbox that was
      // ticked three fields ago is not consent.
      const typed = window.prompt(
        "This permanently deletes every vector in both namespaces. The URL and match " +
          "logs are not touched. Type DELETE to proceed."
      );
      if (typed !== "DELETE") {
        setError("Reset cancelled — nothing was deleted and nothing was ingested.");
        return;
      }
    }

    setRunning(true);
    startTicking();
    try {
      if (mode === "all") {
        const body = await runDbIngest(baseUrl, {
          date_from: dateFrom,
          date_to: dateTo,
          post_user: postUser,
          limit,
          max_cost: maxCost,
          concurrency,
          scene: withScene,
          store_files: storeFiles,
          dry_run: dryRun,
          reset: reset && !dryRun,
          reset_confirm: reset && !dryRun ? "DELETE" : "",
        });
        setOutcome(body);
      } else {
        if (dryRun) {
          setOutcome({
            dry_run: true,
            message: `One image would be ingested at about ${usd(perImage || 0, 6)}. Nothing was fetched.`,
          });
        } else {
          const body = await runIngest(baseUrl, {
            urls: singleUrl,
            image_ids: singleId || undefined,
            metadata: singleMeta || "{}",
            scene: withScene,
            store_files: storeFiles,
          });
          setOutcome({
            dry_run: false,
            total_processed: body.total_processed,
            total_failed: body.total_failed,
            usage: body.usage,
            message: `${body.total_processed} of ${body.results.length} indexed for ${usd(body.usage?.cost_usd || 0)}.`,
          });
        }
      }
      onChanged();
      reload();
    } catch (exc) {
      setError(exc.message);
    } finally {
      stopTicking();
    }
  }

  const buttonLabel = running
    ? "Running…"
    : dryRun
      ? `Price ${count(batchSize)} image${batchSize === 1 ? "" : "s"}`
      : mode === "all"
        ? `Ingest ${count(batchSize)} image${batchSize === 1 ? "" : "s"}`
        : "Ingest 1 image";

  const overCeiling =
    mode === "all" && window_ && Number(maxCost) > 0 && window_.worst_case_cost_usd > Number(maxCost);

  return (
    <div className="flex flex-col gap-6">
      {/* `xl:` not `lg:` — see the note on the same grid in MatchPage. */}
      <div className="grid grid-cols-1 xl:grid-cols-[minmax(340px,380px)_minmax(0,1fr)] gap-6 items-start">
        <div className="flex flex-col gap-4">
          <Section
            title="Source"
            aside={<Endpoint>{mode === "all" ? "POST /main/db/ingest" : "POST /main/ingest"}</Endpoint>}
          >
            <Segmented options={MODES} value={mode} onChange={setMode} className="w-full" />

            {mode === "all" ? (
              <>
                <p className="m-0 text-xs text-muted-foreground leading-relaxed">
                  Reads <code className="font-mono">dealerhistory.selfieimage_s3</code> from the
                  visits DB, newest first, and posts the links in batches.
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
              <>
                <Field label="Image URL" hint="One link. The bytes are not kept — the URL is the copy.">
                  <textarea
                    value={singleUrl}
                    onChange={(event) => setSingleUrl(event.target.value)}
                    rows={3}
                    spellCheck="false"
                    placeholder="https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/…"
                    className={areaClass}
                  />
                </Field>
                <Field label="image_id — optional">
                  <input
                    value={singleId}
                    onChange={(event) => setSingleId(event.target.value)}
                    placeholder="hash of its own bytes"
                    spellCheck="false"
                    className={fieldClass}
                  />
                </Field>
                <Field label="metadata — JSON object">
                  <textarea
                    value={singleMeta}
                    onChange={(event) => setSingleMeta(event.target.value)}
                    rows={3}
                    spellCheck="false"
                    className={areaClass}
                  />
                </Field>
              </>
            )}
          </Section>

          <Section title="Options">
            <Toggle
              label="Run the scene probe"
              note="One generateContent per image. Off = vector only, about a fifteenth of the cost."
              checked={withScene}
              onChange={setWithScene}
            />
            <Toggle
              label="Store image bytes locally"
              note="STORE_IMAGE_FILES · off keeps the disk flat"
              checked={storeFiles}
              onChange={setStoreFiles}
            />
            <Toggle
              label="Dry run"
              note="Price the batch, make no API calls"
              checked={dryRun}
              onChange={setDryRun}
            />
            <Toggle
              label="Reset the index first"
              note={
                mode === "all"
                  ? "Deletes every vector before the run. You will be asked to type DELETE."
                  : "Batch runs only — emptying the index to add one image is never the intent."
              }
              checked={reset && mode === "all"}
              disabled={mode !== "all" || dryRun}
              onChange={setReset}
            />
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
                ? `${count(batchSize)} image${batchSize === 1 ? "" : "s"} × ${usd(perImage, 6)} measured` +
                  (withScene ? " · vision output is ~67% of it" : " · vector only, no vision call")
                : "Connect to the API to price this run."}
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
              <Notice tone={outcome.dry_run || outcome.total_failed ? "warn" : "ok"}>
                {outcome.message}
              </Notice>
            )}
          </Section>
        </div>

        <div className="flex flex-col gap-6 min-w-0">
          {/* Counted by the server over the whole log, not by this screen over the
              1,000 rows it happens to be holding. */}
          {/* 150px, not the panel's 170: this row sits in the narrower of the two
              columns, and at 170 the fifth tile is orphaned onto its own line. */}
          <StatRow min="150px">
            <Stat label="Processed" value={count(totals?.urls ?? rows.length)} />
            <Stat label="Indexed" value={count(totals?.indexed ?? 0)} />
            <Stat
              label="Failed"
              value={count(totals?.failed ?? 0)}
              tone={totals?.failed ? "danger" : "muted"}
            />
            <Stat label="Tokens" value={count(totals?.total_tokens ?? 0)} />
            <Stat label="Spend" value={usd(totals?.total_cost_usd ?? 0)} />
          </StatRow>

          <Section
            bodyless
            title={
              <div className="flex items-center gap-2">
                <h2 className="m-0 text-sm font-semibold text-foreground/85">This run</h2>
                <Chip label="rows">{count(visible.length)}</Chip>
              </div>
            }
            aside={
              <div className="flex items-center gap-1.5 flex-wrap min-w-0">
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
              columns={URL_COLUMNS}
              rows={visible}
              sort={sort}
              onSort={(key) => setSort((current) => nextSort(current, key))}
              rowKey={(row, index) => `${row.url_sha256 || row.image_id || index}`}
              maxHeight="56vh"
              emptyMessage={
                live ? "Nothing has been ingested yet." : "No API is answering at this address."
              }
            />
          </Section>
        </div>
      </div>
    </div>
  );
}
