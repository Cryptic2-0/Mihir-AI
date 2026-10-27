/**
 * Dealer run: every visit of one dealer since the date floor, through the real queues.
 *
 * For demos and testing on stage. Name a dealer, see how many of its visits have
 * run, are waiting, or are left, and what the rest would cost; one press queues
 * them on the same intake, verdict and stage queues the feeder uses. The page then
 * follows them, re-reading every few seconds while any is in the line.
 *
 * The dealer is in the URL (`/dealer-run/<id>`), so a demo can be shared as a link.
 * See app/core/dealer_run.py for what counts as checked and what a run costs.
 */
import { useCallback, useEffect, useState } from "react";
import { useLocation } from "react-router-dom";

import {
  Badge,
  Btn,
  Field,
  GhostButton,
  Notice,
  PrimaryButton,
  Section,
  Stat,
  StatRow,
  Toggle,
  fieldClass,
} from "../components/ui.jsx";
import { getDealerRun, queueDealerRun } from "../api.js";
import { dealerIdFromPath, estimateLine, isRunning, outcomeRows } from "../lib/dealerRun.js";

/** How often to re-read while the dealer's visits are in the line. */
const POLL_MS = 5000;
const STEPS = ["intake", "verdict", "stage"];
const STATES = ["waiting", "running", "done", "failed"];

function plural(count, word) {
  return `${count} ${word}${count === 1 ? "" : "s"}`;
}

export default function DealerRunPage({ baseUrl, live, onNavigate }) {
  const location = useLocation();
  const dealerId = dealerIdFromPath(location.pathname);
  const [input, setInput] = useState(dealerId);
  const [overview, setOverview] = useState(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [loading, setLoading] = useState(false);
  const [queuing, setQueuing] = useState(false);
  const [includeChecked, setIncludeChecked] = useState(false);

  const load = useCallback(
    async (id, signal) => {
      if (!id) {
        setOverview(null);
        return;
      }
      setLoading(true);
      try {
        setOverview(await getDealerRun(baseUrl, id, signal));
        setError("");
      } catch (exc) {
        if (exc.name !== "AbortError") setError(exc.message);
      } finally {
        setLoading(false);
      }
    },
    [baseUrl],
  );

  // The dealer in the URL is the dealer shown.
  useEffect(() => {
    setInput(dealerId);
    setNotice("");
    const controller = new AbortController();
    load(dealerId, controller.signal);
    return () => controller.abort();
  }, [dealerId, load]);

  // While any of its visits is waiting or running, read again.
  useEffect(() => {
    if (!dealerId || !live || !isRunning(overview)) return undefined;
    const timer = setTimeout(() => load(dealerId), POLL_MS);
    return () => clearTimeout(timer);
  }, [dealerId, live, overview, load]);

  const lookUp = (event) => {
    event.preventDefault();
    const id = input.trim();
    if (!id) return;
    if (id === dealerId) load(id);
    else onNavigate("dealer", { dealerId: id });
  };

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
      const body = await queueDealerRun(baseUrl, dealerId, { includeChecked });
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
      <Section title="Dealer">
        <form onSubmit={lookUp} className="flex items-end gap-3 flex-wrap">
          <Field label="Dealer number" hint="The CRM account id of the IHB dealer" className="w-72">
            <input
              className={fieldClass}
              value={input}
              onChange={(event) => setInput(event.target.value)}
              inputMode="numeric"
              placeholder="e.g. 233154296"
            />
          </Field>
          <Btn type="submit" busy={loading} disabled={!input.trim()}>
            Look up
          </Btn>
        </form>
        <p className="m-0 text-xs text-muted-foreground">
          Every visit of the dealer filed on or after 1 April with a photo runs through the same
          intake, verdict and stage queues as a visit the feeder finds. Each queue's switch and
          daily cap apply, so a run never spends past them.
        </p>
      </Section>

      <Notice>{error}</Notice>
      <Notice tone="flag">{notice}</Notice>

      {overview && overview.visits === 0 && (
        <Notice tone="warn">
          Dealer {overview.dealer_id} has no visit with a photo filed on or after 1 April.
        </Notice>
      )}

      {overview && overview.visits > 0 && (
        <>
          <Section
            title={
              overview.dealer_name
                ? `${overview.dealer_name} · ${overview.dealer_id}`
                : `Dealer ${overview.dealer_id}`
            }
            aside={
              <span className="text-xs text-muted-foreground">
                {overview.first_date} to {overview.last_date}
              </span>
            }
          >
            <StatRow>
              <Stat label="Visits since 1 April" value={overview.visits} />
              <Stat label="Already checked" value={overview.checked} />
              <Stat label="In the queue" value={overview.pending} />
              <Stat label="Left to run" value={overview.to_queue} />
              <Stat label="Spent on this dealer" value={`₹${overview.spent_inr}`} />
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
                {toRun ? `Queue ${plural(toRun, "visit")}` : "Nothing to queue"}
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
