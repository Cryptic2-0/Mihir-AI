/**
 * Corpus: what the index holds, and what putting it there cost.
 *
 * Every number is `GET /main/corpus`, which reads them off the scene CSV. None
 * of the arithmetic is done here — a screen that computed its own totals would
 * be a second opinion about the bill, and the bill only has one correct answer.
 */
import { useCallback, useEffect, useState } from "react";

import {
  Endpoint,
  MixBar,
  Notice,
  PageHeading,
  Section,
  Stat,
  StatRow,
} from "../components/Bits.jsx";
import { getCorpus } from "../api.js";
import { count, humanize, usd } from "../lib/format.js";

export default function CorpusPage({ baseUrl, live, revision }) {
  const [report, setReport] = useState(null);
  const [error, setError] = useState("");

  const load = useCallback(() => {
    if (!live) {
      setReport(null);
      return;
    }
    getCorpus(baseUrl)
      .then((body) => {
        setReport(body);
        setError("");
      })
      .catch((exc) => {
        setReport(null);
        setError(exc.message);
      });
  }, [baseUrl, live]);

  useEffect(load, [load, revision]);

  const images = report?.total_images ?? 0;
  const gap = report ? report.total_scene_embeddings - report.total_images : 0;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "16px" }}>
      <PageHeading title="Corpus">What the index holds, and what putting it there cost.</PageHeading>

      {error && <Notice>{error}</Notice>}
      {!live && !error && (
        <Notice tone="warn">No API is answering at this address, so there is nothing to count.</Notice>
      )}

      <StatRow min="180px">
        <Stat
          label="Image vectors"
          value={count(report?.total_embeddings ?? 0)}
          note="default namespace"
        />
        <Stat
          label="Scene vectors"
          value={count(report?.total_scene_embeddings ?? 0)}
          note="scene namespace"
        />
        <Stat label="Dimension" value={count(report?.dimension ?? 0)} note="multimodal embedding" />
        <Stat
          label="Scene records"
          value={count(images)}
          // A gap between the two means one side of the pair failed to write:
          // a probe that never ran, or a CSV that could not be opened.
          note={gap === 0 ? "rows in scenes.csv" : `${Math.abs(gap)} out of step with the vectors`}
        />
        <Stat label="Total tokens" value={count(report?.total_tokens ?? 0)} note="everything ingested so far" />
        <Stat label="Total spend" value={usd(report?.total_cost_usd ?? 0, 2)} note="vision + embeddings" />
        <Stat
          label="Avg / image"
          value={usd(report?.avg_cost_per_image_usd ?? 0, 6)}
          note="measured, not modelled"
        />
        <Stat label="Metafields" value={count(report?.field_count ?? 0)} note="per image, from FIELDS" />
      </StatRow>

      <div
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(320px, 1fr))",
          gap: "16px",
          alignItems: "start",
        }}
      >
        <Section title="What the corpus is of" aside={<Endpoint>primary_subject</Endpoint>}>
          {(report?.subject_mix || []).length === 0 && (
            <span style={{ fontSize: "12px", color: "var(--vv-faint)" }}>
              Nothing has been ingested yet.
            </span>
          )}
          {(report?.subject_mix || []).slice(0, 8).map((slice) => (
            <MixBar
              key={slice.key}
              label={humanize(slice.label || slice.key)}
              share={slice.share}
              value={`${Math.round(slice.share * 100)}%`}
            />
          ))}
          {images > 0 && (
            <span style={{ fontSize: "11px", color: "var(--vv-faint)", lineHeight: 1.5 }}>
              Measured over {count(images)} ingested image{images === 1 ? "" : "s"}. The
              questionnaire covers shopfronts, interiors, roads and documents as well as
              construction sites, because fewer than half of these are building work.
            </span>
          )}
        </Section>

        <Section
          title="Where the money goes"
          aside={
            <span style={{ fontSize: "11px", color: "var(--vv-faint)" }}>
              {usd(report?.avg_cost_per_image_usd ?? 0, 6)} / image measured
            </span>
          }
        >
          {(report?.cost_mix || []).length === 0 && (
            <span style={{ fontSize: "12px", color: "var(--vv-faint)" }}>
              Nothing has been spent yet.
            </span>
          )}
          {(report?.cost_mix || []).map((line) => (
            <MixBar
              key={line.key}
              mono
              label={line.key}
              share={line.share}
              value={`${Math.round(line.share * 100)}%`}
            />
          ))}
          {(report?.cost_mix || []).length > 0 && (
            <span style={{ fontSize: "11px", color: "var(--vv-faint)", lineHeight: 1.5 }}>
              Vision output is the line to attack before any of the others. Thought tokens bill at
              the output rate and are counted inside it.
            </span>
          )}
        </Section>
      </div>
    </div>
  );
}
