/**
 * The shell: the CRM admin panel's rail, eight screens, a footer.
 *
 * The rail is `fixed` at every breakpoint, so it never sits in flow — the content
 * column reserves its 16rem with a matching `md:ml-64` instead of a flex sibling.
 * That margin is what makes the rail collapsible: retracting it is a transform on the
 * `aside` plus `md:ml-0` here, not a flex-flow change. Below `md` the rail is a
 * drawer instead, which is why the content column carries a `md:hidden` bar with the
 * toggle.
 *
 * `min-w-0` on the content column guards the same failure either layout has: Match's
 * metafield table can be widened to all 55 fields, and without it a wide table can
 * still force the column past its margin-constrained width instead of scrolling
 * inside its own box.
 *
 * The heading is drawn here rather than by each screen, which is the panel's shape:
 * one title row per page, with the section's status on the right of it. A screen that
 * drew its own would put the pill in eight places and let the eight drift apart.
 *
 * The API base lives here rather than in a module constant because it is editable in
 * the rail — a reviewer pointing this at a staging box should not have to rebuild
 * anything. Every page takes it as a prop.
 */
import { useCallback, useEffect, useRef, useState } from "react";

import AutoWatchPage from "./pages/AutoWatchPage.jsx";
import CorpusPage from "./pages/CorpusPage.jsx";
import DecoyPage from "./pages/DecoyPage.jsx";
import FraudResultsPage from "./pages/FraudResultsPage.jsx";
import IngestCheckPage from "./pages/IngestCheckPage.jsx";
import IntakeLogPage from "./pages/IntakeLogPage.jsx";
import MatchPage from "./pages/MatchPage.jsx";
import SideBySidePage from "./pages/SideBySidePage.jsx";
import VerdictPage from "./pages/VerdictPage.jsx";
import Sidebar, { Icon } from "./components/Sidebar.jsx";
import { PageHeading } from "./components/ui.jsx";
import { DEFAULT_BASE, getStats } from "./api.js";

const STORAGE_KEY = "vv.prefs";

/** Each screen's name and its one line. Held together so the five read as one set. */
const SCREENS = {
  match: ["Match", "Nearest images already in the corpus, closest first."],
  side: ["Side by side", "Compare two photographs, with the full visit record underneath."],
  verdict: [
    "Verdict",
    "Flagged pairs — duplicate photo, unmoved site, missing PPE, unreadable image. Click a row for details.",
  ],
  watch: ["Auto watch", "Every new visit photo compared and judged automatically as it's filed."],
  decoy: [
    "Decoy upload",
    "Make a visit photo arrive on demand, so Auto watch has something to pick up. Only the arrival is staged — the check is the real one.",
  ],
  intake: [
    "Turned away",
    "Photos the front door refused, before anything was embedded or indexed.",
  ],
  check: ["Ingest check", "Check whether the corpus already holds a visit link, single or in bulk."],
  fraud: ["Fraud results", "Results from ingest checks: matches, near matches, no matches."],
  corpus: ["Corpus", "What the index holds, and what it cost to build."],
};

/**
 * Whether the fraud API is answering, as the panel's status pill.
 *
 * Green here is not a third brand colour — it is the panel's own live indicator, and
 * it means one thing only: something is on the other end of the address in the rail.
 * A palette switch does not touch it, because "the server answered" is not a matter
 * of taste. Offline takes the destructive red for the same reason: it is a fault.
 */
function StatusPill({ live, offline, label }) {
  const tone = offline
    ? "bg-destructive/10 text-destructive"
    : live
      ? "bg-emerald-50 text-emerald-600 dark:bg-emerald-500/10 dark:text-emerald-400"
      : "bg-muted text-muted-foreground";
  const dot = offline ? "bg-destructive" : live ? "bg-emerald-500" : "bg-muted-foreground";
  return (
    <span
      className={`inline-flex items-center gap-2 h-7 px-2.5 rounded-full text-[11px] font-semibold whitespace-nowrap ${tone}`}
    >
      <span className={`w-1.5 h-1.5 rounded-full ${dot}`} />
      {live ? "Fraud API live" : `Fraud API ${label}`}
    </span>
  );
}

function loadPrefs() {
  try {
    return JSON.parse(window.localStorage.getItem(STORAGE_KEY) || "{}");
  } catch {
    return {};
  }
}

export default function App() {
  const saved = useRef(loadPrefs()).current;
  const [screen, setScreen] = useState("decoy");
  const [baseUrl, setBaseUrl] = useState(saved.baseUrl || DEFAULT_BASE);
  const [connection, setConnection] = useState("checking");
  const [navOpen, setNavOpen] = useState(false);
  // Desktop-only: the rail is `fixed` at every breakpoint now, so retracting it is a
  // transform, not a flex-flow change — see the note on the `aside` in Sidebar.jsx.
  const [railCollapsed, setRailCollapsed] = useState(Boolean(saved.railCollapsed));

  // A match run on one screen has to show up in the history on another, and a fresh
  // ingest has to move the corpus counters. Bumping this is how a screen says "the
  // server state changed" without any of them importing each other.
  const [revision, setRevision] = useState(0);
  const changed = useCallback(() => setRevision((n) => n + 1), []);

  // Carried between screens: opening a row from Ingest check or Fraud results
  // reopens that check on the Match screen, which means handing it a URL to start
  // from.
  const [handoff, setHandoff] = useState(null);

  // The last check run, as its own screen reported it. Fraud results scopes itself to
  // this rather than to the whole log, because "the results for that run" is the
  // question the pair exists to answer — and the run's own `match_ids` are the only
  // thing that can narrow the log to it.
  const [checkRun, setCheckRun] = useState(null);

  useEffect(() => {
    // Spread what was loaded rather than replacing it. This key is shared, and
    // stringifying `{ baseUrl }` alone would silently drop anything else stored under
    // it the next time a keystroke fired this.
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ ...saved, baseUrl, railCollapsed }));
  }, [baseUrl, railCollapsed, saved]);

  useEffect(() => {
    // Debounced, because this fires on every keystroke in the base-URL box and each
    // one would otherwise be a request to a host that is still half-typed.
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      setConnection("checking");
      getStats(baseUrl, controller.signal)
        .then(() => setConnection("live"))
        .catch(() => setConnection("offline"));
    }, 350);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [baseUrl, revision]);

  const live = connection === "live";
  const offline = connection === "offline";
  const connectionLabel = connection === "checking" ? "checking…" : live ? "live" : "no API";

  const closeNav = useCallback(() => setNavOpen(false), []);
  const toggleRail = useCallback(() => setRailCollapsed((v) => !v), []);

  const navigate = useCallback((next) => {
    setScreen(next);
    setNavOpen(false);
  }, []);

  const openMatch = useCallback((url) => {
    // The timestamp is load-bearing: MatchPage's effect keys on object identity, so a
    // plain URL string would fail to re-open the same row twice.
    setHandoff({ url, at: Date.now() });
    setScreen("match");
  }, []);

  const shared = { baseUrl, live, onChanged: changed, revision };
  const [title, blurb] = SCREENS[screen];

  return (
    <div className="min-h-screen bg-background text-foreground">
      <Sidebar
        screen={screen}
        onNavigate={navigate}
        open={navOpen}
        onClose={closeNav}
        collapsed={railCollapsed}
        onToggleCollapse={toggleRail}
        baseUrl={baseUrl}
        onBaseUrl={setBaseUrl}
        connectionLabel={connectionLabel}
        offline={offline}
        live={live}
      />

      {/* The rail is `fixed`, not in flow, so this margin is what reserves its 16rem —
          collapsing the rail collapses this margin with it. min-w-0 — see the note at
          the top of this file. */}
      <div
        className={`min-w-0 flex flex-col transition-[margin] duration-200 motion-reduce:transition-none ${
          railCollapsed ? "md:ml-0" : "md:ml-64"
        }`}
      >
        {/* Only below md, where the rail is off-canvas. Above it the rail holds
            everything this bar would, so there is no desktop top bar at all. */}
        <div className="md:hidden sticky top-0 z-20 flex items-center gap-3 h-13 px-4 bg-card border-b border-border">
          <button
            type="button"
            onClick={() => setNavOpen(true)}
            aria-label="Open navigation"
            aria-expanded={navOpen}
            className="w-8 h-8 -ml-1.5 grid place-items-center rounded-md p-0 cursor-pointer text-muted-foreground hover:bg-muted hover:text-foreground transition-colors"
          >
            <Icon name="menu" className="w-5 h-5" />
          </button>
          <span className="flex items-center gap-2 font-bold tracking-tight whitespace-nowrap min-w-0">
            <span
              className="grid place-items-center rounded-md px-2 py-1 text-[11px] font-bold text-primary-foreground shrink-0"
              style={{
                background: "linear-gradient(135deg, var(--primary) 0%, var(--ring) 100%)",
              }}
            >
              AG
            </span>
            <span className="text-sm truncate">Visit Verification</span>
          </span>
          <span
            className={`ml-auto shrink-0 inline-flex items-center h-[22px] px-2 rounded-sm text-[10px] font-medium tracking-wide whitespace-nowrap ${
              offline ? "bg-destructive/10 text-destructive" : "bg-muted text-muted-foreground"
            }`}
          >
            {connectionLabel}
          </span>
        </div>

        {/* 32/36, which is the panel's page inset, and a 28px rhythm between the
            heading and whatever the screen puts under it. */}
        <main className="flex-1 min-w-0 w-full py-8 px-5 sm:px-9 flex flex-col gap-7">
          <PageHeading
            title={title}
            aside={<StatusPill live={live} offline={offline} label={connectionLabel} />}
          >
            {blurb}
          </PageHeading>

          {screen === "check" && (
            <IngestCheckPage {...shared} onCheckRun={setCheckRun} onOpenMatch={openMatch} />
          )}
          {screen === "fraud" && (
            <FraudResultsPage {...shared} checkRun={checkRun} onOpenMatch={openMatch} />
          )}
          {screen === "match" && <MatchPage {...shared} handoff={handoff} />}
          {screen === "side" && <SideBySidePage {...shared} />}
          {screen === "verdict" && <VerdictPage {...shared} />}
          {screen === "watch" && <AutoWatchPage {...shared} />}
          {screen === "decoy" && <DecoyPage {...shared} />}
          {screen === "intake" && <IntakeLogPage {...shared} />}
          {screen === "corpus" && <CorpusPage {...shared} />}
        </main>

        <footer className="flex items-center justify-between flex-wrap gap-4 px-5 sm:px-9 py-4 bg-card border-t border-border">
          <span className="text-[11px] text-muted-foreground max-w-[90ch] text-pretty">
            Similarity is reported, not judged. This screen shows what the corpus holds that
            looks closest; the call on what that means is yours.
          </span>
          <span className="text-[11px] text-muted-foreground font-mono">{connectionLabel}</span>
        </footer>
      </div>
    </div>
  );
}
