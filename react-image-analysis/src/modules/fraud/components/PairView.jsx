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
 * structural fact rather than a thing somebody has to keep re-checking.
 *
 * **Both halves of the pair, never one.** A single photograph out of a pair says
 * nothing about the finding: the whole claim is that these two are alike, and a
 * reader has to be able to disagree with it by eye.
 */
import { useEffect, useState } from "react";

import { ImageFrame } from "./ui.jsx";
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
 */
export function Shot({ url, place, day, user, baseUrl, orientation, turn }) {
  // The server's turn -- measured at ingest for new photographs, guessed from the
  // orientation label for older ones -- plus whatever the reviewer added. The
  // guess gets the direction of a quarter turn wrong often enough that the button
  // is the correction, not a nicety. Reset when the photograph changes.
  const [extra, setExtra] = useState(0);
  useEffect(() => setExtra(0), [url]);
  const rotation = (turn ?? UPRIGHT[orientation] ?? 0) + extra;
  return (
    <figure className="flex flex-col gap-1.5 min-w-0 m-0">
      <span className="flex items-center justify-between gap-2">
        <span className="text-[11px] font-semibold text-muted-foreground">{place}</span>
        {url ? (
          <button
            type="button"
            onClick={() => setExtra((turned) => turned + 90)}
            title="Turn a quarter clockwise"
            aria-label={`Turn the ${place.toLowerCase()} photograph a quarter clockwise`}
            className="h-6 w-6 grid place-items-center rounded-xl text-muted-foreground
              hover:bg-muted hover:text-foreground focus-visible:outline-none
              focus-visible:ring-[3px] focus-visible:ring-ring/40"
          >
            ↻
          </button>
        ) : null}
      </span>
      <ImageFrame
        // Resolved, not passed straight through: a decoy filed as a file stands
        // in its own link as `decoy://900000014`, which no browser can load.
        src={photoSrc(baseUrl, url)}
        alt={`Visit photograph, ${day || "undated"}`}
        ratio="4/3"
        maxHeight="320px"
        rotation={rotation}
      />
      <span className="text-[11px] text-muted-foreground truncate flex items-center gap-1">
        <span className="font-mono">{dayOnly(day) || "undated"}</span>
        {user ? (
          <>
            <span>· by</span>
            <UserName id={user} />
          </>
        ) : null}
      </span>
    </figure>
  );
}

/**
 * One upload with nothing flagged: the photograph, when and by whom, and the
 * dealer, without the photograph it was compared against.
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
        <Line label="dealer">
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
        <Line label="dealer">
          {row.dealer_id ? <DealerName id={row.dealer_id} name={row.dealer_name} /> : null}
        </Line>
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
  );
}
