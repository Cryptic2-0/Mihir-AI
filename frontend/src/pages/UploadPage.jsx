import { useState } from "react";

import { API_BASE, postForm } from "../api.js";
import { Corners, ImageFrame, UrlLine, usePreviews } from "../components/Bits.jsx";
import { SceneFields, UsageLine } from "../components/Scene.jsx";

/**
 * Page 1 -- ingestion only.
 *
 * Picked images are embedded and written to the index. Nothing is matched
 * here; that is page 2's job.
 *
 * Each file makes three billable calls -- an image embed, the vision probe,
 * and an embed of the probe's answer -- so the answers and the cost are shown
 * per image rather than summarised away. The same answers are appended to the
 * scene CSV, which the link at the bottom downloads.
 */
export default function UploadPage() {
  const [files, setFiles] = useState([]);
  const [loading, setLoading] = useState(false);
  const [step, setStep] = useState("");
  const [error, setError] = useState("");
  const [results, setResults] = useState(null);

  const previews = usePreviews(files);

  function pickFiles(event) {
    setFiles(Array.from(event.target.files || []));
    setError("");
    setResults(null);
  }

  async function submit() {
    if (!files.length || loading) return;

    setLoading(true);
    setError("");
    setResults(null);
    try {
      const body = new FormData();
      let response;
      // One file goes to /images; several go to /images/batch, which embeds
      // them concurrently and reports per-file success.
      if (files.length > 1) {
        files.forEach((file) => body.append("files", file));
        setStep(`embedding ${files.length} images`);
        response = await postForm("/images/batch", body);
      } else {
        body.append("file", files[0]);
        setStep("embedding image");
        response = await postForm("/images", body);
      }
      setResults(response);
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
          Upload &amp; embed — every file picked is stored and indexed
        </div>

        <div className="controls">
          <input type="file" accept="image/*" multiple onChange={pickFiles} />
          <button
            type="button"
            className="btn btn-primary"
            onClick={submit}
            disabled={loading || !files.length}
          >
            {loading
              ? "Working…"
              : files.length > 1
                ? `Embed ${files.length} images`
                : "Embed image"}
          </button>
        </div>

        {loading && <div className="label">Working — {step}</div>}
        {error && <div className="alert">{error}</div>}
        {results && (
          <>
            <div className="label">
              {results.total_processed} embedded
              {results.total_failed > 0 ? `, ${results.total_failed} failed` : ""}.
            </div>
            <UsageLine usage={results.usage} prefix="Batch cost" />
            <div className="url">
              <a href={`${API_BASE}/scenes/export.csv`} target="_blank" rel="noreferrer">
                Download the scene CSV
              </a>
            </div>
          </>
        )}
      </div>

      {results && (
        <div className="cards cards-wide">
          {results.results.map((result, index) => {
            const ok = result.status === "success";
            return (
              <figure
                key={`${result.image_id}-${index}`}
                className={`blueprint card-item ${ok ? "ok" : "bad"}`}
              >
                <Corners />
                <div className="result-head">
                  <div className="label">{ok ? "Indexed" : "Failed"}</div>
                  {ok && result.dimensions ? (
                    <div className="dims">{result.dimensions}d</div>
                  ) : null}
                </div>
                {previews[index] ? (
                  <ImageFrame src={previews[index]} alt={files[index]?.name || "Upload"} />
                ) : null}
                <div className="id">{result.image_id}</div>
                {ok && result.url ? <UrlLine url={result.url} /> : null}
                {!ok && result.message ? <div className="msg">{result.message}</div> : null}
                {ok ? <SceneFields scene={result.scene} /> : null}
                {ok ? <UsageLine usage={result.usage} /> : null}
              </figure>
            );
          })}
        </div>
      )}
    </>
  );
}
