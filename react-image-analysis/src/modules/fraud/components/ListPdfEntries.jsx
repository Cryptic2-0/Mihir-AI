/**
 * One row of the Verdict and Turned away lists as it prints in their "Download
 * PDF" (see ListPdf.jsx): the photographs, and in words what the screen says about
 * them, with every employee and IHB named. Laid out for paper -- nothing to press,
 * each entry one unbroken card -- in the History report's style (FraudCase.jsx).
 *
 * Every field is the list row as the API sent it; a missing one is left out
 * rather than printed as a dash that reads like a finding.
 */
import EvidenceImage from "./EvidenceImage.jsx";
import { UPRIGHT } from "./PairView.jsx";
import { ImageFrame } from "./ui.jsx";
import { intakePhotoUrl, resolveNames } from "../api.js";
import { lookupNames, nameAndId } from "../lib/listPdf.js";
import { dayOnly, days, humanize, metres, shortDate } from "../lib/format.js";

const REVIEW_WORD = { awaiting: "Awaiting approval", approved: "Approved", upheld: "Flag upheld" };
const INTAKE_WORD = { reupload: "Turned away", accept: "Let through", error: "Check failed" };

const names = (baseUrl, pick) => (rows, signal) =>
  lookupNames(rows, pick, (users, dealers) => resolveNames(baseUrl, users, dealers, [], [], signal));

/** Both employees, and the matched IHB (the upload's comes named on the row). */
export const verdictPdfNames = (baseUrl) => names(baseUrl, {
  users: (r) => [r.left_post_user, r.right_post_user],
  dealers: (r) => [r.right_dealer_id, r.dealer_name ? null : r.left_dealer_id],
});

/** The employee who logged the visit (the IHB comes named on the row). */
export const intakePdfNames = (baseUrl) => names(baseUrl, {
  users: (r) => [r.post_user],
  dealers: (r) => [r.dealer_name ? null : r.dealer_id],
});

function Line({ label, children }) {
  if (children === null || children === undefined || children === "" || children === false) return null;
  return (
    <div className="text-xs leading-relaxed text-foreground/90">
      <b className="font-semibold text-foreground">{label}</b> {children}
    </div>
  );
}

function Fact({ value, label }) {
  return (
    <span className="flex flex-col">
      <b className="text-sm font-semibold text-foreground">{value}</b>
      <span className="text-[11px] text-muted-foreground">{label}</span>
    </span>
  );
}

const ihbOf = (names, id, name) => (name && id ? `${name} (${id})` : name || nameAndId(names?.dealers, id));
const userOf = (names, id) => nameAndId(names?.users, id);

function Side({ url, rotation, heading, date, ihb, employee }) {
  return (
    <figure className="m-0 min-w-0 flex flex-col gap-1.5">
      {url ? (
        <ImageFrame src={url} alt={heading} ratio="4/3" maxHeight="240px" rotation={rotation} className="rounded-lg" />
      ) : (
        <div className="flex items-center justify-center rounded-lg border border-border bg-subtle text-xs text-muted-foreground"
          style={{ aspectRatio: "4/3", maxHeight: "240px" }}>
          No photo on file
        </div>
      )}
      <figcaption className="flex flex-col gap-0.5 text-[11px] text-muted-foreground">
        <span className="font-mono font-semibold text-foreground">{heading} · filed {dayOnly(date)}</span>
        <span>IHB <b className="font-semibold text-foreground">{ihb}</b></span>
        <span>By <b className="font-semibold text-foreground">{employee}</b></span>
      </figcaption>
    </figure>
  );
}

/**
 * The flags, or -- for a row only a verdict rule raised -- the rules standing in
 * for them, as the Verdict screen's `toRow` does.
 */
function findings(row) {
  if ((row.flags || []).length) return row.flags;
  return (row.rules || [])
    .filter((one) => one.outcome === "fraud" || one.outcome === "suspected")
    .map((one) => ({ key: one.id, label: one.name, detail: one.reason || "" }));
}

function fraudCall(judgement) {
  if (!judgement?.fraud) return null;
  const sure = Number(judgement.fraud_confidence);
  return `${humanize(judgement.fraud)}${Number.isFinite(sure) ? `, ${Math.round(sure * 100)}% sure` : ""}`;
}

export function VerdictPdfEntry({ row, names, index }) {
  const flags = findings(row);
  const pair = flags.length > 0;
  const details = [...new Set(flags.map((flag) => flag.detail).filter(Boolean))];
  const modelReason = row.judgement?.pair_reason && !details.includes(row.judgement.pair_reason)
    ? row.judgement.pair_reason : null;
  const facts = [];
  if (pair && row.similarity_pct != null) facts.push(<Fact key="s" value={`${row.similarity_pct}%`} label="photos match" />);
  if (pair && row.days_apart != null) facts.push(<Fact key="d" value={days(row.days_apart)} label="apart" />);
  if (pair && row.distance_m != null) facts.push(<Fact key="m" value={metres(row.distance_m)} label="between the two IHBs" />);
  if (pair && row.same_dealer != null) facts.push(<Fact key="i" value={row.same_dealer ? "Yes" : "No"} label="same IHB" />);
  if (pair && row.same_user != null) facts.push(<Fact key="u" value={row.same_user ? "Yes" : "No"} label="same employee" />);

  return (
    <article className="pdf-entry rounded-xl border border-border p-3 flex flex-col gap-2.5">
      <p className="m-0 text-sm font-semibold text-foreground">
        {index}. {pair ? flags.map((flag) => flag.label).join(" · ") : "Nothing flagged"}
      </p>
      <div className="grid grid-cols-2 gap-3">
        <Side
          url={row.left_url}
          rotation={row.left_turn ?? UPRIGHT[row.left_orientation] ?? 0}
          heading="Upload"
          date={row.left_visit_date}
          ihb={ihbOf(names, row.left_dealer_id, row.dealer_name)}
          employee={userOf(names, row.left_post_user)}
        />
        {pair && (
          <Side
            url={row.right_url}
            rotation={row.right_turn ?? UPRIGHT[row.right_orientation] ?? 0}
            heading="Matched"
            date={row.right_visit_date}
            ihb={ihbOf(names, row.right_dealer_id)}
            employee={userOf(names, row.right_post_user)}
          />
        )}
      </div>
      {facts.length > 0 && (
        <div className="flex flex-wrap gap-x-6 gap-y-1.5 rounded-lg bg-subtle px-3 py-2">{facts}</div>
      )}
      <Line label="Why it was flagged:">{details.join(" ")}</Line>
      <Line label="Rules that fired:">{(row.rules || []).map((one) => one.name).filter(Boolean).join(", ")}</Line>
      <Line label="The model's call:">{fraudCall(row.judgement)}</Line>
      <Line label="The model's reason:">{modelReason}</Line>
      <Line label="Objection:">
        {row.challenged && row.challenge_reason
          ? `“${row.challenge_reason}”${row.challenger ? ` — ${userOf(names, row.challenger)}` : ""}` : null}
      </Line>
      {row.review_state && (
        <p className="m-0 border-t border-divider pt-2 text-xs text-muted-foreground">
          <b className="font-semibold text-foreground">Head office: {REVIEW_WORD[row.review_state] || humanize(row.review_state)}</b>
          {row.review_state !== "awaiting" && row.review_decided_by ? ` — ${row.review_decided_by}` : ""}
          {row.review_state !== "awaiting" && row.review_decided_at ? `, ${shortDate(row.review_decided_at)}` : ""}
          {row.review_state !== "awaiting" && row.review_note ? ` — “${row.review_note}”` : ""}
        </p>
      )}
      <span className="text-[10px] text-muted-foreground">Checked {shortDate(row.compared_at)}</span>
    </article>
  );
}

export function IntakePdfEntry({ row, names, baseUrl, index }) {
  const src = row.has_photo ? intakePhotoUrl(baseUrl, row.intake_id) : row.source_url || "";
  const verdict = row.verdict || "error";
  const others = (row.reasons || []).filter((one) => one && one !== row.primary_reason);
  return (
    <article className="pdf-entry rounded-xl border border-border p-3 grid grid-cols-[200px_minmax(0,1fr)] gap-3">
      <div className="w-[200px] h-[150px] rounded-lg border border-border bg-subtle overflow-hidden grid place-items-center">
        {src ? (
          <EvidenceImage src={src} baseUrl={baseUrl} alt="" className="w-full h-full object-contain" />
        ) : (
          <span className="text-xs text-muted-foreground">No photo kept</span>
        )}
      </div>
      <div className="flex flex-col gap-1 min-w-0">
        <p className="m-0 text-sm font-semibold text-foreground">
          {index}. {INTAKE_WORD[verdict] || humanize(verdict)} — {row.primary_reason ? humanize(row.primary_reason) : "no rule fired"}
        </p>
        <Line label="Also tripped:">{others.map(humanize).join(", ")}</Line>
        <Line label="Uploaded:">
          {[row.visit_date && dayOnly(row.visit_date), row.checked_at && `checked ${shortDate(row.checked_at)}`]
            .filter(Boolean).join(" · ")}
        </Line>
        <Line label="IHB:">{row.dealer_id || row.dealer_name ? ihbOf(names, row.dealer_id, row.dealer_name) : null}</Line>
        <Line label="Logged by:">{row.post_user ? userOf(names, row.post_user) : null}</Line>
        <Line label="CRM visit:">{row.dh_id != null ? String(row.dh_id) : null}</Line>
        <Line label="What the model read:">{row.intake_note || row.photo_description}</Line>
        <Line label="Objection:">
          {row.challenged && row.challenge_reason
            ? `“${row.challenge_reason}”${row.challenger ? ` — ${userOf(names, row.challenger)}` : ""}${row.released ? " · released" : ""}`
            : null}
        </Line>
        <Line label="Head office:">{row.review_state ? REVIEW_WORD[row.review_state] || humanize(row.review_state) : null}</Line>
        <Line label="Note:">{row.message}</Line>
      </div>
    </article>
  );
}
