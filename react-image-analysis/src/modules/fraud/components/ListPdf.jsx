/**
 * "Download PDF" on a list screen: every row the screen lists under its filters,
 * every page of it, as one printable document with the photographs -- the History
 * report's way (the browser's own print, "Save as PDF"), for a whole list at once.
 *
 * It reads the list the way Export CSV does (`collectVerdicts`), draws one `Entry`
 * per row into a copy laid out off-screen, waits for that copy's photographs, and
 * prints it. While the copy is mounted the page prints only the copy; it is taken
 * away once the print dialog closes. The copy is off-screen rather than hidden for
 * the reason FraudReportModal gives: a photograph turned upright is sized from its
 * measured frame, and a `display: none` copy has no size.
 *
 * It opens on the whole pipeline's figures (`GET /pipeline`'s funnel: what was
 * processed and where it ended, never what it cost). Given `employeeOf`, the
 * entries are grouped by field employee in the Employees view's order (most on
 * the list first), each group under that employee's own figures: the Employees
 * view's line for these filters, and their own funnel (`/pipeline/employees`).
 * A figure that cannot be read is left out; the entries print regardless.
 *
 * `document.title` is the file name Chrome offers for the PDF, so it is set to
 * `tag` and the date for the length of the print.
 */
import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { GhostButton } from "./ui.jsx";
import { getPipeline, getPipelineEmployees } from "../api.js";
import { NAME_BATCH, collectVerdicts } from "../lib/verdictCsv.js";
import { funnelTiles, groupByEmployee, nameAndId, photosLoaded } from "../lib/listPdf.js";
import { count, dayOnly } from "../lib/format.js";

/** The most one document holds; above every list on stage today (3,135). */
export const PDF_MAX = 5000;

const PRINT_CSS = `
.list-pdf-print { position: fixed; left: -10000px; top: 0; width: 700px; }
@media print {
  body > *:not(.list-pdf-print) { display: none !important; }
  .list-pdf-print { position: static !important; width: auto !important; }
  .list-pdf-print .pdf-entry, .list-pdf-print .pdf-tiles { break-inside: avoid; }
  .list-pdf-print .pdf-employee-head { break-inside: avoid; break-after: avoid; }
}
`;

/** One headline figure, the History report's way: label above, figure large. */
function Tile({ label, value, tone }) {
  const bad = tone === "bad" && Number(value) > 0;
  return (
    <div className={`flex flex-col gap-1 rounded-lg border border-border bg-muted/30 px-3 py-2 min-w-28 ${bad ? "border-l-4 border-l-destructive" : ""}`}>
      <span className="text-[10px] font-semibold uppercase tracking-wider text-muted-foreground leading-snug">{label}</span>
      <b className={`text-base font-bold tabular-nums leading-tight ${bad ? "text-destructive" : "text-foreground"}`}>
        {typeof value === "number" ? count(value) : value}
      </b>
    </div>
  );
}

function Tiles({ tiles }) {
  const shown = tiles.filter((one) => one.value !== null && one.value !== undefined && one.value !== "");
  if (!shown.length) return null;
  return (
    <div className="pdf-tiles grid grid-cols-4 gap-2">
      {shown.map((one) => <Tile key={one.label} {...one} />)}
    </div>
  );
}

const visits = (stats) => {
  if (!stats?.first_visit) return null;
  const from = dayOnly(stats.first_visit);
  const to = dayOnly(stats.last_visit);
  return !to || to === from ? from : `${from} – ${to}`;
};

/** The figures at the head of one employee's entries. */
function employeeTiles(group, funnel) {
  const stats = group.stats || {};
  const own = funnelTiles(funnel).filter((one) => one.label !== "Not an image");
  return [
    { label: "On this list", value: group.rows.length, tone: "bad" },
    { label: "IHBs", value: stats.ihbs ?? null },
    { label: "Visits", value: visits(stats) },
    { label: "Objected", value: stats.objected || null },
    ...own,
  ];
}

/** Each group with the number its first entry prints with, counting on across groups. */
function numbered(groups) {
  let next = 1;
  return groups.map((group) => {
    const first = next;
    next += group.rows.length;
    return { group, first };
  });
}

/** `call(slice)` over `ids`, `size` at a time, the answers' `employees` merged. */
async function inBatches(ids, size, call) {
  const merged = {};
  for (let at = 0; at < ids.length; at += size) {
    Object.assign(merged, (await call(ids.slice(at, at + size)))?.employees || {});
  }
  return merged;
}

function today() {
  return new Date().toISOString().slice(0, 10);
}

/**
 * @param params    The screen's own filters, as its list request sends them.
 * @param fetchPage An api.js getter, `(baseUrl, params, signal)`.
 * @param rowsKey   The key the rows come under in its answer.
 * @param names     `(rows, signal) => {users, dealers}`, or null for none.
 * @param Entry     Draws one row: `{ row, names, baseUrl, index }`.
 * @param employeeOf     Whose row it is (an employee id), to group by; or null.
 * @param fetchEmployees The screen's Employees-view getter, `(baseUrl, params, signal)`.
 * @param print     What prints; `window.print` outside tests.
 */
export default function ListPdf({
  baseUrl, params, fetchPage, rowsKey, title, subtitle = "", tag, names = null, Entry,
  employeeOf = null, fetchEmployees = null,
  max = PDF_MAX, print = () => window.print(),
}) {
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState("");
  const [doc, setDoc] = useState(null);
  const copy = useRef(null);
  const controller = useRef(null);

  useEffect(() => () => controller.current?.abort(), []);

  const download = async () => {
    controller.current?.abort();
    const abort = new AbortController();
    controller.current = abort;
    setBusy(true);
    setStatus("");
    try {
      const rows = await collectVerdicts(
        (page) => fetchPage(baseUrl, page, abort.signal),
        { ...params },
        { rowsKey, max, onProgress: (got, of) => setStatus(`Fetched ${count(got)} of ${count(of)}…`) },
      );
      if (!rows.length) {
        setStatus("No rows match these filters.");
        setBusy(false);
        return;
      }
      let named = { users: {}, dealers: {} };
      let unnamed = false;
      if (names) {
        setStatus("Reading names…");
        try {
          named = (await names(rows, abort.signal)) || named;
        } catch (exc) {
          if (exc.name === "AbortError") throw exc;
          unnamed = true;
        }
      }
      setStatus("Reading the figures…");
      const signal = abort.signal;
      // Each figure is a nicety: one that fails is left out, and never stops the file.
      const quiet = (promise) => promise.catch((exc) => {
        if (exc.name === "AbortError") throw exc;
        return null;
      });
      const overview = await quiet(getPipeline(baseUrl, { limit: 1 }, signal).then((body) => body?.counts || null));
      let groups = null;
      let funnels = {};
      if (employeeOf) {
        const order = fetchEmployees
          ? await quiet(fetchEmployees(baseUrl, { ...params }, signal).then((body) => body?.employees || null))
          : null;
        groups = groupByEmployee(rows, employeeOf, order);
        const ids = groups.map((group) => group.emp_id).filter(Boolean);
        funnels = (await quiet(inBatches(ids, NAME_BATCH, (slice) => getPipelineEmployees(baseUrl, slice, signal)))) || {};
      }
      setDoc({
        rows, names: { users: {}, dealers: {}, ...named }, unnamed, overview, funnels,
        groups: groups || [{ emp_id: null, rows, stats: null }],
        employees: groups ? groups.filter((group) => group.emp_id).length : null,
      });
    } catch (exc) {
      if (exc.name !== "AbortError") setStatus(`Could not make the PDF: ${exc.message}`);
      setBusy(false);
    }
  };

  // The copy is drawn: wait for its photographs, then print it and take it away.
  useEffect(() => {
    if (!doc) return undefined;
    let stopped = false;
    let timer = null;
    const started = Date.now();
    // Long enough for a slow photo host, never for ever: what has not come by then
    // prints as an empty frame rather than holding the file back.
    const patience = Math.max(60000, doc.rows.length * 300);
    const tick = () => {
      if (stopped) return;
      const photos = photosLoaded(copy.current);
      if (photos.done < photos.of && Date.now() - started < patience) {
        setStatus(`Loading photos ${count(photos.done)} of ${count(photos.of)}…`);
        timer = setTimeout(tick, 400);
        return;
      }
      const before = document.title;
      document.title = `${tag}-${today()}`;
      try {
        print();
      } finally {
        document.title = before;
      }
      const n = doc.rows.length;
      const missing = photos.of - photos.done + photos.failed;
      setStatus(
        (n >= max
          ? `Printed the first ${count(max)} entries. Narrow the filters for the rest.`
          : `Printed ${count(n)} entr${n === 1 ? "y" : "ies"}.`)
        + (missing ? ` ${count(missing)} photo${missing === 1 ? "" : "s"} could not be loaded.` : "")
        + (doc.unnamed ? " Employee names could not be read, so ids are shown." : ""),
      );
      setDoc(null);
      setBusy(false);
    };
    timer = setTimeout(tick, 0);
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [doc]);

  return (
    <span className="inline-flex items-center gap-2">
      <GhostButton size="sm" onClick={download} disabled={busy}
        title="Every row under this screen's filters, all pages, as one PDF">
        Download PDF
      </GhostButton>
      {status && (
        <span className="text-[11px] text-muted-foreground max-w-64" role="status">{status}</span>
      )}
      {doc && createPortal(
        <div ref={copy} className="list-pdf-print p-6 bg-white text-black">
          <style>{PRINT_CSS}</style>
          <h2 className="m-0 text-lg font-bold">{title}</h2>
          <p className="m-0 mb-4 text-xs text-muted-foreground">
            {[subtitle, `${count(doc.rows.length)} entr${doc.rows.length === 1 ? "y" : "ies"}`, `Report date ${today()}`]
              .filter(Boolean).join(" · ")}
          </p>
          <section data-overview className="flex flex-col gap-2 mb-5">
            <h3 className="m-0 text-sm font-semibold text-foreground">Overview</h3>
            <Tiles tiles={[
              { label: "Entries in this file", value: doc.rows.length },
              { label: "Field employees", value: doc.employees },
              ...funnelTiles(doc.overview),
            ]} />
            {doc.overview && (
              <p className="m-0 text-[11px] text-muted-foreground">
                Photos processed and where they ended are across the whole pipeline, not only this list.
              </p>
            )}
          </section>
          {numbered(doc.groups).map(({ group, first }) => (
            <section key={group.emp_id ?? "all"} data-employee={group.emp_id ?? undefined}
              className="flex flex-col gap-3 mb-6">
              {group.emp_id !== null && (
                <div className="pdf-employee-head flex flex-col gap-2 border-t-2 border-foreground/70 pt-3">
                  <h3 className="m-0 text-base font-bold text-foreground">
                    {group.emp_id ? nameAndId(doc.names.users, group.emp_id) : "No employee on file"}
                  </h3>
                  {group.emp_id && <Tiles tiles={employeeTiles(group, doc.funnels[group.emp_id])} />}
                </div>
              )}
              {group.rows.map((row, at) => (
                <Entry key={at} row={row} names={doc.names} baseUrl={baseUrl} index={first + at} />
              ))}
            </section>
          ))}
        </div>,
        document.body,
      )}
    </span>
  );
}
