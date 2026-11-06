/**
 * Fraud employees — the History page's report of head office's upheld rulings.
 *
 * Only a person's word puts anybody here: a ruling head office UPHELD ("Fraud"
 * on the Verdict screen). Confirmed frauds and refusals upheld (a photograph
 * refused at intake, challenged, and kept refused -- how often somebody had to
 * upload again, not fraud) are counted apart. What counts is decided once,
 * server-side, in `app/core/fraud_employees.py`.
 *
 * A row opens that employee's report. The list carries counts; the report is read
 * when it opens (`GET /history/fraud-employees/{emp_id}`) and draws each fraud as a
 * case the business can read. A "Details" popup chooses which details the cases show,
 * on screen and in the PDF; the report prints to a PDF through the browser's own
 * dialog. Export CSV downloads the list as shown.
 */
import { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";

import DetailsMenu from "./DetailsMenu.jsx";
import FraudCase from "./FraudCase.jsx";
import { Btn, GhostButton, Modal, Notice, Section } from "./ui.jsx";
import { getFraudEmployee, getFraudEmployees } from "../api.js";
import { fraudCsv } from "../lib/fraudCsv.js";
import { count, dayOnly, shortDate } from "../lib/format.js";
import { defaultTicks, loadTicks, saveTicks } from "../lib/reportDetails.js";

/**
 * While a report is open, the page prints only the report.
 *
 * The print copy is laid out off-screen rather than hidden: a photograph turned
 * upright is sized from its measured frame, and a `display: none` copy has no size,
 * so it would print sideways.
 *
 * It is measured at 700px and printed at the page's own width, which is about 718px on
 * A4 with default margins. A turned photograph is sized once, from the frame it was
 * measured in (the frame's ResizeObserver does not run again in the print layout), and
 * `overflow: hidden` clips whatever outgrows the frame it prints in. So the measuring
 * width stays under the printable one: the printed frames are the same size or larger
 * than the ones the photographs were fitted to, never smaller.
 */
const PRINT_CSS = `
.fraud-report-print { position: fixed; left: -10000px; top: 0; width: 700px; }
@media print {
  body > *:not(.fraud-report-print) { display: none !important; }
  .fraud-report-print { position: static !important; width: auto !important; }
  .fraud-report-print .fraud-card { break-inside: avoid; }
}
`;

function today() {
  return new Date().toISOString().slice(0, 10);
}

function saveCsv(employees) {
  const blob = new Blob([fraudCsv(employees)], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `fraud-employees-${today()}.csv`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

function range(from, to) {
  if (!from) return "—";
  return to && to !== from ? `${from} – ${to}` : from;
}

function Stat({ value, label, tone }) {
  return (
    <div className="flex-1 min-w-32 rounded-xl border border-border px-3 py-2">
      <b className={`block text-lg font-semibold tabular-nums ${tone === "bad" ? "text-destructive" : ""}`}>{value}</b>
      <span className="text-[11px] text-muted-foreground">{label}</span>
    </div>
  );
}

/** One employee's report: the frauds as cases, then the refusals that stood. */
function Report({ person, detail, ticks }) {
  const frauds = detail.frauds || [];
  const refusals = detail.refusals || [];
  const { employee, activity, summary } = detail;
  const who = [];
  if (ticks.emp && employee) {
    if (employee.code) who.push(`code ${employee.code}`);
    if (employee.active != null) who.push(employee.active ? "active" : "no longer active");
  }
  const more = ticks.empmore && employee
    ? [employee.manager && `reports to ${employee.manager}`, employee.state, employee.joined && `joined ${employee.joined}`]
      .filter(Boolean).join(" · ")
    : "";
  const worked = ticks.activity && activity
    ? [
        activity.photos_checked != null && `${count(activity.photos_checked)} photos checked`,
        activity.photos_flagged != null && `${count(activity.photos_flagged)} flagged by the check`,
        activity.visits_filed != null && `${count(activity.visits_filed)} visits on file`,
      ].filter(Boolean).join(" · ")
    : "";
  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-col gap-0.5">
        <p className="m-0 text-xs text-muted-foreground">
          Employee {person.emp_id} · head office's confirmed rulings · printed {today()}
          {who.length ? ` · ${who.join(" · ")}` : ""}
        </p>
        {more && <p className="m-0 text-xs text-muted-foreground">{more}</p>}
        {worked && <p className="m-0 text-xs text-muted-foreground">{worked}</p>}
      </div>

      {ticks.summary && summary && (
        <div className="flex flex-wrap gap-3">
          <Stat value={summary.frauds} label="confirmed frauds" tone="bad" />
          <Stat value={summary.different_ihb} label="matched a photo filed for a different IHB" />
          <Stat value={range(summary.first_filed, summary.last_filed)} label="visits filed" />
          <Stat value={range(summary.first_ruled, summary.last_ruled)} label="ruled by head office" />
        </div>
      )}

      <section className="flex flex-col gap-3">
        <h3 className="m-0 text-sm font-semibold text-foreground">Confirmed frauds ({frauds.length})</h3>
        {frauds.length === 0 && <p className="m-0 text-xs text-muted-foreground">None.</p>}
        {frauds.map((item) => (
          <FraudCase key={`${item.dh_id}-${item.ruling?.decided_at}`} item={item} ticks={ticks} />
        ))}
      </section>

      <section className="flex flex-col gap-2">
        <h3 className="m-0 text-sm font-semibold text-foreground">Refusals upheld ({refusals.length})</h3>
        <p className="m-0 text-xs text-muted-foreground">
          Photos refused at intake that were challenged and kept refused. Not fraud: how often a
          photo had to be uploaded again.
        </p>
        {refusals.length > 0 && (
          <table className="w-full text-xs border-collapse">
            <thead>
              <tr className="text-left text-muted-foreground">
                <th className="py-1 pr-3 font-medium">Visit</th>
                <th className="py-1 pr-3 font-medium">IHB</th>
                <th className="py-1 pr-3 font-medium">Why refused</th>
                <th className="py-1 font-medium">Head office</th>
              </tr>
            </thead>
            <tbody>
              {refusals.map((item) => (
                <tr key={`${item.dh_id}-${item.decided_at}`} className="border-t border-divider align-top">
                  <td className="py-1.5 pr-3 font-mono">{dayOnly(item.visit_date) || "—"}</td>
                  <td className="py-1.5 pr-3">{item.ihb_name || item.ihb_id || "—"}</td>
                  <td className="py-1.5 pr-3">{item.why_refused || "—"}</td>
                  <td className="py-1.5">{item.note || "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </div>
  );
}

export default function FraudEmployees({ baseUrl, live, revision }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [hideRefusalOnly, setHideRefusalOnly] = useState(false);
  const [openId, setOpenId] = useState("");
  const [ticks, setTicks] = useState(loadTicks);
  // The opened employee's report. `id` says whose, so a report still in flight for
  // the last row opened is never drawn under this one.
  const [report, setReport] = useState({ id: "", data: null, error: "" });

  useEffect(() => {
    if (!live) return undefined;
    const controller = new AbortController();
    getFraudEmployees(baseUrl, controller.signal)
      .then((body) => {
        setData(body);
        setError("");
      })
      .catch((exc) => {
        if (exc.name !== "AbortError") setError(exc.message);
      });
    return () => controller.abort();
  }, [baseUrl, live, revision]);

  useEffect(() => {
    if (!live || !openId) return undefined;
    const controller = new AbortController();
    getFraudEmployee(baseUrl, openId, controller.signal)
      .then((body) => setReport({ id: openId, data: body, error: "" }))
      .catch((exc) => {
        if (exc.name !== "AbortError") setReport({ id: openId, data: null, error: exc.message });
      });
    return () => controller.abort();
  }, [baseUrl, live, openId, revision]);

  const employees = useMemo(() => {
    const all = data?.employees || [];
    return hideRefusalOnly ? all.filter((one) => one.frauds > 0) : all;
  }, [data, hideRefusalOnly]);
  const open = (data?.employees || []).find((one) => one.emp_id === openId) || null;
  const title = (person) => person.name || `Employee ${person.emp_id}`;
  const current = report.id === openId;
  const detail = current ? report.data : null;
  const detailError = current ? report.error : "";

  function setTick(key, on) {
    const next = { ...ticks, [key]: on };
    setTicks(next);
    saveTicks(next);
  }
  function setAll(next) {
    setTicks(next);
    saveTicks(next);
  }

  return (
    <Section
      title="Fraud employees"
      aside={
        <span className="flex items-center gap-2">
          <GhostButton size="sm" onClick={() => setHideRefusalOnly((on) => !on)}>
            {hideRefusalOnly ? "Show refusal-only" : "Hide refusal-only"}
          </GhostButton>
          <Btn size="sm" disabled={!employees.length} onClick={() => saveCsv(employees)}>
            Export CSV
          </Btn>
        </span>
      }
    >
      <p className="m-0 text-xs text-muted-foreground">
        Employees with a ruling head office upheld. Confirmed frauds are flagged photos head
        office called fraud; refusals upheld are refused photos they challenged and lost.
      </p>
      {error && <Notice tone="bad">{error}</Notice>}
      {data?.untied > 0 && (
        <Notice tone="warn">
          {count(data.untied)} upheld ruling{data.untied === 1 ? "" : "s"} could not be tied to an employee.
        </Notice>
      )}
      {data && !employees.length ? (
        <p className="m-0 text-xs text-muted-foreground">Head office has not upheld any ruling yet.</p>
      ) : (
        <table className="w-full text-sm border-collapse">
          <thead>
            <tr className="text-left text-[11px] text-muted-foreground">
              <th className="py-2 pr-3 font-medium">Employee</th>
              <th className="py-2 pr-3 font-medium text-right">Confirmed frauds</th>
              <th className="py-2 pr-3 font-medium text-right">Refusals upheld</th>
              <th className="py-2 font-medium">Last ruling</th>
            </tr>
          </thead>
          <tbody>
            {employees.map((person) => (
              <tr
                key={person.emp_id}
                onClick={() => setOpenId(person.emp_id)}
                className="border-t border-divider cursor-pointer hover:bg-subtle"
              >
                <td className="py-2 pr-3">
                  <span className="font-semibold text-foreground">{title(person)}</span>
                  <span className="ml-2 text-[11px] text-muted-foreground font-mono">{person.emp_id}</span>
                </td>
                <td className={`py-2 pr-3 text-right tabular-nums font-semibold ${person.frauds ? "text-destructive" : ""}`}>
                  {person.frauds}
                </td>
                <td className="py-2 pr-3 text-right tabular-nums">{person.refusals_upheld}</td>
                <td className="py-2 text-xs text-muted-foreground">{shortDate(person.last_ruling_at) || "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {open && (
        <>
          <Modal
            open
            onClose={() => setOpenId("")}
            maxWidth="860px"
            title={title(open)}
            aside={
              <span className="flex items-center gap-2">
                <DetailsMenu
                  ticks={ticks}
                  coverage={detail?.coverage || {}}
                  crmOk={detail ? detail.sources?.crm !== "unavailable" : true}
                  onChange={setTick}
                  onReset={() => setAll(defaultTicks())}
                  onAll={() => setAll(Object.fromEntries(Object.keys(defaultTicks()).map((key) => [key, true])))}
                />
                {/* The print copy is built from the loaded report: until then it would print blank. */}
                <Btn size="sm" kind="primary" disabled={!detail} onClick={() => window.print()}>
                  Download PDF
                </Btn>
              </span>
            }
          >
            {detail ? (
              <Report person={open} detail={detail} ticks={ticks} />
            ) : detailError ? (
              <Notice tone="bad">{detailError}</Notice>
            ) : (
              <p className="m-0 text-xs text-muted-foreground">Loading the report…</p>
            )}
          </Modal>
          {detail &&
            createPortal(
              <div className="fraud-report-print p-6 bg-white text-black">
                <style>{PRINT_CSS}</style>
                <h2 className="m-0 mb-3 text-lg font-bold">{title(open)} — fraud report</h2>
                <Report person={open} detail={detail} ticks={ticks} />
              </div>,
              document.body,
            )}
        </>
      )}
    </Section>
  );
}
