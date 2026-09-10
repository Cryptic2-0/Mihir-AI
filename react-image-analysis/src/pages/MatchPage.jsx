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
import { Fragment, useEffect, useMemo, useState } from "react";
import { UserName } from "../components/Subject.jsx";

import DataTable, { nextSort } from "../components/DataTable.jsx";
import {
  Badge,
  CandidateTile,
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
import FieldPicker from "../components/FieldPicker.jsx";
import { ALL_COLUMNS, DEFAULT_COLUMNS, GROUPS, IDENTITY_COLUMNS } from "../lib/fields.js";
import { EMPTY, count, dayOnly, days, metres, same, shortDate, shortUrl, usd } from "../lib/format.js";

const ALT_CHOICES = [3, 5, 10, 20].map((n) => ({ value: n, label: String(n) }));

/**
 * The visit fields, flattened and prefixed.
 *
 * Prefixed because the scene answers spread into the same row and two of them
 * would otherwise collide — `location` is a metafield the vision model writes
 * about the picture, and the visit's `location` is what the app recorded about
 * the place. Same word, different claim; one column each.
 */
function visitFields(visit) {
  const v = visit || {};
  return {
    visit_date: v.visit_date ?? null,
    visit_entry_timestamp: v.entry_timestamp ?? null,
    visit_dealer_id: v.dealer_id ?? null,
    visit_post_user: v.post_user ?? null,
    visit_location: v.location ?? null,
    visit_latitude: v.latitude ?? null,
    visit_longitude: v.longitude ?? null,
  };
}

/** One candidate, flattened into the row the table draws. */
function candidateRow(candidate, index) {
  const ingest = candidate.ingest || {};
  const comparison = candidate.comparison || {};
  return {
    ...(candidate.scene?.fields || {}),
    ...visitFields(candidate.visit),
    // Both measured against the QUERY's visit, so the query row has neither —
    // the distance from a thing to itself is not a fact about the thing.
    distance_m: candidate.distance_m ?? null,
    days_apart: candidate.days_apart ?? null,
    candidate_image_id: candidate.image_id,
    candidate_rank: index + 1,
    candidate_ingested_at: ingest.ingested_at ?? null,
    image_score: candidate.score ?? null,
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
    ...visitFields(result.query_visit),
    // Null, not 0. Every candidate's distance is measured FROM this row, so the
    // question does not apply to it, and a 0 would read as "same spot".
    distance_m: null,
    days_apart: null,
    candidate_image_id: result.query?.image_id ?? null,
    candidate_rank: null,
    candidate_ingested_at: null,
    image_score: null,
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
  // On: the visit is what makes a similarity actionable. It costs one scan of
  // `dealerhistory` and no model calls.
  const [compareLocation, setCompareLocation] = useState(true);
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
        compare_location: compareLocation,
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

  // The strongest IMAGE score, which is not `candidates[0]`: the list is in
  // display order, and when the scene evidence re-ranked it that order is by the
  // combined score. Asking for the maximum is the same thing the server's
  // `_decide` does, and doing it any other way is what used to report a 0.93
  // duplicate sitting at rank 2 as "nothing found".
  const strongest = (rows_) => {
    let found = null;
    for (const row of rows_) {
      if (typeof row.image_score !== "number") continue;
      if (found === null || row.image_score > found.image_score) found = row;
    }
    return found;
  };

  // The image finding itself. The server compares each candidate's source URL
  // against the query's after the search has run and reports it per candidate —
  // at any rank, not only at rank 0.
  const selfMatch = !!result?.self_match;
  const top = strongest(candidates);
  // A self-hit is not a duplicate, so the figure that answers "has this picture
  // been submitted before" is the best score among candidates that are NOT this
  // link's own copy. The server decides the same way; this is recomputed here so
  // that moving the slider re-answers the question without paying for a second
  // check. `staleBar` keeps that honest — the run itself was decided at whatever
  // bar was sent, and the badge below still reports that one.
  const contender = strongest(candidates.filter((row) => !row.same_url));
  const best = top;
  const bestScore = top?.image_score ?? result?.best_score ?? null;
  const otherBest = contender?.image_score ?? null;
  const duplicate = otherBest !== null && otherBest >= threshold;
  const staleBar = result?.threshold !== undefined && Math.abs(result.threshold - threshold) > 1e-9;

  // The visit behind the query, and behind whichever candidate the verdict is
  // about. Distance and days are only ever measured between those two.
  const queryVisit = result?.query_visit || null;
  const subject = contender || top;
  const gap =
    subject && (subject.distance_m !== null || subject.days_apart !== null)
      ? `${subject.distance_m === null ? "an unknown distance" : metres(subject.distance_m)} apart, ${
          subject.days_apart === null ? "dates unknown" : days(subject.days_apart)
        }`
      : null;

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
            alt="Query image"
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

          <Field label="Matches to show">
            <Segmented
              options={ALT_CHOICES}
              value={alternatives}
              onChange={setAlternatives}
              className="w-full"
            />
          </Field>

          <Field
            label="Possible-duplicate threshold"
            hint="At or above this, the duplicate warning fires. Sent as `threshold` — the bar the API reports against and writes to the match log."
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
            label="Compare where and when"
            note="compare_location · looks up dealerhistory, reports distance and days between visits. No model calls; ~4s — selfieimage_s3 is unindexed."
            checked={compareLocation}
            onChange={setCompareLocation}
          />
          <Toggle
            label="Index this query"
            note="index_query=true · search doubles as ingestion, one extra reading"
            checked={indexQuery}
            onChange={setIndexQuery}
          />
          <Toggle
            label="Reuse an answer already on file"
            note="reuse_recorded · reuses the recorded answer if this link was checked at this bar. A “not found” is re-checked once the corpus grows — clean last week isn't clean now."
            checked={reuseRecorded}
            onChange={setReuseRecorded}
            disabled={indexQuery}
          />

          <PrimaryButton
            onClick={run}
            busy={running}
            disabled={!live || !url.trim()}
            title={live ? undefined : "No API at this address"}
          >
            {running ? "Searching…" : "Find closest matches"}
          </PrimaryButton>
          <span className="text-[11px] text-muted-foreground text-center">
            {indexQuery
              ? "Always runs — indexing writes data"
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
              <strong className="font-semibold">Already on file.</strong> Checked{" "}
              {dayOnly(result.checked_at)} at the {result.threshold?.toFixed(2)} bar — nothing
              downloaded, embedded, or billed; candidates below are read back from the match
              log. Untick <em>Reuse an answer already on file</em> to re-check.
            </Notice>
          )}

          {/* Said plainly and before anything else, because the number beside it
              is 1.0000 and every instinct reads that as a duplicate. It is not:
              this link is already in the corpus and the search found the image
              itself. The figure that answers the question is the next one down. */}
          {selfMatch && (
            <Notice tone="warn">
              <strong className="font-semibold">Already in the corpus.</strong>{" "}
              The 1.0000 is this image matching <em>itself</em> — {best?.candidate_image_id}{" "}
              was ingested from this URL on {dayOnly(best?.candidate_ingested_at)}; not a
              duplicate.{" "}
              {otherBest !== null
                ? `Next closest scored ${otherBest.toFixed(4)}${
                    otherBest >= threshold
                      ? ` — at or above the ${threshold.toFixed(2)} bar.`
                      : `, below the ${threshold.toFixed(2)} bar.`
                  }`
                : "No other candidates returned."}
            </Notice>
          )}

          {duplicate && (
            <Notice tone="flag">
              <strong className="font-semibold">Possible duplicate.</strong>{" "}
              {contender?.candidate_image_id} scored {otherBest.toFixed(4)}, at or above the{" "}
              {threshold.toFixed(2)} threshold — ingested{" "}
              {dayOnly(contender?.candidate_ingested_at)}.
              {/* The score alone does not say which kind of duplicate this is.
                  Same dealer, same afternoon, a few metres apart is one visit
                  logged twice; weeks and kilometres apart is one photograph
                  filed for two visits, which is the finding worth acting on. */}
              {gap && (
                <>
                  {" "}
                  Visits were <strong className="font-semibold">{gap}</strong>
                  {/* Two people named, and naming them is the point of the
                      sentence: one photograph filed by two different field
                      users is the finding. So they are named -- not numbered.
                      A template string could not do it, because each name is a
                      lookup, so the sentence is assembled as JSX. */}
                  {contender?.visit_post_user && queryVisit?.post_user ? (
                    contender.visit_post_user === queryVisit.post_user ? (
                      ", both logged by the same field user."
                    ) : (
                      <>
                        , logged by different field users (
                        <UserName id={queryVisit.post_user} /> and{" "}
                        <UserName id={contender.visit_post_user} />
                        ).
                      </>
                    )
                  ) : (
                    "."
                  )}
                </>
              )}
              {!gap && result?.query_visit === null && (
                <> No visit row for this link — no distance to report.</>
              )}
              {staleBar &&
                ` Ran at ${result.threshold.toFixed(2)}; re-run to decide at ${threshold.toFixed(2)}.`}
            </Notice>
          )}

          <Section bodyless className="p-6 flex items-center gap-8 flex-wrap">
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
                  ? "Paste a link and run it. Nothing is added to the corpus unless you ask."
                  : selfMatch
                    ? `Closest hit is this link's own copy — ${best?.candidate_image_id}, ingested ${dayOnly(best?.candidate_ingested_at)} — not evidence of duplication. ${Math.max(candidates.length - 1, 0)} more candidate(s) below, best first.`
                    : `Closest image is ${closeness} this one — ${best?.candidate_image_id}, ingested ${dayOnly(best?.candidate_ingested_at)}. ${Math.max(candidates.length - 1, 0)} more candidate(s) below, best first.`}
              </p>
              <div className="flex gap-1.5 flex-wrap">
                {result?.primary_match_found !== undefined && (
                  <Badge word={result.primary_match_found ? "match" : "no_match"}>
                    {result.primary_match_found
                      ? `above the ${result.threshold?.toFixed(2)} threshold`
                      : `below the ${result.threshold?.toFixed(2)} threshold`}
                  </Badge>
                )}
                {selfMatch && <Chip label="self">same link</Chip>}
                {/* The two numbers that say what KIND of duplicate this is. Shown
                    beside the score rather than under it, because a reviewer
                    reading 0.97 decides on these. */}
                {subject?.distance_m !== null && subject?.distance_m !== undefined && (
                  <Chip label="apart">{metres(subject.distance_m)}</Chip>
                )}
                {subject?.days_apart !== null && subject?.days_apart !== undefined && (
                  <Chip label="dated">{days(subject.days_apart)}</Chip>
                )}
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
                same size, same ground, no crop — rotation is view-only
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
                // Every row is drawn on both panels, always, with an em dash where
                // there is no answer. A field that disappears when it is empty is a
                // field a reviewer stops looking for — and "we do not know where
                // this was taken" is itself worth reading, not worth hiding.
                rows: [
                  ["Visit date", dayOnly(queryVisit?.visit_date)],
                  ["Uploaded at", shortDate(queryVisit?.entry_timestamp)],
                  ["Distance", "—"],
                  [
                    "Field user",
                    queryVisit?.post_user ? <UserName id={queryVisit.post_user} /> : EMPTY,
                  ],
                  ["Location", queryVisit?.location || EMPTY],
                ],
                rotation: queryRotation,
                onRotate: setQueryRotation,
              },
              {
                tag: `RANK ${selected + 1}`,
                id: chosen?.candidate_image_id,
                src: chosen?.__url || null,
                // The visit date, not the ingest date: when this service happened
                // to index a picture is a fact about this service, and when the
                // photograph was TAKEN is the fact the comparison is about. The
                // upload time is the same argument one level finer -- `days_apart`
                // above rounds to whole days, and the pair a reviewer most wants
                // separated is two uploads a few minutes apart on one afternoon.
                rows: [
                  ["Visit date", dayOnly(chosen?.visit_date)],
                  ["Uploaded at", shortDate(chosen?.visit_entry_timestamp)],
                  [
                    "Distance",
                    chosen ? `${metres(chosen.distance_m)} · ${days(chosen.days_apart)}` : EMPTY,
                  ],
                  [
                    "Field user",
                    chosen?.visit_post_user ? <UserName id={chosen.visit_post_user} /> : EMPTY,
                  ],
                  ["Location", chosen?.visit_location || EMPTY],
                ],
                rotation: candidateRotation,
                onRotate: setCandidateRotation,
              },
            ].map((panel, index) => (
              <div key={index} className="flex flex-col gap-2 min-w-0">
                <ImageFrame src={panel.src} alt={panel.tag} tag={panel.tag} rotation={panel.rotation} />
                <RotateControl value={panel.rotation} onChange={panel.onRotate} disabled={!panel.src} />
                <div className="flex flex-col gap-1 min-w-0">
                  <span className="font-mono text-[11px] truncate">{panel.id || EMPTY}</span>
                  <dl className="m-0 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-0.5">
                    {panel.rows.map(([label, value]) => (
                      <Fragment key={label}>
                        <dt className="text-[11px] text-muted-foreground">{label}</dt>
                        <dd
                          className={`m-0 text-[11px] tabular-nums truncate ${
                            value === EMPTY ? "text-muted-foreground/60" : "text-foreground/85"
                          }`}
                          title={String(value)}
                        >
                          {value}
                        </dd>
                      </Fragment>
                    ))}
                  </dl>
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
              {candidates.map((candidate, index) => (
                <CandidateTile
                  key={candidate.candidate_image_id}
                  src={candidate.__url}
                  title={candidate.source_url}
                  on={index === selected}
                  onClick={() => setSelected(index)}
                  tag={candidate.same_url ? "SAME LINK" : `#${index + 1}`}
                  tagFilled={candidate === subject}
                  score={candidate.image_score}
                  id={candidate.candidate_image_id}
                  // How far and how long from the query's visit.
                  note={`${metres(candidate.distance_m)} · ${days(candidate.days_apart)}`}
                />
              ))}
            </div>

            <FieldPicker
              eyebrow="Metafields"
              groups={GROUPS}
              allColumns={ALL_COLUMNS}
              visible={visibleColumns}
              onChange={setVisibleColumns}
              open={pickerOpen}
              onToggleOpen={() => setPickerOpen((open) => !open)}
            >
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
            </FieldPicker>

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
              First row is the query. Nulls show as an em dash — a missing field is skipped, not
              counted against the match.
              {result?.usage && ` This check cost ${usd(result.usage.cost_usd, 6)}.`}
              {chosen?.source_url && ` Selected: ${shortUrl(chosen.source_url)}.`}
            </div>
          </Section>
        </div>
      </div>
    </div>
  );
}
