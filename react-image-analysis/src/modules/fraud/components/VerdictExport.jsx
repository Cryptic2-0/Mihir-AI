/**
 * "Export CSV" on the Verdict screen: every row the screen lists under its
 * filters, every page of it. Built in the browser from `/compare` pages, so the
 * file says what the screen says.
 */
import { useRef, useState } from "react";

import { Dropdown, PrimaryButton } from "./ui.jsx";
import { getVerdicts, resolveNames } from "../api.js";
import { EXPORT_MAX, collectVerdicts, verdictCsv, withEmployeeNames } from "../lib/verdictCsv.js";
import { count } from "../lib/format.js";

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

/** The Verdict file's employee names, from the lookup the screen names them with. */
export function verdictEmployeeNames(baseUrl) {
  return (rows, signal) => withEmployeeNames(
    rows,
    async (ids) => (await resolveNames(baseUrl, ids, [], [], [], signal))?.users || {},
  );
}

/**
 * `params` are the screen's own filters, as its list request sends them. The
 * Verdict screen by default; another list passes its own `fetchPage` (an api.js
 * getter), the key its rows come under, and its own CSV builder. `names(rows,
 * signal)`, when given, adds names to the rows before they are written; if it
 * fails the file is still saved, without them, and says so.
 */
export default function VerdictExport({
  baseUrl, params, tag = "verdicts", fetchPage = getVerdicts, rowsKey = "verdicts", toCsv = verdictCsv,
  names = null,
}) {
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
      let rows = await collectVerdicts(
        (page) => fetchPage(baseUrl, page, abort.signal),
        { ...params },
        { rowsKey, onProgress: (got, of) => setProgress({ got, of }) },
      );
      if (!rows.length) {
        setMessage("No rows match these filters.");
        return;
      }
      let unnamed = false;
      if (names) {
        try {
          rows = await names(rows, abort.signal);
        } catch (exc) {
          if (exc.name === "AbortError") throw exc;
          unnamed = true;
        }
      }
      saveCsv(toCsv(rows), `${tag}-${today()}.csv`);
      setMessage(
        (rows.length >= EXPORT_MAX
          ? `Saved the first ${count(EXPORT_MAX)} rows. Narrow the filters for the rest.`
          : `Saved ${count(rows.length)} row${rows.length === 1 ? "" : "s"}.`)
        + (unnamed ? " Employee names could not be read, so those columns are blank." : ""),
      );
    } catch (exc) {
      if (exc.name !== "AbortError") setMessage(`Could not export: ${exc.message}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dropdown label="Export CSV" align="right" scroll={false} panelClass="w-72">
      <div className="flex flex-col gap-2.5 p-2.5">
        <p className="m-0 text-[11px] text-muted-foreground leading-relaxed">
          Every row under this screen&apos;s filters, all pages, as one CSV file.
        </p>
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
