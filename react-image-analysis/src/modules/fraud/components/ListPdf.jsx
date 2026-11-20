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
 * `document.title` is the file name Chrome offers for the PDF, so it is set to
 * `tag` and the date for the length of the print.
 */
import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { GhostButton } from "./ui.jsx";
import { collectVerdicts } from "../lib/verdictCsv.js";
import { photosLoaded } from "../lib/listPdf.js";
import { count } from "../lib/format.js";

/** The most one document holds; above every list on stage today (3,135). */
export const PDF_MAX = 5000;

const PRINT_CSS = `
.list-pdf-print { position: fixed; left: -10000px; top: 0; width: 700px; }
@media print {
  body > *:not(.list-pdf-print) { display: none !important; }
  .list-pdf-print { position: static !important; width: auto !important; }
  .list-pdf-print .pdf-entry { break-inside: avoid; }
}
`;

function today() {
  return new Date().toISOString().slice(0, 10);
}

/**
 * @param params    The screen's own filters, as its list request sends them.
 * @param fetchPage An api.js getter, `(baseUrl, params, signal)`.
 * @param rowsKey   The key the rows come under in its answer.
 * @param names     `(rows, signal) => {users, dealers}`, or null for none.
 * @param Entry     Draws one row: `{ row, names, baseUrl, index }`.
 * @param print     What prints; `window.print` outside tests.
 */
export default function ListPdf({
  baseUrl, params, fetchPage, rowsKey, title, subtitle = "", tag, names = null, Entry,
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
      setDoc({ rows, names: { users: {}, dealers: {}, ...named }, unnamed });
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
          <div className="flex flex-col gap-3">
            {doc.rows.map((row, at) => (
              <Entry key={at} row={row} names={doc.names} baseUrl={baseUrl} index={at + 1} />
            ))}
          </div>
        </div>,
        document.body,
      )}
    </span>
  );
}
