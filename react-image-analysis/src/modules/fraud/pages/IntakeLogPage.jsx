import EvidenceImage from "../components/EvidenceImage.jsx";
/**
 * Turned away — the photos that never entered the corpus.
 *
 * The front door runs before a photo is worth embedding: one small model call
 * decides whether it is legible, of construction, not a selfie, and shows the
 * whole building. A refusal leaves no vector, no questionnaire and no scene row,
 * so `image_intake` is the only place it exists at all — without this screen a
 * photo that was sent back looks exactly like one nobody ever submitted.
 *
 * Opens on the refusals, because that is what anybody comes here for. Accepts are
 * one click away and are not padding: three of the five rules are POLICY rather
 * than fact, and how often a rule fired is only half of whether it is set right —
 * the other half is what the photos that passed looked like.
 *
 * **It is also where a refusal gets argued with.** The gate is the one decision in
 * this service with nobody in it: a photograph is sent back by arithmetic and a
 * third of a cent of model time, and the only party who was actually at the site
 * never gets a say. The objection recorded here is that say, and it now RELEASES
 * the photograph -- the verdict stands exactly as the gate reached it, because it
 * is the evidence the rules get re-fitted against and nothing on this screen may
 * touch it, and the photograph goes into `image_ingest_queue` all the same, to be
 * embedded and probed with the front door skipped.
 *
 * So an objection draws TWO facts and neither is allowed to stand for the other:
 * what the gate decided, which does not change, and how far the photograph got
 * afterwards, which comes from the queue and from nowhere on this page. Both are
 * three-state and null is not "no" in either -- see `ReleaseBadge` and
 * `QueueBadge`, which draw nothing at all where the row says nothing.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import VerdictExport from "../components/VerdictExport.jsx";
import ListPdf from "../components/ListPdf.jsx";
import { IntakePdfEntry, intakePdfNames } from "../components/ListPdfEntries.jsx";
import EmployeeCounts from "../components/EmployeeCounts.jsx";
import { FilterRow, ReportFrame, ReportPage, ViewSwitch } from "../components/ReportFrame.jsx";
import { intakeCsv } from "../lib/intakeCsv.js";
import { useListLoad } from "../lib/listLoad.js";
import { useReportFilters } from "../lib/useReportFilters.js";
import { useDropMissingOpen, useOpenParam } from "../lib/useOpenParam.js";
import { useDelayed } from "../lib/useDelayed.js";
import { ScreenSkeleton } from "../components/Skeleton.jsx";

import DataTable, { nextSort } from "../components/DataTable.jsx";
import { DealerName, ProjectName, UserName } from "../components/Subject.jsx";
import {
  Badge,
  Btn,
  Chip,
  ChoiceMenu,
  DealerSearch,
  Field,
  GhostButton,
  ImageFrame,
  Modal,
  MultiSelect,
  Notice,
  PageState,
  Segmented,
  Spinner,
  areaClass,
  fieldClass,
} from "../components/ui.jsx";
import {
  challengeIntake,
  findFieldUsers,
  getIntakeChecks,
  getIntakeEmployees,
  intakePhotoUrl,
  withdrawIntakeChallenge,
} from "../api.js";
import { EMPTY, count, humanize, shortDate } from "../lib/format.js";

const PAGE = 25;
const DEFAULT_FILTERS = { verdict: "reupload", reason: "", dealerId: "", postUser: "", states: [], offset: 0, pipelineState: "" };

const VERDICTS = [
  { value: "reupload", label: "Turned away" },
  { value: "accept", label: "Let through" },
  { value: "", label: "Everything" },
];

/** `accept` is outlined, never a tick: it means no rule fired, not that the
 *  photo is good. `error` is its own state — neither accepted nor refused. */
const VERDICT_TONE = { reupload: "flagged", accept: "clear", error: "none" };
const VERDICT_WORD = { reupload: "Turned away", accept: "Let through", error: "Check failed" };

/** Which layer decided. The free look at the bytes costs nothing; the model does. */
const STAGE_WORD = { quality: "local look", model: "model", disabled: "off" };

// What the SECOND phase has done with a released photograph, in two lengths: a
// word for the table, where the column has to fit beside a button, and a sentence
// for the overlay, where somebody is asking what actually happened to it.
//
// The tones are the ones this app already has rather than four new ones.
// `waiting` and `running` take the neutral badge because work in hand is not a
// finding; `done` takes `indexed`, whose documented meaning on the ingest log is
// exactly this -- the row landed in the index; and only a failed ingest takes the
// fault tone, because it is the only one of the four that is a fault.
const QUEUE_WORD = {
  waiting: "queued",
  running: "ingesting",
  done: "ingested",
  error: "ingest failed",
};
const QUEUE_TONE = { waiting: "near", running: "near", done: "indexed", error: "error" };
const QUEUE_NOTE = {
  waiting: "In the ingest queue, waiting for the worker to reach it.",
  running: "Being embedded and probed right now.",
  done: "Embedded and probed -- the photograph is in the corpus.",
  error: "The ingest was tried and failed. The row is kept so somebody can see why.",
};

// What a refusal is scanned for, and nothing else. The model's name, its
// confidence, what the call cost and what the free local look measured are all
// on the row — they are in the overlay, where somebody arguing about one
// refusal needs them. In the table they were four columns of machinery that
// pushed the photograph and the reason off the side of the screen.
const COLUMNS = [
  ["verdict", "badge", "Verdict"],
  ["primary_reason", "id", "Why"],
  // Only a challenged photograph with a verdict job still in the line has anything
  // here: how many jobs of that step are ahead of it.
  ["queue_note", "id", "After the door"],
  ["stage", "id", "Decided by"],
  // When the field user logged the visit, off `dealerhistory` -- and next to
  // "Checked", which is when this service looked at it. The two are months apart
  // on a backfilled row, and a screen showing only the second dates every
  // photograph to the day the batch ran.
  ["visit_date", "date", "Uploaded"],
  ["checked_at", "date", "Checked"],
  ["dealer", "id", "Dealer"],
  // The CRM site, where the account has exactly one -- see `ProjectName`.
  ["project", "id", "Project"],
  // Who was at the site. Absent from this table until now, which mattered more
  // here than anywhere else: the front door is the one decision in this service
  // with nobody in it, and the person whose photograph was sent back is the one
  // party with a say -- so a refusal that does not name them is a refusal
  // nobody can take up with anyone.
  //
  // `post_user` is filled on a minority of rows; the server recovers the rest
  // from the CRM by link. A row it cannot place shows a dash rather than a
  // number, because a photograph uploaded as a file genuinely has no visit.
  ["post_user", "id", "Logged by"],
  ["source_url", "id", "Photo"],
  ["message", "id", "Message"],
];

/** "Waiting for verdict, 3 ahead" -- or "" where the row has no verdict job pending. */
function verdictAheadText(ahead) {
  if (ahead === null || ahead === undefined) return "";
  return `Waiting for verdict, ${ahead} ahead`;
}

/** Where one check's picture comes from, or null when there is none to draw. */
function photoSrc(check, baseUrl) {
  if (check.has_photo) return intakePhotoUrl(baseUrl, check.intake_id);
  return check.source_url || null;
}

/**
 * One check's photograph at a fixed height, or a dash.
 *
 * `object-cover` and a fixed height rather than `contain`: this is a row in a
 * scan, and a column where every picture is a different shape is a column the
 * eye cannot run down. The overlay shows the whole frame uncropped, which is
 * where the framing actually has to be judged.
 */
function Thumb({ check, baseUrl, height = 32 }) {
  const src = photoSrc(check, baseUrl);
  if (!src) return <span className="text-muted-foreground">{EMPTY}</span>;
  return (
    <EvidenceImage
      src={src}
      alt=""
      loading="lazy"
      style={{ height: `${height}px` }}
      className="w-auto max-w-20 rounded-lg border border-border bg-subtle object-cover"
    />
  );
}

/**
 * The same rows as tiles: the photograph first, the verdict over it.
 *
 * A different question from the table's. The table is for *finding* a row —
 * sorted, filtered, every field on it. This is for reading a refusal RULE: two
 * dozen photographs at once is how you see that `building_incomplete` is firing
 * on ordinary site shots, and no column of text shows that.
 *
 * `auto-fill` rather than a fixed count, so the wall reflows instead of
 * scrolling sideways on a narrow window.
 */
function PhotoGrid({ checks, baseUrl, onOpen, emptyMessage }) {
  if (!checks.length) {
    return (
      <div className="px-6 py-7 text-center text-muted-foreground text-[13px]">
        {emptyMessage}
      </div>
    );
  }
  return (
    <div
      className="grid gap-3 p-6"
      style={{ gridTemplateColumns: "repeat(auto-fill, minmax(150px, 1fr))" }}
    >
      {checks.map((check) => {
        const src = photoSrc(check, baseUrl);
        return (
          <button
            key={check.intake_id}
            type="button"
            onClick={() => onOpen(check.intake_id)}
            title={check.primary_reason || check.verdict || ""}
            className="group flex flex-col gap-1.5 p-0 rounded-2xl border border-border bg-card
              overflow-hidden text-left cursor-pointer transition-colors
              hover:border-primary/50 focus-visible:outline-none focus-visible:border-ring
              focus-visible:ring-[3px] focus-visible:ring-ring/40"
          >
            <div className="relative w-full aspect-4/3 bg-subtle overflow-hidden">
              {src ? (
                <EvidenceImage
                  src={src}
                  alt=""
                  loading="lazy"
                  className="w-full h-full object-cover"
                />
              ) : (
                <span className="absolute inset-0 grid place-items-center text-[11px] text-muted-foreground">
                  no photo
                </span>
              )}
              <span className="absolute top-1.5 left-1.5">
                <Badge word={VERDICT_TONE[check.verdict || "error"] || "none"}>
                  {VERDICT_WORD[check.verdict || "error"] || humanize(check.verdict)}
                </Badge>
              </span>
            </div>
            <span className="px-2 pb-2 flex flex-col gap-px min-w-0">
              <span className="font-mono text-[11px] text-foreground/85 truncate">
                {check.primary_reason || "no rule fired"}
              </span>
              <span className="text-[10px] text-muted-foreground truncate">
                {check.visit_date ? `uploaded ${check.visit_date}` : shortDate(check.checked_at)}
              </span>
            </span>
          </button>
        );
      })}
    </div>
  );
}

/** One `label: value` line, drawn only when there is a value. */
function Line({ label, children }) {
  if (children === null || children === undefined || children === "") return null;
  return (
    <div className="flex items-baseline justify-between gap-3 py-1 border-b border-divider last:border-0">
      <span className="text-[11px] text-muted-foreground">{label}</span>
      <span className="font-mono text-[11px] text-foreground/85 text-right">{children}</span>
    </div>
  );
}

function yesNo(value) {
  if (value === null || value === undefined) return null;
  return value ? "yes" : "no";
}

/**
 * One check, opened from its row: the photograph, and everything read off it.
 *
 * **The photograph is only here when a link was kept.** A check on an uploaded
 * file records no `source_url` — the bytes were read, judged and dropped, which
 * is what makes a refusal cost one small call and leave nothing behind. So the
 * frame says so rather than showing a broken image, and the readings underneath
 * are the whole of what survives for those.
 */
function CheckDetail({ check, onClose, baseUrl, onPrev, onNext, loading, onNavigate }) {
  // Held open while the next page is fetched. Stepping off the end of a page
  // asks the server for the next one, and closing the overlay for that second
  // would throw somebody out of the thing they were reading.
  if (!check && loading) {
    return (
      <Modal open onClose={onClose} maxWidth="820px" title="Loading…">
        <div className="py-16 grid place-items-center gap-3 text-muted-foreground">
          <Spinner className="w-5 h-5" />
          <span className="text-xs">Fetching the next page.</span>
        </div>
      </Modal>
    );
  }
  if (!check) return null;
  const accepted = check.verdict === "accept";
  return (
    <Modal
      open
      onClose={onClose}
      onPrev={onPrev}
      onNext={onNext}
      maxWidth="820px"
      aside={
        /* The same photograph, followed through all four steps. A refused one is
           worth following too: the workflow shows where it stopped and why, which
           is the question somebody reading a refusal actually has. */
        onNavigate && check.image_id ? (
          <GhostButton
            size="sm"
            title="Follow this photograph through the whole pipeline"
            onClick={() =>
              onNavigate("workflow", {
                subject: {
                  image_id: check.image_id,
                  source_url: check.source_url || "",
                  comparison_ids: [],
                  label: check.dealer_name || "this photo",
                },
              })
            }
          >
            View in workflow →
          </GhostButton>
        ) : null
      }
      title={
        <span className="flex items-center gap-3 min-w-0">
          <Badge word={VERDICT_TONE[check.verdict || "error"] || "none"}>
            {VERDICT_WORD[check.verdict || "error"] || humanize(check.verdict)}
          </Badge>
          <span className="font-mono text-xs text-muted-foreground truncate">
            {check.primary_reason || (accepted ? "no rule fired" : EMPTY)}
          </span>
        </span>
      }
    >
      <div className="grid grid-cols-1 sm:grid-cols-[minmax(200px,280px)_minmax(0,1fr)] gap-5">
        <div className="flex flex-col gap-2 min-w-0">
          {/* The kept thumbnail first, and the original link only as a fallback:
              a refused upload has no link at all, and where there IS one the
              thumbnail still loads without a round trip to S3. */}
          <ImageFrame
            src={
              check.has_photo
                ? intakePhotoUrl(baseUrl, check.intake_id)
                : check.source_url || ""
            }
            alt=""
            maxHeight="340px"
          />
          {check.source_url ? (
            <a
              href={check.source_url}
              target="_blank"
              rel="noreferrer"
              className="font-mono text-[10px] text-primary hover:underline break-all"
            >
              {check.source_url}
            </a>
          ) : check.has_photo ? (
            <span className="text-[11px] text-muted-foreground">
              Uploaded as a file. This is the thumbnail kept at check time.
            </span>
          ) : (
            <span className="text-[11px] text-muted-foreground">
              No photo kept — this check was taken before thumbnails were stored.
            </span>
          )}
        </div>

        <div className="flex flex-col gap-4 min-w-0">
          {verdictAheadText(check.verdict_ahead) && (
            <Notice tone="ok">{verdictAheadText(check.verdict_ahead)}</Notice>
          )}
          {check.reasons?.length > 0 && (
            <div className="flex flex-col gap-1">
              <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                Rules tripped
              </span>
              <div className="flex flex-wrap gap-1.5">
                {check.reasons.map((rule) => (
                  <Badge key={rule} word={rule === check.primary_reason ? "flagged" : "none"}>
                    {humanize(rule)}
                  </Badge>
                ))}
              </div>
            </div>
          )}

          <div>
            <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
              What the model read
            </span>
            <Line label="legibility">{check.legibility}</Line>
            <Line label="anything in frame">{yesNo(check.frame_has_content)}</Line>
            <Line label="shows construction">{yesNo(check.shows_construction)}</Line>
            <Line label="selfie framing">{check.selfie_framing}</Line>
            <Line label="building framing">{check.building_framing}</Line>
            <Line label="work framing">{check.work_framing}</Line>
            <Line label="confidence">
              {check.confidence === null || check.confidence === undefined
                ? null
                : check.confidence.toFixed(4)}
            </Line>
            <Line label="note">{check.intake_note}</Line>
          </div>

          <div>
            <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
              The free local look
            </span>
            <Line label="verdict">{check.quality_status}</Line>
            <Line label="why">{check.quality_reason}</Line>
            <Line label="blur">
              {check.quality_blur === null || check.quality_blur === undefined
                ? null
                : check.quality_blur.toFixed(1)}
            </Line>
            <Line label="brightness">
              {check.quality_brightness === null || check.quality_brightness === undefined
                ? null
                : check.quality_brightness.toFixed(1)}
            </Line>
            <Line label="pixels">{check.quality_pixels}</Line>
          </div>

          <div className="flex flex-wrap gap-1.5">
            <Chip label="decided by">{STAGE_WORD[check.stage] || check.stage || EMPTY}</Chip>
            {check.visit_date && <Chip label="uploaded">{check.visit_date}</Chip>}
            <Chip label="checked">{shortDate(check.checked_at)}</Chip>
            {check.dealer_id && (
              <Chip label="dealer">
                <DealerName id={check.dealer_id} name={check.dealer_name} />
              </Chip>
            )}
            {check.post_user && (
              <Chip label="logged by">
                <UserName id={check.post_user} />
              </Chip>
            )}
            {/* Where the account is registered, not where the photo was taken. */}
            {check.dealer_place && <Chip label="registered">{check.dealer_place}</Chip>}
            {check.dh_id && <Chip label="visit">{check.dh_id}</Chip>}
            {check.intake_model && <Chip label="model">{check.intake_model}</Chip>}
            {check.total_tokens ? <Chip label="tokens">{count(check.total_tokens)}</Chip> : null}
            {check.truncated && <Badge word="near">answer was cut off</Badge>}
          </div>

          {check.message && (
            <p className="m-0 text-xs text-foreground/85 border-l-2 border-border pl-3">
              {check.message}
            </p>
          )}
        </div>
      </div>
    </Modal>
  );
}

export default function IntakeLogPage({ baseUrl, live, revision, onNavigate, challengedOnly = false }) {
  const [checks, setChecks] = useState([]);
  const [total, setTotal] = useState(0);
  const [verdictMix, setVerdictMix] = useState([]);
  const [enabled, setEnabled] = useState(true);
  const [saving, setSaving] = useState(true);
  const [reasonMix, setReasonMix] = useState([]);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  // Whether the first answer has come back. Every counter on this screen starts
  // at zero, so drawing it before then shows a complete, wrong report -- "0
  // turned away, 0 let through, nothing checked yet" -- that reads as a finding
  // rather than as a screen that has not loaded. Set once and never cleared:
  // later refreshes and filter changes redraw the numbers in place, and putting
  // the loading card back on every keystroke in the dealer box would be worse
  // than the stale figure it replaces.
  const [loaded, setLoaded] = useState(false);
  // A fetch is out. Only meaningful after the first one: before that the whole
  // screen is the loading card. Paging is a round trip to the database and the
  // rows on screen belong to the page you just left, so without this the table
  // sits there looking answered while the answer is still coming.
  const [busy, setBusy] = useState(false);

  const [{ verdict, reason, dealerId, postUser, states, offset, pipelineState }, setFilters] = useReportFilters(DEFAULT_FILTERS);
  const narrow = (patch) => setFilters((current) => ({ ...current, ...patch, offset: patch.offset ?? 0 }));
  const setOffset = (next) => narrow({ offset: next });
  const [stateMix, setStateMix] = useState([]);
  const [recentDealers, setRecentDealers] = useState([]);
  // `load` keys on this rather than on the array: a fresh `[]` every render would
  // rebuild the callback each time and the effect would refetch for ever.
  const stateKey = states.join(",");
  // Which page `checks` actually holds. Not the same as `offset`, which changes
  // the moment somebody pages: the two differ for exactly as long as a fetch is
  // out, and that gap is what tells a pending page turn whether its rows have
  // landed yet.
  const [loadedOffset, setLoadedOffset] = useState(0);
  // What the rows on screen were loaded for -- see VerdictPage's `listKey`.
  const listKey = [offset, verdict, reason, dealerId, postUser, stateKey, pipelineState].join("|");
  const [loadedKey, setLoadedKey] = useState("");
  // A step that ran off the end of the page: which page it is waiting for, and
  // which end of it to open when it arrives.
  const [stepTo, setStepTo] = useState(null);
  const [sort, setSort] = useState({ key: null, dir: "desc" });
  // The row whose photograph and readings are open. Held by id rather than by the
  // object, so a refresh behind the overlay reopens the fresh row instead of
  // pinning the one that was on screen when it was clicked.
  // In the URL (`?open=`), so Back from another screen reopens it.
  const [openId, setOpenId] = useOpenParam();
  // The same id, written synchronously. `openId` is only visible to the next
  // render, so two arrow presses inside one frame -- which is what holding the
  // key down does -- both read the index of the row BEFORE either of them, and
  // the second is silently lost. Every open goes through `openRow` so the ref
  // and the state cannot disagree.
  const openIdRef = useRef(null);
  const openRow = useCallback((id) => {
    openIdRef.current = id;
    setOpenId(id);
  }, []);
  // Seeded from the URL too: a row reopened by Back or a link is where the next
  // arrow press steps from, not row 0.
  useEffect(() => {
    openIdRef.current = openId;
  }, [openId]);
  // Table or wall. Kept in localStorage because it is a reading preference, not
  // a filter — somebody who works in the grid should not have to choose it again
  // every time they come back to the screen.
  const [view, setView] = useState(
    () => window.localStorage.getItem("vv.intakeView") || "list",
  );
  useEffect(() => window.localStorage.setItem("vv.intakeView", view), [view]);

  // The screen's filters as the list request sends them, shared with Export CSV
  // so the file is always the list on screen, every page of it.
  const listFilters = useMemo(
    () => ({
      pipeline_state: pipelineState || undefined,
      verdict: verdict || undefined,
      reason: reason || undefined,
      dealer_id: dealerId.trim() || undefined,
      post_user: postUser || undefined,
      // Repeated once per state by `query()`. Undefined when nothing is
      // chosen: `state=` would filter for the state whose id is blank.
      state: stateKey ? stateKey.split(",").map(Number) : undefined,
      // The Challenged view: only refusals somebody objected to.
      challenged: challengedOnly ? true : undefined,
    }),
    [pipelineState, verdict, reason, dealerId, postUser, stateKey, challengedOnly],
  );
  const findUsers = useCallback(
    (text, signal) => findFieldUsers(baseUrl, text, 8, signal).then((body) => body?.users || []),
    [baseUrl],
  );
  const load = useCallback(
    (signal) => {
      if (!live) return;
      setBusy(true);
      getIntakeChecks(baseUrl, { limit: PAGE, offset, ...listFilters }, signal)
        .then((body) => {
          setChecks(body.checks || []);
          setTotal(body.total || 0);
          setVerdictMix(body.verdict_mix || []);
          setReasonMix(body.reason_mix || []);
          setStateMix(body.state_mix || []);
          setRecentDealers(body.recent_dealers || []);
          setEnabled(body.enabled !== false);
          setSaving(body.saving !== false);
          setMessage(body.message || "");
          setError("");
          setLoaded(true);
          setLoadedOffset(offset);
          setLoadedKey(listKey);
        })
        .catch((exc) => {
          // `loaded` is deliberately NOT set here. A first load that failed has
          // no numbers to show, and the screen says so on its own card instead
          // of drawing zeroes with an error strip above them.
          if (exc.name !== "AbortError") setError(exc.message);
        })
        // Not cleared on abort: an aborted request has a live one behind it, and
        // clearing here would blink the spinner off between two keystrokes.
        .finally(() => {
          if (!signal?.aborted) setBusy(false);
        });
    },
    [baseUrl, live, offset, listFilters],
  );

  // At once when the screen opens; debounced after that, for the typing.
  useListLoad(load, revision);

  const byVerdict = Object.fromEntries(verdictMix.map((one) => [one.verdict, one.checks]));
  const refused = byVerdict.reupload || 0;
  const accepted = byVerdict.accept || 0;
  const errored = byVerdict.error || 0;
  const checked = refused + accepted + errored;

  // Anything narrowing the list away from what it opens on. `reason` is included
  // even though nothing on screen sets it any more: the API still takes it, and a
  // filter that cannot be cleared is worse than one that cannot be set.
  const filtered =
    verdict !== "reupload" || Boolean(reason) || Boolean(dealerId.trim()) || Boolean(postUser) || states.length > 0
    || Boolean(pipelineState);

  function clearFilters() {
    setFilters(DEFAULT_FILTERS);
  }

  // Only the states something is actually filed in. Empty until checks carry a
  // dealer number: a check written without one cannot be placed anywhere, and
  // the dropdown says so rather than offering states that match nothing.
  const stateOptions = stateMix.map((one) => ({
    value: one.state_id,
    label: one.label,
    note: one.dealers,
  }));

  // Where the open check sits in the page. By index rather than by id alone,
  // because the stepper needs its neighbours -- and it is recomputed from
  // `checks` on every load, so a refresh behind the overlay steps through the
  // fresh page rather than the one that was on screen when it was opened.
  const openAt = checks.findIndex((row) => row.intake_id === openId);
  // An `open` the loaded page does not hold (a stale link) closes.
  useDropMissingOpen(
    openId,
    checks.map((row) => row.intake_id),
    loaded && !busy && loadedKey === listKey && !stepTo,
    setOpenId,
  );
  const pages = Math.max(Math.ceil(total / PAGE), 1);
  const page = Math.floor(offset / PAGE);

  /**
   * Step one check, turning the page when the step runs off the end of it.
   *
   * The list is paged, so a stepper confined to the loaded rows stops every
   * twenty-five -- which is not what "next" means to somebody working through a
   * queue. Going off either end asks for the neighbouring page and remembers
   * which end of it to open: forwards lands on its first row, backwards on its
   * last, so the sequence reads the same as if the whole list were in hand.
   */
  function step(by) {
    const at = checks.findIndex((row) => row.intake_id === openIdRef.current);
    const next = at + by;
    if (next >= 0 && next < checks.length) {
      openRow(checks[next].intake_id);
      return;
    }
    const toPage = page + by;
    if (toPage < 0 || toPage >= pages) return;
    const toOffset = toPage * PAGE;
    setStepTo({ offset: toOffset, edge: by > 0 ? "first" : "last" });
    setOffset(toOffset);
  }

  // The page a step asked for has landed: open the end it was walking towards.
  // Keyed on `loadedOffset` rather than on `offset`, because `offset` changes
  // when the fetch STARTS -- resolving on that would open a row of the page
  // being left behind.
  useEffect(() => {
    if (!stepTo || loadedOffset !== stepTo.offset) return;
    if (!checks.length) {
      setStepTo(null);
      return;
    }
    const at = stepTo.edge === "first" ? 0 : checks.length - 1;
    openRow(checks[at].intake_id);
    setStepTo(null);
  }, [stepTo, loadedOffset, checks, openRow]);

  const rows = checks.map((row) => ({
    ...row,
    verdict: row.verdict || "error",
    primary_reason: row.primary_reason || EMPTY,
    queue_note: verdictAheadText(row.verdict_ahead) || EMPTY,
    stage: STAGE_WORD[row.stage] || row.stage || EMPTY,
    // The name alone. The number is what the row stores and what the dealer box
    // searches; a reviewer reads the name, and the cell is what they read.
    dealer: row.dealer_name || (row.dealer_id ? "unnamed dealer" : EMPTY),
  }));

  const columns = COLUMNS.map((column) => {
    if (column[0] === "verdict") {
      return [
        ...column.slice(0, 3),
        (row) => (
          <Badge word={VERDICT_TONE[row.verdict] || "none"}>
            {VERDICT_WORD[row.verdict] || humanize(row.verdict)}
          </Badge>
        ),
      ];
    }
    // The photograph itself rather than its link. A row is 44px, so the frame is
    // 32 — enough to tell a shop front from a house going up, which is the
    // question this screen is scanned for, and small enough that the table is
    // still a table.
    if (column[0] === "dealer") {
      return [
        ...column.slice(0, 3),
        (row) => <DealerName id={row.dealer_id} name={row.dealer_name} />,
      ];
    }
    if (column[0] === "project") {
      return [
        ...column.slice(0, 3),
        (row) => (
          <ProjectName id={row.project_id} dealerId={row.dealer_id} name={row.project_name} />
        ),
      ];
    }
    if (column[0] === "post_user") {
      return [
        ...column.slice(0, 3),
        (row) =>
          row.post_user ? (
            <UserName id={row.post_user} />
          ) : (
            <span className="text-muted-foreground">{EMPTY}</span>
          ),
      ];
    }
    if (column[0] === "source_url") {
      return [
        ...column.slice(0, 3),
        (row) => <Thumb check={row} baseUrl={baseUrl} height={32} />,
      ];
    }
    return column;
  });

  // Before the first answer: the card, not the screen. Placed after every hook,
  // so the order of hooks is the same on both branches.
  // Nothing for a fast first load; the screen's shape in shimmer for a slow one.
  const slowFirstLoad = useDelayed(!loaded && !error);
  if (!loaded) {
    return error ? (
      <PageState
        kind="database"
        title="The intake log did not load"
        detail={error}
        action="Try again"
        onRetry={() => load()}
      />
    ) : slowFirstLoad ? (
      <ScreenSkeleton label="Loading checks" />
    ) : null;
  }

  return (
    <ReportPage>
      <ReportFrame
        title="Every check"
        summary={[
          {
            label: "Turned away",
            value: count(refused),
            note: "never entered the corpus",
            danger: refused > 0,
          },
          { label: "Let through", value: count(accepted), note: "no rule fired" },
          { label: "Check failed", value: count(errored), note: "neither" },
          {
            label: "Refused",
            value: checked ? `${Math.round((refused / checked) * 100)}%` : EMPTY,
            note: "of everything checked",
          },
        ]}
        tabs={<Segmented options={VERDICTS} value={verdict} onChange={(next) => narrow({ verdict: next })} />}
        search={
          <DealerSearch
            value={dealerId}
            onChange={(next) => narrow({ dealerId: next })}
            options={recentDealers}
            findUsers={findUsers}
            user={postUser}
            userLabel={postUser ? <UserName id={postUser} /> : null}
            onUserChange={(next) => narrow({ postUser: next })}
          />
        }
        filters={
          <>
            <FilterRow label="Pipeline status">
              <ChoiceMenu
                options={[{ value: "held", label: "Held" }, { value: "released", label: "Released" }]}
                value={pipelineState}
                onChange={(next) => narrow({ pipelineState: next })}
                empty="All pipeline statuses"
              />
            </FilterRow>
            <FilterRow label="State">
              <MultiSelect
                options={stateOptions}
                value={states}
                onChange={(next) => narrow({ states: next })}
                empty="All states"
                word="states"
              />
            </FilterRow>
          </>
        }
        filterCount={[Boolean(pipelineState), states.length > 0].filter(Boolean).length}
        filtered={filtered}
        onClearFilters={clearFilters}
        // The status a Pipeline link carried stays in sight outside the closed
        // menu, as on Flagged pairs.
        chips={
          pipelineState
            ? [{
              key: "status",
              label: `Status: ${pipelineState === "held" ? "Held" : pipelineState === "released" ? "Released" : pipelineState}`,
              onClear: () => narrow({ pipelineState: "" }),
            }]
            : []
        }
        // One button per refusal rule, with how often it fired. No heading: the
        // words on the buttons say what they are.
        picks={
          reasonMix.length > 0
            ? reasonMix.map((one) => {
              const on = reason === one.reason;
              return (
                <GhostButton
                  key={one.reason}
                  size="sm"
                  active={on}
                  onClick={() => narrow({ reason: on ? "" : one.reason })}
                >
                  {humanize(one.reason)} · {count(one.checks)}
                </GhostButton>
              );
            })
            : null
        }
        actions={
          <GhostButton size="sm" onClick={() => load()}>
            Refresh
          </GhostButton>
        }
        exportCsv={
          <>
            <VerdictExport
              baseUrl={baseUrl}
              params={listFilters}
              fetchPage={getIntakeChecks}
              rowsKey="checks"
              toCsv={intakeCsv}
              tag={challengedOnly ? "challenged" : `turned-away${pipelineState ? `-${pipelineState}` : ""}`}
            />
            {/* The same list as one PDF, every entry with its photograph. */}
            <ListPdf
              baseUrl={baseUrl}
              params={listFilters}
              fetchPage={getIntakeChecks}
              rowsKey="checks"
              title={challengedOnly ? "Challenged" : (VERDICTS.find((one) => one.value === verdict) || VERDICTS[0]).label}
              subtitle={[
                reason && `Rule: ${humanize(reason)}`,
                dealerId.trim() && `IHB ${dealerId.trim()}`,
                postUser && `FE ${postUser}`,
                states.length > 0 && `States: ${stateOptions.filter((one) => states.includes(one.value)).map((one) => one.label).join(", ")}`,
                pipelineState && `Status: ${pipelineState === "held" ? "Held" : pipelineState === "released" ? "Released" : pipelineState}`,
              ].filter(Boolean).join(" · ")}
              tag={challengedOnly ? "challenged" : `turned-away${pipelineState ? `-${pipelineState}` : ""}`}
              names={intakePdfNames(baseUrl)}
              Entry={IntakePdfEntry}
              employeeOf={(row) => row.post_user}
              fetchEmployees={getIntakeEmployees}
            />
          </>
        }
        views={<ViewSwitch value={view} onChange={setView} views={["list", "grid", "employees"]} />}
        notices={[
          !enabled && {
            tone: "warn",
            text: <>Front door is off. Set <strong>INTAKE_ENABLED</strong> — nothing new is written.</>,
          },
          !saving && { tone: "warn", text: message || "Nothing is being kept." },
          error && { tone: "bad", text: error },
        ].filter(Boolean)}
        busy={busy}
        hint="One row per check, not per photo — a retaken photo is checked again."
        total={total}
        limit={PAGE}
        offset={offset}
        onOffset={setOffset}
        hideFooter={view === "employees"}
      >
        {view === "employees" ? (
          <EmployeeCounts
            baseUrl={baseUrl}
            fetch={getIntakeEmployees}
            params={listFilters}
            kind="intake"
            tag={challengedOnly ? "challenged-employees" : `turned-away-employees${pipelineState ? `-${pipelineState}` : ""}`}
          />
        ) : view === "grid" ? (
          <div className="max-h-[60vh] overflow-y-auto scroll-thin">
            <PhotoGrid
              checks={checks}
              baseUrl={baseUrl}
              onOpen={openRow}
              emptyMessage={
                saving
                  ? "Nothing checked yet."
                  : "Nothing is being kept, so there is nothing to show."
              }
            />
          </div>
        ) : (
          <DataTable
            columns={columns}
            rows={rows}
            sort={sort}
            onSort={(key) => setSort((current) => nextSort(current, key))}
            onSelectRow={(row) => openRow(row.intake_id)}
            rowKey={(row) => row.intake_id}
            maxHeight="60vh"
            plain
            emptyMessage={
              saving
                ? "Nothing checked yet."
                : "Nothing is being kept, so there is nothing to show."
            }
          />
        )}
      </ReportFrame>

      <CheckDetail
        check={openAt >= 0 ? checks[openAt] : null}
        baseUrl={baseUrl}
        onNavigate={onNavigate}
        loading={Boolean(stepTo)}
        onClose={() => {
          openRow(null);
          setStepTo(null);
        }}
        // Disabled while a page turn is in flight: a second press would queue a
        // step against rows that are about to be replaced.
        onPrev={stepTo ? null : openAt > 0 || page > 0 ? () => step(-1) : null}
        onNext={
          stepTo
            ? null
            : openAt >= 0 && (openAt < checks.length - 1 || page < pages - 1)
              ? () => step(1)
              : null
        }
      />
    </ReportPage>
  );
}
