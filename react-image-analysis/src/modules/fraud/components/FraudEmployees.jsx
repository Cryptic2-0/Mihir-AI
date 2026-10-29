/**
 * Fraud employees — the History page's report of head office's upheld rulings.
 *
 * Only a person's word puts anybody here: a ruling head office UPHELD ("Fraud"
 * on the Verdict screen). Confirmed frauds and refusals upheld (a photograph
 * refused at intake, challenged, and kept refused -- how often somebody had to
 * upload again, not fraud) are counted apart. What counts is decided once,
 * server-side, in `app/core/fraud_employees.py`.
 *
 * A row opens that employee's report, which prints to a PDF through the
 * browser's own dialog; Export CSV downloads the list as shown.
 */
import { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";

import EvidenceImage from "./EvidenceImage.jsx";
import { Btn, GhostButton, Modal, Notice, Section } from "./ui.jsx";
import { getFraudEmployees } from "../api.js";
import { fraudCsv } from "../lib/fraudCsv.js";
import { count, dayOnly, shortDate } from "../lib/format.js";

/** While a report is open, the page prints only the report. */
const PRINT_CSS = `
@media print {
  body > *:not(.fraud-report-print) { display: none !important; }
  .fraud-report-print { display: block !important; }
  .fraud-report-print .fraud-card { break-inside: avoid; }
}
.fraud-report-print { display: none; }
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

function Photo({ src, label }) {
  return (
    <figure className="m-0 flex flex-col gap-1 min-w-0">
      <span className="block aspect-4/3 rounded-lg overflow-hidden bg-subtle border border-border">
        {src ? (
          <EvidenceImage src={src} alt={label} loading="lazy" className="w-full h-full object-contain" />
        ) : (
          <span className="grid place-items-center h-full text-[11px] text-muted-foreground">no photo</span>
        )}
      </span>
      <figcaption className="text-[11px] text-muted-foreground truncate">{label}</figcaption>
    </figure>
  );
}

/** One employee's report: the frauds, then the refusals that stood. */
function Report({ person }) {
  const frauds = person.items.filter((one) => one.kind === "fraud");
  const refusals = person.items.filter((one) => one.kind === "refusal");
  return (
    <div className="flex flex-col gap-5">
      <p className="m-0 text-xs text-muted-foreground">
        Employee {person.emp_id} · head office's upheld rulings · printed {today()}
      </p>

      <section className="flex flex-col gap-3">
        <h3 className="m-0 text-sm font-semibold text-foreground">Confirmed frauds ({frauds.length})</h3>
        {frauds.length === 0 && <p className="m-0 text-xs text-muted-foreground">None.</p>}
        {frauds.map((item) => (
          <article key={`${item.dh_id}-${item.decided_at}`} className="fraud-card rounded-xl border border-border p-3 flex flex-col gap-2">
            <div className="grid grid-cols-2 gap-3">
              <Photo src={item.photo_url}
                label={`Filed photo · ${dayOnly(item.visit_date) || "undated"} · IHB ${item.ihb_name || item.ihb_id || "—"}`} />
              <Photo src={item.matched_url}
                label={`Matched photo · IHB ${item.matched_ihb_name || item.matched_ihb_id || "—"}`} />
            </div>
            {item.finding && <span className="text-sm font-semibold text-foreground">{item.finding}</span>}
            {item.detail && <p className="m-0 text-xs text-foreground/85 leading-relaxed">{item.detail}</p>}
            <p className="m-0 text-xs text-muted-foreground">
              Head office: “{item.note || "—"}” — {item.reviewer || "somebody"}
              {item.decided_at ? `, ${shortDate(item.decided_at)}` : ""}
              {item.dh_id ? ` · CRM visit ${item.dh_id}` : ""}
            </p>
          </article>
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

  const employees = useMemo(() => {
    const all = data?.employees || [];
    return hideRefusalOnly ? all.filter((one) => one.frauds > 0) : all;
  }, [data, hideRefusalOnly]);
  const open = (data?.employees || []).find((one) => one.emp_id === openId) || null;
  const title = (person) => person.name || `Employee ${person.emp_id}`;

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
              <Btn size="sm" kind="primary" onClick={() => window.print()}>
                Download PDF
              </Btn>
            }
          >
            <Report person={open} />
          </Modal>
          {createPortal(
            <div className="fraud-report-print p-6 bg-white text-black">
              <style>{PRINT_CSS}</style>
              <h2 className="m-0 mb-3 text-lg font-bold">{title(open)} — fraud report</h2>
              <Report person={open} />
            </div>,
            document.body,
          )}
        </>
      )}
    </Section>
  );
}
