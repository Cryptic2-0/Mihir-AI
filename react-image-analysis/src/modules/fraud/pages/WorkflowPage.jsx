import EvidenceImage from "../components/EvidenceImage.jsx";
/**
 * Workflow — an interactive, end-to-end visualization of what happens to a visit photo.
 *
 * Demonstrates the 4-stage pipeline in real time:
 *   1. Deploy (Decoy upload)
 *   2. Valid upload check (Intake gate with FE review)
 *   3. Fraud check (Verdict with HO verification)
 *   4. Floor + Requirements Stage (Stage detection)
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { SubjectLabel } from "../components/Subject.jsx";

import { Badge, GhostButton, Modal, Spinner } from "../components/ui.jsx";
import JudgementPanel from "../components/JudgementPanel.jsx";
import PairView from "../components/PairView.jsx";
import FloorReadingView, { FloorReadingHeading } from "../components/FloorReadingView.jsx";
import { liveStage, rememberLadder } from "../lib/stages.js";
import { decideWorkflowPhotoReview } from "../lib/workflowReview.js";

import {
  challengeIntake,
  fileDecoyUpload,
  getDecoyUploads,
  getFloorReadings,
  getIntakeChecks,
  getReviewItem,
  getStageLadder,
  getVerdict,
  getWatcherStatus,
  getWorkflow,
  getWorkflowByLink,
  getWorkflows,
  intakePhotoUrl,
} from "../api.js";

/** Hand a ladder answer to `lib/stages.js` on its way into state, and pass it on. */
function remembered(body) {
  rememberLadder(body);
  return body;
}

const CENTERS = [
  [170, 140],
  [950, 320],
  [215, 620],
  [965, 880],
];

const PARKS = [
  [52, 140],
  [1072, 320],
  [98, 620],
  [1084, 880],
];

const WORK_DURATIONS = [1700, 2600, 3300, 2200];
const SVG_PATH_D =
  "M 170 140 C 460 108 730 200 950 320 C 800 560 500 530 215 620 C 480 790 730 930 965 880";

/** A count, or an em dash. Zero is a real answer and must not read as absent. */
function num(value) {
  return value === null || value === undefined ? "—" : Number(value).toLocaleString();
}

/** A three-state boolean the way this service means it: null is not false. */
function yesNo(value) {
  if (value === null || value === undefined) return null;
  return value ? "yes" : "no";
}

function round1(value) {
  return value === null || value === undefined ? null : Number(value).toFixed(1);
}

/** One label-and-value line. An em dash where the row is silent, never a guess. */
function Reading({ label, value }) {
  return (
    <div className="flex justify-between py-1 text-xs">
      <span className="text-muted-foreground">{label}</span>
      <span className="font-mono font-medium">{value ?? "—"}</span>
    </div>
  );
}

/** One of the four counters over the watcher. */
function Stat({ label, value, note }) {
  return (
    <div className="p-3 rounded-2xl border border-border bg-card">
      <p className="text-[10px] font-bold text-muted-foreground uppercase m-0">{label}</p>
      <span className="text-xl font-bold font-mono">{value}</span>
      <p className="text-[11px] text-muted-foreground m-0">{note}</p>
    </div>
  );
}

function ease(k) {
  return k < 0.5 ? 2 * k * k : 1 - Math.pow(-2 * k + 2, 2) / 2;
}

function getGateInfo(i) {
  if (i === 1) {
    return {
      actor: "FE",
      title: "Turned away at intake",
      body: "Legibility unclear, so nothing was embedded or indexed. The field executive can challenge it, or go back and file a fresh photograph.",
      yes: "FE challenges it",
      no: "Deploy again",
      waiting: "awaiting FE",
      stopped: "kept out",
    };
  }
  return {
    actor: "HO",
    title: "Flagged at verdict",
    body: "The corpus already holds a photograph this close. Head office can clear the flag; the field executive cannot clear one about themselves.",
    yes: "HO approves it",
    no: "Uphold the flag",
    waiting: "awaiting HO",
    stopped: "flag upheld",
  };
}

/**
 * One station on the path: the ring, the arc, the plate, the tick, the bubble.
 *
 * Written once rather than four times, which is why it exists. The four stations
 * were longhand copies carrying only `rim`, `shadow`, `plate`, `icon`, `tick`
 * and `tickScale` — so eight of the sixteen values `getNodeStyle` computes were
 * thrown away, and with them the two the design is actually about:
 *
 *   `spin`   the opacity of the turning arc. The arc runs continuously and this
 *            fades it in and out, so a station that starts working does not also
 *            restart the rotation from zero.
 *   `burst`  the ring that swells past the station and fades, once, on
 *            completion — and `pop`, the plate's one beat under it.
 *
 * Every layer is `aria-hidden`: the state a screen reader needs is the status
 * word under the title, not four decorative rings.
 */
function Station({ n, step, title, chip, left, top, onClick, children }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="absolute flex flex-col items-center gap-2.5 p-0 bg-transparent border-0
        cursor-pointer outline-none group z-20 focus-visible:ring-[3px]
        focus-visible:ring-ring/40 rounded-2xl"
      style={{ left, top, transform: "translate(-50%, -66px)", width: "220px" }}
    >
      <div
        className="relative w-28 h-28 md:w-32 md:h-32 rounded-full grid place-items-center
          bg-card border transition-all duration-300"
        style={{ borderColor: n.rim, boxShadow: n.shadow }}
      >
        {/* Working: one arc, turning. `-inset-1.5` puts it outside the rim so it
            reads as something happening TO the station. */}
        <svg
          viewBox="0 0 100 100"
          className="wf-arc absolute -inset-1.5 w-[calc(100%+0.75rem)] h-[calc(100%+0.75rem)]
            transition-opacity duration-300"
          style={{ opacity: n.spin, animation: "wf-spin 1.5s linear infinite" }}
          aria-hidden="true"
        >
          <circle
            cx="50" cy="50" r="47"
            fill="none"
            stroke="var(--primary)"
            strokeWidth="2.6"
            strokeLinecap="round"
            strokeDasharray="52 250"
          />
        </svg>

        {/* The dashed inner ring, which is what a station looks like before
            anything has happened to it. */}
        <span
          className="absolute inset-[11px] rounded-full border border-dashed
            transition-colors duration-300"
          style={{ borderColor: n.dash }}
          aria-hidden="true"
        />

        {/* Done: the bubble. Sits at rest at opacity 0 and is driven entirely by
            the animation, so it costs nothing until the frame it plays. */}
        <span
          className="wf-burst absolute inset-[11px] rounded-full border-2 opacity-0"
          style={{ borderColor: "var(--primary)", animation: n.burst }}
          aria-hidden="true"
        />

        <div
          className="wf-plate w-16 h-16 md:w-20 md:h-20 rounded-full grid place-items-center
            transition-all duration-300"
          style={{ backgroundColor: n.plate, color: n.icon, animation: n.pop }}
        >
          {children}
        </div>

        <span
          className="absolute top-0.5 left-0.5 w-6 h-6 md:w-7 md:h-7 rounded-full grid
            place-items-center font-mono text-[10px] md:text-[11px] font-semibold
            border border-border transition-colors duration-300"
          style={{ backgroundColor: n.chipBg, color: n.chipFg }}
        >
          {step}
        </span>

        <span
          className="absolute right-0.5 bottom-0.5 w-6 h-6 md:w-7 md:h-7 rounded-full grid
            place-items-center border-2 border-card bg-primary text-primary-foreground
            transition-transform duration-300"
          style={{ opacity: n.tick, transform: `scale(${n.tickScale})` }}
          aria-hidden="true"
        >
          <svg viewBox="0 0 24 24" className="w-3.5 h-3.5" fill="none" stroke="currentColor"
               strokeWidth="3.4" strokeLinecap="round" strokeLinejoin="round">
            <path d="M5 13l4 4L19 7" />
          </svg>
        </span>
      </div>

      <div className="flex flex-col items-center gap-1">
        <span
          className="text-sm md:text-base font-bold group-hover:text-primary transition-colors"
          style={{ color: n.label }}
        >
          {title}
        </span>
        <Badge word="near">{chip}</Badge>
        {/* `statusOn` rather than always-on: an empty status line still takes a
            row of height, and four of them shifted the labels every time a
            station changed. */}
        <span
          className="font-mono text-[10px] transition-opacity duration-300 min-h-[1.2em]"
          style={{ color: n.statusFg, opacity: n.statusOn }}
        >
          {n.status}
        </span>
      </div>
    </button>
  );
}

/**
 * `subject` decides WHICH photograph the four steps follow.
 *
 * The screen used to anchor itself to "the newest" of something and that was the
 * source of most of its bugs: which upload it showed depended on what had
 * happened since, so the four steps could disagree with each other and with the
 * row somebody had just been looking at. It is a detail view now -- Verdict,
 * Stage detection and Turned away each offer "View in workflow" on a row, and
 * that hands this screen one photograph by its corpus id.
 *
 * With no subject it falls back to the newest upload the watcher ran, which is
 * the demo path: file one, watch it go through.
 */
export default function WorkflowPage({ baseUrl, live, onNavigate, subject }) {
  const [done, setDone] = useState([false, false, false, false]);
  const [busy, setBusy] = useState(-1);
  const [phase, setPhase] = useState("");
  const [popping, setPopping] = useState(-1);
  const [held, setHeld] = useState(-1);
  const [blocked, setBlocked] = useState(false);
  const [attempt, setAttempt] = useState(1);
  const [playing, setPlaying] = useState(false);
  const [finished, setFinished] = useState(false);
  const [openModal, setOpenModal] = useState(null);
  const [tx, setTx] = useState(PARKS[0][0]);
  const [ty, setTy] = useState(PARKS[0][1]);
  const [showToken, setShowToken] = useState(false);
  const [prog, setProg] = useState(0);

  // --- what actually happened, read off the pipeline ------------------------
  //
  // Everything below used to be written into the markup: a photo called
  // IMG_2481, a confidence of 0.9412, $0.000612 of tokens. It animated a
  // plausible run rather than a real one, so the screen could not be wrong and
  // could not be right either.
  //
  // `real` is one page of each of the four stages, newest first. Reading it
  // spends nothing -- every row was paid for when the photograph went through --
  // so the animation on load is free, and only Deploy costs anything.
  const [real, setReal] = useState(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [writeNote, setWriteNote] = useState("");
  const [reviewNote, setReviewNote] = useState("");
  const [decisionPending, setDecisionPending] = useState(false);
  const decisionPendingRef = useRef(false);
  // Whether a photograph is being filed. ONE flag, because Deploy and Upload are
  // now one code path -- both pick a file and both go through `uploadOne`. They
  // were two, and the Deploy half posted a request the route answers with a 400.
  const [uploading, setUploading] = useState(false);
  const pickRef = useRef(null);

  const load = useCallback(async () => {
    setLoadError("");
    try {
      const value = (settled, fallback = null) =>
        settled.status === "fulfilled" ? settled.value : fallback;

      // The two things that are about the SERVICE rather than about one
      // photograph: what the watcher is doing, and what the rungs are. Neither
      // is scoped by an image, so both are fetched once here.
      //
      // Declaring these was lost when the four-request stitch was replaced by
      // the assembled row, while the lines that read them stayed -- which is why
      // the screen died with "watcher is not defined" instead of rendering.
      const [watcher, ladder] = await Promise.allSettled([
        getWatcherStatus(baseUrl),
        getStageLadder(baseUrl),
      ]);

      // **The server does the join now.** One row, keyed by `image_id`, holding
      // what each of the four stages made of ONE photograph -- see
      // `app/core/workflow_build.py`. This used to be four requests stitched
      // together here, and the stitching kept pairing rows from different
      // photographs into a run that looked entirely coherent.
      //
      // Without a subject, the newest assembled workflow stands in. That is a
      // real anchor rather than "the newest of something": the row already knows
      // which photograph it is about.
      let flow = null;
      const requestedSubject = subject?.subject
        ?? (subject?.dh_id != null ? `dh:${subject.dh_id}` : undefined);
      if (subject?.image_id) {
        // `refresh` because the screen is usually opened right after something
        // happened, and re-deriving is four indexed reads and no spend.
        flow = await getWorkflow(baseUrl, subject.image_id, { refresh: true, subject: requestedSubject }).catch(() => null);
      } else if (subject?.source_url) {
        // A subject that is only a LINK. The decoy list is keyed by `dh_id` and a
        // photograph has no corpus id until it has been read, so a screen holding
        // an upload can only name it this way. The server resolves it; see
        // `workflow_build.image_id_for_link`.
        flow = await getWorkflowByLink(baseUrl, subject.source_url, { refresh: true, subject: requestedSubject })
          .catch(() => null);
      }

      // **The newest row stands in only when NOTHING was asked for.** Falling back
      // to it after a subject failed to load is how this screen used to show one
      // photograph under another one's name: the heading said what you clicked and
      // the steps described whatever ran last. A subject that cannot be resolved is
      // an error to say out loud, not a different photograph to draw silently.
      if (!flow && !subject?.image_id && !subject?.source_url) {
        const page = await getWorkflows(baseUrl, { limit: 1 }).catch(() => null);
        flow = (page?.workflows || [])[0] || null;
      }
      if (!flow && (subject?.image_id || subject?.source_url)) {
        throw new Error(
          `Nothing is on file for ${subject.label || subject.image_id || subject.source_url}. `
          + `It has not been checked, compared or read yet, so there is no pipeline to follow `
          + `-- which is different from a pipeline that found nothing.`,
        );
      }

      const imageId = flow?.image_id || subject?.image_id || "";
      const link = flow?.source_url || subject?.source_url || "";
      const runIds = flow?.comparison_id
        ? [flow.comparison_id]
        : subject?.comparison_ids || [];

      // The detail behind each step, fetched by the EXACT ids the assembled row
      // carries. They cannot describe another photograph, because the ids came
      // from one server-side row about this one.
      const [intake, verdict, floors, review] = await Promise.allSettled([
        imageId ? getIntakeChecks(baseUrl, { limit: 1, image_id: imageId }) : Promise.resolve(null),
        runIds.length ? getVerdict(baseUrl, runIds[0]) : Promise.resolve(null),
        imageId
          ? getFloorReadings(baseUrl, { limit: 1, image_id: imageId })
          : Promise.resolve(null),
        imageId
          ? getReviewItem(baseUrl, imageId, undefined, flow?.subject ?? requestedSubject ?? "")
          : Promise.resolve(null),
      ]);

      const reading = (value(floors)?.items || value(floors)?.readings || [])[0] || null;
      const intakeRow = (value(intake)?.checks || [])[0] || null;
      const verdictRow = value(verdict) || null;

      // Still checked, because a detail route can be served by a server that
      // does not have the filter it was sent -- FastAPI drops an unknown query
      // parameter silently, which is exactly how a stranger's row reached this
      // screen before. The assembled row is the authority; a detail that
      // disagrees with it is dropped and named.
      const mismatched = [];
      const agrees = (rowId) => !imageId || !rowId || rowId === imageId;
      if (intakeRow && !agrees(intakeRow.image_id)) mismatched.push("the intake check");
      if (reading && !agrees(reading.image_id)) mismatched.push("the stage reading");
      const verdictAgrees =
        agrees(verdictRow?.left_image_id)
        || (!!link && !!verdictRow?.left_url && verdictRow.left_url === link);
      if (verdictRow && !verdictAgrees) mismatched.push("the verdict");

      const anchor = flow
        ? {
            image_id: flow.image_id,
            source_url: flow.source_url,
            dealer_id: flow.dealer_id,
            dh_id: flow.dh_id,
            comparison_ids: runIds,
          }
        : null;

      const status = value(watcher)?.watcher || value(watcher) || null;
      setReal({
        // Carried for the cost and the poll interval, but this screen only
        // treats the watcher as ITS watcher when it is on the decoy table.
        watcher: status,
        // Whether the watcher is on the table THIS screen is about. The live
        // screen wants it on `live`, the decoy screen on `decoy`; either way the
        // counters below are only this screen's when the two agree.
        watchingDecoy: Boolean(status?.running),
        anchor,
        subject: subject || null,
        flow,
        review: value(review),
        mismatched,
        intake: agrees(intakeRow?.image_id) ? intakeRow : null,
        verdict: verdictAgrees ? verdictRow : null,
        decoy: anchor,
        floor: (!reading || agrees(reading.image_id)) ? reading : null,
        ladder: remembered(value(ladder)),
        stageReaderMissing: floors.status !== "fulfilled",
      });
    } catch (exc) {
      if (exc?.name !== "AbortError") setLoadError(exc.message || String(exc));
      setReal(null);
    } finally {
      setLoading(false);
    }
  }, [baseUrl, subject]);

  useEffect(() => setReviewNote(""), [real?.flow?.image_id, real?.flow?.subject]);

  // What the real rows say, in the shape the animation asks questions in.
  //
  // The two gates are NOT decoration and NOT always on. A gate holds only where
  // the pipeline actually stopped: step 02 when the front door refused this
  // photograph, step 03 when the verdict carries a flag. A run that sailed
  // through animates straight through, because that is what happened.
  // Which rungs the current ladder actually has. A reading made before the
  // ladder was renamed carries one that is gone, and the shared view says so
  // rather than drawing it as though it were current.
  const ladderSet = useMemo(
    () => new Set((real?.ladder?.stages || []).map((rung) => rung.stage)),
    [real?.ladder],
  );

  const facts = useMemo(() => {
    const intake = real?.intake || null;
    const verdict = real?.verdict || null;
    const refused = String(intake?.verdict || "").toLowerCase() === "reupload";
    const flagged = Boolean(verdict?.flagged);
    const needsReview = real?.review
      ? real.review.decision == null
      : flagged;
    return {
      intake,
      verdict,
      refused,
      flagged,
      // Where the photograph is in the pipeline, so the token stops where the
      // evidence stops rather than always completing.
      // The server counted this, over the same four rows, stopping at the first
      // stage that produced nothing. The screen no longer decides how far a
      // photograph got from whichever fetches happened to succeed.
      reached: real?.flow?.reached ?? 0,
      // `headline_stage`, which is what a floor reading calls its rung. This read
      // `real?.floor?.stage` -- a field the reading does not have -- and fell
      // back to `verdict.judgement.stage`, which stopped existing when the stage
      // came off the verdict questionnaire. So it was always null and the ladder
      // never marked the rung the site had reached.
      // What that stage is called now, so a reading stored under a name the
      // stage has since been renamed from still marks its rung on the ladder.
      floorStage:
        liveStage(real?.floor?.headline_stage || real?.floor?.whole_building_stage) || null,
      gates: [refused ? 1 : -1, needsReview ? 2 : -1].filter((one) => one > 0),
      // The ANCHOR's identity, so the card under station 01 names the same
      // photograph the other three steps are about. It used to prefer the intake
      // row's id and fall back to the newest run's `dh_id`, which is how two
      // different photographs came to be named on one screen.
      label:
        real?.anchor?.image_id?.slice(0, 12) ||
        (real?.anchor?.dh_id ? `DH-${real.anchor.dh_id}` : "no photo yet"),
    };
  }, [real]);

  const pathRef = useRef(null);
  const tokenRef = useRef(0);
  const pathLenRef = useRef(0);
  const marksRef = useRef(null);
  const decideResolverRef = useRef(null);
  // Read inside `play`, which must not be rebuilt every time the facts change --
  // its identity is a dependency of the effect that starts it, and rebuilding it
  // mid-run would restart the animation.
  const gatesRef = useRef([]);
  const sleepTimerRef = useRef(null);
  const rafRef = useRef(null);

  useEffect(() => {
    gatesRef.current = facts.gates;
  }, [facts.gates]);

  // How far the pipeline ACTUALLY got, so the walk can stop there. Kept in a ref
  // for `gatesRef`'s reason: `play` reads it once at the top of a run and must
  // not be rebuilt every time the number changes.
  const reachedRef = useRef(0);
  useEffect(() => {
    reachedRef.current = facts.reached;
  }, [facts.reached]);

  const measurePath = useCallback(() => {
    const el = pathRef.current;
    if (!el || !el.getTotalLength) return false;
    const len = el.getTotalLength();
    if (!len) return false;
    pathLenRef.current = len;

    const N = 700;
    const pts = [];
    for (let i = 0; i <= N; i++) {
      const l = (len * i) / N;
      const p = el.getPointAtLength(l);
      pts.push([l, p.x, p.y]);
    }
    marksRef.current = CENTERS.map(([cx, cy]) => {
      let best = 0;
      let bd = Infinity;
      for (const [l, x, y] of pts) {
        const d = (x - cx) * (x - cx) + (y - cy) * (y - cy);
        if (d < bd) {
          bd = d;
          best = l;
        }
      }
      return best;
    });
    return true;
  }, []);

  const wait = useCallback((ms) => {
    return new Promise((r) => {
      sleepTimerRef.current = setTimeout(r, ms);
    });
  }, []);

  const tween = useCallback((ms, currentToken, fn) => {
    return new Promise((resolve) => {
      const t0 = performance.now();
      const step = (now) => {
        if (currentToken !== tokenRef.current) return resolve();
        const k = Math.min(1, (now - t0) / ms);
        fn(ease(k));
        if (k < 1) {
          rafRef.current = requestAnimationFrame(step);
        } else {
          resolve();
        }
      };
      rafRef.current = requestAnimationFrame(step);
    });
  }, []);

  const ride = useCallback(
    (from, to, ms, currentToken) => {
      return tween(ms, currentToken, (e) => {
        const el = pathRef.current;
        if (!el) return;
        const l = from + (to - from) * e;
        const p = el.getPointAtLength(l);
        setTx(p.x);
        setTy(p.y);
        setProg(l / pathLenRef.current);
      });
    },
    [tween]
  );

  const dock = useCallback(
    (from, to, ms, currentToken) => {
      return tween(ms, currentToken, (e) => {
        setTx(from[0] + (to[0] - from[0]) * e);
        setTy(from[1] + (to[1] - from[1]) * e);
      });
    },
    [tween]
  );

  const waitForDecision = useCallback(() => {
    return new Promise((resolve) => {
      decideResolverRef.current = resolve;
    });
  }, []);

  const play = useCallback(async () => {
    const t = ++tokenRef.current;
    clearTimeout(sleepTimerRef.current);
    decideResolverRef.current = null;

    if (!marksRef.current && !measurePath()) return;
    const alive = () => t === tokenRef.current;

    setDone([false, false, false, false]);
    setBusy(-1);
    setPhase("");
    setPopping(-1);
    setHeld(-1);
    setBlocked(false);
    setAttempt(1);
    setPlaying(true);
    setFinished(false);
    setShowToken(true);
    setTx(PARKS[0][0]);
    setTy(PARKS[0][1]);
    setProg(marksRef.current[0] / pathLenRef.current);

    await wait(350);

    let cur = 0;
    let i = 0;
    // Where the pipeline actually stopped, not a fixed pair. A photograph the
    // front door let through has no intake gate to hold at, and animating one
    // would be inventing a review that never happened.
    const gatesList = gatesRef.current;
    // **The walk stops where the evidence stops.** `facts.reached` was computed
    // and never read: the loop ran `while (i < 4)` and ticked all four stations
    // whatever the data said, so an upload with no stage reading still showed
    // step 04 "cleared" with a tick. That is invented progress on a screen whose
    // whole point is that it animates a real run -- the same fabrication its
    // docstring says the hard-coded photo and confidence were removed for.
    //
    // Station `i` has something behind it when `i < reached`: 1 is the decoy row,
    // 2 the intake check, 3 the verdict, 4 the floor reading.
    const limit = Math.max(0, Math.min(4, reachedRef.current));

    while (i < limit) {
      if (!alive() || !pathRef.current) return;

      if (cur !== i) {
        const a0 = pathRef.current.getPointAtLength(marksRef.current[cur]);
        const a1 = pathRef.current.getPointAtLength(marksRef.current[i]);
        await dock(PARKS[cur], [a0.x, a0.y], 420, t);
        if (!alive()) return;
        await ride(marksRef.current[cur], marksRef.current[i], 1500, t);
        if (!alive()) return;
        await dock([a1.x, a1.y], PARKS[i], 520, t);
        if (!alive()) return;
        cur = i;
      }

      setBusy(i);
      setPhase("working");
      await wait(WORK_DURATIONS[i]);
      if (!alive()) return;

      if (gatesList.includes(i)) {
        setPhase("held");
        setHeld(i);
        const ok = await waitForDecision();
        if (!alive()) return;
        if (!ok) {
          // **Both gates STOP here, and the intake gate used to be the
          // exception.** It reset to step 0 and rode the same photograph round
          // again -- but nothing had been re-filed, `facts` was untouched, and an
          // intake refusal is a property of THAT photograph: illegible is
          // illegible. So the second pass met the same gate for the same reason,
          // and the third, incrementing `attempt` for ever while claiming to have
          // deployed something.
          //
          // "Deploy again" now means what it says: `handleReject` asks for a
          // FRESH photograph, and filing one calls `play()` again, which reruns
          // from step 0 against the new row with its own gates.
          setBusy(-1);
          setPhase("");
          setHeld(i);
          setBlocked(true);
          setPlaying(false);
          setFinished(true);
          return;
        }
        setPhase("working");
        setHeld(-1);
        await wait(900);
        if (!alive()) return;
      }

      setDone((prev) => {
        const next = [...prev];
        next[i] = true;
        return next;
      });
      setBusy(-1);
      setPhase("");
      setPopping(i);
      await wait(620);
      if (!alive()) return;
      setPopping(-1);
      i += 1;
    }

    setPlaying(false);
    setFinished(true);
  }, [dock, measurePath, ride, wait, waitForDecision]);

  // Read the pipeline BEFORE animating it. On mount only, and free: every row
  // was paid for when the photograph went through.
  useEffect(() => {
    load();
  }, [load]);

  // Then play, once. `loading` gates the start rather than being a dependency of
  // `play`, so a refetch does not restart a run half way through.
  const startedRef = useRef(false);
  useEffect(() => {
    if (loading || startedRef.current) return undefined;
    startedRef.current = true;
    const timer = setTimeout(() => {
      measurePath();
      play();
    }, 400);
    return () => clearTimeout(timer);
  }, [loading, measurePath, play]);

  useEffect(() => {
    return () => {
      tokenRef.current++;
      clearTimeout(sleepTimerRef.current);
      if (rafRef.current) cancelAnimationFrame(rafRef.current);
    };
  }, []);

  const settle = useCallback((ok) => {
    if (decideResolverRef.current) {
      const resolver = decideResolverRef.current;
      decideResolverRef.current = null;
      resolver(ok);
    }
  }, []);

  /**
   * The two gates write to two different places, because they are two different
   * decisions and only one of them existed before this screen.
   *
   *   step 02  the field executive objecting to a refusal of their OWN
   *            photograph -> POST /intake/{id}/challenge. It does NOT un-refuse
   *            it: the verdict stands and the objection is recorded beside it,
   *            which is what makes the objections queue a list the rules can be
   *            re-fitted from.
   *   step 03  head office clearing a flag raised about somebody ELSE's
   *            photograph -> POST /review/{image_id}. A person cannot clear a
   *            flag about themselves, which is why these are not one button.
   *
   * The animation advances only after the decision and its authoritative read
   * succeed. A pair approval does not release a photograph from head office.
   */
  const handleDecision = useCallback(async (approved) => {
    if (decisionPendingRef.current) return;
    const at = held;
    const run = tokenRef.current;
    setWriteNote("");
    if (at === 2 && !reviewNote.trim()) {
      setWriteNote("Enter a reason for the review decision.");
      return;
    }
    decisionPendingRef.current = true;
    setDecisionPending(true);
    try {
      if (at === 2) {
        const result = await decideWorkflowPhotoReview({
          baseUrl,
          imageId: real?.flow?.image_id || real?.anchor?.image_id,
          subject: real?.flow?.subject ?? subject?.subject ?? "",
          approved,
          note: reviewNote,
        });
        if (run !== tokenRef.current) return;
        setReal((current) => ({ ...current, flow: result.flow, review: result.review }));
        setWriteNote(approved ? "Photo approval recorded." : "Flag upheld and decision recorded.");
        setReviewNote("");
      } else if (at === 1 && approved && facts.intake?.intake_id) {
        await challengeIntake(
          baseUrl,
          facts.intake.intake_id,
          "Challenged from the Workflow screen: the photograph is of the site as filed.",
          "field executive",
        );
        if (run !== tokenRef.current) return;
        setWriteNote("Objection recorded against the refusal. The verdict itself stands.");
      } else if (at === 1 && !approved) {
        // Nothing is written, and that is correct: a refusal the FE accepts is
        // not a record to amend, it is a photograph to retake. What this cannot
        // do is re-run the SAME one -- see the note in `play`.
        setWriteNote(
          "Sent back. Choose a fresh photograph to deploy; the refused one cannot pass "
            + "the same check twice.",
        );
        pickRef.current?.click();
      } else {
        throw new Error("No saved row is available for this step.");
      }
      settle(approved);
    } catch (exc) {
      setWriteNote(`Could not record that: ${exc.message || exc}`);
    } finally {
      decisionPendingRef.current = false;
      setDecisionPending(false);
    }
  }, [baseUrl, facts, held, real, reviewNote, settle, subject]);

  const handleApprove = useCallback(() => handleDecision(true), [handleDecision]);
  const handleReject = useCallback(() => handleDecision(false), [handleDecision]);

  /**
   * Deploy: the one control on this screen that spends money.
   *
   * It asks for a photograph, because a deploy needs one. This used to POST a
   * `note` and nothing else, and `POST /decoy/uploads` answers that with a 400 --
   * "Supply the link to the photograph, or the photograph itself" -- so the
   * button caught the error, printed it in small grey text and never filed
   * anything. Measured against the live route, not inferred.
   *
   * The filing itself is `uploadOne`, which forces the upload and pins it to the
   * sandbox's fixed place. One code path, so Deploy and Upload cannot diverge
   * again.
   */
  const deploy = useCallback(() => {
    setWriteNote("");
    pickRef.current?.click();
  }, []);

  /**
   * Upload one photograph off this machine and put it through the whole pipeline.
   *
   * **Always forced.** A photograph off a phone carries no dealer number and no
   * GPS -- there is no `dealerhistory` row behind it -- and without forcing, the
   * watcher narrows to one account kind, finds this row is on no account at all
   * and skips it in silence. Forcing also files it at the sandbox's own fixed
   * place, so it is compared against the forced uploads already filed there
   * rather than against nothing.
   *
   * `lookup: false` because there is nothing to look up: the row is a file, not a
   * link, so the four-second unindexed scan of 3.3M rows would be spent to
   * discover that.
   */
  const uploadOne = useCallback(async (file) => {
    if (!file) return;
    setUploading(true);
    setWriteNote("");
    try {
      const body = await fileDecoyUpload(baseUrl, {
        file,
        force: true,
        lookup: false,
        note: "Uploaded from the Workflow screen",
      });
      await load();
      setWriteNote(
        body?.notes?.length
          ? `Filed. ${body.notes[0]}`
          : "Filed. The intake queue picks it up when the intake switch is on.",
      );
      // A new photograph is a new run. `play()` bumps the token, so whatever the
      // last run was waiting on is abandoned, and it re-reads `gatesRef` -- which
      // the effect above has already refreshed from the new `facts` -- so the
      // gates animated are this upload's and not the refused one's.
      play();
    } catch (exc) {
      setWriteNote(`Could not file it: ${exc.message || exc}`);
    } finally {
      setUploading(false);
      // Cleared so choosing the SAME file again still fires a change event.
      if (pickRef.current) pickRef.current.value = "";
    }
  }, [baseUrl, load, play]);

  // Node styling helper
  const getNodeStyle = (i) => {
    const isDone = done[i];
    const isBusy = busy === i;
    const isHeldHere = held === i;
    const isPopping = popping === i;

    if (isHeldHere && blocked) {
      return {
        rim: "var(--border)",
        dash: "rgba(180,83,9,.3)",
        plate: "rgba(180,83,9,.12)",
        icon: "#b45309",
        label: "var(--foreground)",
        chipBg: "var(--card)",
        chipFg: "#b45309",
        shadow: "0 6px 16px rgba(0,0,0,.08)",
        spin: 0,
        burst: "none",
        pop: "none",
        tick: 0,
        tickScale: 0.5,
        status: getGateInfo(i).stopped,
        statusFg: "#b45309",
        statusOn: 1,
      };
    }
    if (isHeldHere) {
      return {
        rim: "#e0b877",
        dash: "rgba(180,83,9,.4)",
        plate: "rgba(180,83,9,.10)",
        icon: "#b45309",
        label: "var(--foreground)",
        chipBg: "var(--card)",
        chipFg: "#b45309",
        shadow: "0 0 0 10px rgba(180,83,9,.08), 0 8px 20px rgba(0,0,0,.12)",
        spin: 0,
        burst: "none",
        pop: "none",
        tick: 0,
        tickScale: 0.5,
        status: getGateInfo(i).waiting,
        statusFg: "#b45309",
        statusOn: 1,
      };
    }
    if (isBusy) {
      return {
        rim: "var(--primary)",
        dash: "var(--primary)",
        plate: "rgba(234,130,75,.12)",
        icon: "var(--primary)",
        label: "var(--foreground)",
        chipBg: "var(--card)",
        chipFg: "var(--primary)",
        shadow: "0 0 0 10px rgba(234,130,75,.08), 0 8px 20px rgba(0,0,0,.12)",
        spin: 1,
        burst: "none",
        pop: "none",
        tick: 0,
        tickScale: 0.5,
        status: "checking…",
        statusFg: "var(--primary)",
        statusOn: 1,
      };
    }
    if (isDone) {
      return {
        rim: "var(--primary)",
        dash: "rgba(234,130,75,.3)",
        plate: "var(--primary)",
        icon: "#ffffff",
        label: "var(--foreground)",
        chipBg: "var(--card)",
        chipFg: "var(--muted-foreground)",
        shadow: "0 6px 16px rgba(0,0,0,.08)",
        spin: 0,
        burst: isPopping ? "wf-burst .62s ease-out" : "none",
        pop: isPopping ? "wf-pop .58s cubic-bezier(.34,1.56,.64,1)" : "none",
        tick: 1,
        tickScale: 1,
        status: "cleared",
        statusFg: "var(--muted-foreground)",
        statusOn: 1,
      };
    }
    return {
      rim: "var(--border)",
      dash: "var(--border)",
      plate: "var(--subtle)",
      icon: "var(--muted-foreground)",
      label: "var(--muted-foreground)",
      chipBg: "var(--card)",
      chipFg: "var(--muted-foreground)",
      shadow: "0 4px 12px rgba(0,0,0,.04)",
      spin: 0,
      burst: "none",
      pop: "none",
      tick: 0,
      tickScale: 0.5,
      status: "waiting",
      statusFg: "var(--muted-foreground)",
      statusOn: 0,
    };
  };

  const n0 = getNodeStyle(0);
  const n1 = getNodeStyle(1);
  const n2 = getNodeStyle(2);
  const n3 = getNodeStyle(3);

  const stepNames = ["Deploy", "Valid upload check", "Fraud check", "Floor + Requirements Stage"];
  const atIndex = busy >= 0 ? busy : held >= 0 && !blocked ? held : done.lastIndexOf(true);
  const isReviewing = phase === "held";
  const gateInfo = held >= 0 ? getGateInfo(held) : null;

  let statusText = "Ready";
  if (blocked) {
    statusText = `Stopped at ${stepNames[held].toLowerCase()}`;
  } else if (isReviewing && gateInfo) {
    statusText = `Waiting on ${gateInfo.actor} verification`;
  } else if (finished) {
    // Counted against `stepNames`, not against a literal 4. The pipeline had four
    // stages when this line was written and now has six -- so a hard-coded 4 said
    // "all four stages cleared" about a photograph that had cleared four of six,
    // and would have gone on saying it however many more were added. The count
    // that is true is the number of steps actually being drawn.
    statusText =
      facts.reached >= stepNames.length
        ? `All ${stepNames.length} stages cleared ✓`
        // Not a failure and not a gate -- the pipeline simply has not produced
        // this stage for this upload yet, and saying "cleared" would be a claim
        // about work nobody did.
        : `Reached ${stepNames[Math.max(0, facts.reached - 1)].toLowerCase()} — nothing filed for the rest yet`;
  } else if (playing) {
    statusText = (atIndex >= 0 ? stepNames[atIndex] : "Starting…") + (attempt > 1 ? ` · attempt ${attempt}` : "");
  }

  const drawnLength = pathLenRef.current ? pathLenRef.current * prog : 0;

  return (
    <div className="flex flex-col gap-6">
      {/* Section Container */}
      <div className="rounded-2xl border border-border/80 bg-card shadow-xs overflow-hidden">
        {/* Header */}
        <div className="flex items-center justify-between gap-4 flex-wrap px-6 py-4 border-b border-border bg-card">
          <div className="flex items-center gap-3">
            <span className="font-semibold text-sm text-foreground">
              {subject?.label
                ? `What happened to ${subject.label}`
                : "What happens to a visit photo"}
            </span>
            <span className="text-xs text-muted-foreground font-mono">({statusText})</span>
          </div>
          <div className="flex items-center gap-2 flex-wrap">
            {/* The small button out to the decoy list. Filing from there comes
                back here, so a photograph can be watched through the pipeline it
                was just put into -- see DecoyPage's `returnTo`. */}
            {/* Filing is a DECOY-only act, so these are not on the live screen.
                Nothing can make an upload arrive on the CRM's own table -- this
                service holds SELECT on it and nothing else, which is the whole
                reason the decoy table exists. A Deploy button there would be a
                control that cannot work. */}
            {onNavigate && (
              <GhostButton
                onClick={() => onNavigate("decoy", { returnTo: "workflow" })}
                title="File a photograph on the decoy list, then come back here to watch it"
              >
                File a photo →
              </GhostButton>
            )}
            {(
              <GhostButton
                onClick={deploy}
                busy={uploading}
                disabled={uploading || !live}
                title="Choose a photograph and put it through the real pipeline."
              >
                {uploading ? "Filing…" : "Deploy a photo"}
              </GhostButton>
            )}
            <GhostButton
              onClick={async () => {
                await load();
                play();
              }}
              title="Re-read the pipeline and replay the animation over what it says now"
            >
              <svg className="w-3.5 h-3.5 mr-1.5 inline" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
                <path d="M3 12a9 9 0 1 0 3-6.7" />
                <polyline points="3 4 3 9 8 9" />
              </svg>
              Replay
            </GhostButton>
          </div>
        </div>

        {/* What the screen is reading, and what it wrote. Both matter: an
            animation over no data would otherwise look identical to one over a
            clean run. */}
        {!loading && real?.mismatched?.length > 0 && (
          <div className="mx-6 mt-4 p-3 rounded-2xl border border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300 text-xs">
            <span className="font-semibold">Left out: {real.mismatched.join(", ")}.</span>{" "}
            {real.mismatched.length === 1 ? "It belongs" : "They belong"} to a different
            photograph from the one this screen is following, so {real.mismatched.length === 1
              ? "it is"
              : "they are"} not drawn. Four steps are only worth reading when all four are
            about one upload.
          </div>
        )}
        {(loading || loadError || writeNote || (!loading && facts.reached === 0)) && (
          <div className="px-6 py-3 border-b border-border bg-muted/30 text-xs flex flex-col gap-1">
            {loading && (
              <span className="text-muted-foreground">Reading the pipeline…</span>
            )}
            {loadError && (
              <span className="text-destructive">
                Could not read the pipeline: {loadError}
              </span>
            )}
            {!loading && !loadError && facts.reached === 0 && (
              <span className="text-muted-foreground">
                Nothing has been through the pipeline yet, so the steps below animate the
                shape of it and report no readings. Press <strong>Deploy</strong>, or file a
                photo on the decoy list, and this becomes a real run.
              </span>
            )}
            {writeNote && <span className="text-foreground">{writeNote}</span>}
          </div>
        )}

        {/* Canvas Area */}
        <div className="p-6 md:p-8 flex flex-col items-center">
          <div className="relative w-full max-w-[1180px] aspect-[1180/1080] rounded-2xl bg-subtle/40 border border-border overflow-hidden">
            {/* SVG S-curve Path */}
            <svg viewBox="0 0 1180 1080" className="absolute inset-0 w-full h-full overflow-visible pointer-events-none" aria-hidden="true">
              <path
                d={SVG_PATH_D}
                fill="none"
                stroke="var(--border)"
                strokeWidth="3"
                strokeLinecap="round"
                strokeDasharray="4 14"
              />
              <path
                ref={pathRef}
                d={SVG_PATH_D}
                fill="none"
                stroke="var(--primary)"
                strokeWidth="3.5"
                strokeLinecap="round"
                style={{ strokeDasharray: pathLenRef.current ? `${drawnLength} ${pathLenRef.current}` : "0 1" }}
              />
            </svg>

            {/* Traveling Photo Token */}
            <div
              className="absolute pointer-events-none transition-opacity duration-300 z-10"
              style={{
                left: `${(tx / 1180) * 100}%`,
                top: `${(ty / 1080) * 100}%`,
                transform: "translate(-50%, -50%)",
                opacity: showToken ? 1 : 0,
              }}
            >
              <div className="relative w-20 p-1.5 pb-3 rounded-2xl bg-card border border-border shadow-xl transform -rotate-6">
                <div className="h-12 rounded bg-muted grid place-items-center overflow-hidden">
                  <svg viewBox="0 0 24 24" className="w-6 h-6 text-muted-foreground" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
                    <rect x="3" y="4.5" width="18" height="15" rx="2" />
                    <circle cx="8.5" cy="10" r="1.6" />
                    <path d="M21 16.5 15.5 11 5 19.5" />
                  </svg>
                </div>
                <span className="block text-[8px] font-mono text-center text-muted-foreground mt-1 truncate">
                  {facts.label}
                </span>
              </div>
            </div>

            {/* 001 */}
            <Station
              n={n0}
              step="01"
              title="Deploy"
              chip="Decoy upload"
              left="14.41%"
              top="12.96%"
              onClick={() => setOpenModal(0)}
            >
              <svg viewBox="0 0 24 24" className="w-8 h-8 md:w-9 md:h-9" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M3 13.5h5l1.5 2.5h5L16 13.5h5" />
                    <path d="M3 13.5V19a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-5.5" />
                    <path d="M12 3v7.5" />
                    <polyline points="9 7.5 12 10.5 15 7.5" />
                  </svg>
            </Station>

            {/* The one-click upload, beside 01. A SIBLING of the node above and
                not a child of it: that node is a <button>, and a button nested
                in a button is invalid markup whose inner control stops taking
                clicks in some browsers. Same `left`/`top` as the node with a
                bigger Y offset, so it tracks the node if the layout moves. */}
            <input
              ref={pickRef}
              type="file"
              accept="image/*"
              hidden
              onChange={(event) => uploadOne(event.target.files?.[0])}
            />
            <button
              type="button"
              onClick={() => pickRef.current?.click()}
              disabled={uploading}
              title="Upload a photograph from this machine and run it — always forced, filed at the sandbox's fixed place"
              aria-label="Upload a photograph as a forced decoy"
              className="absolute z-30 inline-flex items-center gap-1.5 h-7 px-2.5 rounded-full
                border border-border bg-card text-[11px] font-medium text-muted-foreground
                cursor-pointer transition-colors hover:border-primary/50 hover:text-primary
                disabled:opacity-50 disabled:cursor-not-allowed
                focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring/40"
              style={{ left: "14.41%", top: "12.96%", transform: "translate(-50%, 96px)" }}
            >
              {uploading ? (
                <>
                  <Spinner />
                  Filing…
                </>
              ) : (
                <>
                  <svg viewBox="0 0 24 24" className="w-3.5 h-3.5" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M12 16V4" />
                    <polyline points="8 8 12 4 16 8" />
                    <path d="M4 16v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2" />
                  </svg>
                  Upload
                </>
              )}
            </button>

            {/* 002 */}
            <Station
              n={n1}
              step="02"
              title="Valid upload check"
              chip="Intake gate"
              left="80.51%"
              top="29.63%"
              onClick={() => setOpenModal(1)}
            >
              <svg viewBox="0 0 24 24" className="w-8 h-8 md:w-9 md:h-9" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M20.88 18.09A5 5 0 0 0 18 9h-1.26A8 8 0 1 0 3 16.29" />
                    <polyline points="8.5 17 11.5 20 16 14.5" />
                  </svg>
            </Station>

            {/* 003 */}
            <Station
              n={n2}
              step="03"
              title="Fraud check"
              chip="Verdict"
              left="18.22%"
              top="57.41%"
              onClick={() => setOpenModal(2)}
            >
              <svg viewBox="0 0 24 24" className="w-8 h-8 md:w-9 md:h-9" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M12 2.75 4.75 5.5v6.1c0 4.3 3 8.2 7.25 9.65 4.25-1.45 7.25-5.35 7.25-9.65V5.5z" />
                    <path d="M9 12l2.2 2.2L15.5 10" />
                  </svg>
            </Station>

            {/* 004 */}
            <Station
              n={n3}
              step="04"
              title="Floor + Requirements Stage"
              chip="Stage detection"
              left="81.78%"
              top="81.48%"
              onClick={() => setOpenModal(3)}
            >
              <svg viewBox="0 0 24 24" className="w-8 h-8 md:w-9 md:h-9" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M3.5 19.5h4v-4h4v-4h4v-4h4" />
                    <path d="M7.5 19.5v-4M11.5 15.5v-4M15.5 11.5v-4" />
                    <circle cx="13.5" cy="9.5" r="1.4" />
                  </svg>
            </Station>

            {/* **The gate card, directly under the station it belongs to.**
                It used to render outside this box with `mt-6` and a
                `self-start`/`self-end` nudge, so it sat below the whole diagram
                and a reader had to work out which of four stations was waiting
                on them. Positioned off the same `CENTERS` the stations are, in
                the same 1180x1080 space, so it tracks its station if the layout
                moves.

                `-translate-x-1/2` centres it on the station; the +104px lifts it
                clear of the 128px node and its label. `max-w` rather than a
                fixed width so it does not overflow the box on a narrow screen. */}
            {isReviewing && gateInfo && held >= 0 && (
              <div
                className="absolute z-30 w-[min(20rem,42vw)] p-4 rounded-2xl border
                  border-amber-500/40 bg-card shadow-lg flex flex-col gap-3
                  animate-in fade-in slide-in-from-top-2"
                style={{
                  left: `${(CENTERS[held][0] / 1180) * 100}%`,
                  top: `${(CENTERS[held][1] / 1080) * 100}%`,
                  transform: "translate(-50%, 104px)",
                }}
              >
                <div className="flex items-center gap-2">
                  <span className="px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-600 dark:text-amber-400 font-mono text-[11px] font-bold">
                    {gateInfo.actor}
                  </span>
                  <span className="font-bold text-sm text-foreground">{gateInfo.title}</span>
                  <span className="ml-auto w-2 h-2 rounded-full bg-amber-500 animate-ping" />
                </div>
                <p className="text-xs text-muted-foreground leading-relaxed m-0">
                  {gateInfo.body}
                </p>
                {held === 2 && (
                  <label className="text-xs text-muted-foreground">
                    Reason for this decision
                    <textarea
                      value={reviewNote}
                      onChange={(event) => setReviewNote(event.target.value)}
                      disabled={decisionPending}
                      required
                      maxLength={1024}
                      rows={3}
                      placeholder="Explain why this photograph is approved or the flag is upheld."
                      className="mt-1 w-full rounded-xl border border-border bg-background p-2 text-foreground"
                    />
                  </label>
                )}
                <div className="flex gap-2">
                  <button
                    type="button"
                    onClick={handleApprove}
                    disabled={decisionPending || (held === 2 && !reviewNote.trim())}
                    className="flex-1 h-8 rounded-2xl bg-primary text-primary-foreground text-xs font-semibold hover:opacity-90 transition-opacity cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    {gateInfo.yes}
                  </button>
                  <button
                    type="button"
                    onClick={handleReject}
                    disabled={decisionPending || (held === 2 && !reviewNote.trim())}
                    className="flex-1 h-8 rounded-2xl border border-border bg-card text-muted-foreground text-xs font-medium hover:bg-muted transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    {gateInfo.no}
                  </button>
                </div>
              </div>
            )}
          </div>

        </div>
      </div>

      {/* Detail Modals for Each Step */}
      {openModal === 0 && (
        <Modal
          open={true}
          onClose={() => setOpenModal(null)}
          title="Decoy upload — what the watcher did with it"
          subtitle="Step 01 of the workflow"
          size="wide"
        >
          <div className="flex flex-col gap-5">
            {/* **These counters are the WATCHER's, not this sandbox's.** When the
                watcher is on the CRM's live table they count live uploads and
                live spend, and presenting them here as though they were the
                decoy's is what made this screen look like Auto watch. Said
                plainly rather than hidden: the numbers are still the truth about
                the watcher, they are simply not about this screen. */}
            {real?.watcher && !real?.watchingDecoy && (
              <div className="p-3 rounded-2xl border border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300 text-xs">
                <span className="font-semibold">The watcher is on the live table.</span>{" "}
                The counters below are its, and they count the CRM&apos;s uploads rather than
                the decoys filed here. Nothing on this screen&apos;s four steps comes from
                them — each step is scoped to the decoy above. Press <strong>Upload</strong> or{" "}
                <strong>Deploy</strong> to put the watcher on the decoy table.
              </div>
            )}
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
              <Stat
                label="Filed"
                value={num(real?.watcher?.detected)}
                note={real?.watchingDecoy ? "photos on the list" : "live uploads, not decoys"}
              />
              <Stat
                label="Checked"
                value={num(real?.watcher?.processed)}
                note="been through the pipeline"
              />
              <Stat
                label="Waiting"
                value={num(real?.watcher?.behind)}
                note="being worked through"
              />
            </div>

            <div className="p-4 rounded-2xl border border-border bg-muted/30 flex flex-col gap-3">
              <div className="flex items-center gap-2 flex-wrap">
                <span className="font-semibold text-sm">
                  {real?.watcher?.message ||
                    (real?.watcher?.running
                      ? "Watching for the next photo to be filed"
                      : "The watcher is not running")}
                </span>
                {real?.watcher?.current_dh_id != null && (
                  <Badge word="subtle">photo: DH-{real.watcher.current_dh_id}</Badge>
                )}
              </div>
              <p className="text-xs text-muted-foreground leading-relaxed m-0 border-l-2 border-primary/50 pl-3">
                Only the arrival is staged. The circle drawn around the photograph, the
                neighbours it is set against and the verdict saved for it all come from the
                real tables.
              </p>
              <div className="flex flex-wrap gap-2 pt-1">
                {(real?.anchor?.dealer_id || facts.verdict?.dealer_id) && (
                  <Badge word="none">
                    dealer:{" "}
                    <SubjectLabel
                      kind="dealer"
                      id={real?.anchor?.dealer_id || facts.verdict?.dealer_id}
                      name={real?.anchor?.dealer_name || facts.verdict?.dealer_name}
                    />
                  </Badge>
                )}
                {real?.watcher?.radius_m != null && (
                  <Badge word="none">radius: {Math.round(real.watcher.radius_m)} m</Badge>
                )}
                <Badge word="none">
                  watching: {real?.watcher?.account_type_title || real?.watcher?.source || "—"}
                </Badge>
              </div>
            </div>

            {onNavigate && (
              <div className="flex justify-end">
                {/* With `returnTo`, like the header button: somebody who leaves
                    step 01 to file a photo came to watch it go through, and
                    landing them on a list is the errand half done. */}
                <GhostButton
                  onClick={() => {
                    setOpenModal(null);
                    onNavigate("decoy", { returnTo: "workflow" });
                  }}
                >
                  Open Decoy Upload page →
                </GhostButton>
              </div>
            )}
          </div>
        </Modal>
      )}

      {openModal === 1 && (
        <Modal
          open={true}
          onClose={() => setOpenModal(null)}
          title="Intake gate — what the front door read"
          subtitle="Step 02 of the workflow"
          size="wide"
        >
          {/* **An empty form is not an answer.** With no intake check for this
              upload every row below reads "—" and the panel looks broken, so the
              absence is explained instead of drawn.

              The common reason is not a failure: the front door checks a
              photograph as it is INGESTED, and a photograph the corpus already
              holds is not ingested again. Measured on the live table -- 274
              checks, none of them for a `decoy://` link, because every decoy of
              an already-held photograph comes back `embedded: 0` with its
              vectors reused. The first filing of that photograph was checked;
              this one had nothing to check. */}
          {!facts.intake ? (
            <div className="flex flex-col gap-3">
              <p className="m-0 text-sm text-foreground/85 leading-relaxed">
                No intake check was recorded for this upload.
              </p>
              <p className="m-0 text-xs text-muted-foreground leading-relaxed">
                {(real?.decoy?.run?.embed_reused ?? real?.liveRun?.embed_reused) > 0
                  || (real?.decoy?.run?.embedded ?? real?.liveRun?.embedded) === 0 ? (
                  <>
                    The corpus already held this photograph, so it was not embedded again —
                    and the front door checks a photograph as it is ingested. The check ran
                    the first time this image was filed; there was nothing to re-check here.
                    That is not a pass and not a refusal.
                  </>
                ) : (
                  <>
                    Nothing has reached the front door for this upload yet. That is a
                    different state from a photograph that was checked and let through.
                  </>
                )}
              </p>
              {onNavigate && (
                <div className="flex justify-end pt-1">
                  <GhostButton onClick={() => { setOpenModal(null); onNavigate("intake"); }}>
                    Open Turned Away page →
                  </GhostButton>
                </div>
              )}
            </div>
          ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
            <div className="flex flex-col gap-2">
              <div className="w-full aspect-4/3 rounded-2xl border border-border bg-muted grid place-items-center text-muted-foreground overflow-hidden">
                {facts.intake?.has_photo ? (
                  <EvidenceImage
                    src={intakePhotoUrl(baseUrl, facts.intake.intake_id)}
                    alt="The photograph the front door looked at"
                    className="w-full h-full object-cover"
                  />
                ) : (
                  <svg viewBox="0 0 24 24" className="w-10 h-10" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
                    <rect x="3" y="4.5" width="18" height="15" rx="2" />
                    <circle cx="8.5" cy="10" r="1.6" />
                    <path d="M21 16.5 15.5 11 5 19.5" />
                  </svg>
                )}
              </div>
              <span className="text-[11px] text-muted-foreground">
                {facts.intake?.has_photo
                  ? "The thumbnail kept at check time — the original bytes are dropped as soon as the check answers."
                  : "No thumbnail was kept for this check, so there is nothing to show."}
              </span>
            </div>

            <div className="flex flex-col gap-4">
              <div>
                <span className="text-[11px] font-bold uppercase tracking-wider text-muted-foreground">Rules tripped</span>
                <p className="text-xs text-muted-foreground mt-1">
                  {(facts.intake?.reasons || []).length
                    ? facts.intake.reasons.join(", ")
                    : "None. No rule fired."}
                </p>
                {facts.intake?.intake_note && (
                  <p className="text-xs text-foreground mt-1 border-l-2 border-primary/50 pl-3">
                    {facts.intake.intake_note}
                  </p>
                )}
              </div>

              <div className="divide-y divide-border border-y border-border py-1">
                <Reading label="legibility" value={facts.intake?.legibility} />
                <Reading label="anything in frame" value={yesNo(facts.intake?.frame_has_content)} />
                <Reading label="shows construction" value={yesNo(facts.intake?.shows_construction)} />
                <Reading label="selfie framing" value={facts.intake?.selfie_framing} />
                <Reading label="building framing" value={facts.intake?.building_framing} />
                <Reading label="work framing" value={facts.intake?.work_framing} />
                <Reading
                  label="confidence"
                  value={
                    facts.intake?.confidence == null
                      ? null
                      : Number(facts.intake.confidence).toFixed(4)
                  }
                />
              </div>

              <div>
                <span className="text-[11px] font-bold uppercase tracking-wider text-muted-foreground">The free local look</span>
                <div className="divide-y divide-border border-y border-border py-1 mt-1">
                  <Reading label="verdict" value={facts.intake?.quality_status} />
                  <Reading label="blur" value={round1(facts.intake?.quality_blur)} />
                  <Reading label="brightness" value={round1(facts.intake?.quality_brightness)} />
                  <Reading label="pixels" value={facts.intake?.quality_pixels} />
                </div>
              </div>

              <div className="flex flex-wrap gap-2">
                <Badge word={facts.refused ? "flagged" : "clear"}>
                  {facts.intake?.verdict ? `verdict: ${facts.intake.verdict}` : "not checked yet"}
                </Badge>
                {facts.intake?.stage && (
                  <Badge word="none">decided by {facts.intake.stage}</Badge>
                )}
                <Badge word="none">tokens: {num(facts.intake?.total_tokens)}</Badge>
              </div>

              {facts.intake?.challenged && (
                <div className="p-3 rounded-2xl border border-border bg-muted/40 text-xs">
                  <span className="font-semibold">
                    {facts.intake.challenger || "Somebody"} says this refusal is wrong.
                  </span>
                  {facts.intake.challenge_reason && (
                    <p className="m-0 mt-1 text-muted-foreground">
                      {facts.intake.challenge_reason}
                    </p>
                  )}
                  <p className="m-0 mt-1 text-muted-foreground">
                    Recorded beside the verdict, which still stands.
                  </p>
                </div>
              )}

              {onNavigate && (
                <div className="flex justify-end pt-2">
                  <GhostButton onClick={() => { setOpenModal(null); onNavigate("intake"); }}>
                    Open Turned Away page →
                  </GhostButton>
                </div>
              )}
            </div>
          </div>
          )}
        </Modal>
      )}

      {openModal === 2 && (
        <Modal
          open={true}
          onClose={() => setOpenModal(null)}
          title="Verdict — what the model decided"
          subtitle="Step 03 of the workflow"
          size="wide"
        >
          <div className="flex flex-col gap-4">
            {!facts.verdict ? (
              <p className="text-xs text-muted-foreground m-0">
                No saved verdict yet. Nothing has been compared, so there is nothing here to
                report — which is a different state from a verdict of "no evidence".
              </p>
            ) : (
              <>
                {/* The flags first, in the words `verdict_model.FLAG_RULES`
                    defines them -- the same order and the same badges the
                    Verdict screen leads with. An empty list is NOT a pass, and
                    the sentence under it has to say so. */}
                <div className="flex flex-wrap items-center gap-1.5">
                  {(facts.verdict.flags || []).length > 0 ? (
                    facts.verdict.flags.map((flag) => (
                      <Badge key={flag.key} word="flagged">{flag.label}</Badge>
                    ))
                  ) : (
                    <Badge word="clear">Nothing flagged</Badge>
                  )}
                </div>

                {(facts.verdict.flags || []).length > 0 ? (
                  <div className="flex flex-col gap-3">
                    {facts.verdict.flags.map((flag) => (
                      <div key={flag.key} className="flex flex-col gap-1 border-l-2 border-primary/40 pl-3">
                        {facts.verdict.flags.length > 1 && (
                          <span className="text-sm font-semibold text-foreground">{flag.label}</span>
                        )}
                        {flag.detail && (
                          <span className="text-sm text-foreground/85 leading-relaxed">
                            {flag.detail}
                          </span>
                        )}
                      </div>
                    ))}
                  </div>
                ) : (
                  <p className="m-0 text-xs text-muted-foreground leading-relaxed">
                    Nothing flagged. Not proof the visit is genuine — none of the checks found
                    anything in these photos or nearby records.
                  </p>
                )}

                {/* **The photographs.** This modal used to draw a confidence
                    percentage and a row of badges and no pictures at all, on a
                    screen whose subject is whether two pictures are the same
                    picture. Same component the Verdict screen uses, so the two
                    cannot drift again. */}
                <PairView row={facts.verdict} baseUrl={baseUrl} />

                {/* How sure the model is, the sentence behind it, and where the
                    account is registered -- the same panel, off the same row. */}
                <JudgementPanel
                  judgement={facts.verdict.judgement}
                  band={facts.verdict.band}
                  verdict={facts.verdict.verdict}
                  decidedBy={facts.verdict.decided_by}
                  place={facts.verdict.dealer_place}
                  similarity={facts.verdict.similarity}
                />

                {(facts.verdict.judgement?.judge_gaps || []).length > 0 && (
                  <div className="p-3 rounded-2xl border border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300 text-xs">
                    <span className="font-semibold">Incomplete evidence.</span>{" "}
                    {facts.verdict.judgement.judge_gaps.join("; ")} A gap weakens the finding;
                    it is never itself a reason to suspect anything.
                  </div>
                )}

                <p className="text-[11px] text-muted-foreground m-0">
                  Similarity is reported, not judged.{" "}
                  {facts.verdict.similarity == null
                    ? "No similarity on file for this pair."
                    : `${Number(facts.verdict.similarity).toFixed(4)} against a ${Number(
                        facts.verdict.place_threshold ?? 0.9,
                      ).toFixed(4)} bar — decided by ${facts.verdict.decided_by || "the bars"}.`}
                </p>

                {facts.verdict.approved != null && (
                  <p className="text-[11px] text-muted-foreground m-0">
                    {facts.verdict.approved ? "Approved" : "Flag upheld"} by{" "}
                    {facts.verdict.approved_by || "a reviewer"}.
                  </p>
                )}
              </>
            )}

            {onNavigate && (
              <div className="flex justify-end pt-2">
                <GhostButton onClick={() => { setOpenModal(null); onNavigate("verdict"); }}>
                  Open Verdict page →
                </GhostButton>
              </div>
            )}
          </div>
        </Modal>
      )}

      {openModal === 3 && (
        <Modal
          open={true}
          onClose={() => setOpenModal(null)}
          title="Stage detection — where the site got to"
          subtitle="Step 04 of the workflow"
          size="wide"
        >
          <div className="flex flex-col gap-4">
            {/* The ladder in force, one step per rung -- however many there are. */}
            <div className="flex items-stretch gap-1.5 overflow-x-auto pb-2 scroll-thin">
              {(real?.ladder?.stages || []).map((rung, idx) => {
                const reached =
                  facts.floorStage && facts.floorStage === rung.stage;
                return (
                  <div
                    key={rung.stage}
                    className={`shrink-0 p-2.5 rounded-2xl border flex flex-col gap-1 min-w-28 ${
                      reached
                        ? "border-primary bg-primary/10 font-semibold text-primary"
                        : "border-border bg-subtle text-muted-foreground"
                    }`}
                  >
                    <span className="text-[10px] font-mono">
                      {idx + 1}/{real.ladder.stage_count || real.ladder.stages.length}
                    </span>
                    <span className="text-xs truncate">{rung.label}</span>
                    {/* Only where the service actually has a number. `stage_model`
                        refuses to invent one -- see its docstring -- and a
                        percentage written into this markup would be exactly the
                        fabrication it refuses. */}
                    <span className="text-[10px] font-mono">
                      {rung.completion_pct == null
                        ? "—"
                        : `${Math.round(rung.completion_pct)}%`}
                    </span>
                  </div>
                );
              })}
              {!(real?.ladder?.stages || []).length && (
                <p className="text-xs text-muted-foreground m-0">
                  The ladder could not be read from this deployment.
                </p>
              )}
            </div>

            {/* The ladder comes from `stage_model` and needs no database; the
                readings come from the stage database and do. Saying which is
                missing beats an empty panel that looks like "no work yet". */}
            {real?.stageReaderMissing && (
              <div className="p-3 rounded-2xl border border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300 text-xs">
                <span className="font-semibold">No stored readings.</span> The ladder above is
                the real one, but the stage database could not be read, so nothing is marked
                as reached. The rungs are still what this service can report.
              </div>
            )}

            {real?.ladder && !real.ladder.completion_configured && (
              <p className="text-[11px] text-muted-foreground m-0">
                No completion model is set (<code>STAGE_COMPLETION_PCT</code>), so every rung
                reports “—” rather than a percentage. That is the shipped state and it is
                deliberate: a number produced here would be indistinguishable, in a report,
                from one an engineer signed off.
              </p>
            )}

            {(real?.ladder?.off_ladder || []).length > 0 && (
              <p className="text-[11px] text-muted-foreground m-0">
                Off the ladder: {real.ladder.off_ladder.join(", ")}. Work on a building that
                already stands is not a point on the sequence for building one, and
                “indeterminate” is the model saying it cannot tell.
              </p>
            )}

            {/* **The reading for THIS upload, and nothing else.** Three figures
                used to sit here -- "4 of 7", "structural frame", "37", "31" --
                hard-coded in the markup and read from nothing, and the last two
                were corpus-wide counts besides. Same component the Stage
                detection screen draws a reading with, off the row scoped to this
                decoy's own link. */}
            {real?.floor ? (
              <>
                <FloorReadingHeading reading={real.floor} ladderSet={ladderSet} />
                <FloorReadingView
                  reading={real.floor}
                  ladderSet={ladderSet}
                  baseUrl={baseUrl}
                  photo={false}
                />
              </>
            ) : (
              <p className="text-xs text-muted-foreground m-0">
                No stage reading for this upload yet. That is not a reading of nothing: the
                stage read runs on uploads that reached a verdict and came back without a
                fraud finding, so a photograph still in the pipeline — or one held at an
                earlier step — has none. The ladder above is still the real one.
              </p>
            )}

            {onNavigate && (
              <div className="flex justify-end pt-2">
                <GhostButton onClick={() => { setOpenModal(null); onNavigate("stage"); }}>
                  Open Stage Detection page →
                </GhostButton>
              </div>
            )}
          </div>
        </Modal>
      )}
    </div>
  );
}
