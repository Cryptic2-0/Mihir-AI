/**
 * Pipeline -- the funnel, and what is stuck in it.
 *
 * Six gates, one row per photograph, updated in place as it moves:
 *
 *   gate 0  the free local look at the bytes    -> `rejected_local`
 *   gate 1  embed and describe, $0.002828       -> `described`
 *   gate 2  the door, $0.000776                 -> `held`, `released`, `queued_fraud`
 *           the tamper check, free              on what the door accepted. It moves
 *                                               no state: a finding is a ground
 *                                               gate 3 sends to head office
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
 * **The order of the rows comes off the response, not out of this file.** The
 * state vocabulary is defined once, in app/core/pipeline_record.py, as module
 * constants and a STATES tuple in pipeline order, and `counts` is keyed in that
 * order. A screen holding its own list is a funnel that quietly loses a state the
 * day the backend gains one -- so this one iterates what it was sent, and the
 * only per-state thing written here is a gate number, a tone and a one-line
 * gloss, all three of which degrade to something sensible for a state this build
 * has never seen.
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
import { Link, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { useListLoad } from "../lib/listLoad.js";
import { useDelayed } from "../lib/useDelayed.js";
import { ScreenSkeleton } from "../components/Skeleton.jsx";
import QueuesPanel, { useQueues } from "../components/QueuesPanel.jsx";

import DataTable, { nextSort } from "../components/DataTable.jsx";
import { DealerName, ProjectName, UserName } from "../components/Subject.jsx";
import {
  Badge,
  ChoiceMenu,
  DealerSearch,
  GhostButton,
  Modal,
  Notice,
  PageState,
  Pager,
  Section,
  Segmented,
} from "../components/ui.jsx";
import { getPipeline } from "../api.js";
import { pipelineDestination } from "../routes.js";
import { EMPTY, count, humanize, shortUrl } from "../lib/format.js";

const PAGE = 50;

// The two drawings the overlay switches between.
const GRAPH_VIEWS = [
  { value: "flow", label: "Flow" },
  { value: "bars", label: "Bars" },
];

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
 * `gate` is the gate that WRITES the state, which is the numbering the map at the
 * top of this file uses. It is not a column of consecutive numbers and must not be
 * made into one: three states come out of gate 2, two out of gate 4, and `cleared`
 * is written by gate 3 and gate 4 alike -- gate 3 when nothing was wrong, gate 4
 * when a reviewer approved it -- which is why that one reads as a pair.
 *
 * A state missing from this map draws with the neutral badge and no gloss, which
 * is what a state added to the backend and not yet to this file should look like:
 * present, counted, and unexplained -- never absent.
 */
const STATES = {
  rejected_local: {
    gate: 0,
    tone: "none",
    note: "gate 0 — the bytes were not an image. Free; nothing was embedded.",
  },
  described: {
    gate: 1,
    tone: "checked",
    note: "gate 1 done. Piling up means the door is not being asked.",
  },
  held: {
    gate: 2,
    tone: "flagged",
    note: "the door refused it. Waiting for a reupload or an objection.",
  },
  released: {
    gate: 2,
    tone: "clear",
    note: "objected through. Bound for head office whatever the fraud check says.",
  },
  queued_fraud: {
    gate: 2,
    tone: "clear",
    note: "accepted, waiting for the drainer. Piling up means the worker is not running.",
  },
  in_review: {
    gate: 3,
    tone: "flagged",
    note: "on the head office queue. Held out of a floor reading until a person rules.",
  },
  cleared: {
    gate: "3 · 4",
    tone: "checked",
    note: "through, and eligible for a stage reading.",
  },
  closed: {
    gate: 4,
    tone: "none",
    note: "gate 4 upheld the flag. End of the line.",
  },
  staged: {
    gate: 5,
    tone: "none",
    note: "gate 5 — a floor reading exists for it.",
  },
};

/**
 * What KIND of state each one is, as a colour.
 *
 * Only two hues exist in this theme and both are already spent elsewhere in it:
 * `primary`, which is whatever palette the console is set to -- orange, blue,
 * emerald, violet, rose or slate, written into `--primary` at runtime -- and
 * `destructive`. Nothing here introduces a third, and nothing here is a literal
 * colour, so the funnel follows the console the day somebody changes it.
 *
 * The rule is that HUE SAYS WHAT KIND OF STATE IT IS AND NEVER HOW MUCH IS IN
 * IT. Size is what says how much: the number, and the bar under it. A colour
 * that moved with the count would be a second, coarser copy of the bar, and the
 * one thing it would add is the suggestion that a big number is a bad one --
 * which on this screen is wrong four times out of nine, `described` and `held`
 * included.
 *
 *   * The brand colour marks THE LINE A PHOTOGRAPH TAKES WHEN NOTHING GOES
 *     WRONG: described -> queued_fraud -> cleared -> staged, and the arrows
 *     between them. It is the one thing the list above genuinely cannot show,
 *     and on the diagram it is the difference between nine boxes and a route
 *     with branches hanging off it.
 *   * The red stays where it already was: `in_review`, and only when somebody is
 *     actually waiting in it. It is a queue of people, which is the likeliest
 *     place in this pipeline for work to sit for a fortnight.
 *   * `held` and `released` are the objection branch -- a person's business, not
 *     a fault and not the main line -- so they take the plain foreground.
 *   * `rejected_local` and `closed` are dead ends. Muted, which is what this
 *     app's badges already do with a finished row.
 *
 * An empty state keeps its hue and loses its weight rather than turning grey:
 * greying it would say "not applicable" about a state that is simply not
 * occupied this minute, and the shape of the pipeline does not change with the
 * traffic in it.
 */
const FLOW_TINT = {
  described: "text-primary",
  queued_fraud: "text-primary",
  cleared: "text-primary",
  staged: "text-primary",
  held: "text-foreground",
  released: "text-foreground",
  in_review: "text-foreground",
  rejected_local: "text-muted-foreground",
  closed: "text-muted-foreground",
};

/**
 * Whether a state is somebody waiting on head office right now.
 *
 * **Never drawn by colour alone, and that was measured rather than assumed.**
 * Against this console's default orange the red is ΔE 8.7 away with normal
 * colour vision -- the floor for "reliably different" is 15 -- and 7.2 under
 * deuteranopia; set the console to rose and it is 3.9, which is the same colour.
 * The other four palettes clear it comfortably, but a status that vanishes on
 * the default theme is not a status. So wherever it is drawn it also carries
 * `WaitIcon` and the word "waiting", and on the bar chart a hatch as well.
 */
function waiting(key, value) {
  return key === "in_review" && Number(value) > 0;
}

/** A warning triangle, in the destructive colour, for `waiting`. Drawn inline
 *  at any x/y so the flow box and the bar chart share one glyph. */
function WaitIcon({ x, y, size = 10 }) {
  const h = size * 0.9;
  return (
    <g className="text-destructive" aria-hidden="true">
      <path
        d={`M${x} ${y - h} L${x + size / 2} ${y} H${x - size / 2} Z`}
        fill="currentColor"
        strokeLinejoin="round"
        stroke="currentColor"
        strokeWidth="1"
      />
      <rect x={x - 0.6} y={y - h * 0.62} width="1.2" height={h * 0.34} fill="var(--color-card)" />
      <rect x={x - 0.6} y={y - h * 0.2} width="1.2" height="1.2" fill="var(--color-card)" />
    </g>
  );
}

/** The hue for one state, and the one case that overrides it. */
function tintFor(key, value) {
  // Unchanged from the tiles this screen used to draw: the only red on the
  // funnel, and only once there is something in it.
  if (key === "in_review" && Number(value) > 0) return "text-destructive";
  return FLOW_TINT[key] || "text-muted-foreground";
}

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

/**
 * The funnel: one row per state, in the order the response listed them, each one
 * a link to the photographs in that state.
 *
 * **A list rather than a band of tiles, because a funnel is an ORDER and a grid
 * that reflows to the window is not one.** Nine tiles wrap into three rows on a
 * wide screen and two on a narrow one, which puts `staged` above `described` at
 * some widths -- and a funnel drawn out of order is worse than no funnel, because
 * it still reads like one. Down a single column the states stay in pipeline
 * order at every width, the gate that writes each one is drawn beside it to say
 * so out loud, and the glosses -- the part that says what a pile-up MEANS -- get
 * a whole line each instead of being clipped to a tile's width.
 *
 * The bars are scaled to the LARGEST bucket, not to the total, and a non-zero
 * count never draws as nothing. Against the total, the two or three states that
 * actually hold work on a quiet pipeline would all be invisible slivers, and the
 * bar is here to be read across rows -- it answers "where is everything sitting",
 * which is a comparison between states and not a share of anything.
 */
function Funnel({ rows, lead }) {
  const peak = Math.max(
    rows.reduce((top, [, value]) => Math.max(top, Number(value) || 0), 0),
    Number(lead?.value) || 0,
  );
  return (
    <ul className="m-0 p-0 list-none divide-y divide-divider">
      {/* Intake jobs have no pipeline row yet, so open their queue directly. */}
      {lead && (
        <li>
        <Link
          to={pipelineDestination("waiting")}
          className="flex items-center gap-4 px-6 py-3 no-underline text-inherit hover:bg-muted transition-colors focus-visible:ring-[3px] focus-visible:ring-ring/40"
        >
          <span className="w-12 shrink-0 font-mono text-[11px] text-muted-foreground">queue</span>
          <span className="w-36 shrink-0">
            <Badge word="none">{lead.label}</Badge>
          </span>
          <span className="flex-1 min-w-0 text-[11px] text-muted-foreground">{lead.note}</span>
          <span
            className="hidden md:block w-24 shrink-0 h-1.5 rounded-full bg-muted overflow-hidden text-primary"
            aria-hidden="true"
          >
            <span
              className="block h-full rounded-full bg-current"
              style={{
                width: peak && lead.value ? `${Math.max(4, (lead.value / peak) * 100)}%` : "0%",
              }}
            />
          </span>
          <span
            className={`w-14 shrink-0 text-right font-mono tabular-nums text-base font-bold ${
              lead.value ? "text-foreground" : "text-muted-foreground"
            }`}
          >
            {count(lead.value)}
          </span>
        </Link>
        </li>
      )}
      {rows.map(([key, value]) => {
        const number = Number(value) || 0;
        const meta = STATES[key];
        const danger = key === "in_review" && number > 0;
        // The same hue the box takes in the flow overlay, so the two views of
        // one funnel agree about what each state is. It is worn here by the BAR
        // alone -- the badge already carries this app's own state vocabulary and
        // a row tinted twice says nothing twice.
        const tint = tintFor(key, value);
        return (
          <li key={key}>
            <Link
              to={pipelineDestination(key)}
              className="w-full flex items-center gap-4 px-6 py-3 text-left no-underline text-inherit
                transition-colors outline-none focus-visible:ring-[3px] focus-visible:ring-ring/40 hover:bg-muted"
            >
              {/* Not consecutive, and not padded to look it: three of these read
                  "gate 2". The blank is a state this build has never seen. */}
              <span className="w-12 shrink-0 font-mono text-[11px] text-muted-foreground">
                {meta ? `gate ${meta.gate}` : EMPTY}
              </span>
              <span className="w-36 shrink-0">
                <Badge word={meta?.tone || "none"}>
                  {key ? humanize(key) : "no state recorded"}
                </Badge>
              </span>
              <span className="flex-1 min-w-0 text-[11px] text-muted-foreground">
                {meta?.note}
              </span>
              <span
                className={`hidden md:block w-24 shrink-0 h-1.5 rounded-full bg-muted overflow-hidden ${tint}`}
                aria-hidden="true"
              >
                <span
                  className="block h-full rounded-full bg-current"
                  style={{
                    width: peak && number ? `${Math.max(4, (number / peak) * 100)}%` : "0%",
                  }}
                />
              </span>
              <span
                className={`w-14 shrink-0 text-right font-mono tabular-nums text-base font-bold ${
                  danger ? "text-destructive" : number ? "text-foreground" : "text-muted-foreground"
                }`}
              >
                {count(value)}
              </span>
            </Link>
          </li>
        );
      })}
    </ul>
  );
}

// ─── The flow diagram ────────────────────────────────────────────────────────
/**
 * Where the routes come from, and why they are written here rather than read off
 * the response.
 *
 * The counts are data and the ARROWS ARE NOT. There is no transitions endpoint:
 * the pipeline's shape lives in app/core/pipeline_record.py, whose module
 * docstring draws this exact ladder, and every edge below is one the backend can
 * be seen to take -- `embedding_service` writes `rejected_local`, `described`
 * and `held`, `intake` writes `released` on an objection, `ingest_worker` writes
 * `queued_fraud` and then `in_review` or `cleared`, and `review` writes
 * `cleared` or `closed`. Nothing here is inferred from the numbers on screen.
 *
 * **So this map can go stale in a way the list above cannot**, and that is the
 * price of drawing a shape at all. The list iterates whatever states it is sent;
 * this has to know how they join up. The mitigation is that it refuses to hide
 * the disagreement: any state in `counts` that has no box here is named under
 * the diagram rather than quietly left out, which is the same bargain the
 * `unaccounted` notice makes about rows that add up to nothing.
 *
 * Two routes are deliberately absent, both conditional rather than structural:
 *
 *   * `released` -> `cleared`. A challenged photograph goes to head office
 *     whatever gate 3 concluded, but only while `review_required_for_challenge`
 *     is on -- which is its default, and the setting the asymmetry was argued
 *     for. Drawn as the single arrow it is in practice, with the condition said
 *     in the legend instead of as a second line nobody can read a number off.
 *   * `released` -> `held`. The route back when a release fails to take. It is a
 *     failure path rather than a stage, and `Release failed` on the table below
 *     is where it is visible.
 */
const NODE_W = 124;
const NODE_H = 56;

// x is the left edge, y the top. Columns are gates and rows are branches, so a
// photograph reads left to right and a fork reads as one.
const FLOW_NODES = [
  { key: "described", x: 124, y: 200 },
  { key: "rejected_local", x: 124, y: 380 },
  { key: "held", x: 286, y: 20 },
  { key: "released", x: 286, y: 110 },
  { key: "queued_fraud", x: 286, y: 290 },
  { key: "in_review", x: 448, y: 110 },
  { key: "closed", x: 610, y: 60 },
  { key: "cleared", x: 610, y: 240 },
  { key: "staged", x: 772, y: 240 },
];

const FLOW_AT = Object.fromEntries(FLOW_NODES.map((node) => [node.key, node]));

// The entry. Not a state and not a count -- nothing is ever "at" the upload --
// so it is drawn dashed and empty, because a funnel whose first arrow comes out
// of nowhere reads as a missing box.
const ENTRY = { x: 8, y: 206, w: 84, h: 44 };

// `nudge` moves a label off a box. The default place -- beside the elbow's
// vertical leg -- is right for a long leg and wrong for a short one, and on a
// straight edge there is no leg at all, so the label lands on the box it points
// at. Rather than a solver, the six that need it say where to go: eleven edges
// placed by hand once beats a layout engine nobody can predict. They were
// checked by rendering this geometry on its own and measuring every label's
// estimated ink against every box, which is also how to check a twelfth.
const FLOW_EDGES = [
  { from: null, to: "described", label: "gate 1", main: true, nudge: { dx: -6, dy: -9, anchor: "middle" } },
  { from: null, to: "rejected_local", label: "gate 0 refuses" },
  { from: "described", to: "held", label: "gate 2 refuses", nudge: { dx: -12, anchor: "end" } },
  { from: "described", to: "queued_fraud", label: "gate 2 accepts", main: true },
  { from: "held", to: "released", label: "objection", down: true },
  { from: "released", to: "in_review", label: "always", nudge: { dx: -6, dy: -9, anchor: "middle" } },
  { from: "queued_fraud", to: "in_review", label: "gate 3 flags" },
  {
    from: "queued_fraud",
    to: "cleared",
    label: "gate 3 finds nothing",
    main: true,
    nudge: { dx: -6, anchor: "middle" },
  },
  {
    from: "in_review",
    to: "closed",
    label: "gate 4 upholds",
    nudge: { dx: -12, dy: -13, anchor: "end" },
  },
  { from: "in_review", to: "cleared", label: "gate 4 approves" },
  { from: "cleared", to: "staged", label: "gate 5", main: true, nudge: { dx: -6, dy: -9, anchor: "middle" } },
];

const ARROW = 4.5; // half the arrowhead's width, and what it takes off the line

/** An elbow from one box's right edge to another's left edge, and where to put
 *  the label: on the vertical leg, the only part of an elbow that is never
 *  shared with another edge leaving the same box. */
function elbow(a, b) {
  const x1 = (a.x ?? 0) + (a.w ?? NODE_W);
  const y1 = (a.y ?? 0) + (a.h ?? NODE_H) / 2;
  const x2 = b.x;
  const y2 = b.y + NODE_H / 2;
  const mid = Math.round((x1 + x2) / 2);
  return {
    d: `M${x1} ${y1} H${mid} V${y2} H${x2 - ARROW * 2}`,
    head: `${x2},${y2} ${x2 - ARROW * 2},${y2 - ARROW} ${x2 - ARROW * 2},${y2 + ARROW}`,
    at: { x: mid + 6, y: (y1 + y2) / 2, anchor: "start" },
  };
}

/** The one edge that runs down a column rather than across: held -> released. */
function drop(a, b) {
  const x = a.x + NODE_W / 2;
  const y1 = a.y + NODE_H;
  const y2 = b.y;
  return {
    d: `M${x} ${y1} V${y2 - ARROW * 2}`,
    head: `${x},${y2} ${x - ARROW},${y2 - ARROW * 2} ${x + ARROW},${y2 - ARROW * 2}`,
    at: { x: x + 8, y: (y1 + y2) / 2, anchor: "start" },
  };
}

/**
 * One state as a box: its name, its count, the gate that writes it, and a bar of
 * the same scale the list uses. Clickable for the same reason the list rows are
 * -- the diagram is a way of finding the pile-up, and having found it you want
 * the rows.
 *
 * Colour is carried on the group as `currentColor` and everything inside takes
 * it from there. SVG children do not inherit a Tailwind `fill-*` the way they
 * inherit `color`, so one class per group beats four utilities per shape.
 */
function FlowNode({ node, value, peak, active, onPick }) {
  const meta = STATES[node.key];
  const number = Number(value) || 0;
  const bar = peak && number ? Math.max(4, (number / peak) * (NODE_W - 24)) : 0;
  // Selection is drawn as weight -- a heavier stroke and a deeper fill -- and
  // never as a hue, because the hue is already saying which line the state is
  // on. A box that changed colour when picked would be a box that lied about
  // what it is for as long as it was picked.
  return (
    <g
      className={`${tintFor(node.key, value)} cursor-pointer ${number ? "" : "opacity-60"}`}
      role="button"
      tabIndex={0}
      aria-pressed={active}
      aria-label={`${humanize(node.key)}: ${count(value)} photograph(s)`}
      onClick={() => onPick(node.key)}
      onKeyDown={(event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          onPick(node.key);
        }
      }}
    >
      <rect
        x={node.x}
        y={node.y}
        width={NODE_W}
        height={NODE_H}
        rx="8"
        fill="currentColor"
        fillOpacity={active ? 0.12 : 0.05}
        stroke="currentColor"
        strokeOpacity={active ? 0.9 : 0.35}
        strokeWidth={active ? 2 : 1}
      />
      <text
        x={node.x + 12}
        y={node.y + 18}
        fill="currentColor"
        fillOpacity="0.75"
        className="text-[9px] font-semibold uppercase tracking-[0.04em]"
      >
        {humanize(node.key)}
      </text>
      <text
        x={node.x + 12}
        y={node.y + 40}
        fill="currentColor"
        className="text-[17px] font-bold font-mono tabular-nums"
      >
        {count(value)}
      </text>
      {/* Icon + word, in text ink: the red box alone is not enough on the
          default theme -- see `waiting`. */}
      {waiting(node.key, value) && (
        <>
          <WaitIcon x={node.x + NODE_W - 58} y={node.y + 40} />
          <text
            x={node.x + NODE_W - 12}
            y={node.y + 39}
            textAnchor="end"
            className="text-[10px] font-semibold fill-foreground"
          >
            waiting
          </text>
        </>
      )}
      {meta && (
        <text
          x={node.x + NODE_W - 12}
          y={node.y + 18}
          textAnchor="end"
          fill="currentColor"
          fillOpacity="0.55"
          className="text-[9px] font-mono"
        >
          {meta.gate}
        </text>
      )}
      {/* Same scale as the list: against the largest bucket, never the total. */}
      <rect
        x={node.x + 12}
        y={node.y + NODE_H - 10}
        width={NODE_W - 24}
        height="3"
        rx="1.5"
        fill="currentColor"
        fillOpacity="0.12"
      />
      {bar > 0 && (
        <rect
          x={node.x + 12}
          y={node.y + NODE_H - 10}
          width={bar}
          height="3"
          rx="1.5"
          fill="currentColor"
        />
      )}
      <title>{meta?.note || "A state this build has no gloss for."}</title>
    </g>
  );
}

/**
 * The funnel as the branching thing it actually is.
 *
 * The list is the better tool for "how much is where" -- it is in the response's
 * own order, it reads at any width and it filters. This answers the other
 * question, the one a column of nine numbers cannot: what feeds what. Two states
 * piling up together says nothing about whether one is the cause of the other;
 * an arrow between them does.
 *
 * **The arrows are routes, not volumes.** Nothing here is a Sankey and it must
 * not be made into one: the response holds each state's OCCUPANCY right now, not
 * how many photographs have ever travelled an edge, and a line whose thickness
 * was picked from the boxes at its ends would be a measurement nobody took.
 */
function FlowView({ rows, active, onPick }) {
  const counts = Object.fromEntries(rows);
  const peak = rows.reduce((top, [, value]) => Math.max(top, Number(value) || 0), 0);
  // States the response carries and this diagram has no box for. Said out loud
  // under the drawing, never dropped -- see the note on FLOW_NODES.
  const missing = rows.filter(([key]) => !FLOW_AT[key]).map(([key]) => key);

  return (
    <div className="flex flex-col gap-4">
      {/* Scrolls rather than shrinks. Below about 720px the labels stop being
          readable, and an unreadable diagram is worse than one you drag. */}
      <div className="overflow-x-auto scroll-thin -mx-1 px-1">
        <svg
          viewBox="0 0 960 460"
          className="w-full h-auto min-w-[720px]"
          role="img"
          aria-label="The verification pipeline as a flow, with the number of photographs at each state"
        >
          {FLOW_EDGES.map((edge) => {
            const a = edge.from ? FLOW_AT[edge.from] : ENTRY;
            const b = FLOW_AT[edge.to];
            if (!a || !b) return null;
            const line = edge.down ? drop(a, b) : elbow(a, b);
            const nudge = edge.nudge || {};
            return (
              <g
                key={`${edge.from || "entry"}->${edge.to}`}
                className={edge.main ? "text-primary" : "text-muted-foreground"}
              >
                <path
                  d={line.d}
                  fill="none"
                  stroke="currentColor"
                  strokeOpacity={edge.main ? 0.7 : 0.45}
                  strokeWidth={edge.main ? 2 : 1.5}
                />
                <polygon
                  points={line.head}
                  fill="currentColor"
                  fillOpacity={edge.main ? 0.7 : 0.45}
                />
                {/* A halo in the card's own colour, so a label crossing a line
                    stays readable without a background rectangle nobody can size
                    correctly for a proportional font. */}
                <text
                  x={line.at.x + (nudge.dx || 0)}
                  y={line.at.y + (nudge.dy || 0)}
                  textAnchor={nudge.anchor || line.at.anchor}
                  dominantBaseline="middle"
                  fill="currentColor"
                  stroke="var(--color-card)"
                  strokeWidth="3"
                  paintOrder="stroke"
                  className="text-[9px] font-medium"
                >
                  {edge.label}
                </text>
              </g>
            );
          })}

          <g className="text-muted-foreground">
            <rect
              x={ENTRY.x}
              y={ENTRY.y}
              width={ENTRY.w}
              height={ENTRY.h}
              rx="8"
              fill="none"
              stroke="currentColor"
              strokeOpacity="0.4"
              strokeWidth="1.5"
              strokeDasharray="4 3"
            />
            <text
              x={ENTRY.x + ENTRY.w / 2}
              y={ENTRY.y + ENTRY.h / 2 + 1}
              textAnchor="middle"
              dominantBaseline="middle"
              fill="currentColor"
              className="text-[10px] font-semibold uppercase tracking-[0.04em]"
            >
              Upload
            </text>
          </g>

          {FLOW_NODES.map((node) => (
            <FlowNode
              key={node.key}
              node={node}
              value={counts[node.key] ?? 0}
              peak={peak}
              active={active === node.key}
              onPick={onPick}
            />
          ))}
        </svg>
      </div>

      <p className="m-0 text-[11px] text-muted-foreground leading-relaxed">
        <span className="text-primary font-medium">The brand colour is the line a
        photograph takes when nothing goes wrong</span> — described, accepted, found
        clean, read for floors. Everything off it is a branch: the objection route
        through <em>held</em> and <em>released</em>, the two dead ends, and the head
        office queue, which turns red only once somebody is waiting in it. Colour says
        which kind of state it is and the bar says how much is in it.
      </p>

      <p className="m-0 text-[11px] text-muted-foreground leading-relaxed">
        The boxes are live counts and the arrows are the routes the service takes, read
        off the pipeline's own definition rather than measured — an arrow says a
        photograph <em>can</em> go that way, never how many did. The small number at a
        box's top right is the gate that writes it. A challenged photograph goes to head
        office whatever gate 3 concludes, while{" "}
        <span className="font-mono">review_required_for_challenge</span> stays on; the
        route back from <em>released</em> to <em>held</em>, when a release fails to take,
        is left off and shows on the table as <em>Release failed</em>. Click a box to
        narrow the table to it.
      </p>

      {missing.length > 0 && (
        <Notice tone="warn">
          {missing.map(humanize).join(", ")} {missing.length === 1 ? "is" : "are"} counted
          by the API but {missing.length === 1 ? "has" : "have"} no box in this diagram, so{" "}
          {missing.length === 1 ? "it is" : "they are"} missing from the shape above. The
          list still has {missing.length === 1 ? "it" : "them"} — the routes here are
          written in the screen, the states are not.
        </Notice>
      )}
    </div>
  );
}

// ─── The bar chart ───────────────────────────────────────────────────────────
/**
 * The same counts as ordinary columns, one per state, in the response's order.
 *
 * The flow view answers "what feeds what"; this answers "how much is where" at a
 * glance, with a real axis you can read a number off. They are the same data and
 * deliberately the same colours, so switching between them never makes a state
 * look like something else.
 *
 * Built by hand rather than with recharts, for the same reason as the flow: the
 * marks here are nine rectangles, and every rule they follow -- thin columns,
 * rounded only at the data end, the value on the cap in text ink, a hatch on the
 * one status that cannot ride on colour -- is a line or two of SVG and a fight
 * with a charting library's defaults.
 */
const BAR = {
  width: 960,
  height: 360,
  left: 48, // room for the y tick labels
  right: 12,
  top: 30, // room for the value on the tallest cap
  bottom: 56, // two lines of x label: the state, then its gate
  column: 24, // thin on purpose: the slot's leftover is air, not a fatter bar
  radius: 4,
};

/**
 * A clean axis top and step: 0 / 50 / 100 / 150 for a peak of 149, never an
 * axis that ends on the data. Four-ish ticks, from the 1-2-5 ladder.
 */
function niceScale(peak) {
  if (!(peak > 0)) return { max: 4, step: 1 };
  const raw = peak / 4;
  const magnitude = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map((m) => m * magnitude).find((s) => s >= raw);
  return { max: Math.ceil(peak / step) * step, step };
}

/** A column rounded at its data end and square on the baseline. A column
 *  shorter than the radius takes a smaller radius rather than a blob. */
function columnPath(x, y, w, base, r) {
  const h = base - y;
  if (h <= 0) return "";
  const rr = Math.min(r, h, w / 2);
  return (
    `M${x} ${base} V${y + rr} Q${x} ${y} ${x + rr} ${y} ` +
    `H${x + w - rr} Q${x + w} ${y} ${x + w} ${y + rr} V${base} Z`
  );
}

function BarsView({ rows, active, onPick }) {
  // What the pointer (or keyboard focus) is on. The readout under the chart is
  // the hover layer: a tooltip that follows the cursor would cover the
  // neighbouring columns, which are exactly what you are comparing against.
  const [hover, setHover] = useState(null);
  const peak = rows.reduce((top, [, value]) => Math.max(top, Number(value) || 0), 0);
  const { max, step } = niceScale(peak);
  const plotW = BAR.width - BAR.left - BAR.right;
  const base = BAR.height - BAR.bottom;
  const plotH = base - BAR.top;
  const slot = rows.length ? plotW / rows.length : plotW;
  const yOf = (value) => base - (Math.max(0, value) / max) * plotH;
  const ticks = [];
  for (let tick = 0; tick <= max; tick += step) ticks.push(tick);

  const shown = hover ?? active ?? null;
  const shownValue = shown ? Object.fromEntries(rows)[shown] : null;

  return (
    <div className="flex flex-col gap-3">
      <div className="overflow-x-auto scroll-thin -mx-1 px-1">
        <svg
          viewBox={`0 0 ${BAR.width} ${BAR.height}`}
          className="w-full h-auto min-w-[720px]"
          role="img"
          aria-label="Photographs in each pipeline state, as columns"
          onMouseLeave={() => setHover(null)}
        >
          {/* The hatch for `waiting`. A pattern's contents take their colour
              from the pattern's own ancestors, not from the shape using it, so
              the colour is set here, on the defs. */}
          <g className="text-destructive">
            <defs>
              <pattern
                id="pipeline-wait-hatch"
                width="6"
                height="6"
                patternUnits="userSpaceOnUse"
                patternTransform="rotate(45)"
              >
                <rect width="6" height="6" fill="currentColor" fillOpacity="0.35" />
                <line x1="0" y1="0" x2="0" y2="6" stroke="currentColor" strokeWidth="3" />
              </pattern>
            </defs>
          </g>

          {/* Grid and axis: recessive, one hairline per tick, the baseline a
              step darker because it is the one the columns stand on. */}
          {ticks.map((tick) => (
            <g key={tick}>
              <line
                x1={BAR.left}
                x2={BAR.width - BAR.right}
                y1={yOf(tick)}
                y2={yOf(tick)}
                stroke="var(--color-border)"
                strokeWidth="1"
              />
              <text
                x={BAR.left - 8}
                y={yOf(tick)}
                textAnchor="end"
                dominantBaseline="middle"
                className="text-[10px] font-mono tabular-nums fill-muted-foreground"
              >
                {count(tick)}
              </text>
            </g>
          ))}
          <line
            x1={BAR.left}
            x2={BAR.width - BAR.right}
            y1={base}
            y2={base}
            stroke="var(--color-muted-foreground)"
            strokeOpacity="0.5"
            strokeWidth="1"
          />

          {rows.map(([key, value], index) => {
            const number = Number(value) || 0;
            const meta = STATES[key];
            const x = BAR.left + index * slot + (slot - BAR.column) / 2;
            const top = yOf(number);
            const wait = waiting(key, value);
            const on = active === key;
            const lit = hover === key;
            return (
              <g
                key={key}
                role="button"
                tabIndex={0}
                aria-pressed={on}
                aria-label={`${humanize(key)}: ${count(value)} photograph(s)${wait ? ", waiting on head office" : ""}`}
                className="cursor-pointer outline-none"
                onMouseEnter={() => setHover(key)}
                onFocus={() => setHover(key)}
                onBlur={() => setHover(null)}
                onClick={() => onPick(key)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" || event.key === " ") {
                    event.preventDefault();
                    onPick(key);
                  }
                }}
              >
                {/* The hit target is the whole slot, not the column: a 24px bar
                    of three photographs is a two-pixel target otherwise. */}
                <rect
                  x={BAR.left + index * slot}
                  y={BAR.top - 20}
                  width={slot}
                  height={BAR.height - BAR.top + 20}
                  className={on ? "fill-primary/10" : lit ? "fill-muted" : "fill-transparent"}
                />
                <g className={tintFor(key, value)}>
                  <path
                    d={columnPath(x, top, BAR.column, base, BAR.radius)}
                    fill={wait ? "url(#pipeline-wait-hatch)" : "currentColor"}
                    fillOpacity={wait ? 1 : 0.85}
                  />
                </g>
                {/* The value on the cap, in text ink -- never the column's own
                    colour, which is illegible on the muted states. */}
                <text
                  x={x + BAR.column / 2}
                  y={top - 7}
                  textAnchor="middle"
                  className={`text-[11px] font-mono font-bold tabular-nums ${
                    number ? "fill-foreground" : "fill-muted-foreground"
                  }`}
                >
                  {count(value)}
                </text>
                {wait && <WaitIcon x={x + BAR.column / 2} y={top - 22} />}
                <text
                  x={x + BAR.column / 2}
                  y={base + 18}
                  textAnchor="middle"
                  className={`text-[10px] ${on ? "font-semibold fill-foreground" : "fill-foreground/80"}`}
                >
                  {key ? humanize(key) : "no state"}
                </text>
                <text
                  x={x + BAR.column / 2}
                  y={base + 33}
                  textAnchor="middle"
                  className="text-[9px] font-mono fill-muted-foreground"
                >
                  {meta ? `gate ${meta.gate}` : EMPTY}
                </text>
              </g>
            );
          })}
        </svg>
      </div>

      {/* The readout. Holds its height whether or not anything is pointed at,
          so the modal does not jump as the cursor crosses the columns. */}
      <p className="m-0 min-h-[34px] text-[11px] leading-relaxed text-muted-foreground">
        {shown ? (
          <>
            <span className="font-semibold text-foreground">{humanize(shown)}</span>
            {" · "}
            <span className="font-mono tabular-nums text-foreground">{count(shownValue)}</span>{" "}
            photograph(s)
            {waiting(shown, shownValue) && (
              <span className="text-destructive font-semibold"> · waiting on head office</span>
            )}
            {STATES[shown] ? ` · gate ${STATES[shown].gate} — ${STATES[shown].note}` : ""}
          </>
        ) : (
          "Point at a column for what it means. Click one to narrow the table to it."
        )}
      </p>
    </div>
  );
}

/**
 * What the colours mean, for both views -- a legend is owed as soon as colour
 * carries a category, and here it carries four. Swatches beside text in text
 * ink: the words are what is read, the swatch only says which marks they name.
 */
function FunnelLegend({ bars }) {
  const items = [
    { tint: "text-primary", label: "Main line — the route when nothing goes wrong" },
    { tint: "text-foreground", label: "Objection branch" },
    { tint: "text-muted-foreground", label: "Dead end" },
  ];
  return (
    <div className="flex flex-wrap items-center gap-x-5 gap-y-1.5 text-[11px] text-muted-foreground">
      {items.map((item) => (
        <span key={item.label} className="inline-flex items-center gap-1.5">
          <span
            className={`${item.tint} inline-block w-2.5 h-2.5 rounded-[3px] bg-current`}
            aria-hidden="true"
          />
          {item.label}
        </span>
      ))}
      <span className="inline-flex items-center gap-1.5">
        <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true">
          {bars ? (
            <>
              <defs>
                <pattern
                  id="pipeline-wait-hatch-key"
                  width="4"
                  height="4"
                  patternUnits="userSpaceOnUse"
                  patternTransform="rotate(45)"
                >
                  <rect width="4" height="4" className="fill-destructive/35" />
                  <line x1="0" y1="0" x2="0" y2="4" strokeWidth="2" className="stroke-destructive" />
                </pattern>
              </defs>
              <rect x="1" y="1" width="10" height="10" rx="3" fill="url(#pipeline-wait-hatch-key)" />
            </>
          ) : (
            <WaitIcon x={6} y={11} size={11} />
          )}
        </svg>
        Waiting on head office
      </span>
    </div>
  );
}

export default function PipelinePage({ baseUrl, live, revision, onNavigate }) {
  const location = useLocation();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const state = searchParams.get("state") || "";
  const stuck = searchParams.get("stuck_for_s") || "";
  const dealerId = searchParams.get("dealer_id") || "";
  const requestedOffset = Number(searchParams.get("offset"));
  const offset = Number.isSafeInteger(requestedOffset) && requestedOffset > 0 ? requestedOffset : 0;
  const narrow = (patch) => {
    setSearchParams((current) => {
      const next = new URLSearchParams(current);
      next.delete("offset");
      for (const [key, value] of Object.entries(patch)) {
        if (value) next.set(key, String(value));
        else next.delete(key);
      }
      return next;
    });
  };
  // The flow overlay. Not a route and not a saved preference: it is a way of
  // looking at the funnel for a moment, and a screen that reopens a diagram
  // every time somebody comes back to it is one they close every time.
  const [flow, setFlow] = useState(false);
  // Which of the two drawings the overlay shows. Kept for the visit, so
  // reopening it lands on the one you last looked at.
  const [graph, setGraph] = useState("flow");
  // The step queues, polled for as long as this screen is open. Read here and not
  // inside the panel because the funnel's first line is the intake queue.
  const queues = useQueues(baseUrl, live);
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
  useEffect(() => {
    if (!loaded || !location.hash) return;
    document.getElementById(location.hash.slice(1))?.scrollIntoView?.({ block: "start" });
  }, [loaded, location.hash, location.search]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // Unset, so what shows is the server's order: newest first ordinarily, and
  // oldest first the moment a stuck window is asked for, because that call is a
  // worklist and the row that has waited longest is the one to work on.
  const [sort, setSort] = useState({ key: null, dir: "desc" });

  // Graphs open the same filtered records page as the funnel links.
  const pickFromGraph = (next) => {
    setFlow(false);
    navigate(pipelineDestination(next));
  };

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

  // At once when the screen opens; debounced after that, for the typing.
  useListLoad(load, revision);

  const { items, total, counts, saving } = data;

  // The funnel, in the response's own order. `total` rides along on the same map
  // and is lifted out rather than drawn as a tenth stage: it is deliberately NOT
  // the sum of the nine, and a set of buckets that does not add up is the only
  // sign there is of a row holding a state nothing recognises.
  // `corpus` rides on the same map and is lifted out like `total`: it is what the
  // service holds for comparison, not a photograph on its way through a gate.
  const funnel = Object.entries(counts).filter(([key]) => key !== "total" && key !== "corpus");
  const corpus = counts.corpus;
  const stateOptions = Object.keys({ ...STATES, ...counts, corpus: 0 })
    .filter((key) => key !== "total")
    .map((key) => ({ value: key, label: humanize(key) }));
  const intake = queues.data?.queues?.intake;
  const lead = intake
    ? {
        label: "Waiting for intake",
        value: (Number(intake.waiting) || 0) + (Number(intake.running) || 0),
        note: "in the intake queue, not yet through the front door. Waiting plus the one being worked.",
      }
    : null;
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
    // Only when the tamper check raised something. Its silence is not a finding
    // that the photograph is genuine, so nothing is drawn for it.
    tamper_label: row.tamper?.flagged ? (row.tamper.labels || []).join(", ") : null,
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
    // Which of the four checks reached the bar, with the model's own sentence
    // on hover -- the same bargain the error cell below makes for long text.
    [
      "tamper_label",
      "text",
      "Tamper check",
      (row) =>
        row.tamper_label ? (
          <span title={row.tamper?.evidence || ""}>
            <Badge word="error">{row.tamper_label}</Badge>
          </span>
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
  // Nothing for a fast first load; the screen's shape in shimmer for a slow one.
  const slowFirstLoad = useDelayed(!loaded && !error);
  if (!loaded) {
    return error ? (
      <PageState
        kind="database"
        title="The pipeline did not load"
        detail={error}
        action="Try again"
        onRetry={() => load()}
      />
    ) : slowFirstLoad ? (
      <ScreenSkeleton label="Loading the funnel" />
    ) : null;
  }

  return (
    <div className="flex flex-col gap-6">
      <div id="queues" className="scroll-mt-24">
        <QueuesPanel baseUrl={baseUrl} queues={queues} expandedStep={searchParams.get("queue")} onNavigate={onNavigate} onChanged={() => load()} />
      </div>

      <Section
        title="The funnel, gate by gate"
        aside={
          <div className="flex items-center gap-3">
            <span className="text-xs text-muted-foreground">
              {count(table)} photograph(s) · select a status to view its photographs
            </span>
            <GhostButton
              size="sm"
              title="The same counts as a flow diagram or as columns"
              onClick={() => setFlow(true)}
            >
              Graphs
            </GhostButton>
          </div>
        }
        bodyless
      >
        <Funnel rows={funnel} lead={lead} />
        {/* Apart from the funnel and not counted in it: nothing here is on its
            way anywhere. */}
        {corpus !== undefined && (
          <Link
            to={pipelineDestination("corpus")}
            className="px-6 py-3 border-t border-divider flex items-center gap-4 no-underline text-inherit hover:bg-muted transition-colors focus-visible:ring-[3px] focus-visible:ring-ring/40"
          >
            <span className="w-12 shrink-0 font-mono text-[11px] text-muted-foreground">
              corpus
            </span>
            <span className="flex-1 min-w-0 text-[11px] text-muted-foreground">
              Corpus — photographs kept for comparison. Not part of the funnel above and not in
              its totals.
            </span>
            <span className="w-14 shrink-0 text-right font-mono tabular-nums text-base font-bold text-foreground">
              {count(corpus)}
            </span>
          </Link>
        )}
      </Section>

      {/* Both graphs open the same records view as the funnel links. */}
      <Modal
        open={flow}
        onClose={() => setFlow(false)}
        title="The pipeline, gate by gate"
        maxWidth="1040px"
        aside={
          <div className="flex items-center gap-3">
            <span className="text-[11px] text-muted-foreground">
              {count(table)} photograph(s)
            </span>
            <Segmented options={GRAPH_VIEWS} value={graph} onChange={setGraph} />
          </div>
        }
      >
        <FunnelLegend bars={graph === "bars"} />
        {graph === "bars" ? (
          <BarsView rows={funnel} active={state} onPick={pickFromGraph} />
        ) : (
          <FlowView rows={funnel} active={state} onPick={pickFromGraph} />
        )}
      </Modal>

      <div id="photographs" className="scroll-mt-24">
      <Section
        title="Every photograph, and where it got to"
        aside={
          <span className="text-xs text-muted-foreground">
            {count(total)} photograph(s)
          </span>
        }
        bodyless
      >
        <div className="px-6 py-3.5 border-b border-divider flex flex-wrap items-center gap-3">
          <ChoiceMenu
            options={stateOptions}
            value={state}
            onChange={(next) => narrow({ state: next, stuck_for_s: "" })}
            empty="All pipeline statuses"
          />
          <Segmented
            options={WINDOWS}
            value={stuck}
            onChange={(next) => narrow({ stuck_for_s: next })}
          />
          <DealerSearch
            value={dealerId}
            onChange={(next) => narrow({ dealer_id: next })}
          />
          {filtered && (
            <GhostButton
              size="sm"
              onClick={() => setSearchParams({})}
            >
              Clear filters
            </GhostButton>
          )}
          <GhostButton size="sm" onClick={() => load()}>
            Refresh
          </GhostButton>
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

        {/* Kept as they are while the next page is out, not dimmed -- as the CRM
            panel's tables do. A load answers in about 50 ms; fading for that long
            was a flicker, not a signal. */}
        <div aria-busy={busy}>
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
          <Pager total={total} limit={PAGE} offset={offset} onOffset={(next) => narrow({ offset: next })} />
        </div>
      </Section>
      </div>
    </div>
  );
}
