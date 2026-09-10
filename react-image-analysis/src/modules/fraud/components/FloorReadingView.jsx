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
import { DealerName, ProjectName } from "./Subject.jsx";
import { photoSrc } from "../api.js";
import { count, humanize } from "../lib/format.js";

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


/** MT to two decimals, which is the precision the specification quotes. */
function mt(value) {
  if (value === null || value === undefined) return "—";
  return `${Number(value).toFixed(2)} MT`;
}

/**
 * The steel still to come, beside the reading that implies it.
 *
 * The requirement is fixed by the IHB project creation -- plot area and planned
 * floors -- and the photographs say which milestone the build has reached. The
 * difference is the figure a dealer wants: what is left to order.
 *
 * **`known: false` is shown as a sentence, never as a zero.** A site with no
 * plot area on its project and a site with nothing left to buy would otherwise
 * look identical, and one of those is a sale.
 *
 * The bar is balance, not progress: `stage_model` refuses to turn a rung into a
 * completion percentage and this is not that -- it is the share of the steel
 * requirement still outstanding.
 */
export function TmtPanel({ tmt }) {
  if (!tmt) {
    return (
      <div className="flex flex-col gap-1">
        <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
          TMT still required
        </span>
        <span className="text-[11px] text-muted-foreground">
          No CRM project is linked to this reading, so there is no plot area or floor count to
          work the requirement out from.
        </span>
      </div>
    );
  }
  if (!tmt.known) {
    return (
      <div className="flex flex-col gap-1">
        <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
          TMT still required
        </span>
        <span className="text-[11px] text-muted-foreground">{tmt.why}</span>
      </div>
    );
  }

  const share = Math.max(0, Math.min(100, Number(tmt.balance_pct) || 0));
  return (
    <div className="flex flex-col gap-2">
      <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
        TMT still required
      </span>

      {/* The headline: what is left, and what that is out of. */}
      <div className="flex items-baseline gap-2 flex-wrap">
        <span className="font-mono text-xl font-bold tabular-nums text-foreground">
          {mt(tmt.balance_mt)}
        </span>
        <span className="text-[11px] text-muted-foreground">
          of {mt(tmt.total_mt)} · {share.toFixed(1)}% outstanding
        </span>
      </div>

      {/* Spent against outstanding. Two bars in one, so the reader is never
          left working out which number the bar is of. */}
      <div className="h-2 w-full rounded-full bg-muted overflow-hidden flex" aria-hidden="true">
        <span className="h-full bg-primary/70" style={{ width: `${100 - share}%` }} />
      </div>
      <span className="text-[10px] text-muted-foreground">
        {mt(tmt.used_mt)} used by {tmt.milestone.toLowerCase()}
      </span>

      <div>
        <Line label="what comes next">{tmt.next_label}</Line>
        <Line label="next order">{tmt.next_mt ? mt(tmt.next_mt) : "—"}</Line>
        {/* Only where it differs: a next slab needs the columns under it first,
            and quoting the slab alone would under-order. */}
        {tmt.next_stage_mt > tmt.next_mt && (
          <Line label="with its columns">{mt(tmt.next_stage_mt)}</Line>
        )}
        <Line label="plot">{tmt.area_sqft ? `${count(tmt.area_sqft)} sq ft` : "—"}</Line>
        <Line label="planned floors">{tmt.floors ?? "—"}</Line>
        <Line label="total floor area">
          {tmt.area_sqft && tmt.floors ? `${count(tmt.area_sqft * tmt.floors)} sq ft` : "—"}
        </Line>
      </div>

      {/* The ladder for THIS site, generated from its own area and floors. The
          row the build is on is marked, so the figure above can be checked
          against the sequence it came from rather than taken on trust. */}
      {tmt.milestones?.length > 0 && (
        <details className="mt-1">
          <summary className="text-[11px] text-muted-foreground cursor-pointer">
            The whole requirement, milestone by milestone
          </summary>
          <div className="mt-2 divide-y divide-divider border-y border-divider">
            {tmt.milestones.map((one) => {
              const here = one.label.toLowerCase() === tmt.milestone.toLowerCase();
              return (
                <div
                  key={one.key}
                  className={`py-1.5 flex items-center justify-between gap-3 text-[11px] ${
                    here ? "bg-primary/5 -mx-2 px-2 font-semibold text-foreground" : ""
                  }`}
                >
                  <span className="truncate">
                    {one.label}
                    {here ? " · where it is now" : ""}
                  </span>
                  <span className="font-mono tabular-nums shrink-0 text-muted-foreground">
                    {Number(one.used_mt).toFixed(2)} used · {Number(one.balance_mt).toFixed(2)}{" "}
                    left · {Number(one.balance_pct).toFixed(1)}%
                  </span>
                </div>
              );
            })}
          </div>
        </details>
      )}
    </div>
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
  // Where the build is NOW, per the CRM: `proCurrentStatus` decoded through
  // `stages_construction_tbl`. Null on a RETIRED row -- Foundation, Brickwork,
  // Shuttering and Roof Casting carry no floor count, and those four are the
  // only rows in that table that name an actual construction stage.
  const currentFloors = reading.crm_current_stage_floors ?? null;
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

        {/* **Two numbers, and they answer different questions.** The CRM holds
            both as keys into `stages_construction_tbl`:

              total_floor        how many floors the project PLANS
              proCurrentStatus   which floor it is on NOW

            Every live row in that table is a floor count wearing a stage's name
            -- id 6 is "2nd Floor (G+2)" and its `floor` is 3 -- so both keys
            decode to counts and the pair reads as a plan and its progress.
            Neither is ever drawn as its raw id: that printed "6 (a key, not a
            count)", which told the reader the number was not what it looked
            like and still left them holding a number.

            The third line is ours rather than the CRM's, and it is the only one
            taken from the photograph. */}
        <div>
          <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
            Floors
          </span>
          <Line label="total floors planned">
            {projected === null
              ? reading.floor_estimate_raw
                ? `not known — the CRM's entry (id ${reading.floor_estimate_raw}) resolves to no count`
                : null
              : `${projected} ${plural(projected)}`}
          </Line>
          <Line label="current floors">
            {currentFloors !== null
              ? `${currentFloors} ${plural(currentFloors)}`
              : reading.crm_current_stage_label
                ? `not stated as a floor — the CRM's entry is “${reading.crm_current_stage_label}”`
                : null}
          </Line>
          <Line label="visible in this photograph">
            {visible === null ? null : `${visible} ${plural(visible)}`}
          </Line>
          <Line label="finished">
            {finished === null ? null : `${finished} of ${floors.length}`}
          </Line>
        </div>

        {/* What the FIELD EMPLOYEE said, against what the photographs showed.
            `proCurrentStatus` is a number they picked in the CRM and it was
            stored and never shown -- so the one comparison a reviewer would
            want was unavailable on the screen that exists to make it.

            Resolved through `stages_construction_tbl`. Two things that table
            makes plain: `status = 1` rows are RETIRED (and all four of them are
            the ones naming a real construction stage -- Foundation, Brickwork,
            Shuttering, Roof Casting), and every live row is a floor COUNT
            wearing a stage's name, which is why a declaration can be set
            against `floors_observed` at all. */}
        {reading.crm_current_stage != null && (
          <div>
            <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
              Declared by the field employee
            </span>
            <Line label="stage">
              {reading.crm_current_stage_label ? (
                <span className="inline-flex items-center gap-1.5">
                  {reading.crm_current_stage_label}
                  {reading.crm_current_stage_redundant && (
                    <Badge word="near">retired in the CRM</Badge>
                  )}
                </span>
              ) : (
                <span className="text-muted-foreground">
                  {`id ${reading.crm_current_stage} — the CRM has no row for it`}
                </span>
              )}
            </Line>
          </div>
        )}

        {/* The declaration and the photograph disagreeing is worth saying out
            loud. Neither is proof: the declaration may predate the visit, and
            one photograph need not show every storey. */}
        {reading.crm_current_stage_floors != null && visible != null
          && reading.crm_current_stage_floors !== visible && (
          <Notice tone="warn">
            The field employee declared {reading.crm_current_stage_floors}{" "}
            {plural(reading.crm_current_stage_floors)} and this photograph shows {visible}.
            The declaration may predate the visit, and one photograph need not show every
            storey — but the two do not agree.
          </Notice>
        )}

        {reading.crm_current_stage_redundant && (
          <Notice tone="warn">
            That stage has been retired in the CRM’s own table
            (<code>stages_construction_tbl.status = 1</code>), so it is an answer nobody can
            choose any more. The four retired rows are the ones that name an actual
            construction stage; every stage still on offer is really a floor count.
          </Notice>
        )}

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

        {/* What the project still needs, beside what the photographs show it has
            built. The requirement comes from the IHB project creation; the
            milestone comes from the reading. See app/core/tmt.py. */}
        <TmtPanel tmt={reading.tmt} />

        {/* Which site this is, in one line. Enough to go and check it. */}
        <div className="flex flex-wrap gap-1.5">
          {reading.dealer_id && (
            <Chip label="dealer">
              <DealerName id={reading.dealer_id} name={reading.dealer_name} />
            </Chip>
          )}
          {reading.visit_date && <Chip label="uploaded">{reading.visit_date}</Chip>}
          {reading.project_id && (
            <Chip label="CRM project">
              <ProjectName id={reading.project_id} dealerId={reading.dealer_id} />
            </Chip>
          )}
        </div>
      </div>
    </div>
  );
}
