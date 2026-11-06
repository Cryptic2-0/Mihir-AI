/**
 * What head office has ruled on an employee's photographs, on the employee's own page.
 *
 * The report existed already, but only behind a row in the "Fraud employees" list that
 * is shown while nobody is chosen -- so a supervisor who opened an employee's page saw
 * counts and a photo wall and not the one thing that person's manager is asked about.
 * This is that report's front page: the headline of each confirmed fraud, and "See all"
 * for the full cases, the refusals that stood, and the PDF.
 *
 * **Only a person's word puts anything here**: a ruling head office UPHELD. A photograph
 * the checks flagged and nobody has ruled on is not a finding of this card, and an
 * employee with no ruling is told so in words rather than shown an empty box that could
 * be read as "not looked at".
 *
 * @param state  `{ status: loading | none | ok | error, detail, error }`.
 */
import { GhostButton, ImageFrame, Notice } from "./ui.jsx";
import { count, dayOnly } from "../lib/format.js";

/** How many frauds the card itself lists; the rest are behind "See all". */
const SHOWN = 3;

function FindingRow({ item, onOpen }) {
  const filed = item.filed || {};
  const ruled = dayOnly(item.ruling?.decided_at);
  return (
    <button
      type="button"
      onClick={onOpen}
      className="w-full flex items-center gap-3 p-2 text-left rounded-xl border cursor-pointer
        border-destructive/25 bg-destructive/5 transition-colors hover:bg-destructive/10
        focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring/40"
    >
      <span className="w-14 shrink-0">
        <ImageFrame
          src={filed.url || ""}
          alt=""
          ratio="4/3"
          maxHeight="48px"
          rotation={filed.turn ?? 0}
          className="rounded-lg"
        />
      </span>
      <span className="flex flex-col min-w-0 flex-1">
        <b className="text-xs font-semibold text-foreground truncate">{item.headline}</b>
        <span className="text-[11px] text-muted-foreground truncate">
          Filed {filed.date || "undated"} · IHB {filed.ihb_name || filed.ihb_id || "—"}
        </span>
      </span>
      {ruled !== "—" && (
        <span className="hidden sm:block shrink-0 text-[11px] text-muted-foreground text-right">
          ruled {ruled}
          {item.ruling?.reviewer ? <><br />by {item.ruling.reviewer}</> : null}
        </span>
      )}
    </button>
  );
}

export default function FindingsCard({ state, onSeeAll }) {
  const detail = state?.detail;
  const frauds = detail?.frauds || [];
  const refusals = detail?.refusals || [];
  const total = frauds.length + refusals.length;

  return (
    <section className="bg-card border border-border/80 rounded-2xl shadow-xs min-w-0">
      <div className="flex items-center justify-between gap-3 flex-wrap px-5 py-3.5 border-b border-divider">
        <span className="flex flex-col min-w-0">
          <h3 className="m-0 text-[13px] font-semibold text-foreground">Findings</h3>
          <span className="text-[11px] text-muted-foreground">head office's rulings</span>
        </span>
        {state?.status === "ok" && total > 0 && (
          <GhostButton size="sm" onClick={onSeeAll}>
            See all {count(total)}
          </GhostButton>
        )}
      </div>

      <div className="p-5 flex flex-col gap-2.5">
        {(!state || state.status === "loading") && (
          <span className="text-xs text-muted-foreground">Reading head office's rulings…</span>
        )}
        {state?.status === "none" && (
          <span className="text-xs text-muted-foreground">
            Head office has not upheld any ruling on this employee's photographs.
          </span>
        )}
        {state?.status === "error" && (
          <Notice tone="bad">The findings could not be read: {state.error}</Notice>
        )}
        {state?.status === "ok" && (
          <>
            <span className="text-xs text-foreground/85">
              <b className={frauds.length ? "text-destructive" : ""}>
                {count(frauds.length)} confirmed fraud{frauds.length === 1 ? "" : "s"}
              </b>
              {" · "}
              {count(refusals.length)} refusal{refusals.length === 1 ? "" : "s"} upheld
              <span className="text-muted-foreground">
                {" "}(a photograph uploaded again, not fraud)
              </span>
            </span>
            {frauds.slice(0, SHOWN).map((item) => (
              <FindingRow
                key={`${item.dh_id}-${item.ruling?.decided_at}`}
                item={item}
                onOpen={onSeeAll}
              />
            ))}
            {frauds.length > SHOWN && (
              <span className="text-[11px] text-muted-foreground">
                + {count(frauds.length - SHOWN)} more confirmed fraud
                {frauds.length - SHOWN === 1 ? "" : "s"} in the full report
              </span>
            )}
          </>
        )}
      </div>
    </section>
  );
}
