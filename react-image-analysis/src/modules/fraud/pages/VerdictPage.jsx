import EvidenceImage from "../components/EvidenceImage.jsx";
/**
 * Verdict — a worklist of flagged photo pairs, with an overlay for the open row.
 *
 * The table carries what you need to find a row; the overlay carries the rest.
 * The possible findings are defined once, server-side, in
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
import { useListLoad } from "../lib/listLoad.js";
import { useReportFilters } from "../lib/useReportFilters.js";
import { defaultVerdictView } from "../routes.js";
import { useDelayed } from "../lib/useDelayed.js";
import { ScreenSkeleton } from "../components/Skeleton.jsx";

import DataTable, { nextSort } from "../components/DataTable.jsx";
import { DealerName, ProjectName, UserName } from "../components/Subject.jsx";
import { JudgementCard } from "../components/JudgementPanel.jsx";
import { PairCards, UploadCard } from "../components/PairView.jsx";
import {
  ApprovalButtons,
  Badge,
  Btn,
  ChoiceMenu,
  Chip,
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
  areaClass,
} from "../components/ui.jsx";
import {
  clearApproval,
  decideReview,
  deleteVerdict,
  getReviewItem,
  getVerdicts,
  setApproval,
} from "../api.js";
import { EMPTY, count, dayOnly, shortDate, waitingWord } from "../lib/format.js";

const PAGE = 25;
const BADGES_IN_A_CELL = 2;
const DEFAULT_FILTERS = { show: "flagged", reason: "", dealerId: "", states: [], offset: 0, pipelineState: "" };
const defaultsFor = (params) => ({ ...DEFAULT_FILTERS, show: defaultVerdictView(params) });

// "Needs a look" is wider than the flags: a photograph somebody objected their
// way past the door is work until head office rules on it, however clean the
// judge found its pair. The server decides that with one predicate -- see
// `needs_person` in app/api/v1/endpoints/compare.py -- rather than this screen
// asking twice and stitching two pages together.
const SHOW = [
  { value: "flagged", label: "Needs a look" },
  { value: "challenged", label: "Awaiting approval" },
  { value: "all", label: "Everything" },
];

/** What head office made of the photograph, in the words the badge prints. */
const REVIEW_WORD = { awaiting: "Awaiting approval", approved: "Approved", upheld: "Flag upheld" };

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
    // Names, not numbers. The number is still what the row is keyed by, what
    // the dealer box searches and what the overlay shows -- see
    // components/Subject.jsx. The cell value stays the NAME so the column sorts
    // the way it reads.
    ["dealer", "id", "Dealer", render.dealer],
    // The CRM site this pair is about, where the account has exactly one.
    ["project", "id", "Project", render.project],
    ["post_user", "id", "Logged by", render.user],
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
// A rule's outcome as a badge tone: the two that flag are filled, a note is muted.
const RULE_TONE = { fraud: "flagged", suspected: "near", note: "none" };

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
    // Kept beside the label so the cell can open the subject without parsing it
    // back out of a string.
    dealer_id: verdict.dealer_id || null,
    flag_list: flags,
    why: flags.find((flag) => flag.detail)?.detail || null,
    // `approved` itself stays a real boolean or null, so the buttons can tell
    // true, false and undecided apart.
    approval_label: approvalLabel(verdict.approved),
    // The NAME alone, and it is what the column sorts on. The number is on the
    // row already and the overlay draws it.
    dealer: verdict.dealer_name || (verdict.dealer_id ? "unnamed dealer" : null),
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
 * Both halves of a flagged pair, never one. A single photograph out of a pair
 * says nothing about the finding — the whole claim is that these two are alike.
 * A row with nothing flagged makes no claim about a pair, so it shows the upload
 * alone.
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
        // Nothing flagged is no finding about a pair, so the tile shows the
        // upload alone -- at the height of a pair tile, so the grid stays even.
        const single = !flags.length;
        const halves = single ? [row.left_url || row.right_url] : [row.left_url, row.right_url];
        return (
          <button
            key={row.comparison_id}
            type="button"
            onClick={() => onOpen(row.comparison_id)}
            title={row.why || row.flags || ""}
            className="group flex flex-col gap-1.5 p-0 rounded-2xl border border-border bg-card
              overflow-hidden text-left cursor-pointer transition-colors
              hover:border-primary/50 focus-visible:outline-none focus-visible:border-ring
              focus-visible:ring-[3px] focus-visible:ring-ring/40"
          >
            <div
              className={`relative w-full grid gap-px bg-border ${single ? "grid-cols-1" : "grid-cols-2"}`}
            >
              {halves.map((url, half) => (
                <span
                  key={half}
                  className={`relative block bg-subtle overflow-hidden ${single ? "aspect-3/2" : "aspect-3/4"}`}
                >
                  {url ? (
                    <EvidenceImage src={url} alt="" loading="lazy" className="w-full h-full object-cover" />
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
                {row.needs_approval ? (
                  <Badge word="challenged">
                    {waitingWord(row)}{flags.length ? ` +${flags.length}` : ""}
                  </Badge>
                ) : flags.length ? (
                  <Badge word="flagged">
                    {flags[0].label}
                    {flags.length > 1 ? ` +${flags.length - 1}` : ""}
                  </Badge>
                ) : (
                  <Badge word="clear">Nothing flagged</Badge>
                )}
              </span>
              {!single && row.similarity_pct != null && (
                <span className="absolute top-1.5 right-1.5 inline-flex items-center h-4.5 px-1.5 rounded-lg bg-foreground/75 text-[10px] font-mono text-background">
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

/**
 * The head office ruling on the PHOTOGRAPH, which is not the tick on the pair.
 *
 * The tick beside the title is one reviewer's opinion of one comparison and
 * nothing downstream reads it. This is the gate: until somebody rules, a
 * photograph that was argued past the intake door is held out of a stage reading,
 * and the row stays on the worklist. It is keyed on the photograph rather than on
 * the pair because a challenged photograph can reach head office with no pair
 * behind it at all -- see app/core/review_record.py.
 *
 * Two pieces: where the photograph stands, first in the overlay because it is the
 * thing to DO with the row, and the ruling itself, pinned to the overlay's foot.
 */

/** A ground the review was opened on, in the tone the worklist gives it. */
const GROUND_TONE = { fraud: "flagged", challenge: "challenged" };

/**
 * Where the photograph stands with head office. While it waits it is tinted in
 * the accent -- the action to take -- and says why it is held; once ruled it is
 * the ruling, who made it, and their sentence.
 */
function ReviewStanding({ row, baseUrl }) {
  // What the logged verdict says about this photograph: the rules that fired and
  // the judge's own reason. Read off the review item rather than the pair, which
  // carries only the grounds the review was opened on (`review_reason`). Apart
  // from those grounds on purpose -- `judge_reason` is why the verdict said what it
  // said; the grounds are why a person is being asked.
  const [verdict, setVerdict] = useState(null);
  const imageId = row.review_image_id;
  useEffect(() => {
    if (!imageId || !baseUrl) return undefined;
    const controller = new AbortController();
    setVerdict(null);
    getReviewItem(baseUrl, imageId, controller.signal, row.subject ?? row.review_subject ?? "")
      .then((item) =>
        setVerdict({ rules: item.rules || [], reason: item.judge_reason || "" }),
      )
      .catch(() => {
        /* the ruling does not depend on it; the section simply stays out */
      });
    return () => controller.abort();
  }, [baseUrl, imageId, row.subject, row.review_subject]);
  const waiting = row.review_state === "awaiting";
  const grounds = row.review_reason || [];
  // Said once. Rule names already on the row's "Rules that fired", and a reason
  // the finding or the model's card already reads out, are not repeated here.
  const fired = new Set((row.rules || []).map((one) => one.name));
  const moreRules = (verdict?.rules || []).filter((name) => !fired.has(name));
  const readOut = new Set(
    [...(row.flag_list || []).map((flag) => flag.detail), row.judgement?.pair_reason].filter(Boolean),
  );
  const reason = verdict?.reason && !readOut.has(verdict.reason) ? verdict.reason : "";
  return (
    <div
      className={`flex flex-col gap-2 px-4 py-3 rounded-xl border ${
        waiting ? "border-primary/25 bg-primary/5" : "border-border bg-subtle"
      }`}
    >
      <span className="flex items-center gap-2 flex-wrap text-xs">
        <span className={`font-semibold ${waiting ? "text-primary" : "text-foreground"}`}>
          {REVIEW_WORD[row.review_state] || row.review_state}
        </span>
        {grounds.length > 0 && (
          <>
            <span className="text-muted-foreground">· why</span>
            {grounds.map((ground) => (
              <Badge key={ground} word={GROUND_TONE[ground] || "none"}>
                {ground}
              </Badge>
            ))}
          </>
        )}
        {row.challenger && <Chip label="objected">{row.challenger}</Chip>}
      </span>

      {row.challenge_reason && (
        <p className="m-0 text-sm text-foreground/85 leading-relaxed">
          “{row.challenge_reason}”
        </p>
      )}

      {moreRules.length > 0 && (
        <span className="flex items-center gap-1.5 flex-wrap">
          <span className="text-[11px] text-muted-foreground mr-1">Rules</span>
          {moreRules.map((name) => (
            <Badge key={name} word="flagged">
              {name}
            </Badge>
          ))}
        </span>
      )}
      {reason && (
        <p className="m-0 text-xs text-foreground/85 leading-relaxed">
          <span className="text-muted-foreground mr-1.5">Reason</span>
          {reason}
        </p>
      )}

      {waiting ? (
        <p className="m-0 text-xs text-foreground/80 leading-relaxed">
          This photograph was turned away at intake and somebody at the site objected, so
          it came through on their word. It is held out of a stage reading until head
          office rules. Write what you decided and why — the ruling is not accepted
          without it.
        </p>
      ) : (
        <span className="text-[11px] text-muted-foreground">
          {row.review_note ? `“${row.review_note}” — ` : ""}
          {row.review_decided_by || "somebody"}
          {row.review_decided_at ? `, ${shortDate(row.review_decided_at)}` : ""}
        </span>
      )}
    </div>
  );
}

/**
 * The ruling, at the foot of the overlay so it stays in reach however long the
 * evidence above runs. Keyed on the photograph by its caller, so a sentence
 * typed for one row is never carried onto the next.
 *
 * **The note is required and the server refuses a blank one with a 400.** A
 * ruling with no sentence against it is the one thing the queue exists to
 * prevent, so the buttons stay down until there is one rather than letting the
 * press fail.
 */
function DecisionBar({ row, busy, onDecide }) {
  const [note, setNote] = useState("");
  // Which button was pressed, so the spinner lands on it and not on both.
  const [pressed, setPressed] = useState(null);
  const said = note.trim();
  const press = (approved) => {
    setPressed(approved);
    onDecide(row, approved, said);
  };
  return (
    <div className="flex flex-col gap-2.5">
      <label htmlFor="review-note" className="text-sm font-semibold text-foreground">
        Why this goes through, or why the refusal stands
      </label>
      <textarea
        id="review-note"
        className={areaClass}
        rows={2}
        value={note}
        placeholder="Write what you decided and why"
        onChange={(event) => setNote(event.target.value)}
      />
      <div className="flex items-center gap-2 flex-wrap">
        <span className="w-full sm:w-auto sm:mr-auto text-[11px] text-muted-foreground">
          {said ? "" : "A sentence is required before either button."}
        </span>
        <Btn
          kind="destructive"
          size="lg"
          busy={busy && pressed === false}
          disabled={busy || !said}
          onClick={() => press(false)}
        >
          Uphold the refusal
        </Btn>
        <Btn
          kind="primary"
          size="lg"
          busy={busy && pressed === true}
          disabled={busy || !said}
          onClick={() => press(true)}
        >
          Let it through
        </Btn>
      </div>
    </div>
  );
}

// The two ways out of the overlay to another screen, drawn as links: they move
// somebody elsewhere rather than change anything here.
const LINK =
  "inline-flex items-center p-0 border-0 bg-transparent rounded text-xs font-semibold " +
  "text-foreground cursor-pointer hover:underline underline-offset-2 " +
  "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/30";

/** The open row: the reasons in full, the two photographs, the facts behind them. */
function Details({ row, onClose, onRemove, removing, onApprove, onDisapprove, onClearApproval,
                  approving, onDecideReview, deciding, onPrev, onNext, loading, baseUrl,
                  onNavigate }) {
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
  const subject = row.subject ?? row.review_subject ?? "";

  return (
    <Modal
      open
      onClose={onClose}
      onPrev={onPrev}
      onNext={onNext}
      maxWidth="900px"
      title={
        <div className="flex flex-col gap-2 min-w-0">
          <div className="flex items-center gap-1.5 flex-wrap">
            {/* What head office made of the photograph, where it reached them at
                all. Beside the finding rather than instead of it: the two are
                different questions about the same row. */}
            {row.review_state && (
              <Badge
                word={row.review_state === "awaiting" ? "challenged" : row.review_state}
              >
                {REVIEW_WORD[row.review_state] || row.review_state}
              </Badge>
            )}
            {/* A person's own decision on the pair, apart from the ruling beside
                it. Pressing the side already on clears it. */}
            <Badge word="checked">{approvalLabel(row.approved) || "Not decided"}</Badge>
            <ApprovalButtons
              size="sm"
              value={row.approved}
              busy={approving === row.comparison_id}
              onApprove={() => onApprove(row)}
              onDisapprove={() => onDisapprove(row)}
              onClear={() => onClearApproval(row)}
            />
          </div>
          <h2 className="m-0 text-lg font-bold tracking-tight text-foreground">
            {flags.length ? flags.map((flag) => flag.label).join(" · ") : "Nothing flagged"}
          </h2>
        </div>
      }
      toolbar={
        <div className="flex items-center gap-4 flex-wrap">
          {/* The same upload, followed through all four steps. Handing over the
              corpus id and this comparison means the Workflow screen scopes
              itself to THIS row rather than to whatever ran most recently. */}
          {onNavigate && (
            <button
              type="button"
              className={LINK}
              title="Follow this photograph through the whole pipeline"
              onClick={() =>
                onNavigate("workflow", {
                  subject: {
                    image_id: row.left_image_id || "",
                    source_url: row.left_url || "",
                    comparison_ids: row.comparison_id ? [row.comparison_id] : [],
                    label: row.dealer_name || "this pair",
                  },
                })
              }
            >
              View in workflow →
            </button>
          )}
          {/* Every visit of the dealer, on History: what a reviewer needs to see
              to judge "unlike the dealer's photos" against the whole account. */}
          {onNavigate && row.dealer_id && (
            <button
              type="button"
              className={LINK}
              title="Every visit of this dealer, on History"
              onClick={() =>
                onNavigate("history", {
                  subject: {
                    kind: "dealer",
                    id: String(row.dealer_id),
                    label: row.dealer_name || String(row.dealer_id),
                  },
                })
              }
            >
              Dealer's visits →
            </button>
          )}
          <button
            type="button"
            onClick={() => onRemove(row)}
            title="Remove from list"
            className="ml-auto h-8 px-3 inline-flex items-center rounded-xl border border-border bg-card
              text-xs font-semibold text-destructive shadow-sm cursor-pointer hover:bg-destructive/5
              focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/30"
          >
            {removing ? "Removing…" : "Remove"}
          </button>
        </div>
      }
      footer={
        row.review_state === "awaiting" ? (
          <DecisionBar
            key={`${row.review_image_id}|${subject}`}
            row={row}
            busy={deciding === row.review_image_id}
            onDecide={onDecideReview}
          />
        ) : null
      }
    >
      {/* Where the photograph stands with head office, first because it is the
          thing to DO with this row -- everything below it is evidence to do it
          on. Drawn only where the photograph reached the queue at all. */}
      {row.review_state && <ReviewStanding row={row} baseUrl={baseUrl} />}

      {/* The label only where it disambiguates: with one flag the heading
          already named it. `flag.reason` is never drawn — it is a constant per
          rule, so it says nothing about this row the label has not said. */}
      <div className="flex flex-col gap-2.5">
        {flags.length > 0 ? (
          flags.map((flag) => (
            <div key={flag.key} className="flex flex-col gap-1">
              {flags.length > 1 && (
                <span className="text-sm font-semibold text-foreground">{flag.label}</span>
              )}
              {flag.detail && (
                <p className="m-0 text-sm text-foreground/85 leading-relaxed">{flag.detail}</p>
              )}
            </div>
          ))
        ) : (
          <p className="m-0 text-xs text-muted-foreground leading-relaxed">
            Nothing flagged. Not proof the visit is genuine — none of the checks found
            anything in these photos or nearby records.
          </p>
        )}

        {/* Which verdict rules fired on this upload -- the rule set's own names, so
            a reviewer can find the rule on the Rules screen. A note never flags. */}
        {(row.rules || []).length > 0 && (
          <div className="flex items-center gap-1.5 flex-wrap">
            <span className="text-[11px] text-muted-foreground mr-1">Rules that fired</span>
            {row.rules.map((one) => (
              <Badge key={one.id} word={RULE_TONE[one.outcome] || "none"}>{one.name}</Badge>
            ))}
          </div>
        )}
      </div>

      {/* The pair and the numbers about the two together -- see
          components/PairView.jsx. With nothing flagged there is no finding about
          a pair, so the upload is drawn alone and the photograph it was compared
          against is left out. */}
      {flags.length ? (
        <PairCards row={row} baseUrl={baseUrl} />
      ) : (
        <UploadCard row={row} baseUrl={baseUrl} />
      )}

      {/* How sure the model is of the fraud call, the sentence behind that
          number, the pair, the dealer's photos and the site. The same readings
          Side by side draws, off the saved row. */}
      <JudgementCard
        judgement={row.judgement}
        band={row.band}
        verdict={row.verdict}
        place={row.dealer_place}
        similarity={row.similarity}
        single={!flags.length}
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

      <div className="pt-3 border-t border-dashed border-divider text-[11px] text-muted-foreground flex flex-wrap justify-between gap-x-4 gap-y-1">
        <span className="flex flex-wrap gap-x-3">
          {row.decided_by === "judgement" && (
            <span className="font-semibold text-foreground">This verdict is the model's.</span>
          )}
          {row.approved != null && (
            <span>
              {row.approved ? "approved" : "disapproved"}
              {row.approved_by && ` by ${row.approved_by}`}
              {row.approved_at && ` · ${shortDate(row.approved_at)}`}
            </span>
          )}
        </span>
        <span className="font-mono">Checked {shortDate(row.compared_at)}</span>
      </div>
    </Modal>
  );
}

export default function VerdictPage({ baseUrl, live, revision, onChanged, onNavigate }) {
  // Opens on the work, not the archive: `flagged` is the question this screen asks.
  const [filters, setFilters] = useReportFilters(defaultsFor);
  const [data, setData] = useState({
    rows: [], total: 0, flagMix: [], stateMix: [], recentDealers: [],
    flaggedTotal: 0, awaitingTotal: 0, needsPersonTotal: 0, checkedTotal: 0, saving: true,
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
  // One ruling at a time, held by the photograph's id -- the key the review is on.
  const [deciding, setDeciding] = useState("");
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

  const { show, reason, dealerId, states, offset, pipelineState } = filters;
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
      // A reason is a property of the pair and `challenged` is a property of the
      // photograph, so the two together are a real question -- but not one this
      // screen offers, and a control that silently kept both would show a list
      // neither button describes.
      if (next.show !== "flagged") next.reason = "";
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
          pipeline_state: pipelineState || undefined,
          // `needs_person`, not `flagged`: the default worklist is every row
          // raising a reason OR waiting on a person. Omitted rather than false
          // for `all` -- false asks for the rows that are neither.
          needs_person: show === "flagged" ? true : undefined,
          awaiting: show === "challenged" ? true : undefined,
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
            awaitingTotal: body.awaiting_total || 0,
            needsPersonTotal: body.needs_person_total || 0,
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
    [baseUrl, live, offset, show, reason, dealerId, stateKey, pipelineState],
  );

  // At once when the screen opens; debounced after that, for the typing.
  useListLoad(load, revision);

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

  /**
   * Head office rules on the photograph. The gate, not the tick beside it.
   *
   * Keyed on `review_image_id` because `image_reviews` is: one photograph can sit
   * behind several pairs, and ruling on it rules on all of them. So the answer is
   * patched onto EVERY row carrying that photograph rather than onto the one that
   * was open, which is what stops the list contradicting itself a scroll away.
   *
   * The row is left in place rather than re-read. It leaves the worklist on the
   * next load, which is the honest moment: it is still the row somebody just
   * ruled on, and having it vanish under the press reads as a mistake.
   */
  async function rule(row, approved, note) {
    const imageId = row.review_image_id;
    if (!imageId || deciding) return;
    setDeciding(imageId);
    setError("");
    try {
      const answer = await decideReview(baseUrl, imageId, {
        approved,
        subject: row.subject ?? row.review_subject ?? "",
        note,
      });
      setData((current) => ({
        ...current,
        rows: current.rows.map((one) =>
          one.review_image_id === imageId && (one.subject ?? one.review_subject ?? "") === (row.subject ?? row.review_subject ?? "")
            ? {
                ...one,
                review_state: approved ? "approved" : "upheld",
                needs_approval: false,
                review_note: answer?.note ?? note,
                review_decided_by: answer?.reviewer ?? "head office",
                review_decided_at: answer?.decided_at ?? null,
              }
            : one,
        ),
      }));
      onChanged?.();
    } catch (exc) {
      setError(exc.message);
    } finally {
      setDeciding("");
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

  const { rows, total, flagMix, stateMix, recentDealers, flaggedTotal, awaitingTotal,
          needsPersonTotal, checkedTotal, saving,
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
    show !== "flagged" || Boolean(reason) || Boolean(dealerId.trim()) || states.length > 0 || Boolean(pipelineState);

  function clearFilters() {
    setFilters(DEFAULT_FILTERS);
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
        // The objection comes first and is drawn whatever the flags say: a
        // challenged photograph with a clean pair carries no other mark, and
        // "Nothing flagged" on its own would read as settled.
        const challenge = row.needs_approval ? (
          <Badge word="challenged">{waitingWord(row)}</Badge>
        ) : null;
        if (!flags.length) {
          return challenge || <Badge word="clear">Nothing flagged</Badge>;
        }
        const shown = flags.slice(0, BADGES_IN_A_CELL - (challenge ? 1 : 0));
        const rest = flags.length - shown.length;
        return (
          <span className="inline-flex items-center gap-1.5">
            {challenge}
            {shown.map((flag) => (
              <Badge key={flag.key} word="flagged">
                {flag.label}
              </Badge>
            ))}
            {rest > 0 && <span className="text-[11px] text-muted-foreground">+{rest} more</span>}
          </span>
        );
      },
      dealer: (row) => <DealerName id={row.dealer_id} name={row.dealer_name} />,
      // The stored mapping first, and its BASIS decides how it is drawn. A
      // `recent` pick is the CRM's newest project on the account and matched
      // nothing on the ground, so it is shown greyed with the reason in the
      // tooltip rather than as this row's site. Falling back to `dealerId`
      // guesses from the account, which for a dealer with several projects
      // correctly refuses to name one.
      project: (row) =>
        row.project_id ? (
          <span
            className={row.project_trustworthy ? "" : "text-muted-foreground"}
            title={
              row.project_trustworthy
                ? `Matched to this site (${row.project_basis})`
                : `Not matched on the ground (${row.project_basis}) — the CRM's newest `
                  + `project on this account, not necessarily this photograph's site`
            }
          >
            <ProjectName id={row.project_id} />
          </span>
        ) : (
          <ProjectName dealerId={row.dealer_id} />
        ),
      user: (row) => <UserName id={row.post_user} />,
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
      : show === "challenged"
        ? "Nothing is waiting on a ruling. A photograph appears here when somebody at the "
          + "site objects to it being turned away, or when a pair is flagged."
        : "Nothing checked yet. Compare two photos and record a verdict, or leave Auto watch running.";

  // Before the first answer: not the screen, because every tile here starts at
  // zero and "0 flagged" is a finding — it must not be shown until it is one.
  // Nothing at all for a fast first load, and the screen's shape in shimmer for
  // a slow one, the CRM panel's way. Hooks above the return, so the hook order
  // is the same down both branches.
  const slowFirstLoad = useDelayed(!loaded && !error);
  if (!loaded) {
    return error ? (
      <PageState
        kind="database"
        title="The verdicts did not load"
        detail={error}
        action="Try again"
        onRetry={() => load()}
      />
    ) : slowFirstLoad ? (
      <ScreenSkeleton label="Loading verdicts" />
    ) : null;
  }

  return (
    <div className="flex flex-col gap-6">
      <Section
        title="What has been checked"
        aside={
          // Read across every saved row, narrowed only by the dealer, so it does
          // not move while paging or filtering. Counters, not controls: the
          // reasons are the "All reasons" menu in the band below, and "needs a
          // look" is the segmented control beside it.
          // "Needs a look" is the length of the list of that name: a reason, OR a
          // photograph waiting on head office. It printed the flagged count alone,
          // 1 against a list of 2 on stage (2026-10-26).
          <Dropdown
            label="Summary"
            tone={needsPersonTotal > 0 ? "danger" : "default"}
            panelClass="w-64"
          >
            <SummaryLine
              label="Needs a look"
              value={count(needsPersonTotal)}
              note="a reason, or waiting on a person"
              danger={needsPersonTotal > 0}
            />
            <SummaryLine
              label="Awaiting approval"
              value={count(awaitingTotal)}
              note="waiting on head office"
              danger={awaitingTotal > 0}
              active={show === "challenged"}
              onClick={() => narrow({ show: show === "challenged" ? "flagged" : "challenged" })}
            />
            <SummaryLine
              label="Raising a reason"
              value={count(flaggedTotal)}
              note="rows with a reason"
            />
            <SummaryLine
              label="Nothing flagged"
              value={count(Math.max(checkedTotal - flaggedTotal, 0))}
              note="no reason raised"
            />
            <SummaryLine label="Checked" value={count(checkedTotal)} note="pairs saved" />
            <SummaryLine
              label="Flagged"
              // Off `checkedTotal`, which the API narrows by the dealer exactly as
              // it narrows `flaggedTotal`. The unfiltered `mix` would read over
              // 100% the moment somebody searched a dealer.
              value={checkedTotal ? `${Math.round((flaggedTotal / checkedTotal) * 100)}%` : EMPTY}
              note="of everything checked"
            />
          </Dropdown>
        }
        bodyless
      >
        {/* One band of controls, not three labelled boxes. The reason sits
            beside the state filter as the same kind of button, with each
            reason's count in its menu -- one control, not a second copy of it
            inside the summary. */}
        <div className="px-6 py-3.5 border-b border-divider flex flex-wrap items-center gap-3">
          <Segmented options={SHOW} value={show} onChange={(next) => narrow({ show: next })} />
          <ChoiceMenu
            options={["in_review", "cleared", "closed"].map((value) => ({
              value, label: value === "in_review" ? "In review" : value === "cleared" ? "Cleared" : "Closed",
            }))}
            value={pipelineState}
            onChange={(next) => narrow({ pipelineState: next, show: "all", reason: "" })}
            empty="All pipeline statuses"
          />
          <DealerSearch
            value={dealerId}
            onChange={(next) => narrow({ dealerId: next })}
            options={recentDealers}
          />
          <ChoiceMenu
            options={flagMix.map((one) => ({
              value: one.key,
              label: one.label,
              note: count(one.rows),
              hint: one.reason,
            }))}
            value={reason}
            onChange={(next) => narrow({ reason: next })}
            empty="All reasons"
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

        {/* Kept, not blanked or dimmed, while the next page is out — the CRM
            panel's tables do the same. A load answers in about 50 ms, and fading
            the rows for that long was a flicker, not a signal. */}
        <div aria-busy={loading}>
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
        baseUrl={baseUrl}
        onNavigate={onNavigate}
        onClose={() => {
          openRow("");
          setStepTo(null);
        }}
        onRemove={remove}
        removing={Boolean(removing)}
        onApprove={(row) => decide(row, true)}
        onDisapprove={(row) => decide(row, false)}
        onClearApproval={clearDecision}
        onDecideReview={rule}
        deciding={deciding}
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
