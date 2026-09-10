/**
 * The shell: the CRM admin panel's rail, thirteen screens, a footer.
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
import PipelinePage from "./pages/PipelinePage.jsx";
import ReviewPage from "./pages/ReviewPage.jsx";
import SideBySidePage from "./pages/SideBySidePage.jsx";
import StageDetectionPage from "./pages/StageDetectionPage.jsx";
import HistoryPage from "./pages/HistoryPage.jsx";
import { SubjectProvider } from "./components/Subject.jsx";
import RulesPage from "./pages/RulesPage.jsx";
import VerdictPage from "./pages/VerdictPage.jsx";
import WorkflowPage from "./pages/WorkflowPage.jsx";
import Sidebar, { Icon } from "./components/Sidebar.jsx";
import { GhostButton, Notice, PageHeading, PageState, Segmented } from "./components/ui.jsx";
import { DEFAULT_BASE, getHealth, getStats } from "./api.js";

const STORAGE_KEY = "vv.prefs";

/** Each screen's name and its one line. Held together so the thirteen read as one set. */
const SCREENS = {
  workflow: [
    "Workflow",
    "One photograph, end to end: valid upload check, fraud check, floor construction stage. Open one from Verdict, Stage detection, Turned away or Decoy upload to follow that photograph.",
  ],
  pipeline: [
    "Pipeline",
    "Where every photograph got to across all six gates: the funnel over the whole table, what is stuck, and what failed trying to move it on.",
  ],
  match: ["Match", "Nearest images already in the corpus, closest first."],
  side: ["Side by side", "Compare two photographs, with the full visit record underneath."],
  verdict: [
    "Verdict",
    "Flagged pairs — duplicate photo, unmoved site, unreadable image. Click a row for details.",
  ],
  review: [
    "Head office",
    "Gate 4 — fraud findings and objections waiting on a person, oldest first. Approve or uphold the flag, with a note; the photograph goes on to a floor reading, or it is closed.",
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
  stage: [
    "Stage detection",
    "How far along a site is, read from every photograph of it — the ladder, the mix across the corpus, and one account's sites.",
  ],
  check: ["Ingest check", "Check whether the corpus already holds a visit link, single or in bulk."],
  fraud: ["Fraud results", "Results from ingest checks: matches, near matches, no matches."],
  corpus: ["Corpus", "What the index holds, and what it cost to build."],
  history: [
    "History",
    "Everything one field employee or one dealer has filed, and how much of it this service has actually examined.",
  ],
  rules: [
    "Stage rules",
    "What each rung of the construction ladder means, in plain English — rewritten, reviewed and published without a deploy. The rung names are fixed; only their meaning is editable.",
  ],
};

/**
 * Whether the fraud API is answering, as the panel's status pill.
 *
 * Green here is not a third brand colour — it is the panel's own live indicator, and
 * it means one thing only: something is on the other end of the address in the rail.
 * A palette switch does not touch it, because "the server answered" is not a matter
 * of taste. Offline takes the destructive red for the same reason: it is a fault.
 */
/**
 * The five screens behind the one "Pipeline report" tab, in pipeline order.
 *
 * These are still SCREEN IDS, not a new kind of thing, and that is the whole
 * trick: the rail lost twelve entries and the state machine lost none, so every
 * `onNavigate("verdict")` already written inside a workflow modal still works
 * and now simply arrives with this tab open and that section selected. Merging
 * the tabs therefore needed no change to any of the five pages.
 */
const REPORT_VIEWS = [
  { value: "pipeline", label: "Pipeline" },
  { value: "verdict", label: "Verdict" },
  { value: "review", label: "Head office" },
  { value: "stage", label: "Stage detection" },
  { value: "intake", label: "Turned away" },
];
const REPORT_SCREENS = REPORT_VIEWS.map((view) => view.value);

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
  // Opens on the report rather than on a demo utility. `decoy` was the old
  // default and it is now reachable only from inside Workflow, so landing there
  // would have been landing somewhere the rail cannot get you back to.
  const [screen, setScreen] = useState("pipeline");
  const [baseUrl, setBaseUrl] = useState(saved.baseUrl || DEFAULT_BASE);
  const [connection, setConnection] = useState("checking");
  // Which database is unreachable, when one is. Null until asked. Only the
  // failure path asks: a deep probe opens a connection to each database, and
  // polling that every few seconds would be the heaviest thing running
  // against them.
  const [databases, setDatabases] = useState(null);
  // Whether that probe has come back yet — `databases` cannot say so on its own,
  // because a probe that FAILS also leaves it null. Without this the app renders
  // a screen the instant the shallow check passes, and a screen whose database is
  // down draws a full set of zeroes for as long as the deep probe takes.
  const [probed, setProbed] = useState(false);
  // What re-runs the probe below, bumped by the retry buttons on the fault
  // cards and by nothing else. It is deliberately NOT `revision`: that is the
  // signal every screen fires after a save, and `probed` now gates the screens
  // themselves — so re-probing on a save cleared the flag, swapped the whole
  // <main> for the loading card, and unmounted the screen that had just saved,
  // taking its filters, its paging and its results down with it.
  const [reprobe, setReprobe] = useState(0);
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
      setProbed(false);
      getStats(baseUrl, controller.signal)
        .then(() => {
          setConnection("live");
          // Asked once per successful connection, not on a clock: it says which
          // half is down so a screen can explain an empty list, and that answer
          // does not change between polls.
          getHealth(baseUrl, { deep: true }, controller.signal)
            .then((health) => setDatabases(health?.databases || null))
            .catch((exc) => {
              // A superseded probe must not wipe the answer the last good one
              // gave while its replacement is still in flight.
              if (exc?.name !== "AbortError" && !controller.signal.aborted) {
                setDatabases(null);
              }
            })
            // Marked done on BOTH paths. A probe that never answers must not
            // leave the app on the loading card for ever -- if it cannot say
            // which database is down, the screen goes on as before. Skipped when
            // this run was superseded: an abort settles in a microtask, i.e.
            // AFTER the next run's `setProbed(false)`, and would clear the
            // loading state of a check that is still in flight.
            .finally(() => {
              if (!controller.signal.aborted) setProbed(true);
            });
        })
        .catch((exc) => {
          // A cancelled request is not a dead server. `send` re-throws the
          // AbortError unchanged for exactly this (see the note in api.js), and
          // every page-level handler already guards on it — this one did not,
          // so superseding a probe painted the full-page "Nothing is answering"
          // card over a server that was answering every other request.
          if (exc?.name === "AbortError" || controller.signal.aborted) return;
          setConnection("offline");
          setDatabases(null);
          setProbed(true);
        });
    }, 350);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [baseUrl, reprobe]);

  // A save cannot change which databases are up, so it does not re-probe — it
  // re-asks only the cheap question the header pill draws, which is all
  // `revision` did here before the deep probe existed. `baseUrl` is deliberately
  // not a dependency: the debounced probe above owns it, and re-running this per
  // keystroke would be the un-debounced request that debounce exists to avoid.
  // Skipped at 0, because the probe above is already asking on first render.
  useEffect(() => {
    if (!revision) return undefined;
    const controller = new AbortController();
    getStats(baseUrl, controller.signal)
      .then(() => setConnection("live"))
      .catch((exc) => {
        if (exc?.name !== "AbortError" && !controller.signal.aborted) {
          setConnection("offline");
        }
      });
    return () => controller.abort();
  }, [revision]); // eslint-disable-line react-hooks/exhaustive-deps

  const live = connection === "live";
  const offline = connection === "offline";
  const connectionLabel = connection === "checking" ? "checking…" : live ? "live" : "no API";

  const closeNav = useCallback(() => setNavOpen(false), []);
  const toggleRail = useCallback(() => setRailCollapsed((v) => !v), []);

  // Where a screen should send the reviewer back to once it has done the thing
  // they left to do. The Workflow screen sends them to Decoy to file a photo and
  // wants them back to watch it go through; without this they file it and are
  // left on a list, which is not what they came for.
  const [returnTo, setReturnTo] = useState(null);

  // WHICH photograph the Workflow screen is about, when somebody picked one.
  //
  // The screen used to anchor itself to "the newest" of something -- the newest
  // decoy, or the newest watcher run -- and most of the bugs on it came from
  // that: which upload it was showing depended on what had happened since, so
  // the four steps could disagree with each other and with the row somebody had
  // just been looking at. Handing it a subject makes it a detail view of ONE
  // photograph, chosen deliberately, and the question "which upload is this
  // about" stops having a clever answer.
  //
  // Cleared by ordinary rail navigation, like `returnTo`: clicking Workflow in
  // the rail asks about the pipeline in general, not about whatever was last
  // opened somewhere else.
  const [subject, setSubject] = useState(null);

  const navigate = useCallback((next, options) => {
    setScreen(next);
    setNavOpen(false);
    // Only ever set deliberately. Ordinary rail navigation clears it, so a
    // return trip cannot outlive the errand that asked for one.
    setReturnTo(options?.returnTo || null);
    // `at` for the reason `handoff` carries one: the pages key on object
    // identity, so asking for the same photograph twice has to be two objects.
    setSubject(options?.subject ? { ...options.subject, at: Date.now() } : null);
  }, []);

  const goBackTo = useCallback((where) => {
    setReturnTo(null);
    setScreen(where);
    setNavOpen(false);
  }, []);

  const openMatch = useCallback((url) => {
    // The timestamp is load-bearing: MatchPage's effect keys on object identity, so a
    // plain URL string would fail to re-open the same row twice.
    setHandoff({ url, at: Date.now() });
    setScreen("match");
  }, []);

  const shared = { baseUrl, live, onChanged: changed, revision, databases };

  // Nothing loaded, and why. The RECORD half is held apart from the screens
  // because it replaces them: with nothing readable there is no list to head,
  // and a screen drawing its own filters over an empty table invites somebody
  // to fiddle with the filters.
  //
  // The CRM's visit table is NOT that, and blanking the app for it was wrong.
  // It is a separate remote box, this service only ever reads it, and most of
  // what the panel draws -- saved verdicts, turned-away checks, decoy uploads,
  // the corpus -- comes off the record database and loads perfectly without it.
  // The card shown for it said so itself ("Saved verdicts still load") while
  // standing in front of the screen that loads them. So it is a banner over the
  // screens now, not a wall in front of them: the same sentence, and the lists
  // it describes still there to read.
  const down = Object.entries(databases || {})
    .filter(([, one]) => one.state === "down")
    .map(([name]) => name);
  const recordDown = down.includes("record");
  const visitDown = down.includes("visit");
  const stageDown = down.includes("stage");
  // Only the probe: the screens are unmounted behind whichever fault card is
  // showing this button, so bumping `revision` for them would be a signal to
  // nobody — they refetch on mount when the probe lets them back.
  const retry = () => setReprobe((n) => n + 1);
  // `screen` can legitimately hold an id no tab names -- `workflow` arrives by
  // handoff from seven places, `decoy` from two buttons inside it -- so this
  // lookup must tolerate one. It used to be a bare destructure, and an id
  // missing from SCREENS threw "undefined is not iterable" and blanked the app,
  // there being no error boundary above it. WorkflowPage's "File a photo" button
  // reached exactly that through `returnTo: "decoyflow"`.
  const inReport = REPORT_SCREENS.includes(screen);
  const [screenTitle, screenBlurb] = SCREENS[screen] || [screen, ""];
  // The heading names the TAB and the blurb describes the SECTION, so the
  // segmented control is the only thing that has to say which of the five is
  // showing -- rather than a heading and a control both claiming to.
  const title = inReport ? "Pipeline report" : screenTitle;
  const blurb = screenBlurb;

  return (
    // Names, not numbers, wherever a dealer or a field employee appears -- and
    // one overlay for all of them. Wrapped at the top because the name cache and
    // the overlay have to outlive a screen change: following a name out of a
    // worklist and back must not re-ask the CRM for the same twenty names.
    <SubjectProvider baseUrl={baseUrl} onNavigate={navigate}>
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
            aside={
              <div className="flex items-center gap-2">
                {/* The watcher as one button on the Stage rules tab instead of a
                    rail entry of its own. It sits here and not in RulesPage
                    because RulesPage takes no `onNavigate` and now needs none:
                    the toggle is the shell's, so neither screen changed to be
                    merged with the other. */}
                {(screen === "rules" || screen === "watch") && (
                  <GhostButton
                    onClick={() => navigate(screen === "rules" ? "watch" : "rules")}
                    title={
                      screen === "rules"
                        ? "Every new visit photo, compared and judged as it is filed"
                        : "Back to what each rung of the ladder means"
                    }
                  >
                    {screen === "rules" ? "Auto watch →" : "← Stage rules"}
                  </GhostButton>
                )}
                <StatusPill live={live} offline={offline} label={connectionLabel} />
              </div>
            }
          >
            {blurb}
          </PageHeading>

          {offline ? (
            <PageState
              kind="offline"
              title="Nothing is answering"
              detail={`No reply from ${baseUrl}. The address is editable in the rail — check it, and that the API is running.`}
              action="Try again"
              onRetry={retry}
            />
          ) : !probed ? (
            <PageState
              kind="loading"
              title={live ? "Loading…" : "Connecting…"}
              detail={
                live
                  ? "Checking that both databases are reachable before drawing anything."
                  : "Asking the API whether it is there."
              }
            />
          ) : recordDown ? (
            <PageState
              kind="database"
              title="The record database is unreachable"
              detail="The service is up and still checks photos — it just cannot read or keep anything. Every list will be empty until the database is back."
              action="Check again"
              onRetry={retry}
            />
          ) : (
            <>
          {/* `navigate`, not a local piece of state: a jump in from a workflow
              modal sets `screen` directly, so if this control kept its own idea
              of the current section the two would disagree the moment somebody
              arrived that way. The wrapper is a plain div because `main` is a
              flex column -- without it the inline-flex track stretches to the
              full page width. */}
          {inReport && (
            <div>
              <Segmented options={REPORT_VIEWS} value={screen} onChange={navigate} />
            </div>
          )}
          {/* A flex item of `main`, so its own `gap-7` does the spacing. */}
          {visitDown && (
            <Notice tone="warn">
              The CRM's visit table cannot be read, so dealers, dates and locations
              are missing from the lists below. Saved verdicts still load.{" "}
              <button
                type="button"
                onClick={retry}
                className="underline underline-offset-2 hover:text-primary"
              >
                Check again
              </button>
            </Notice>
          )}
          {stageDown && screen === "stage" && (
            <Notice tone="warn">
              The stage detection database cannot be reached, so saved readings cannot be loaded.{" "}
              <button
                type="button"
                onClick={retry}
                className="underline underline-offset-2 hover:text-primary"
              >
                Check again
              </button>
            </Notice>
          )}
          {screen === "workflow" && (
            <WorkflowPage {...shared} onNavigate={navigate} subject={subject} />
          )}
          {screen === "check" && (
            <IngestCheckPage {...shared} onCheckRun={setCheckRun} onOpenMatch={openMatch} />
          )}
          {screen === "fraud" && (
            <FraudResultsPage {...shared} checkRun={checkRun} onOpenMatch={openMatch} />
          )}
          {screen === "match" && <MatchPage {...shared} handoff={handoff} />}
          {screen === "side" && <SideBySidePage {...shared} />}
          {screen === "verdict" && <VerdictPage {...shared} onNavigate={navigate} />}
          {screen === "review" && <ReviewPage {...shared} onNavigate={navigate} />}
          {screen === "pipeline" && <PipelinePage {...shared} onNavigate={navigate} />}
          {screen === "watch" && <AutoWatchPage {...shared} />}
          {screen === "decoy" && (
            <DecoyPage
              {...shared}
              returnTo={returnTo}
              onReturn={goBackTo}
              onNavigate={navigate}
            />
          )}
          {screen === "intake" && <IntakeLogPage {...shared} onNavigate={navigate} />}
          {screen === "stage" && (
            <StageDetectionPage {...shared} onNavigate={navigate} subject={subject} />
          )}
          {screen === "corpus" && <CorpusPage {...shared} />}
          {screen === "rules" && <RulesPage {...shared} />}
          {screen === "history" && (
            <HistoryPage {...shared} onNavigate={navigate} subject={subject} />
          )}
            </>
          )}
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
    </SubjectProvider>
  );
}
