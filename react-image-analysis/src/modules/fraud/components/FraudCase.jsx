/**
 * One confirmed fraud, written for the business: a plain headline, both photographs
 * upright and the same size, what ties them together, why it was flagged, what the
 * CRM's own reviewer did with the photo, and head office's ruling.
 *
 * `item` is one entry of `frauds` from `GET /history/fraud-employees/{emp_id}`; every
 * detail in it is null when it is not on file, and nothing is drawn for a null.
 * `ticks` (see `lib/reportDetails.js`) is which optional details the person chose to
 * show. The photographs, the dates and the IHB names are always shown.
 */
import { useState } from "react";

import { ImageFrame, PhotoLightbox } from "./ui.jsx";
import { dayOnly, days, metres, shortDate } from "../lib/format.js";

const FILE_WORDS = {
  identical_file: "The same file",
  edited_copy: "An edited copy",
  new_photograph: "A fresh photograph of the same place",
};

/** One photograph, upright (`turn`), the same size as its pair, opening bigger on a press. */
function Photo({ url, turn, label, children }) {
  const [big, setBig] = useState(false);
  return (
    <figure className="m-0 min-w-0 flex flex-col gap-1.5">
      <button
        type="button"
        onClick={() => setBig(true)}
        aria-label={`Open the ${label} bigger`}
        className="block w-full p-0 border-0 bg-transparent cursor-zoom-in"
      >
        <ImageFrame src={url} alt={label} ratio="4/3" maxHeight="320px" rotation={turn ?? 0} className="rounded-lg" />
      </button>
      {big && <PhotoLightbox src={url} label={label} rotation={turn ?? 0} onClose={() => setBig(false)} />}
      <figcaption className="flex flex-col gap-0.5 text-[11px] text-muted-foreground">{children}</figcaption>
    </figure>
  );
}

/**
 * Where the matched photograph would be when the pair is no longer on file. A plain
 * note in a box of the same shape as the frame: the person silhouette an empty frame
 * draws reads as "somebody's selfie", and a date and IHB of "undated" and "—" as facts.
 */
function MissingPhoto() {
  return (
    <figure className="m-0 min-w-0">
      <div
        className="flex items-center justify-center rounded-lg border border-border bg-subtle p-3 text-center text-xs text-muted-foreground"
        style={{ aspectRatio: "4/3", maxHeight: "320px" }}
      >
        The matched photo is no longer on file
      </div>
    </figure>
  );
}

function Fact({ value, label }) {
  return (
    <span className="flex flex-col">
      <b className="text-sm font-semibold text-foreground">{value}</b>
      {label ? <span className="text-[11px] text-muted-foreground">{label}</span> : null}
    </span>
  );
}

function Line({ label, children }) {
  return (
    <div className="text-xs leading-relaxed text-foreground/90">
      <b className="font-semibold text-foreground">{label}</b> {children}
    </div>
  );
}

export default function FraudCase({ item, ticks }) {
  const { filed, matched } = item;
  const on = (key) => Boolean(ticks[key]);
  const place = (side) => {
    const where = on("ihb") ? [side.area, side.pin_no].filter(Boolean).join(" ") : "";
    return where ? ` · ${where}` : "";
  };
  const crm = item.crm_review;
  const crmOnly = crm && crm.status !== 2;
  // Who and when, with the date as a day like every other date on the card.
  const reviewed = crm ? [crm.by, crm.on && dayOnly(crm.on)].filter(Boolean) : [];

  const facts = [];
  if (on("strength") && item.similarity_pct != null) {
    facts.push(<Fact key="strength" value={`${item.similarity_pct}%`} label="photos match" />);
  }
  if (on("days") && item.days_apart != null) {
    facts.push(<Fact key="days" value={days(item.days_apart)} label={item.days_apart > 0 ? "apart" : ""} />);
  }
  if (on("distance") && item.distance_m != null) {
    facts.push(<Fact key="distance" value={metres(item.distance_m)} label="between the two IHBs" />);
  }
  if (on("copy") && FILE_WORDS[item.file_check]) {
    facts.push(<Fact key="copy" value={FILE_WORDS[item.file_check]} label="" />);
  }

  return (
    <article className="fraud-card rounded-xl border border-border p-3 flex flex-col gap-2.5">
      <p className="m-0 text-sm font-semibold text-foreground">{item.headline}</p>

      <div className="grid grid-cols-2 gap-3">
        <Photo url={filed.url} turn={filed.turn} label="filed photograph">
          <span className="font-mono font-semibold text-foreground">Filed {filed.date || "undated"}</span>
          <span>
            IHB <b className="font-semibold text-foreground">{filed.ihb_name || filed.ihb_id || "—"}</b>
            {place(filed)}
          </span>
          {on("visit") && item.dh_id != null && (
            <span>CRM visit {item.dh_id}{filed.visit_time ? ` · filed ${filed.visit_time}` : ""}</span>
          )}
        </Photo>
        {matched.url ? (
          <Photo url={matched.url} turn={matched.turn} label="matched photograph">
            <span className="font-mono font-semibold text-foreground">
              Filed {matched.date || "undated"}
              {item.same_employee ? " · same employee" : matched.employee_name ? ` · by ${matched.employee_name}` : ""}
            </span>
            <span>
              IHB <b className="font-semibold text-foreground">{matched.ihb_name || matched.ihb_id || "—"}</b>
              {place(matched)}
            </span>
          </Photo>
        ) : (
          <MissingPhoto />
        )}
      </div>

      {facts.length > 0 && (
        <div className="flex flex-wrap gap-x-6 gap-y-1.5 rounded-lg bg-subtle px-3 py-2">{facts}</div>
      )}

      {on("reason") && item.reason && <Line label="Why it was flagged:">{item.reason}</Line>}
      {on("differs") && item.differs && <Line label="What differs:">{item.differs}</Line>}
      {on("shows") && item.shows && <Line label="What the photo shows:">{item.shows}</Line>}
      {on("steel") && item.steel?.required_kg != null && (
        <Line label="Steel required on this IHB's sites:">
          {`${Math.round(item.steel.required_kg).toLocaleString("en-US")} kg`}
        </Line>
      )}
      {on("remarks") && item.remarks && <Line label="Employee's visit remarks:">{item.remarks}</Line>}

      {on("crm") && crm && (
        <div
          className={`rounded-r-lg border-l-[3px] px-3 py-2 text-xs ${
            crmOnly ? "border-border bg-subtle" : "border-destructive bg-destructive/5"
          }`}
        >
          <b className="font-semibold text-foreground">{crm.words}</b>
          {reviewed.length ? ` — ${reviewed.join(", ")}` : ""}
          {crm.remark ? ` — “${crm.remark}”` : ""}
        </div>
      )}

      {on("objection") && item.objection && <Line label="The employee's objection:">{`“${item.objection}”`}</Line>}
      {on("note") && !item.ruling.note_is_default && item.ruling.note && (
        <Line label="Head office's note:">{`“${item.ruling.note}”`}</Line>
      )}

      {on("ruling") && (
        <p className="m-0 border-t border-divider pt-2 text-xs text-muted-foreground">
          <b className="font-semibold text-foreground">Head office ruled: fraud</b>
          {item.ruling.reviewer ? ` — ${item.ruling.reviewer}` : ""}
          {item.ruling.decided_at ? `, ${shortDate(item.ruling.decided_at)}` : ""}
        </p>
      )}
    </article>
  );
}
