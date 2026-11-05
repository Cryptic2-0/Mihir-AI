import EvidenceImage from "../components/EvidenceImage.jsx";
/**
 * Stage detection — multi-storey construction stages for uploads that passed the verdict stage.
 *
 * Only uploads that reached a verdict and were not found fraudulent (either passed
 * by model verdict or approved by Head Office verification) are admitted.
 *
 * Shows the observed floor count against the CRM project's projected floors
 * (from `recomend_project_tbl`), the topmost active headline stage, and a per-floor
 * breakdown of work progress.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useListLoad } from "../lib/listLoad.js";
import { useReportFilters } from "../lib/useReportFilters.js";
import { useDropMissingOpen, useOpenParam } from "../lib/useOpenParam.js";
import { useDelayed } from "../lib/useDelayed.js";
import { ScreenSkeleton } from "../components/Skeleton.jsx";

import DataTable, { nextSort } from "../components/DataTable.jsx";
import { DealerName, ProjectName, SubjectLabel, UserName } from "../components/Subject.jsx";
import {
  Badge,
  DealerSearch,
  Dropdown,
  GhostButton,
  Modal,
  MultiSelect,
  Notice,
  PageState,
  Pager,
  Section,
  Segmented,
  Spinner,
  SummaryLine,
  Tip,
} from "../components/ui.jsx";
import FloorReadingView, { FloorReadingHeading } from "../components/FloorReadingView.jsx";
import { getFloorReadings, getStageLadder, runStageDetection } from "../api.js";
import { EMPTY, count, shortDate } from "../lib/format.js";
// Stage words, tones and "is this the finished rung" come from the ladder in force
// rather than literal names: stages can be renamed, added and deleted on the server.
import {
  isStartStage,
  isTerminalStage,
  liveStage,
  rememberLadder,
  stageTone,
  stageWord,
} from "../lib/stages.js";

// The one thing said about a site with no progress over a long stretch. The
// count behind it is kept on the server and deliberately not shown: a stalled
// site is not a fraud, it is a site to visit less often. The two numbers are
// the verdict rule set's settings -- see app/core/site_priority.py.
const NOT_ON_PRIORITY_LIST = "not_on_priority_list";

function PriorityLabel() {
  return (
    <Tip text="No progress at this site over a long stretch, so it is not on the priority list.">
      <Badge word="none">Not on priority list</Badge>
    </Tip>
  );
}

const PAGE = 25;

const VIEWS = [
  { value: "table", label: "Table" },
  { value: "grid", label: "Photos" },
];

// The ladder is NOT written down here. `GET /progress/stages` serves it from
// `app/core/stage_model.LADDER`, and a copy in the browser is exactly the drift
// this codebase refuses everywhere else -- the ladder was renamed once already,
// and a hardcoded list would still be offering `walls_masonry` as a filter for
// rows that can no longer hold it. Until the fetch lands the filter is empty,
// which is honest: nothing is known about what the rungs are.
const NO_LADDER = { stages: [], set: new Set() };



function floorName(index) {
  if (index === null || index === undefined) return "Whole building";
  if (index < 0) return `Basement ${Math.abs(index)}`;
  if (index === 0) return "Ground Floor";
  if (index === 1) return "1st Floor";
  if (index === 2) return "2nd Floor";
  if (index === 3) return "3rd Floor";
  return `${index}th Floor`;
}

/** Thumbnail for table row. */
function Thumb({ reading, height = 32 }) {
  const src = reading.source_url;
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

/** Photo grid view of stage detection readings. */
function StageGrid({ readings, onOpen, emptyMessage }) {
  if (!readings.length) {
    return (
      <div className="px-6 py-7 text-center text-muted-foreground text-[13px]">
        {emptyMessage}
      </div>
    );
  }
  return (
    <div
      className="grid gap-3 p-6"
      style={{ gridTemplateColumns: "repeat(auto-fill, minmax(180px, 1fr))" }}
    >
      {readings.map((reading) => {
        const est = reading.floors_estimated ? ` / ${reading.floors_estimated} est` : "";
        const obs = reading.floors_observed ?? (reading.headline_floor !== null ? reading.headline_floor + 1 : "—");
        return (
          <button
            key={reading.image_id}
            type="button"
            onClick={() => onOpen(reading.image_id)}
            title={reading.note || reading.headline_stage}
            className="group flex flex-col gap-1.5 p-0 rounded-2xl border border-border bg-card
              overflow-hidden text-left cursor-pointer transition-colors
              hover:border-primary/50 focus-visible:outline-none focus-visible:border-ring
              focus-visible:ring-[3px] focus-visible:ring-ring/40"
          >
            <div className="relative w-full aspect-4/3 bg-subtle overflow-hidden">
              {reading.source_url ? (
                <EvidenceImage
                  src={reading.source_url}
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
                <Badge word={stageTone(reading.headline_stage)}>
                  {stageWord(reading.headline_stage)}
                </Badge>
              </span>
              {reading.beyond_estimate && (
                <span className="absolute bottom-1.5 right-1.5">
                  <Badge word="flagged">Exceeds estimate</Badge>
                </span>
              )}
              {reading.priority?.label === NOT_ON_PRIORITY_LIST && (
                <span className="absolute bottom-1.5 left-1.5">
                  <PriorityLabel />
                </span>
              )}
            </div>
            <div className="p-2.5 flex flex-col gap-1 min-w-0">
              <span className="text-xs font-semibold truncate text-foreground">
                {floorName(reading.headline_floor)}
              </span>
              <span className="text-[11px] text-muted-foreground truncate">
                {obs} {obs === 1 ? "floor" : "floors"}{est}
              </span>
              {/* The dealer by NAME. Plain text, not `DealerName`: the tile is
                  itself a button and a nested one is invalid HTML. */}
              <span className="text-[10px] text-muted-foreground truncate">
                <SubjectLabel
                  kind="dealer"
                  id={reading.dealer_id}
                  name={reading.dealer_name}
                  fallback={EMPTY}
                />
              </span>
              {/* Who filed the visit, by name: plain text for the same reason. */}
              {reading.post_user && (
                <span className="text-[10px] text-muted-foreground truncate">
                  <SubjectLabel kind="user" id={reading.post_user} fallback={EMPTY} />
                </span>
              )}
              {/* When the reading was TAKEN, which is not when the visit happened.
                  A backfilled corpus was read months after it was photographed, and
                  a card showing only the stage invites the second reading of the
                  first fact. `read_at` is null on nothing the store wrote, but it is
                  rendered through the em dash anyway: absent is a different fact
                  from unread. */}
              <span className="text-[10px] font-mono text-muted-foreground truncate"
                    title={reading.read_at ? `Read ${reading.read_at}` : "No read time recorded"}>
                Read {shortDate(reading.read_at) || EMPTY}
              </span>
            </div>
          </button>
        );
      })}
    </div>
  );
}
/**
 * One reading, opened from its row. Four facts and a photograph, and no more.
 *
 *   the photograph
 *   how many floors the CRM projected
 *   how many are visible now, and how many of those are finished
 *   what stage the topmost visible floor is at
 *
 * Turned away's `CheckDetail` is the shape — narrow photo column, wide readings
 * column, uppercase section labels, the shared `Line` list — so somebody who
 * learned to read a refusal there does not learn a second layout here.
 *
 * A stage is what the photographs show. It is never a percentage of completion:
 * `stage_model` refuses to produce one, and so does this.
 */
function ReadingModal({ reading, onClose, onPrev, onNext, loading, ladderSet, baseUrl, onNavigate }) {
  // Held open while the next page is fetched. Stepping off the end of a page
  // asks the server for the next one, and closing the overlay for that second
  // would throw somebody out of the thing they were reading.
  if (!reading && loading) {
    return (
      <Modal open onClose={onClose} maxWidth="820px" title="Loading…">
        <div className="py-16 grid place-items-center gap-3 text-muted-foreground">
          <Spinner className="w-5 h-5" />
          <span className="text-xs">Fetching the next page.</span>
        </div>
      </Modal>
    );
  }
  if (!reading) return null;

  const floors = reading.floor_stages || [];
  // Visible: what the reading says, or the topmost floor's index counted from
  // the ground when it does not say. `headline_floor` is 0-based.
  const visible =
    reading.floors_observed
    ?? (reading.headline_floor !== null && reading.headline_floor !== undefined
      ? reading.headline_floor + 1
      : null);
  const projected = reading.floors_estimated ?? null;
  // Only ever counted from the per-floor readings. With no breakdown there is no
  // answer -- 0 would claim every floor is unfinished, which is a different thing
  // from not knowing.
  const finished = floors.length ? floors.filter((one) => one.work_complete).length : null;
  const retired =
    Boolean(reading.headline_stage) && ladderSet
    && !ladderSet.has(liveStage(reading.headline_stage));
  const plural = (n) => (n === 1 ? "floor" : "floors");

  return (
    <Modal
      open
      onClose={onClose}
      onPrev={onPrev}
      onNext={onNext}
      maxWidth="820px"
      title={<FloorReadingHeading reading={reading} ladderSet={ladderSet} />}
    >
      {/* Shared with the Workflow screen's step 04, which had its own copy whose
          headline figures were hard-coded in the markup. See
          components/FloorReadingView.jsx. */}
      <FloorReadingView reading={reading} ladderSet={ladderSet} baseUrl={baseUrl} />

      {/* The same photograph, followed through the whole pipeline. The corpus id
          is what the Workflow screen scopes every step by, so it is handed over
          rather than left to be guessed from the newest row. */}
      {onNavigate && reading.image_id && (
        <div className="flex justify-end pt-3">
          <GhostButton
            onClick={() =>
              onNavigate("workflow", {
                subject: {
                  image_id: reading.image_id,
                  source_url: reading.source_url || "",
                  comparison_ids: reading.comparison_id ? [reading.comparison_id] : [],
                  label: `${stageWord(reading.headline_stage)} · ${String(reading.image_id).slice(0, 14)}…`,
                },
              })
            }
          >
            View in workflow →
          </GhostButton>
        </div>
      )}
    </Modal>
  );
}

const STAGE_FILTERS = { stages: [], dealerId: "", offset: 0 };

export default function StageDetectionPage({
  baseUrl, live, revision, onNavigate,
}) {
  // One filter object and one writer for it, which is VerdictPage's shape and
  // for its stated reason: the offset and the filters are written in a single
  // update, so paging cannot race a filter change. In the URL
  // (`?stage=plinth&dealer_id=…&offset=25`), so Back and links keep them; a link
  // from another screen names its IHB there too.
  const [filters, setFilters] = useReportFilters(STAGE_FILTERS, { words: ["stages"] });
  const [data, setData] = useState({
    readings: [], total: 0, saving: true,
    // Which page `readings` actually holds. Not the same as `filters.offset`,
    // which changes the moment somebody pages: the two differ for as long as a
    // fetch is out, and that gap is what tells a pending page turn its rows landed.
    loadedOffset: 0,
  });
  const [sort, setSort] = useState({ key: null, dir: "desc" });
  const [busy, setBusy] = useState(false);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState("");
  // Whether the first answer has come back. `busy` cannot stand in for it: it is
  // true on every refresh, and putting the loading card back over a screen
  // somebody is reading is worse than a moment of stale figures.
  const [loaded, setLoaded] = useState(false);
  // A step that ran off the end of the page: which page it waits for, and which
  // end of it to open when it arrives.
  const [stepTo, setStepTo] = useState(null);

  const [openId, setOpenId] = useOpenParam();
  // The same id, written synchronously. `openId` is only visible to the next
  // render, so two arrow presses inside one frame -- what holding the key down
  // does -- both read the index of the row BEFORE either, and the second is
  // silently lost. Every open goes through `openRow`.
  const openIdRef = useRef("");
  const openRow = useCallback((id) => {
    openIdRef.current = id;
    setOpenId(id);
  }, []);
  // Seeded from the URL too: a row reopened by Back or a link is where the next
  // arrow press steps from, not row 0.
  useEffect(() => {
    openIdRef.current = openId;
  }, [openId]);

  // Table or wall. In localStorage because it is a reading preference, not a
  // filter. Its own key, not Verdict's or Turned away's: the three screens are
  // read differently and somebody may well want one of each.
  const [view, setView] = useState(
    () => window.localStorage.getItem("vv.stageView") || "list",
  );
  useEffect(() => window.localStorage.setItem("vv.stageView", view), [view]);

  // The ladder, from the server. One cheap call -- it reads `stage_model`, not
  // the database, so it answers even when the stage database is unreachable.
  const [ladder, setLadder] = useState(NO_LADDER);
  useEffect(() => {
    if (!live) return undefined;
    const controller = new AbortController();
    getStageLadder(baseUrl, controller.signal)
      .then((body) => {
        rememberLadder(body);
        const rungs = (body.stages || []).map((one) => one.stage);
        setLadder({
          // Off-ladder answers are filterable too -- `renovation` is a real
          // reading -- but they are not rungs, so they are not in `set`.
          stages: [...rungs, ...(body.off_ladder || [])],
          set: new Set(rungs),
        });
      })
      .catch(() => setLadder(NO_LADDER));
    return () => controller.abort();
  }, [baseUrl, live]);

  const { stages, dealerId, offset } = filters;
  // The dependency `load` keys on. An array literal is a new object every
  // render, so a `useCallback` depending on `stages` directly would rebuild on
  // each one and the effect below would refetch for ever.
  const stageKey = stages.join(",");
  // What the rows on screen were loaded for -- see VerdictPage's `listKey`.
  const listKey = [offset, dealerId, stageKey].join("|");

  const narrow = (patch) =>
    setFilters((current) => ({ ...current, ...patch, offset: patch.offset ?? 0 }));

  const load = useCallback(
    (signal) => {
      if (!live) return;
      setBusy(true);
      setError("");
      getFloorReadings(
        baseUrl,
        {
          limit: PAGE,
          offset,
          dealer_id: dealerId.trim() || undefined,
          // The route takes one stage, not a list. Sent only when exactly one is
          // chosen; more than one is a filter this endpoint cannot express, and
          // narrowing to the first would silently answer a different question.
          stage: stageKey.split(",").filter(Boolean).length === 1
            ? stageKey.split(",")[0]
            : undefined,
        },
        signal,
      )
        .then((body) => {
          setData({
            readings: body.items || [],
            total: body.total || 0,
            saving: body.saving !== false,
            loadedOffset: offset,
            loadedKey: listKey,
          });
          // Only on success. Set in a `finally` it was also set when the read
          // FAILED, so the card below could never draw its error branch and the
          // screen fell through to five counters reading zero -- and "0
          // verdict-passed photos" is a finding, not a loading state.
          setLoaded(true);
        })
        .catch((exc) => {
          if (exc.name !== "AbortError") {
            setError(exc.message || "Failed to load floor stage readings");
          }
        })
        .finally(() => setBusy(false));
    },
    [baseUrl, live, offset, dealerId, stageKey],
  );

  // At once when the screen opens; debounced after that, for the typing.
  useListLoad(load, revision);

  async function runDetection() {
    if (running) return;
    setRunning(true);
    setError("");
    try {
      await runStageDetection(baseUrl, { limit: 200, store: true });
      load();
    } catch (exc) {
      setError(exc.message || "Running stage detection failed");
    } finally {
      setRunning(false);
    }
  }

  const { readings, total, saving, loadedOffset, loadedKey } = data;
  // `tmt_balance` as a sortable number beside the nested object the cell draws
  // from: DataTable sorts on the row value, and sorting on `[object Object]`
  // puts every row in insertion order while looking like it worked.
  const rows = useMemo(
    () => readings.map((one) => ({
      ...one,
      tmt_balance: one.tmt?.known ? one.tmt.balance_mt : null,
    })),
    [readings],
  );
  const pages = Math.max(Math.ceil(total / PAGE), 1);
  const page = Math.floor(offset / PAGE);
  const openAt = useMemo(
    () => readings.findIndex((one) => one.image_id === openId),
    [readings, openId],
  );
  // An `open` the loaded page does not hold (a stale link) closes.
  useDropMissingOpen(
    openId,
    readings.map((one) => one.image_id),
    loaded && !busy && loadedKey === listKey && !stepTo,
    setOpenId,
  );
  const open = openAt >= 0 ? readings[openAt] : null;

  /**
   * Step one row, turning the page when the step runs off the end of it.
   *
   * A stepper confined to the loaded rows stops every twenty-five, which is not
   * what "next" means to somebody working through a queue. Going off either end
   * asks for the neighbouring page and remembers which end to open -- forwards
   * lands on its first row, backwards on its last.
   */
  function step(by) {
    const at = readings.findIndex((one) => one.image_id === openIdRef.current);
    const next = at + by;
    if (next >= 0 && next < readings.length) {
      openRow(readings[next].image_id);
      return;
    }
    const toPage = page + by;
    if (toPage < 0 || toPage >= pages) return;
    const toOffset = toPage * PAGE;
    setStepTo({ offset: toOffset, edge: by > 0 ? "first" : "last" });
    narrow({ offset: toOffset });
  }

  // The page a step asked for has landed: open the end it was walking towards.
  // Keyed on `loadedOffset`, not `offset` -- `offset` changes when the fetch
  // STARTS, and resolving on it would open a row of the page being left.
  useEffect(() => {
    if (!stepTo || loadedOffset !== stepTo.offset) return;
    if (!readings.length) {
      setStepTo(null);
      return;
    }
    const at = stepTo.edge === "first" ? 0 : readings.length - 1;
    openRow(readings[at].image_id);
    setStepTo(null);
  }, [stepTo, loadedOffset, readings, openRow]);

  // Read off the page, and the tiles say so. The route reports `total` for the
  // filter but no mix, so unlike Verdict's these cannot claim to be counts over
  // the whole table -- and a tile that looks like one and is not is worse than
  // no tile.
  const stats = useMemo(() => {
    const on = (test) => readings.filter(test).length;
    return {
      total,
      inProgress: on((r) => r.headline_stage && !isTerminalStage(r.headline_stage)
        && !isStartStage(r.headline_stage)),
      completed: on((r) => isTerminalStage(r.headline_stage)),
      beyond: on((r) => r.beyond_estimate),
      hoApproved: on((r) => r.passed_gate === "ho_approved"),
      // Readings whose rung is not on the current ladder at all. Written before
      // `walls_masonry` became `structural_frame` and never rewritten, so they
      // sort nowhere and match no filter. Named here rather than hidden: it is a
      // fact about the data and `scripts/rename_construction_stages.py` is the fix.
      retired: on((r) => r.headline_stage && !ladder.set.has(liveStage(r.headline_stage))),
    };
    // `ladder` belongs here: without it the tile kept counting against the empty
    // ladder the screen starts with, and called every row retired.
  }, [readings, total, ladder]);

  const filtered = Boolean(dealerId.trim()) || stages.length > 0;

  function clearFilters() {
    setFilters({ stages: [], dealerId: "", offset: 0 });
  }

  const chosen = stages.length === 1 ? stages[0] : null;
  const emptyMessage = chosen
    ? `No readings at “${stageWord(chosen)}”. Clear the stage to see the rest.`
    : filtered
      ? "No readings match the current filters."
      : "Nothing read yet. Press Run stage detection — it reads what has already "
        + "been through the verdict stage.";

  const render = useMemo(
    () => ({
      stage: (r) => (
        <span className="inline-flex items-center gap-1.5">
          <Badge word={stageTone(r.headline_stage)}>{stageWord(r.headline_stage)}</Badge>
          {/* A mark, not a sentence: it repeats on every affected row, and two
              words beside every badge read as part of the stage rather than as a
              note about it. The tooltip carries what it means. */}
          {r.headline_stage && !ladder.set.has(liveStage(r.headline_stage)) && (
            <Tip
              text={
                "Retired rung. This stage is not on the current ladder, so the reading "
                + "matches no stage filter and sorts nowhere."
              }
            >
              <span
                className="grid place-items-center w-4 h-4 rounded-full bg-destructive/10
                  text-destructive text-[10px] font-bold leading-none"
                aria-label="Retired rung"
              >
                !
              </span>
            </Tip>
          )}
        </span>
      ),
      floors: (r) => {
        const obs = r.floors_observed
          ?? (r.headline_floor !== null && r.headline_floor !== undefined
            ? r.headline_floor + 1 : null);
        return `${obs ?? EMPTY} / ${r.floors_estimated ?? EMPTY}`;
      },
      status: (r) => {
        let word = <Badge word="near">In progress</Badge>;
        if (r.beyond_estimate) word = <Badge word="flagged">Exceeds estimate</Badge>;
        else if (isTerminalStage(r.headline_stage)) word = <Badge word="clear">Complete</Badge>;
        if (r.priority?.label !== NOT_ON_PRIORITY_LIST) return word;
        // Stacked, with room above and below: the row is 40px and two badges are
        // taller than that, so without the padding they sat on the row's rules.
        return (
          <span className="flex flex-col items-start gap-1.5 py-2">
            {word}
            <PriorityLabel />
          </span>
        );
      },
      tmt: (r) => {
        const tmt = r.tmt;
        if (!tmt || !tmt.known) {
          return (
            <span
              className="text-muted-foreground"
              title={tmt?.why || "No CRM project is linked to this reading"}
            >
              {EMPTY}
            </span>
          );
        }
        return (
          <span className="inline-flex items-baseline gap-1.5 whitespace-nowrap">
            <span className="font-mono tabular-nums text-foreground">
              {Number(tmt.balance_mt).toFixed(2)}
            </span>
            <span className="text-[10px] text-muted-foreground">
              MT · {Number(tmt.balance_pct).toFixed(0)}%
            </span>
          </span>
        );
      },
      gate: (r) => (
        <Badge word={r.passed_gate === "ho_approved" ? "clear" : "none"}>
          {r.passed_gate === "ho_approved" ? "HO approved" : "Model pass"}
        </Badge>
      ),
    }),
    // `ladder`, not `[]`: the stage column's "retired rung" check reads it, and
    // with no deps it stayed the empty starting ladder, flagging every row.
    [ladder],
  );

  // Before the first answer: the card, not the screen. Every tile here starts at
  // zero, and "0 verdict-passed photos" is a finding — it must not be shown until
  // it is one. After every hook, so the hook order is the same down both branches.
  // Nothing for a fast first load; the screen's shape in shimmer for a slow one.
  const slowFirstLoad = useDelayed(!loaded && !error);
  if (!loaded) {
    return error ? (
      <PageState
        kind="database"
        title="The stage detection readings did not load"
        detail={error}
        action="Try again"
        onRetry={() => load()}
      />
    ) : slowFirstLoad ? (
      <ScreenSkeleton label="Loading stage detection readings" />
    ) : null;
  }

  return (
    <div className="flex flex-col gap-6">
      <Section
        title="Stage readings"
        aside={
          <span className="flex items-center gap-2">
            {/* Readings on a rung the ladder no longer has. A fact about the data
                rather than something to act on now, so it is a chip beside the
                summary rather than a banner over the table it describes -- it was
                the widest thing on the screen for a count that is usually small. */}
            {stats.retired > 0 && (
              <Tip
                width={280}
                text={
                  `${stats.retired} of these readings sit on a rung the ladder no longer has, `
                  + `so they match no filter and sort nowhere. They were read under an earlier `
                  + `ladder; re-running stage detection once their stages are rewritten puts `
                  + `them back on it.`
                }
              >
                <span
                  className="inline-flex items-center gap-1.5 px-2 h-7 rounded-full border
                    border-divider bg-subtle text-[11px] text-muted-foreground whitespace-nowrap"
                >
                  <span className="w-1.5 h-1.5 rounded-full bg-destructive/70" />
                  {count(stats.retired)} retired
                </span>
              </Tip>
            )}
            {/* Counters over the page, which is what the route can answer for.
                `total` is the only one narrowed server-side; the rest describe
                these rows. Tinted when a site exceeds its estimate, so the one
                count that is a finding is not hidden behind a closed button. */}
            <Dropdown
              label="Summary"
              tone={stats.beyond > 0 ? "danger" : "default"}
              panelClass="w-64"
            >
              <SummaryLine label="Readings" value={count(stats.total)} note="verdict-passed photos" />
              <SummaryLine label="In progress" value={count(stats.inProgress)} note="work outstanding" />
              <SummaryLine label="Complete" value={count(stats.completed)} note="every floor finished" />
              <SummaryLine
                label="Exceeds estimate"
                value={count(stats.beyond)}
                note="observed over CRM"
                danger={stats.beyond > 0}
              />
              <SummaryLine
                label="HO approved"
                value={count(stats.hoApproved)}
                note="cleared by head office"
              />
            </Dropdown>
          </span>
        }
        bodyless
      >
        <div className="px-6 py-3.5 border-b border-divider flex flex-wrap items-center gap-3">
          <DealerSearch
            value={dealerId}
            onChange={(next) => narrow({ dealerId: next })}
          />
          <MultiSelect
            options={ladder.stages.map((one) => ({ value: one, label: stageWord(one) }))}
            value={stages}
            onChange={(next) => narrow({ stages: next })}
            empty="All stages"
            word="stages"
          />
          {filtered && (
            <GhostButton size="sm" onClick={clearFilters}>
              Clear filters
            </GhostButton>
          )}
          <GhostButton size="sm" onClick={() => load()}>
            Refresh
          </GhostButton>
          <GhostButton
            size="sm"
            onClick={runDetection}
            busy={running}
            disabled={running || !live}
            title="Reads what has already been through the verdict stage. No model call."
          >
            {running ? "Reading…" : "Run stage detection"}
          </GhostButton>
          <Segmented
            options={[
              { value: "list", label: "List" },
              { value: "grid", label: "Grid" },
            ]}
            value={view}
            onChange={setView}
          />
        </div>

        {!live && (
          <div className="px-6 pt-4">
            <Notice tone="warn">Not connected — nothing to show.</Notice>
          </div>
        )}
        {error && (
          <div className="px-6 pt-4">
            <Notice tone="bad">{error}</Notice>
          </div>
        )}
        {!saving && (
          <div className="px-6 pt-4">
            <Notice tone="warn">
              Not being kept — no stage database configured. Readings are produced and
              discarded, so this list stays empty however often it is run.
            </Notice>
          </div>
        )}
        {/* Kept as they are while the next page is out, not dimmed -- as the CRM
            panel's tables do. A load answers in about 50 ms; fading for that long
            was a flicker, not a signal. */}
        <div aria-busy={busy}>
          {view === "grid" ? (
            <div className="max-h-[60vh] overflow-y-auto scroll-thin">
              <StageGrid readings={readings} onOpen={openRow} emptyMessage={emptyMessage} />
            </div>
          ) : (
            <DataTable
              plain
              columns={[
                ["photo", "custom", "Photo", (r) => <Thumb reading={r} />],
                ["headline_stage", "badge", "Stage", render.stage],
                ["floor", "text", "Top active floor",
                  (r) => floorName(r.headline_floor)],
                ["floors", "id", "Floors obs / est", render.floors],
                ["status", "badge", "Status", render.status],
                ["visit_date", "date", "Visit"],
                ["dealer_id", "id", "Dealer", (r) => (
                  <DealerName id={r.dealer_id} name={r.dealer_name} />
                )],
                // Who filed the visit. Empty on a reading the CRM could not name.
                ["post_user", "id", "User", (r) => (
                  r.post_user ? <UserName id={r.post_user} /> : EMPTY
                )],
                // The reading carries the project id itself, so this names the
                // actual site rather than guessing from the account.
                ["project_id", "id", "Project", (r) => (
                  <ProjectName id={r.project_id} dealerId={r.dealer_id} />
                )],
                // The steel still to come. On the table as well as in the
                // overlay because it is the figure somebody scans this screen
                // for -- a stage tells a dealer nothing to act on, and this
                // does. See app/core/tmt.py.
                ["tmt_balance", "id", "TMT left", render.tmt],
                ["passed_gate", "badge", "Verdict gate", render.gate],
              ]}
              rows={rows}
              sort={sort}
              onSort={(key) => setSort((current) => nextSort(current, key))}
              onSelectRow={(row) => openRow(row.image_id)}
              rowKey={(row, index) => row.image_id || index}
              maxHeight="60vh"
              emptyMessage={emptyMessage}
            />
          )}
        </div>

        <div className="px-6 py-3.5 border-t border-divider flex items-center justify-between gap-3 flex-wrap">
          <span className="text-[11px] text-muted-foreground">
            {view === "grid" ? "Click a photo" : "Click a row"} for the per-floor breakdown.
            A stage is what the photographs show, never a percentage of completion.
          </span>
          <span className="ml-auto mr-2 text-[11px] text-muted-foreground tabular-nums shrink-0">
            {total
              ? `${count(offset + 1)}–${count(Math.min(offset + PAGE, total))} of ${count(total)}`
              : null}
          </span>
          {/* Through `narrow`, not straight to a setter: every filter here goes
              through it so the offset and the filters are one update. */}
          <Pager
            total={total}
            limit={PAGE}
            offset={offset}
            onOffset={(next) => narrow({ offset: next })}
          />
        </div>
      </Section>

      <ReadingModal
        baseUrl={baseUrl}
        onNavigate={onNavigate}
        reading={open}
        loading={Boolean(stepTo)}
        ladderSet={ladder.set}
        onClose={() => {
          openRow("");
          setStepTo(null);
        }}
        // Disabled while a page turn is in flight: a second press would queue a
        // step against rows that are about to be replaced.
        onPrev={stepTo ? null : openAt > 0 || page > 0 ? () => step(-1) : null}
        onNext={
          stepTo
            ? null
            : openAt >= 0 && (openAt < readings.length - 1 || page < pages - 1)
              ? () => step(1)
              : null
        }
      />
    </div>
  );
}
