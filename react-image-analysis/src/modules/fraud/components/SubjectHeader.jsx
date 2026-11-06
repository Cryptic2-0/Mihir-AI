/**
 * Who the page is about: a name, a status, and what is known of them as labelled blocks.
 *
 * The facts used to be one dotted line ("code 2109 · reports to Manager · joined 2024 ·
 * State") under the name, which reads as a caption and is hard to scan for the one thing
 * you came for. Each fact is a block of its own -- a small label over a value -- so the
 * supervisor who opens an employee's page finds "Reports to" by its label rather than by
 * counting dots.
 *
 * A block with no value says so with a dash, and keeps its place: a missing joining date
 * is a fact about the record, and a row that closed up over it would put "State" where
 * "Joined" was and let the next employee's page read differently.
 */
import { Badge, Eyebrow } from "./ui.jsx";
import { EMPTY } from "../lib/format.js";

/** Initials for the avatar. Two letters at most, and never empty. */
export function initials(label) {
  const parts = String(label || "").trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return "?";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}

/** One fact: a label over its value. */
export function FactBlock({ label, value }) {
  const shown = value === null || value === undefined || value === "" ? EMPTY : value;
  return (
    <div className="min-w-0 rounded-xl border border-divider bg-subtle px-3 py-2 flex flex-col gap-0.5">
      <Eyebrow>{label}</Eyebrow>
      <span
        className="text-[13px] font-semibold text-foreground truncate"
        title={typeof shown === "string" ? shown : undefined}
      >
        {shown}
      </span>
    </div>
  );
}

/**
 * @param label    The name.
 * @param kindWord "field employee" or "IHB" -- under the name, so a number on its own is
 *   never left to be guessed at.
 * @param active   true / false / undefined. Only a field employee has one.
 * @param facts    `[{ label, value }]`, drawn in order as blocks.
 * @param notice   One line under the blocks, for when the facts could not be read.
 * @param children The controls on the right: switching to somebody else.
 */
export default function SubjectHeader({ label, kindWord, active, facts = [], notice, children }) {
  const name = label || EMPTY;
  return (
    <div className="bg-card border border-divider rounded-2xl shadow-sm px-5 py-4 flex flex-col gap-4">
      <div className="flex items-center gap-4 flex-wrap">
        <span className="flex items-center gap-3 min-w-0">
          <span
            className="shrink-0 w-11 h-11 rounded-full bg-primary/10 text-primary
              flex items-center justify-center text-sm font-semibold"
            aria-hidden="true"
          >
            {initials(label)}
          </span>
          <span className="flex flex-col min-w-0">
            <span className="flex items-center gap-2 flex-wrap min-w-0">
              <h2 className="m-0 text-base font-semibold text-foreground truncate">{name}</h2>
              {active === true && <Badge word="clear">active</Badge>}
              {active === false && (
                <span className="text-[11px] text-muted-foreground">no longer active</span>
              )}
            </span>
            <span className="text-[11px] text-muted-foreground truncate">{kindWord}</span>
          </span>
        </span>
        {children && <span className="ml-auto flex items-center gap-2 flex-wrap">{children}</span>}
      </div>

      {facts.length > 0 && (
        <div
          className="grid gap-2"
          style={{ gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))" }}
        >
          {facts.map((one) => (
            <FactBlock key={one.label} label={one.label} value={one.value} />
          ))}
        </div>
      )}

      {notice && <p className="m-0 text-[11px] text-muted-foreground">{notice}</p>}
    </div>
  );
}
