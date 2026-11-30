import { count } from "../lib/format.js";
import { ActiveChips } from "./VisitWall.jsx";
import { Dropdown, GhostButton, Notice, Pager, Section, Segmented, SummaryLine } from "./ui.jsx";

/**
 * The one card every report screen is built from (Soumya, 2026-11-20: the
 * screens each drew their own and drifted -- ☰/▦ on one, "List/Grid" on the
 * next, filters in a menu here and loose in the band there).
 *
 * A screen keeps its own state and loading and only fills slots. What goes
 * where, and in what order, is decided here and nowhere else:
 *
 *   header   title (+ note)                         badges · Summary
 *   toolbar  tabs · search · Filters (n) · chips    actions · views
 *   picks    quick-pick buttons (optional)
 *   notices  not connected / error / not being kept
 *   body     the table or grid
 *
 * No export slot: CSV and PDF downloads were removed everywhere (CTO,
 * 2026-11-30: data breach risk).
 *   footer   hint                                   1–25 of N · pager
 */

/** The root of a report screen: its cards, one gap apart. */
export function ReportPage({ children }) {
  return <div className="flex flex-col gap-6">{children}</div>;
}

/** One labelled control in a Filters menu: the label left, the control right. */
export function FilterRow({ label, children }) {
  return (
    <div className="flex items-center justify-between gap-3">
      <span className="text-[11px] font-semibold text-muted-foreground">{label}</span>
      {children}
    </div>
  );
}

const VIEW_LABELS = {
  list: <span title="List" aria-label="List">☰</span>,
  grid: <span title="Grid" aria-label="Grid">▦</span>,
  employees: "Employees",
  groups: "Groups",
};
const VIEW_ORDER = ["list", "grid", "groups", "employees"];

/** List / grid / employees, drawn the same on every screen and in that order. */
export function ViewSwitch({ value, onChange, views = ["list", "grid"] }) {
  const offered = VIEW_ORDER.filter((view) => views.includes(view));
  return (
    <Segmented
      options={offered.map((view) => ({ value: view, label: VIEW_LABELS[view] }))}
      value={value}
      onChange={onChange}
    />
  );
}

export function ReportFrame({
  title,
  note,
  badges,
  summary,
  summaryClass = "w-64",
  tabs,
  search,
  filters,
  filtersClass = "w-72",
  filterCount = 0,
  filtered = false,
  onClearFilters,
  chips = [],
  actions,
  views,
  picks,
  notices = [],
  busy = false,
  hint,
  total,
  limit,
  offset = 0,
  onOffset,
  footer,
  hideFooter = false,
  children,
}) {
  const lines = summary || [];
  const heading = note ? (
    <span className="flex flex-col min-w-0">
      <h2 className="m-0 text-sm font-bold text-foreground">{title}</h2>
      <span className="text-[11px] text-muted-foreground">{note}</span>
    </span>
  ) : (
    title
  );
  const aside = (badges || lines.length > 0) && (
    <span className="flex items-center gap-2">
      {badges}
      {lines.length > 0 && (
        <Dropdown
          label="Summary"
          tone={lines.some((line) => line.danger) ? "danger" : "default"}
          panelClass={summaryClass}
        >
          {lines.map((line) => (
            <SummaryLine key={line.label} {...line} />
          ))}
        </Dropdown>
      )}
    </span>
  );
  const right = actions || views;
  const listed = Number(total) > 0;

  return (
    <Section title={heading} aside={aside || undefined} bodyless>
      <div className="px-6 py-3.5 border-b border-divider flex flex-wrap items-center gap-3">
        {tabs}
        {search}
        {filters !== undefined && (
          <Dropdown
            label={filterCount ? `Filters (${filterCount})` : "Filters"}
            align="left"
            scroll={false}
            panelClass={filtersClass}
          >
            <div className="flex flex-col gap-2.5 p-2.5">
              {filters}
              {filtered && onClearFilters && (
                <GhostButton size="sm" onClick={onClearFilters}>
                  Clear filters
                </GhostButton>
              )}
            </div>
          </Dropdown>
        )}
        {chips.length > 0 && <ActiveChips chips={chips} />}
        {right && (
          <span className="ml-auto flex flex-wrap items-center gap-3">
            {actions}
            {views}
          </span>
        )}
      </div>

      {picks && <div className="px-6 py-3 border-b border-divider flex flex-wrap gap-2">{picks}</div>}

      {notices.map((notice, at) => (
        <div key={at} className="px-6 pt-4">
          <Notice tone={notice.tone}>{notice.text}</Notice>
        </div>
      ))}

      {/* Kept as they are while the next page is out, not dimmed -- as the CRM
          panel's tables do. A load answers in about 50 ms; fading for that long
          was a flicker, not a signal. */}
      <div aria-busy={busy}>{children}</div>

      {!hideFooter && (
        <div className="px-6 py-3.5 border-t border-divider flex items-center justify-between gap-3 flex-wrap">
          <span className="text-[11px] text-muted-foreground min-w-0">{hint}</span>
          {footer ?? (
            <>
              <span className="ml-auto mr-2 text-[11px] text-muted-foreground tabular-nums shrink-0">
                {listed
                  ? `${count(offset + 1)}–${count(Math.min(offset + limit, total))} of ${count(total)}`
                  : null}
              </span>
              {onOffset && <Pager total={total || 0} limit={limit} offset={offset} onOffset={onOffset} />}
            </>
          )}
        </div>
      )}
    </Section>
  );
}
