/**
 * What the vision model read off an image, and what reading it cost.
 *
 * These are the eight answers the construction questionnaire asks for. Each
 * one is written to Pinecone as metadata, embedded as its own vector, and
 * appended to the scene CSV — so what is on screen here is the same row that
 * comes back out of `/api/v1/scenes/export.csv`.
 */

/** The four enum answers, in the order the questionnaire asks them. */
const LABELS = [
  ["scene", "Scene"],
  ["construction_state", "State"],
  ["activity_level", "Activity"],
  ["ppe_observed", "PPE"],
];

export function SceneFields({ scene, compact = false }) {
  if (!scene) return null;
  if (scene.status === "error") {
    return <div className="msg">Scene analysis failed: {scene.message}</div>;
  }
  if (scene.status === "disabled") {
    return <div className="scene-note">Scene analysis is switched off.</div>;
  }

  const equipment = scene.equipment || [];
  const materials = scene.materials || [];

  return (
    <div className="scene">
      <dl className="scene-grid">
        {LABELS.map(([key, name]) =>
          scene[key] ? (
            <div className="scene-cell" key={key}>
              <dt>{name}</dt>
              <dd>{scene[key]}</dd>
            </div>
          ) : null
        )}
        <div className="scene-cell">
          <dt>People</dt>
          <dd>{scene.people_count ?? "—"}</dd>
        </div>
      </dl>

      {/* Empty is an answer here, not a gap: "no machinery visible" is what
          the model said, and hiding the row would read as "not asked". */}
      <ItemRow name="Equipment" items={equipment} />
      <ItemRow name="Materials" items={materials} />

      {!compact && scene.summary ? <p className="scene-summary">{scene.summary}</p> : null}

      {!compact && (
        <div className="scene-flags">
          <span className={scene.indexed ? "tag tag-accent" : "tag"}>
            {scene.indexed ? "Scene vector indexed" : "Not indexed"}
          </span>
          {scene.recorded ? <span className="tag">Written to CSV</span> : null}
          {scene.model ? <span className="scene-note">{scene.model}</span> : null}
        </div>
      )}
    </div>
  );
}

function ItemRow({ name, items }) {
  return (
    <div className="scene-items">
      <span className="scene-items-name">{name}</span>
      {items.length ? (
        items.map((item) => (
          <span className="chip" key={item}>
            {item}
          </span>
        ))
      ) : (
        <span className="scene-note">none visible</span>
      )}
    </div>
  );
}

/** Tokens and dollars for one image, or for a whole batch. */
export function UsageLine({ usage, prefix = "Cost" }) {
  if (!usage) return null;
  return (
    <div className="usage">
      <span className="usage-cost">
        {prefix} ${usage.cost_usd?.toFixed(6)}
      </span>
      <span className="scene-note">
        {usage.total_tokens?.toLocaleString()} tokens — {usage.vision_input_tokens} in,{" "}
        {usage.vision_output_tokens} out
        {usage.vision_thought_tokens ? `, ${usage.vision_thought_tokens} thinking` : ""},{" "}
        {usage.image_embed_tokens + usage.scene_embed_tokens} embed
        {usage.estimated ? " (embed tokens estimated)" : ""}
      </span>
    </div>
  );
}

/**
 * How a match compares to the upload on scene, not on pixels.
 *
 * `image_score` is the similarity this endpoint has always returned;
 * `scene_score` is the cosine between the two descriptions and `agreement`
 * is how many of the structured fields are literally equal. The list is
 * ordered by `combined_score`.
 */
export function ComparisonBar({ comparison }) {
  if (!comparison) return null;
  const { image_score, scene_score, agreement, combined_score } = comparison;

  return (
    <div className="compare">
      <div className="compare-scores">
        <Metric name="Image" value={image_score} />
        <Metric name="Scene" value={scene_score} />
        <Metric name="Fields" value={agreement} />
        <Metric name="Combined" value={combined_score} strong />
      </div>
      <div className="compare-fields">
        {(comparison.matched_fields || []).map((field) => (
          <span className="chip chip-ok" key={field}>
            {field.replace(/_/g, " ")}
          </span>
        ))}
        {(comparison.differing_fields || []).map((field) => (
          <span className="chip chip-bad" key={field}>
            {field.replace(/_/g, " ")}
          </span>
        ))}
      </div>
    </div>
  );
}

function Metric({ name, value, strong = false }) {
  return (
    <div className={strong ? "metric metric-strong" : "metric"}>
      <span className="metric-name">{name}</span>
      <span className="metric-value">
        {typeof value === "number" ? value.toFixed(4) : "—"}
      </span>
    </div>
  );
}
