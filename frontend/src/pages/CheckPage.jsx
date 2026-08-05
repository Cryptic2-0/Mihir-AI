import { useState } from "react";

import { postForm } from "../api.js";
import { Corners, Empty, ImageFrame, UrlLine, usePreviews } from "../components/Bits.jsx";
import { ComparisonBar, SceneFields, UsageLine } from "../components/Scene.jsx";

// A hit this close is the same picture, not a resemblance. Called out so a
// copy already on file reads as an answer rather than a coincidence.
const IDENTICAL = 0.99;

/**
 * Page 2 -- checking only.
 *
 * The picked images are matched against the database and nothing is written:
 * `store_query=false` keeps the check read-only, so the preview on the left is
 * the local file rather than a stored copy.
 *
 * Two comparisons run per check. The image vectors answer "do these look
 * alike"; the vision probe answers "is this the same kind of site at the same
 * stage of work". Both are shown, because they disagree often enough to be
 * worth reading separately -- and the scene half costs an extra model call,
 * so it can be switched off.
 */
export default function CheckPage() {
  const [files, setFiles] = useState([]);
  const [alternatives, setAlternatives] = useState(2);
  const [compareScene, setCompareScene] = useState(true);
  const [loading, setLoading] = useState(false);
  const [step, setStep] = useState("");
  const [error, setError] = useState("");
  const [reports, setReports] = useState(null);

  const previews = usePreviews(files);

  function pickFiles(event) {
    setFiles(Array.from(event.target.files || []));
    setError("");
    setReports(null);
  }

  async function submit() {
    if (!files.length || loading) return;

    setLoading(true);
    setError("");
    setReports(null);
    const collected = [];
    try {
      // One request per file, in order, so the results line up with the
      // previews and a long selection fills in as it goes.
      for (let index = 0; index < files.length; index += 1) {
        setStep(`matching ${index + 1} of ${files.length}`);
        const body = new FormData();
        body.append("file", files[index]);
        body.append("alternatives", String(alternatives));
        body.append("store_query", "false");
        body.append("compare_scene", compareScene ? "true" : "false");
        collected.push(await postForm("/match", body));
        setReports([...collected]);
      }
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
      setStep("");
    }
  }

  return (
    <>
      <div className="blueprint panel">
        <Corners />
        <div className="label">
          Check — matched against the database, nothing is stored
        </div>

        <div className="controls">
          <input type="file" accept="image/*" multiple onChange={pickFiles} />
          <label className="field-inline">
            Runner-ups
            <input
              className="input"
              type="number"
              min="0"
              max="20"
              value={alternatives}
              onChange={(event) =>
                setAlternatives(Math.min(20, Math.max(0, Number(event.target.value) || 0)))
              }
            />
          </label>
          <label className="field-inline">
            <input
              type="checkbox"
              checked={compareScene}
              onChange={(event) => setCompareScene(event.target.checked)}
            />
            Compare scene
          </label>
          <button
            type="button"
            className="btn btn-primary"
            onClick={submit}
            disabled={loading || !files.length}
          >
            {loading ? "Working…" : files.length > 1 ? `Check ${files.length} images` : "Check image"}
          </button>
        </div>

        {loading && <div className="label">Working — {step}</div>}
        {error && <div className="alert">{error}</div>}
      </div>

      {reports?.map((report, index) => (
        <Report
          key={index}
          name={files[index]?.name || `Image ${index + 1}`}
          preview={previews[index]}
          report={report}
        />
      ))}
    </>
  );
}

function Report({ name, preview, report }) {
  const match = report.match;
  const identical = typeof match?.score === "number" && match.score >= IDENTICAL;
  // `score` stays the image similarity whichever way the list was ordered;
  // showing the combined figure when it did the ordering keeps the number on
  // screen and the number that chose this match the same number.
  const headline =
    report.ranked_by === "combined" && match?.comparison
      ? match.comparison.combined_score
      : match?.score;

  return (
    <section className="report">
      <div className="report-head">
        <div className="label">{name}</div>
        {identical && <span className="tag tag-accent">Already in the database</span>}
        <span className="scene-note">
          ranked by {report.ranked_by === "combined" ? "image + scene" : "image only"}
        </span>
      </div>

      <div className="results">
        <figure className="blueprint result">
          <Corners />
          <div className="label">Submitted</div>
          {preview ? <ImageFrame src={preview} alt={name} /> : <Empty>No preview.</Empty>}
          <SceneFields scene={report.query_scene} />
        </figure>

        <figure className="blueprint result">
          <Corners />
          <div className="result-head">
            <div className="label">Closest match</div>
            <div className="score">
              {typeof headline === "number" ? headline.toFixed(4) : "—"}
            </div>
          </div>
          {match ? (
            <>
              {match.url ? (
                <ImageFrame src={match.url} alt="Closest match" />
              ) : (
                <Empty>File not on disk.</Empty>
              )}
              <div className="id">{match.image_id}</div>
              {match.url && <UrlLine url={match.url} />}
              <SceneFields scene={match.scene} />
            </>
          ) : (
            <Empty>No match in database yet.</Empty>
          )}
        </figure>
      </div>

      {match?.comparison && <ComparisonBar comparison={match.comparison} />}

      {report.alternatives?.length > 0 && (
        <>
          <div className="label">Runner-ups</div>
          <div className="alts">
            {report.alternatives.map((alt) => (
              <figure key={alt.image_id} className="alt">
                {alt.url ? (
                  <ImageFrame src={alt.url} alt={alt.image_id} />
                ) : (
                  <Empty>No file.</Empty>
                )}
                <figcaption>
                  {(alt.comparison?.combined_score ?? alt.score).toFixed(4)} — {alt.image_id}
                </figcaption>
                <SceneFields scene={alt.scene} compact />
              </figure>
            ))}
          </div>
        </>
      )}

      <UsageLine usage={report.usage} prefix="Check cost" />
    </section>
  );
}
