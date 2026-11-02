import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";

import { useAbility } from "@/context/AbilityContext";
import { usePageBreadcrumbs } from "@/context/BreadcrumbContext";
import ForbiddenNotice from "@/shared/ui/ForbiddenNotice";

import DealerRunPage from "./pages/DealerRunPage.jsx";
import DecoyPage from "./pages/DecoyPage.jsx";
import HistoryPage from "./pages/HistoryPage.jsx";
import IntakeLogPage from "./pages/IntakeLogPage.jsx";
import PipelinePage from "./pages/PipelinePage.jsx";
import RulesPage from "./pages/RulesPage.jsx";
import StageDetectionPage from "./pages/StageDetectionPage.jsx";
import VerdictPage from "./pages/VerdictPage.jsx";
import WorkflowPage from "./pages/WorkflowPage.jsx";
import { SubjectProvider } from "./components/Subject.jsx";
import { EvidenceImageProvider } from "./components/EvidenceImage.jsx";
import ScreenBoundary from "./components/ScreenBoundary.jsx";
import { Notice, PageState, Segmented } from "./components/ui.jsx";
import { DEFAULT_BASE, getHealth, getStats } from "./api.js";
import { canonicalLocation, historySubject, routeFor, safeDecode, screenFromLocation } from "./routes.js";

/**
 * Detection's two halves, in the order they happen to a photograph, and the one
 * toggle this module still draws.
 *
 * They are one nav entry because they are read together: a pair that was
 * flagged and a photograph that never got as far as being compared are two
 * outcomes of the same intake, and which one a photograph reached is not a
 * reason to look in two places for it.
 */
const DETECTION_VIEWS = [
  { value: "verdict", label: "Flagged pairs" },
  { value: "intake", label: "Turned away" },
  // The refusals an employee objected to, whatever head office made of them.
  { value: "challenged", label: "Challenged" },
];

const DETECTION_SCREENS = new Set(DETECTION_VIEWS.map((view) => view.value));

const SCREEN_COPY = {
  workflow: [
    "Workflow",
    "One photograph, end to end: intake, fraud review and floor construction stage.",
  ],
  pipeline: [
    "Pipeline report",
    "Where every photograph reached across the verification gates, including stuck and failed work.",
  ],
  verdict: ["Pipeline report", "Flagged pairs, duplicate photos, unmoved sites and unreadable images."],
  stage: ["Pipeline report", "Construction progress inferred from the photographs filed for each site."],
  intake: ["Pipeline report", "Photographs rejected before they were embedded or indexed."],
  challenged: ["Pipeline report", "Refused photographs an employee objected to, and what head office made of them."],
  decoy: ["Decoy upload", "File a controlled visit photograph and follow it through the real pipeline."],
  dealer: ["Dealer run", "Every visit of one dealer since 1 April, through the real queues."],
  history: ["History", "Everything one field employee or dealer filed, with verification coverage."],
  rules: ["Stage rules", "Review and publish the meaning of each construction stage without a deploy."],
};

export function workflowSubject(location) {
  if (location.state?.subject) return location.state.subject;
  const match = location.pathname.match(/^\/workflow\/([^/]+)$/);
  if (match) {
    const imageId = safeDecode(match[1]);
    // A broken escape names no image.
    if (imageId !== null) return { image_id: imageId, label: imageId };
  }
  const sourceUrl = new URLSearchParams(location.search).get("source_url");
  return sourceUrl ? { source_url: sourceUrl, label: sourceUrl } : null;
}

function StatusPill({ live, offline, label }) {
  const tone = offline
    ? "border-rose-200 bg-rose-50 text-rose-700"
    : live
      ? "border-emerald-200 bg-emerald-50 text-emerald-700"
      : "border-slate-200 bg-slate-100 text-slate-500";
  const dot = offline ? "bg-destructive" : live ? "bg-emerald-500" : "bg-muted-foreground";
  return (
    <span className={"inline-flex h-6 shrink-0 items-center gap-1.5 rounded-full border px-2.5 text-[11px] font-semibold whitespace-nowrap " + tone}>
      <span className={"h-1.5 w-1.5 rounded-full " + dot} />
      {live ? "Fraud API live" : "Fraud API " + label}
    </span>
  );
}

export default function FraudModule() {
  const location = useLocation();
  const routerNavigate = useNavigate();
  const { can, ready: abilityReady } = useAbility();
  const screen = screenFromLocation(location.pathname);
  const inDetection = DETECTION_SCREENS.has(screen);
  const [title, blurb] = SCREEN_COPY[screen] || SCREEN_COPY.rules;
  const requireGrant = import.meta.env.VITE_REQUIRE_FRAUD_GRANT === "true";

  usePageBreadcrumbs(
    [{ label: "Fraud detection", to: routeFor("rules") }, { label: title }],
    "fraud-" + screen,
  );

  const [connection, setConnection] = useState("checking");
  const [databases, setDatabases] = useState(null);
  const [reprobe, setReprobe] = useState(0);
  const [revision, setRevision] = useState(0);
  const previousLocation = useRef(location);
  previousLocation.current = location;

  const changed = useCallback(() => setRevision((value) => value + 1), []);

  // Both checks at once, and nothing waits on them: the screen below renders
  // straight away and fetches its own data. They only decide whether to swap it
  // for the "nothing is answering" or "database unreachable" card. This used to
  // wait 250 ms, then ask /stats, then /health, and show the screen only after
  // both -- three steps in a row before a page could even start loading.
  useEffect(() => {
    const controller = new AbortController();
    const aborted = (error) => error?.name === "AbortError" || controller.signal.aborted;
    setConnection("checking");
    getStats(DEFAULT_BASE, controller.signal)
      .then(() => setConnection("live"))
      .catch((error) => {
        if (!aborted(error)) setConnection("offline");
      });
    getHealth(DEFAULT_BASE, { deep: true }, controller.signal)
      .then((result) => setDatabases(result?.databases || null))
      .catch((error) => {
        if (!aborted(error)) setDatabases(null);
      });
    return () => controller.abort();
  }, [reprobe]);

  useEffect(() => {
    if (!revision) return undefined;
    const controller = new AbortController();
    getStats(DEFAULT_BASE, controller.signal)
      .then(() => setConnection("live"))
      .catch((error) => {
        if (error?.name !== "AbortError" && !controller.signal.aborted) setConnection("offline");
      });
    return () => controller.abort();
  }, [revision]);

  const navigate = useCallback(
    (next, options = {}) => {
      const subject = options.subject ? { ...options.subject, at: Date.now() } : null;
      const target = routeFor(next, { ...options, subject });
      const nextState = {
        subject,
        returnTo: options.returnTo || null,
        returnSubject: options.returnTo ? workflowSubject(previousLocation.current) : null,
      };
      if (next === "workflow" && !subject?.image_id && subject?.source_url) {
        routerNavigate(
          target + "?source_url=" + encodeURIComponent(subject.source_url),
          { state: nextState },
        );
        return;
      }
      routerNavigate(target, { state: nextState });
    },
    [routerNavigate],
  );

  const goBackTo = useCallback(
    (where) => {
      const subject = location.state?.returnSubject || null;
      routerNavigate(routeFor(where, { subject }), { state: { subject } });
    },
    [location.state, routerNavigate],
  );

  const subject = useMemo(() => workflowSubject(location), [location]);
  // History's person comes from its path, so Back and reloads keep them.
  const historyAsked = useMemo(
    () => historySubject(location.pathname, location.state),
    [location.pathname, location.state],
  );
  const shared = {
    baseUrl: DEFAULT_BASE,
    // Optimistic on purpose: a page starts fetching while the check is still
    // out, rather than after it. Only a check that FAILED holds the pages back.
    live: connection !== "offline",
    onChanged: changed,
    revision,
    databases,
  };

  const down = Object.entries(databases || {})
    .filter(([, database]) => database.state === "down")
    .map(([name]) => name);
  const recordDown = down.includes("record");
  const visitDown = down.includes("visit");
  const stageDown = down.includes("stage");
  const retry = () => setReprobe((value) => value + 1);
  const live = connection === "live";
  const offline = connection === "offline";
  const connectionLabel = connection === "checking" ? "checking…" : live ? "live" : "offline";

  if (requireGrant && abilityReady && !can("VIEW", "FRAUD")) {
    return <ForbiddenNotice message="You do not have permission to view fraud detection." />;
  }

  return (
    <EvidenceImageProvider baseUrl={DEFAULT_BASE}>
    <SubjectProvider baseUrl={DEFAULT_BASE} onNavigate={navigate}>
      <div className="flex min-w-0 flex-col gap-5">
        {/* The panel's page toolbar: one white strip with the screen's name, its
            one line, and the controls that belong to the whole screen. */}
        <div className="bg-white border border-slate-200/80 rounded-2xl px-4 py-2.5 shadow-xs flex flex-wrap items-center gap-x-3 gap-y-2">
          <h1 className="m-0 text-sm font-bold text-slate-800 whitespace-nowrap">{title}</h1>
          <p className="m-0 min-w-0 flex-1 basis-64 text-xs text-slate-400 font-medium">{blurb}</p>
          {/* Only Detection's own two halves. Pipeline, Detection and Stage
              detection are siblings in the console's nav and were drawn a second
              time here as a row of tabs -- one list of the same three places, in
              two styles, in two corners of the screen. */}
          {inDetection && (
            <Segmented options={DETECTION_VIEWS} value={screen} onChange={navigate} />
          )}
          <StatusPill live={live} offline={offline} label={connectionLabel} />
        </div>

        {offline ? (
          <PageState
            kind="offline"
            title="Nothing is answering"
            detail={"No reply from the fraud API at " + DEFAULT_BASE + ". Check that the FastAPI service is running."}
            action="Try again"
            onRetry={retry}
          />
        ) : recordDown ? (
          <PageState
            kind="database"
            title="The record database is unreachable"
            detail="The service is up, but verification records cannot be read or saved until the database returns."
            action="Check again"
            onRetry={retry}
          />
        ) : (
          <>
            {visitDown && (
              <Notice tone="warn">
                The CRM visit table cannot be read, so dealer, date and location details may be missing. Saved verdicts remain available.{" "}
                <button type="button" onClick={retry} className="underline underline-offset-2 hover:text-primary">
                  Check again
                </button>
              </Notice>
            )}
            {stageDown && screen === "stage" && (
              <Notice tone="warn">
                Stage readings cannot be loaded while the stage database is unavailable.{" "}
                <button type="button" onClick={retry} className="underline underline-offset-2 hover:text-primary">
                  Check again
                </button>
              </Notice>
            )}

            <ScreenBoundary resetKey={location.pathname + location.search}>
              {screen === "workflow" && <WorkflowPage {...shared} onNavigate={navigate} subject={subject} />}
              {screen === "pipeline" && <PipelinePage {...shared} onNavigate={navigate} />}
              {screen === "verdict" && <VerdictPage {...shared} onNavigate={navigate} />}
              {screen === "stage" && (
                <StageDetectionPage {...shared} onNavigate={navigate} />
              )}
              {screen === "intake" && <IntakeLogPage {...shared} onNavigate={navigate} />}
              {screen === "challenged" && <IntakeLogPage {...shared} onNavigate={navigate} challengedOnly />}
              {screen === "decoy" && (
                <DecoyPage
                  {...shared}
                  returnTo={location.state?.returnTo || null}
                  onReturn={goBackTo}
                  onNavigate={navigate}
                />
              )}
              {screen === "dealer" && <DealerRunPage {...shared} onNavigate={navigate} />}
              {screen === "rules" && <RulesPage {...shared} />}
              {screen === "history" && (
                <HistoryPage {...shared} onNavigate={navigate} subject={historyAsked} />
              )}
            </ScreenBoundary>
          </>
        )}
      </div>
    </SubjectProvider>
    </EvidenceImageProvider>
  );
}

export function ModuleRoute() {
  const location = useLocation();
  const target = canonicalLocation(location);
  return target ? <Navigate to={target} replace state={location.state} /> : <FraudModule />;
}
