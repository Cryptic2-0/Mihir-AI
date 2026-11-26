/**
 * What a visit looks like, wherever the history page draws one: the stage words, the
 * photograph at row height, the tile wall, and the window one visit opens in.
 *
 * Split out of `HistoryPage` when the page grew a preview of the wall and a "See all"
 * popup holding the full one -- both draw the same tiles, and a copy in each would
 * drift the first time somebody reworded a stage.
 */
import EvidenceImage from "./EvidenceImage.jsx";
import { DealerName, UserName } from "./Subject.jsx";
import { Badge, Eyebrow, GhostButton, ImageFrame, Modal, Notice, Spinner } from "./ui.jsx";
import { EMPTY, dayOnly, filedAt, shortDate } from "../lib/format.js";

/**
 * Where a photograph got to, in one word and one sentence.
 *
 * The server decides which of the seven a row is (`VisitRow.stage`); this is
 * only the wording and the weight. `not_examined` is the commonest value on any
 * real history and takes the muted badge deliberately: it is not a pass, and it
 * must not be drawn like one — but it is not a fault either, so it must not take
 * a red.
 */
export const STAGE_WORD = {
  finished: "Floor reading",
  flagged: "Flagged",
  refused: "Turned away",
  in_hand: "In the pipeline",
  examined: "Looked at",
  not_examined: "Not looked at",
  no_photo: "No photo",
};
export const STAGE_TONE = {
  finished: "indexed",
  flagged: "flagged",
  refused: "near",
  in_hand: "near",
  examined: "clear",
  not_examined: "none",
  no_photo: "none",
};

/** One visit's photograph at row height, or a dash. Same bargain as Turned away's. */
export function Thumb({ row, height = 32 }) {
  if (!row.source_url) return <span className="text-muted-foreground">{EMPTY}</span>;
  return (
    <EvidenceImage
      src={row.source_url}
      alt=""
      loading="lazy"
      style={{ height: `${height}px` }}
      className="w-auto max-w-20 rounded-lg border border-border bg-subtle object-cover"
    />
  );
}

/**
 * The same visits as tiles: the photograph first, where it got to over it.
 *
 * A different question from the table's. The table is for finding a visit --
 * sorted, every field on it. This is for reading a person's filing as
 * photographs: fifty selfies at once is how you see that somebody has been
 * photographing the same wall all month, and no column of text shows that.
 *
 * @param pad  The wall's own padding: the popup's body already pads, a card does not.
 */
export function VisitGrid({ rows, onOpen, emptyMessage, named, pad = "p-6" }) {
  if (!rows.length) {
    return (
      <div className="px-6 py-7 text-center text-muted-foreground text-[13px]">
        {emptyMessage}
      </div>
    );
  }
  return (
    <div
      className={`grid gap-3 ${pad}`}
      style={{ gridTemplateColumns: "repeat(auto-fill, minmax(150px, 1fr))" }}
    >
      {rows.map((row) => (
        <button
          key={row.dh_id || `${row.visit_date}-${row.dealer_id}`}
          type="button"
          onClick={() => onOpen(row)}
          className="group flex flex-col gap-1.5 p-0 rounded-2xl border border-border bg-card
            overflow-hidden text-left cursor-pointer transition-colors
            hover:border-primary/50 focus-visible:outline-none focus-visible:border-ring
            focus-visible:ring-[3px] focus-visible:ring-ring/40"
        >
          <div className="relative w-full aspect-4/3 bg-subtle overflow-hidden">
            {row.source_url ? (
              <EvidenceImage
                src={row.source_url}
                alt=""
                loading="lazy"
                className="w-full h-full object-cover"
              />
            ) : (
              <span className="absolute inset-0 grid place-items-center text-[11px] text-muted-foreground">
                no photo
              </span>
            )}
            <span className="absolute top-1.5 left-1.5">
              <Badge word={STAGE_TONE[row.stage] || "none"}>
                {STAGE_WORD[row.stage] || "Not known"}
              </Badge>
            </span>
          </div>
          {/* The date leads, and the second line is WHY the badge says what it
              says. The dealer's name is dropped when the rail already names one
              -- twelve tiles all captioned with the dealer whose row is
              highlighted beside them is twelve repetitions of one fact. */}
          <span className="px-2 pb-2 flex flex-col gap-px min-w-0">
            <span className="font-mono text-[11px] text-foreground/85 truncate">
              {dayOnly(row.visit_date) || shortDate(row.entry_timestamp) || EMPTY}
            </span>
            <span className="text-[10px] text-muted-foreground truncate">
              {named
                ? row.stage_detail || STAGE_WORD[row.stage] || ""
                : row.dealer_name || (row.dealer_id ? "unnamed dealer" : "no dealer")}
            </span>
          </span>
        </button>
      ))}
    </div>
  );
}

/** One `label: value` line, drawn only when there is a value. */
function Line({ label, children }) {
  if (children === null || children === undefined || children === "") return null;
  return (
    <div className="flex items-baseline justify-between gap-3 py-1 border-b border-divider last:border-0">
      <span className="text-[11px] text-muted-foreground">{label}</span>
      <span className="font-mono text-[11px] text-foreground/85 text-right break-all">
        {children}
      </span>
    </div>
  );
}

/**
 * One visit, opened: the photograph, where it got to, and the visit's own facts.
 *
 * **"View in workflow" is offered only when we hold a corpus id for it.** Most
 * visits on a real history have never been through the pipeline, and a button
 * that opened an empty workflow would suggest the photograph had been somewhere
 * it has not.
 */
export function VisitDetail({ row, onClose, onPrev, onNext, loading, onNavigate }) {
  if (!row && loading) {
    return (
      <Modal open onClose={onClose} maxWidth="820px" title="Loading…">
        <div className="py-16 grid place-items-center gap-3 text-muted-foreground">
          <Spinner className="w-5 h-5" />
          <span className="text-xs">Fetching the next page.</span>
        </div>
      </Modal>
    );
  }
  if (!row) return null;

  return (
    <Modal
      open
      onClose={onClose}
      onPrev={onPrev}
      onNext={onNext}
      maxWidth="820px"
      title={
        <span className="flex items-center gap-3 min-w-0 flex-wrap">
          {/* `Badge` falls back to its TONE word when given no children, so an
              unknown stage used to draw a pill reading "NONE" -- which looks
              like a finding and is not one. Named instead. */}
          <Badge word={STAGE_TONE[row.stage] || "none"}>
            {STAGE_WORD[row.stage] || "Not known"}
          </Badge>
          <span className="font-mono text-xs text-muted-foreground truncate">
            {dayOnly(row.visit_date) || EMPTY}
            {row.dealer_name ? ` · ${row.dealer_name}` : ""}
          </span>
        </span>
      }
      aside={
        onNavigate ? (
          <span className="flex items-center gap-2 flex-wrap">
            {/* How far the SITE has got, which is a question about the dealer
                rather than about this photograph -- so it is offered whenever
                there is a dealer, including on a visit nothing has read. The
                readings there may be from other visits to the same account,
                which is the point of asking. */}
            {row.dealer_id && (
              <GhostButton
                size="sm"
                title="Floor readings for this dealer's sites"
                onClick={() =>
                  // The IHB in the link itself, so Back and a reload keep it.
                  onNavigate("stage", { filters: { dealer_id: String(row.dealer_id) } })
                }
              >
                Stage detection →
              </GhostButton>
            )}
            {/* This photograph through the four gates. Only when we hold a
                corpus id: without one the workflow screen has nothing to show,
                and a button that opens an empty screen suggests the photograph
                went somewhere it did not. */}
            {row.image_id && (
              <GhostButton
                size="sm"
                title="Follow this photograph through the whole pipeline"
                onClick={() =>
                  onNavigate("workflow", {
                    subject: {
                      image_id: row.image_id,
                      source_url: row.source_url || "",
                      comparison_ids: row.comparison_id ? [row.comparison_id] : [],
                      label: row.dealer_name || "this photo",
                    },
                  })
                }
              >
                Workflow →
              </GhostButton>
            )}
          </span>
        ) : null
      }
    >
      <div className="grid grid-cols-1 sm:grid-cols-[minmax(200px,300px)_minmax(0,1fr)] gap-5">
        <div className="flex flex-col gap-2 min-w-0">
          <ImageFrame src={row.source_url || ""} alt="" maxHeight="360px" />
          {row.source_url ? (
            <a
              href={row.source_url}
              target="_blank"
              rel="noreferrer"
              className="font-mono text-[10px] text-primary hover:underline break-all"
            >
              {row.source_url}
            </a>
          ) : (
            <span className="text-[11px] text-muted-foreground">
              This visit was filed without a selfie link, so there is no photograph to show.
            </span>
          )}
        </div>

        <div className="flex flex-col gap-4 min-w-0">
          <div className="flex flex-col gap-1">
            <Eyebrow>What happened to it</Eyebrow>
            <span className="text-xs text-foreground/85 leading-relaxed">
              {row.stage_detail || (
                <em className="text-muted-foreground">
                  The API did not report where this photograph got to. An older build answers
                  this screen without those fields — restart it and the row will say.
                </em>
              )}
            </span>
            {row.stage === "not_examined" && (
              <span className="text-[11px] text-muted-foreground">
                Nothing is wrong with it — this service simply has not read it. It is not a
                pass.
              </span>
            )}
            {row.last_error && <Notice tone="bad">{row.last_error}</Notice>}
          </div>

          <div>
            <Eyebrow>What we hold</Eyebrow>
            {/* The raw gate name, for somebody who works with the funnel. Absent
                on a photograph read before `image_pipeline` existed, which is
                why `stage` above is derived from three tables and not this. */}
            <Line label="pipeline state">{row.state}</Line>
            <Line label="front door">{row.verdict}</Line>
            <Line label="asked for again">
              {row.reupload_required === null || row.reupload_required === undefined
                ? null
                : row.reupload_required
                  ? "yes"
                  : "no"}
            </Line>
            <Line label="comparison">{row.fraud}</Line>
            <Line label="corpus id">{row.image_id}</Line>
          </div>

          <div>
            <Eyebrow>The visit</Eyebrow>
            <Line label="visit date">{row.visit_date}</Line>
            <Line label="filed at">{filedAt(row.entry_timestamp, row.visit_date)}</Line>
            <Line label="dealer">
              {row.dealer_id ? (
                <DealerName id={row.dealer_id} name={row.dealer_name} />
              ) : null}
            </Line>
            <Line label="logged by">
              {row.post_user ? (
                <UserName id={row.post_user} name={row.user_label} />
              ) : null}
            </Line>
            <Line label="fix">
              {row.latitude != null && row.longitude != null
                ? `${row.latitude.toFixed(5)}, ${row.longitude.toFixed(5)}`
                : null}
            </Line>
            <Line label="CRM row">{row.dh_id}</Line>
          </div>
        </div>
      </div>
    </Modal>
  );
}
