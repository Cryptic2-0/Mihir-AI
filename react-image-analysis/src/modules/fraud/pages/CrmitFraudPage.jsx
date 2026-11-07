/**
 * CRMIT Fraud panel: pictures that have duplicates, the most duplicated first.
 *
 * Every stored photograph has a vector. `scripts/fill_lookalikes.py` walks the
 * pgvector index from each one and keeps every pair 95% or more alike in
 * `image_lookalikes`. This screen lists PICTURES, not pairs: one row per picture,
 * sorted by how many duplicates were found for it, and a picture already shown as
 * another row's duplicate never gets a row of its own (`lookalikes.rank`), so a
 * photograph filed ten times is one row with ten duplicates, not ten rows.
 *
 * Each row shows the picture, where it was filed and what this service found
 * about it, and its duplicates as thumbnails; opening it shows every duplicate
 * with its own filing and findings. "Not looked at" is never a pass.
 *
 * **Why 95%.** Tried at 90% on 500 photographs (2026-11-07): the band from 90% to
 * 95% was mostly one employee's face at two different sites, which is no
 * duplicate. A picture whose duplicates were filed for another IHB is the case
 * head office looks for first, so it has a tile of its own.
 *
 * The filters, the page and the open picture are in the address
 * (`?ihbs=different&employees=same&min=0.98&open=img-…`) so a link lands where it was sent.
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
// Duplicate thumbnails shown on a row; the rest are counted.
const STRIP = 5;

// How a picture and its duplicates were filed: all for one IHB (or by one
// employee), or for more than one. The two combine.
const SPREAD = [
  { value: "", label: "All" },
  { value: "same", label: "Same" },
  { value: "different", label: "Different" },
];
const spreadOf = (value) => (SPREAD.some((one) => one.value === value) ? value : "");

const BARS = [
  { value: "0.95", label: "95%+" },
  { value: "0.98", label: "98%+" },
];

/** "96%" from 0.9612. Floored, so 0.9499 never reads as the 95% it did not reach. */
export function percent(similarity) {
  return similarity == null ? EMPTY : `${Math.floor(Number(similarity) * 100)}%`;
}

/** How two filings are related: the thing that decides whether a duplicate matters. */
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

/** One filing in a line: IHB over date and employee. */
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

/** A row's duplicates as small thumbnails, the closest first, the rest counted. */
function Strip({ row }) {
  const shown = (row.duplicates || []).slice(0, STRIP);
  const more = row.count - shown.length;
  return (
    <span className="flex items-center gap-1.5">
      {shown.map((one) => (
        <span key={one.image_id} title={`${percent(one.similarity)} · ${one.dealer_name || one.dealer_id || ""}`}>
          <Thumb row={{ source_url: one.url }} height={36} />
        </span>
      ))}
      {more > 0 && <span className="text-[11px] font-semibold text-muted-foreground">+{count(more)}</span>}
    </span>
  );
}

function runLine(run) {
  if (!run) return "The duplicate search has not been run yet.";
  const bar = run.min_similarity ? ` at ${percent(run.min_similarity)}` : "";
  if (!run.finished_at) {
    return `Search running${bar}: ${count(run.photos || 0)} photographs read so far.`;
  }
  return `Searched ${count(run.photos || 0)} photographs${bar}, finished ${dayOnly(run.finished_at)}.`;
}

export default function CrmitFraudPage({ baseUrl, live, revision, onNavigate }) {
  const [params, setParams] = useSearchParams();
  const ihbs = spreadOf(params.get("ihbs") || "");
  const employees = spreadOf(params.get("employees") || "");
  const min = BARS.some((one) => one.value === params.get("min")) ? params.get("min") : "0.95";
  const ihb = params.get("ihb") || "";
  const employee = params.get("employee") || "";
  const offset = Math.max(0, Number(params.get("offset")) || 0);
  const openId = params.get("open") || "";

  const write = useCallback((changes) => {
    setParams((current) => {
      const next = new URLSearchParams(current);
      for (const [key, value] of Object.entries(changes)) {
        if (value === "" || value === null || value === undefined || value === false) next.delete(key);
        else next.set(key, value === true ? "1" : String(value));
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
    getLookalikes(baseUrl,
      { min_similarity: min, ihbs, employees, ihb, employee, offset, limit: PAGE },
      controller.signal)
      .then((body) => {
        setData(body);
        setError("");
      })
      .catch((caught) => {
        if (caught?.name !== "AbortError" && !controller.signal.aborted) {
          setError(caught?.message || "The duplicates could not be read.");
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [baseUrl, live, revision, reload, min, ihbs, employees, ihb, employee, offset]);

  const rows = useMemo(
    () => (data?.pictures || []).map((row, at) => ({
      ...row,
      rank: offset + at + 1,
      found: row.image.findings?.stage,
    })),
    [data, offset],
  );

  const columns = useMemo(() => [
    ["rank", "rank", "#"],
    ["count", "num", "Duplicates", (row) => <b className="text-base text-foreground">{count(row.count)}</b>],
    ["photo", "id", "Picture", (row) => <Thumb row={{ source_url: row.image.url }} height={48} />],
    ["filed", "text", "Filed", (row) => <Filed side={row.image} />],
    ["found", "badge", "Found", (row) => <Found findings={row.image.findings} />],
    ["strip", "id", "Its duplicates", (row) => <Strip row={row} />],
    ["ihbs", "num", "IHBs", (row) => (row.ihbs > 1
      ? <Badge word="flagged">{count(row.ihbs)} IHBs</Badge>
      : <span className="text-muted-foreground">{row.ihbs ? "1 IHB" : EMPTY}</span>)],
    ["employees", "num", "Employees", (row) => count(row.employees)],
    ["closest", "num", "Closest", (row) => percent(row.closest)],
  ], []);

  if (!live) {
    return <PageState kind="offline" title="Not connected" detail="Nothing to show." />;
  }

  const counts = data?.counts;
  const total = data?.total ?? 0;
  const filtered = Boolean(ihb || employee || ihbs || employees);

  return (
    <div className="flex flex-col gap-5">
      {error && <Notice tone="bad">{error}</Notice>}

      <StatRow min="170px">
        <Stat label="Pictures with duplicates" value={counts ? count(counts.pictures) : "…"}
          note={`${percent(min)} alike or more`} onClick={() => write({ ihbs: "", employees: "" })}
          active={!ihbs && !employees} />
        <Stat label="Different IHBs" value={counts ? count(counts.different_ihbs) : "…"}
          note="filed for more than one IHB" onClick={() => write({ ihbs: "different", employees: "" })}
          active={ihbs === "different" && !employees} />
        <Stat label="Same IHB" value={counts ? count(counts.same_ihb) : "…"}
          note="all filed for one IHB" onClick={() => write({ ihbs: "same", employees: "" })}
          active={ihbs === "same" && !employees} />
        <Stat label="Same employee" value={counts ? count(counts.same_employee) : "…"}
          note="all filed by one employee" onClick={() => write({ ihbs: "", employees: "same" })}
          active={employees === "same" && !ihbs} />
        <Stat label="Different employees" value={counts ? count(counts.different_employees) : "…"}
          note="filed by more than one employee" onClick={() => write({ ihbs: "", employees: "different" })}
          active={employees === "different" && !ihbs} />
        <Stat label="Photographs involved" value={counts ? count(counts.photos) : "…"}
          note="a picture or a duplicate of one" />
      </StatRow>

      <Section
        bodyless
        title={(
          <span className="flex flex-col min-w-0">
            <h2 className="m-0 text-sm font-bold text-foreground">Pictures with duplicates</h2>
            <span className="text-[11px] text-muted-foreground">{runLine(data?.run)}</span>
          </span>
        )}
        aside={(
          <span className="flex items-center gap-2 flex-wrap">
            <span role="group" aria-label="IHB" className="flex items-center gap-1.5 text-[11px] font-semibold text-muted-foreground">
              IHB
              <Segmented options={SPREAD} value={ihbs} onChange={(next) => write({ ihbs: next })} />
            </span>
            <span role="group" aria-label="Employee" className="flex items-center gap-1.5 text-[11px] font-semibold text-muted-foreground">
              Employee
              <Segmented options={SPREAD} value={employees} onChange={(next) => write({ employees: next })} />
            </span>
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
            onSelectRow={(row) => write({ open: row.image.image_id })}
            rowKey={(row) => row.image.image_id}
            maxHeight="none"
            emptyMessage={
              !data ? "Reading the duplicates…"
                : filtered ? "No pictures match these filters."
                  : data.run ? "No picture has a duplicate this alike." : runLine(null)
            }
          />
        </div>
        <div className="px-5 py-3 border-t border-divider flex items-center justify-between gap-3 flex-wrap">
          <span className="text-[11px] text-muted-foreground">
            Most duplicates first; a picture shown as another&apos;s duplicate is not listed again.
            Click a row for every duplicate and what was found about each.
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
      title="Picture and its duplicates"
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
                : `${count(others.length)} duplicate${others.length === 1 ? "" : "s"}, closest first`}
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
                      <GhostButton size="sm" onClick={() => onOpen(one.image_id)}>Its duplicates</GhostButton>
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
