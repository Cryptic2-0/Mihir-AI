/**
 * A flagged or fraud visit on History, opened in the Verdict screen's window
 * (`VerdictOverlay`) rather than the visit window Turned away's layout came from:
 * both photographs, the rules that fired, the model's call, where head office
 * stands, and the ruling at the foot when it is still awaited.
 *
 * The visit row carries only the id of its worst comparison (`comparison_id`), so
 * the comparison is read by id (`GET /compare/{id}`, decorated like a list row).
 * If it cannot be read the visit window opens instead: the visit is still worth
 * showing, and a blank window says nothing.
 */
import { useEffect, useState } from "react";

import VerdictOverlay, { toRow } from "./VerdictOverlay.jsx";
import { VisitDetail } from "./VisitParts.jsx";
import { decideReview, getVerdict } from "../api.js";

/** Whether History opens this visit in the Verdict window: a flagged visit, or any
 *  visit under the Flagged or Fraud tab, that has a comparison to open. */
export function opensAsVerdict(row, outcome) {
  if (!row?.comparison_id) return false;
  return row.stage === "flagged" || outcome === "flagged" || outcome === "fraud";
}

/**
 * `onRuled` runs once a ruling has saved: the caller moves on to the next photo,
 * as the Verdict screen does (`moveOn`).
 */
export default function VisitVerdict({ row, baseUrl, onClose, onPrev, onNext, loading, onNavigate,
                                       onChanged, onRuled }) {
  const id = row?.comparison_id || "";
  const [state, setState] = useState({ id: "", verdict: null, failed: false });
  const [deciding, setDeciding] = useState("");
  // A ruling that did not save, said in the window: without it the buttons reset
  // and the photo stays in Flagged with nothing to say why.
  const [failure, setFailure] = useState({ id: "", message: "" });
  const [reads, setReads] = useState(0);

  useEffect(() => {
    if (!id) return undefined;
    const controller = new AbortController();
    getVerdict(baseUrl, id, controller.signal)
      .then((body) => setState({ id, verdict: toRow(body), failed: false }))
      .catch((exc) => {
        if (exc.name !== "AbortError") setState({ id, verdict: null, failed: true });
      });
    return () => controller.abort();
  }, [baseUrl, id, reads]);

  const current = state.id === id ? state : { verdict: null, failed: false };
  if (!row) return null;
  if (current.failed) {
    return <VisitDetail row={row} onClose={onClose} onPrev={onPrev} onNext={onNext}
      loading={loading} onNavigate={onNavigate} />;
  }

  // Head office rules here as on the Verdict screen; the window then re-reads the
  // comparison, so it shows the ruling it just took.
  async function rule(verdict, approved, note) {
    const imageId = verdict.review_image_id;
    if (!imageId || deciding) return;
    setDeciding(imageId);
    setFailure({ id: "", message: "" });
    try {
      await decideReview(baseUrl, imageId, {
        approved, subject: verdict.subject ?? verdict.review_subject ?? "", note,
      });
      setReads((n) => n + 1);
      onChanged?.();
      onRuled?.();
    } catch (exc) {
      setFailure({ id, message: `The ruling was not saved: ${exc.message}` });
    } finally {
      setDeciding("");
    }
  }

  return (
    <VerdictOverlay
      row={current.verdict}
      loading={!current.verdict || loading}
      baseUrl={baseUrl}
      onNavigate={onNavigate}
      onClose={onClose}
      onPrev={onPrev}
      onNext={onNext}
      onDecideReview={rule}
      deciding={deciding}
      error={failure.id === id ? failure.message : ""}
    />
  );
}
