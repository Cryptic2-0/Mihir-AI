/**
 * Visits month by month, always the same twelve months: April 2026 to March 2027.
 *
 * What a page of visits cannot show, and the one chart on this screen: a gap. A month
 * the subject filed nothing is drawn as a hairline rather than skipped, because
 * closing the gap up would show steady filing across a break. And the window is fixed
 * (see `lib/months.js`) so two people's graphs line up bar for bar, and a month that has
 * not happened yet reads as "not yet" rather than as a month nobody worked.
 *
 * **A month is a filter, not a decoration.** Clicking one narrows the visits below to it,
 * which is the whole use of noticing a spike. Months still to come cannot be clicked:
 * nothing can be filed in them.
 *
 * The hovered month is read out in the header rather than in a floating panel.
 * Twelve tooltips is twelve listeners and twelve chances to point at the wrong bar after
 * a scroll; one line that changes says the same thing and always sits in the same place.
 *
 * @param months   `months` from the breakdown, or undefined while it has not arrived.
 * @param status   `ready`, `loading` or `unavailable`. A graph of twelve empty slots is
 *   what "nothing filed" looks like, so a read that failed must never be drawn as one.
 * @param today    Injectable, for the "not yet" months.
 */
import { useState } from "react";

import { count } from "../lib/format.js";
import { fillYear, monthWord } from "../lib/months.js";

const plural = (n, word) => `${count(n)} ${word}${n === 1 ? "" : "s"}`;

export default function MonthGraph({
  months, status = "ready", known = true, chosen, onChoose, whose, today,
}) {
  const [over, setOver] = useState(null);
  const ready = status === "ready" && Array.isArray(months);
  const { slots, outside } = fillYear(ready ? months : [], today ? { today } : undefined);

  const most = slots.reduce((top, one) => Math.max(top, one.visits), 0) || 1;
  const found = slots.filter((one) => one.refused || one.flagged).length;
  const quiet = slots.filter((one) => !one.visits && !one.future).length;
  const read = slots.find((one) => one.month === over);
  const first = slots[0].month;
  const last = slots[slots.length - 1].month;

  return (
    <section className="bg-card border border-border/80 rounded-2xl shadow-xs px-5 pt-4 pb-3 min-w-0
      flex flex-col h-full">
      <div className="flex items-baseline justify-between gap-4 flex-wrap mb-3">
        <span className="flex items-baseline gap-2 min-w-0">
          <span className="text-[13px] font-semibold text-foreground truncate">
            {whose ? `Visits to ${whose}, month by month` : "Visits per month"}
          </span>
          <span className="text-[11px] text-muted-foreground whitespace-nowrap">
            {monthWord(first, true)} – {monthWord(last, true)}
          </span>
        </span>
        <span className="text-[11px] text-muted-foreground min-w-0 truncate">
          {status === "loading" ? (
            "Reading the months…"
          ) : status === "unavailable" ? (
            "The monthly figures could not be read."
          ) : read ? (
            <>
              <strong className="text-foreground">{monthWord(read.month, true)}</strong>
              {" — "}
              {read.future
                ? "not yet"
                : read.visits ? plural(read.visits, "visit") : "nothing filed"}
              {known && read.examined ? `, ${count(read.examined)} read` : ""}
              {read.refused ? `, ${count(read.refused)} turned away` : ""}
              {read.flagged ? (
                <span className="text-destructive">, {count(read.flagged)} flagged</span>
              ) : null}
            </>
          ) : (
            <span className="inline-flex items-center gap-1.5">
              <span className="w-2 h-2 rounded-xs bg-primary inline-block" aria-hidden="true" />
              {known
                ? `${plural(found, "month")} holding a turned-away or flagged visit`
                : "findings not known"}
              {quiet > 0 ? ` · ${plural(quiet, "month")} with no filing` : ""}
            </span>
          )}
        </span>
      </div>

      {/* Grows to the height of the card beside it, so the two read as one row, but
          not past a height at which twelve bars stop being a glance. */}
      <div className="flex gap-1.5 flex-1 min-h-20 max-h-60" onMouseLeave={() => setOver(null)}>
        {slots.map((one) => {
          const marked = known && (one.refused || one.flagged);
          const here = chosen === one.month;
          const height = one.visits ? Math.max(6, Math.round((one.visits / most) * 100)) : 0;
          return (
            <button
              key={one.month}
              type="button"
              disabled={one.future || !ready}
              aria-pressed={here}
              aria-label={`${monthWord(one.month, true)}, ${
                one.future ? "not yet"
                  : one.visits ? plural(one.visits, "visit") : "nothing filed"}`}
              onMouseEnter={() => setOver(one.month)}
              onFocus={() => setOver(one.month)}
              onClick={() => onChoose(here ? null : one.month)}
              style={{ flex: "1 1 0" }}
              className="min-w-0 flex items-end p-0 bg-transparent border-0 cursor-pointer
                disabled:cursor-default focus-visible:outline-none
                focus-visible:ring-[3px] focus-visible:ring-ring/40 rounded-xs"
            >
              {one.visits ? (
                <span
                  className={`block w-full rounded-t-xs transition-colors ${
                    here || over === one.month
                      ? "bg-primary"
                      : marked ? "bg-primary/70" : "bg-border"
                  }`}
                  style={{ height: `${height}%` }}
                />
              ) : one.future ? (
                /* A month that has not happened: a dashed baseline, so it reads as
                   "to come" and not as a month with nothing filed. */
                <span className="block w-full border-t border-dashed border-border" />
              ) : (
                /* Not a zero-height bar: a month with no filing has to be visible
                   as a month, or the gap reads as a narrower chart. */
                <span className="block w-full h-px bg-border" />
              )}
            </button>
          );
        })}
      </div>

      <div className="flex gap-1.5 mt-2 pt-2 border-t border-divider">
        {slots.map((one, at) => (
          <span
            key={one.month}
            style={{ flex: "1 1 0" }}
            className={`min-w-0 text-center font-mono text-[10px] tracking-tight whitespace-nowrap
              overflow-hidden ${
              chosen === one.month ? "text-primary font-semibold" : "text-muted-foreground"
            }`}
          >
            {/* The year only where it changes the reading: the first bar and January. */}
            {monthWord(one.month)}
            {at === 0 || one.month.endsWith("-01") ? ` ’${one.month.slice(2, 4)}` : ""}
          </span>
        ))}
      </div>

      {ready && outside > 0 && (
        <p className="m-0 mt-2 text-[11px] text-muted-foreground">
          {plural(outside, "visit")} fall outside {monthWord(first, true)} – {monthWord(last, true)}{" "}
          and are not drawn.
        </p>
      )}
    </section>
  );
}
