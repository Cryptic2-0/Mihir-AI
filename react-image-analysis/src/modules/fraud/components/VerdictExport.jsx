/**
 * "Export CSV" on the Verdict screen: every row the screen lists under its
 * filters, every page of it, narrowed further by a date window on the upload's
 * visit or on when it was checked. Built in the browser from `/compare` pages,
 * so the file says what the screen says.
 */
import { useRef, useState } from "react";

import { Dropdown, Eyebrow, GhostButton, PrimaryButton, Segmented, fieldClass } from "./ui.jsx";
import { getVerdicts } from "../api.js";
import { EXPORT_MAX, collectVerdicts, verdictCsv } from "../lib/verdictCsv.js";
import { count } from "../lib/format.js";

const DATE_ON = [
  { value: "visit", label: "Visit date" },
  { value: "checked", label: "Checked date" },
];

function today() {
  return new Date().toISOString().slice(0, 10);
}

function saveCsv(text, name) {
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
 * `params` are the screen's own filters, as its list request sends them. The
 * Verdict screen by default; another list passes its own `fetchPage` (an api.js
 * getter), the key its rows come under, and its own CSV builder.
 */
export default function VerdictExport({
  baseUrl, params, tag = "verdicts", fetchPage = getVerdicts, rowsKey = "verdicts", toCsv = verdictCsv,
}) {
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [dateOn, setDateOn] = useState("visit");
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState(null);
  const [message, setMessage] = useState("");
  const controller = useRef(null);

  const download = async () => {
    controller.current?.abort();
    const abort = new AbortController();
    controller.current = abort;
    setBusy(true);
    setMessage("");
    setProgress(null);
    try {
      const window = dateFrom || dateTo
        ? { date_from: dateFrom || undefined, date_to: dateTo || undefined, date_on: dateOn }
        : {};
      const rows = await collectVerdicts(
        (page) => fetchPage(baseUrl, page, abort.signal),
        { ...params, ...window },
        { rowsKey, onProgress: (got, of) => setProgress({ got, of }) },
      );
      if (!rows.length) {
        setMessage("No rows match these filters and dates.");
        return;
      }
      const span = dateFrom || dateTo ? `-${dateOn}-${dateFrom || "start"}_${dateTo || "now"}` : "";
      saveCsv(toCsv(rows), `${tag}${span}-${today()}.csv`);
      setMessage(
        rows.length >= EXPORT_MAX
          ? `Saved the first ${count(EXPORT_MAX)} rows. Narrow the filters or dates for the rest.`
          : `Saved ${count(rows.length)} row${rows.length === 1 ? "" : "s"}.`,
      );
    } catch (exc) {
      if (exc.name !== "AbortError") setMessage(`Could not export: ${exc.message}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dropdown label="Export CSV" align="right" scroll={false} panelClass="w-80">
      <div className="flex flex-col gap-2.5 p-2.5">
        <p className="m-0 text-[11px] text-muted-foreground leading-relaxed">
          Every row under this screen&apos;s filters, all pages, as one CSV file.
        </p>
        <span className="flex flex-col gap-1.5">
          <Eyebrow>Dates</Eyebrow>
          <Segmented options={DATE_ON} value={dateOn} onChange={setDateOn} />
          <span className="inline-flex items-center gap-1.5">
            <input
              type="date"
              value={dateFrom}
              onChange={(event) => setDateFrom(event.target.value)}
              className={`${fieldClass} w-32`}
              aria-label="From"
            />
            <span className="text-[11px] text-muted-foreground">to</span>
            <input
              type="date"
              value={dateTo}
              onChange={(event) => setDateTo(event.target.value)}
              className={`${fieldClass} w-32`}
              aria-label="To"
            />
          </span>
          {(dateFrom || dateTo) && (
            <GhostButton size="sm" onClick={() => { setDateFrom(""); setDateTo(""); }}>
              Clear dates
            </GhostButton>
          )}
        </span>
        <PrimaryButton onClick={download} busy={busy} disabled={busy}>
          Download CSV
        </PrimaryButton>
        {busy && progress && (
          <span className="text-[11px] text-muted-foreground" role="status">
            Fetched {count(progress.got)} of {count(progress.of)}…
          </span>
        )}
        {!busy && message && (
          <span className="text-[11px] text-foreground/80" role="status">{message}</span>
        )}
      </div>
    </Dropdown>
  );
}
