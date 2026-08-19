/**
 * Match: the closest images the corpus already holds, nearest first.
 *
 * The screen reports a similarity; it does not return a verdict. `/main/match` will
 * say whether the top candidate cleared the threshold, and that is shown as a badge —
 * but the headline number is the score, the table lists every candidate, and what any
 * of it means is the reviewer's call.
 *
 * The metafield table is the argument. Every one of the 55 fields
 * `app/core/image_fields.py` reads is available as a column; the first row is the
 * query, pinned; and a value that differs from the query's is marked, not recoloured.
 */
import { useEffect, useMemo, useState } from "react";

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
  RotateControl,
  Section,
  Segmented,
  Slider,
  Toggle,
  areaClass,
} from "../components/ui.jsx";
import { runMatch } from "../api.js";
import { ALL_COLUMNS, DEFAULT_COLUMNS, GROUPS, IDENTITY_COLUMNS } from "../lib/fields.js";
import { count, dayOnly, same, shortUrl, usd } from "../lib/format.js";

const ALT_CHOICES = [3, 5, 10, 20].map((n) => ({ value: n, label: String(n) }));

/** One candidate, flattened into the row the table draws. */
function candidateRow(candidate, index) {
  const ingest = candidate.ingest || {};
  const comparison = candidate.comparison || {};
  return {
    ...(candidate.scene?.fields || {}),
    candidate_image_id: candidate.image_id,
    candidate_rank: index + 1,
    candidate_ingested_at: ingest.ingested_at ?? null,
    image_score: candidate.score ?? null,
    scene_score: comparison.scene_score ?? null,
    agreement: comparison.agreement ?? null,
    combined_score: comparison.combined_score ?? candidate.score ?? null,
    source_url: ingest.source_url ?? candidate.url ?? null,
    // Whether this candidate is the query's own link, already in the corpus.
    // From the server, which compared source URLs after the search — see
    // `same_url` on MatchedImageRef.
    same_url: candidate.same_url ?? false,
    mime_type: ingest.mime_type ?? null,
    size_bytes: ingest.size_bytes ?? null,
    dimensions: ingest.dimensions ?? null,
    scene_status: candidate.scene?.status ?? ingest.scene_status ?? null,
    scene_indexed: ingest.scene_indexed ?? candidate.scene?.indexed ?? null,
    vision_model: ingest.vision_model ?? candidate.scene?.model ?? null,
    total_tokens: ingest.usage?.total_tokens ?? null,
    cost_usd: ingest.usage?.cost_usd ?? null,
    __index: index,
    __url: candidate.url || ingest.source_url || null,
  };
}

/** The query, in the same shape — with every score left null, because it has none. */
function queryRowFrom(result) {
  if (!result) return null;
  return {
    ...(result.query_scene?.fields || {}),
    candidate_image_id: result.query?.image_id ?? null,
    candidate_rank: null,
    candidate_ingested_at: null,
    image_score: null,
    scene_score: null,
    agreement: null,
    combined_score: null,
    source_url: result.query?.source_url ?? null,
    // Null, not false: "is this candidate the query's own link" is not a question
    // the query row answers, and false would read as an answer.
    same_url: null,
    mime_type: null,
    size_bytes: null,
    dimensions: null,
    scene_status: result.query_scene?.status ?? null,
    scene_indexed: null,
    vision_model: result.query_scene?.model ?? null,
    total_tokens: null,
    cost_usd: null,
  };
}

export default function MatchPage({ baseUrl, live, onChanged, handoff }) {
  const [url, setUrl] = useState("");
  const [alternatives, setAlternatives] = useState(5);
  // MATCH_PRIMARY_THRESHOLD's own default. Sent on every run, so the bar the server
  // decided on and the bar this screen shows are never two numbers.
  const [threshold, setThreshold] = useState(0.9);
  const [filterMeta, setFilterMeta] = useState("{}");
  const [compareScene, setCompareScene] = useState(true);
  const [indexQuery, setIndexQuery] = useState(false);
  // On: the same link is the same picture, and the log already holds the ranked
  // candidates. The server decides whether the recorded answer still applies —
  // see `reuse_recorded` — so this is a request, not an assertion.
  const [reuseRecorded, setReuseRecorded] = useState(true);

  const [running, setRunning] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState(null);
  const [selected, setSelected] = useState(0);

  // How far each side-by-side panel is turned. A viewing control: the corpus keeps
  // the bytes it was given, and nothing here re-runs the match.
  const [queryRotation, setQueryRotation] = useState(0);
  const [candidateRotation, setCandidateRotation] = useState(0);

  const [visibleColumns, setVisibleColumns] = useState(DEFAULT_COLUMNS);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [diffOnly, setDiffOnly] = useState(false);
  const [markDiff, setMarkDiff] = useState(true);
  const [sort, setSort] = useState({ key: "", dir: "" });

  // A row clicked on the History screen arrives here as a URL to re-run.
  useEffect(() => {
    if (handoff?.url) {
      setUrl(handoff.url);
      setResult(null);
    }
  }, [handoff]);

  // A different image in the frame is a different photograph: it starts upright.
  useEffect(() => setQueryRotation(0), [result]);
  useEffect(() => setCandidateRotation(0), [result, selected]);

  const candidates = useMemo(() => {
    if (!result) return [];
    const ordered = result.primary_match
      ? [result.primary_match, ...(result.alternatives || [])]
      : result.alternatives || [];
    return ordered.map(candidateRow);
  }, [result]);

  const queryRow = useMemo(() => queryRowFrom(result), [result]);
  const chosen = candidates[Math.min(selected, Math.max(candidates.length - 1, 0))] || null;

  const columns = useMemo(() => {
    let picked = ALL_COLUMNS.filter((column) => visibleColumns.includes(column[0]));
    if (diffOnly && queryRow) {
      picked = picked.filter(
        (column) =>
          IDENTITY_COLUMNS.includes(column[0]) ||
          candidates.some(
            (row) => queryRow[column[0]] !== undefined && !same(row[column[0]], queryRow[column[0]])
          )
      );
    }
    return picked.length ? picked : [["candidate_image_id", "id", "Image"]];
  }, [visibleColumns, diffOnly, candidates, queryRow]);

  const rows = useMemo(
    () => candidates.map((row) => ({ ...row, __selected: row.__index === selected })),
    [candidates, selected]
  );

  async function run() {
    if (running || !url.trim()) return;
    setRunning(true);
    setError("");
    try {
      const body = await runMatch(baseUrl, {
        url: url.trim(),
        alternatives,
        threshold,
        filter_metadata: filterMeta || "{}",
        compare_scene: compareScene,
        index_query: indexQuery,
        reuse_recorded: reuseRecorded,
      });
      setResult(body);
      setSelected(0);
      onChanged();
    } catch (exc) {
      setError(exc.message);
      setResult(null);
    } finally {
      setRunning(false);
    }
  }

  const best = candidates[0] || null;
  const bestScore = result?.best_score ?? best?.image_score ?? null;

  // Read live against the field rather than against `result.threshold`, so moving the
  // slider re-answers the question without paying for a second check. `staleBar` is
  // what keeps that honest: the run itself was decided at whatever bar was sent, and
  // the badge below still reports that one.
  // The image finding itself. The server compares the candidate's source URL
  // against the query's after the search has run and reports it; it is read from
  // there rather than recomputed here, because the browser only ever sees the
  // *viewable* link, which is this server's file route whenever a local copy was
  // kept and so would not compare equal.
  const selfMatch = !!result?.self_match;
  // A self-match is not a duplicate, so it must not raise the duplicate warning —
  // that banner is the one a reviewer acts on. The closest OTHER image is what
  // answers the question, and on a self-match that is rank 1, not rank 0.
  const otherBest = selfMatch ? (candidates[1]?.image_score ?? null) : bestScore;
  const duplicate = !selfMatch && bestScore !== null && bestScore >= threshold;
  const staleBar = result?.threshold !== undefined && Math.abs(result.threshold - threshold) > 1e-9;

  const closeness =
    bestScore === null
      ? null
      : bestScore >= 0.95
        ? "near-identical to"
        : bestScore >= 0.85
          ? "very close to"
          : bestScore >= 0.6
            ? "loosely similar to"
            : "not particularly like";

  return (
    <div className="flex flex-col gap-6">
      {/* The panel splits this screen at 1280 and gives the query column 340–380. `xl:`
          is that breakpoint, and it is a breakpoint rather than an `auto-fit` track
          because a breakpoint measures the VIEWPORT and the rail takes 16rem of it. At
          lg (1024) the content box would be 728px, and a 340px query column leaves 388
          for a 55-column table — too narrow to be worth splitting. */}
      <div className="grid grid-cols-1 xl:grid-cols-[minmax(340px,380px)_minmax(0,1fr)] gap-6 items-start">
        <Section title="Query" aside={<Endpoint>POST /main/match</Endpoint>}>
          <ImageFrame
            src={url.trim() || null}
            alt="The image being looked for"
            tag="QUERY"
            ratio="1/1"
            maxHeight="190px"
          />

          <Field label="Image URL">
            <textarea
              value={url}
              onChange={(event) => setUrl(event.target.value)}
              rows={3}
              spellCheck="false"
              placeholder="https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/…"
              className={areaClass}
            />
          </Field>

          <Field label="How many closest to show">
            <Segmented
              options={ALT_CHOICES}
              value={alternatives}
              onChange={setAlternatives}
              className="w-full"
            />
          </Field>

          <Field
            label="Possible-duplicate threshold"
            hint="A similarity at or above this raises the warning above the results. Sent as `threshold`, so it is also the bar the API reports against and the one written to the match log."
          >
            <Slider value={threshold} onChange={setThreshold} min={0} max={1} step={0.01} />
          </Field>

          {/* Everything above this line is what a check needs; everything below it is
              what a check can be given. The panel draws the split as a labelled rule
              rather than as a second card, because the two halves are one form. */}
          <span className="flex items-center gap-3 mt-1">
            <Eyebrow className="text-muted-foreground/70">Advanced</Eyebrow>
            <span className="flex-1 h-px bg-divider" />
          </span>

          <Field
            label="filter_metadata — optional JSON"
            hint="Narrows the search to vectors whose metadata matches."
          >
            <textarea
              value={filterMeta}
              onChange={(event) => setFilterMeta(event.target.value)}
              rows={2}
              spellCheck="false"
              className={areaClass}
            />
          </Field>

          <Toggle
            label="Compare the scene answers"
            note="MATCH_COMPARE_SCENE · re-ranks candidates, one extra call"
            checked={compareScene}
            onChange={setCompareScene}
          />
          <Toggle
            label="Index this query"
            note="index_query=true · the search doubles as ingestion, and costs a second reading"
            checked={indexQuery}
            onChange={setIndexQuery}
          />
          <Toggle
            label="Reuse an answer already on file"
            note="reuse_recorded · if this exact link has been checked at this same bar, show that answer instead of paying to derive it again. A recorded result is only reused while it is still true: a “not found” is re-checked as soon as the corpus has grown, because clean last week is not clean now."
            checked={reuseRecorded}
            onChange={setReuseRecorded}
            disabled={indexQuery}
          />

          <PrimaryButton
            onClick={run}
            busy={running}
            disabled={!live || !url.trim()}
            title={live ? undefined : "No API is answering at this address"}
          >
            {running ? "Searching…" : "Find closest matches"}
          </PrimaryButton>
          <span className="text-[11px] text-muted-foreground text-center">
            {indexQuery
              ? "Indexing is a write, so this always runs"
              : reuseRecorded
                ? "Free if this link is already on file"
                : compareScene
                  ? "~$0.0005 · one generateContent + one embedContent"
                  : "~$0.0002 · one embedContent"}
          </span>
          {error && <Notice>{error}</Notice>}
        </Section>

        <div className="flex flex-col gap-6 min-w-0">
          {/* Stated before the verdict, not after it: a reviewer reading a
              similarity score has to know whether it was measured just now or
              read off a row from some earlier day. The server only serves a
              recorded answer while it is still true — a "not found" is
              re-checked the moment the corpus grows — but "still true" and
              "just measured" are different claims and only one of them is
              being made here. */}
          {result?.from_record && (
            <Notice tone="warn">
              <strong className="font-semibold">This answer was already on file.</strong> This
              exact link was checked on {dayOnly(result.checked_at)} at the{" "}
              {result.threshold?.toFixed(2)} bar, so nothing was downloaded, embedded or
              billed — the candidates below are that check's, read back from the match log.
              The corpus has not grown since, or the check found its match; either way the
              answer still stands. Untick <em>Reuse an answer already on file</em> to check
              it again.
            </Notice>
          )}

          {/* Said plainly and before anything else, because the number beside it
              is 1.0000 and every instinct reads that as a duplicate. It is not:
              this link is already in the corpus and the search found the image
              itself. The figure that answers the question is the next one down. */}
          {selfMatch && (
            <Notice tone="warn">
              <strong className="font-semibold">This link is already in the corpus.</strong>{" "}
              The 1.0000 above is this image matching <em>itself</em> — {best?.candidate_image_id}{" "}
              was ingested from this same URL on {dayOnly(best?.candidate_ingested_at)}, so it is
              not a duplicate of anything.{" "}
              {otherBest !== null
                ? `The closest other image scored ${otherBest.toFixed(4)}${
                    otherBest >= threshold
                      ? ` — still at or above the ${threshold.toFixed(2)} bar, so look at that one.`
                      : `, below the ${threshold.toFixed(2)} bar.`
                  }`
                : "Nothing else was returned to compare against."}
            </Notice>
          )}

          {duplicate && (
            <Notice tone="flag">
              <strong className="font-semibold">Possible duplicate.</strong>{" "}
              {best?.candidate_image_id} scored {bestScore.toFixed(4)}, at or above the{" "}
              {threshold.toFixed(2)} threshold — it was ingested{" "}
              {dayOnly(best?.candidate_ingested_at)}.
              {staleBar &&
                ` This check ran at ${result.threshold.toFixed(2)}; re-run it to decide the match at ${threshold.toFixed(2)}.`}
            </Notice>
          )}

          <Section bodyless className="p-7 flex items-center gap-8 flex-wrap">
            <div className="flex flex-col gap-0.5">
              <Eyebrow>Closest similarity</Eyebrow>
              <span className="font-mono tabular-nums text-[32px] font-bold leading-none tracking-tight">
                {bestScore === null ? "—" : bestScore.toFixed(4)}
              </span>
            </div>
            <div className="w-px self-stretch bg-divider max-sm:hidden" />
            <div className="flex flex-col gap-2 flex-1 basis-[220px] min-w-0">
              <p className="m-0 text-xs text-muted-foreground leading-relaxed max-w-[70ch] text-pretty">
                {!result
                  ? "Give a link and press the button. Nothing is added to the corpus unless you ask for it."
                  : selfMatch
                    ? `The closest hit is this link's own copy in the corpus — ${best?.candidate_image_id}, ingested ${dayOnly(best?.candidate_ingested_at)} — so it says nothing about duplication. ${Math.max(candidates.length - 1, 0)} other candidate(s) are listed below, best first.`
                    : `The closest image in the corpus is ${closeness} this one — ${best?.candidate_image_id}, ingested ${dayOnly(best?.candidate_ingested_at)}. ${Math.max(candidates.length - 1, 0)} further candidate(s) are listed below, best first.`}
              </p>
              <div className="flex gap-1.5 flex-wrap">
                {result?.primary_match_found !== undefined && (
                  <Badge word={result.primary_match_found ? "match" : "no_match"}>
                    {result.primary_match_found
                      ? `above the ${result.threshold?.toFixed(2)} threshold`
                      : `below the ${result.threshold?.toFixed(2)} threshold`}
                  </Badge>
                )}
                {selfMatch && <Chip label="rank 0">same link</Chip>}
                <Chip label="match_id">{result?.match_id || "—"}</Chip>
                <Chip label="ranked_by">{result?.ranked_by || "—"}</Chip>
                <Chip label="candidates">{count(result?.total_candidates ?? 0)}</Chip>
                {result?.query_indexed && <Chip label="query">indexed</Chip>}
              </div>
            </div>
          </Section>

          <Section
            title="Side by side"
            aside={
              <span className="text-[11px] text-muted-foreground">
                same size, same ground, no crop — turning is a viewing control
              </span>
            }
            // Stacks below sm. The pair never used to stack at all, which left each
            // panel ~132px on a phone — narrower than RotateControl can draw itself.
            bodyLayout="grid grid-cols-1 sm:grid-cols-2 gap-6"
          >
            {[
              {
                tag: "QUERY",
                id: result?.query?.image_id,
                src: result?.query?.source_url || url.trim() || null,
                meta: result ? "the image you asked about" : "not run yet",
                rotation: queryRotation,
                onRotate: setQueryRotation,
              },
              {
                tag: selected === 0 ? "CLOSEST" : `RANK ${selected + 1}`,
                id: chosen?.candidate_image_id,
                src: chosen?.__url || null,
                meta: chosen
                  ? `${dayOnly(chosen.candidate_ingested_at)} · ${chosen.image_score?.toFixed(4)} similar`
                  : "pick a candidate below",
                rotation: candidateRotation,
                onRotate: setCandidateRotation,
              },
            ].map((panel, index) => (
              <div key={index} className="flex flex-col gap-2 min-w-0">
                <ImageFrame src={panel.src} alt={panel.tag} tag={panel.tag} rotation={panel.rotation} />
                <RotateControl value={panel.rotation} onChange={panel.onRotate} disabled={!panel.src} />
                <div className="flex flex-col gap-0.5 min-w-0">
                  <span className="font-mono text-[11px] truncate">{panel.id || "—"}</span>
                  <span className="text-[11px] text-muted-foreground truncate">{panel.meta}</span>
                </div>
              </div>
            ))}
          </Section>

          <Section
            bodyless
            title={
              <div className="flex items-baseline gap-2.5 flex-wrap">
                <h2 className="m-0 text-sm font-semibold text-foreground/85">Closest matches</h2>
                <span className="text-xs text-muted-foreground">
                  pick one to compare against the query
                </span>
              </div>
            }
          >
            <div className="scroll-thin flex gap-4 p-6 overflow-x-auto">
              {candidates.length === 0 && (
                <span className="text-xs text-muted-foreground">No candidates yet.</span>
              )}
              {candidates.map((candidate, index) => {
                const on = index === selected;
                return (
                  <button
                    key={candidate.candidate_image_id}
                    type="button"
                    onClick={() => setSelected(index)}
                    title={candidate.source_url || ""}
                    className={`shrink-0 w-[152px] min-w-0 overflow-hidden flex flex-col gap-1.5 text-left p-2 rounded-lg border cursor-pointer transition-colors ${
                      on
                        ? "bg-primary/10 border-primary"
                        : "bg-card border-border hover:border-muted-foreground/40"
                    }`}
                  >
                    <div className="relative">
                      <ImageFrame src={candidate.__url} alt="" className="rounded-sm" maxHeight="none" />
                      {/* Rank 1 is the only one filled: it is the fact the rail exists
                          to surface, and a fill finds it without a second colour. */}
                      <span
                        className={`absolute top-1.5 left-1.5 px-1.5 py-0.5 rounded-sm text-[9.5px] font-semibold tracking-wide ${
                          index === 0
                            ? "bg-primary text-primary-foreground"
                            : "bg-black/55 text-white"
                        }`}
                      >
                        {index === 0 ? "CLOSEST" : `#${index + 1}`}
                      </span>
                    </div>
                    <div className="flex items-baseline justify-between gap-1.5">
                      <span className="font-mono tabular-nums text-base font-bold tracking-tight">
                        {candidate.image_score?.toFixed(3)}
                      </span>
                      <span className="text-[10px] uppercase tracking-wide text-muted-foreground">
                        similar
                      </span>
                    </div>
                    <div className="h-1 rounded-full bg-muted overflow-hidden">
                      <div
                        className="h-full rounded-full bg-primary"
                        style={{ width: `${((candidate.image_score || 0) * 100).toFixed(1)}%` }}
                      />
                    </div>
                    <div className="flex flex-col gap-px min-w-0 overflow-hidden">
                      <span className="block max-w-full font-mono text-[10px] text-muted-foreground truncate">
                        {candidate.candidate_image_id}
                      </span>
                      <span className="block max-w-full text-[10px] text-muted-foreground truncate">
                        {dayOnly(candidate.candidate_ingested_at)}
                      </span>
                    </div>
                  </button>
                );
              })}
            </div>

            <div className="flex items-center justify-between gap-3 flex-wrap px-6 py-3.5 bg-subtle border-y border-divider">
              <div className="flex items-center gap-3.5 flex-wrap">
                <Eyebrow>Metafields</Eyebrow>
                <label className="flex items-center gap-2 cursor-pointer text-xs text-muted-foreground">
                  <input
                    type="checkbox"
                    checked={diffOnly}
                    onChange={(event) => setDiffOnly(event.target.checked)}
                  />
                  Only fields that differ from the query
                </label>
                <label className="flex items-center gap-2 cursor-pointer text-xs text-muted-foreground">
                  <input
                    type="checkbox"
                    checked={markDiff}
                    onChange={(event) => setMarkDiff(event.target.checked)}
                  />
                  Mark differences
                </label>
              </div>
              <div className="flex items-center gap-1.5 flex-wrap">
                <span className="font-mono text-[11px] text-muted-foreground">
                  {columns.length} of {ALL_COLUMNS.length} fields
                </span>
                <GhostButton active={pickerOpen} onClick={() => setPickerOpen((open) => !open)}>
                  Choose fields
                </GhostButton>
              </div>
            </div>

            {pickerOpen && (
              <div className="scroll-thin flex flex-col gap-3.5 p-6 max-h-80 overflow-auto border-b border-divider">
                {GROUPS.map(([id, label, groupColumns]) => (
                  <div key={id} className="flex flex-col gap-1.5">
                    <div className="flex items-center gap-2">
                      <Eyebrow>{label}</Eyebrow>
                      <GhostButton
                        size="sm"
                        onClick={() =>
                          setVisibleColumns((current) =>
                            Array.from(new Set(current.concat(groupColumns.map((c) => c[0]))))
                          )
                        }
                      >
                        all
                      </GhostButton>
                      <GhostButton
                        size="sm"
                        onClick={() =>
                          setVisibleColumns((current) =>
                            current.filter((name) => !groupColumns.some((c) => c[0] === name))
                          )
                        }
                      >
                        none
                      </GhostButton>
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {groupColumns.map(([name, , columnLabel]) => {
                        const on = visibleColumns.includes(name);
                        return (
                          <button
                            key={name}
                            type="button"
                            title={name}
                            aria-pressed={on}
                            onClick={() =>
                              setVisibleColumns((current) =>
                                on ? current.filter((c) => c !== name) : current.concat([name])
                              )
                            }
                            className={`h-6 px-2.5 rounded-md border text-[11px] cursor-pointer transition-colors ${
                              on
                                ? "bg-primary/10 border-primary/40 text-primary"
                                : "bg-card border-border text-muted-foreground hover:bg-muted"
                            }`}
                          >
                            {columnLabel || name}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                ))}
              </div>
            )}

            <DataTable
              columns={columns}
              rows={rows}
              queryRow={queryRow}
              diffAgainst={markDiff ? queryRow : null}
              sort={sort}
              onSort={(key) => setSort((current) => nextSort(current, key))}
              onSelectRow={(row) => setSelected(row.__index)}
              rowKey={(row, index) => `${row.candidate_image_id || "query"}-${index}`}
              emptyMessage="Run a match to fill this in."
            />

            <div className="px-6 py-3.5 border-t border-divider text-[11px] text-muted-foreground leading-relaxed">
              The first row is the query. A null is drawn as an em dash, never as a blank cell — a
              field the stored record has no value for is skipped rather than counted against the
              match.
              {result?.usage && ` This check cost ${usd(result.usage.cost_usd, 6)}.`}
              {chosen?.source_url && ` Selected: ${shortUrl(chosen.source_url)}.`}
            </div>
          </Section>
        </div>
      </div>
    </div>
  );
}
