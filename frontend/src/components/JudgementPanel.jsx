/**
 * What the model decided, drawn once and read on two screens.
 *
 * Side by side shows this the moment a pair is compared; Verdict shows the same
 * thing again off the saved row. One component, because they are the same
 * finding, and a reviewer who learned to read it on one screen must not have to
 * learn it again on the other.
 *
 * ─── Five things, and deliberately only five ─────────────────────────────────
 * The fraud call and how sure of it, the sentence behind that number, whether
 * anyone was working, what the site was doing, and where the account is
 * registered. This panel used to carry the construction stage, the floor level,
 * the progress badge, both quality readings, the indicator lists, the structural
 * observations and a paragraph of provenance — all of it true, none of it what
 * the panel is opened for, and together enough to bury the one number that is.
 *
 * Everything dropped is still on the row and still in the API; the record kept
 * none of it in this component alone.
 *
 * ─── The two things it refuses to draw ───────────────────────────────────────
 * **`no_evidence` is never a green tick.** It means nothing in front of the
 * model said fraud, which is not a finding that the visit was genuine, and a
 * badge that looked like a pass would say the second thing. It is outlined, in
 * the vocabulary this app already uses for the ordinary outcome.
 *
 * **A registered address is not where the photograph was taken.** It is what the
 * account claims on `dealer_master`; the handset fix that came with the visit is
 * a different fact and is drawn elsewhere. The label says "registered" for that
 * reason and must keep saying it.
 *
 * ─── And the one it insists on ───────────────────────────────────────────────
 * **The gaps.** A `no_evidence` reached without the visit table is weaker than
 * one reached with it, and the difference is invisible unless something says so.
 * It is a `Notice`, not small print, and it stays however short this panel gets:
 * it is the qualifier on the confidence figure above it.
 */
import { Badge, Chip, Notice, Section } from "./ui.jsx";
import { EMPTY, humanize } from "../lib/format.js";

/**
 * The fraud call on the badge vocabulary's own three steps.
 *
 * `fraud` is the one solid fill — the single fact the screen exists to surface,
 * found by weight rather than by a colour, which is the rule the rest of this app
 * follows. `suspected` is the second look. `no_evidence` is outlined because it is
 * the ordinary outcome and emphatically not a pass. See the header.
 */
const FRAUD_TONE = {
  fraud: "flagged",
  suspected: "near",
  no_evidence: "clear",
  indeterminate: "none",
};

const FRAUD_WORD = {
  fraud: "Fraud",
  suspected: "Fraud suspected",
  no_evidence: "Nothing says fraud",
  indeterminate: "Cannot tell",
};

/** A gap in safety practice is the only one of these that is a finding. */
const SAFETY_TONE = {
  gaps_visible: "near",
  no_gaps_visible: "clear",
  nobody_at_work: "none",
  not_visible: "none",
  indeterminate: "none",
};

/**
 * Protective equipment. Two of the values are a reason a row reaches a worklist,
 * so those are solid and everything else is not — the same weight the fraud call
 * takes, for the same reason.
 */
const PPE_TONE = {
  worn: "clear",
  partly_worn: "flagged",
  not_worn: "flagged",
  nobody_at_work: "none",
  not_visible: "none",
  indeterminate: "none",
};

const PPE_WORD = {
  worn: "PPE worn",
  partly_worn: "PPE partly worn",
  not_worn: "PPE not worn",
  nobody_at_work: "Nobody at work",
  not_visible: "PPE not visible",
  indeterminate: "PPE cannot be told",
};

/** A confidence as a percentage. Two decimals of a model's own guess decide nothing. */
function confidence(value) {
  if (value === null || value === undefined) return EMPTY;
  return `${Math.round(Number(value) * 100)}%`;
}

/**
 * How many people were working, in words.
 *
 * 0 is "nobody", never a bare "0": a zero beside a row of one-word readings is
 * read as a missing value, and "nobody at work" is a real answer about the
 * photograph rather than an absence of one.
 */
function workers(count) {
  if (count === null || count === undefined) return null;
  const number = Number(count);
  if (!Number.isFinite(number)) return null;
  if (number === 0) return "nobody";
  return `${number}`;
}

export default function JudgementPanel({ judgement, band, verdict, decidedBy, place }) {
  if (!judgement) return null;

  // Not judged at all. Said plainly and once, because the alternative — a panel
  // of em dashes — reads as "the model looked and found nothing", which is a
  // different and much stronger claim.
  if (!judgement.answered) {
    return (
      <Section
        title="What the model decided"
        aside={<Badge word="none">not judged</Badge>}
      >
        <p className="m-0 text-xs text-muted-foreground leading-relaxed">
          {judgement.unavailable || "No model verdict on this pair."}{" "}
          The verdict above is the similarity score against the three fixed bars, run
          before the model was asked.
        </p>
      </Section>
    );
  }

  const fraud = judgement.fraud || "indeterminate";
  // The model's own sentence about the pair, which is what the confidence figure
  // is a confidence IN. `fraud_reasons` is deliberately emptied server-side for
  // `no_evidence` and `indeterminate` rows — see `verdict_model.merge` — so on
  // the ordinary outcome it is `pair_reason` or nothing, and nothing would leave
  // the number above unexplained on the majority of rows.
  const reason = judgement.pair_reason || judgement.fraud_reasons?.[0] || "";
  const working = workers(judgement.workers_visible);

  return (
    <Section
      title="What the model decided"
      aside={
        <div className="flex items-center gap-2">
          <Badge word={FRAUD_TONE[fraud] || "none"}>
            {FRAUD_WORD[fraud] || humanize(fraud)}
          </Badge>
          {judgement.truncated && <Badge word="partial">cut short</Badge>}
        </div>
      }
    >
      <div className="flex items-baseline gap-3 flex-wrap">
        <span className="font-mono tabular-nums text-2xl font-bold">
          {confidence(judgement.fraud_confidence)}
        </span>
        <span className="text-xs text-muted-foreground">
          how sure of {FRAUD_WORD[fraud]?.toLowerCase() || humanize(fraud)}
        </span>
      </div>

      {reason && (
        <p className="m-0 text-xs text-foreground/85 leading-relaxed border-l-2 border-border pl-3">
          {reason}
        </p>
      )}

      {/* Who was there and what the site was doing. Everything else the
          questionnaire read — stage, floor, structure, both quality figures —
          is off this panel; these two are here because "nobody was working"
          is the reading that most often explains the sentence above. */}
      <div className="flex flex-wrap gap-1.5 items-center">
        <Badge word={PPE_TONE[judgement.ppe] || "none"}>
          {PPE_WORD[judgement.ppe] || "PPE not read"}
        </Badge>
        <Badge word={SAFETY_TONE[judgement.safety_compliance] || "none"}>
          {humanize(judgement.safety_compliance || "safety not read")}
        </Badge>
        <Chip label="site">{humanize(judgement.site_activity || "—")}</Chip>
        {working && <Chip label="working">{working}</Chip>}
      </div>

      {/* Where the ACCOUNT is, not where the photograph was taken. The two are
          different facts and the label has to keep them apart — see the header. */}
      {place && <Chip label="registered">{place}</Chip>}

      {judgement.gaps?.length > 0 && (
        <Notice tone="warn">
          <span className="font-semibold">Incomplete evidence.</span>{" "}
          {judgement.gaps.join("; ")}. Finding is weaker without them.
        </Notice>
      )}

      {judgement.dropped_unread > 0 && (
        <Notice tone="warn">
          <span className="font-semibold">
            {judgement.dropped_unread} nearby photograph
            {judgement.dropped_unread === 1 ? "" : "s"} not read.
          </span>{" "}
          Filed against this account or site but never ingested, so there's nothing to compare
          against. Not a finding either way — verdict was reached without{" "}
          {judgement.dropped_unread === 1 ? "it" : "them"}.
        </Notice>
      )}

      {band && verdict && band !== verdict && (
        <Notice tone="warn">
          Fixed bars called this pair{" "}
          <strong>{humanize(band)}</strong>; the model called it{" "}
          <strong>{humanize(verdict)}</strong>. Both recorded.
        </Notice>
      )}

      {decidedBy === "judgement" && (
        <p className="m-0 text-[11px] text-muted-foreground">This verdict is the model's.</p>
      )}
    </Section>
  );
}
