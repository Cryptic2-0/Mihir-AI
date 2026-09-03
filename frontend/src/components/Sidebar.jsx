/**
 * The Buildyn CRM admin panel's left rail, carrying Visit Verification's screens.
 *
 * The rail used to open with the panel's own nine sections — Dashboard, Dealers,
 * Materials and the rest — drawn as inert text so a reviewer could see where this
 * section sits. They are gone: none of them will be built here, and nine dead labels
 * above eight live ones cost more attention than the context was worth. The brand,
 * the panel's typography and the panel's spacing still say which product this is.
 * When these screens are mounted inside the panel proper, the host supplies its own
 * links above `NAV` and everything below stays as it is.
 *
 * What is NOT copied from the panel is its accessibility: its drawer has no
 * `aria-current`, no Escape, no focus restore, no body scroll lock, and stays
 * keyboard-focusable while it looks closed. All five are handled below, because every
 * other control in this app already carries its aria and a rail that did not would be
 * the one exception.
 *
 * Navigation is still the shell's `screen` state — no router. This component renders
 * buttons and calls `onNavigate`; it owns no navigation state of its own, which is
 * what keeps the Ingest check→Match and Fraud results→Match handoffs working (those
 * paths set the screen programmatically, not by a click in here).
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
   a 1.5 stroke, which is what makes a rail of them read as a list rather than as a
   column of marks; the small chrome icons elsewhere in the app are 14–16px and need
   the heavier 2 to stay visible at that size. */
function Icon({ name, className = "w-4 h-4", weight = 2 }) {
  const paths = {
    // ── This section's screens ────────────────────────────────────────────────
    /* A cloud with a tick: a window of links checked against the corpus rather
       than added to it. The arrow-into-the-cloud that this was drawn against
       belonged to an Ingest screen this build no longer serves. */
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
    /* Two frames of equal weight. Not Match's glass: this screen's whole subject
       is one picture next to another. */
    side: (
      <>
        <rect x="3" y="5" width="7.5" height="14" rx="1.5" />
        <rect x="13.5" y="5" width="7.5" height="14" rx="1.5" />
      </>
    ),
    /* A clipboard with a tick: what was decided about a pair, written down. Not
       Side by side's two frames — this screen is not the comparison, it is the
       record of one — and not Fraud's shield, which is the service's finding
       rather than a person's. */
    verdict: (
      <>
        <path d="M9 4.5H7.5A1.5 1.5 0 0 0 6 6v13.5A1.5 1.5 0 0 0 7.5 21h9a1.5 1.5 0 0 0 1.5-1.5V6a1.5 1.5 0 0 0-1.5-1.5H15" />
        <rect x="9" y="3" width="6" height="3" rx="1" />
        <polyline points="9.5 13 11.5 15 15 11" />
      </>
    ),
    /* A radar sweep: something that keeps looking on its own. Not Match's glass,
       which is one deliberate look — this screen's subject is that nobody is
       holding the instrument. */
    watch: (
      <>
        <path d="M12 3a9 9 0 1 0 9 9" />
        <path d="M12 7.5a4.5 4.5 0 1 0 4.5 4.5" />
        <line x1="12" y1="12" x2="19.5" y2="4.5" />
        <circle cx="12" cy="12" r="1.2" />
      </>
    ),
    /* Steps rising left to right, with the tread the site is on carrying a
       marker. Not a bar chart and not the radar: this screen's subject is a
       SEQUENCE, and which rung of it a building has got to. */
    ladder: (
      <>
        <path d="M3.5 19.5h4v-4h4v-4h4v-4h4" />
        <path d="M7.5 19.5v-4M11.5 15.5v-4M15.5 11.5v-4" />
        <circle cx="13.5" cy="9.5" r="1.4" />
      </>
    ),
    /* A frame with an arrow leaving it: a photograph sent back rather than let
       in. Not Fraud's shield — nothing was found here, the picture simply never
       got through the door. */
    turned: (
      <>
        <path d="M14 4.5H5.5A1.5 1.5 0 0 0 4 6v12a1.5 1.5 0 0 0 1.5 1.5H14" />
        <line x1="21" y1="12" x2="10.5" y2="12" />
        <polyline points="14 8 10.5 12 14 16" />
      </>
    ),
    workflow: (
      <>
        <path d="M170 140" />
        <circle cx="5" cy="6" r="2.5" />
        <circle cx="19" cy="9" r="2.5" />
        <circle cx="6" cy="15" r="2.5" />
        <circle cx="19" cy="18" r="2.5" />
        <path d="M7.5 6.5C11 7 13 8 16.5 8.5M16.5 10.5C13 12 11 13 8.5 14.5M8.5 15.5C12 16.5 14 17 16.5 17.5" />
      </>
    ),
    /* A person with a tick beside them: somebody RULES. Not Verdict's clipboard,
       which is the record of what was decided about a pair, and not Fraud's
       shield, which is the service's own finding — gate 4 is the one screen in
       this section where the decision is a person's, and the glyph says so by
       having a person in it. */
    office: (
      <>
        <circle cx="11" cy="7.5" r="3.2" />
        <path d="M4.5 20c.7-3.5 3.4-5.6 6.5-5.6.9 0 1.7.1 2.4.4" />
        <polyline points="14 17.5 16.4 19.9 20.5 15.4" />
      </>
    ),
    /* A funnel, because a funnel is literally what the screen draws: nine
       buckets narrowing to the few photographs that come out the other end. Not
       the workflow's node graph — that is ONE photograph's path through the
       gates, and this is every photograph at once. */
    funnel: (
      <>
        <path d="M3.5 5.5h17L14 13.2v6.3l-4-2.2v-4.1z" />
      </>
    ),
    /* Three stacked bars, shortest first: the three steps of the pipeline in the
       order a photograph meets them. Not a play triangle — this is a walkthrough,
       not a video. */
    demo: (
      <>
        <path d="M4 6h7" />
        <path d="M4 12h12" />
        <path d="M4 18h16" />
        <circle cx="19.5" cy="6" r="1.6" />
      </>
    ),
    /* An inbox with an arrow going into it: a photo put where the watcher will
       find it. Not the radar, which is the watcher itself — this screen is the
       thing that gives it something to sweep over. */
    decoy: (
      <>
        <path d="M3 13.5h5l1.5 2.5h5L16 13.5h5" />
        <path d="M3 13.5V19a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-5.5" />
        <path d="M12 3v7.5" />
        <polyline points="9 7.5 12 10.5 15 7.5" />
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
    collapse: <path d="M15 5 8 12l7 7" />,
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
 * The screens this build actually serves, in the order the panel lists them.
 *
 * Match leads because it is the screen the app opens on. Side by side sits under it
 * because it is a third way of asking the same question — a dealer and a radius,
 * rather than a photograph — answered by looking rather than by a score.
 *
 * Auto watch follows Verdict rather than leading the rail, and that placement is
 * an argument: it runs the same pipeline as Side by side with nobody pressing the
 * button, so it belongs after the screens that show what that pipeline does. A
 * reviewer who has not seen a verdict made by hand has no way to judge a hundred
 * made without one.
 *
 * Ingest check and Fraud results are the last pair and are listed as one: the first
 * takes a window of visit links and asks the corpus about each, the second reads the
 * answers back. They sit above Corpus because they read and report on it rather than
 * being the report itself.
 */
export const NAV = [
  {
    // The product, in the order one photograph goes through it: a photograph
    // arrives, the watcher checks it unattended, and the findings are read back.
    label: "Demo",
    items: [
      { id: "workflow", label: "Workflow", icon: "workflow" },
      // The same question asked of everything at once. Workflow is one
      // photograph end to end; this is the funnel over the whole table, and it
      // is where a stalled gate is visible at all -- so it sits directly under
      // the screen it generalises rather than at the bottom of the group.
      { id: "pipeline", label: "Pipeline", icon: "funnel" },
      { id: "decoy", label: "Decoy upload", icon: "decoy" },
      { id: "watch", label: "Auto watch", icon: "watch" },
      { id: "verdict", label: "Verdict", icon: "verdict" },
      // Gate 4, and it belongs immediately under gate 3: everything the fraud
      // check flags arrives here, along with every objection to the door, and
      // nothing goes on to a stage reading until a person has ruled. Above Stage
      // detection for that reason -- the rung is what the corpus answers AFTER
      // this queue has let the photograph through.
      { id: "review", label: "Head office", icon: "office" },
      // The other question asked of the same photographs, and the reason it is
      // its own screen rather than a column on Verdict: a rung read from one
      // upload against one reference was the weakest answer in the service, and
      // this one reads every photograph of a site. Below Verdict because a
      // reviewer meets the fraud pipeline first -- that is what the section is
      // for -- and progress is what the same corpus answers on the way past.
      { id: "stage", label: "Stage detection", icon: "ladder" },
      // The other end of the same pipeline: what never got in at all. A refusal
      // leaves no vector and no questionnaire, so this screen is the only place
      // a photograph that was sent back exists.
      { id: "intake", label: "Turned away", icon: "turned" },
    ],
  },
  {
    // Everything the three above were built out of. Kept because the numbers on
    // them are how the thresholds, the costs and the gates were arrived at, and
    // a claim nobody can go back and check is not evidence.
    label: "Research",
    items: [
      { id: "match", label: "Match", icon: "match" },
      { id: "side", label: "Side by side", icon: "side" },
      { id: "check", label: "Ingest check", icon: "check" },
      { id: "fraud", label: "Fraud results", icon: "fraud" },
      { id: "corpus", label: "Corpus", icon: "corpus" },
    ],
  },
];

const ROW =
  "w-full flex items-center gap-3 px-3 py-2.5 rounded-md text-left text-sm min-w-0 " +
  "transition-colors outline-none focus-visible:ring-[3px] focus-visible:ring-sidebar-ring/40";

const RESTING = "text-sidebar-foreground/70";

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
  collapsed,
  onToggleCollapse,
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

      {/* Collapsed desktop rail leaves a fixed tab behind so it can be reopened — the
          `aside` itself is off-canvas and `invisible` at that point. */}
      {collapsed && (
        <button
          type="button"
          onClick={onToggleCollapse}
          aria-label="Open navigation"
          title="Open navigation"
          className="hidden md:grid fixed left-0 top-4 z-40 w-6 h-10 place-items-center
            rounded-r-md border border-l-0 border-sidebar-border bg-sidebar
            text-sidebar-foreground/60 cursor-pointer hover:bg-sidebar-accent
            hover:text-sidebar-accent-foreground transition-colors"
        >
          <Icon name="collapse" className="w-4 h-4 rotate-180" />
        </button>
      )}

      <aside
        // `fixed` at every breakpoint, not just below md — a rail that reserves its
        // own flex column can't retract, since retracting would leave the column
        // empty rather than closing it. `App` compensates with a matching margin on
        // the content column instead of a flex flow.
        //
        // `invisible` when closed/collapsed is not cosmetic: translating it off-canvas
        // alone would leave every link in the tab order behind the backdrop or
        // off-screen.
        className={`fixed inset-y-0 left-0 top-0 z-40 w-64 h-screen
          flex flex-col bg-sidebar text-sidebar-foreground border-r border-sidebar-border shadow-xs
          overflow-hidden transition-transform duration-200 motion-reduce:transition-none
          ${open ? "translate-x-0 visible" : "-translate-x-full invisible"}
          ${collapsed ? "md:-translate-x-full md:invisible" : "md:translate-x-0 md:visible"}`}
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
          <button
            type="button"
            onClick={onToggleCollapse}
            aria-label="Collapse navigation"
            title="Collapse navigation"
            className="hidden md:grid w-6 h-6 shrink-0 place-items-center rounded-md p-0 cursor-pointer text-sidebar-foreground/60 hover:bg-sidebar-accent hover:text-sidebar-accent-foreground transition-colors"
          >
            <Icon name="collapse" />
          </button>
        </div>

        <nav
          aria-label="Sections"
          className="flex-1 min-h-0 p-3 flex flex-col gap-0.5 overflow-y-auto scroll-thin"
        >
          {NAV.map((group, index) => (
            <div key={group.label} className={index ? "contents" : "contents"}>
              <p
                className={`m-0 px-3 pb-1 text-[10px] font-bold uppercase tracking-[0.06em]
                  text-sidebar-foreground/45 ${index ? "pt-4" : "pt-1"}`}
              >
                {group.label}
              </p>
              {group.items.map((item) => {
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
            </div>
          ))}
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
