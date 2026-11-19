/**
 * The Employees view on the Verdict and Turned away screens: how many employees
 * are behind the list under its filters, and how many times each, most first,
 * over the whole list rather than one page. A date window of its own, and the
 * summary as a CSV.
 */
import { useEffect, useState } from "react";

import { Eyebrow, GhostButton, Notice, Segmented, Spinner, fieldClass } from "./ui.jsx";
import { UserName } from "./Subject.jsx";
import { cell } from "../lib/fraudCsv.js";
import { count, shortDate } from "../lib/format.js";

const DATE_ON = [
  { value: "visit", label: "Visit date" },
  { value: "checked", label: "Checked date" },
];

/** Columns per screen: the front door has a refused / accepted / objected split. */
function columnsFor(kind) {
  const front = kind === "intake";
  return [
    { key: "emp_id", label: "Employee id" },
    { key: "rows", label: front ? "Checks" : "Times on the list", number: true, strong: true },
    ...(front
      ? [
          { key: "refused", label: "Refused", number: true },
          { key: "accepted", label: "Accepted", number: true },
          { key: "objected", label: "Objected", number: true },
        ]
      : [{ key: "photos", label: "Photos", number: true }]),
    { key: "ihbs", label: "IHBs", number: true },
    { key: "first_visit", label: "First visit" },
    { key: "last_visit", label: "Last visit" },
    { key: "last_checked", label: "Last checked" },
  ];
}

/** The summary as CSV text, with a byte-order mark for Excel. */
export function employeesCsv(kind, employees) {
  const columns = columnsFor(kind);
  const lines = [columns.map((one) => one.key).join(",")];
  for (const row of employees) lines.push(columns.map((one) => cell(row[one.key])).join(","));
  return "﻿" + lines.join("\r\n") + "\r\n";
}

function save(text, name) {
  const blob = new Blob([text], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

/**
 * `fetch` is the screen's api.js getter (`getVerdictEmployees` or
 * `getIntakeEmployees`); `params` are its list filters, as the list sends them.
 */
export default function EmployeeCounts({ baseUrl, fetch, params, kind = "verdict", tag = "employees" }) {
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [dateOn, setDateOn] = useState("visit");
  const [data, setData] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const paramsKey = JSON.stringify(params);

  useEffect(() => {
    const abort = new AbortController();
    const window = dateFrom || dateTo
      ? { date_from: dateFrom || undefined, date_to: dateTo || undefined, date_on: dateOn }
      : {};
    setBusy(true);
    setError("");
    fetch(baseUrl, { ...JSON.parse(paramsKey), ...window }, abort.signal)
      .then((body) => setData(body))
      .catch((exc) => {
        if (exc.name !== "AbortError") setError(exc.message);
      })
      .finally(() => setBusy(false));
    return () => abort.abort();
  }, [baseUrl, fetch, paramsKey, dateFrom, dateTo, dateOn]);

  const columns = columnsFor(kind);
  const employees = data?.employees || [];
  const span = dateFrom || dateTo ? `-${dateOn}-${dateFrom || "start"}_${dateTo || "now"}` : "";

  return (
    <div className="flex flex-col gap-3 px-6 py-4">
      <div className="flex flex-wrap items-end gap-3">
        <span className="flex flex-col gap-1">
          <Eyebrow>Dates</Eyebrow>
          <span className="inline-flex items-center gap-1.5 flex-wrap">
            <Segmented options={DATE_ON} value={dateOn} onChange={setDateOn} />
            <input type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)}
              className={`${fieldClass} w-36`} aria-label="From" />
            <span className="text-[11px] text-muted-foreground">to</span>
            <input type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)}
              className={`${fieldClass} w-36`} aria-label="To" />
            {(dateFrom || dateTo) && (
              <GhostButton size="sm" onClick={() => { setDateFrom(""); setDateTo(""); }}>Clear dates</GhostButton>
            )}
          </span>
        </span>
        <span className="ml-auto flex items-center gap-3">
          {busy && <Spinner />}
          {data && (
            <span className="text-sm text-foreground" role="status">
              <strong>{count(data.total_employees)}</strong> employee{data.total_employees === 1 ? "" : "s"}
              {" · "}
              <strong>{count(data.total_rows)}</strong> {kind === "intake" ? "checks" : "rows"}
            </span>
          )}
          <GhostButton
            size="sm"
            disabled={!employees.length}
            onClick={() => save(employeesCsv(kind, employees), `${tag}${span}-${new Date().toISOString().slice(0, 10)}.csv`)}
          >
            Download CSV
          </GhostButton>
        </span>
      </div>
      {error && <Notice tone="bad">{error}</Notice>}
      {data && !employees.length && !busy && (
        <Notice tone="warn">No employees under these filters and dates.</Notice>
      )}
      {employees.length > 0 && (
        <div className="overflow-auto max-h-[65vh]">
          <table className="w-full text-sm border-collapse">
            <thead className="sticky top-0 bg-card">
              <tr className="text-muted-foreground text-left">
                <th className="font-medium py-2 pr-3">Employee</th>
                {columns.slice(1).map((one) => (
                  <th key={one.key} className={`font-medium py-2 px-3 ${one.number ? "text-right" : ""}`}>
                    {one.label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {employees.map((row) => (
                <tr key={row.emp_id || "unknown"} className="border-t border-divider">
                  <td className="py-2.5 pr-3">
                    {row.emp_id ? <UserName id={row.emp_id} /> : <span className="text-muted-foreground">Unknown</span>}
                  </td>
                  {columns.slice(1).map((one) => (
                    <td
                      key={one.key}
                      className={`py-2.5 px-3 ${one.number ? "text-right tabular-nums" : "text-muted-foreground"}
                        ${one.strong ? "font-semibold text-foreground" : ""}`}
                    >
                      {one.number
                        ? count(row[one.key] ?? 0)
                        : one.key === "last_checked" ? shortDate(row[one.key]) || "—" : row[one.key] || "—"}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
