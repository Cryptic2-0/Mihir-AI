/**
 * What the model decided, drawn once and read on two screens.
 *
 * Side by side shows this the moment a pair is compared; Verdict shows the same
 * thing again off the saved row. One component, because they are the same
 * finding, and a reviewer who learned to read it on one screen must not have to
 * learn it again on the other.
 *
 * ─── Six things, and deliberately only six ───────────────────────────────────
 * The fraud call and how sure of it, the sentence behind that number, the image
 * and scene comparison it rests on, whether anyone was working, what the site
 * was doing, and where the account is registered. This panel used to carry the construction stage, the floor level,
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
import { useState } from "react";

import { Badge, Chip, Notice, PhotoLightbox, Section } from "./ui.jsx";
import EvidenceImage from "./EvidenceImage.jsx";
import { comparedPhotos } from "../lib/buildingCheck.js";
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
 * The upload against its IHB's other photographs. Resembling them is the
 * ordinary outcome, so it is outlined; looking like none of them is the finding.
 */
const DEALER_TONE = {
  too_different: "near",
  matches: "clear",
  no_earlier_photograph: "none",
  indeterminate: "none",
};

const DEALER_WORD = {
  too_different: "Unlike the IHB's photos",
  matches: "Like the IHB's photos",
  no_earlier_photograph: "No other photos of this IHB",
  indeterminate: "IHB check not possible",
};

/** How many differing scene fields to name before summarising the rest. */
const DIFFERENCES_SHOWN = 8;

/** A 0–1 share as a whole percentage, or the dash. */
function share(value) {
  if (value === null || value === undefined || value === "") return EMPTY;
  const number = Number(value);
  return Number.isFinite(number) ? `${Math.round(number * 100)}%` : EMPTY;
}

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

/**
 * The photographs of the IHB that Gemini's building check was shown, with their
 * dates. A press opens one bigger in the page, never in another tab.
 */
function ComparedPhotos({ shown }) {
  const [open, setOpen] = useState(null);
  if (!shown.length) return null;
  const name = (one) => (one.day ? `IHB photo of ${one.day}` : "IHB photo, undated");
  return (
    <div className="flex flex-col gap-1.5">
      <span className="text-[11px] text-muted-foreground">
        Gemini's building check was shown {shown.length === 1 ? "this photo" : `these ${shown.length} photos`}{" "}
        of the IHB, newest first
      </span>
      <div className="flex gap-2 flex-wrap">
        {shown.map((one) => (
          <button
            key={one.url}
            type="button"
            onClick={() => setOpen(one)}
            aria-label={`Open the ${name(one)} bigger`}
            title="Open bigger"
            className="flex flex-col gap-1 w-24 p-0 border-0 bg-transparent text-left cursor-zoom-in
              rounded-lg focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring/40"
          >
            <span className="block w-full aspect-3/4 rounded-lg overflow-hidden bg-subtle border border-border">
              <EvidenceImage src={one.url} alt="" loading="lazy" className="w-full h-full object-cover" />
            </span>
            <span className="text-[10px] font-mono text-muted-foreground">{one.day || "undated"}</span>
          </button>
        ))}
      </div>
      {open && <PhotoLightbox src={open.url} label={name(open)} onClose={() => setOpen(null)} />}
    </div>
  );
}

/**
 * `single` draws it for a photograph with nothing flagged, where the compared
 * photograph is not shown: everything that is about the PAIR (its sentence, its
 * image and scene figures, the fixed bars' call on it) goes, and what is about
 * the upload itself and the dealer's other photographs stays.
 */
export default function JudgementPanel({ judgement, band, verdict, decidedBy, place, similarity,
                                         single = false }) {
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
  const differences = judgement.scene_differences || [];
  const dealer = judgement.dealer_match || "";
  const shown = comparedPhotos(judgement.dealer_compared);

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

      {reason && !single && (
        <p className="m-0 text-xs text-foreground/85 leading-relaxed border-l-2 border-border pl-3">
          {reason}
        </p>
      )}

      {/* What the verdict rests on: the image embedding AND the scene
          questionnaire, for this pair and against the dealer's other photos.
          Never the image alone. Rows saved before the scene comparison existed
          carry no dealer reading, and the second line is left off them. */}
      <div className="flex flex-col gap-1.5">
        {!single && (
          <div className="flex flex-wrap gap-1.5 items-center">
            <span className="text-[11px] text-muted-foreground">This pair</span>
            <Chip label="image">{share(similarity)}</Chip>
            <Chip label="scene">{share(judgement.scene_agreement)}</Chip>
          </div>
        )}
        {!single && differences.length > 0 && (
          <p className="m-0 text-[11px] text-muted-foreground leading-relaxed">
            Scene differs on {differences.slice(0, DIFFERENCES_SHOWN).map(humanize).join(", ")}
            {differences.length > DIFFERENCES_SHOWN &&
              ` and ${differences.length - DIFFERENCES_SHOWN} more`}
          </p>
        )}
        {dealer && (
          <div className="flex flex-wrap gap-1.5 items-center">
            <Badge word={DEALER_TONE[dealer] || "none"}>
              {DEALER_WORD[dealer] || humanize(dealer)}
            </Badge>
            {judgement.dealer_photos > 0 && (
              <>
                <Chip label="IHB photos">{judgement.dealer_photos}</Chip>
                <Chip label="best image">{share(judgement.dealer_similarity)}</Chip>
                <Chip label="best scene">{share(judgement.dealer_scene_agreement)}</Chip>
              </>
            )}
          </div>
        )}
        {/* What Gemini's building check actually looked at. The figures above
            are over every photo of the IHB; the building answer comes from
            these alone, so they are drawn, with their dates, beside it. */}
        <ComparedPhotos shown={shown} />
      </div>

      {/* Who was there and what the site was doing. Everything else the
          questionnaire read — stage, floor, structure, both quality figures —
          is off this panel; these two are here because "nobody was working"
          is the reading that most often explains the sentence above. */}
      <div className="flex flex-wrap gap-1.5 items-center">
        {/* No PPE badge. `ppe` and `ppe_note` were columns of the verdict and
            are gone: a helmet is not evidence about whether a record describes
            the visit it is filed against, and drawing it beside a fraud call
            invited exactly the reading the removal was meant to end.
            `safety_compliance` remains, derived from the questionnaire's own
            `ppe_observed` -- see scene_verdict._safety. */}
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

      {!single && band && verdict && band !== verdict && (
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

/** One `label  value` line inside a small card. Left out when there is no value. */
function Reading({ label, children, words = false }) {
  if (children === null || children === undefined || children === "") return null;
  return (
    <div className="flex items-baseline justify-between gap-3 text-xs">
      <span className="text-muted-foreground">{label}</span>
      <span className={`text-right text-foreground ${words ? "" : "font-mono tabular-nums"}`}>
        {children}
      </span>
    </div>
  );
}

function SmallCard({ title, aside, children }) {
  return (
    <div className="rounded-xl border border-border p-3 flex flex-col gap-2 min-w-0">
      <span className="flex items-center justify-between gap-2">
        <span className="text-xs font-semibold text-foreground">{title}</span>
        {aside}
      </span>
      {children}
    </div>
  );
}

/**
 * The same reading laid out for the Verdict overlay, in two parts, because the
 * overlay draws the features first and the verdict in words at its foot:
 *
 *   `JudgementReadings`  the pair, the IHB's photos and the site as three small
 *                        cards, and the photos the building check was shown
 *   `ModelCall`          the call and how sure of it beside the sentence behind
 *                        it, then the gaps that qualify that figure
 *
 * The fields, words and tones are the panel's above -- only the arrangement
 * differs -- and the gaps stay a `Notice` for the reason the header gives. Each
 * returns siblings rather than one box, so each lands on the overlay's own gap.
 * "This verdict is the model's" is the overlay's footer line, not drawn here.
 */
export function JudgementReadings({ judgement, place, similarity, single = false }) {
  if (!judgement?.answered) return null;
  const working = workers(judgement.workers_visible);
  const differences = judgement.scene_differences || [];
  const dealer = judgement.dealer_match || "";
  const shown = comparedPhotos(judgement.dealer_compared);

  return (
    <>
      <div className="grid gap-3" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))" }}>
        {!single && (
          <SmallCard title="This pair">
            <Reading label="image">{share(similarity)}</Reading>
            <Reading label="scene">{share(judgement.scene_agreement)}</Reading>
            {differences.length > 0 && (
              <p className="m-0 text-[11px] text-muted-foreground leading-relaxed">
                Scene differs on {differences.slice(0, DIFFERENCES_SHOWN).map(humanize).join(", ")}
                {differences.length > DIFFERENCES_SHOWN &&
                  ` and ${differences.length - DIFFERENCES_SHOWN} more`}
              </p>
            )}
          </SmallCard>
        )}
        {dealer && (
          <SmallCard title={DEALER_WORD[dealer] || humanize(dealer)}>
            {judgement.dealer_photos > 0 && (
              <>
                <Reading label="IHB photos">{judgement.dealer_photos}</Reading>
                <Reading label="best image">{share(judgement.dealer_similarity)}</Reading>
                <Reading label="best scene">{share(judgement.dealer_scene_agreement)}</Reading>
              </>
            )}
          </SmallCard>
        )}
        {/* Who was there and what the site was doing, and where the ACCOUNT is
            registered -- not where the photograph was taken. See the header. */}
        <SmallCard
          title="site"
          aside={<Badge word="none">{humanize(judgement.site_activity || "—")}</Badge>}
        >
          <Reading label="working">{working}</Reading>
          <Reading label="safety" words>
            <Badge word={SAFETY_TONE[judgement.safety_compliance] || "none"}>
              {humanize(judgement.safety_compliance || "safety not read")}
            </Badge>
          </Reading>
          <Reading label="registered" words>{place || null}</Reading>
        </SmallCard>
      </div>

      {/* What Gemini's building check actually looked at -- see the panel above. */}
      <ComparedPhotos shown={shown} />
    </>
  );
}

/** The model's call, how sure of it and why, and what qualifies it. See `JudgementReadings`. */
export function ModelCall({ judgement, band, verdict, single = false }) {
  if (!judgement) return null;

  if (!judgement.answered) {
    return (
      <div className="rounded-xl border border-border p-4 flex flex-col gap-1.5">
        <span className="flex items-center gap-2">
          <span className="text-[11px] text-muted-foreground">What the model decided</span>
          <Badge word="none">not judged</Badge>
        </span>
        <p className="m-0 text-xs text-muted-foreground leading-relaxed">
          {judgement.unavailable || "No model verdict on this pair."}{" "}
          The verdict above is the similarity score against the three fixed bars, run
          before the model was asked.
        </p>
      </div>
    );
  }

  const fraud = judgement.fraud || "indeterminate";
  const word = FRAUD_WORD[fraud] || humanize(fraud);
  const reason = judgement.pair_reason || judgement.fraud_reasons?.[0] || "";
  const sure = Number(judgement.fraud_confidence);
  const filled = judgement.fraud_confidence != null && Number.isFinite(sure)
    ? Math.min(100, Math.max(0, Math.round(sure * 100)))
    : null;
  // A fraud call is the genuine fault this overlay is opened for, so it alone
  // takes the destructive colour; every other call is drawn in the ink.
  const alarm = fraud === "fraud";

  return (
    <>
      <div className="rounded-xl border border-border p-4 flex gap-4 items-start flex-wrap">
        <div className="flex flex-col gap-0.5 min-w-32">
          <span className="text-[11px] text-muted-foreground">What the model decided</span>
          <span className={`text-xl font-bold tracking-tight ${alarm ? "text-destructive" : "text-foreground"}`}>
            {word}
          </span>
          <span className="flex items-baseline gap-1.5">
            <span className="font-mono tabular-nums text-sm font-semibold">
              {confidence(judgement.fraud_confidence)}
            </span>
            <span className="text-[11px] text-muted-foreground">how sure of {word.toLowerCase()}</span>
          </span>
          {filled != null && (
            <div className="h-1.5 mt-1 rounded-full bg-muted overflow-hidden">
              <div
                className={`h-full rounded-full ${alarm ? "bg-destructive" : "bg-foreground/60"}`}
                style={{ width: `${filled}%` }}
              />
            </div>
          )}
          {judgement.truncated && (
            <span className="mt-1.5"><Badge word="partial">cut short</Badge></span>
          )}
        </div>
        {reason && !single && (
          <p className="flex-1 min-w-60 m-0 text-xs text-foreground/85 leading-relaxed">{reason}</p>
        )}
      </div>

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

      {!single && band && verdict && band !== verdict && (
        <p className="m-0 text-xs text-muted-foreground leading-relaxed">
          Fixed bars called this pair{" "}
          <strong className="text-foreground">{humanize(band)}</strong>; the model called it{" "}
          <strong className="text-foreground">{humanize(verdict)}</strong>. Both recorded.
        </p>
      )}
    </>
  );
}
