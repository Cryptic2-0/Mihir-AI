/**
 * The visits, as the employee's page shows them: a preview of the photo wall under
 * the controls that narrow it, and the way into the whole list.
 *
 * The page used to open with the full wall, its table, nine controls and a pager. Now
 * it shows one screenful -- the first twelve photographs of whatever is narrowed to,
 * grouped under their months -- and "See all" opens the same wall, table and pager in
 * a popup (see `SeeAllModal`). The controls are the same set either way; here they sit
 * behind one "Filters" button, because on a page that is read far more than it is
 * searched, nine always-open controls were most of what the eye met.
 */
import { Dropdown, Eyebrow, GhostButton, Segmented, SearchInput, fieldClass } from "./ui.jsx";
import { VisitGrid } from "./VisitParts.jsx";
import { count } from "../lib/format.js";
import { groupByMonth, monthWord } from "../lib/months.js";

/** How many photographs the preview shows. Two rows of the wall on a wide screen. */
export const PREVIEW = 12;

/**
 * The visit-list filters that are not on the graph or the IHB list: what to find, whether
 * we looked, whether there is a photograph at all, then the window.
 *
 * @param stacked  One labelled control per line, for the page's "Filters" panel; unset,
 *   one wrapping row, for the popup's toolbar.
 */
export function VisitFilters({ narrow, onFilter, filtered, onClear, onRefresh, stacked }) {
  const control = (label, node) => (
    stacked ? (
      <div className="flex flex-col gap-1" key={label}>
        <Eyebrow>{label}</Eyebrow>
        {node}
      </div>
    ) : <span key={label}>{node}</span>
  );
  return (
    <div className={stacked ? "flex flex-col gap-3 p-2 w-72" : "flex flex-wrap items-center gap-3"}>
      {control("IHB",
        <SearchInput
          value={narrow.q}
          onChange={(next) => onFilter({ q: next })}
          placeholder="IHB number or name"
          className={stacked ? "w-full" : "w-48"}
        />)}
      {/* Whether this service looked, which the outcome tabs do not ask. `only` and
          `never` are the two that read our own database -- see `_our_urls`. */}
      {control("Looked at",
        <Segmented
          options={[
            { value: "all", label: "All" },
            { value: "only", label: "Looked at" },
            { value: "never", label: "Not looked at" },
          ]}
          value={narrow.examined}
          onChange={(next) => onFilter({ examined: next })}
        />)}
      {control("Photograph",
        <Segmented
          options={[
            { value: "", label: "Any" },
            { value: "yes", label: "With a photo" },
            { value: "no", label: "Without" },
          ]}
          value={narrow.photo}
          onChange={(next) => onFilter({ photo: next })}
        />)}
      {control("Dates",
        <span className="inline-flex items-center gap-1.5">
          <input
            type="date"
            value={narrow.dateFrom}
            onChange={(event) => onFilter({ dateFrom: event.target.value, month: "" })}
            className={`${fieldClass} w-36`}
            aria-label="From"
          />
          <span className="text-[11px] text-muted-foreground">to</span>
          <input
            type="date"
            value={narrow.dateTo}
            onChange={(event) => onFilter({ dateTo: event.target.value, month: "" })}
            className={`${fieldClass} w-36`}
            aria-label="To"
          />
        </span>)}
      <span className="flex items-center gap-2">
        {filtered && (
          <GhostButton size="sm" onClick={onClear}>
            Clear filters
          </GhostButton>
        )}
        <GhostButton size="sm" onClick={onRefresh}>
          Refresh
        </GhostButton>
      </span>
    </div>
  );
}

/**
 * All / Turned away / Flagged, with how many of each the subject's whole filing holds.
 *
 * The counts are the subject's, not the narrowed list's: they are the same figures the
 * coverage line states, and they do not move when a month is clicked. When the record
 * database is unreadable they are dashes rather than zeroes -- a zero would claim the
 * photographs were looked at and found clean.
 */
export function OutcomeTabs({ value, onChange, coverage }) {
  const known = coverage?.known !== false;
  const figure = (n) => (known ? count(n ?? 0) : "—");
  return (
    <Segmented
      value={value}
      onChange={onChange}
      options={[
        { value: "all", label: `All ${count(coverage?.visits ?? 0)}` },
        { value: "refused", label: `Turned away ${figure(coverage?.refused)}` },
        { value: "flagged", label: `Flagged ${figure(coverage?.flagged)}` },
      ]}
    />
  );
}

/** The narrowings set by clicking elsewhere on the page, each one removable on its own. */
export function ActiveChips({ chips }) {
  if (!chips.length) return null;
  return (
    <div className="flex items-center gap-2 flex-wrap">
      {chips.map((chip) => (
        <span
          key={chip.key}
          className="inline-flex items-center gap-1 pl-2.5 pr-1 py-0.5 rounded-full border
            border-primary/30 bg-primary/10 text-primary text-[11px] font-semibold"
        >
          {chip.label}
          <button
            type="button"
            onClick={chip.onClear}
            aria-label={`Remove ${chip.label}`}
            className="w-4 h-4 grid place-items-center rounded-full border-0 bg-transparent
              text-primary cursor-pointer hover:bg-primary/20"
          >
            <svg viewBox="0 0 24 24" width="9" height="9" fill="none" stroke="currentColor"
                 strokeWidth="3.5" strokeLinecap="round" aria-hidden="true">
              <path d="M18 6 6 18M6 6l12 12" />
            </svg>
          </button>
        </span>
      ))}
    </div>
  );
}

/**
 * The wall, in runs under their months, the way a photo library groups a camera roll.
 *
 * Used by the card's preview and by the popup's full wall, so both read the same.
 *
 * @param inset  The horizontal padding of the header and the tiles: the card has its own
 *   edge to clear, the popup's body is already padded.
 */
export function MonthGroups({ rows, named, onOpen, emptyMessage, inset = "px-5" }) {
  const groups = groupByMonth(rows);
  if (groups.length === 0) {
    return <VisitGrid rows={[]} emptyMessage={emptyMessage} onOpen={onOpen} />;
  }
  return groups.map((group) => (
    <div key={`${group.month}-${group.rows[0].dh_id}`} className="pt-3 first:pt-0">
      <p className={`m-0 ${inset} font-mono text-[10px] font-semibold uppercase tracking-wider text-muted-foreground`}>
        {group.month ? monthWord(group.month, true) : "No date"}
      </p>
      <VisitGrid
        rows={group.rows}
        named={named}
        onOpen={onOpen}
        emptyMessage={emptyMessage}
        pad={`${inset} pt-2 pb-1`}
      />
    </div>
  ));
}

/**
 * The page's Visits card.
 *
 * @param title,note  What is being shown and under which narrowing.
 * @param filters     A `VisitFilters`, placed in the Filters panel.
 * @param filterCount How many of those are set, so a closed panel still says it is on.
 * @param view,onView  "grid" or "list", shared with the See all popup so the screen
 *   remembers one choice. Without `onView` there is no switch and the card is a wall.
 * @param renderList  Draws the given rows as the list (the screen's own table).
 */
export function VisitCard({
  title, note, rows, total, outcome, onOutcome, coverage, filters, filterCount, chips,
  onOpen, onSeeAll, emptyMessage, named, hint, view = "grid", onView, renderList,
}) {
  const listed = view === "list" && renderList;
  const preview = rows.slice(0, PREVIEW);
  return (
    <section className="bg-card border border-border/80 rounded-2xl shadow-xs min-w-0">
      <div className="flex items-center justify-between gap-3 flex-wrap px-5 py-3.5 border-b border-divider">
        <span className="flex flex-col min-w-0">
          <h3 className="m-0 text-[13px] font-semibold text-foreground truncate">{title}</h3>
          <span className="text-[11px] text-muted-foreground">{note}</span>
        </span>
        <span className="flex items-center gap-2 flex-wrap">
          <OutcomeTabs value={outcome} onChange={onOutcome} coverage={coverage} />
          {onView && renderList && (
            <Segmented
              options={[
                { value: "grid", label: "Photos" },
                { value: "list", label: "List" },
              ]}
              value={view}
              onChange={onView}
            />
          )}
          <Dropdown
            label={filterCount ? `Filters (${filterCount})` : "Filters"}
            panelClass="w-auto"
            scroll={false}
          >
            {filters}
          </Dropdown>
        </span>
      </div>

      {chips.length > 0 && (
        <div className="px-5 pt-3">
          <ActiveChips chips={chips} />
        </div>
      )}

      {listed ? (
        <div className="pt-1 px-2 min-w-0 overflow-x-auto">{renderList(preview)}</div>
      ) : (
        <div className="pt-3">
          <MonthGroups
            rows={preview}
            named={named}
            onOpen={onOpen}
            emptyMessage={emptyMessage}
          />
        </div>
      )}

      <div className="px-5 py-3 mt-2 border-t border-divider flex items-center justify-between gap-3 flex-wrap">
        {/* The "not a pass" half stays however short this gets: "Not looked at" read as
            a clean bill is the one misreading this screen has to prevent. */}
        <span className="text-[11px] text-muted-foreground min-w-0">
          {listed ? hint.replace("photograph", "row") : hint}
        </span>
        {total > 0 && (
          <GhostButton size="sm" onClick={onSeeAll}>
            See all {count(total)} visit{total === 1 ? "" : "s"}
          </GhostButton>
        )}
      </div>
    </section>
  );
}
