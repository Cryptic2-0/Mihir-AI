/**
 * The Verdict screen's window for one row: the rules that fired, the pair (or the
 * upload alone), the readings, the finding in words, the model's call, where head
 * office stands, and the ruling at the foot.
 *
 * Out of `pages/VerdictPage.jsx` so History opens a flagged or fraud visit in the
 * same window rather than a copy that drifts. `toRow` turns a `/compare` row into
 * what it draws; a caller with one row by id (`getVerdict`) passes it through too.
 */
import { useEffect, useState } from "react";

import { JudgementReadings, ModelCall } from "./JudgementPanel.jsx";
import { PairCards, UploadCard } from "./PairView.jsx";
import { Badge, Btn, Chip, Modal, Notice, Spinner, areaClass } from "./ui.jsx";
import { getReviewItem } from "../api.js";
import { shortDate } from "../lib/format.js";

/** What head office made of the photograph, in the words the badge prints. */
export const REVIEW_WORD = { awaiting: "Awaiting approval", approved: "Approved", upheld: "Flag upheld" };

const APPROVAL_WORD = { true: "Approved", false: "Disapproved" };

/**
 * A person's old tick or cross on the pair, in words, for the grid tile. The
 * quick approve buttons that set it are gone (2026-10-28): the ruling at the
 * overlay's foot is the one decision this screen takes.
 */
export function approvalLabel(approved) {
  return approved === true || approved === false ? APPROVAL_WORD[approved] : null;
}

/**
 * One saved verdict as a row. `uploaded` is the later of the two visit dates —
 * the upload being reviewed. `flags` is the labels, because the table sorts and
 * builds its tooltip from the cell value; the objects ride along as `flag_list`.
 */
// A rule's outcome as a badge tone: the two that flag are filled, a note is muted.
export const RULE_TONE = { fraud: "flagged", suspected: "near", note: "none" };

// Which findings are about a second photograph, by the rule's fraud kind (so a
// rule added on the Rules screen sorts itself). A copy, a shared view or a
// different building names the photo it was matched against, so that photo is
// drawn beside the upload. A finding about the upload alone -- no building work,
// a selfie let through, an AI tool's picture shape -- draws the upload alone.
// `judge_reused` has no kind of its own, but it is the judge calling the PAIR a
// reuse. The older flags (same photograph, unlike the IHB's photos) both compare.
const PAIR_KINDS = new Set(["reused_photograph", "wrong_place"]);
const PAIR_RULES = new Set(["judge_reused"]);

function aboutAPair(verdict) {
  if (!verdict.left_url || !verdict.right_url) return false;
  if ((verdict.flags || []).length) return true;
  return (verdict.rules || []).some(
    (one) => (one.outcome === "fraud" || one.outcome === "suspected")
      && (PAIR_KINDS.has(one.kind) || PAIR_RULES.has(one.id)),
  );
}

export function toRow(verdict) {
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
    pair: aboutAPair(verdict),
    why:flags.find((flag) => flag.detail)?.detail || null,
    approval_label: approvalLabel(verdict.approved),
    // The NAME alone, and it is what the column sorts on. The number is on the
    // row already and the overlay draws it.
    dealer: verdict.dealer_name || (verdict.dealer_id ? "unnamed IHB" : null),
  };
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
export default function VerdictOverlay({ row, onClose, onDecideReview, deciding, onPrev, onNext,
                  loading, baseUrl, onNavigate, error = "" }) {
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
  // Flags, or the verdict rules standing in for them (`toRow`). The photo it was
  // matched against is drawn only when the finding is about it (`aboutAPair`).
  const flags = row.flag_list || [];
  const claims = Boolean(row.pair);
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
          <div className="flex flex-col gap-2.5">
            {error && (
              <p role="alert" className="text-sm text-destructive">{error}</p>
            )}
            <DecisionBar
              key={`${row.review_image_id}|${subject}`}
              row={row}
              busy={deciding === row.review_image_id}
              onDecide={onDecideReview}
            />
          </div>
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
