/**
 * A compared pair, drawn the one way this app draws a compared pair.
 *
 * The two photographs side by side, and beside them the readings taken off the
 * two together. It was the Verdict screen's own markup, defined inside
 * `VerdictPage.jsx`, and the Workflow screen grew a second version of the same
 * panel that showed a confidence percentage, some badges and **no photographs at
 * all** — on a screen whose whole subject is whether two pictures are the same
 * picture. The two drifted because they were two.
 *
 * So it lives here and both import it. "Matching the template" is then a
 * structural fact rather than a thing somebody has to keep re-checking. The
 * Verdict overlay lays the same pieces out as cards (`PairCards`, `UploadCard`);
 * the photographs are still `Shot` and the readings are the same fields.
 *
 * **Both halves of the pair, never one.** A single photograph out of a pair says
 * nothing about the finding: the whole claim is that these two are alike, and a
 * reader has to be able to disagree with it by eye.
 */
import { useEffect, useState } from "react";

import { ImageFrame, PhotoLightbox } from "./ui.jsx";
import { DealerName, UserName } from "./Subject.jsx";
import { photoSrc } from "../api.js";
import { days, dayOnly, metres } from "../lib/format.js";

/**
 * How far to turn a photograph, clockwise, to stand it upright.
 *
 * The CRM saves about a fifth of its photographs on their side with no EXIF tag,
 * so no browser can know which way is up; the scene reading's `image_orientation`
 * is the only record. `rotated_90ccw` means the picture was turned
 * counter-clockwise, so it is turned back clockwise. `tilted` is not a quarter
 * turn and is left alone.
 */
const UPRIGHT = { rotated_90ccw: 90, upside_down: 180, rotated_90cw: 270 };

/**
 * One `label: value` line, drawn only when there is a value.
 *
 * A dash where a number should be reads as "we measured nothing", which is a
 * different claim from "this was never measured" — so an absent reading is left
 * out entirely rather than rendered as an em dash.
 */
export function Line({ label, children }) {
  if (children === null || children === undefined || children === "") return null;
  return (
    <div className="flex items-baseline justify-between gap-3 py-1 border-b border-divider last:border-0">
      <span className="text-[11px] text-muted-foreground">{label}</span>
      <span className="font-mono text-[11px] text-foreground/85 text-right">{children}</span>
    </div>
  );
}

/**
 * One half of the pair: the photograph, and under it when it was taken and by whom.
 *
 * `4/3`, not the component's portrait default — these are site photographs and a
 * 3/4 box banded every one of them with white above and below. The SAME box for
 * both halves whatever the shot: two photographs drawn at two different sizes
 * cannot be compared by eye, and comparing them is the whole point.
 *
 * `framed` draws the same three parts as one bordered card -- the Verdict
 * overlay's layout. The turn, the box and the caption do not change.
 *
 * A press on the photograph opens it bigger, in the page and the same way up --
 * never in another tab. `account` is the IHB the photograph's visit is filed
 * against, named under the card: a pair can span two, and naming only the
 * upload's left the other photograph anonymous.
 */
export function Shot({ url, place, day, user, baseUrl, orientation, turn, account, accountName,
                       framed = false }) {
  // The server's turn -- measured at ingest for new photographs, guessed from the
  // orientation label for older ones -- plus whatever the reviewer added. The
  // guess gets the direction of a quarter turn wrong often enough that the button
  // is the correction, not a nicety. Reset when the photograph changes.
  const [extra, setExtra] = useState(0);
  useEffect(() => setExtra(0), [url]);
  const rotation = (turn ?? UPRIGHT[orientation] ?? 0) + extra;
  const [big, setBig] = useState(false);
  const source = photoSrc(baseUrl, url);
  const turnButton = url ? (
    <button
      type="button"
      onClick={() => setExtra((turned) => turned + 90)}
      title="Turn a quarter clockwise"
      aria-label={`Turn the ${place.toLowerCase()} photograph a quarter clockwise`}
      className={`grid place-items-center text-muted-foreground
        hover:bg-muted hover:text-foreground focus-visible:outline-none
        focus-visible:ring-[3px] focus-visible:ring-ring/40 ${
          framed
            ? "h-7 w-7 rounded-lg border border-border bg-card cursor-pointer"
            : "h-6 w-6 rounded-xl"
        }`}
    >
      ↻
    </button>
  ) : null;
  const image = (
    <ImageFrame
      // Resolved, not passed straight through: a decoy filed as a file stands
      // in its own link as `decoy://900000014`, which no browser can load.
      src={source}
      alt={`Visit photograph, ${day || "undated"}`}
      ratio="4/3"
      maxHeight="320px"
      rotation={rotation}
      {...(framed ? { className: "", bordered: false } : {})}
    />
  );
  const frame = source ? (
    <>
      <button
        type="button"
        onClick={() => setBig(true)}
        aria-label={`Open the ${place.toLowerCase()} photograph bigger`}
        title="Open bigger"
        className={`block w-full p-0 border-0 bg-transparent cursor-zoom-in focus-visible:outline-none
          focus-visible:ring-[3px] focus-visible:ring-ring/40 ${framed ? "" : "rounded-2xl"}`}
      >
        {image}
      </button>
      {big && (
        <PhotoLightbox
          src={source}
          label={`${place} photograph`}
          rotation={rotation}
          onClose={() => setBig(false)}
        />
      )}
    </>
  ) : (
    image
  );
  const caption = (
    <span className="text-[11px] text-muted-foreground truncate flex items-center gap-1">
      <span className={`font-mono ${framed ? "font-semibold text-foreground" : ""}`}>
        {dayOnly(day) || "undated"}
      </span>
      {user ? (
        <>
          <span>· by</span>
          <UserName id={user} />
        </>
      ) : null}
    </span>
  );

  if (framed) {
    return (
      <figure className="m-0 min-w-0 flex flex-col rounded-xl border border-border bg-card overflow-hidden">
        <span className="flex items-center justify-between gap-2 px-2.5 py-1.5 border-b border-divider">
          <span className="text-[10px] font-bold uppercase tracking-wider text-muted-foreground">
            {place}
          </span>
          {turnButton}
        </span>
        {frame}
        <span className="px-2.5 py-2 border-t border-divider flex flex-col gap-0.5 min-w-0">
          {caption}
          {account ? (
            <span className="text-[11px] text-muted-foreground truncate flex items-center gap-1">
              <span>IHB</span>
              <DealerName id={account} name={accountName} className="font-semibold text-foreground" />
            </span>
          ) : null}
        </span>
      </figure>
    );
  }
  return (
    <figure className="flex flex-col gap-1.5 min-w-0 m-0">
      <span className="flex items-center justify-between gap-2">
        <span className="text-[11px] font-semibold text-muted-foreground">{place}</span>
        {turnButton}
      </span>
      {frame}
      {caption}
    </figure>
  );
}

/**
 * One upload with nothing flagged: the photograph, when and by whom, and the
 * IHB, without the photograph it was compared against.
 *
 * "Both halves, never one" above is about a FINDING, whose whole claim is that
 * two pictures are alike. With nothing flagged there is no such claim: the other
 * half is only the nearest look-alike the check happened to read, and showing it
 * invites a reader to look for a likeness nobody asserted. The left side is the
 * photograph the check was run for; the right stands in only when the left has no
 * link.
 */
export function UploadView({ row, baseUrl }) {
  if (!row) return null;
  const side = row.left_url || !row.right_url ? "left" : "right";
  return (
    <div className="grid grid-cols-1 lg:grid-cols-[minmax(0,1fr)_minmax(190px,240px)] gap-5">
      <div className="min-w-0 max-w-105">
        <Shot
          url={row[`${side}_url`]}
          place="Upload"
          day={row[`${side}_visit_date`]}
          user={row[`${side}_post_user`]}
          baseUrl={baseUrl}
          orientation={row[`${side}_orientation`]}
          turn={row[`${side}_turn`]}
        />
      </div>
      <div className="min-w-0">
        <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
          The visit
        </span>
        <Line label="IHB">
          {row.dealer_id ? <DealerName id={row.dealer_id} name={row.dealer_name} /> : null}
        </Line>
        <Line label="visited">{dayOnly(row[`${side}_visit_date`]) || null}</Line>
      </div>
    </div>
  );
}

/**
 * The pair and the numbers that are about the pair rather than about either half.
 *
 * `row` is a saved comparison as `GET /compare` hands it out, so this takes the
 * same object on both screens and neither has to reshape it.
 *
 * The two `false` checks are drawn in the destructive red and stay there: they
 * are the only readings on this list that are themselves a finding. Everything
 * else is a measurement.
 */
export default function PairView({ row, baseUrl }) {
  if (!row) return null;
  return (
    <div className="grid grid-cols-1 lg:grid-cols-[minmax(0,1fr)_minmax(190px,240px)] gap-5">
      <div className="grid grid-cols-2 gap-4 min-w-0">
        <Shot
          url={row.left_url}
          place="First"
          day={row.left_visit_date}
          user={row.left_post_user}
          baseUrl={baseUrl}
          orientation={row.left_orientation}
          turn={row.left_turn}
        />
        <Shot
          url={row.right_url}
          place="Second"
          day={row.right_visit_date}
          user={row.right_post_user}
          baseUrl={baseUrl}
          orientation={row.right_orientation}
          turn={row.right_turn}
        />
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
        <Line label="IHB">
          {row.dealer_id ? <DealerName id={row.dealer_id} name={row.dealer_name} /> : null}
        </Line>
        {row.same_user === false && (
          <Line label="logged by">
            <span className="text-destructive">two different people</span>
          </Line>
        )}
        {row.same_dealer === false && (
          <Line label="filed against">
            <span className="text-destructive">two different IHBs</span>
          </Line>
        )}
      </div>
    </div>
  );
}

/**
 * A row of `label / value` cells under one heading, ruled between them.
 *
 * Flex, not grid: on a narrow overlay the cells wrap, and a grid would leave the
 * last row with empty tracks drawn in the rule colour. Cells with no value are
 * left out, for the reason `Line` gives.
 */
function Together({ title, cells }) {
  const shown = cells.filter(Boolean);
  if (!shown.length) return null;
  return (
    <div className="flex flex-col gap-2">
      <h3 className="m-0 text-sm font-semibold text-foreground">{title}</h3>
      <div className="rounded-xl border border-border overflow-hidden">
        <div className="flex flex-wrap -ml-px -mt-px">
          {shown.map((cell) => (
            <div
              key={cell.label}
              className="flex-1 basis-32 min-w-0 p-3 flex flex-col border-l border-t border-divider"
            >
              <span className="text-[11px] text-muted-foreground">{cell.label}</span>
              <span
                className={
                  cell.words
                    ? "mt-1 text-sm font-semibold text-foreground truncate"
                    : "mt-0.5 text-xl font-semibold tabular-nums text-foreground"
                }
              >
                {cell.value}
              </span>
              {cell.note && <span className="mt-0.5 text-[11px] text-muted-foreground">{cell.note}</span>}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

/**
 * The IHB cell, carrying the one finding about the pair's accounts. Each card
 * names its own IHB, so a pair across two says so here rather than naming one.
 */
function dealerCell(row) {
  if (row.same_dealer === false) {
    return {
      label: "filed against",
      words: true,
      value: <span className="text-destructive">two different IHBs</span>,
    };
  }
  return row.dealer_id
    ? { label: "IHB", words: true, value: <DealerName id={row.dealer_id} name={row.dealer_name} /> }
    : null;
}

/** Which IHB a side's photograph is of, and its name where the row already has it. */
function sideAccount(row, side) {
  const id = row[`${side}_dealer_id`] || (side === "left" ? row.dealer_id : null) || null;
  return { account: id, accountName: id && id === row.dealer_id ? row.dealer_name : undefined };
}

/**
 * The pair as the Verdict overlay draws it: both photographs as cards, and the
 * numbers about the two together in a strip under them. The same row and the
 * same readings as `PairView`, which the Workflow screen keeps.
 */
export function PairCards({ row, baseUrl }) {
  if (!row) return null;
  const apart = Number(row.days_apart) > 0 ? "apart" : null;
  return (
    <>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        {["left", "right"].map((side) => (
          <Shot
            key={side}
            framed
            url={row[`${side}_url`]}
            place={side === "left" ? "First" : "Second"}
            day={row[`${side}_visit_date`]}
            user={row[`${side}_post_user`]}
            baseUrl={baseUrl}
            orientation={row[`${side}_orientation`]}
            turn={row[`${side}_turn`]}
            {...sideAccount(row, side)}
          />
        ))}
      </div>
      <Together
        title="The two together"
        cells={[
          row.similarity_pct == null ? null : { label: "alike", value: `${row.similarity_pct}%` },
          row.days_apart == null ? null : { label: "taken", value: days(row.days_apart), note: apart },
          row.distance_m == null ? null : { label: "distance", value: metres(row.distance_m) },
          dealerCell(row),
          row.same_user === false
            ? {
                label: "logged by",
                words: true,
                value: <span className="text-destructive">two different people</span>,
              }
            : null,
        ]}
      />
    </>
  );
}

/** `UploadView` in the overlay's cards: the upload alone, for a row with nothing flagged. */
export function UploadCard({ row, baseUrl }) {
  if (!row) return null;
  const side = row.left_url || !row.right_url ? "left" : "right";
  const visited = row[`${side}_visit_date`] ? dayOnly(row[`${side}_visit_date`]) : null;
  return (
    <>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <Shot
          framed
          url={row[`${side}_url`]}
          place="Upload"
          day={row[`${side}_visit_date`]}
          user={row[`${side}_post_user`]}
          baseUrl={baseUrl}
          orientation={row[`${side}_orientation`]}
          turn={row[`${side}_turn`]}
          {...sideAccount(row, side)}
        />
      </div>
      <Together
        title="The visit"
        cells={[
          row.dealer_id
            ? { label: "IHB", words: true, value: <DealerName id={row.dealer_id} name={row.dealer_name} /> }
            : null,
          visited ? { label: "visited", words: true, value: visited } : null,
        ]}
      />
    </>
  );
}
