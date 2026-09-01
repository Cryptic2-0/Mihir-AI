/**
 * Verdict — a worklist of flagged photo pairs, with an overlay for the open row.
 *
 * The table carries what you need to find a row; the overlay carries the rest.
 * The four possible findings are defined once, server-side, in
 * `app/core/verdict_model.FLAG_RULES` — this file never names a reason. Both
 * filters are applied in SQL (`flagged` and `flag` on `GET /compare`), never to
 * the page, and the counters are deliberately not narrowed by them.
 *
 * An empty verdict column is not a pass. It means nothing on the row said
 * otherwise, and the column says so in words rather than drawing a tick.
 *
 * Each fact is stated once. The flag detail is the model's sentence about this
 * row; `judgement.summary` is assembled from that same sentence plus the chips,
 * so it is drawn only when there is no flag detail above it to repeat.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import DataTable, { nextSort } from "../components/DataTable.jsx";
import JudgementPanel from "../components/JudgementPanel.jsx";
import {
  ApprovalButtons,
  Badge,
  DealerSearch,
  GhostButton,
  ImageFrame,
  Modal,
  MultiSelect,
  Notice,
  PageState,
  Pager,
  Section,
  Segmented,
  Spinner,
  Stat,
  StatRow,
} from "../components/ui.jsx";
import { clearApproval, deleteVerdict, getVerdicts, setApproval } from "../api.js";
import { EMPTY, count, days, dayOnly, metres, shortDate } from "../lib/format.js";

const PAGE = 25;
const BADGES_IN_A_CELL = 2;

const SHOW = [
  { value: "flagged", label: "Needs a look" },
  { value: "all", label: "Everything" },
];

const APPROVAL_WORD = { true: "Approved", false: "Disapproved" };

/** The label under the buttons, and the sortable word in the Decision column. */
function approvalLabel(approved) {
  return approved === true || approved === false ? APPROVAL_WORD[approved] : null;
}

function columns(render) {
  return [
    ["flags", "badge", "Verdict", render.flags],
    // The model's own sentence about the first flag: what decides which row to open.
    ["why", "text", "Why"],
    ["uploaded", "date", "Uploaded"],
    ["dealer", "id", "Dealer"],
    ["post_user", "id", "Logged by"],
    // A person's own tick or cross, apart from the model's verdict. Last because
    // it is the one column a reviewer acts on rather than reads.
    ["approval_label", "text", "Decision", render.approval],
  ];
}

/**
 * One saved verdict as a row. `uploaded` is the later of the two visit dates —
 * the upload being reviewed. `flags` is the labels, because the table sorts and
 * builds its tooltip from the cell value; the objects ride along as `flag_list`.
 */
function toRow(verdict) {
  const left = verdict.left_visit_date || "";
  const right = verdict.right_visit_date || "";
  const newerIsRight = right >= left;
  const flags = verdict.flags || [];
  return {
    ...verdict,
    uploaded: (newerIsRight ? right : left) || null,
    post_user: (newerIsRight ? verdict.right_post_user : verdict.left_post_user) || null,
    flags: flags.map((flag) => flag.label).join(" · "),
    flag_list: flags,
    why: flags.find((flag) => flag.detail)?.detail || null,
    // `approved` itself stays a real boolean or null, so the buttons can tell
    // true, false and undecided apart.
    approval_label: approvalLabel(verdict.approved),
    // Number and name together -- see the same field on Turned away.
    dealer: verdict.dealer_id
      ? `${verdict.dealer_id}${verdict.dealer_name ? ` · ${verdict.dealer_name}` : ""}`
      : null,
  };
}

/**
 * The rows as tiles: both photographs of a pair, the verdict over them.
 *
 * A different question from the table's. The table is for FINDING a row —
 * sorted, filtered, every field on it. This is for reading the pairs
 * themselves: two dozen side-by-sides at once is how you see that a reason is
 * firing on photographs that plainly are not the same building, and no column
 * of text shows that.
 *
 * Both halves of the pair, never one. A single photograph out of a pair says
 * nothing about the finding — the whole claim is that these two are alike.
 */
function PairGrid({ rows, onOpen, emptyMessage }) {
  if (!rows.length) {
    return (
      <div className="px-6 py-7 text-center text-muted-foreground text-[13px]">
        {emptyMessage}
      </div>
    );
  }
  return (
    <div
      className="grid gap-3 p-6"
      style={{ gridTemplateColumns: "repeat(auto-fill, minmax(230px, 1fr))" }}
    >
      {rows.map((row) => {
        const flags = row.flag_list || [];
        return (
          <button
            key={row.comparison_id}
            type="button"
            onClick={() => onOpen(row.comparison_id)}
            title={row.why || row.flags || ""}
            className="group flex flex-col gap-1.5 p-0 rounded-lg border border-border bg-card
              overflow-hidden text-left cursor-pointer transition-colors
              hover:border-primary/50 focus-visible:outline-none focus-visible:border-ring
              focus-visible:ring-[3px] focus-visible:ring-ring/40"
          >
            <div className="relative w-full grid grid-cols-2 gap-px bg-border">
              {[row.left_url, row.right_url].map((url, half) => (
                <span key={half} className="relative block aspect-3/4 bg-subtle overflow-hidden">
                  {url ? (
                    <img src={url} alt="" loading="lazy" className="w-full h-full object-cover" />
                  ) : (
                    <span className="absolute inset-0 grid place-items-center text-[11px] text-muted-foreground">
                      no photo
                    </span>
                  )}
                </span>
              ))}
              {/* One badge, not all of them: a tile is 230px and the rest are in
                  the overlay a click away. */}
              <span className="absolute top-1.5 left-1.5">
                {flags.length ? (
                  <Badge word="flagged">
                    {flags[0].label}
                    {flags.length > 1 ? ` +${flags.length - 1}` : ""}
                  </Badge>
                ) : (
                  <Badge word="clear">Nothing flagged</Badge>
                )}
              </span>
              {row.similarity_pct != null && (
                <span className="absolute top-1.5 right-1.5 inline-flex items-center h-4.5 px-1.5 rounded-sm bg-foreground/75 text-[10px] font-mono text-background">
                  {row.similarity_pct}%
                </span>
              )}
            </div>
            <span className="px-2 pb-2 flex flex-col gap-px min-w-0">
              <span className="font-mono text-[11px] text-foreground/85 truncate">
                {row.dealer || "no dealer"}
              </span>
              <span className="text-[10px] text-muted-foreground truncate">
                {dayOnly(row.uploaded)}
                {row.approval_label ? ` · ${row.approval_label.toLowerCase()}` : ""}
              </span>
            </span>
          </button>
        );
      })}
    </div>
  );
}

/** One `label: value` line, drawn only when there is a value. Turned away's. */
function Line({ label, children }) {
  if (children === null || children === undefined || children === "") return null;
  return (
    <div className="flex items-baseline justify-between gap-3 py-1 border-b border-divider last:border-0">
      <span className="text-[11px] text-muted-foreground">{label}</span>
      <span className="font-mono text-[11px] text-foreground/85 text-right">{children}</span>
    </div>
  );
}

/**
 * One half of the pair: the photograph, and under it when it was taken and by
 * whom.
 *
 * `4/3`, not the component's portrait default — these are site photographs and
 * a 3/4 box banded every one of them with white above and below. The SAME box
 * for both halves whatever the shot: two photographs drawn at two different
 * sizes cannot be compared by eye, and comparing them is the whole screen.
 */
function Shot({ url, place, day, user }) {
  return (
    <figure className="flex flex-col gap-1.5 min-w-0 m-0">
      <span className="text-[11px] font-semibold text-muted-foreground">{place}</span>
      <ImageFrame src={url} alt={`Visit photograph, ${day || "undated"}`} ratio="4/3" maxHeight="320px" />
      <span className="font-mono text-[11px] text-muted-foreground truncate">
        {dayOnly(day) || "undated"}
        {user ? ` · by ${user}` : ""}
      </span>
    </figure>
  );
}

/** The open row: the reasons in full, the two photographs, the facts behind them. */
function Details({ row, onClose, onRemove, removing, onApprove, onDisapprove, onClearApproval,
                  approving, onPrev, onNext, loading }) {
  // Held open while the next page is fetched. Stepping off the end of a page
  // asks the server for the next one, and closing the overlay for that second
  // would throw somebody out of the row they were reading.
  if (!row && loading) {
    return (
      <Modal open onClose={onClose} maxWidth="900px" title="Loading…">
        <div className="py-16 grid place-items-center gap-3 text-muted-foreground">
          <Spinner className="w-5 h-5" />
          <span className="text-xs">Fetching the next page.</span>
        </div>
      </Modal>
    );
  }
  if (!row) return null;
  const flags = row.flag_list || [];

  return (
    <Modal
      open
      onClose={onClose}
      onPrev={onPrev}
      onNext={onNext}
      maxWidth="900px"
      title={
        <div className="flex items-center gap-1.5 flex-wrap min-w-0">
          {flags.length ? (
            flags.map((flag) => (
              <Badge key={flag.key} word="flagged">
                {flag.label}
              </Badge>
            ))
          ) : (
            <Badge word="clear">Nothing flagged</Badge>
          )}
        </div>
      }
      aside={
        <div className="flex items-center gap-3">
          {/* A person's own decision, apart from the flags above. Pressing the
              side already on clears it. */}
          <div className="flex flex-col items-end gap-1">
            <span className="text-[10px] uppercase tracking-wide text-muted-foreground">
              {approvalLabel(row.approved) || "Not decided"}
            </span>
            <ApprovalButtons
              value={row.approved}
              busy={approving === row.comparison_id}
              onApprove={() => onApprove(row)}
              onDisapprove={() => onDisapprove(row)}
              onClear={() => onClearApproval(row)}
            />
          </div>
          <GhostButton size="sm" onClick={() => onRemove(row)} title="Remove from list">
            {removing ? "Removing…" : "Remove"}
          </GhostButton>
        </div>
      }
    >
      {/* The label only where it disambiguates: with one flag the badge in the
          title already named it. `flag.reason` is never drawn — it is a constant
          per rule, so it says nothing about this row the label has not said. */}
      {flags.length > 0 ? (
        <div className="flex flex-col gap-3">
          {flags.map((flag) => (
            <div key={flag.key} className="flex flex-col gap-1 border-l-2 border-primary/40 pl-3">
              {flags.length > 1 && (
                <span className="text-sm font-semibold text-foreground">{flag.label}</span>
              )}
              {flag.detail && (
                <span className="text-sm text-foreground/85 leading-relaxed">{flag.detail}</span>
              )}
            </div>
          ))}
        </div>
      ) : (
        <p className="m-0 text-xs text-muted-foreground leading-relaxed">
          Nothing flagged. Not proof the visit is genuine — none of the four checks found
          anything in these photos or nearby records.
        </p>
      )}

      {/* The pair beside the readings taken off it, which is Turned away's
          shape: the photographs on the left, and on the right the label-and-value
          list — the same numbers that used to be a wrapped row of chips under
          them, where the eye had to hunt for the one it wanted. */}
      <div className="grid grid-cols-1 lg:grid-cols-[minmax(0,1fr)_minmax(190px,240px)] gap-5">
        <div className="grid grid-cols-2 gap-4 min-w-0">
          <Shot url={row.left_url} place="First" day={row.left_visit_date} user={row.left_post_user} />
          <Shot url={row.right_url} place="Second" day={row.right_visit_date} user={row.right_post_user} />
        </div>

        <div className="min-w-0">
          <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
            The two together
          </span>
          <Line label="alike">
            {row.similarity_pct == null ? null : `${row.similarity_pct}%`}
          </Line>
          <Line label="taken">{row.days_apart == null ? null : days(row.days_apart)}</Line>
          <Line label="apart">{row.distance_m == null ? null : metres(row.distance_m)}</Line>
          <Line label="dealer">
            {row.dealer_name ? `${row.dealer_id} · ${row.dealer_name}` : row.dealer_id}
          </Line>
          {/* Both of these are absences worth naming, and both stay in the
              destructive red they were drawn in: they are the only readings on
              this list that are themselves a finding. */}
          {row.same_user === false && (
            <Line label="logged by">
              <span className="text-destructive">two different people</span>
            </Line>
          )}
          {row.same_dealer === false && (
            <Line label="filed against">
              <span className="text-destructive">two different dealers</span>
            </Line>
          )}
        </div>
      </div>

      {/* How sure the model is of the fraud call, the sentence behind that
          number, who was working, and where the account is registered. The same
          component Side by side draws, off the saved row — a reviewer who
          learned to read it there must not have to learn it again here. */}
      <JudgementPanel
        judgement={row.judgement}
        band={row.band}
        verdict={row.verdict}
        decidedBy={row.decided_by}
        place={row.dealer_place}
      />

      {row.note && (
        <p className="m-0 text-xs text-foreground/85 leading-relaxed border-l-2 border-border pl-3">
          {row.note}
          {row.reviewer && <span className="text-muted-foreground"> — {row.reviewer}</span>}
        </p>
      )}

      {!row.comparable && row.reasons?.length > 0 && (
        <Notice tone="warn">{row.reasons.join("; ")}</Notice>
      )}

      <div className="pt-3 border-t border-divider text-[11px] text-muted-foreground flex flex-wrap gap-x-4">
        <span>Checked {shortDate(row.compared_at)}</span>
        {row.approved != null && (
          <span>
            {row.approved ? "approved" : "disapproved"}
            {row.approved_by && ` by ${row.approved_by}`}
            {row.approved_at && ` · ${shortDate(row.approved_at)}`}
          </span>
        )}
      </div>
    </Modal>
  );
}

export default function VerdictPage({ baseUrl, live, revision, onChanged }) {
  // Opens on the work, not the archive: `flagged` is the question this screen asks.
  const [filters, setFilters] = useState({
    show: "flagged", reason: "", dealerId: "", states: [], offset: 0,
  });
  const [data, setData] = useState({
    rows: [], total: 0, flagMix: [], stateMix: [], recentDealers: [],
    flaggedTotal: 0, checkedTotal: 0, saving: true,
    // Which page `rows` actually holds. Not the same as `filters.offset`, which
    // changes the moment somebody pages: the two differ for as long as a fetch
    // is out, and that gap tells a pending page turn whether its rows landed.
    loadedOffset: 0,
  });
  // A step that ran off the end of the page: which page it waits for, and which
  // end of it to open when it arrives.
  const [stepTo, setStepTo] = useState(null);
  const [sort, setSort] = useState({ key: null, dir: "desc" });
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [removing, setRemoving] = useState("");
  // Which row is mid tick-or-cross, by id. One at a time, like `removing`.
  const [approving, setApproving] = useState("");
  // By id, not the row object: a remove re-reads the page and an object would go stale.
  const [openId, setOpenId] = useState("");
  // The same id, written synchronously. `openId` is only visible to the next
  // render, so two arrow presses inside one frame -- what holding the key down
  // does -- both read the index of the row BEFORE either, and the second is
  // silently lost. Every open goes through `openRow`.
  const openIdRef = useRef("");
  const openRow = useCallback((id) => {
    openIdRef.current = id;
    setOpenId(id);
  }, []);
  // Whether the first answer has come back. `loading` alone cannot stand in for
  // it: it is true on every refresh, and putting the loading card back over a
  // screen somebody is already reading is worse than a moment of stale figures.
  const [loaded, setLoaded] = useState(false);
  // Table or wall. In localStorage because it is a reading preference, not a
  // filter — somebody who works in the grid should not have to choose it again
  // every time they come back. Its own key, not Turned away's: the two screens
  // are read differently and a person may well want one of each.
  const [view, setView] = useState(
    () => window.localStorage.getItem("vv.verdictView") || "list",
  );
  useEffect(() => window.localStorage.setItem("vv.verdictView", view), [view]);

  const { show, reason, dealerId, states, offset } = filters;
  // The dependency `load` keys on. An array literal is a new object every render,
  // so a `useCallback` depending on `states` directly would rebuild on each one
  // and the effect below would refetch forever.
  const stateKey = states.join(",");
  // A reason IS a flag, so picking one implies `flagged` and `all` clears it. The
  // two controls therefore cannot be put into a state that contradicts itself.
  const narrow = (patch) =>
    setFilters((current) => {
      const next = { ...current, ...patch, offset: patch.offset ?? 0 };
      if (next.reason) next.show = "flagged";
      if (next.show === "all") next.reason = "";
      return next;
    });

  const load = useCallback(
    (signal) => {
      if (!live) return;
      setLoading(true);
      setError("");
      getVerdicts(
        baseUrl,
        {
          limit: PAGE,
          offset,
          // Omitted rather than false for `all`: false asks for the rows raising no reason.
          flagged: show === "flagged" ? true : undefined,
          flag: reason || undefined,
          dealer_id: dealerId.trim() || undefined,
          // Repeated once per state by `query()`. Undefined rather than an empty
          // array when nothing is chosen: `state=` would be a filter for the
          // state whose id is blank, which is no rows.
          state: stateKey ? stateKey.split(",").map(Number) : undefined,
        },
        signal,
      )
        .then((body) => {
          setData({
            rows: (body.verdicts || []).map(toRow),
            total: body.total || 0,
            flagMix: body.flag_mix || [],
            stateMix: body.state_mix || [],
            recentDealers: body.recent_dealers || [],
            flaggedTotal: body.flagged_total || 0,
            checkedTotal: body.checked_total || 0,
            saving: body.saving !== false,
            loadedOffset: offset,
          });
          setLoaded(true);
        })
        .catch((exc) => {
          if (exc.name !== "AbortError") setError(exc.message);
        })
        .finally(() => setLoading(false));
    },
    [baseUrl, live, offset, show, reason, dealerId, stateKey],
  );

  useEffect(() => {
    const controller = new AbortController();
    // Debounced: the dealer box fires this on every keystroke.
    const timer = window.setTimeout(() => load(controller.signal), 250);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [load, revision]);

  async function remove(row) {
    if (removing) return;
    setRemoving(row.comparison_id);
    try {
      await deleteVerdict(baseUrl, row.comparison_id);
      openRow("");
      load(); // Re-read: a page of 25 minus one is 24 plus whatever moved up.
      onChanged?.();
    } catch (exc) {
      setError(exc.message);
    } finally {
      setRemoving("");
    }
  }

  // Patches the approval fields onto the matching row in place, never a full
  // re-read: the server answers with a `ComparisonVerdict`, not this screen's
  // flattened row, so only the fields drawn here are lifted out of it.
  function applyApproval(comparisonId, patch) {
    setData((current) => ({
      ...current,
      rows: current.rows.map((row) =>
        row.comparison_id === comparisonId
          ? {
              ...row,
              approved: patch.approved ?? null,
              approved_by: patch.approved_by ?? null,
              approved_at: patch.approved_at ?? null,
              approval_label: approvalLabel(patch.approved ?? null),
            }
          : row,
      ),
    }));
  }

  async function decide(row, approved) {
    if (approving) return;
    setApproving(row.comparison_id);
    try {
      applyApproval(row.comparison_id, await setApproval(baseUrl, row.comparison_id, approved));
    } catch (exc) {
      setError(exc.message);
    } finally {
      setApproving("");
    }
  }

  async function clearDecision(row) {
    if (approving) return;
    setApproving(row.comparison_id);
    try {
      await clearApproval(baseUrl, row.comparison_id);
      applyApproval(row.comparison_id, { approved: null, approved_by: null, approved_at: null });
    } catch (exc) {
      setError(exc.message);
    } finally {
      setApproving("");
    }
  }

  const { rows, total, flagMix, stateMix, recentDealers, flaggedTotal, checkedTotal, saving,
          loadedOffset } = data;
  // Where the open row sits in the page: the overlay needs the row, and its
  // stepper needs the neighbours. Recomputed from `rows`, so an approval or a
  // reload behind the overlay steps through the fresh page.
  const openAt = useMemo(
    () => rows.findIndex((row) => row.comparison_id === openId),
    [rows, openId],
  );
  const open = openAt >= 0 ? rows[openAt] : null;
  const pages = Math.max(Math.ceil(total / PAGE), 1);
  const page = Math.floor(offset / PAGE);

  /**
   * Step one row, turning the page when the step runs off the end of it.
   *
   * A stepper confined to the loaded rows stops every twenty-five, which is not
   * what "next" means to somebody working through a queue. Going off either end
   * asks for the neighbouring page and remembers which end of it to open --
   * forwards lands on its first row, backwards on its last -- so the sequence
   * reads as if the whole list were in hand.
   */
  function step(by) {
    const at = rows.findIndex((row) => row.comparison_id === openIdRef.current);
    const next = at + by;
    if (next >= 0 && next < rows.length) {
      openRow(rows[next].comparison_id);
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
    if (!rows.length) {
      setStepTo(null);
      return;
    }
    const at = stepTo.edge === "first" ? 0 : rows.length - 1;
    openRow(rows[at].comparison_id);
    setStepTo(null);
  }, [stepTo, loadedOffset, rows, openRow]);
  const chosen = flagMix.find((one) => one.key === reason) || null;

  // Anything narrowing the list away from what it opens on. The reason counts as
  // one even though the tiles set it: a filter you can turn on from a tile and
  // can only turn off from that same tile is a filter somebody loses.
  const filtered =
    show !== "flagged" || Boolean(reason) || Boolean(dealerId.trim()) || states.length > 0;

  function clearFilters() {
    setFilters({ show: "flagged", reason: "", dealerId: "", states: [], offset: 0 });
  }

  // Only the states something is actually filed in, each with how many accounts.
  // Read off every saved row rather than off the page, so the list does not
  // shrink as somebody narrows with it.
  const stateOptions = stateMix.map((one) => ({
    value: one.state_id,
    label: one.label,
    note: one.dealers,
  }));

  const render = useMemo(
    () => ({
      // Drawn here rather than by the table's `badge` kind: a row can carry several.
      flags: (row) => {
        const flags = row.flag_list || [];
        if (!flags.length) return <Badge word="clear">Nothing flagged</Badge>;
        const shown = flags.slice(0, BADGES_IN_A_CELL);
        const rest = flags.length - shown.length;
        return (
          <span className="inline-flex items-center gap-1.5">
            {shown.map((flag) => (
              <Badge key={flag.key} word="flagged">
                {flag.label}
              </Badge>
            ))}
            {rest > 0 && <span className="text-[11px] text-muted-foreground">+{rest} more</span>}
          </span>
        );
      },
      approval: (row) => (
        <ApprovalButtons
          size="sm"
          value={row.approved}
          busy={approving === row.comparison_id}
          onApprove={() => decide(row, true)}
          onDisapprove={() => decide(row, false)}
          onClear={() => clearDecision(row)}
        />
      ),
    }),
    // `baseUrl` too: the handlers close over it, and a memo keyed only on
    // `approving` would hand a stale base URL to a press made after a repoint.
    [approving, baseUrl],
  );

  // A queue emptied by the reason filter has to say which reason: "Nothing needs
  // a look" under a dropdown reading PPE not worn is the wrong statement.
  const emptyMessage = chosen
    ? `No rows raising “${chosen.label}”. Reset the reason to see the rest.`
    : show === "flagged"
      ? "Nothing needs a look. Switch to Everything for the full list."
      : "Nothing checked yet. Compare two photos and record a verdict, or leave Auto watch running.";

  // Before the first answer: the card, not the screen. Every tile here starts at
  // zero, and "0 flagged" is a finding — it must not be shown until it is one.
  // After every hook, so the hook order is the same down both branches.
  if (!loaded) {
    return error ? (
      <PageState
        kind="database"
        title="The verdicts did not load"
        detail={error}
        action="Try again"
        onRetry={() => load()}
      />
    ) : (
      <PageState
        kind="loading"
        title="Loading verdicts…"
        detail="Reading what has been checked."
      />
    );
  }

  return (
    <div className="flex flex-col gap-6">
      {/* Read across every saved row, narrowed only by the dealer, so they do
          not move while paging or filtering. Counters, not controls: the four
          reasons are the buttons below and "needs a look" is the segmented
          control in the band — a tile that also filtered was a third way to set
          state somebody had already set twice. */}
      <StatRow min="130px" size="sm">
        <Stat
          label="Needs a look"
          value={count(flaggedTotal)}
          note="rows with a reason"
          tone={flaggedTotal > 0 ? "danger" : "default"}
        />
        <Stat
          label="Nothing flagged"
          value={count(Math.max(checkedTotal - flaggedTotal, 0))}
          note="no reason raised"
        />
        <Stat label="Checked" value={count(checkedTotal)} note="pairs saved" tone="muted" />
        <Stat
          label="Flagged"
          // Off `checkedTotal`, which the API narrows by the dealer exactly as it
          // narrows `flaggedTotal`. The unfiltered `mix` would read over 100%
          // the moment somebody searched a dealer.
          value={checkedTotal ? `${Math.round((flaggedTotal / checkedTotal) * 100)}%` : EMPTY}
          note="of everything checked"
        />
      </StatRow>

      {/* One button per reason, with how many rows raise it. No heading: the
          words on the buttons say what they are, and the row sits directly under
          the counters it breaks down. Pressing the one already on turns it off —
          a control you can enter and not leave is a trap. */}
      {flagMix.length > 0 && (
        <Section bodyLayout="flex flex-wrap gap-2">
          {flagMix.map((one) => (
            <GhostButton
              key={one.key}
              size="sm"
              active={reason === one.key}
              onClick={() => narrow({ reason: reason === one.key ? "" : one.key })}
            >
              {one.label} · {count(one.rows)}
            </GhostButton>
          ))}
        </Section>
      )}

      <Section
        title="What has been checked"
        aside={<span className="text-xs text-muted-foreground">{count(total)} row(s)</span>}
        bodyless
      >
        {/* One band of controls, not three labelled boxes. The reason filter is
            the tiles above — a dropdown listing the same four counts was the
            same control twice, and the one with fewer words wins. */}
        <div className="px-6 py-3.5 border-b border-divider flex flex-wrap items-center gap-3">
          <Segmented options={SHOW} value={show} onChange={(next) => narrow({ show: next })} />
          <DealerSearch
            value={dealerId}
            onChange={(next) => narrow({ dealerId: next })}
            options={recentDealers}
          />
          <MultiSelect
            options={stateOptions}
            value={states}
            onChange={(next) => narrow({ states: next })}
            empty="All states"
            word="states"
          />
          {filtered && (
            <GhostButton size="sm" onClick={clearFilters}>
              Clear filters
            </GhostButton>
          )}
          <GhostButton size="sm" onClick={() => load()}>
            Refresh
          </GhostButton>
          <Segmented
            options={[
              { value: "list", label: "List" },
              { value: "grid", label: "Grid" },
            ]}
            value={view}
            onChange={setView}
          />
          {loading && (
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
        {error && (
          <div className="px-6 pt-4">
            <Notice tone="bad">{error}</Notice>
          </div>
        )}
        {!saving && (
          <div className="px-6 pt-4">
            <Notice tone="warn">
              Not being saved — no record database configured. Checks run but aren't kept until one is set.
            </Notice>
          </div>
        )}

        {/* Dimmed, not blanked, while the next page is out — the rows on screen
            are the page you just left, and greying them says so without the
            table collapsing and jumping the pager out from under the cursor. */}
        <div
          className={`transition-opacity duration-150 motion-reduce:transition-none ${
            loading ? "opacity-45" : "opacity-100"
          }`}
          aria-busy={loading}
        >
          {view === "grid" ? (
            <div className="max-h-[60vh] overflow-y-auto scroll-thin">
              <PairGrid rows={rows} onOpen={openRow} emptyMessage={emptyMessage} />
            </div>
          ) : (
            <DataTable
              plain
              columns={columns(render)}
              rows={rows}
              sort={sort}
              onSort={(key) => setSort((current) => nextSort(current, key))}
              onSelectRow={(row) => openRow(row.comparison_id)}
              rowKey={(row, index) => row.comparison_id || index}
              maxHeight="60vh"
              emptyMessage={emptyMessage}
            />
          )}
        </div>

        <div className="px-6 py-3.5 border-t border-divider flex items-center justify-between gap-3 flex-wrap">
          {/* The "not a pass" half stays however short this gets: an empty
              verdict column read as a clean bill is the one misreading this
              screen has to prevent. */}
          <span className="text-[11px] text-muted-foreground">
            {view === "grid" ? "Click a pair" : "Click a row"} for details. An empty verdict is
            not a pass.
          </span>
          <span className="ml-auto mr-2 text-[11px] text-muted-foreground tabular-nums shrink-0">
            {total
              ? `${count(offset + 1)}–${count(Math.min(offset + PAGE, total))} of ${count(total)}`
              : null}
          </span>
          {/* Through `narrow`, not straight to a setter: every filter on this
              screen goes through it so the offset and the filters are written in
              one update, and paging cannot race a filter change. */}
          <Pager
            total={total}
            limit={PAGE}
            offset={offset}
            onOffset={(next) => narrow({ offset: next })}
          />
        </div>
      </Section>

      <Details
        row={open}
        onClose={() => {
          openRow("");
          setStepTo(null);
        }}
        onRemove={remove}
        removing={Boolean(removing)}
        onApprove={(row) => decide(row, true)}
        onDisapprove={(row) => decide(row, false)}
        onClearApproval={clearDecision}
        approving={approving}
        loading={Boolean(stepTo)}
        // Disabled while a page turn is in flight: a second press would queue a
        // step against rows that are about to be replaced.
        onPrev={stepTo ? null : openAt > 0 || page > 0 ? () => step(-1) : null}
        onNext={
          stepTo
            ? null
            : openAt >= 0 && (openAt < rows.length - 1 || page < pages - 1)
              ? () => step(1)
              : null
        }
      />
    </div>
  );
}
