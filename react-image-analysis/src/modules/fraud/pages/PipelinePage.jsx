/**
 * Pipeline -- the funnel, and what is stuck in it.
 *
 * Six gates, one row per photograph, updated in place as it moves:
 *
 *   gate 0  the free local look at the bytes    -> `rejected_local`
 *   gate 1  embed and describe, $0.002828       -> `described`
 *   gate 2  the door, $0.000776                 -> `held`, `released`, `queued_fraud`
 *   gate 3  the fraud check                     -> `in_review` or on to gate 5
 *   gate 4  head office                         -> `cleared` or `closed`
 *   gate 5  the per-floor stage reading         -> `staged`
 *
 * **The counts are the point of this screen and the table is the detail under
 * them.** They are computed in one statement over the WHOLE table and never over
 * the page, so no filter and no small limit can make a stall look like an empty
 * pipeline, and read as a shape rather than as nine figures they say which gate
 * has stopped working: `described` piling up is the door not being asked, and
 * gate 1 has already paid $0.002828 for every row in it; `queued_fraud` piling up
 * is the drainer not running, so start Auto watch; `in_review` piling up is
 * nobody working the head office queue, and every row in it is a photograph held
 * out of a floor reading; `held` piling up is either the door doing its job --
 * 56.6% of 875 live checks -- or refusing too much, and only the reason mix on
 * Turned away can tell those apart.
 *
 * **The order of the tiles comes off the response, not out of this file.** The
 * state vocabulary is defined once, in app/core/pipeline_record.py, as module
 * constants and a STATES tuple in pipeline order, and `counts` is keyed in that
 * order. A screen holding its own list is a funnel that quietly loses a column
 * the day the backend gains a state -- so this one iterates what it was sent, and
 * the only per-state thing written here is a tone and a one-line gloss, both of
 * which degrade to something sensible for a state this build has never seen.
 *
 * **A stuck filter, because "what is stuck" is the question this screen exists to
 * answer.** It is the one filter with teeth: it excludes the three terminal
 * states -- nothing at `rejected_local`, `closed` or `staged` is going anywhere --
 * switches the order to oldest first, and includes any row whose `entered_at`
 * could not be read at all, because a row no query can date is exactly what it is
 * for. `last_error` is surfaced as its own column rather than buried in an
 * overlay: it is what went wrong the last time something tried to move a row on,
 * and it is kept BESIDE the state rather than replacing it, because an error that
 * erased its own message is how a recurring failure hides.
 *
 * Nothing on this screen writes. Every gate marks its own row as it moves a
 * photograph on, and there is deliberately no route to set a state by hand: a
 * cursor somebody can type into is a cursor that stops meaning anything the first
 * time it is used to tidy a row up.
 */
import { useCallback, useEffect, useState } from "react";

import DataTable, { nextSort } from "../components/DataTable.jsx";
import { DealerName, ProjectName, UserName } from "../components/Subject.jsx";
import {
  Badge,
  DealerSearch,
  GhostButton,
  Notice,
  PageState,
  Pager,
  Section,
  Segmented,
  Spinner,
  Stat,
  StatRow,
} from "../components/ui.jsx";
import { getPipeline } from "../api.js";
import { EMPTY, count, humanize, shortUrl } from "../lib/format.js";

const PAGE = 50;

// How long a row has to have been sitting still to count as stuck. Four windows
// rather than a number to type: the question is "since when", and the answers
// worth having are a quarter of an hour, an hour, a shift and a day. The API
// takes seconds and floors the window at one, so none of these can ask for rows
// older than the future.
const WINDOWS = [
  { value: "", label: "Any age" },
  { value: "900", label: "Stuck 15 min" },
  { value: "3600", label: "Stuck 1 h" },
  { value: "86400", label: "Stuck 1 day" },
];

/**
 * What each state means, and how much weight to draw it with.
 *
 * The tones are the ones this app already has and the argument for each is the
 * one `badgeClass` makes: SOLID is the fact worth finding on a list, OUTLINE the
 * ordinary outcome, NEUTRAL work in hand or work finished, and the red is a
 * genuine fault.
 *
 *   * `held` and `in_review` take the solid fill. They are the two states where
 *     something is waiting on a PERSON, which is the only kind of stall this
 *     service cannot clear by itself.
 *   * `described`, `queued_fraud`, `released` and `cleared` are outlined: a
 *     photograph in flight through a gate is the ordinary case.
 *   * `rejected_local`, `closed` and `staged` are neutral. All three are
 *     finished, and `TERMINAL_STATES` says so in the backend -- nothing is going
 *     to happen to them and nothing needs to.
 *
 * The red is deliberately not spent on any state. `closed` is a photograph head
 * office refused and `rejected_local` is bytes that were not an image; neither is
 * a breakage, and the destructive colour is kept for `last_error`, which is one.
 *
 * A state missing from this map draws with the neutral badge and no gloss, which
 * is what a state added to the backend and not yet to this file should look like:
 * present, counted, and unexplained -- never absent.
 */
const STATES = {
  rejected_local: {
    tone: "none",
    note: "gate 0 — the bytes were not an image. Free; nothing was embedded.",
  },
  described: {
    tone: "checked",
    note: "gate 1 done, $0.002828 spent. Piling up means the door is not being asked.",
  },
  held: {
    tone: "flagged",
    note: "the door refused it. Waiting for a reupload or an objection.",
  },
  released: {
    tone: "clear",
    note: "objected through. Bound for head office whatever the fraud check says.",
  },
  queued_fraud: {
    tone: "clear",
    note: "accepted, waiting for the drainer. Piling up means the worker is not running.",
  },
  in_review: {
    tone: "flagged",
    note: "on the head office queue. Held out of a floor reading until a person rules.",
  },
  cleared: {
    tone: "checked",
    note: "through, and eligible for a stage reading.",
  },
  closed: {
    tone: "none",
    note: "gate 4 upheld the flag. End of the line.",
  },
  staged: {
    tone: "none",
    note: "gate 5 — a floor reading exists for it.",
  },
};

/**
 * A time in a state, worded at the scale somebody acts on. EMPTY where unknown.
 *
 * **Null is not zero and must not read as "just now".** `seconds_in_state` comes
 * back null when `entered_at` is null or unreadable, and the server takes that
 * line deliberately: an unknown start is not an age of nothing, and a row no
 * query can date is the first thing worth looking at rather than the freshest.
 *
 * A negative age is drawn as "clock ahead" rather than as a negative number or a
 * floor of zero. It means the row was stamped by a machine running ahead of the
 * API's own clock, and since the stuck-window cutoff is computed from that clock
 * every window on this screen is then wrong by the difference -- which is a fault
 * worth naming on the row instead of hiding.
 */
function sitting(seconds) {
  if (seconds === null || seconds === undefined) return EMPTY;
  const number = Number(seconds);
  if (!Number.isFinite(number)) return EMPTY;
  if (number < -60) return "clock ahead";
  if (number < 90) return "just now";
  const minutes = number / 60;
  if (minutes < 90) return `${Math.round(minutes)} min`;
  const hours = minutes / 60;
  if (hours < 36) return `${Math.round(hours)} h`;
  const days = hours / 24;
  return days < 2 ? "1 day" : `${Math.round(days)} days`;
}

export default function PipelinePage({ baseUrl, live, revision, onNavigate }) {
  const [state, setState] = useState("");
  const [stuck, setStuck] = useState("");
  const [dealerId, setDealerId] = useState("");
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState({
    items: [],
    total: 0,
    // Kept as the response sent it, so the tiles are drawn in the order the
    // backend lists its states rather than in an order written here.
    counts: {},
    saving: true,
  });
  // Whether the first answer has come back. Every number on this screen starts at
  // zero, and a funnel of nine zeroes is a complete, wrong report -- "nothing has
  // ever been through this pipeline" -- that reads as a finding rather than as a
  // screen that has not loaded.
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // Unset, so what shows is the server's order: newest first ordinarily, and
  // oldest first the moment a stuck window is asked for, because that call is a
  // worklist and the row that has waited longest is the one to work on.
  const [sort, setSort] = useState({ key: null, dir: "desc" });

  const load = useCallback(
    (signal) => {
      if (!live) return;
      setBusy(true);
      getPipeline(
        baseUrl,
        {
          limit: PAGE,
          offset,
          state: state || undefined,
          dealer_id: dealerId.trim() || undefined,
          // Undefined rather than an empty string: `stuck_for_s=` would be a
          // window of nothing, which the API floors at one second and would
          // silently turn every page into the stuck worklist.
          stuck_for_s: stuck || undefined,
        },
        signal,
      )
        .then((body) => {
          setData({
            items: body.items || [],
            total: body.total || 0,
            counts: body.counts || {},
            saving: body.saving !== false,
          });
          setError("");
          setLoaded(true);
        })
        .catch((exc) => {
          // `loaded` stays false on a first failure: there are no numbers to
          // show, and the screen says so on its own card rather than drawing a
          // funnel of zeroes with an error strip over it.
          if (exc.name !== "AbortError") setError(exc.message);
        })
        .finally(() => {
          if (!signal?.aborted) setBusy(false);
        });
    },
    [baseUrl, live, offset, state, dealerId, stuck],
  );

  useEffect(() => {
    const controller = new AbortController();
    // Debounced, because the dealer box fires this on every keystroke.
    const timer = window.setTimeout(() => load(controller.signal), 250);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [load, revision]);

  const { items, total, counts, saving } = data;

  // The funnel, in the response's own order. `total` rides along on the same map
  // and is lifted out rather than drawn as a tenth stage: it is deliberately NOT
  // the sum of the nine, and a set of buckets that does not add up is the only
  // sign there is of a row holding a state nothing recognises.
  const funnel = Object.entries(counts).filter(([key]) => key !== "total");
  const counted = funnel.reduce((sum, [, value]) => sum + (Number(value) || 0), 0);
  const table = Number(counts.total || 0);
  // Rows the buckets cannot account for. Should be impossible -- `mark` refuses a
  // state it does not recognise -- so it is only ever a hand-written row or an
  // older build, and it is said out loud rather than left to be the reason the
  // tiles do not add up.
  const unaccounted = table - counted;

  const filtered = Boolean(state) || Boolean(stuck) || Boolean(dealerId.trim());

  const rows = items.map((row) => ({
    ...row,
    // The name alone -- the number is on the row, and the cell opens it.
    dealer: row.dealer_name || (row.dealer_id ? "unnamed dealer" : null),
    // The server's own reading of the age, formatted. Null stays null.
    sitting_label: sitting(row.seconds_in_state),
    photo: row.source_url ? shortUrl(row.source_url) : null,
    // Three-state, and null is the ordinary case: it means nobody ever objected
    // to this photograph, which is true of very nearly all of them. Nothing at
    // all is drawn for it -- never a cross, which would be a decision nobody took.
    release_label:
      row.released === true ? "Released" : row.released === false ? "Release failed" : null,
  }));

  const columns = [
    [
      "state",
      "badge",
      "State",
      (row) => (
        <Badge word={STATES[row.state]?.tone || "none"}>
          {/* An empty state is a row written before the state could be
              determined, which is a writer failing rather than a tenth state --
              so it is named as one rather than drawn as a blank pill. */}
          {row.state ? humanize(row.state) : "no state recorded"}
        </Badge>
      ),
    ],
    ["sitting_label", "text", stuck ? "Stuck for" : "In this state"],
    ["dealer", "id", "Dealer", (row) => (
      <DealerName id={row.dealer_id} name={row.dealer_name} />
    )],
    ["project", "id", "Project", (row) => (
      <ProjectName id={row.project_id} dealerId={row.dealer_id} name={row.project_name} />
    )],
    ["post_user", "id", "Logged by", (row) => <UserName id={row.post_user} />],
    ["entered_at", "date", "Entered"],
    [
      "release_label",
      "text",
      "Objection",
      (row) =>
        row.release_label ? (
          <Badge word={row.released ? "indexed" : "error"}>{row.release_label}</Badge>
        ) : null,
    ],
    // The whole message, not a truncation with no way to see the rest: the cell
    // clips at 320px and the title carries the text, which is the same bargain
    // every other long cell in this app makes.
    [
      "last_error",
      "text",
      "Last error",
      (row) =>
        row.last_error ? (
          <span className="text-destructive" title={row.last_error}>
            {row.last_error}
          </span>
        ) : null,
    ],
    ["photo", "id", "Photo"],
    ...(onNavigate
      ? [
          [
            "image_id",
            "text",
            "Follow",
            (row) => (
              <GhostButton
                size="sm"
                title="Follow this photograph through every gate"
                onClick={(event) => {
                  // The row itself is not clickable, but this button will sit in
                  // a table that may be made so later; stopping the click here
                  // costs nothing and prevents the double action.
                  event.stopPropagation();
                  onNavigate("workflow", {
                    subject: {
                      image_id: row.image_id,
                      source_url: row.source_url || "",
                      comparison_ids: [],
                      label: row.dealer_name || "this photo",
                    },
                  });
                }}
              >
                Workflow →
              </GhostButton>
            ),
          ],
        ]
      : []),
  ];

  const emptyMessage = stuck
    ? "Nothing has been sitting still that long. The pipeline is moving."
    : filtered
      ? "No photograph matches those filters."
      : saving
        ? "No photograph has been through the pipeline yet."
        : "No state is being kept, so there is nothing to show.";

  // Before the first answer: the card, not the screen. After every hook, so the
  // hook order is the same down both branches.
  if (!loaded) {
    return error ? (
      <PageState
        kind="database"
        title="The pipeline did not load"
        detail={error}
        action="Try again"
        onRetry={() => load()}
      />
    ) : (
      <PageState
        kind="loading"
        title="Loading the funnel…"
        detail="Counting where every photograph has got to."
      />
    );
  }

  return (
    <div className="flex flex-col gap-6">
      {/* One tile per state, in the order the response listed them, each one a
          filter for the table below. `min` is tighter than the four-tile rows
          elsewhere because there are nine of these and they have to sit in one
          band to be read as a funnel at all. */}
      <StatRow min="118px" size="sm">
        {funnel.map(([key, value]) => (
          <Stat
            key={key}
            label={humanize(key)}
            value={count(value)}
            note={STATES[key]?.note}
            // The only tone spent here, and only where it is a fault: a photograph
            // waiting on a person. Everything else is a fact about where things are.
            tone={key === "in_review" && Number(value) > 0 ? "danger" : "default"}
            active={state === key}
            onClick={() => {
              setState(state === key ? "" : key);
              setOffset(0);
            }}
          />
        ))}
      </StatRow>

      <Section
        title="Every photograph, and where it got to"
        aside={
          <span className="text-xs text-muted-foreground">
            {count(total)} row(s) · {count(table)} in the table
          </span>
        }
        bodyless
      >
        <div className="px-6 py-3.5 border-b border-divider flex flex-wrap items-center gap-3">
          <Segmented
            options={WINDOWS}
            value={stuck}
            onChange={(next) => {
              setStuck(next);
              setOffset(0);
            }}
          />
          <DealerSearch
            value={dealerId}
            onChange={(next) => {
              setDealerId(next);
              setOffset(0);
            }}
          />
          {filtered && (
            <GhostButton
              size="sm"
              onClick={() => {
                setState("");
                setStuck("");
                setDealerId("");
                setOffset(0);
              }}
            >
              Clear filters
            </GhostButton>
          )}
          <GhostButton size="sm" onClick={() => load()}>
            Refresh
          </GhostButton>
          {busy && (
            <span className="ml-auto inline-flex items-center gap-1.5 text-[11px] text-muted-foreground">
              <Spinner />
              Loading…
            </span>
          )}
        </div>

        {!live && (
          <div className="px-6 pt-4">
            <Notice tone="warn">Not connected — nothing to show.</Notice>
          </div>
        )}
        {/* Not a quiet nothing. With the probe ahead of the gate a refused
            photograph HAS a vector, so the vector store answers "yes, past the
            door" about an image the door sent back -- and `state` is what answers
            that instead. A deployment keeping no state is one where re-POSTing a
            refused link launders the refusal into an accept. */}
        {!saving && (
          <div className="px-6 pt-4">
            <Notice tone="bad">
              No record database is configured, so no pipeline state is being kept. This is not
              only an empty list: with the intake probe running ahead of the door, a refused
              photograph has a vector and nothing to say it was refused, so submitting the same
              link again finds that vector, skips the door and answers success.
            </Notice>
          </div>
        )}
        {unaccounted !== 0 && (
          <div className="px-6 pt-4">
            <Notice tone="warn">
              {count(Math.abs(unaccounted))} row(s) are{" "}
              {unaccounted > 0 ? "not in any of the states above" : "counted twice"}. The buckets
              are computed in the same statement as the total, so a disagreement means a row
              holding a state this pipeline does not recognise — written by hand, or by an older
              build.
            </Notice>
          </div>
        )}
        {error && (
          <div className="px-6 pt-4">
            <Notice tone="bad">{error}</Notice>
          </div>
        )}

        {/* Dimmed, not blanked, while the next page is out: the rows on screen are
            the page you just left, and greying them says so without the table
            collapsing and jumping the pager out from under the cursor. */}
        <div
          className={`transition-opacity duration-150 motion-reduce:transition-none ${
            busy ? "opacity-45" : "opacity-100"
          }`}
          aria-busy={busy}
        >
          <DataTable
            plain
            columns={columns}
            rows={rows}
            sort={sort}
            onSort={(key) => setSort((current) => nextSort(current, key))}
            rowKey={(row, index) => row.image_id || index}
            maxHeight="60vh"
            emptyMessage={emptyMessage}
          />
        </div>

        <div className="px-6 py-3.5 border-t border-divider flex items-center justify-between gap-3 flex-wrap">
          <span className="text-[11px] text-muted-foreground">
            {stuck
              ? "Oldest first, and the three finished states are left out — nothing at rejected, closed or staged is going anywhere."
              : "Newest first. One row per photograph, ever, updated in place as it moves."}
          </span>
          <span className="ml-auto mr-2 text-[11px] text-muted-foreground tabular-nums shrink-0">
            {total
              ? `${count(offset + 1)}–${count(Math.min(offset + PAGE, total))} of ${count(total)}`
              : null}
          </span>
          <Pager total={total} limit={PAGE} offset={offset} onOffset={setOffset} />
        </div>
      </Section>
    </div>
  );
}
