/**
 * "Find look-alikes" on the Pipeline page: the API runs
 * `scripts/fill_lookalikes.py --new` in the background -- every photo embedded
 * since the last run is matched against the stored photos at 95%, through the
 * pgvector index. No model call, no cost. The pairs feed the Look-alike photos page.
 *
 * New photos are kept by the fraud check itself (its corpus search's 95% matches),
 * so this is for the photos embedded before that, or anything it missed. It runs
 * in small batches with a rest between them, because the stage record database
 * has 1 GB of memory and the index does not fit: slow on purpose.
 */
import { useCallback, useEffect, useState } from "react";

import { Btn, Notice, Section } from "./ui.jsx";
import { getLookalikeFill, startLookalikeFill } from "../api.js";
import { count, shortDate } from "../lib/format.js";

export default function LookalikeFill({ baseUrl, poll = 3000 }) {
  const [state, setState] = useState(null);
  const [error, setError] = useState("");
  const [pressing, setPressing] = useState(false);

  const read = useCallback(async (signal) => {
    try {
      setState(await getLookalikeFill(baseUrl, signal));
      setError("");
    } catch (exc) {
      if (exc.name !== "AbortError") setError(exc.message);
    }
  }, [baseUrl]);

  useEffect(() => {
    const controller = new AbortController();
    read(controller.signal);
    return () => controller.abort();
  }, [read]);

  // While a run goes, ask again every few seconds.
  const running = Boolean(state?.running);
  useEffect(() => {
    if (!running) return undefined;
    const timer = setTimeout(() => read(), poll);
    return () => clearTimeout(timer);
  }, [running, state, poll, read]);

  async function press() {
    setPressing(true);
    setError("");
    try {
      setState(await startLookalikeFill(baseUrl));
    } catch (exc) {
      setError(exc.status === 409 ? "A run is already going." : exc.message);
      read();
    } finally {
      setPressing(false);
    }
  }

  const last = state?.last_run;
  return (
    <Section
      title="Look-alike photos"
      subtitle="Pairs of stored photos 95% or more alike, for the Look-alike photos page"
      aside={(
        <Btn size="sm" kind="primary" busy={pressing} disabled={!state || running || pressing} onClick={press}>
          Find look-alikes
        </Btn>
      )}
    >
      <div className="flex flex-col gap-1.5 text-xs text-foreground/85">
        {state && (
          <span>
            {state.waiting
              ? `${count(state.waiting)} photos embedded since the last run have not been matched yet.`
              : "Every embedded photo has been read."}
            {last?.finished_at ? ` Last finished run: ${shortDate(last.finished_at)}.` : " No run on record."}
          </span>
        )}
        {running && (
          <span className="text-primary font-semibold" role="status">
            Running{state.by ? ` (started by ${state.by})` : ""}: {count(state.photos)} photos read,{" "}
            {count(state.pairs)} pairs found…
          </span>
        )}
        {!running && state?.finished_at && !state.error && (
          <span className="text-muted-foreground">
            Last run read {count(state.photos)} photos and found {count(state.pairs)} pairs
            {` (${shortDate(state.finished_at)}).`}
          </span>
        )}
        {state?.error && <Notice tone="bad">The last run failed: {state.error}</Notice>}
        {error && <Notice tone="bad">{error}</Notice>}
        <span className="text-[11px] text-muted-foreground">
          New photos are added as the fraud check runs; this catches up the older ones. No model
          call and no cost. It reads 100 photos at a time with a rest between, so it is slow on
          purpose and the database keeps answering everyone else — best pressed outside busy hours.
        </span>
      </div>
    </Section>
  );
}
