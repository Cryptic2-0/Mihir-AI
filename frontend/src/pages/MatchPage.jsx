/**
 * Match: the closest images the corpus already holds, nearest first.
 *
 * The screen reports a similarity; it does not return a verdict. `/main/match`
 * will say whether the top candidate cleared the threshold, and that is shown
 * as a badge — but the headline number is the score, the table lists every
 * candidate, and what any of it means is the reviewer's call.
 *
 * The metafield table is the argument. Every one of the 55 fields
 * `app/core/image_fields.py` reads is available as a column; the first row is
 * the query, pinned; and a value that differs from the query's is marked, not
 * recoloured, because red already means "duplicate" everywhere else here.
 */
import { useEffect, useMemo, useState } from "react";

import DataTable, { nextSort } from "../components/DataTable.jsx";
import {
  AREA_STYLE,
  Chip,
  DownloadButton,
  Endpoint,
  Field,
  GhostButton,
  ImageFrame,
  Notice,
  PageHeading,
  PrimaryButton,
  RotateControl,
  Section,
  Segmented,
  Slider,
  Toggle,
  badgeStyle,
} from "../components/Bits.jsx";
import { matchesCsvUrl, runMatch } from "../api.js";
import {
  ALL_COLUMNS,
  DEFAULT_COLUMNS,
  GROUPS,
  IDENTITY_COLUMNS,
} from "../lib/fields.js";
import { count, dayOnly, same, shortUrl, usd } from "../lib/format.js";
import { MONO } from "../theme.js";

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
  // MATCH_PRIMARY_THRESHOLD's own default. Sent on every run, so the bar the
  // server decided on and the bar this screen shows are never two numbers.
  const [threshold, setThreshold] = useState(0.9);
  const [filterMeta, setFilterMeta] = useState("{}");
  const [compareScene, setCompareScene] = useState(true);
  const [indexQuery, setIndexQuery] = useState(false);

  const [running, setRunning] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState(null);
  const [selected, setSelected] = useState(0);

  // How far each side-by-side panel is turned. A viewing control: the corpus
  // keeps the bytes it was given, and nothing here re-runs the match.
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
            (row) =>
              queryRow[column[0]] !== undefined && !same(row[column[0]], queryRow[column[0]])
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

  // Read live against the field rather than against `result.threshold`, so
  // moving the slider re-answers the question without paying for a second
  // check. `staleBar` is what keeps that honest: the run itself was decided at
  // whatever bar was sent, and the badge below still reports that one.
  const duplicate = bestScore !== null && bestScore >= threshold;
  const staleBar =
    result?.threshold !== undefined && Math.abs(result.threshold - threshold) > 1e-9;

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
    <div style={{ display: "flex", flexDirection: "column", gap: "16px" }}>
      <PageHeading title="Match">
        The closest images the corpus already holds, nearest first.
      </PageHeading>

      <div
        style={{
          display: "grid",
          gridTemplateColumns: "minmax(300px, 340px) minmax(0, 1fr)",
          gap: "16px",
          alignItems: "start",
        }}
      >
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
              style={AREA_STYLE}
            />
          </Field>

          <Field label="How many closest to show">
            <Segmented options={ALT_CHOICES} value={alternatives} onChange={setAlternatives} />
          </Field>

          <Field
            label="Possible-duplicate threshold"
            hint="A similarity at or above this raises the warning above the results. Sent as `threshold`, so it is also the bar the API reports against and the one written to the match log."
          >
            <Slider value={threshold} onChange={setThreshold} min={0} max={1} step={0.01} />
          </Field>

          <Field
            label="filter_metadata — optional JSON"
            hint="Narrows the search to vectors whose metadata matches."
          >
            <textarea
              value={filterMeta}
              onChange={(event) => setFilterMeta(event.target.value)}
              rows={2}
              spellCheck="false"
              style={AREA_STYLE}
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

          <PrimaryButton
            onClick={run}
            busy={running}
            disabled={!live || !url.trim()}
            title={live ? undefined : "No API is answering at this address"}
          >
            {running ? "Searching…" : "Find closest matches"}
          </PrimaryButton>
          <span style={{ fontSize: "11px", color: "var(--vv-faint)", textAlign: "center" }}>
            {compareScene
              ? "~$0.0005 · one generateContent + one embedContent"
              : "~$0.0002 · one embedContent"}
          </span>
          {error && <Notice>{error}</Notice>}
        </Section>

        <div style={{ display: "flex", flexDirection: "column", gap: "12px", minWidth: 0 }}>
          {duplicate && (
            <Notice tone="warn">
              <strong>Possible duplicate.</strong>{" "}
              {best?.candidate_image_id} scored {bestScore.toFixed(4)}, at or above the{" "}
              {threshold.toFixed(2)} threshold — it was ingested{" "}
              {dayOnly(best?.candidate_ingested_at)}.
              {staleBar &&
                ` This check ran at ${result.threshold.toFixed(2)}; re-run it to decide the match at ${threshold.toFixed(2)}.`}
            </Notice>
          )}

          <Section
            bodyless
            style={{
              padding: "16px",
              display: "flex",
              alignItems: "center",
              gap: "20px",
              flexWrap: "wrap",
            }}
          >
            <div style={{ display: "flex", flexDirection: "column", gap: "2px" }}>
              <span
                style={{
                  fontSize: "11px",
                  fontWeight: 500,
                  textTransform: "uppercase",
                  letterSpacing: ".06em",
                  color: "var(--vv-faint)",
                }}
              >
                Closest similarity
              </span>
              <span
                style={{
                  fontFamily: MONO,
                  fontVariantNumeric: "tabular-nums",
                  fontSize: "34px",
                  fontWeight: 600,
                  lineHeight: 1.05,
                  letterSpacing: "-.02em",
                }}
              >
                {bestScore === null ? "—" : bestScore.toFixed(4)}
              </span>
            </div>
            <div style={{ width: "1px", alignSelf: "stretch", background: "var(--vv-border)" }} />
            <div style={{ display: "flex", flexDirection: "column", gap: "4px", minWidth: "220px", flex: 1 }}>
              <p style={{ margin: 0, color: "var(--vv-muted)", lineHeight: 1.55, maxWidth: "70ch" }}>
                {result
                  ? `The closest image in the corpus is ${closeness} this one — ${best?.candidate_image_id}, ingested ${dayOnly(best?.candidate_ingested_at)}. ${Math.max(candidates.length - 1, 0)} further candidate(s) are listed below, best first.`
                  : "Give a link and press the button. Nothing is added to the corpus unless you ask for it."}
              </p>
              <div style={{ display: "flex", gap: "6px", flexWrap: "wrap" }}>
                {result?.primary_match_found !== undefined && (
                  <span style={badgeStyle(result.primary_match_found ? "match" : "no_match")}>
                    {result.primary_match_found
                      ? `above the ${result.threshold?.toFixed(2)} threshold`
                      : `below the ${result.threshold?.toFixed(2)} threshold`}
                  </span>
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
              <span style={{ fontSize: "11px", color: "var(--vv-faint)" }}>
                same size, same ground, no crop — turning is a viewing control
              </span>
            }
            bodyStyle={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "16px" }}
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
              <div key={index} style={{ display: "flex", flexDirection: "column", gap: "8px", minWidth: 0 }}>
                <ImageFrame src={panel.src} alt={panel.tag} tag={panel.tag} rotation={panel.rotation} />
                <RotateControl
                  value={panel.rotation}
                  onChange={panel.onRotate}
                  disabled={!panel.src}
                />
                <div style={{ display: "flex", flexDirection: "column", gap: "2px", minWidth: 0 }}>
                  <span style={{ fontFamily: MONO, fontSize: "11px", overflow: "hidden", textOverflow: "ellipsis" }}>
                    {panel.id || "—"}
                  </span>
                  <span
                    style={{
                      fontSize: "11px",
                      color: "var(--vv-faint)",
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                    }}
                  >
                    {panel.meta}
                  </span>
                </div>
              </div>
            ))}
          </Section>

          <Section
            bodyless
            title={
              <div style={{ display: "flex", alignItems: "baseline", gap: "10px", flexWrap: "wrap" }}>
                <h2 style={{ fontSize: "15px", fontWeight: 600, margin: 0 }}>Closest matches</h2>
                <span style={{ fontSize: "12px", color: "var(--vv-muted)" }}>
                  pick one to compare against the query
                </span>
              </div>
            }
          >
            <div
              className="vv-scroll"
              style={{ padding: "16px", display: "flex", gap: "12px", overflowX: "auto" }}
            >
              {candidates.length === 0 && (
                <span style={{ color: "var(--vv-faint)", fontSize: "12px" }}>
                  No candidates yet.
                </span>
              )}
              {candidates.map((candidate, index) => {
                const on = index === selected;
                return (
                  <button
                    key={candidate.candidate_image_id}
                    type="button"
                    onClick={() => setSelected(index)}
                    title={candidate.source_url || ""}
                    style={{
                      flex: "0 0 132px",
                      width: "132px",
                      minWidth: 0,
                      overflow: "hidden",
                      display: "flex",
                      flexDirection: "column",
                      gap: "6px",
                      textAlign: "left",
                      padding: "8px",
                      borderRadius: "10px",
                      cursor: "pointer",
                      background: on ? "var(--vv-accent-subtle)" : "var(--vv-surface)",
                      border: `1px solid ${on ? "var(--vv-accent)" : "var(--vv-border)"}`,
                      boxShadow: on ? "var(--vv-shadow-md)" : "none",
                      color: "var(--vv-text)",
                    }}
                  >
                    <div style={{ position: "relative" }}>
                      <ImageFrame src={candidate.__url} alt="" radius="6px" maxHeight="none" />
                      <span
                        style={{
                          position: "absolute",
                          top: "6px",
                          left: "6px",
                          padding: "2px 7px",
                          borderRadius: "999px",
                          background: index === 0 ? "var(--vv-accent)" : "var(--vv-scrim)",
                          color: "#fff",
                          fontSize: "9.5px",
                          fontWeight: 600,
                          letterSpacing: ".06em",
                        }}
                      >
                        {index === 0 ? "CLOSEST" : `#${index + 1}`}
                      </span>
                    </div>
                    <div style={{ display: "flex", alignItems: "baseline", justifyContent: "space-between", gap: "6px" }}>
                      <span
                        style={{
                          fontFamily: MONO,
                          fontVariantNumeric: "tabular-nums",
                          fontSize: "16px",
                          fontWeight: 600,
                          letterSpacing: "-.01em",
                        }}
                      >
                        {candidate.image_score?.toFixed(3)}
                      </span>
                      <span
                        style={{
                          fontSize: "10px",
                          color: "var(--vv-faint)",
                          textTransform: "uppercase",
                          letterSpacing: ".05em",
                        }}
                      >
                        similar
                      </span>
                    </div>
                    <div
                      style={{
                        height: "4px",
                        borderRadius: "999px",
                        background: "var(--vv-sunken)",
                        overflow: "hidden",
                      }}
                    >
                      <div
                        style={{
                          height: "100%",
                          width: `${((candidate.image_score || 0) * 100).toFixed(1)}%`,
                          background: "var(--vv-accent)",
                          borderRadius: "999px",
                        }}
                      />
                    </div>
                    <div style={{ display: "flex", flexDirection: "column", gap: "1px", minWidth: 0, overflow: "hidden" }}>
                      <span
                        style={{
                          display: "block",
                          maxWidth: "100%",
                          fontFamily: MONO,
                          fontSize: "10px",
                          color: "var(--vv-muted)",
                          overflow: "hidden",
                          textOverflow: "ellipsis",
                          whiteSpace: "nowrap",
                        }}
                      >
                        {candidate.candidate_image_id}
                      </span>
                      <span
                        style={{
                          display: "block",
                          maxWidth: "100%",
                          fontSize: "10px",
                          color: "var(--vv-faint)",
                          whiteSpace: "nowrap",
                          overflow: "hidden",
                          textOverflow: "ellipsis",
                        }}
                      >
                        {dayOnly(candidate.candidate_ingested_at)}
                      </span>
                    </div>
                  </button>
                );
              })}
            </div>

            <div
              style={{
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                gap: "12px",
                padding: "10px 16px",
                borderTop: "1px solid var(--vv-border)",
                borderBottom: "1px solid var(--vv-border)",
                background: "var(--vv-sunken)",
                flexWrap: "wrap",
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: "14px", flexWrap: "wrap" }}>
                <span
                  style={{
                    fontSize: "11px",
                    fontWeight: 600,
                    textTransform: "uppercase",
                    letterSpacing: ".06em",
                    color: "var(--vv-muted)",
                  }}
                >
                  Metafields
                </span>
                <label style={{ display: "flex", alignItems: "center", gap: "7px", cursor: "pointer", fontSize: "12px", color: "var(--vv-muted)" }}>
                  <input type="checkbox" checked={diffOnly} onChange={(event) => setDiffOnly(event.target.checked)} />
                  Only fields that differ from the query
                </label>
                <label style={{ display: "flex", alignItems: "center", gap: "7px", cursor: "pointer", fontSize: "12px", color: "var(--vv-muted)" }}>
                  <input type="checkbox" checked={markDiff} onChange={(event) => setMarkDiff(event.target.checked)} />
                  Mark differences
                </label>
              </div>
              <div style={{ display: "flex", alignItems: "center", gap: "6px", flexWrap: "wrap" }}>
                <span style={{ fontSize: "11px", color: "var(--vv-faint)", fontFamily: MONO }}>
                  {columns.length} of {ALL_COLUMNS.length} fields
                </span>
                <GhostButton active={pickerOpen} onClick={() => setPickerOpen((open) => !open)}>
                  Choose fields
                </GhostButton>
                <DownloadButton href={matchesCsvUrl(baseUrl)}>CSV</DownloadButton>
              </div>
            </div>

            {pickerOpen && (
              <div
                className="vv-scroll"
                style={{
                  padding: "16px",
                  borderBottom: "1px solid var(--vv-border)",
                  display: "flex",
                  flexDirection: "column",
                  gap: "14px",
                  maxHeight: "320px",
                  overflow: "auto",
                }}
              >
                {GROUPS.map(([id, label, groupColumns]) => (
                  <div key={id} style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
                    <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                      <span
                        style={{
                          fontSize: "11px",
                          fontWeight: 600,
                          textTransform: "uppercase",
                          letterSpacing: ".06em",
                          color: "var(--vv-muted)",
                        }}
                      >
                        {label}
                      </span>
                      <GhostButton
                        style={{ height: "20px", padding: "0 7px", borderRadius: "999px", fontSize: "11px" }}
                        onClick={() =>
                          setVisibleColumns((current) =>
                            Array.from(new Set(current.concat(groupColumns.map((c) => c[0]))))
                          )
                        }
                      >
                        all
                      </GhostButton>
                      <GhostButton
                        style={{ height: "20px", padding: "0 7px", borderRadius: "999px", fontSize: "11px" }}
                        onClick={() =>
                          setVisibleColumns((current) =>
                            current.filter((name) => !groupColumns.some((c) => c[0] === name))
                          )
                        }
                      >
                        none
                      </GhostButton>
                    </div>
                    <div style={{ display: "flex", flexWrap: "wrap", gap: "6px" }}>
                      {groupColumns.map(([name, , columnLabel]) => {
                        const on = visibleColumns.includes(name);
                        return (
                          <button
                            key={name}
                            type="button"
                            title={name}
                            onClick={() =>
                              setVisibleColumns((current) =>
                                on ? current.filter((c) => c !== name) : current.concat([name])
                              )
                            }
                            style={{
                              height: "26px",
                              padding: "0 10px",
                              borderRadius: "999px",
                              cursor: "pointer",
                              fontSize: "11.5px",
                              background: on ? "var(--vv-accent-subtle)" : "var(--vv-surface)",
                              border: `1px solid ${on ? "var(--vv-accent-border)" : "var(--vv-border)"}`,
                              color: on ? "var(--vv-accent)" : "var(--vv-muted)",
                            }}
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

            <div
              style={{
                padding: "10px 16px",
                borderTop: "1px solid var(--vv-border)",
                fontSize: "11px",
                color: "var(--vv-faint)",
                lineHeight: 1.55,
              }}
            >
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
