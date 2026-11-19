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
import { useDropMissingOpen, useOpenParam } from "../lib/useOpenParam.js";
import { defaultVerdictView } from "../routes.js";
import { useDelayed } from "../lib/useDelayed.js";
import { ScreenSkeleton } from "../components/Skeleton.jsx";

import DataTable, { nextSort } from "../components/DataTable.jsx";
import { DealerName, ProjectName, UserName } from "../components/Subject.jsx";
import { JudgementReadings, ModelCall } from "../components/JudgementPanel.jsx";
import { PairCards, UploadCard } from "../components/PairView.jsx";
import {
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
import { decideReview, getReviewItem, getVerdictEmployees, getVerdicts } from "../api.js";
import VerdictExport from "../components/VerdictExport.jsx";
import EmployeeCounts from "../components/EmployeeCounts.jsx";
import { EMPTY, count, dayOnly, shortDate, waitingWord } from "../lib/format.js";

const PAGE = 25;
const BADGES_IN_A_CELL = 2;
// `rule` is the fraud type: one verdict rule that fired ("Edited copy on another
// account"), finer than `reason`, which is the flag it raised ("Same photograph").
const DEFAULT_FILTERS = {
  show: "flagged", reason: "", rule: "", dealerId: "", states: [], offset: 0, pipelineState: "",
};

/** A rule's outcome, as its menu hint. */
const OUTCOME_WORD = { fraud: "fraud", suspected: "suspected", note: "a note, never flags" };
const defaultsFor = (params) => ({ ...DEFAULT_FILTERS, show: defaultVerdictView(params) });

// "Needs a look" is wider than the flags: a photograph somebody objected their
// way past the door is work until head office rules on it, however clean the
// judge found its pair. The server decides that with one predicate -- see
// `needs_person` in app/api/v1/endpoints/compare.py -- rather than this screen
// asking twice and stitching two pages together.
//
// "Decided" is the photographs head office has ruled on, approved or upheld. They
// leave "Needs a look" the moment the ruling lands, however their pairs are
// flagged (stage, 2026-10-29), and are read back here.
const SHOW = [
  { value: "flagged", label: "Needs a look" },
  { value: "challenged", label: "Awaiting" },
  { value: "decided", label: "Decided" },
  { value: "all", label: "All" },
];

const PIPELINE_WORD = { in_review: "In review", cleared: "Cleared", closed: "Closed" };

/** One labelled control inside the Filters menu. */
function FilterRow({ label, children }) {
  return (
    <div className="flex items-center justify-between gap-3">
      <span className="text-[11px] font-semibold text-muted-foreground">{label}</span>
      {children}
    </div>
  );
}

/** The views a reason narrows: both are about pairs that raise one. */
const REASON_VIEWS = new Set(["flagged", "decided"]);

/** What head office made of the photograph, in the words the badge prints. */
const REVIEW_WORD = { awaiting: "Awaiting approval", approved: "Approved", upheld: "Flag upheld" };

const APPROVAL_WORD = { true: "Approved", false: "Disapproved" };

/**
 * A person's old tick or cross on the pair, in words, for the grid tile. The
 * quick approve buttons that set it are gone (2026-10-28): the ruling at the
 * overlay's foot is the one decision this screen takes.
 */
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
    // the IHB box searches and what the overlay shows -- see
    // components/Subject.jsx. The cell value stays the NAME so the column sorts
    // the way it reads. Every account here is an IHB OWNER, so it says IHB.
    ["dealer", "id", "IHB", render.dealer],
    // The CRM site this pair is about, where the account has exactly one.
    ["project", "id", "Project", render.project],
    ["post_user", "id", "Logged by", render.user],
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
  // A row only a verdict rule raised -- "AI judge says reused", "Shared between
  // accounts" -- has no word in the older flag list. Its rules stand in, with
  // their own sentences, so the list names the reason instead of "Nothing
  // flagged" and an empty Why (2026-10-29).
  const raised = (verdict.rules || []).filter((one) => one.outcome === "fraud" || one.outcome === "suspected");
  const flags = (verdict.flags || []).length
    ? verdict.flags
    : raised.map((one) => ({ key: one.id, label: one.name, detail: one.reason || "" }));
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
    approval_label: approvalLabel(verdict.approved),
    // The NAME alone, and it is what the column sorts on. The number is on the
    // row already and the overlay draws it.
    dealer: verdict.dealer_name || (verdict.dealer_id ? "unnamed IHB" : null),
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
                {row.dealer || "no IHB"}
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
 * Two pieces: where the photograph stands, last in the overlay's body so it sits
 * right over the ruling it asks for, and the ruling itself, pinned to the foot.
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
        // Worded by why it waits: the queue held only objections when this was
        // first written, and a fraud flag was told it had been objected through.
        <p className="m-0 text-xs text-foreground/80 leading-relaxed">
          {row.challenged
            ? "This photograph was turned away at intake and somebody at the site objected, so it came through on their word."
            : "The fraud check flagged this photograph."}{" "}
          It is held out of a stage reading until head office rules.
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
 * **The note is optional.** The server refuses a blank one with a 400, so a
 * press with nothing typed sends "Fraud" or "Not fraud" as the note.
 */
function DecisionBar({ row, busy, onDecide }) {
  const [note, setNote] = useState("");
  // Which button was pressed, so the spinner lands on it and not on both.
  const [pressed, setPressed] = useState(null);
  const said = note.trim();
  const press = (approved) => {
    setPressed(approved);
    // The server refuses a blank note, so an empty one goes as the verdict's own word.
    onDecide(row, approved, said || (approved ? "Not fraud" : "Fraud"));
  };
  return (
    <div className="flex flex-col gap-2.5">
      <label htmlFor="review-note" className="text-sm font-semibold text-foreground">
        Note (optional)
      </label>
      <textarea
        id="review-note"
        className={areaClass}
        rows={2}
        value={note}
        placeholder="Add a reason if you want one"
        onChange={(event) => setNote(event.target.value)}
      />
      <div className="flex items-center justify-end gap-2 flex-wrap">
        <Btn
          kind="destructive"
          size="lg"
          busy={busy && pressed === false}
          disabled={busy}
          onClick={() => press(false)}
        >
          Fraud
        </Btn>
        <Btn
          kind="primary"
          size="lg"
          busy={busy && pressed === true}
          disabled={busy}
          onClick={() => press(true)}
        >
          Not fraud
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

/**
 * The open row. The features first -- the rules that fired, the two photographs
 * with the IHB behind each, the readings -- and the verdict in words at the foot,
 * over the ruling: the reasons in full, the model's call, where head office stands.
 */
function Details({ row, onClose, onDecideReview, deciding, onPrev, onNext,
                  loading, baseUrl, onNavigate }) {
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
  // Flags, or the verdict rules standing in for them (`toRow`): either way a
  // claim about the pair, so the photo it was matched against is drawn.
  const flags = row.flag_list || [];
  const claims = flags.length > 0;
  const subject = row.subject ?? row.review_subject ?? "";

  return (
    <Modal
      open
      onClose={onClose}
      onPrev={onPrev}
      onNext={onNext}
      maxWidth="900px"
      title={
        <div className="flex items-center gap-x-4 gap-y-1 flex-wrap min-w-0">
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
          <h2 className="m-0 text-lg font-bold tracking-tight text-foreground">
            {flags.length ? flags.map((flag) => flag.label).join(" · ") : "Nothing flagged"}
          </h2>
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
          {/* Every visit of the IHB, on History: what a reviewer needs to see
              to judge "unlike the IHB's photos" against the whole account. */}
          {onNavigate && row.dealer_id && (
            <button
              type="button"
              className={LINK}
              title="Every visit of this IHB, on History"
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
              IHB's visits →
            </button>
          )}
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

      {/* The pair and the numbers about the two together -- see
          components/PairView.jsx. With nothing flagged and no rule raised there
          is no finding about a pair, so the upload is drawn alone and the
          photograph it was compared against is left out. */}
      {claims ? (
        <PairCards row={row} baseUrl={baseUrl} />
      ) : (
        <UploadCard row={row} baseUrl={baseUrl} />
      )}

      {/* The pair, the IHB's photos and the site. The same readings Side by side
          draws, off the saved row. */}
      <JudgementReadings
        judgement={row.judgement}
        place={row.dealer_place}
        similarity={row.similarity}
        single={!claims}
      />

      {/* The verdict in words, at the foot. The label only where it
          disambiguates: with one flag the heading already named it.
          `flag.reason` is never drawn — it is a constant per rule, so it says
          nothing about this row the label has not said. */}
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
      </div>

      {/* How sure the model is of the fraud call and the sentence behind it. */}
      <ModelCall
        judgement={row.judgement}
        band={row.band}
        verdict={row.verdict}
        single={!claims}
      />

      {/* Where the photograph stands with head office, last so it sits right over
          the ruling it asks for. Drawn only where the photograph reached the
          queue at all. */}
      {row.review_state && <ReviewStanding row={row} baseUrl={baseUrl} />}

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
    rows: [], total: 0, flagMix: [], ruleMix: [], stateMix: [], recentDealers: [],
    flaggedTotal: 0, awaitingTotal: 0, needsPersonTotal: 0, decidedTotal: 0, checkedTotal: 0,
    saving: true,
    // Which page `rows` actually holds. Not the same as `filters.offset`, which
    // changes the moment somebody pages: the two differ for as long as a fetch
    // is out, and that gap tells a pending page turn whether its rows landed.
    loadedOffset: 0,
  });
  // A step that ran off the end of the page: which page it waits for, and which
  // end of it to open when it arrives. `afterLoad`, when set, also waits for a
  // load newer than that one -- a re-read of the same page.
  const [stepTo, setStepTo] = useState(null);
  // How many answers have landed, so a re-read of the page already showing can
  // be told apart from the page as it was.
  const loads = useRef(0);
  const [sort, setSort] = useState({ key: null, dir: "desc" });
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  // One ruling at a time, held by the photograph's id -- the key the review is on.
  const [deciding, setDeciding] = useState("");
  // By id, not the row object: a remove re-reads the page and an object would go
  // stale. In the URL (`?open=`), so Back from another screen reopens it.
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

  const { show, reason, rule: fraudType, dealerId, states, offset, pipelineState } = filters;
  // The dependency `load` keys on. An array literal is a new object every render,
  // so a `useCallback` depending on `states` directly would rebuild on each one
  // and the effect below would refetch forever.
  const stateKey = states.join(",");
  // A reason IS a flag, so picking one implies `flagged` and `all` clears it. The
  // two controls therefore cannot be put into a state that contradicts itself.
  const narrow = (patch) =>
    setFilters((current) => {
      const next = { ...current, ...patch, offset: patch.offset ?? 0 };
      if (next.reason && !REASON_VIEWS.has(next.show)) next.show = "flagged";
      // A reason is a property of the pair and `challenged` is a property of the
      // photograph, so the two together are a real question -- but not one this
      // screen offers, and a control that silently kept both would show a list
      // neither button describes.
      if (!REASON_VIEWS.has(next.show)) next.reason = "";
      return next;
    });

  // What a load was for, so a list still showing the last filter's rows is not
  // read as this filter's (the open row would be dropped as missing).
  const listKey = [offset, show, reason, fraudType, dealerId, stateKey, pipelineState].join("|");
  // The screen's filters as the list request sends them, shared with Export CSV
  // so the file is always the list on screen, every page of it.
  const listFilters = useMemo(
    () => ({
      pipeline_state: pipelineState || undefined,
      // `needs_person`, not `flagged`: the default worklist is every row
      // raising a reason OR waiting on a person. Omitted rather than false
      // for `all` -- false asks for the rows that are neither.
      needs_person: show === "flagged" ? true : undefined,
      awaiting: show === "challenged" ? true : undefined,
      decided: show === "decided" ? true : undefined,
      flag: reason || undefined,
      rule: fraudType || undefined,
      dealer_id: dealerId.trim() || undefined,
      // Repeated once per state by `query()`. Undefined rather than an empty
      // array when nothing is chosen: `state=` would be a filter for the
      // state whose id is blank, which is no rows.
      state: stateKey ? stateKey.split(",").map(Number) : undefined,
    }),
    [pipelineState, show, reason, fraudType, dealerId, stateKey],
  );
  const load = useCallback(
    (signal) => {
      if (!live) return;
      setLoading(true);
      setError("");
      getVerdicts(baseUrl, { limit: PAGE, offset, ...listFilters }, signal)
        .then((body) => {
          setData({
            rows: (body.verdicts || []).map(toRow),
            total: body.total || 0,
            flagMix: body.flag_mix || [],
            ruleMix: body.rule_mix || [],
            stateMix: body.state_mix || [],
            recentDealers: body.recent_dealers || [],
            flaggedTotal: body.flagged_total || 0,
            awaitingTotal: body.awaiting_total || 0,
            needsPersonTotal: body.needs_person_total || 0,
            decidedTotal: body.decided_total || 0,
            checkedTotal: body.checked_total || 0,
            saving: body.saving !== false,
            loadedOffset: offset,
            loadedKey: listKey,
            loadCount: (loads.current += 1),
          });
          setLoaded(true);
        })
        .catch((exc) => {
          if (exc.name !== "AbortError") setError(exc.message);
        })
        .finally(() => setLoading(false));
    },
    [baseUrl, live, offset, listFilters],
  );

  // At once when the screen opens; debounced after that, for the typing.
  useListLoad(load, revision);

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
      moveOn(row);
    } catch (exc) {
      setError(exc.message);
    } finally {
      setDeciding("");
    }
  }

  /**
   * After a ruling, the next row in the list -- the reviewer is working through
   * a queue, and the row just ruled on has nothing left to do.
   *
   * On the same page it opens at once. Off the end of the page it depends on the
   * view: in Needs a look and Awaiting approval the ruled row leaves the list, so
   * the next page's first row slides onto this one -- the page is re-read and its
   * last row opened, where a page turn would skip that row. Elsewhere the ruled
   * row stays and it is an ordinary step. After the last row of all, the overlay
   * closes. The page is re-read either way, so the counts and the list catch up.
   */
  function moveOn(row) {
    const at = rows.findIndex((one) => one.comparison_id === row.comparison_id);
    if (at >= 0 && at + 1 < rows.length) {
      openRow(rows[at + 1].comparison_id);
      load();
      return;
    }
    if (page + 1 < pages) {
      if (show === "flagged" || show === "challenged") {
        setStepTo({ offset, edge: "last", afterLoad: loads.current, skip: row.comparison_id });
        load();
      } else {
        step(1);
      }
      return;
    }
    openRow("");
    load();
  }

  const { rows, total, flagMix, ruleMix, stateMix, recentDealers, flaggedTotal, awaitingTotal,
          needsPersonTotal, decidedTotal, checkedTotal, saving,
          loadedOffset, loadedKey, loadCount } = data;
  // Where the open row sits in the page: the overlay needs the row, and its
  // stepper needs the neighbours. Recomputed from `rows`, so an approval or a
  // reload behind the overlay steps through the fresh page.
  const openAt = useMemo(
    () => rows.findIndex((row) => row.comparison_id === openId),
    [rows, openId],
  );
  const open = openAt >= 0 ? rows[openAt] : null;
  // An `open` the loaded page does not hold (a stale link, a row since ruled
  // off the list) closes rather than waiting for a row that will not come.
  useDropMissingOpen(
    openId,
    rows.map((row) => row.comparison_id),
    loaded && !loading && loadedKey === listKey && !stepTo,
    setOpenId,
  );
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
    if (stepTo.afterLoad != null && !(loadCount > stepTo.afterLoad)) return;
    const at = stepTo.edge === "first" ? 0 : rows.length - 1;
    // The row just ruled on, still there because the re-read raced the ruling,
    // is not the next one: close rather than open it again.
    const target = rows[at] && rows[at].comparison_id !== stepTo.skip ? rows[at] : null;
    openRow(target ? target.comparison_id : "");
    setStepTo(null);
  }, [stepTo, loadedOffset, loadCount, rows, openRow]);
  const chosen = flagMix.find((one) => one.key === reason) || null;

  // Anything narrowing the list away from what it opens on. The reason counts as
  // one even though the tiles set it: a filter you can turn on from a tile and
  // can only turn off from that same tile is a filter somebody loses.
  const filtered =
    show !== "flagged" || Boolean(reason) || Boolean(fraudType) || Boolean(dealerId.trim()) || states.length > 0
    || Boolean(pipelineState);

  function clearFilters() {
    setFilters(DEFAULT_FILTERS);
  }

  // How many of the Filters menu's own filters are on, for its label.
  const menuFilters = [Boolean(fraudType), Boolean(reason), states.length > 0].filter(Boolean).length;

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
    }),
    [],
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
        : show === "decided"
          ? "Head office has not ruled on anything here yet."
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
              label="Decided"
              value={count(decidedTotal)}
              note="ruled on by head office"
              active={show === "decided"}
              onClick={() => narrow({ show: show === "decided" ? "flagged" : "decided" })}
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
        {/* One short band: what to look at, which IHB, and everything else in
            one Filters menu that says how many are on (Soumya, 2026-10-29: the
            band had eleven controls). No Refresh: the list re-reads after every
            ruling and whenever the screen's revision moves. */}
        <div className="px-6 py-3.5 border-b border-divider flex flex-wrap items-center gap-3">
          <Segmented options={SHOW} value={show} onChange={(next) => narrow({ show: next })} />
          <DealerSearch
            value={dealerId}
            onChange={(next) => narrow({ dealerId: next })}
            options={recentDealers}
          />
          <Dropdown
            label={menuFilters ? `Filters (${menuFilters})` : "Filters"}
            align="left"
            scroll={false}
            panelClass="w-72"
          >
            <div className="flex flex-col gap-2.5 p-2.5">
              {/* The fraud types: each verdict rule that has fired, with on how
                  many photographs -- an edited copy on the same account and on
                  another are two types under one "Same photograph" reason. */}
              <FilterRow label="Fraud type">
                <ChoiceMenu
                  options={ruleMix.map((one) => ({
                    value: one.id,
                    label: one.name,
                    note: count(one.photos),
                    hint: OUTCOME_WORD[one.outcome] || one.outcome,
                  }))}
                  value={fraudType}
                  onChange={(next) => narrow({ rule: next })}
                  empty="All fraud types"
                />
              </FilterRow>
              <FilterRow label="Reason">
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
              {/* Everything back to how the screen opens, the tab and the IHB
                  search included -- as it always did. */}
              {filtered && (
                <GhostButton size="sm" onClick={clearFilters}>
                  Clear filters
                </GhostButton>
              )}
            </div>
          </Dropdown>
          {/* The pipeline status is the tabs' question asked another way, so it
              has no control of its own (Soumya, 2026-10-29). It still arrives on
              the Pipeline screen's In review / Cleared / Closed links, and a
              filter in force is never hidden: it shows here, with a way off. */}
          {pipelineState && (
            <span className="inline-flex items-center gap-1 h-7 pl-2.5 pr-1 rounded-xl border border-primary/40
              bg-primary/10 text-xs font-semibold text-primary">
              Status: {PIPELINE_WORD[pipelineState] || pipelineState}
              <button
                type="button"
                aria-label="Remove the status filter"
                title="Remove the status filter"
                onClick={() => narrow({ pipelineState: "" })}
                className="w-5 h-5 grid place-items-center rounded-lg border-0 bg-transparent text-primary
                  cursor-pointer hover:bg-primary/15"
              >
                ×
              </button>
            </span>
          )}
          <span className="ml-auto">
            <VerdictExport
              baseUrl={baseUrl}
              params={listFilters}
              tag={`verdicts-${pipelineState || show || "all"}`}
            />
          </span>
          <Segmented
            options={[
              { value: "list", label: <span title="List" aria-label="List">☰</span> },
              { value: "grid", label: <span title="Grid" aria-label="Grid">▦</span> },
              { value: "employees", label: "Employees" },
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
          {view === "employees" ? (
            <EmployeeCounts
              baseUrl={baseUrl}
              fetch={getVerdictEmployees}
              params={listFilters}
              kind="verdict"
              tag={`verdict-employees-${pipelineState || show || "all"}`}
            />
          ) : view === "grid" ? (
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

        <div className={`px-6 py-3.5 border-t border-divider flex items-center justify-between gap-3 flex-wrap
          ${view === "employees" ? "hidden" : ""}`}>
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
        onDecideReview={rule}
        deciding={deciding}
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
