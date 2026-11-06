/**
 * One employee's fraud report, in its window: the frauds as cases, the refusals that
 * stood, a Details menu choosing what each case shows, and Download PDF.
 *
 * Lifted out of `FraudEmployees` so the two places that open it -- a row in head
 * office's list, and "See all" on an employee's own page -- open the same report
 * rather than two that drift. The caller reads the report (`getFraudEmployee`) and
 * hands it in, because the page has it already and a second read would be a second
 * wait for the same answer.
 *
 * While it is open the page prints only the report. The print copy is laid out
 * off-screen rather than hidden: a photograph turned upright is sized from its
 * measured frame, and a `display: none` copy has no size, so it would print sideways.
 *
 * It is measured at 700px and printed at the page's own width, which is about 718px on
 * A4 with default margins. A turned photograph is sized once, from the frame it was
 * measured in (the frame's ResizeObserver does not run again in the print layout), and
 * `overflow: hidden` clips whatever outgrows the frame it prints in. So the measuring
 * width stays under the printable one: the printed frames are the same size or larger
 * than the ones the photographs were fitted to, never smaller.
 */
import { useState } from "react";
import { createPortal } from "react-dom";

import DetailsMenu from "./DetailsMenu.jsx";
import FraudCase from "./FraudCase.jsx";
import SeeAllModal from "./SeeAllModal.jsx";
import { Btn, Notice } from "./ui.jsx";
import { count, dayOnly } from "../lib/format.js";
import { defaultTicks, loadTicks, saveTicks } from "../lib/reportDetails.js";

const PRINT_CSS = `
.fraud-report-print { position: fixed; left: -10000px; top: 0; width: 700px; }
@media print {
  body > *:not(.fraud-report-print) { display: none !important; }
  .fraud-report-print { position: static !important; width: auto !important; }
  .fraud-report-print .fraud-card { break-inside: avoid; }
}
`;

export function today() {
  return new Date().toISOString().slice(0, 10);
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** "2026-04-15" as "15 Apr 2026", or "15 Apr" when the year is said once for the range. */
function day(iso, withYear = true) {
  const [y, m, d] = String(iso).slice(0, 10).split("-").map(Number);
  if (!y || !m || !d) return String(iso);
  return `${d} ${MONTHS[m - 1]}${withYear ? ` ${y}` : ""}`;
}

/** A date range for a stat tile. Each date is kept on one line, so a narrow tile
 *  wraps at the dash and never inside a date. */
function range(from, to) {
  if (!from) return "—";
  if (!to || to === from) return <span className="whitespace-nowrap">{day(from)}</span>;
  const sameYear = String(from).slice(0, 4) === String(to).slice(0, 4);
  return (
    <>
      <span className="whitespace-nowrap">{day(from, !sameYear)}</span>
      {" – "}
      <span className="whitespace-nowrap">{day(to)}</span>
    </>
  );
}

const LABEL = "text-[10px] font-semibold uppercase tracking-wider text-muted-foreground";

/** One headline figure: the label above it, the figure set large and bold. */
function Stat({ value, label, tone }) {
  const bad = tone === "bad";
  return (
    <div data-stat
      className={`flex-1 min-w-36 flex flex-col gap-1.5 rounded-lg border border-border bg-muted/30 px-4 py-3 ${bad ? "border-l-4 border-l-destructive" : ""}`}>
      <span className={`${LABEL} leading-snug`}>{label}</span>
      <b data-stat-value className={`block text-xl font-bold leading-tight tabular-nums ${bad ? "text-destructive" : "text-foreground"}`}>{value}</b>
    </div>
  );
}

/** One labelled field of the header, e.g. EMPLOYEE CODE over "rajiv". */
function Field({ label, value }) {
  return (
    <div data-field className="flex flex-col gap-0.5 min-w-28">
      <dt className={LABEL}>{label}</dt>
      <dd className="m-0 text-sm font-semibold text-foreground">{value}</dd>
    </div>
  );
}

/** One employee's report: the frauds as cases, then the refusals that stood. */
function Report({ person, detail, ticks }) {
  const frauds = detail.frauds || [];
  const refusals = detail.refusals || [];
  const { employee, activity, summary } = detail;
  // Label and value pairs for the header, in reading order; a pair with no value is left out.
  const fields = [["Employee ID", person.emp_id]];
  if (ticks.emp && employee) {
    fields.push(["Employee code", employee.code]);
    if (employee.active != null) fields.push(["Status", employee.active ? "Active" : "No longer active"]);
  }
  if (ticks.empmore && employee) {
    fields.push(["Reports to", employee.manager], ["State", employee.state],
      ["Joined", employee.joined && day(employee.joined)]);
  }
  if (ticks.activity && activity) {
    fields.push(
      ["Photos checked", activity.photos_checked != null && count(activity.photos_checked)],
      ["Flagged by the check", activity.photos_flagged != null && count(activity.photos_flagged)],
      ["Visits on file", activity.visits_filed != null && count(activity.visits_filed)],
    );
  }
  fields.push(["Report date", day(today())]);
  return (
    <div className="flex flex-col gap-5">
      <dl data-report-header className="m-0 flex flex-wrap gap-x-8 gap-y-3 border-b border-border pb-4">
        {fields.filter(([, value]) => value != null && value !== false && value !== "")
          .map(([label, value]) => <Field key={label} label={label} value={value} />)}
      </dl>

      {ticks.summary && summary && (
        <div className="flex flex-wrap gap-3">
          <Stat value={summary.frauds} label="Confirmed frauds" tone="bad" />
          <Stat value={summary.different_ihb} label="Matched a photo filed for a different IHB" />
          <Stat value={range(summary.first_filed, summary.last_filed)} label="Visits filed" />
          <Stat value={range(summary.first_ruled, summary.last_ruled)} label="Ruled by head office" />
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

/**
 * @param person  `{ emp_id, name }` -- whose report this is.
 * @param detail  The report as the route returned it, or null while it is on its way.
 * @param error   Why there is none, when there is none.
 */
export default function FraudReportModal({ person, detail, error = "", onClose }) {
  const [ticks, setTicks] = useState(loadTicks);
  const title = person.name || `Employee ${person.emp_id}`;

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
    <>
      <SeeAllModal
        title={title}
        subtitle="Head office's confirmed rulings"
        maxWidth="860px"
        onClose={onClose}
        aside={(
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
        )}
      >
        {detail ? (
          <Report person={person} detail={detail} ticks={ticks} />
        ) : error ? (
          <Notice tone="bad">{error}</Notice>
        ) : (
          <p className="m-0 text-xs text-muted-foreground">Loading the report…</p>
        )}
      </SeeAllModal>
      {detail &&
        createPortal(
          <div className="fraud-report-print p-6 bg-white text-black">
            <style>{PRINT_CSS}</style>
            <h2 className="m-0 mb-3 text-lg font-bold">{title} — fraud report</h2>
            <Report person={person} detail={detail} ticks={ticks} />
          </div>,
          document.body,
        )}
    </>
  );
}
