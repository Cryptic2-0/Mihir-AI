/**
 * A section of the Employees screen: how many employees are behind a list under
 * its filters, and how many times each, most first, over the whole list rather
 * than one page. On screen only: no CSV (CTO, 2026-11-30: data breach risk).
 */
import { useEffect, useState } from "react";

import { Notice, Spinner } from "./ui.jsx";
import { UserName } from "./Subject.jsx";
import { count, shortDate } from "../lib/format.js";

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

/**
 * `fetch` is the api.js getter (`getVerdictEmployees` or `getIntakeEmployees`);
 * `params` are the list filters it sends.
 */
export default function EmployeeCounts({ baseUrl, fetch, params, kind = "verdict" }) {
  const [data, setData] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const paramsKey = JSON.stringify(params);

  useEffect(() => {
    const abort = new AbortController();
    setBusy(true);
    setError("");
    fetch(baseUrl, JSON.parse(paramsKey), abort.signal)
      .then((body) => setData(body))
      .catch((exc) => {
        if (exc.name !== "AbortError") setError(exc.message);
      })
      .finally(() => setBusy(false));
    return () => abort.abort();
  }, [baseUrl, fetch, paramsKey]);

  const columns = columnsFor(kind);
  const employees = data?.employees || [];

  return (
    <div className="flex flex-col gap-3 px-6 py-4">
      <div className="flex flex-wrap items-center gap-3">
        <span className="ml-auto flex items-center gap-3">
          {busy && <Spinner />}
          {data && (
            <span className="text-sm text-foreground" role="status">
              <strong>{count(data.total_employees)}</strong> employee{data.total_employees === 1 ? "" : "s"}
              {" · "}
              <strong>{count(data.total_rows)}</strong> {kind === "intake" ? "checks" : "rows"}
            </span>
          )}
        </span>
      </div>
      {error && <Notice tone="bad">{error}</Notice>}
      {data && !employees.length && !busy && (
        <Notice tone="warn">No employees under these filters.</Notice>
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
