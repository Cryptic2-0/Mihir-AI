/**
 * What the model decided, drawn once and read on two screens.
 *
 * Side by side shows this the moment a pair is compared; Verdict shows the same
 * thing again off the saved row. One component, because they are the same
 * finding, and a reviewer who learned to read it on one screen must not have to
 * learn it again on the other.
 *
 * ─── What it puts first ──────────────────────────────────────────────────────
 * **The fraud call, and then the stage.** In that order and not the scope's
 * order, because they are read for different reasons: the fraud call is why
 * anyone opened the screen, and the construction reading is what they were
 * looking at when they found it. Everything else — quality, safety, activity,
 * the structure — is a chip row underneath, because each is one word and a
 * reviewer scans them rather than reading them.
 *
 * ─── The three things it refuses to draw ─────────────────────────────────────
 * **`no_evidence` is never a green tick.** It means nothing in front of the
 * model said fraud, which is not a finding that the visit was genuine, and a
 * badge that looked like a pass would say the second thing. It is outlined, in
 * the vocabulary this app already uses for the ordinary outcome.
 *
 * **A null floor level is an em dash, not a zero.** Zero is the ground floor.
 * Most photographs support no level at all, and printing 0 for "cannot tell"
 * would file every roadside photograph on the ground floor.
 *
 * **The structural line is a refusal and is drawn as one.** No calculation was
 * performed, the reason is a sentence the API sends, and it sits in the same
 * muted register as the other processing notes rather than being dressed up as
 * an assessment.
 *
 * ─── And the two things it insists on drawing ────────────────────────────────
 * **The gaps.** A `no_evidence` reached without the visit table is weaker than
 * one reached with it, and the difference is invisible unless something says so.
 * Same for candidates picked out of the visit table that the corpus has never
 * read. It is a `Notice`, not small print.
 *
 * **Where each reading came from.** The model is sent no photographs. It answers
 * six things — the pair verdict, the fraud call, its kind, a confidence, one
 * sentence, and which candidate drove it — and everything else on this panel is
 * derived from the questionnaire that was filled in when the picture was
 * ingested. A reviewer told "the model decided" about a stage no model looked at
 * would be reading a stronger claim than the row supports, so the footer says
 * which is which.
 *
 * ─── And the asymmetry the whole panel is built on ───────────────────────────
 * **Every reading here is about the FIRST photograph.** The second is a
 * reference — usually months old, filed by another field user against another
 * visit — and it is here as evidence about this one, not as a thing being
 * reviewed. So the stage, the PPE, the safety and activity readings and the
 * quality badge are the upload's; the reference contributes the progress line
 * and the model's sentence, and nothing else. Its own quality is drawn as a
 * muted chip rather than a coloured badge for exactly that reason: an unreadable
 * reference is not a defect in the row it sits on.
 */
import { Badge, Chip, Eyebrow, Notice, Section } from "./ui.jsx";
import { EMPTY, days, humanize, usd } from "../lib/format.js";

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

/** What a quality reading means for whether anything below it can be trusted. */
const QUALITY_TONE = { fit: "clear", marginal: "near", unfit: "flagged", indeterminate: "none" };

/** A gap in safety practice is the only one of these that is a finding. */
const SAFETY_TONE = {
  gaps_visible: "near",
  no_gaps_visible: "clear",
  nobody_at_work: "none",
  not_visible: "none",
  indeterminate: "none",
};

/**
 * Protective equipment, and progress against the earlier pictures.
 *
 * Two of the four reasons a row reaches a worklist, so the two values that raise
 * one are solid and everything else is not — the same weight the fraud call takes,
 * for the same reason. `no_earlier_photograph` is muted rather than outlined: there
 * was nothing to compare against, which is not a reading of the building at all.
 */
const PPE_TONE = {
  worn: "clear",
  partly_worn: "flagged",
  not_worn: "flagged",
  nobody_at_work: "none",
  not_visible: "none",
  indeterminate: "none",
};

const PROGRESS_TONE = {
  progressed: "clear",
  no_change: "flagged",
  regressed: "flagged",
  no_earlier_photograph: "none",
  not_a_construction_site: "none",
  indeterminate: "none",
};

const PROGRESS_WORD = {
  progressed: "Moved on",
  no_change: "No change",
  regressed: "Gone backwards",
  no_earlier_photograph: "Nothing earlier to compare",
  not_a_construction_site: "Not a building site",
  indeterminate: "Cannot tell",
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
 * How long the site has been sitting at this stage, in a reviewer's words.
 *
 * Null draws nothing at all rather than an em dash: the chip beside it is
 * "at this stage", and "at this stage —" reads as a measurement that came back
 * empty when what happened is that these two photographs cannot support one.
 *
 * 0 is a real answer and is worded rather than numbered. It means the earlier
 * photograph showed a lower stage, so the site arrived at this one between the
 * two visits — "0 days" beside a stage would read as a stall.
 */
function atStage(value) {
  if (value === null || value === undefined) return null;
  if (Number(value) === 0) return "reached by this visit";
  return `${days(value)} and counting`;
}

/**
 * A floor level in the words a reviewer uses, or an em dash.
 *
 * Never "0" on its own: 0 is the ground floor and it has a name, and a bare zero
 * beside a null-heavy column reads as a missing value.
 */
function floor(level) {
  if (level === null || level === undefined) return EMPTY;
  if (level === 0) return "ground floor";
  if (level < 0) return `basement ${Math.abs(level)}`;
  return `floor ${level}`;
}

/** One list of short phrases, as a stack of lines. Empty draws nothing. */
function Phrases({ label, items }) {
  if (!items?.length) return null;
  return (
    <div className="flex flex-col gap-1.5 min-w-0">
      <Eyebrow>{label}</Eyebrow>
      <ul className="m-0 pl-4 flex flex-col gap-1">
        {items.map((one, index) => (
          <li key={`${one}-${index}`} className="text-xs text-foreground/85 leading-relaxed">
            {one}
          </li>
        ))}
      </ul>
    </div>
  );
}

/**
 * @param hideFraud  The Verdict screen leads with the flag and the reason itself,
 *   so this panel must not state them a second time under the same pictures. Side
 *   by side has no such heading — the judgement IS the answer there — so it leaves
 *   this false and gets the fraud block at the top.
 * @param hideRestated  Set where the screen has already printed the finding in
 *   full above this panel. `summary` is *assembled* from the stage, the progress
 *   note, the PPE note and the pair reason — so on a screen that leads with the
 *   flag detail it is those same sentences a second time, and `progress_note` is
 *   the flag detail verbatim. Both stay on Side by side, which leads with nothing.
 */
export default function JudgementPanel({
  judgement,
  band,
  verdict,
  decidedBy,
  compact = false,
  hideFraud = false,
  hideRestated = false,
}) {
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
  const disagreed = band && verdict && band !== verdict;

  return (
    <Section
      title={hideFraud ? "What else the model read" : "What the model decided"}
      aside={
        <div className="flex items-center gap-2">
          {!hideFraud && (
            <Badge word={FRAUD_TONE[fraud] || "none"}>
              {FRAUD_WORD[fraud] || humanize(fraud)}
            </Badge>
          )}
          {judgement.truncated && <Badge word="partial">cut short</Badge>}
        </div>
      }
    >
      {/* ── the fraud call. Absent where the screen around it already said it ─ */}
      {!hideFraud && (
        <>
          <div className="flex items-baseline gap-3 flex-wrap">
            <span className="font-mono tabular-nums text-2xl font-bold">
              {confidence(judgement.fraud_confidence)}
            </span>
            <span className="text-xs text-muted-foreground">
              how sure of {FRAUD_WORD[fraud]?.toLowerCase() || humanize(fraud)}
            </span>
            {judgement.fraud_kind && <Chip label="kind">{humanize(judgement.fraud_kind)}</Chip>}
          </div>

          {fraud === "no_evidence" && (
            <p className="m-0 text-[11px] text-muted-foreground leading-relaxed">
              Nothing indicated fraud — not proof the visit was genuine, just the ceiling on
              what these photographs and their neighbours show.
            </p>
          )}

          <Phrases label="Why" items={judgement.fraud_reasons} />

          {judgement.summary && !hideRestated && (
            <p className="m-0 text-xs text-foreground/85 leading-relaxed border-l-2 border-border pl-3">
              {judgement.summary}
            </p>
          )}
        </>
      )}

      {/* ── the construction reading ───────────────────────────────────────── */}
      <div className={`flex flex-col gap-3 ${hideFraud ? "" : "pt-4 border-t border-divider"}`}>
        <div className="flex items-baseline gap-3 flex-wrap">
          <span className="text-sm font-semibold text-foreground/85">
            {judgement.stage ? humanize(judgement.stage) : EMPTY}
          </span>
          <span className="font-mono tabular-nums text-xs text-muted-foreground">
            {confidence(judgement.stage_confidence)} sure
          </span>
          <Chip label="at">{floor(judgement.floor_level)}</Chip>
          {/* A lower bound off the two visit dates, and absent where the pair
              cannot support one. Beside the stage rather than in the chip row
              below, because it is a reading OF the stage. */}
          {atStage(judgement.stage_days) && (
            <Chip label="at this stage">{atStage(judgement.stage_days)}</Chip>
          )}
          {judgement.stage_basis && <Chip label="read off">{humanize(judgement.stage_basis)}</Chip>}
          {judgement.same_site && <Chip label="site">{humanize(judgement.same_site)}</Chip>}
        </div>

        {/* Progress sits with the stage rather than in the chip row below, because
            it is a reading OF the stage — whether this one is further on than the
            last one — and it is one of the four reasons a row becomes work. */}
        <div className="flex items-baseline gap-2 flex-wrap">
          <Badge word={PROGRESS_TONE[judgement.progress] || "none"}>
            {PROGRESS_WORD[judgement.progress] || "Progress not read"}
          </Badge>
          {judgement.progress_note && !hideRestated && (
            <span className="text-[11px] text-muted-foreground leading-relaxed">
              {judgement.progress_note}
            </span>
          )}
        </div>

        {judgement.floor_level_note && (
          <p className="m-0 text-[11px] text-muted-foreground leading-relaxed">
            {judgement.floor_level_note}
          </p>
        )}

        <Phrases label="What the stage rests on" items={judgement.indicators} />
        {!compact && (
          <Phrases label="What the structure is" items={judgement.structural_observations} />
        )}
      </div>

      {/* ── the one-word readings ──────────────────────────────────────────── */}
      <div className="pt-4 border-t border-divider flex flex-col gap-3">
        <div className="flex flex-wrap gap-1.5 items-center">
          <Badge word={QUALITY_TONE[judgement.quality_left] || "none"}>
            this photo {humanize(judgement.quality_left || "—")}
          </Badge>
          {/* The reference's own quality, drawn muted whatever it says. It is
              never a flag: the reference is evidence about this visit, not a
              thing being reviewed, and colouring an unreadable one red reads as
              a defect in the row it sits on. */}
          <Chip label="reference">{humanize(judgement.quality_right || "—")}</Chip>
          <Badge word={PPE_TONE[judgement.ppe] || "none"}>
            {PPE_WORD[judgement.ppe] || "PPE not read"}
          </Badge>
          <Badge word={SAFETY_TONE[judgement.safety_compliance] || "none"}>
            {humanize(judgement.safety_compliance || "safety not read")}
          </Badge>
          <Chip label="site">{humanize(judgement.site_activity || "—")}</Chip>
          {judgement.workers_visible !== null && judgement.workers_visible !== undefined && (
            <Chip label="working">{judgement.workers_visible}</Chip>
          )}
        </div>
        {judgement.ppe_note && (
          <p className="m-0 text-[11px] text-muted-foreground leading-relaxed">
            {judgement.ppe_note}
          </p>
        )}
        {judgement.quality_note && (
          <p className="m-0 text-[11px] text-muted-foreground leading-relaxed">
            {judgement.quality_note}
          </p>
        )}
        {!compact && <Phrases label="Safety" items={judgement.safety_observations} />}
        {!compact && judgement.activity_note && (
          <p className="m-0 text-[11px] text-muted-foreground leading-relaxed">
            {judgement.activity_note}
          </p>
        )}
      </div>

      {/* ── what was NOT in front of it ────────────────────────────────────── */}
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

      {disagreed && (
        <Notice tone="warn">
          Fixed bars called this pair{" "}
          <strong>{humanize(band)}</strong>; the model called it{" "}
          <strong>{humanize(verdict)}</strong>. Both recorded.
        </Notice>
      )}

      {/* ── the processing. Last and small: it is not the finding. ─────────── */}
      <div className="pt-3 border-t border-divider text-[11px] text-muted-foreground leading-relaxed flex flex-col gap-1.5">
        <p className="m-0">
          <span className="font-semibold">No structural calculation made.</span>{" "}
          {judgement.structural_basis}
        </p>
        <p className="m-0">
          <span className="font-semibold">Source of these readings.</span>{" "}
          {judgement.by_identity ? (
            <>
              Byte-for-byte identical file — no model call needed, settled here at zero cost.
            </>
          ) : (
            <>
              {/* Says what the model *answered*, not where it is drawn — the
                  summary is suppressed on a screen that led with the finding. */}
              Model saw no photographs — it read the ingestion questionnaire and match data,
              then answered the pair verdict, the fraud call and its one sentence.
            </>
          )}{" "}
          Stage, safety, PPE, activity, and workforce readings come from the{" "}
          <strong>first</strong> photograph's stored questionnaire, not re-judged. The second
          photo only supplies the progress line.
        </p>
        <div className="flex flex-wrap gap-x-4 gap-y-1">
          {judgement.model && <span>{judgement.model}</span>}
          <span>
            {judgement.neighbours_read} candidate
            {judgement.neighbours_read === 1 ? "" : "s"} considered
          </span>
          {judgement.candidate && <span>verdict is on candidate {judgement.candidate}</span>}
          {judgement.elapsed_ms > 0 && <span>took {Math.round(judgement.elapsed_ms)} ms</span>}
          <span>cost {usd(judgement.cost_usd)}</span>
          {decidedBy === "judgement" && <span>this verdict is the model's</span>}
        </div>
        {judgement.schema_problems?.length > 0 && (
          <p className="m-0">
            {judgement.schema_problems.length} field(s) off-schema, snapped to allowed
            values: {judgement.schema_problems.join("; ")}.
          </p>
        )}
      </div>
    </Section>
  );
}
