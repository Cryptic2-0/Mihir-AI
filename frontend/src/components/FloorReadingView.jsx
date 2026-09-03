/**
 * One stored floor reading, drawn the one way this app draws a floor reading.
 *
 * It was the Stage detection screen's own markup, and the Workflow screen grew a
 * second version of the same panel whose three headline figures — "4 of 7",
 * "structural frame", "37", "31" — were **hard-coded literals in the markup**.
 * They were not read from anything, so the screen could not be wrong and could
 * not be right either. That is the exact failure WorkflowPage's own docstring
 * says it was rebuilt to remove, reintroduced one panel over.
 *
 * So it lives here and both import it: the Workflow step and the Stage detection
 * overlay show the same reading of the same row, and "matching the template" is
 * a structural fact rather than something to keep re-checking.
 *
 * `reading` is a `FloorReadingModel` as `GET /progress/floor-readings` hands it
 * out. `ladder` is the rung list from `GET /progress/stages`, used only to tell
 * whether the reading's rung still exists — a row read before the ladder was
 * renamed carries one that does not, and saying so is better than drawing it as
 * though it were current.
 */
import { Badge, Chip, ImageFrame, Notice } from "./ui.jsx";
import { photoSrc } from "../api.js";
import { humanize } from "../lib/format.js";

export function stageWord(stage) {
  if (!stage) return "No stage";
  return humanize(stage);
}

/**
 * The weight a rung is drawn at, using tones `BADGE_TONES` actually defines.
 *
 * `flagged` is deliberately not for a rung: `ui.jsx` reserves that solid fill for
 * "the single fact the whole section exists to surface", and a site being at
 * `structural_frame` is the ordinary case. The solid fill belongs to the one
 * finding this panel has, which is a site standing past its estimate.
 */
export function stageTone(stage) {
  if (!stage) return "none";
  if (stage === "complete") return "clear";
  if (stage === "renovation" || stage === "indeterminate") return "none";
  return "near";
}

export function floorName(index) {
  if (index === null || index === undefined) return "Whole building";
  if (index < 0) return `Basement ${Math.abs(index)}`;
  if (index === 0) return "Ground Floor";
  if (index === 1) return "1st Floor";
  if (index === 2) return "2nd Floor";
  if (index === 3) return "3rd Floor";
  return `${index}th Floor`;
}

/** One `label: value` line, drawn only when there is a value. */
export function Line({ label, children }) {
  if (children === null || children === undefined || children === "") return null;
  return (
    <div className="flex items-baseline justify-between gap-3 py-1 border-b border-divider last:border-0">
      <span className="text-[11px] text-muted-foreground">{label}</span>
      <span className="font-mono text-[11px] text-foreground/85 text-right">{children}</span>
    </div>
  );
}

/** The badge pair a caller can put in a modal title, so both screens head it alike. */
export function FloorReadingHeading({ reading, ladderSet }) {
  const retired =
    Boolean(reading?.headline_stage) && ladderSet && !ladderSet.has(reading.headline_stage);
  return (
    <span className="flex items-center gap-3 min-w-0">
      <Badge word={stageTone(reading?.headline_stage)}>
        {stageWord(reading?.headline_stage)}
      </Badge>
      <span className="font-mono text-xs text-muted-foreground truncate">
        {floorName(reading?.headline_floor)}
      </span>
      {retired && <Badge word="flagged">retired rung</Badge>}
    </span>
  );
}

export default function FloorReadingView({ reading, ladderSet, baseUrl, photo = true }) {
  if (!reading) return null;

  const floors = reading.floor_stages || [];
  // What the reading says, or the topmost floor's index counted from the ground
  // when it does not say. `headline_floor` is 0-based.
  const visible =
    reading.floors_observed
    ?? (reading.headline_floor !== null && reading.headline_floor !== undefined
      ? reading.headline_floor + 1
      : null);
  const projected = reading.floors_estimated ?? null;
  // Only ever counted from the per-floor readings. With no breakdown there is no
  // answer -- 0 would claim every floor is unfinished, which is a different thing
  // from not knowing.
  const finished = floors.length ? floors.filter((one) => one.work_complete).length : null;
  const retired =
    Boolean(reading.headline_stage) && ladderSet && !ladderSet.has(reading.headline_stage);
  const plural = (n) => (n === 1 ? "floor" : "floors");

  return (
    <div
      className={
        photo
          ? "grid grid-cols-1 sm:grid-cols-[minmax(200px,280px)_minmax(0,1fr)] gap-5"
          : "grid grid-cols-1 gap-5"
      }
    >
      {photo && (
        <div className="flex flex-col gap-2 min-w-0">
          {/* Resolved, not passed straight through: a decoy filed as a file
              stands in its own link as `decoy://900000014`, which no browser can
              load. See `api.photoSrc`. */}
          <ImageFrame src={photoSrc(baseUrl, reading.source_url)} alt="" maxHeight="340px" />
          {reading.source_url ? (
            <span className="font-mono text-[10px] text-muted-foreground break-all">
              {reading.source_url}
            </span>
          ) : (
            <span className="text-[11px] text-muted-foreground">
              No link on this reading, so there is no photograph to draw.
            </span>
          )}
        </div>
      )}

      <div className="flex flex-col gap-4 min-w-0">
        {retired && (
          <Notice tone="warn">
            This rung is not on the current ladder — it was read before the ladder was
            renamed. <code>scripts/rename_construction_stages.py</code> rewrites the stored
            stages.
          </Notice>
        )}

        <div>
          <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
            Floors
          </span>
          <Line label="projected by the CRM">
            {projected === null ? null : `${projected} ${plural(projected)}`}
          </Line>
          <Line label="visible in this photograph">
            {visible === null ? null : `${visible} ${plural(visible)}`}
          </Line>
          <Line label="finished">
            {finished === null ? null : `${finished} of ${floors.length}`}
          </Line>
          {/* The projection is decoded, not read straight off the row.
              `total_floor` is a FOREIGN KEY into `stages_construction_tbl`, not a
              count -- 4 there means one floor -- so the raw value is shown beside
              it or the two look like a contradiction. */}
          {reading.floor_estimate_raw !== null
            && reading.floor_estimate_raw !== undefined
            && reading.floor_estimate_raw !== projected && (
            <Line label="CRM stored value">
              {`${reading.floor_estimate_raw} (a key, not a count)`}
            </Line>
          )}
        </div>

        {reading.beyond_estimate && (
          <Notice tone="bad">
            More floors are standing than the CRM projected. Worth a look — on its own it is
            not proof of anything.
          </Notice>
        )}

        <div>
          <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
            Top visible floor
          </span>
          <Line label={floorName(reading.headline_floor)}>
            {stageWord(reading.headline_stage)}
          </Line>
          {visible === null && (
            <p className="m-0 pt-1.5 text-[11px] text-muted-foreground">
              No floor was read separately from this photograph, so the rung is the
              whole-building reading and no floor is named. That is the ordinary answer for a
              close-up, and for every image read before the per-floor question was asked.
            </p>
          )}
        </div>

        {/* Only when there is a breakdown -- it is the evidence behind
            "finished", and with nothing in it there is nothing to show. */}
        {floors.length > 0 && (
          <div>
            <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
              Floor by floor
            </span>
            <div className="mt-1.5 flex flex-col divide-y divide-divider border-y border-divider">
              {floors.map((floor) => (
                <div
                  key={floor.floor_index}
                  className={`py-2 flex items-center justify-between gap-3 ${
                    floor.floor_index === reading.headline_floor ? "bg-primary/5" : ""
                  }`}
                >
                  <span className="text-xs text-foreground truncate">
                    {floorName(floor.floor_index)}
                  </span>
                  <span className="flex items-center gap-1.5 shrink-0">
                    <Badge word={stageTone(floor.stage)}>{stageWord(floor.stage)}</Badge>
                    <Badge word={floor.work_complete ? "clear" : "near"}>
                      {floor.work_complete ? "finished" : "outstanding"}
                    </Badge>
                  </span>
                </div>
              ))}
            </div>
          </div>
        )}

        {/* Which site this is, in one line. Enough to go and check it. */}
        <div className="flex flex-wrap gap-1.5">
          {reading.dealer_id && <Chip label="dealer">{reading.dealer_id}</Chip>}
          {reading.visit_date && <Chip label="uploaded">{reading.visit_date}</Chip>}
          {reading.project_id && <Chip label="CRM project">{reading.project_id}</Chip>}
        </div>
      </div>
    </div>
  );
}
