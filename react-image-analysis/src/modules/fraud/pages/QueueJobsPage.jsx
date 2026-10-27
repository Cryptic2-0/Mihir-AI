import { useCallback, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { getQueueJobs } from "../api.js";
import DataTable, { nextSort } from "../components/DataTable.jsx";
import { DealerName, UserName } from "../components/Subject.jsx";
import { Badge, ChoiceMenu, GhostButton, ImageFrame, Modal, Notice, PageState, Section } from "../components/ui.jsx";
import { humanize, shortUrl } from "../lib/format.js";
import { useListLoad } from "../lib/listLoad.js";
import { routeFor } from "../routes.js";

const PAGE = 50;
const STATUSES = [
  { value: "active", label: "Waiting and running" },
  { value: "waiting", label: "Waiting" },
  { value: "running", label: "Running" },
  { value: "failed", label: "Failed" },
  { value: "done", label: "Done" },
];

export default function QueueJobsPage({ baseUrl, live, revision, onNavigate }) {
  const [params, setParams] = useSearchParams();
  const state = params.get("state") || "active";
  const requestedOffset = Number(params.get("offset"));
  const offset = Number.isSafeInteger(requestedOffset) && requestedOffset > 0 ? requestedOffset : 0;
  const [jobs, setJobs] = useState([]);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [sort, setSort] = useState({ key: null, dir: "desc" });
  const [photo, setPhoto] = useState("");

  const load = useCallback((signal) => {
    if (!live) return;
    setBusy(true);
    // One extra job answers whether a next page exists without a separate count.
    return getQueueJobs(baseUrl, "intake", { state, limit: PAGE + 1, offset }, signal)
      .then((body) => {
        setJobs(body.jobs || []);
        setLoaded(true);
        setError("");
      })
      .catch((exc) => {
        if (exc.name !== "AbortError") setError(exc.message);
      })
      .finally(() => {
        if (!signal?.aborted) setBusy(false);
      });
  }, [baseUrl, live, state, offset]);
  useListLoad(load, revision);

  const columns = [
    ["state", "badge", "Status", (job) => <Badge word={job.state === "failed" ? "error" : "none"}>{humanize(job.state)}</Badge>],
    ["dealer_id", "id", "Dealer", (job) => <DealerName id={job.dealer_id} />],
    ["post_user", "id", "Logged by", (job) => <UserName id={job.post_user} />],
    ["queued_at", "date", "Queued"],
    ["started_at", "date", "Started"],
    ["attempts", "num", "Attempts"],
    ["last_error", "text", "Last error"],
    ["source_url", "text", "Photo", (job) => job.source_url && (
      <span className="inline-flex items-center gap-2">
        <GhostButton size="sm" onClick={() => setPhoto(job.source_url)}>View photo</GhostButton>
        <span title={job.source_url}>{shortUrl(job.source_url)}</span>
      </span>
    )],
    ...(onNavigate ? [["follow", "text", "Follow", (job) => job.image_id && (
      <GhostButton size="sm" onClick={() => onNavigate("workflow", {
        subject: {
          image_id: job.image_id, source_url: job.source_url, dh_id: job.dh_id,
          subject: job.subject, label: "this photo",
        },
      })}>
        Workflow →
      </GhostButton>
    )]] : []),
  ];

  return (
    <div className="flex flex-col gap-6">
      <Link to={routeFor("pipeline")} className="text-xs text-primary hover:underline self-start">
        Back to pipeline report
      </Link>
      <Section title="Intake jobs" bodyless>
        <div className="px-6 py-3.5 border-b border-divider flex flex-wrap items-center gap-3">
          <ChoiceMenu options={STATUSES} value={state} empty="Waiting and running"
            onChange={(next) => setParams({ state: next || "active" })} />
          <GhostButton size="sm" onClick={() => load()} disabled={busy}>Refresh</GhostButton>
        </div>
        {loaded && error && (
          <div className="px-6 py-4"><Notice tone="bad">{error}</Notice></div>
        )}
        {!loaded ? (
          <PageState
            kind={error ? "database" : "loading"}
            title={error ? "The intake jobs did not load" : "Loading intake jobs"}
            detail={error || "Reading the intake queue."}
            {...(error ? { action: "Try again", onRetry: () => load() } : {})}
          />
        ) : (
          <div aria-busy={busy}>
            <DataTable plain columns={columns} rows={jobs.slice(0, PAGE)}
              rowKey={(job) => job.job_id} sort={sort}
              onSort={(key) => setSort((current) => nextSort(current, key))}
              maxHeight="60vh" emptyMessage="No intake jobs match this status." />
          </div>
        )}
        <div className="px-6 py-3.5 border-t border-divider flex items-center justify-between gap-3">
          <span className="text-xs text-muted-foreground">Page {Math.floor(offset / PAGE) + 1}</span>
          <div className="flex gap-2">
            <GhostButton size="sm" disabled={busy || offset === 0}
              onClick={() => setParams({ state, offset: String(Math.max(0, offset - PAGE)) })}>Previous</GhostButton>
            <GhostButton size="sm" disabled={busy || jobs.length <= PAGE}
              onClick={() => setParams({ state, offset: String(offset + PAGE) })}>Next</GhostButton>
          </div>
        </div>
      </Section>
      <Modal open={Boolean(photo)} onClose={() => setPhoto("")} title="Intake photograph">
        <ImageFrame src={photo} alt="Intake photograph" ratio="4/3" maxHeight="65vh" />
      </Modal>
    </div>
  );
}
