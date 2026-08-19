/**
 * The Buildyn CRM admin panel's left rail, with Visit Verification as one of its
 * sections.
 *
 * That framing is the whole point of the rail and it is worth being explicit about.
 * These screens are not a product with a menu of its own — they are a section of an
 * admin panel that already has nine others, and a reviewer arrives here from Dealers
 * or Dealer Applications rather than from a bookmark. So the panel's own sections are
 * drawn above ours, in the panel's order, under the panel's brand.
 *
 * They are drawn as text, not as buttons, because this build serves only the Visit
 * Verification section — there is no Dealers screen here to navigate to. A dead
 * button that looks live is worse than a label, so `CRM_SECTIONS` renders spans with
 * a title explaining where they live. When these screens are mounted inside the panel
 * proper, that list is what the host replaces with its own links; everything below
 * `VISIT_VERIFICATION` stays as it is.
 *
 * What is NOT copied from the panel is its accessibility: its drawer has no
 * `aria-current`, no Escape, no focus restore, no body scroll lock, and stays
 * keyboard-focusable while it looks closed. All five are handled below, because every
 * other control in this app already carries its aria and a rail that did not would be
 * the one exception.
 *
 * Navigation is still the shell's `screen` state — no router. This component renders
 * buttons and calls `onNavigate`; it owns no navigation state of its own, which is
 * what keeps the History→Match handoff working (that path sets the screen
 * programmatically, not by a click in here).
 */
import { useEffect, useRef } from "react";

import { useTheme } from "../context/ThemeContext.jsx";

const STROKE = {
  fill: "none",
  stroke: "currentColor",
  strokeLinecap: "round",
  strokeLinejoin: "round",
};

/* Two weights, and the difference matters. The panel draws its nav glyphs at 20px on
   a 1.5 stroke, which is what makes a rail of nine of them read as a list rather than
   as nine marks; the small chrome icons elsewhere in the app are 14–16px and need the
   heavier 2 to stay visible at that size. */
function Icon({ name, className = "w-4 h-4", weight = 2 }) {
  const paths = {
    // ── The panel's own sections ──────────────────────────────────────────────
    dashboard: (
      <>
        <rect x="3" y="3" width="18" height="18" rx="3" />
        <path d="M7.5 15.5v-3M12 15.5v-7M16.5 15.5v-5" />
      </>
    ),
    dealers: (
      <>
        <circle cx="9" cy="8" r="3.25" />
        <path d="M2.75 19a6.25 6.25 0 0 1 12.5 0" />
        <path d="M16 5.5a3 3 0 0 1 0 5.9M17.5 18.5a5.5 5.5 0 0 0-1.2-3.4" />
      </>
    ),
    materials: (
      <>
        <path d="M12 2.75 20.5 7v10L12 21.25 3.5 17V7z" />
        <path d="M3.5 7 12 11.5 20.5 7M12 11.5v9.75" />
      </>
    ),
    cities: (
      <>
        <path d="M12 21s6.5-6.1 6.5-11a6.5 6.5 0 1 0-13 0C5.5 14.9 12 21 12 21z" />
        <circle cx="12" cy="10" r="2.4" />
      </>
    ),
    orders: (
      <>
        <rect x="5" y="3.5" width="14" height="17" rx="2.5" />
        <path d="M9 8h6M9 12h6M9 16h3.5" />
      </>
    ),
    leaderboard: (
      <>
        <path d="M8 4h8v5a4 4 0 0 1-8 0z" />
        <path d="M8 5.5H5.5V7a3 3 0 0 0 2.7 3M16 5.5h2.5V7a3 3 0 0 1-2.7 3" />
        <path d="M12 13v3.5M9 20h6" />
      </>
    ),
    customers: (
      <>
        <circle cx="9" cy="8.5" r="3" />
        <circle cx="16.5" cy="9.5" r="2.2" />
        <path d="M3.5 19a5.5 5.5 0 0 1 11 0M16 14.5a4.5 4.5 0 0 1 4.5 4.5" />
      </>
    ),
    applications: (
      <>
        <path d="M3.5 13.5h4l1 2.5h7l1-2.5h4" />
        <path d="M3.5 13.5 6 5h12l2.5 8.5v4a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z" />
      </>
    ),
    knowledge: (
      <>
        <path d="M12 6.5C10.5 5 8 4.5 4.5 5v13c3.5-.5 6 0 7.5 1.5 1.5-1.5 4-2 7.5-1.5V5c-3.5-.5-6 0-7.5 1.5z" />
        <path d="M12 6.5v13" />
      </>
    ),
    settings: (
      <>
        <circle cx="12" cy="12" r="3" />
        <path d="M12 3.5v2.2M12 18.3v2.2M4.6 7.8l1.9 1.1M17.5 15.1l1.9 1.1M4.6 16.2l1.9-1.1M17.5 8.9l1.9-1.1" />
      </>
    ),
    logout: (
      <>
        <path d="M15 4.5H7.5A2.5 2.5 0 0 0 5 7v10a2.5 2.5 0 0 0 2.5 2.5H15" />
        <path d="M15.5 8.5 19 12l-3.5 3.5M11 12h8" />
      </>
    ),

    // ── This section's screens ────────────────────────────────────────────────
    ingest: (
      <>
        <path d="M20.88 18.09A5 5 0 0 0 18 9h-1.26A8 8 0 1 0 3 16.29" />
        <polyline points="8 17 12 21 16 17" />
        <line x1="12" y1="12" x2="12" y2="21" />
      </>
    ),
    /* Ingest's cloud, with a tick instead of the arrow into the corpus: the same
       window of links, checked rather than added. */
    check: (
      <>
        <path d="M20.88 18.09A5 5 0 0 0 18 9h-1.26A8 8 0 1 0 3 16.29" />
        <polyline points="8.5 17 11.5 20 16 14.5" />
      </>
    ),
    /* A shield, because the finding is the point — not the magnifying glass, which
       is Match's and means "look for one". */
    fraud: (
      <>
        <path d="M12 2.75 4.75 5.5v6.1c0 4.3 3 8.2 7.25 9.65 4.25-1.45 7.25-5.35 7.25-9.65V5.5z" />
        <path d="M9 12l2.2 2.2L15.5 10" />
      </>
    ),
    match: (
      <>
        <circle cx="11" cy="11" r="8" />
        <line x1="21" y1="21" x2="16.65" y2="16.65" />
      </>
    ),
    history: (
      <>
        <circle cx="12" cy="12" r="10" />
        <polyline points="12 6 12 12 16 14" />
      </>
    ),
    corpus: (
      <>
        <ellipse cx="12" cy="5" rx="9" ry="3" />
        <path d="M21 12c0 1.66-4 3-9 3s-9-1.34-9-3" />
        <path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5" />
      </>
    ),

    // ── Chrome ────────────────────────────────────────────────────────────────
    menu: (
      <>
        <line x1="3" y1="6" x2="21" y2="6" />
        <line x1="3" y1="12" x2="21" y2="12" />
        <line x1="3" y1="18" x2="21" y2="18" />
      </>
    ),
    close: (
      <>
        <line x1="18" y1="6" x2="6" y2="18" />
        <line x1="6" y1="6" x2="18" y2="18" />
      </>
    ),
    sun: (
      <>
        <circle cx="12" cy="12" r="4" />
        <path d="M12 1v2M12 21v2M4.22 4.22l1.42 1.42M18.36 18.36l1.42 1.42M1 12h2M21 12h2M4.22 19.78l1.42-1.42M18.36 5.64l1.42-1.42" />
      </>
    ),
    moon: <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z" />,
  };
  return (
    <svg viewBox="0 0 24 24" className={className} aria-hidden="true" strokeWidth={weight} {...STROKE}>
      {paths[name]}
    </svg>
  );
}

export { Icon };

/**
 * The panel's sections, in the panel's order. Context, not navigation — see the note
 * at the top of the file. `count` is the panel's unread badge on Dealer Applications;
 * it is carried because its absence is the thing a reviewer would notice.
 */
export const CRM_SECTIONS = [
  { id: "dashboard", label: "Dashboard", icon: "dashboard" },
  { id: "dealers", label: "Dealers", icon: "dealers" },
  { id: "materials", label: "Materials", icon: "materials" },
  { id: "cities", label: "Cities & Rates", icon: "cities" },
  { id: "orders", label: "Orders", icon: "orders" },
  { id: "leaderboard", label: "Leaderboard", icon: "leaderboard" },
  { id: "customers", label: "Customers", icon: "customers" },
  { id: "applications", label: "Dealer Applications", icon: "applications", count: 3 },
  { id: "knowledge", label: "Knowledge Base", icon: "knowledge" },
];

/**
 * The screens this build actually serves, in the order the panel lists them.
 *
 * The order is what a reviewer is doing, not what the API is doing: Match and its log
 * are the daily work, Ingest and the corpus report are how the thing being searched
 * gets there. Match leads because it is the screen the app opens on.
 *
 * Ingest check and Fraud results are one pair and are listed as one: the first takes
 * a window of visit links and asks the corpus about each, the second reads the
 * answers back. They sit directly under Ingest because they take Ingest's own input —
 * the same window, the same single link — and a reviewer looking for "check these
 * without adding them" looks next to the screen that adds them.
 */
export const NAV = [
  { id: "match", label: "Match", icon: "match" },
  { id: "history", label: "Match history", icon: "history" },
  { id: "ingest", label: "Ingest", icon: "ingest" },
  { id: "check", label: "Ingest check", icon: "check" },
  { id: "fraud", label: "Fraud results", icon: "fraud" },
  { id: "corpus", label: "Corpus", icon: "corpus" },
];

const ROW =
  "w-full flex items-center gap-3 px-3 py-2.5 rounded-md text-left text-sm min-w-0 " +
  "transition-colors outline-none focus-visible:ring-[3px] focus-visible:ring-sidebar-ring/40";

const RESTING = "text-sidebar-foreground/70";

/** A panel section this build does not serve. Text, deliberately — see the note at
 *  the top of the file. */
function HostRow({ item }) {
  return (
    <span
      title="Part of the CRM admin panel, outside this build"
      className={`${ROW} cursor-default`}
    >
      <Icon name={item.icon} className="w-5 h-5 shrink-0" weight={1.5} />
      <span className="flex-1 min-w-0 truncate">{item.label}</span>
      {item.count ? (
        <span className="shrink-0 rounded-full bg-primary px-1.5 py-0.5 text-[10px] font-bold text-primary-foreground">
          {item.count}
        </span>
      ) : null}
    </span>
  );
}

/** Six swatches and a mode toggle. Stacked, so the separator is a rule above it
 *  rather than beside it — the horizontal `border-l` this used to carry in the
 *  header is wrong in a column. */
function Appearance() {
  const { theme, themes, setTheme, dark, toggleDark } = useTheme();
  return (
    <div className="flex items-center justify-between gap-2">
      <div className="flex items-center gap-1">
        {themes.map((entry) => {
          const on = entry.name === theme.name;
          return (
            <button
              key={entry.name}
              type="button"
              title={entry.label}
              aria-label={entry.label}
              aria-pressed={on}
              onClick={() => setTheme(entry.name)}
              className={`w-5 h-5 grid place-items-center rounded-md border p-0 cursor-pointer transition-colors ${
                on ? "border-sidebar-border bg-sidebar-accent" : "border-transparent hover:bg-sidebar-accent"
              }`}
            >
              <span
                className="block w-2.5 h-2.5 rounded-full"
                style={{ background: dark ? entry.accent : entry.primary }}
              />
            </button>
          );
        })}
      </div>
      <button
        type="button"
        onClick={toggleDark}
        title={dark ? "Switch to light" : "Switch to dark"}
        aria-label={dark ? "Switch to light" : "Switch to dark"}
        className="w-6 h-6 grid place-items-center rounded-md border border-transparent p-0 cursor-pointer text-sidebar-foreground/60 hover:bg-sidebar-accent hover:text-sidebar-accent-foreground transition-colors"
      >
        <Icon name={dark ? "moon" : "sun"} className="w-3.5 h-3.5" />
      </button>
    </div>
  );
}

export default function Sidebar({
  screen,
  onNavigate,
  open,
  onClose,
  baseUrl,
  onBaseUrl,
  connectionLabel,
  offline,
  live,
}) {
  const closeRef = useRef(null);
  const returnTo = useRef(null);

  // Below `md` the rail is a modal drawer, so it owes the three things a modal owes:
  // Escape closes it, the page behind it does not scroll, and focus goes in and comes
  // back out. Above `md` none of this runs, because `open` can only be set by the
  // hamburger and the hamburger is `md:hidden`.
  useEffect(() => {
    if (!open) return undefined;
    returnTo.current = document.activeElement;
    closeRef.current?.focus();
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";

    function onKeyDown(event) {
      if (event.key === "Escape") onClose();
    }
    document.addEventListener("keydown", onKeyDown);

    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.body.style.overflow = previous;
      // Only pull focus back if it is still inside the drawer; a click that both
      // closed the drawer and moved focus elsewhere should keep the new target.
      if (returnTo.current instanceof HTMLElement && document.activeElement?.closest("aside")) {
        returnTo.current.focus();
      }
    };
  }, [open, onClose]);

  // Resizing past `md` while the drawer is open would otherwise leave the body locked
  // and the backdrop mounted under a rail that is now permanently on screen.
  useEffect(() => {
    if (!open) return undefined;
    const query = window.matchMedia("(min-width: 48rem)");
    const sync = () => query.matches && onClose();
    sync();
    query.addEventListener("change", sync);
    return () => query.removeEventListener("change", sync);
  }, [open, onClose]);

  return (
    <>
      {open && (
        <div
          onClick={onClose}
          aria-hidden="true"
          className="fixed inset-0 z-30 bg-black/45 backdrop-blur-[2px] md:hidden"
        />
      )}

      <aside
        // `fixed` below md so it overlays; `md:sticky` above it so it sits in flow and
        // reserves its own 16rem column. That flip, not a margin on the content, is
        // what makes room for it — the same mechanism the panel uses.
        //
        // `invisible` when closed is not cosmetic: translating it off-canvas alone
        // would leave every link in the tab order behind the backdrop.
        className={`fixed md:sticky inset-y-0 left-0 top-0 z-40 w-64 shrink-0 h-screen
          flex flex-col bg-sidebar text-sidebar-foreground border-r border-sidebar-border shadow-xs
          overflow-hidden transition-transform duration-200 motion-reduce:transition-none
          ${open ? "translate-x-0 visible" : "-translate-x-full invisible"}
          md:translate-x-0 md:visible`}
      >
        <div className="flex items-center justify-between gap-2 p-4 shrink-0 border-b border-sidebar-border">
          <span className="flex items-center gap-2 min-w-0">
            {/* The panel's mark. The gradient is the one place in the interface that
                carries two steps of the accent, and it earns them by being the thing
                that says which product this is. */}
            <span
              className="rounded-md px-3 py-1.5 text-sm font-bold text-primary-foreground"
              style={{
                background: "linear-gradient(135deg, var(--primary) 0%, var(--ring) 100%)",
              }}
            >
              AG
            </span>
            <span className="text-sm font-bold truncate">Admin Panel</span>
          </span>
          <button
            ref={closeRef}
            type="button"
            onClick={onClose}
            aria-label="Close navigation"
            className="md:hidden w-6 h-6 shrink-0 grid place-items-center rounded-md p-0 cursor-pointer text-sidebar-foreground/60 hover:bg-sidebar-accent hover:text-sidebar-accent-foreground transition-colors"
          >
            <Icon name="close" />
          </button>
        </div>

        <nav
          aria-label="Sections"
          className="flex-1 min-h-0 p-3 flex flex-col gap-0.5 overflow-y-auto scroll-thin"
        >
          {CRM_SECTIONS.map((item) => (
            <HostRow key={item.id} item={item} />
          ))}

          <p className="m-0 px-3 pt-3.5 pb-1 text-[10px] font-bold uppercase tracking-[0.06em] text-sidebar-foreground/45">
            Visit Verification
          </p>
          {NAV.map((item) => {
            const on = item.id === screen;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => onNavigate(item.id)}
                // The current screen, for anything that cannot see the fill.
                aria-current={on ? "page" : undefined}
                className={`${ROW} cursor-pointer ${
                  on
                    ? "bg-primary/10 text-primary font-semibold"
                    : `${RESTING} hover:bg-sidebar-accent hover:text-sidebar-accent-foreground`
                }`}
              >
                <Icon name={item.icon} className="w-5 h-5 shrink-0" weight={1.5} />
                <span className="flex-1 min-w-0 truncate">{item.label}</span>
              </button>
            );
          })}
        </nav>

        <div className="shrink-0 border-t border-sidebar-border">
          <div className="flex items-center gap-3 px-4 py-3">
            <span className="w-8 h-8 shrink-0 grid place-items-center rounded-full bg-primary text-primary-foreground text-xs font-bold">
              A
            </span>
            <span className="min-w-0">
              <span className="block text-sm font-medium truncate">Admin</span>
              <span className="block text-xs text-sidebar-foreground/50 truncate">
                admin@apnaghar.in
              </span>
            </span>
          </div>

          <div className="px-3 pb-3 flex flex-col gap-0.5">
            <span className={`${ROW} py-2 cursor-default`} title="Part of the CRM admin panel, outside this build">
              <Icon name="settings" className="w-5 h-5 shrink-0" weight={1.5} />
              <span className="flex-1 min-w-0 truncate">Settings</span>
            </span>
            <span className={`${ROW} py-2 cursor-default`} title="Part of the CRM admin panel, outside this build">
              <Icon name="logout" className="w-5 h-5 shrink-0" weight={1.5} />
              <span className="flex-1 min-w-0 truncate">Logout</span>
            </span>
          </div>

          {/* The two settings this section owns. They are below the panel's own footer
              because they belong to Visit Verification and not to the panel: a
              reviewer pointing this at a staging box should not have to rebuild
              anything, and the palette follows the panel's own theme control. */}
          <div className="border-t border-sidebar-border p-3 flex flex-col gap-3">
            <label className="flex flex-col gap-1 min-w-0">
              <span className="flex items-center justify-between gap-2">
                <span className="text-[10px] font-bold uppercase tracking-[0.06em] text-sidebar-foreground/45">
                  Fraud API
                </span>
                {/* A fault takes a colour; answering normally does not. */}
                <span
                  title={live ? "The API answered /api/v1/stats" : "Nothing answered at this address"}
                  className={`inline-flex items-center h-[18px] px-1.5 rounded-sm text-[10px] font-medium tracking-wide whitespace-nowrap ${
                    offline
                      ? "bg-destructive/10 text-destructive"
                      : "bg-sidebar-accent text-sidebar-foreground/70"
                  }`}
                >
                  {connectionLabel}
                </span>
              </span>
              <input
                value={baseUrl}
                onChange={(event) => onBaseUrl(event.target.value)}
                spellCheck="false"
                placeholder="http://localhost:8000"
                aria-label="API base URL"
                // `w-full` rather than the header's flex basis: a 190px floor inside a
                // 232px column would fight the padding.
                className="w-full h-7 px-2 rounded-md border border-input bg-card text-foreground font-mono text-[11px] outline-none focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/40"
              />
            </label>

            <Appearance />
          </div>
        </div>
      </aside>
    </>
  );
}
