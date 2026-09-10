import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";

import { useAbility } from "@/context/AbilityContext";
import { usePageBreadcrumbs } from "@/context/BreadcrumbContext";
import ForbiddenNotice from "@/shared/ui/ForbiddenNotice";

import AutoWatchPage from "./pages/AutoWatchPage.jsx";
import DecoyPage from "./pages/DecoyPage.jsx";
import HistoryPage from "./pages/HistoryPage.jsx";
import IntakeLogPage from "./pages/IntakeLogPage.jsx";
import PipelinePage from "./pages/PipelinePage.jsx";
import ReviewPage from "./pages/ReviewPage.jsx";
import RulesPage from "./pages/RulesPage.jsx";
import StageDetectionPage from "./pages/StageDetectionPage.jsx";
import VerdictPage from "./pages/VerdictPage.jsx";
import WorkflowPage from "./pages/WorkflowPage.jsx";
import { SubjectProvider } from "./components/Subject.jsx";
import { GhostButton, Notice, PageState, Segmented } from "./components/ui.jsx";
import { DEFAULT_BASE, getHealth, getStats } from "./api.js";
import { routeFor, screenFromLocation } from "./routes.js";

const REPORT_VIEWS = [
  { value: "pipeline", label: "Pipeline" },
  { value: "verdict", label: "Verdict" },
  { value: "review", label: "Head office" },
  { value: "stage", label: "Stage detection" },
  { value: "intake", label: "Turned away" },
];

const REPORT_SCREENS = new Set(REPORT_VIEWS.map((view) => view.value));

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
  review: ["Pipeline report", "Fraud findings and objections waiting for a head-office decision."],
  stage: ["Pipeline report", "Construction progress inferred from the photographs filed for each site."],
  intake: ["Pipeline report", "Photographs rejected before they were embedded or indexed."],
  watch: ["Auto watch", "New visit photographs compared and judged automatically as they are filed."],
  decoy: ["Decoy upload", "File a controlled visit photograph and follow it through the real pipeline."],
  history: ["History", "Everything one field employee or dealer filed, with verification coverage."],
  rules: ["Stage rules", "Review and publish the meaning of each construction stage without a deploy."],
};

function workflowSubject(location) {
  if (location.state?.subject) return location.state.subject;
  const match = location.pathname.match(/^\/fraud\/workflow\/([^/]+)$/);
  if (match) {
    const imageId = decodeURIComponent(match[1]);
    return { image_id: imageId, label: imageId };
  }
  const sourceUrl = new URLSearchParams(location.search).get("source_url");
  return sourceUrl ? { source_url: sourceUrl, label: sourceUrl } : null;
}

function StatusPill({ live, offline, label }) {
  const tone = offline
    ? "bg-destructive/10 text-destructive"
    : live
      ? "bg-emerald-50 text-emerald-600"
      : "bg-muted text-muted-foreground";
  const dot = offline ? "bg-destructive" : live ? "bg-emerald-500" : "bg-muted-foreground";
  return (
    <span className={"inline-flex h-7 items-center gap-2 rounded-full px-2.5 text-[11px] font-semibold whitespace-nowrap " + tone}>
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
  const inReport = REPORT_SCREENS.has(screen);
  const [title, blurb] = SCREEN_COPY[screen] || SCREEN_COPY.rules;
  const requireGrant = import.meta.env.VITE_REQUIRE_FRAUD_GRANT === "true";

  usePageBreadcrumbs(
    [{ label: "Fraud detection", to: "/fraud/rules" }, { label: title }],
    "fraud-" + screen,
  );

  const [connection, setConnection] = useState("checking");
  const [databases, setDatabases] = useState(null);
  const [probed, setProbed] = useState(false);
  const [reprobe, setReprobe] = useState(0);
  const [revision, setRevision] = useState(0);
  const previousLocation = useRef(location);
  previousLocation.current = location;

  const changed = useCallback(() => setRevision((value) => value + 1), []);

  useEffect(() => {
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      setConnection("checking");
      setProbed(false);
      getStats(DEFAULT_BASE, controller.signal)
        .then(() => {
          setConnection("live");
          return getHealth(DEFAULT_BASE, { deep: true }, controller.signal)
            .then((health) => setDatabases(health?.databases || null))
            .catch((error) => {
              if (error?.name !== "AbortError" && !controller.signal.aborted) setDatabases(null);
            })
            .finally(() => {
              if (!controller.signal.aborted) setProbed(true);
            });
        })
        .catch((error) => {
          if (error?.name === "AbortError" || controller.signal.aborted) return;
          setConnection("offline");
          setDatabases(null);
          setProbed(true);
        });
    }, 250);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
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
  const shared = {
    baseUrl: DEFAULT_BASE,
    live: connection === "live",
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
    <SubjectProvider baseUrl={DEFAULT_BASE} onNavigate={navigate}>
      <div className="flex min-w-0 flex-col gap-7">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
          <p className="max-w-4xl text-sm leading-6 text-slate-500">{blurb}</p>
          <div className="flex shrink-0 items-center gap-2">
            {(screen === "rules" || screen === "watch") && (
              <GhostButton onClick={() => navigate(screen === "rules" ? "watch" : "rules")}>
                {screen === "rules" ? "Auto watch →" : "← Stage rules"}
              </GhostButton>
            )}
            <StatusPill live={live} offline={offline} label={connectionLabel} />
          </div>
        </div>

        {inReport && (
          <div>
            <Segmented options={REPORT_VIEWS} value={screen} onChange={navigate} />
          </div>
        )}

        {offline ? (
          <PageState
            kind="offline"
            title="Nothing is answering"
            detail={"No reply from the fraud API at " + DEFAULT_BASE + ". Check that the FastAPI service is running."}
            action="Try again"
            onRetry={retry}
          />
        ) : !probed ? (
          <PageState
            kind="loading"
            title={live ? "Loading…" : "Connecting…"}
            detail={live ? "Checking the service databases." : "Checking the fraud API."}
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

            {screen === "workflow" && <WorkflowPage {...shared} onNavigate={navigate} subject={subject} />}
            {screen === "pipeline" && <PipelinePage {...shared} onNavigate={navigate} />}
            {screen === "verdict" && <VerdictPage {...shared} onNavigate={navigate} />}
            {screen === "review" && <ReviewPage {...shared} onNavigate={navigate} />}
            {screen === "stage" && (
              <StageDetectionPage {...shared} onNavigate={navigate} subject={location.state?.subject || null} />
            )}
            {screen === "intake" && <IntakeLogPage {...shared} onNavigate={navigate} />}
            {screen === "watch" && <AutoWatchPage {...shared} />}
            {screen === "decoy" && (
              <DecoyPage
                {...shared}
                returnTo={location.state?.returnTo || null}
                onReturn={goBackTo}
                onNavigate={navigate}
              />
            )}
            {screen === "rules" && <RulesPage {...shared} />}
            {screen === "history" && (
              <HistoryPage {...shared} onNavigate={navigate} subject={location.state?.subject || null} />
            )}
          </>
        )}
      </div>
    </SubjectProvider>
  );
}
