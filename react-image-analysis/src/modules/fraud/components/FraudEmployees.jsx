/**
 * Fraud employees — the Employees screen's report of head office's upheld rulings.
 *
 * Only a person's word puts anybody here: a ruling head office UPHELD ("Fraud"
 * on the Verdict screen). Confirmed frauds and refusals upheld (a photograph
 * refused at intake, challenged, and kept refused -- how often somebody had to
 * upload again, not fraud) are counted apart. What counts is decided once,
 * server-side, in `app/core/fraud_employees.py`.
 *
 * A row opens that employee's report. The list carries counts; the report is read
 * when it opens (`GET /history/fraud-employees/{emp_id}`) and drawn by
 * `FraudReportModal`, the same window an employee's own page opens from its Findings
 * card. Export CSV downloads the list as shown.
 */
import { useEffect, useMemo, useState } from "react";

import FraudReportModal, { today } from "./FraudReportModal.jsx";
import { Btn, GhostButton, Notice, Section } from "./ui.jsx";
import { getFraudEmployee, getFraudEmployees } from "../api.js";
import { fraudCsv } from "../lib/fraudCsv.js";
import { count, shortDate } from "../lib/format.js";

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

export default function FraudEmployees({ baseUrl, live, revision, title: heading = "Fraud employees" }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [hideRefusalOnly, setHideRefusalOnly] = useState(false);
  const [openId, setOpenId] = useState("");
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

  return (
    <Section
      title={heading}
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
        <FraudReportModal
          person={open}
          detail={current ? report.data : null}
          error={current ? report.error : ""}
          onClose={() => setOpenId("")}
        />
      )}
    </Section>
  );
}
