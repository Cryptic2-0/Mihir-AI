/**
 * CRMIT Fraud panel: photographs that look alike, matched across the whole corpus.
 *
 * Every stored photograph has a vector. `scripts/fill_lookalikes.py` walks the
 * pgvector index from each one and keeps every pair 90% or more alike in
 * `image_lookalikes`; this screen lists those pairs, closest first, and opens any
 * photograph to show every visit that filed it and every photograph like it,
 * each with what this service found about it.
 *
 * **A pair is not a finding.** Two visits to one site a week apart are 95% alike
 * because the site is the same; the same picture filed for two IHBs is what head
 * office is looking for. So each pair says which it is (different IHB, same IHB,
 * same employee), the list opens on every pair, and the Different IHB tile narrows
 * it to the ones that matter most. What each photograph's own check concluded sits
 * beside it, in History's words ("Looked at", "Flagged", "Not looked at"), and
 * "Not looked at" is never a pass.
 *
 * The filters, the page and the open photograph are in the address
 * (`?scope=different_ihb&min=0.95&open=img-…`) so a link lands where it was sent.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";

import DataTable from "../components/DataTable.jsx";
import EvidenceImage from "../components/EvidenceImage.jsx";
import { STAGE_TONE, STAGE_WORD, Thumb } from "../components/VisitParts.jsx";
import {
  Badge, Eyebrow, GhostButton, Modal, Notice, PageState, Pager, SearchInput, Section, Segmented,
  Spinner, Stat, StatRow,
} from "../components/ui.jsx";
import { getLookalike, getLookalikes } from "../api.js";
import { EMPTY, count, dayOnly } from "../lib/format.js";

const PAGE = 50;

const SCOPES = [
  { value: "all", label: "All pairs" },
  { value: "different_ihb", label: "Different IHB" },
  { value: "same_ihb", label: "Same IHB" },
];

const BARS = [
  { value: "0.9", label: "90%+" },
  { value: "0.95", label: "95%+" },
  { value: "0.98", label: "98%+" },
];

/** "96%" from 0.9612. Floored, so 0.8999 never reads as the 90% it did not reach. */
export function percent(similarity) {
  return similarity == null ? EMPTY : `${Math.floor(Number(similarity) * 100)}%`;
}

/** How two filings are related: the thing that decides whether a pair matters. */
export function relation(pair) {
  if (pair.a?.dealer_id && pair.b?.dealer_id && pair.a.dealer_id !== pair.b.dealer_id) {
    return pair.same_employee ? "Different IHB, same employee" : "Different IHB";
  }
  if (pair.same_ihb) return pair.same_employee ? "Same IHB, same employee" : "Same IHB";
  return "Not on the visit index";
}

function relationTone(pair) {
  return pair.a?.dealer_id && pair.b?.dealer_id && pair.a.dealer_id !== pair.b.dealer_id
    ? "flagged"
    : "none";
}

/** One side's filing in a line: date, IHB, employee. */
function Filed({ side }) {
  if (!side) return EMPTY;
  const ihb = side.dealer_name || (side.dealer_id ? `IHB ${side.dealer_id}` : "");
  const who = side.user_name || (side.post_user ? `Employee ${side.post_user}` : "");
  if (!ihb && !who && !side.visit_date) {
    return <span className="text-muted-foreground">No visit on the index</span>;
  }
  return (
    <span className="flex flex-col leading-tight">
      <span className="font-semibold text-foreground">{ihb || EMPTY}</span>
      <span className="text-[11px] text-muted-foreground">
        {[side.visit_date ? dayOnly(side.visit_date) : "", who].filter(Boolean).join(" · ")}
      </span>
    </span>
  );
}

/** What this service found about one photograph, as History says it. */
function Found({ findings, detail = false }) {
  const stage = findings?.stage || "not_examined";
  return (
    <span className="flex flex-col gap-1 items-start">
      <Badge word={STAGE_TONE[stage] || "none"}>{STAGE_WORD[stage] || "Not known"}</Badge>
      {detail && findings?.detail && (
        <span className="text-[11px] text-muted-foreground whitespace-normal">{findings.detail}</span>
      )}
    </span>
  );
}

function runLine(run) {
  if (!run) return "The look-alike search has not been run yet.";
  const bar = run.min_similarity ? ` at ${percent(run.min_similarity)}` : "";
  if (!run.finished_at) {
    return `Search running${bar}: ${count(run.photos || 0)} photographs read so far.`;
  }
  return `Searched ${count(run.photos || 0)} photographs${bar}, finished ${dayOnly(run.finished_at)}.`;
}

export default function CrmitFraudPage({ baseUrl, live, revision, onNavigate }) {
  const [params, setParams] = useSearchParams();
  const scope = SCOPES.some((one) => one.value === params.get("scope")) ? params.get("scope") : "all";
  const min = BARS.some((one) => one.value === params.get("min")) ? params.get("min") : "0.9";
  const ihb = params.get("ihb") || "";
  const employee = params.get("employee") || "";
  const offset = Math.max(0, Number(params.get("offset")) || 0);
  const openId = params.get("open") || "";

  const write = useCallback((changes) => {
    setParams((current) => {
      const next = new URLSearchParams(current);
      for (const [key, value] of Object.entries(changes)) {
        if (value === "" || value === null || value === undefined) next.delete(key);
        else next.set(key, String(value));
      }
      // A narrower list starts on its first page.
      if (!("offset" in changes) && !("open" in changes)) next.delete("offset");
      return next;
    }, { replace: true });
  }, [setParams]);

  // The two search boxes are typed into; the address follows a moment later.
  const [ihbText, setIhbText] = useState(ihb);
  const [employeeText, setEmployeeText] = useState(employee);
  useEffect(() => setIhbText(ihb), [ihb]);
  useEffect(() => setEmployeeText(employee), [employee]);
  useEffect(() => {
    const timer = setTimeout(() => {
      if (ihbText.trim() !== ihb || employeeText.trim() !== employee) {
        write({ ihb: ihbText.trim(), employee: employeeText.trim() });
      }
    }, 400);
    return () => clearTimeout(timer);
  }, [ihbText, employeeText, ihb, employee, write]);

  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    if (!live) return undefined;
    const controller = new AbortController();
    setLoading(true);
    getLookalikes(baseUrl, { min_similarity: min, scope, ihb, employee, offset, limit: PAGE },
      controller.signal)
      .then((body) => {
        setData(body);
        setError("");
      })
      .catch((caught) => {
        if (caught?.name !== "AbortError" && !controller.signal.aborted) {
          setError(caught?.message || "The look-alikes could not be read.");
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [baseUrl, live, revision, reload, min, scope, ihb, employee, offset]);

  const rows = useMemo(
    () => (data?.pairs || []).map((pair) => ({
      ...pair,
      key: `${pair.a.image_id}-${pair.b.image_id}`,
      alike: pair.similarity,
      link: relation(pair),
    })),
    [data],
  );

  const columns = useMemo(() => [
    ["alike", "num", "Alike", (row) => <b className="text-foreground">{percent(row.similarity)}</b>],
    ["a_photo", "id", "Photo", (row) => <Thumb row={{ source_url: row.a.url }} height={36} />],
    ["a_filed", "text", "Filed", (row) => <Filed side={row.a} />],
    ["a_found", "badge", "Found", (row) => <Found findings={row.a.findings} />],
    ["b_photo", "id", "Look-alike", (row) => <Thumb row={{ source_url: row.b.url }} height={36} />],
    ["b_filed", "text", "Filed", (row) => <Filed side={row.b} />],
    ["b_found", "badge", "Found", (row) => <Found findings={row.b.findings} />],
    ["link", "badge", "Link", (row) => <Badge word={relationTone(row)}>{row.link}</Badge>],
  ], []);

  if (!live) {
    return <PageState kind="offline" title="Not connected" detail="Nothing to show." />;
  }

  const counts = data?.counts;
  const total = data?.total ?? 0;
  const filtered = Boolean(ihb || employee || scope !== "all");

  return (
    <div className="flex flex-col gap-5">
      {error && <Notice tone="bad">{error}</Notice>}

      <StatRow min="170px">
        <Stat label="Pairs" value={counts ? count(counts.pairs) : "…"} note={`${percent(min)} alike or more`}
          onClick={() => write({ scope: "all" })} active={scope === "all"} />
        <Stat label="Different IHB" value={counts ? count(counts.different_ihb) : "…"} tone="danger"
          note="one picture, two accounts" onClick={() => write({ scope: "different_ihb" })}
          active={scope === "different_ihb"} />
        <Stat label="Same IHB" value={counts ? count(counts.same_ihb) : "…"} note="often a repeat visit"
          onClick={() => write({ scope: "same_ihb" })} active={scope === "same_ihb"} />
        <Stat label="Photographs" value={counts ? count(counts.photos) : "…"} note="in at least one pair" />
      </StatRow>

      <Section
        bodyless
        title={(
          <span className="flex flex-col min-w-0">
            <h2 className="m-0 text-sm font-bold text-foreground">Look-alike photographs</h2>
            <span className="text-[11px] text-muted-foreground">{runLine(data?.run)}</span>
          </span>
        )}
        aside={(
          <span className="flex items-center gap-2 flex-wrap">
            <Segmented options={SCOPES} value={scope} onChange={(next) => write({ scope: next })} />
            <Segmented options={BARS} value={min} onChange={(next) => write({ min: next })} />
            <SearchInput value={ihbText} onChange={setIhbText} placeholder="IHB number" className="w-36" />
            <SearchInput value={employeeText} onChange={setEmployeeText} placeholder="Employee id"
              className="w-32" />
            {loading ? <Spinner /> : (
              <GhostButton size="sm" onClick={() => setReload((value) => value + 1)}>Refresh</GhostButton>
            )}
          </span>
        )}
      >
        <div aria-busy={loading}>
          <DataTable
            plain
            columns={columns}
            rows={rows}
            onSelectRow={(row) => write({ open: row.a.image_id })}
            rowKey={(row) => row.key}
            maxHeight="none"
            emptyMessage={
              !data ? "Reading the look-alikes…"
                : filtered ? "No pairs match these filters."
                  : data.run ? "No photographs are this alike." : runLine(null)
            }
          />
        </div>
        <div className="px-5 py-3 border-t border-divider flex items-center justify-between gap-3 flex-wrap">
          <span className="text-[11px] text-muted-foreground">
            Click a pair to see the photograph, every photograph like it, and what was found about each.
          </span>
          {total > PAGE && (
            <Pager total={total} limit={PAGE} offset={offset} onOffset={(next) => write({ offset: next })} />
          )}
        </div>
      </Section>

      {openId && (
        <LookalikeDetail
          baseUrl={baseUrl}
          imageId={openId}
          min={min}
          onOpen={(next) => write({ open: next })}
          onClose={() => write({ open: "" })}
          onNavigate={onNavigate}
        />
      )}
    </div>
  );
}

/** One photograph opened: where it was filed, what was found, and every photograph like it. */
function LookalikeDetail({ baseUrl, imageId, min, onOpen, onClose, onNavigate }) {
  const [state, setState] = useState({ status: "loading" });

  useEffect(() => {
    const controller = new AbortController();
    setState({ status: "loading" });
    getLookalike(baseUrl, imageId, { min_similarity: min }, controller.signal)
      .then((body) => setState({ status: "ok", body }))
      .catch((caught) => {
        if (caught?.name !== "AbortError" && !controller.signal.aborted) {
          setState({ status: "error", error: caught?.message || "This photograph could not be read." });
        }
      });
    return () => controller.abort();
  }, [baseUrl, imageId, min]);

  const workflow = (id) => onNavigate?.("workflow", { subject: { image_id: id } });
  const body = state.body;
  const others = body?.lookalikes || [];

  return (
    <Modal
      open
      onClose={onClose}
      maxWidth="1100px"
      title="Photograph and its look-alikes"
      toolbar={<span className="font-mono text-[11px] text-muted-foreground truncate">{imageId}</span>}
      aside={<GhostButton size="sm" onClick={() => workflow(imageId)}>Open workflow</GhostButton>}
    >
      {state.status === "loading" && (
        <span className="flex items-center gap-2 text-xs text-muted-foreground"><Spinner /> Reading the photograph…</span>
      )}
      {state.status === "error" && <Notice tone="bad">{state.error}</Notice>}
      {state.status === "ok" && (
        <div className="flex flex-col gap-5">
          <div className="grid gap-5 md:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
            {body.image.url ? (
              <EvidenceImage src={body.image.url} alt="" className="w-full max-h-96 object-contain rounded-xl border border-border bg-subtle" />
            ) : <span className="text-muted-foreground">{EMPTY}</span>}
            <div className="flex flex-col gap-4 min-w-0">
              <div className="flex flex-col gap-1.5">
                <Eyebrow>What was found</Eyebrow>
                <Found findings={body.image.findings} detail />
              </div>
              <div className="flex flex-col gap-1.5">
                <Eyebrow>
                  Filed {body.filings.length === 1 ? "once" : `${count(body.filings.length)} times`}
                </Eyebrow>
                {body.filings.length === 0 && (
                  <span className="text-xs text-muted-foreground">No visit on the index names this photograph.</span>
                )}
                {body.filings.map((one) => (
                  <div key={one.dh_id} className="flex items-center justify-between gap-3 text-xs">
                    <Filed side={one} />
                    <span className="font-mono text-[11px] text-muted-foreground">visit {one.dh_id}</span>
                  </div>
                ))}
                {body.filings.length > 1 && (
                  <Notice tone="warn">
                    This exact picture was filed on more than one visit.
                  </Notice>
                )}
              </div>
            </div>
          </div>

          <div className="flex flex-col gap-3">
            <Eyebrow>
              {others.length === 0
                ? `No stored photograph is ${percent(min)} alike or more`
                : `${count(others.length)} look-alike${others.length === 1 ? "" : "s"}, closest first`}
            </Eyebrow>
            <div className="grid gap-3 grid-cols-[repeat(auto-fill,minmax(230px,1fr))]">
              {others.map((one) => {
                const pair = { a: body.filings[0] || body.image, b: one, same_ihb: one.same_ihb,
                  same_employee: one.same_employee };
                return (
                  <div key={one.image_id} className="flex flex-col gap-2 p-3 rounded-xl border border-border bg-card">
                    {one.url ? (
                      <EvidenceImage src={one.url} alt="" loading="lazy"
                        className="w-full h-40 object-cover rounded-lg border border-border bg-subtle" />
                    ) : <span className="h-40 grid place-items-center text-muted-foreground">{EMPTY}</span>}
                    <span className="flex items-center justify-between gap-2">
                      <b className="font-mono text-base text-foreground">{percent(one.similarity)}</b>
                      <Badge word={relationTone(pair)}>{relation(pair)}</Badge>
                    </span>
                    <Filed side={one} />
                    <Found findings={one.findings} detail />
                    <span className="flex gap-2 pt-1">
                      <GhostButton size="sm" onClick={() => onOpen(one.image_id)}>Its look-alikes</GhostButton>
                      <GhostButton size="sm" onClick={() => workflow(one.image_id)}>Workflow</GhostButton>
                    </span>
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      )}
    </Modal>
  );
}
