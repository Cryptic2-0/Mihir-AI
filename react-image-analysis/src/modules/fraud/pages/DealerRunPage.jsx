/**
 * Dealer run: every visit of one dealer since the date floor, through the real queues.
 *
 * For demos and testing on stage. Name a dealer, see how many of its visits have
 * run, are waiting, or are left, and what the rest would cost; one press queues
 * them on the same intake, verdict and stage queues the feeder uses. The page then
 * follows them, re-reading every few seconds while any is in the line.
 *
 * A field employee's visits run the same way, whichever IHB they were for.
 * Found with the same search History uses -- by name or number, IHB or employee.
 *
 * Whose run is in the URL (`/dealer-run/<id>`, `/dealer-run/user/<emp_id>`), so a
 * demo can be shared as a link.
 * See app/core/dealer_run.py for what counts as checked and what a run costs.
 */
import { useCallback, useEffect, useState } from "react";
import { useLocation } from "react-router-dom";

import {
  Badge,
  GhostButton,
  Notice,
  PrimaryButton,
  SearchInput,
  Section,
  Segmented,
  Spinner,
  Stat,
  StatRow,
  Toggle,
  fieldClass,
} from "../components/ui.jsx";
import { findDealersForHistory, findFieldUsers, getDealerRun, queueDealerRun } from "../api.js";
import { estimateLine, isRunning, outcomeRows, runSubjectFromPath } from "../lib/dealerRun.js";

/** How often to re-read while the dealer's visits are in the line. */
const POLL_MS = 5000;
const STEPS = ["intake", "verdict", "stage"];
const STATES = ["waiting", "running", "done", "failed"];

// What one press queues at most (`MAX_VISITS` in app/core/dealer_run.py).
const MAX_PRESS = 500;

function plural(count, word) {
  return `${count} ${word}${count === 1 ? "" : "s"}`;
}

export default function DealerRunPage({ baseUrl, live, onNavigate }) {
  const location = useLocation();
  const { kind: runKind, id: dealerId } = runSubjectFromPath(location.pathname);
  // The search box: whose kind it looks for, what was typed, and what matched.
  const [kind, setKind] = useState(runKind);
  const [term, setTerm] = useState("");
  const [options, setOptions] = useState([]);
  const [searching, setSearching] = useState(false);
  const [overview, setOverview] = useState(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [loading, setLoading] = useState(false);
  const [queuing, setQueuing] = useState(false);
  const [includeChecked, setIncludeChecked] = useState(false);
  // A date window's two ends, as the date inputs hold them.
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");

  const load = useCallback(
    async (id, signal) => {
      if (!id) {
        setOverview(null);
        return;
      }
      setLoading(true);
      try {
        setOverview(await getDealerRun(baseUrl, id, signal, runKind));
        setError("");
      } catch (exc) {
        if (exc.name !== "AbortError") setError(exc.message);
      } finally {
        setLoading(false);
      }
    },
    [baseUrl, runKind],
  );

  // Search as you type, the History screen's way: names or numbers, our own copy
  // of who has filed, after a short pause.
  useEffect(() => {
    const text = term.trim();
    if (!live || text.length < 2) {
      setOptions([]);
      return undefined;
    }
    const controller = new AbortController();
    const timer = setTimeout(() => {
      setSearching(true);
      const ask = kind === "user" ? findFieldUsers : findDealersForHistory;
      ask(baseUrl, text, 25, controller.signal)
        .then((body) => setOptions(body.users || []))
        .catch((exc) => {
          if (exc.name !== "AbortError") setError(exc.message);
        })
        .finally(() => {
          if (!controller.signal.aborted) setSearching(false);
        });
    }, 350);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [baseUrl, live, term, kind]);

  const choose = (option) => {
    const id = String(kind === "user" ? option.emp_id : option.code || option.emp_id);
    setTerm("");
    setOptions([]);
    onNavigate("dealer", { dealerId: id, kind });
  };

  // Whoever is in the URL is whoever is shown.
  useEffect(() => {
    setKind(runKind);
    if (runKind === "dates") {
      const [first, last] = String(dealerId || "").split("..");
      setFrom(first || "");
      setTo(last || "");
    }
    setNotice("");
    const controller = new AbortController();
    load(dealerId, controller.signal);
    return () => controller.abort();
  }, [dealerId, runKind, load]);

  // While any of its visits is waiting or running, read again.
  useEffect(() => {
    if (!dealerId || !live || !isRunning(overview)) return undefined;
    const timer = setTimeout(() => load(dealerId), POLL_MS);
    return () => clearTimeout(timer);
  }, [dealerId, live, overview, load]);

  const toRun = overview
    ? includeChecked
      ? overview.visits - overview.pending
      : overview.to_queue
    : 0;

  const run = async () => {
    setQueuing(true);
    setError("");
    setNotice("");
    try {
      const body = await queueDealerRun(baseUrl, dealerId, { includeChecked, kind: runKind });
      setOverview(body.overview);
      setNotice(
        body.queued
          ? `Queued ${plural(body.queued, "visit")}. They run on stage's own queues, one photo at a ` +
              "time per queue, and this page follows them."
          : "Nothing was queued: every visit has already run or is waiting.",
      );
    } catch (exc) {
      setError(exc.message);
    } finally {
      setQueuing(false);
    }
  };

  const steps = overview?.steps || {};

  return (
    <div className="flex flex-col gap-5">
      <Section title="Whose visits">
        <div className="flex flex-col gap-3">
          <div className="flex items-center gap-3 flex-wrap">
            <Segmented
              value={kind}
              onChange={(next) => {
                setKind(next);
                setTerm("");
                setOptions([]);
              }}
              options={[
                { value: "dealer", label: "IHB" },
                { value: "user", label: "Field employee" },
                { value: "dates", label: "Between dates" },
              ]}
            />
            {kind === "dates" ? (
              <>
                <span className="text-xs text-muted-foreground">From</span>
                <input
                  type="date"
                  aria-label="From"
                  value={from}
                  min="2026-04-01"
                  onChange={(event) => setFrom(event.target.value)}
                  className={`${fieldClass} !w-40`}
                />
                <span className="text-xs text-muted-foreground">To</span>
                <input
                  type="date"
                  aria-label="To"
                  value={to}
                  min={from || "2026-04-01"}
                  onChange={(event) => setTo(event.target.value)}
                  className={`${fieldClass} !w-40`}
                />
                <GhostButton
                  onClick={() => onNavigate("dealer", { dealerId: `${from}..${to}`, kind: "dates" })}
                  disabled={!from || !to || from > to}
                >
                  Show visits
                </GhostButton>
              </>
            ) : (
              <SearchInput
                value={term}
                onChange={setTerm}
                placeholder={kind === "user" ? "name or employee id" : "IHB name or number"}
                className="w-60"
              />
            )}
            {(searching || loading) && <Spinner />}
          </div>
          {options.length > 0 && (
            <div className="flex flex-col divide-y divide-divider border-y border-divider">
              {options.map((one) => (
                <button
                  key={`${one.emp_id}-${one.code || ""}`}
                  type="button"
                  onClick={() => choose(one)}
                  className="py-2.5 px-1 flex items-center justify-between gap-3 text-left hover:bg-muted"
                >
                  <span className="text-xs font-semibold text-foreground truncate">{one.label}</span>
                  <span className="text-[11px] text-muted-foreground font-mono whitespace-nowrap">
                    {kind === "user" ? one.emp_id : one.code}
                  </span>
                </button>
              ))}
            </div>
          )}
          {term.trim().length >= 2 && !searching && options.length === 0 && (
            <span className="text-[11px] text-muted-foreground">
              Nobody this service has seen matches “{term.trim()}”.
            </span>
          )}
        </div>
        <p className="m-0 text-xs text-muted-foreground">
          Every visit of the IHB -- or every visit the field employee filed, whichever IHB it was
          for -- filed on or after 1 April with a photo runs through the same intake, verdict and
          stage queues as a visit the feeder finds. Between dates runs every IHB visit filed in the
          range, up to {MAX_PRESS} a press -- press again to carry on. Each queue's switch and daily
          cap apply, so a run never spends past them.
        </p>
      </Section>

      <Notice>{error}</Notice>
      <Notice tone="flag">{notice}</Notice>

      {overview && overview.visits === 0 && (
        <Notice tone="warn">
          {runKind === "dates"
            ? `No IHB visit with a photo was filed between ${overview.dealer_id.replace("..", " and ")}.`
            : `${runKind === "user" ? "Employee" : "IHB"} ${overview.dealer_id} has no visit with a photo filed on or after 1 April.`}
        </Notice>
      )}

      {overview && overview.visits > 0 && (
        <>
          <Section
            title={
              runKind === "dates" && overview.dealer_name
                ? overview.dealer_name
                : overview.dealer_name
                ? `${overview.dealer_name} · ${overview.dealer_id}`
                : `${runKind === "user" ? "Employee" : "IHB"} ${overview.dealer_id}`
            }
            aside={
              <span className="text-xs text-muted-foreground">
                {overview.first_date} to {overview.last_date}
              </span>
            }
          >
            <StatRow>
              <Stat label={runKind === "dates" ? "Visits in the range" : "Visits since 1 April"} value={overview.visits} />
              <Stat label="Already checked" value={overview.checked} />
              <Stat label="In the queue" value={overview.pending} />
              <Stat label="Left to run" value={overview.to_queue} />
              <Stat label={runKind === "dates" ? "Spent on these visits" : "Spent on this dealer"} value={`₹${overview.spent_inr}`} />
            </StatRow>
            <p className="m-0 text-sm">{estimateLine(overview)}</p>
            <Toggle
              label="Also re-run the visits already checked"
              note="Each one is paid for again. A visit already waiting is never queued twice."
              checked={includeChecked}
              onChange={setIncludeChecked}
            />
            <div className="max-w-xs">
              <PrimaryButton
                onClick={run}
                busy={queuing}
                disabled={!toRun || !live}
                title={live ? undefined : "The fraud API is not answering"}
              >
                {!toRun
                  ? "Nothing to queue"
                  : toRun > (overview.limit || MAX_PRESS)
                    ? `Queue the first ${plural(overview.limit || MAX_PRESS, "visit")} of ${toRun}`
                    : `Queue ${plural(toRun, "visit")}`}
              </PrimaryButton>
            </div>
          </Section>

          <Section
            title="Progress"
            aside={
              isRunning(overview) ? (
                <span className="text-xs text-muted-foreground">Updating every 5 seconds</span>
              ) : null
            }
          >
            <div className="overflow-x-auto">
              <table className="w-full text-sm border-collapse">
                <thead>
                  <tr className="text-left text-xs text-muted-foreground">
                    <th className="py-1.5 pr-4 font-medium">Queue</th>
                    {STATES.map((state) => (
                      <th key={state} className="py-1.5 pr-4 font-medium capitalize">
                        {state}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {STEPS.map((step) => (
                    <tr key={step} className="border-t border-divider">
                      <td className="py-1.5 pr-4 capitalize">{step}</td>
                      {STATES.map((state) => (
                        <td key={state} className="py-1.5 pr-4 tabular-nums">
                          {steps[step]?.[state] || 0}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="flex flex-wrap gap-2">
              {outcomeRows(overview).map(([word, count]) => (
                <Badge key={word} word={word}>
                  {word.replace(/_/g, " ")} · {count}
                </Badge>
              ))}
            </div>
          </Section>

          <Section title={`Visits (${overview.visits})`} bodyless>
            <div className="overflow-x-auto">
              <table className="w-full text-sm border-collapse">
                <thead>
                  <tr className="text-left text-xs text-muted-foreground">
                    <th className="px-5 py-2 font-medium">Visit date</th>
                    <th className="px-2 py-2 font-medium">Visit</th>
                    <th className="px-2 py-2 font-medium">Where it stands</th>
                    <th className="px-2 py-2 font-medium">Flag</th>
                    <th className="px-5 py-2" />
                  </tr>
                </thead>
                <tbody>
                  {overview.rows.map((row) => (
                    <tr key={row.subject} className="border-t border-divider">
                      <td className="px-5 py-2 tabular-nums">{row.visit_date}</td>
                      <td className="px-2 py-2 tabular-nums text-muted-foreground">{row.dh_id}</td>
                      <td className="px-2 py-2">
                        <Badge word={row.status}>{row.status.replace(/_/g, " ")}</Badge>
                      </td>
                      <td className="px-2 py-2">{row.flag ? <Badge word={row.flag} /> : null}</td>
                      <td className="px-5 py-2 text-right">
                        {row.image_id && (
                          <GhostButton
                            size="sm"
                            title="Follow this visit's photograph through the pipeline"
                            onClick={() =>
                              onNavigate("workflow", {
                                subject: { image_id: row.image_id, label: `Visit ${row.dh_id}` },
                              })
                            }
                          >
                            Open
                          </GhostButton>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Section>
        </>
      )}
    </div>
  );
}
