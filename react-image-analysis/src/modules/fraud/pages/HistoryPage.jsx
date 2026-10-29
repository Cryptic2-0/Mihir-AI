import EvidenceImage from "../components/EvidenceImage.jsx";
/**
 * One person's or one dealer's filing history.
 *
 * Every other screen in this section asks "what is in this photograph". This
 * one asks "what has this field employee been filing" -- the same records read
 * along the other axis.
 *
 * **The card states what it has NOT looked at.** A field employee with 3,364
 * visits whose photographs this service has examined eighteen of is the normal
 * case: ingestion has covered a few thousand images against 3.3 million CRM
 * rows. "9 turned away, 0 flagged" beside a name, on its own, reads as a clean
 * record when it means an unexamined one -- and somebody would make a judgement
 * about a person on it. So the ratio is stated in words, beside the counts.
 *
 * **Three things on this screen cannot be worked out from the visits on it.**
 * The rail of counterparts, the month strip, and the counts on both, all
 * describe the subject's WHOLE filing -- and the list below them is fifty rows
 * out of three thousand. They come from `/history/{kind}/{id}/breakdown`, a
 * second read under the same indexed subject column, and a rail derived in the
 * browser from the loaded page would draw whoever happened to be filed against
 * most recently and call it the top of the list.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useDropMissingOpen } from "../lib/useOpenParam.js";
import { useSearchWriter } from "../lib/searchWriter.js";
import { useListLoad } from "../lib/listLoad.js";
import { useDelayed } from "../lib/useDelayed.js";
import { ScreenSkeleton } from "../components/Skeleton.jsx";
import FraudEmployees from "../components/FraudEmployees.jsx";

import DataTable, { nextSort } from "../components/DataTable.jsx";
import { DealerName, ProjectName, UserName } from "../components/Subject.jsx";
import {
  Badge,
  Eyebrow,
  GhostButton,
  ImageFrame,
  Modal,
  Notice,
  PageState,
  Pager,
  SearchInput,
  Section,
  Segmented,
  Spinner,
  fieldClass,
} from "../components/ui.jsx";
import {
  findDealersForHistory,
  findFieldUsers,
  getHistory,
  getHistoryBreakdown,
} from "../api.js";
import { EMPTY, count, dayOnly, shortDate } from "../lib/format.js";

const PAGE = 50;
/** How many counterparts the rail asks for. One screenful, plus the tail line. */
const RAIL = 14;

/**
 * Where a photograph got to, in one word and one sentence.
 *
 * The server decides which of the seven a row is (`VisitRow.stage`); this is
 * only the wording and the weight. `not_examined` is the commonest value on any
 * real history and takes the muted badge deliberately: it is not a pass, and it
 * must not be drawn like one — but it is not a fault either, so it must not take
 * a red.
 */
const STAGE_WORD = {
  finished: "Floor reading",
  flagged: "Flagged",
  refused: "Turned away",
  in_hand: "In the pipeline",
  examined: "Looked at",
  not_examined: "Not looked at",
  no_photo: "No photo",
};
const STAGE_TONE = {
  finished: "indexed",
  flagged: "flagged",
  refused: "near",
  in_hand: "near",
  examined: "clear",
  not_examined: "none",
  no_photo: "none",
};

/** Initials for the avatar. Two letters at most, and never empty. */
function initials(label) {
  const parts = String(label || "").trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return "?";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}

/** `2025-06` as `Jun 2025`, and the short form the month strip's axis uses. */
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
  "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
function monthWord(stamp, long = false) {
  const [year, month] = String(stamp || "").split("-");
  const name = MONTHS[Number(month) - 1];
  if (!name) return stamp || EMPTY;
  return long ? `${name} ${year}` : name;
}

/**
 * Who the subject is, the window they file in, and the three counts.
 *
 * One band rather than a card: the rail and the list under it are what somebody
 * came to read, and a five-stat card above them pushed both below the fold.
 * The ratio moved into `CoverageLine` directly beneath, which is the one thing
 * here that may not be dropped for space — see the file's own docstring.
 */
function SubjectBar({ subject, coverage, kind, counterparts, children }) {
  const label = subject?.label || "—";
  const known = coverage?.known !== false;
  const visits = coverage?.visits ?? subject?.visits ?? 0;
  const flagged = coverage?.flagged ?? 0;

  const window = subject?.first_visit && subject?.last_visit
    ? `${shortDate(subject.first_visit)} – ${shortDate(subject.last_visit)}`
    : "";
  const facts = [
    kind === "user" ? "field employee" : "dealer",
    counterparts
      ? `${count(counterparts)} ${kind === "user"
        ? `dealer${counterparts === 1 ? "" : "s"}`
        : `filer${counterparts === 1 ? "" : "s"}`}`
      : "",
    window,
  ].filter(Boolean);

  return (
    <div className="bg-card border border-divider rounded-2xl shadow-sm px-5 py-4
      flex items-center gap-5 flex-wrap">
      <span className="flex items-center gap-3 min-w-0">
        <span
          className="shrink-0 w-11 h-11 rounded-full bg-primary/10 text-primary
            flex items-center justify-center text-sm font-semibold"
          aria-hidden="true"
        >
          {initials(label)}
        </span>
        <span className="flex flex-col min-w-0">
          <span className="flex items-center gap-2 flex-wrap min-w-0">
            <h2 className="m-0 text-base font-semibold text-foreground truncate">{label}</h2>
            {kind === "user" && subject?.active === true && <Badge word="clear">active</Badge>}
            {kind === "user" && subject?.active === false && (
              <span className="text-[11px] text-muted-foreground">no longer active</span>
            )}
          </span>
          <span className="text-[11px] text-muted-foreground truncate">
            {facts.join(" · ")}
          </span>
        </span>
      </span>

      {children}

      {/* Three, not five. `Examined here` and `Verdicts` say the same thing as
          the sentence below and cost this row its shape; the sentence keeps
          them, in words, where they cannot be read as a score. */}
      <span className="ml-auto flex gap-7 flex-wrap">
        <Figure label="Visits filed" value={count(visits)} />
        <Figure
          label="Turned away"
          value={known ? count(coverage?.refused ?? 0) : EMPTY}
        />
        <Figure
          label="Flagged"
          value={known ? count(flagged) : EMPTY}
          danger={known && flagged > 0}
        />
      </span>
    </div>
  );
}

/** One of the three counts. Mono, because they are read against each other. */
function Figure({ label, value, danger }) {
  return (
    <span className="flex flex-col">
      <span
        className={`font-mono text-xl font-semibold leading-tight tabular-nums ${
          danger ? "text-destructive" : "text-foreground"
        }`}
      >
        {value}
      </span>
      <span className={`text-[11px] ${danger ? "text-destructive" : "text-muted-foreground"}`}>
        {label}
      </span>
    </span>
  );
}

/**
 * How much of this subject's filing has been examined here, in words.
 *
 * **This is the sentence the screen exists for** and it is why the counts above
 * are not a verdict on a person. Kept to one line so it cannot be cut for space
 * — the moment it goes, "0 flagged" beside a name means something it does not.
 */
function CoverageLine({ coverage, kind }) {
  const known = coverage?.known !== false;
  const visits = coverage?.visits ?? 0;
  const examined = coverage?.examined ?? 0;
  const share = visits > 0 ? (examined / visits) * 100 : 0;

  let body;
  if (!known) {
    body = (
      <>
        The record database could not be read, so what this service has examined is{" "}
        <strong>not known</strong> — the counts above are unavailable rather than zero.
      </>
    );
  } else if (visits === 0) {
    body = "No visits are filed at or after the date floor, so there is nothing to examine.";
  } else if (examined === 0) {
    body = (
      <>
        <strong>None examined.</strong> {count(visits)} visits are filed and this service
        has not read a photograph from any of them, so it has nothing to say about this{" "}
        {kind === "user" ? "person" : "dealer"} either way.
      </>
    );
  } else if (examined > visits) {
    /* A ratio that would read "22 of 1". It happened -- the counts were of table
       ROWS and of photographs another account owned -- and it must not be
       renderable even if the arithmetic goes wrong again, so an examined count
       above the denominator is stated as two separate facts, not as a fraction. */
    body = (
      <>
        <strong>{count(examined)} photographs</strong> have been examined here, and the CRM
        lists {count(visits)} visit{visits === 1 ? "" : "s"} in the window this service
        reads — so some of what was examined belongs to visits outside it.
      </>
    );
  } else {
    body = (
      <>
        <strong>{count(examined)} of {count(visits)}</strong> photographs have been examined
        here — {share < 1 ? "under 1" : share.toFixed(share < 10 ? 1 : 0)}% of what is filed.
        The counts above describe those {count(examined)} and nothing else, so an empty flag
        column is not a clean record.
      </>
    );
  }

  return (
    <div className="px-4 py-2.5 rounded-2xl border border-divider bg-subtle
      text-xs text-foreground/85 leading-relaxed">
      {body}
    </div>
  );
}

/** One visit's photograph at row height, or a dash. Same bargain as Turned away's. */
function Thumb({ row, height = 32 }) {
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
 */
function VisitGrid({ rows, onOpen, emptyMessage, named }) {
  if (!rows.length) {
    return (
      <div className="px-6 py-7 text-center text-muted-foreground text-[13px]">
        {emptyMessage}
      </div>
    );
  }
  return (
    <div
      className="grid gap-3 p-6"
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
function VisitDetail({ row, onClose, onPrev, onNext, loading, onNavigate }) {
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
            <Line label="filed at">{shortDate(row.entry_timestamp)}</Line>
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

/**
 * The counterparts this subject deals with, largest first, with what we found.
 *
 * The OTHER axis of whichever subject is open: the dealers a field employee
 * files against, or the people who file against a dealer. One list either way,
 * because the question is the same one — is this filing spread across an area,
 * or concentrated on a handful of accounts.
 *
 * **The sort is not cosmetic.** A rail of 1,034 dealers cut to fourteen by visit
 * count can hold every finding off screen — measured on a real employee: the
 * fourteen busiest dealers carried none of his 36 examined photographs. So the
 * order is a control, and it is served by the API rather than by re-sorting the
 * page that came back.
 */
function CounterpartRail({
  data, loading, kind, chosenId, onChoose, filter, onFilter, sort, onSort, allVisits,
}) {
  const rows = data?.counterparts || [];
  const needle = String(filter || "").trim().toLowerCase();
  // Typed text narrows what came back rather than asking again: the rail is a
  // page of fourteen out of a thousand, so this is a filter ON THE PAGE and it
  // says so below when it empties.
  const shown = needle
    ? rows.filter(
      (one) => String(one.label || "").toLowerCase().includes(needle)
        || String(one.id).startsWith(needle),
    )
    : rows;
  const most = rows.reduce((top, one) => Math.max(top, one.visits || 0), 0) || 1;
  const noun = kind === "user" ? "dealer" : "filer";

  return (
    <div className="w-full lg:w-[19rem] lg:shrink-0 bg-card border border-divider
      rounded-2xl shadow-sm flex flex-col min-w-0 max-h-[70vh]">
      <div className="px-4 py-3.5 border-b border-divider flex flex-col gap-2.5">
        <SearchInput
          value={filter}
          onChange={onFilter}
          placeholder={kind === "user" ? "find a dealer" : "find a field employee"}
          className="w-full"
        />
        <div className="flex items-center justify-between gap-2">
          <Eyebrow>
            {data
              ? `${count(data.counterpart_total || 0)} ${noun}${
                data.counterpart_total === 1 ? "" : "s"}`
              : `${noun}s`}
          </Eyebrow>
        </div>
        {/* Three orders, because the default one hides the findings. */}
        <Segmented
          className="w-full"
          value={sort}
          onChange={onSort}
          options={[
            { value: "visits", label: "Most visits" },
            { value: "examined", label: "Most read" },
            { value: "flagged", label: "Most flagged" },
          ]}
        />
      </div>

      <div className="flex-1 min-h-0 overflow-y-auto scroll-thin p-2 flex flex-col gap-0.5">
        <RailRow
          active={!chosenId}
          onClick={() => onChoose(null)}
          label={kind === "user" ? "All dealers" : "Everybody"}
          value={count(allVisits || data?.visits || 0)}
        />
        {shown.map((one) => (
          <RailRow
            key={one.id}
            active={String(chosenId) === String(one.id)}
            onClick={() => onChoose(one)}
            label={one.label || `${noun} ${one.id}`}
            value={count(one.visits)}
            share={(one.visits || 0) / most}
            note={<Findings row={one} known={data?.known !== false} />}
          />
        ))}
        {!loading && !shown.length && (
          <span className="px-3 py-3 text-[11px] text-muted-foreground">
            {needle
              ? `Nothing on this page of ${noun}s matches “${filter.trim()}”.`
                + ` It is the ${count(rows.length)} shown, not all`
                + ` ${count(data?.counterpart_total || 0)}.`
              : `No ${noun} has been filed against in this window.`}
          </span>
        )}
        {!needle && data && data.counterpart_total > rows.length && (
          <span className="px-3 py-2.5 text-[11px] text-muted-foreground">
            {count(data.counterpart_total - rows.length)} more {noun}
            {data.counterpart_total - rows.length === 1 ? "" : "s"} ·{" "}
            {count(data.rest_visits || 0)} visits
          </span>
        )}
      </div>
    </div>
  );
}

/** One row of the rail: who, how many, a bar for the proportion, and the findings. */
function RailRow({ active, onClick, label, value, share, note }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-current={active || undefined}
      className={`w-full text-left px-3 py-2.5 rounded-2xl border flex flex-col gap-1.5
        cursor-pointer transition-colors focus-visible:outline-none
        focus-visible:ring-[3px] focus-visible:ring-ring/40 ${
        active
          ? "bg-primary/5 border-primary/25"
          : "bg-transparent border-transparent hover:bg-muted"
      }`}
    >
      <span className="flex items-baseline justify-between gap-2.5 min-w-0">
        <span
          className={`text-[13px] truncate ${
            active ? "font-semibold text-primary" : "font-medium text-foreground/85"
          }`}
        >
          {label}
        </span>
        <span
          className={`font-mono text-[11px] tabular-nums shrink-0 ${
            active ? "font-semibold text-primary" : "text-muted-foreground"
          }`}
        >
          {value}
        </span>
      </span>
      {share !== undefined && (
        <span className="h-1 w-full rounded-full bg-muted overflow-hidden block">
          <span
            className={`block h-full rounded-full ${active ? "bg-primary" : "bg-border"}`}
            style={{ width: `${Math.max(2, Math.round(share * 100))}%` }}
          />
        </span>
      )}
      {note}
    </button>
  );
}

/**
 * What this service found at one counterpart, or that it has looked at nothing.
 *
 * "Nothing turned away" would be a claim, and on a row whose photographs nobody
 * has opened it is a false one. So a row with no reads says so instead, which is
 * the same rule the page's own coverage line follows.
 */
function Findings({ row, known }) {
  if (!known) {
    return <span className="text-[11px] text-muted-foreground">findings not known</span>;
  }
  if (!row.examined) {
    return <span className="text-[11px] text-muted-foreground">none examined</span>;
  }
  const parts = [];
  if (row.refused) parts.push(`${count(row.refused)} turned away`);
  if (row.flagged) parts.push(`${count(row.flagged)} flagged`);
  return (
    <span className={`text-[11px] ${row.flagged ? "text-destructive" : "text-muted-foreground"}`}>
      {parts.length
        ? `${parts.join(" · ")} of ${count(row.examined)} read`
        : `${count(row.examined)} read, nothing found`}
    </span>
  );
}

/**
 * Visits month by month, with the months holding a finding picked out.
 *
 * The one thing on this screen that a page of visits cannot show: a gap. A month
 * the subject filed nothing is drawn as a hairline rather than skipped, because
 * closing the gap up would show steady filing across a break — and the server
 * sends the empty months for exactly that reason.
 *
 * **A month is a filter, not a decoration.** Clicking one narrows the list below
 * to it, which is the whole use of noticing a spike.
 *
 * The hovered month is read out in the header rather than in a floating panel.
 * Sixteen tooltips is sixteen listeners and sixteen chances to point at the
 * wrong bar after a scroll; one line that changes says the same thing and always
 * sits in the same place, which is easier to read along a row of bars anyway.
 */
function MonthStrip({ months, known, chosen, onChoose, whose }) {
  const [over, setOver] = useState(null);
  if (!months?.length) return null;

  const most = months.reduce((top, one) => Math.max(top, one.visits || 0), 0) || 1;
  const found = months.filter((one) => one.refused || one.flagged).length;
  const empty = months.filter((one) => !one.visits).length;
  const read = months.find((one) => one.month === over);

  // Every third label at a squeeze, so a two-year window does not overprint. The
  // bars stay one per month either way — it is the axis that thins, not the data.
  const every = months.length > 18 ? 3 : 1;

  return (
    <div className="bg-card border border-border/80 rounded-2xl shadow-xs px-5 pt-4 pb-3">
      <div className="flex items-baseline justify-between gap-4 flex-wrap mb-3">
        <span className="text-[13px] font-semibold text-foreground truncate">
          {whose ? `Visits to ${whose}, month by month` : "Visits month by month"}
        </span>
        <span className="text-[11px] text-muted-foreground min-w-0 truncate">
          {read ? (
            <>
              <strong className="text-foreground">{monthWord(read.month, true)}</strong>
              {" — "}
              {read.visits
                ? `${count(read.visits)} visit${read.visits === 1 ? "" : "s"}`
                : "nothing filed"}
              {known && read.examined ? `, ${count(read.examined)} read` : ""}
              {read.refused ? `, ${count(read.refused)} turned away` : ""}
              {read.flagged ? (
                <span className="text-destructive">, {count(read.flagged)} flagged</span>
              ) : null}
            </>
          ) : (
            <span className="inline-flex items-center gap-1.5">
              <span className="w-2 h-2 rounded-xs bg-primary inline-block" aria-hidden="true" />
              {known
                ? `${count(found)} month${found === 1 ? "" : "s"} holding a turned-away`
                  + " or flagged visit"
                : "findings not known"}
              {empty > 0
                ? ` · ${count(empty)} month${empty === 1 ? "" : "s"} with no filing`
                : ""}
            </span>
          )}
        </span>
      </div>

      <div className="flex items-end gap-1.5 h-20" onMouseLeave={() => setOver(null)}>
        {months.map((one) => {
          const marked = known && (one.refused || one.flagged);
          const here = chosen === one.month;
          const height = one.visits ? Math.max(6, Math.round((one.visits / most) * 100)) : 0;
          return (
            <button
              key={one.month}
              type="button"
              aria-pressed={here}
              aria-label={`${monthWord(one.month, true)}, ${
                one.visits ? `${count(one.visits)} visit${one.visits === 1 ? "" : "s"}`
                  : "nothing filed"}`}
              onMouseEnter={() => setOver(one.month)}
              onFocus={() => setOver(one.month)}
              onClick={() => onChoose(here ? null : one.month)}
              style={{ flex: "1 1 0" }}
              className="min-w-0 h-20 flex items-end p-0 bg-transparent border-0 cursor-pointer
                focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring/40
                rounded-xs"
            >
              {one.visits ? (
                <span
                  className={`block w-full rounded-t-xs transition-colors ${
                    here || over === one.month
                      ? "bg-primary"
                      : marked ? "bg-primary/70" : "bg-border"
                  }`}
                  style={{ height: `${height}%` }}
                />
              ) : (
                /* Not a zero-height bar: a month with no filing has to be visible
                   as a month, or the gap reads as a narrower chart. */
                <span className="block w-full h-px bg-divider" />
              )}
            </button>
          );
        })}
      </div>

      <div className="flex gap-1.5 mt-2 pt-2 border-t border-divider">
        {months.map((one, at) => (
          <span
            key={one.month}
            style={{ flex: "1 1 0" }}
            className={`min-w-0 text-center font-mono text-[10px] tracking-tight overflow-hidden ${
              chosen === one.month ? "text-primary font-semibold" : "text-muted-foreground"
            }`}
          >
            {at % every === 0 || chosen === one.month ? monthWord(one.month) : ""}
          </span>
        ))}
      </div>
    </div>
  );
}

/** The first and last day of `YYYY-MM`, as the date window the API takes. */
function monthWindow(stamp) {
  const [year, month] = String(stamp).split("-").map(Number);
  const last = new Date(Date.UTC(year, month, 0)).getUTCDate();
  return { from: `${stamp}-01`, to: `${stamp}-${String(last).padStart(2, "0")}` };
}

const NO_FILTERS = {
  q: "", photo: "", examined: "all", outcome: "all",
  counterpart: "", month: "", dateFrom: "", dateTo: "",
};

export default function HistoryPage({ baseUrl, live, revision, onNavigate, subject: asked }) {
  // `user` is a field employee, `dealer` an account. One box, two subjects --
  // the searches differ and the history does not.
  // The search box's kind; with somebody open, theirs -- read off the URL in
  // the same render, so an IHB link never asks for employee 0 first.
  const [searchKind, setKind] = useState("user");
  const kind = asked?.id ? (asked.kind === "dealer" ? "dealer" : "user") : searchKind;
  const [term, setTerm] = useState("");
  const [options, setOptions] = useState([]);
  const [searching, setSearching] = useState(false);
  // `ours` searches who this service has seen -- instant, from its own copy of
  // the CRM. `crm` is the whole CRM, asked for by the button under the results,
  // and slow as it always was. Typing again goes back to `ours`.
  const [scope, setScope] = useState("ours");
  useEffect(() => setScope("ours"), [term, kind]);
  // Who is open comes from the URL (`/history/user/4666`), so Back, a reload and
  // a shared link all land on them. Picking somebody navigates; it never sets
  // this directly.
  const chosen = useMemo(() => {
    if (!asked?.id) return null;
    return asked.kind === "dealer"
      ? { emp_id: 0, code: String(asked.id) }
      : { emp_id: Number(asked.id), code: "" };
    // Not the label: the bar names them from the answer, and a label that came
    // and went with the navigation state re-read the whole history.
  }, [asked?.kind, asked?.id]);
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const timer = useRef(null);
  // The visit-list filters. Held apart from `chosen` so switching subject keeps
  // nothing: a location typed for one person means nothing for the next.
  const [narrow, setNarrow] = useState(NO_FILTERS);
  // The page and the open visit, in the URL (`?offset=50&visit=<dh_id>`) so Back
  // reopens them. Replaced, never pushed: paging and stepping through visits are
  // one place on the screen. One writer for both, because a handler often moves
  // both at once and two separate writes in one click would lose the first.
  const [params] = useSearchParams();
  const write = useSearchWriter();
  const writeQuery = useCallback((patch) => write((query) => {
    for (const [key, value] of Object.entries(patch)) {
      if (value === null || value === undefined || value === "" || value === 0) query.delete(key);
      else query.set(key, String(value));
    }
  }, { replace: true }), [write]);
  const offset = Math.max(Number(params.get("offset")) || 0, 0);
  const setOffset = useCallback((next) => writeQuery({ offset: next }), [writeQuery]);
  // Which page `data.visits` actually holds. Not the same as `offset`, which
  // changes the moment somebody pages: the two differ for as long as a fetch is
  // out, and that gap tells a pending page turn whether its rows landed.
  const [loadedOffset, setLoadedOffset] = useState(0);
  // What the visits on screen were loaded for: the person, the page and the
  // filters. Back from one person to another shows the last one's visits for a
  // render, and they must not count as this person's.
  const [loadedKey, setLoadedKey] = useState("");
  // A step that ran off the end of the page: which page it waits for, and which
  // end of it to open when it arrives.
  const [stepTo, setStepTo] = useState(null);
  const [sort, setSort] = useState({ key: null, dir: "desc" });
  // The rail: its own fetch, its own order, and a box that filters what came
  // back. Separate state from the list's, because the rail describes the whole
  // history and does not move when the list is narrowed -- a rail that
  // reshuffled under the click that narrowed it would be unusable.
  const [breakdown, setBreakdown] = useState(null);
  const [railing, setRailing] = useState(false);
  const [railSort, setRailSort] = useState("visits");
  const [railFilter, setRailFilter] = useState("");
  // The open visit, by `dh_id` rather than by the object: a re-read behind the
  // overlay must reopen the fresh row, not pin the stale one.
  const visitParam = params.get("visit") || "";
  const openId = visitParam === "" ? null : Number.isNaN(Number(visitParam)) ? visitParam : Number(visitParam);
  const setOpenId = useCallback((id) => writeQuery({ visit: id ?? "" }), [writeQuery]);
  // The same id, written synchronously. `openId` is only visible to the next
  // render, so two arrow presses inside one frame -- what holding the key down
  // does -- both read the index of the row BEFORE either, and the second is
  // silently lost. Every open goes through `openRow`.
  const openIdRef = useRef(null);
  const openRow = useCallback((id) => {
    openIdRef.current = id;
    setOpenId(id);
  }, []);
  // Seeded from the URL too: a row reopened by Back or a link is where the next
  // arrow press steps from, not row 0.
  useEffect(() => {
    openIdRef.current = openId;
  }, [openId]);
  // Wall or table. Its own localStorage key, not Verdict's or Turned away's:
  // the three screens are read differently and a person may want one of each.
  const [view, setView] = useState(
    () => window.localStorage.getItem("vv.historyView") || "grid",
  );
  useEffect(() => window.localStorage.setItem("vv.historyView", view), [view]);

  // Search as you type, but not on every keystroke: each one is a query against
  // somebody else's production database.
  useEffect(() => {
    if (!live) return undefined;
    const text = term.trim();
    if (text.length < 2) {
      setOptions([]);
      return undefined;
    }
    const controller = new AbortController();
    clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      setSearching(true);
      const ask = kind === "user" ? findFieldUsers : findDealersForHistory;
      ask(baseUrl, text, 25, controller.signal, scope)
        .then((body) => {
          setOptions(body.users || []);
          setError("");
        })
        .catch((exc) => {
          if (exc.name !== "AbortError") setError(exc.message);
        })
        .finally(() => {
          if (!controller.signal.aborted) setSearching(false);
        });
    }, 350);
    return () => {
      clearTimeout(timer.current);
      controller.abort();
    };
  }, [baseUrl, live, term, kind, scope]);

  /** The id the API takes: a dealer's number is in `code`, an employee's is `emp_id`. */
  const idOf = useCallback(
    (option) => (kind === "user" ? option?.emp_id : option?.code || option?.emp_id),
    [kind],
  );

  // Choosing somebody sets the subject; the fetch is an effect on it and the
  // offset, so paging and a re-read go through one path rather than three
  // handlers that each have to remember to keep `loadedOffset` honest.
  //
  // A new entry in the browser's history, so Back returns to whoever was open
  // before. What belonged to the last person is cleared when the URL's person
  // changes -- see the effect on `subjectKey` below.
  const choose = useCallback((option) => {
    setOptions([]);
    setTerm("");
    onNavigate?.("history", {
      subject: { kind, id: String(idOf(option)), label: option?.label || "" },
    });
  }, [kind, idOf, onNavigate]);

  const listKey = `${kind}:${chosen ? idOf(chosen) : ""}|${offset}|${JSON.stringify(narrow)}`;
  const load = useCallback(
    (signal) => {
      if (!live || !chosen) return;
      setLoading(true);
      setError("");
      getHistory(
        baseUrl,
        kind,
        idOf(chosen),
        {
          limit: PAGE,
          offset,
          q: narrow.q.trim() || undefined,
          counterpart: narrow.counterpart || undefined,
          // "" is "either", so it must not be sent: `photo=` would be read as
          // false and hide every visit that has one.
          photo: narrow.photo === "" ? undefined : narrow.photo === "yes",
          examined: narrow.examined !== "all" ? narrow.examined : undefined,
          outcome: narrow.outcome !== "all" ? narrow.outcome : undefined,
          date_from: narrow.dateFrom || undefined,
          date_to: narrow.dateTo || undefined,
        },
        signal,
      )
        .then((body) => {
          setData(body);
          setLoadedOffset(offset);
          setLoadedKey(listKey);
        })
        .catch((exc) => {
          if (exc.name !== "AbortError") {
            setError(exc.message);
            setData(null);
          }
        })
        .finally(() => {
          if (!signal?.aborted) setLoading(false);
        });
    },
    [baseUrl, live, kind, chosen, idOf, offset, narrow],
  );

  // At once when the screen opens; debounced after that, for the typing.
  useListLoad(load, revision);
  // A history being opened with nothing yet on screen: nothing for a fast load,
  // the screen's shape in shimmer for a slow one.
  const slowSubjectLoad = useDelayed(
    loading && !(data?.kind === "dealer" ? data?.dealer : data?.user) && Boolean(chosen),
  );

  // The rail and the month strip. **Not on `narrow`**: they describe the whole
  // history, so a click that narrows the list must not also redraw the thing
  // that was clicked. The one filter they do follow is a window TYPED into the
  // date pickers, because that is a statement about which filing is being
  // looked at at all.
  //
  // A month CLICKED on the strip is not that, and must not reach here: it sets
  // the same two dates, and following them would collapse the strip to the one
  // bar that was just clicked -- with no way back to the shape it was clicked
  // out of. `narrow.month` is how the two are told apart.
  const windowFrom = narrow.month ? "" : narrow.dateFrom;
  const windowTo = narrow.month ? "" : narrow.dateTo;
  useEffect(() => {
    if (!live || !chosen) return undefined;
    const controller = new AbortController();
    setRailing(true);
    getHistoryBreakdown(
      baseUrl,
      kind,
      idOf(chosen),
      {
        limit: RAIL,
        sort: railSort,
        // The strip follows the rail's selection; the rail does not follow its
        // own. The server narrows only `months` by this -- see the route.
        counterpart: narrow.counterpart || undefined,
        date_from: windowFrom || undefined,
        date_to: windowTo || undefined,
      },
      controller.signal,
    )
      .then(setBreakdown)
      .catch((exc) => {
        // A missing rail is not a missing history. The list below is what
        // somebody came for and it has its own error line.
        if (exc.name !== "AbortError") setBreakdown(null);
      })
      .finally(() => {
        if (!controller.signal.aborted) setRailing(false);
      });
    return () => controller.abort();
  }, [
    baseUrl, live, kind, chosen, idOf, railSort, narrow.counterpart,
    windowFrom, windowTo, revision,
  ]);

  /**
   * Change a filter. Always back to the first page and always closing the
   * overlay: row 40 of the old list is not row 40 of the new one, and a filter
   * that left the pager where it was would page somebody into an empty screen.
   */
  const filter = useCallback((patch) => {
    setNarrow((current) => ({ ...current, ...patch }));
    setOffset(0);
    setOpenId(null);
    setStepTo(null);
  }, []);

  /** A month on the strip, as the date window the list takes. */
  const chooseMonth = useCallback((stamp) => {
    if (!stamp) {
      filter({ month: "", dateFrom: "", dateTo: "" });
      return;
    }
    const { from, to } = monthWindow(stamp);
    filter({ month: stamp, dateFrom: from, dateTo: to });
  }, [filter]);

  /** A row on the rail. `null` is "all of them". */
  const chooseCounterpart = useCallback((one) => {
    filter({ counterpart: one ? String(one.id) : "" });
  }, [filter]);

  const filtered =
    Boolean(narrow.q.trim()) || narrow.photo !== "" || narrow.examined !== "all"
    || narrow.outcome !== "all" || Boolean(narrow.counterpart)
    || Boolean(narrow.dateFrom) || Boolean(narrow.dateTo);

  const clearFilters = useCallback(() => {
    setNarrow(NO_FILTERS);
    setOffset(0);
    setOpenId(null);
  }, []);

  // Arrived from a name clicked somewhere else: open on that subject rather
  // than on an empty search box. Keyed on `asked.at`, which `App` stamps on
  // every navigation, so clicking the same name twice reopens it.
  //
  // The person is the URL's now, so this only follows it: the kind, and on a
  // CHANGE of person the things that belonged to the last one -- a location or
  // a date window typed for one person means nothing for the next, and a
  // filter carried across silently makes the new history look shorter than it
  // is. Not on the first render: a page opened by Back keeps its URL's page and
  // open visit.
  const subjectKey = asked?.id ? `${asked.kind}:${asked.id}` : "";
  const shownKey = useRef(subjectKey);
  useEffect(() => {
    if (shownKey.current === subjectKey) return;
    shownKey.current = subjectKey;
    setData(null);
    setBreakdown(null);
    setRailFilter("");
    setNarrow(NO_FILTERS);
    setStepTo(null);
  }, [subjectKey, asked?.id, asked?.kind]);

  /**
   * Switch between field employees and dealers, clearing what belonged to the
   * other one: an employee id is not a dealer number, and showing one under the
   * other's heading would be a lie.
   *
   * A handler and not an effect on `kind`. As an effect it also fired when the
   * subject arriving from another screen set `kind` itself, so a name clicked
   * on a worklist opened the History page and was wiped a frame later.
   */
  const switchKind = useCallback((next) => {
    setKind(next);
    // Back to the search, as its own step in the browser's history.
    if (asked?.id) onNavigate?.("history");
    setData(null);
    setBreakdown(null);
    setOptions([]);
    setTerm("");
    setRailFilter("");
    setNarrow(NO_FILTERS);
  }, [asked?.id, onNavigate]);

  const visits = data?.visits || [];
  const total = data?.total || 0;
  const pages = Math.max(Math.ceil(total / PAGE), 1);
  const page = Math.floor(offset / PAGE);
  const openAt = visits.findIndex((row) => row.dh_id === openId);
  // A visit in the URL that the loaded page does not hold (a stale link) closes.
  useDropMissingOpen(
    visitParam,
    visits.map((row) => String(row.dh_id)),
    Boolean(data) && !loading && loadedKey === listKey && !stepTo,
    setOpenId,
  );

  /**
   * Step one visit, turning the page when the step runs off the end of it.
   *
   * The same stepper Verdict and Turned away carry, for the same reason: a
   * history is 3,364 rows long and a stepper confined to the loaded page would
   * stop every fifty, which is not what "next" means to somebody reading down
   * a person's filing.
   */
  function step(by) {
    const at = visits.findIndex((row) => row.dh_id === openIdRef.current);
    const next = at + by;
    if (next >= 0 && next < visits.length) {
      openRow(visits[next].dh_id);
      return;
    }
    const toPage = page + by;
    if (toPage < 0 || toPage >= pages) return;
    const toOffset = toPage * PAGE;
    setStepTo({ offset: toOffset, edge: by > 0 ? "first" : "last" });
    setOffset(toOffset);
  }

  // The page a step asked for has landed: open the end it was walking towards.
  // Keyed on `loadedOffset`, not `offset` -- `offset` changes when the fetch
  // starts, and resolving on it would open a row of the page being left.
  useEffect(() => {
    if (!stepTo || loadedOffset !== stepTo.offset) return;
    if (!visits.length) {
      setStepTo(null);
      return;
    }
    const at = stepTo.edge === "first" ? 0 : visits.length - 1;
    openRow(visits[at].dh_id);
    setStepTo(null);
  }, [stepTo, loadedOffset, visits, openRow]);

  const columns = useMemo(
    () => [
      // First, because it is the question this screen is scanned for. Drawn here
      // rather than by the table's `badge` kind so the muted `not_examined`
      // tone survives -- the default badge would give it the same weight as a
      // finding.
      ["stage", "badge", "What happened", (row) => (
        <Badge word={STAGE_TONE[row.stage] || "none"}>
          {STAGE_WORD[row.stage] || "Not known"}
        </Badge>
      )],
      ["stage_detail", "text", "Why"],
      ["visit_date", "date", "Visit"],
      ["dealer", "id", "Dealer", (row) => (
        <DealerName id={row.dealer_id} name={row.dealer_name} />
      )],
      ["project", "id", "Project", (row) => (
        <ProjectName dealerId={row.dealer_id} />
      )],
      ["source_url", "id", "Photo", (row) => <Thumb row={row} height={32} />],
    ],
    [],
  );

  // The dealer number and name in one cell, as on Verdict and Turned away: the
  // number is what the row stores and the name is what a person recognises.
  const rows = useMemo(
    () =>
      visits.map((row) => ({
        ...row,
        // The name alone; the number is on the row and the overlay draws it.
        dealer: row.dealer_name || (row.dealer_id ? "unnamed dealer" : EMPTY),
      })),
    [visits],
  );

  // A list emptied BY a filter has to say so. "No visits in this window" under
  // a search box reading a village name is the wrong statement -- it reads as
  // "this person filed nothing", which is a claim about a person.
  const emptyMessage = filtered
    ? "No visits match these filters. Clear them to see the rest of the history."
    : "No visits are filed in this window.";

  if (!live) {
    return <PageState kind="offline" title="Not connected" detail="Nothing to show." />;
  }

  const subject = data?.kind === "dealer" ? data.dealer : data?.user;
  // Which counterpart the list is narrowed to, as the rail knows it -- so the
  // pane can be titled with a NAME rather than with the number the filter sends.
  const onRail = (breakdown?.counterparts || []).find(
    (one) => String(one.id) === String(narrow.counterpart),
  );
  const paneTitle = narrow.counterpart
    ? onRail?.label || `${kind === "user" ? "Dealer" : "Field employee"} ${narrow.counterpart}`
    : kind === "user" ? "Every dealer" : "Everybody who files here";

  /** The pane's subtitle: what is being counted, and under which narrowing. */
  const paneNote = [
    `${count(total)} visit${total === 1 ? "" : "s"}`,
    narrow.month ? monthWord(narrow.month, true)
      : narrow.dateFrom || narrow.dateTo
        ? `${narrow.dateFrom || "the floor"} to ${narrow.dateTo || "now"}`
        : "",
    narrow.outcome === "refused" ? "turned away only"
      : narrow.outcome === "flagged" ? "flagged only" : "",
  ].filter(Boolean).join(" · ");

  return (
    <div className="flex flex-col gap-5">
      {error && <Notice tone="bad">{error}</Notice>}

      {/* The search band, kept whole: it is how a subject is found, and the
          two kinds are not interchangeable. It collapses to one line once
          somebody is chosen -- see the switcher inside `SubjectBar`. */}
      {!chosen && (
        <Section
          title="Whose history"
          subtitle="A field employee is found by id or by name; a dealer by number or by name.
            The list opens with whoever has filed the most."
        >
          <div className="flex flex-col gap-3">
            <div className="flex items-center gap-3 flex-wrap">
              <Segmented
                value={kind}
                onChange={switchKind}
                options={[
                  { value: "user", label: "Field employee" },
                  { value: "dealer", label: "Dealer" },
                ]}
              />
              <SearchInput
                value={term}
                onChange={setTerm}
                placeholder={kind === "user" ? "name or employee id" : "name or dealer number"}
                className="w-60"
              />
              {searching && <Spinner />}
            </div>

            {options.length > 0 && (
              <div className="flex flex-col divide-y divide-divider border-y border-divider">
                {options.map((one) => (
                  <button
                    key={`${one.emp_id}-${one.code || ""}`}
                    type="button"
                    onClick={() => choose(one)}
                    className="py-2.5 px-1 flex items-center justify-between gap-3 text-left
                      hover:bg-muted"
                  >
                    {/* The search result identifies itself by NAME. The id it
                        carries is what the click sends to the API, and typing
                        one into the box above still finds the row -- it simply
                        is not printed back. */}
                    <span className="text-xs font-semibold text-foreground truncate">
                      {one.label}
                    </span>
                    <span className="text-[11px] text-muted-foreground whitespace-nowrap">
                      {scope === "crm"
                  ? one.visits ? `${count(one.visits)} visits` : "no visits in window"
                  : null}
                    </span>
                  </button>
                ))}
              </div>
            )}

            {term.trim().length >= 2 && !searching && options.length === 0 && (
              <span className="text-[11px] text-muted-foreground">
                {scope === "crm"
                  ? `Nothing in the CRM matches “${term.trim()}”.`
                  : `Nobody this service has seen matches “${term.trim()}”.`}
              </span>
            )}

            {term.trim().length >= 2 && !searching && scope === "ours" && (
              <span>
                <GhostButton size="sm" onClick={() => setScope("crm")}>
                  Search the whole CRM
                </GhostButton>
              </span>
            )}
          </div>
        </Section>
      )}

      {/* Head office's upheld rulings, per employee, while nobody is chosen. */}
      {!chosen && <FraudEmployees baseUrl={baseUrl} live={live} revision={revision} />}

      {/* The skeleton only while there is nothing to replace, and only for a
          slow load. Once a subject is on screen, a page turn keeps the list as
          it is until the next page arrives -- the same call Verdict and Turned
          away make, and the CRM panel's. */}
      {slowSubjectLoad && <ScreenSkeleton label="Reading the history" />}

      {subject && (
        <SubjectBar
          subject={subject}
          coverage={data.coverage}
          kind={data.kind}
          counterparts={breakdown?.counterpart_total}
        >
          {/* Switching subject without leaving the screen. One box, because the
              kind is already established by whoever is open -- changing it is
              the "back to the search" button beside it. */}
          <span className="flex items-center gap-2">
            <SearchInput
              value={term}
              onChange={setTerm}
              placeholder={kind === "user" ? "switch — name or id" : "switch — name or number"}
              className="w-56"
            />
            {searching && <Spinner />}
            <GhostButton size="sm" onClick={() => switchKind(kind === "user" ? "dealer" : "user")}>
              {kind === "user" ? "Dealers" : "Field employees"}
            </GhostButton>
          </span>
        </SubjectBar>
      )}

      {/* The switcher's results, under the bar rather than over the page. */}
      {subject && options.length > 0 && (
        <div className="bg-card border border-divider rounded-2xl shadow-sm
          flex flex-col divide-y divide-divider">
          {options.map((one) => (
            <button
              key={`${one.emp_id}-${one.code || ""}`}
              type="button"
              onClick={() => choose(one)}
              className="py-2.5 px-4 flex items-center justify-between gap-3 text-left
                hover:bg-muted"
            >
              <span className="text-xs font-semibold text-foreground truncate">{one.label}</span>
              <span className="text-[11px] text-muted-foreground whitespace-nowrap">
                {scope === "crm"
                  ? one.visits ? `${count(one.visits)} visits` : "no visits in window"
                  : null}
              </span>
            </button>
          ))}
        </div>
      )}

      {subject && <CoverageLine coverage={data.coverage} kind={data.kind} />}

      {!chosen && (
        <PageState
          kind="empty"
          title="Nobody chosen yet"
          detail="Search for a field employee or a dealer above."
        />
      )}

      {subject && (
        <div className="flex gap-5 items-start flex-wrap lg:flex-nowrap">
          <CounterpartRail
            data={breakdown}
            loading={railing}
            kind={data.kind}
            chosenId={narrow.counterpart}
            onChoose={chooseCounterpart}
            filter={railFilter}
            onFilter={setRailFilter}
            sort={railSort}
            onSort={setRailSort}
            allVisits={data.coverage?.visits}
          />

          <div className="flex-1 min-w-0 flex flex-col gap-4">
            <div className="flex items-baseline justify-between gap-4 flex-wrap">
              <span className="flex flex-col min-w-0">
                <h2 className="m-0 text-base font-semibold text-foreground truncate">
                  {paneTitle}
                </h2>
                <span className="text-[11px] text-muted-foreground">{paneNote}</span>
              </span>
              <span className="flex items-center gap-2 flex-wrap">
                <Segmented
                  options={[
                    { value: "grid", label: "Photos" },
                    { value: "list", label: "List" },
                  ]}
                  value={view}
                  onChange={setView}
                />
                {/* Our own findings, which is a different question from
                    `examined` below: this asks what we FOUND, that one asks
                    whether we looked. Either finding implies we looked, and the
                    server enforces that rather than letting the two contradict. */}
                <Segmented
                  options={[
                    { value: "all", label: "All" },
                    { value: "refused", label: "Turned away" },
                    { value: "flagged", label: "Flagged" },
                  ]}
                  value={narrow.outcome}
                  onChange={(next) => filter({ outcome: next })}
                />
              </span>
            </div>

            <MonthStrip
              months={breakdown?.months}
              known={breakdown?.known !== false}
              chosen={narrow.month}
              onChoose={chooseMonth}
              whose={narrow.counterpart ? paneTitle : ""}
            />

            <Section
              bodyless
              title={<span className="text-sm font-semibold text-foreground/85">Every visit</span>}
              aside={(
                <span className="flex items-center gap-2 flex-wrap">
                  <span className="text-xs text-muted-foreground">{count(total)} row(s)</span>
                </span>
              )}
            >
              {/* The filters that are not on the rail or the strip, in the order
                  somebody reaches for them: what to find, whether we looked,
                  whether there is a photograph at all, then the window. */}
              <div className="px-6 py-3 border-b border-divider flex flex-wrap items-center gap-3">
                <SearchInput
                  value={narrow.q}
                  onChange={(next) => filter({ q: next })}
                  placeholder="dealer number or name"
                  className="w-48"
                />
                {/* Whether this service looked, which `outcome` above does not
                    ask. `only` and `never` are the two that read our own
                    database -- see `_our_urls`. */}
                <Segmented
                  options={[
                    { value: "all", label: "All" },
                    { value: "only", label: "Looked at" },
                    { value: "never", label: "Not looked at" },
                  ]}
                  value={narrow.examined}
                  onChange={(next) => filter({ examined: next })}
                />
                <Segmented
                  options={[
                    { value: "", label: "Any" },
                    { value: "yes", label: "With a photo" },
                    { value: "no", label: "Without" },
                  ]}
                  value={narrow.photo}
                  onChange={(next) => filter({ photo: next })}
                />
                <span className="inline-flex items-center gap-1.5">
                  <input
                    type="date"
                    value={narrow.dateFrom}
                    onChange={(event) => filter({ dateFrom: event.target.value, month: "" })}
                    className={`${fieldClass} w-36`}
                    aria-label="From"
                  />
                  <span className="text-[11px] text-muted-foreground">to</span>
                  <input
                    type="date"
                    value={narrow.dateTo}
                    onChange={(event) => filter({ dateTo: event.target.value, month: "" })}
                    className={`${fieldClass} w-36`}
                    aria-label="To"
                  />
                </span>
                {filtered && (
                  <GhostButton size="sm" onClick={clearFilters}>
                    Clear filters
                  </GhostButton>
                )}
                <GhostButton size="sm" onClick={() => load()}>
                  Refresh
                </GhostButton>
              </div>

              {/* Kept as they are while the next page is out, not dimmed -- as
                  the CRM panel's tables do. A load answers in about 50 ms, and
                  fading for that long was a flicker, not a signal. */}
              <div aria-busy={loading}>
                {view === "grid" ? (
                  <div className="max-h-[60vh] overflow-y-auto scroll-thin">
                    <VisitGrid
                      rows={rows}
                      named={Boolean(narrow.counterpart)}
                      onOpen={(row) => openRow(row.dh_id)}
                      emptyMessage={emptyMessage}
                    />
                  </div>
                ) : (
                  <DataTable
                    plain
                    columns={columns}
                    rows={rows}
                    sort={sort}
                    onSort={(key) => setSort((current) => nextSort(current, key))}
                    onSelectRow={(row) => openRow(row.dh_id)}
                    rowKey={(row, index) => row.dh_id || index}
                    maxHeight="60vh"
                    emptyMessage={emptyMessage}
                  />
                )}
              </div>

              <div className="px-6 py-3 border-t border-divider flex items-center
                justify-between gap-3 flex-wrap">
                {/* The "not a pass" half stays however short this gets: "Not
                    looked at" read as a clean bill is the one misreading this
                    screen has to prevent. */}
                <span className="text-[11px] text-muted-foreground">
                  {view === "grid" ? "Click a photograph" : "Click a row"} for what happened to
                  it. “Not looked at” is not a pass.
                </span>
                <span className="ml-auto mr-2 text-[11px] text-muted-foreground
                  tabular-nums shrink-0">
                  {total
                    ? `${count(offset + 1)}–${count(Math.min(offset + PAGE, total))}`
                      + ` of ${count(total)}`
                    : null}
                </span>
                <Pager total={total} limit={PAGE} offset={offset} onOffset={setOffset} />
              </div>
            </Section>
          </div>
        </div>
      )}

      <VisitDetail
        row={openAt >= 0 ? rows[openAt] : null}
        onNavigate={onNavigate}
        loading={Boolean(stepTo)}
        onClose={() => {
          openRow(null);
          setStepTo(null);
        }}
        // Disabled while a page turn is in flight: a second press would queue a
        // step against rows that are about to be replaced.
        onPrev={stepTo ? null : openAt > 0 || page > 0 ? () => step(-1) : null}
        onNext={
          stepTo
            ? null
            : openAt >= 0 && (openAt < rows.length - 1 || page < pages - 1)
              ? () => step(1)
              : null
        }
      />
    </div>
  );
}
