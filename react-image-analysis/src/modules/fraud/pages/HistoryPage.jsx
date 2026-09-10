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
 * about a person on it. So the ratio is on the card, in words, above the counts.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import DataTable, { nextSort } from "../components/DataTable.jsx";
import { DealerName, ProjectName, UserName } from "../components/Subject.jsx";
import {
  Badge,
  Chip,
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
  Stat,
  StatRow,
  fieldClass,
} from "../components/ui.jsx";
import { findDealersForHistory, findFieldUsers, getHistory } from "../api.js";
import { EMPTY, count, dayOnly, shortDate } from "../lib/format.js";

const PAGE = 50;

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

/**
 * Who the subject is, and how much of their filing has been examined here.
 *
 * The three groups are deliberately unequal in weight: who they are, then what
 * the CRM holds, then what we did with it. The middle number is the denominator
 * of the last two and is drawn first for that reason.
 */
function SubjectCard({ subject, coverage, kind }) {
  const label = subject?.label || "—";
  const known = coverage?.known !== false;
  const visits = coverage?.visits ?? subject?.visits ?? 0;
  const examined = coverage?.examined ?? 0;
  const share = visits > 0 ? (examined / visits) * 100 : 0;
  const flagged = coverage?.flagged ?? 0;

  return (
    <div className="bg-card border border-divider rounded-lg shadow-sm p-5 flex flex-col gap-5">
      {/* Who. */}
      <div className="flex items-start gap-4 flex-wrap">
        <span
          className="shrink-0 w-12 h-12 rounded-full bg-primary/10 text-primary
            flex items-center justify-center text-sm font-semibold"
          aria-hidden="true"
        >
          {initials(label)}
        </span>
        <span className="flex flex-col gap-1.5 min-w-0 flex-1">
          <span className="flex items-center gap-2 flex-wrap min-w-0">
            <h2 className="m-0 text-base font-semibold text-foreground truncate">{label}</h2>
            {kind === "user" && subject?.active === true && <Badge word="clear">active</Badge>}
            {kind === "user" && subject?.active === false && (
              <span className="text-[11px] text-muted-foreground">no longer active</span>
            )}
            {flagged > 0 && (
              <Badge word="flagged">
                {count(flagged)} flagged
              </Badge>
            )}
          </span>
          <span className="flex items-center gap-2 flex-wrap">
            {/* What they ARE, not what they are numbered. The id is what this
                page was opened with and what its API calls carry; printing it
                beside the name is the habit this screen exists to break. */}
            <Chip label="subject">{kind === "user" ? "field employee" : "dealer"}</Chip>
            {subject?.code && kind === "user" && <Chip label="code">{subject.code}</Chip>}
            {subject?.first_visit && subject?.last_visit && (
              <span className="text-[11px] text-muted-foreground">
                filing since {shortDate(subject.first_visit)} · last{" "}
                {shortDate(subject.last_visit)}
              </span>
            )}
          </span>
        </span>
      </div>

      {/* What has been looked at, said in words before it is said in numbers. */}
      <div className="p-3 rounded-lg border border-divider bg-subtle flex flex-col gap-1">
        <Eyebrow>How much of this has been examined here</Eyebrow>
        <span className="text-xs text-foreground/85 leading-relaxed">
          {!known ? (
            <>
              The record database could not be read, so what this service has examined is{" "}
              <strong>not known</strong> — the counts below are unavailable rather than zero.
            </>
          ) : visits === 0 ? (
            "No visits are filed at or after the date floor, so there is nothing to examine."
          ) : examined === 0 ? (
            <>
              <strong>None.</strong> {count(visits)} visits are filed and this service has not
              read a photograph from any of them, so it has nothing to say about this{" "}
              {kind === "user" ? "person" : "dealer"} either way.
            </>
          ) : (
            examined > visits ? (
              /* A ratio that would read "22 of 1". It happened -- the counts
                 were of table ROWS and of photographs another account owned --
                 and it must not be renderable even if the arithmetic goes wrong
                 again, so an examined count above the denominator is stated as
                 two separate facts rather than as a fraction. */
              <>
                <strong>{count(examined)} photographs</strong> have been examined here, and the
                CRM lists {count(visits)} visit{visits === 1 ? "" : "s"} in the window this
                service reads — so some of what was examined belongs to visits outside it.
              </>
            ) : (
              <>
                <strong>
                  {count(examined)} of {count(visits)}
                </strong>{" "}
                — {share < 1 ? "under 1" : share.toFixed(share < 10 ? 1 : 0)}% of what is filed.
                The counts below describe those {count(examined)} photographs and nothing else,
                so an empty flag column is not a clean record.
              </>
            )
          )}
        </span>
      </div>

      {/* Narrow enough that the five sit on one row at the panel's width: a
          4 + 1 wrap reads as two groups, and these five are one sentence --
          filed, examined, and the three outcomes. */}
      <StatRow min="112px" size="sm">
        <Stat label="Visits filed" value={count(visits)} note="what the CRM holds" />
        <Stat
          label="Examined here"
          value={known ? count(examined) : "—"}
          note={known ? `of ${count(visits)}` : "not known"}
          tone={known && examined === 0 ? "muted" : "default"}
        />
        <Stat
          label="Turned away"
          value={known ? count(coverage?.refused ?? 0) : "—"}
          note="asked for again at intake"
        />
        <Stat
          label="Verdicts"
          value={known ? count(coverage?.verdicts ?? 0) : "—"}
          note="compared with the corpus"
        />
        <Stat
          label="Flagged"
          value={known ? count(flagged) : "—"}
          note="fraud or suspected"
          tone={flagged > 0 ? "danger" : "muted"}
        />
      </StatRow>
    </div>
  );
}

/** One visit's photograph at row height, or a dash. Same bargain as Turned away's. */
function Thumb({ row, height = 32 }) {
  if (!row.source_url) return <span className="text-muted-foreground">{EMPTY}</span>;
  return (
    <img
      src={row.source_url}
      alt=""
      loading="lazy"
      style={{ height: `${height}px` }}
      className="w-auto max-w-20 rounded-sm border border-border bg-subtle object-cover"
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
function VisitGrid({ rows, onOpen, emptyMessage }) {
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
          title={row.stage_detail || ""}
          className="group flex flex-col gap-1.5 p-0 rounded-lg border border-border bg-card
            overflow-hidden text-left cursor-pointer transition-colors
            hover:border-primary/50 focus-visible:outline-none focus-visible:border-ring
            focus-visible:ring-[3px] focus-visible:ring-ring/40"
        >
          <div className="relative w-full aspect-4/3 bg-subtle overflow-hidden">
            {row.source_url ? (
              <img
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
          <span className="px-2 pb-2 flex flex-col gap-px min-w-0">
            <span className="font-mono text-[11px] text-foreground/85 truncate">
              {row.dealer_name || (row.dealer_id ? "unnamed dealer" : "no dealer")}
            </span>
            <span className="text-[10px] text-muted-foreground truncate">
              {dayOnly(row.visit_date) || shortDate(row.entry_timestamp)}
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
                  onNavigate("stage", {
                    subject: {
                      kind: "dealer",
                      id: String(row.dealer_id),
                      label: row.dealer_name || "this dealer",
                    },
                  })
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

export default function HistoryPage({ baseUrl, live, revision, onNavigate, subject: asked }) {
  // `user` is a field employee, `dealer` an account. One box, two subjects --
  // the searches differ and the history does not.
  const [kind, setKind] = useState("user");
  const [term, setTerm] = useState("");
  const [options, setOptions] = useState([]);
  const [searching, setSearching] = useState(false);
  const [chosen, setChosen] = useState(null);
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const timer = useRef(null);
  // The visit-list filters. Held apart from `chosen` so switching subject keeps
  // nothing: a location typed for one person means nothing for the next.
  const [narrow, setNarrow] = useState({
    q: "", photo: "", examined: "all", dateFrom: "", dateTo: "",
  });
  const [offset, setOffset] = useState(0);
  // Which page `data.visits` actually holds. Not the same as `offset`, which
  // changes the moment somebody pages: the two differ for as long as a fetch is
  // out, and that gap tells a pending page turn whether its rows landed.
  const [loadedOffset, setLoadedOffset] = useState(0);
  // A step that ran off the end of the page: which page it waits for, and which
  // end of it to open when it arrives.
  const [stepTo, setStepTo] = useState(null);
  const [sort, setSort] = useState({ key: null, dir: "desc" });
  // The open visit, by `dh_id` rather than by the object: a re-read behind the
  // overlay must reopen the fresh row, not pin the stale one.
  const [openId, setOpenId] = useState(null);
  // The same id, written synchronously. `openId` is only visible to the next
  // render, so two arrow presses inside one frame -- what holding the key down
  // does -- both read the index of the row BEFORE either, and the second is
  // silently lost. Every open goes through `openRow`.
  const openIdRef = useRef(null);
  const openRow = useCallback((id) => {
    openIdRef.current = id;
    setOpenId(id);
  }, []);
  // Table or wall. Its own localStorage key, not Verdict's or Turned away's:
  // the three screens are read differently and a person may want one of each.
  const [view, setView] = useState(
    () => window.localStorage.getItem("vv.historyView") || "list",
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
      ask(baseUrl, text, 25, controller.signal)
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
  }, [baseUrl, live, term, kind]);

  /** The id the API takes: a dealer's number is in `code`, an employee's is `emp_id`. */
  const idOf = useCallback(
    (option) => (kind === "user" ? option?.emp_id : option?.code || option?.emp_id),
    [kind],
  );

  // Choosing somebody sets the subject; the fetch is an effect on it and the
  // offset, so paging and a re-read go through one path rather than three
  // handlers that each have to remember to keep `loadedOffset` honest.
  const choose = useCallback((option) => {
    setChosen(option);
    setOptions([]);
    setTerm("");
    setOffset(0);
    setOpenId(null);
    // A location or a date window typed for one person means nothing for the
    // next, and a filter carried across silently makes the new history look
    // shorter than it is.
    setNarrow({ q: "", photo: "", examined: "all", dateFrom: "", dateTo: "" });
  }, []);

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
          // "" is "either", so it must not be sent: `photo=` would be read as
          // false and hide every visit that has one.
          photo: narrow.photo === "" ? undefined : narrow.photo === "yes",
          examined: narrow.examined !== "all" ? narrow.examined : undefined,
          date_from: narrow.dateFrom || undefined,
          date_to: narrow.dateTo || undefined,
        },
        signal,
      )
        .then((body) => {
          setData(body);
          setLoadedOffset(offset);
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

  useEffect(() => {
    const controller = new AbortController();
    // Debounced, because the search box fires this on every keystroke and each
    // one is a query against somebody else's production database.
    const timer = window.setTimeout(() => load(controller.signal), 250);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [load, revision]);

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

  const filtered =
    Boolean(narrow.q.trim()) || narrow.photo !== "" || narrow.examined !== "all"
    || Boolean(narrow.dateFrom) || Boolean(narrow.dateTo);

  const clearFilters = useCallback(() => {
    setNarrow({ q: "", photo: "", examined: "all", dateFrom: "", dateTo: "" });
    setOffset(0);
    setOpenId(null);
  }, []);

  // Arrived from a name clicked somewhere else: open on that subject rather
  // than on an empty search box. Keyed on `asked.at`, which `App` stamps on
  // every navigation, so clicking the same name twice reopens it.
  useEffect(() => {
    if (!asked?.id) return;
    setKind(asked.kind === "dealer" ? "dealer" : "user");
    setChosen(
      asked.kind === "dealer"
        ? { emp_id: 0, code: String(asked.id), label: asked.label || "unnamed dealer" }
        : { emp_id: Number(asked.id), code: "", label: asked.label || "name not on record" },
    );
    setOffset(0);
    setOpenId(null);
    setNarrow({ q: "", photo: "", examined: "all", dateFrom: "", dateTo: "" });
  }, [asked?.id, asked?.kind, asked?.at]);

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
    setChosen(null);
    setData(null);
    setOptions([]);
    setTerm("");
    setOffset(0);
    setOpenId(null);
    setNarrow({ q: "", photo: "", examined: "all", dateFrom: "", dateTo: "" });
  }, []);

  const visits = data?.visits || [];
  const total = data?.total || 0;
  const pages = Math.max(Math.ceil(total / PAGE), 1);
  const page = Math.floor(offset / PAGE);
  const openAt = visits.findIndex((row) => row.dh_id === openId);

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

  return (
    <div className="flex flex-col gap-6">
      {error && <Notice tone="bad">{error}</Notice>}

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
                  <span className="flex items-center gap-2 min-w-0">
                    <span className="text-xs font-semibold text-foreground truncate">
                      {one.label}
                    </span>
                    {/* The search result identifies itself by NAME. The id it
                        carries is what the click sends to the API, and typing
                        one into the box above still finds the row -- it simply
                        is not printed back. */}
                  </span>
                  <span className="text-[11px] text-muted-foreground whitespace-nowrap">
                    {one.visits ? `${count(one.visits)} visits` : "no visits in window"}
                  </span>
                </button>
              ))}
            </div>
          )}

          {term.trim().length >= 2 && !searching && options.length === 0 && (
            <span className="text-[11px] text-muted-foreground">
              Nothing matches “{term.trim()}”.
            </span>
          )}
        </div>
      </Section>

      {/* The loading card only while there is nothing to replace. Once a subject
          is on screen, a page turn dims the table below instead: putting this
          card back over a card somebody is reading is worse than a moment of
          stale figures -- the same call Verdict and Turned away make. */}
      {loading && !subject && chosen && (
        <PageState
          kind="loading"
          title="Reading the history…"
          detail="One indexed lookup in the CRM, and our own records for the same photographs."
        />
      )}

      {subject && <SubjectCard subject={subject} coverage={data.coverage} kind={data.kind} />}

      {!chosen && (
        <PageState
          kind="empty"
          title="Nobody chosen yet"
          detail="Search for a field employee or a dealer above."
        />
      )}

      {subject && (
        <Section
          title="Every visit"
          aside={<span className="text-xs text-muted-foreground">{count(total)} row(s)</span>}
          bodyless
        >
          {/* One band of controls, in the order somebody reaches for them: what
              to find, then what to keep, then the window. The same band Verdict
              and Turned away carry, with this screen's own filters in it. */}
          <div className="px-6 py-3.5 border-b border-divider flex flex-wrap items-center gap-3">
            <SearchInput
              value={narrow.q}
              onChange={(next) => filter({ q: next })}
              placeholder="dealer number or name"
              className="w-52"
            />
            {/* What this service did with the photograph. `only` and `never` are
                the two that read our own database -- see `_our_urls`. */}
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
                onChange={(event) => filter({ dateFrom: event.target.value })}
                className={`${fieldClass} w-36`}
                aria-label="From"
              />
              <span className="text-[11px] text-muted-foreground">to</span>
              <input
                type="date"
                value={narrow.dateTo}
                onChange={(event) => filter({ dateTo: event.target.value })}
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
            <Segmented
              options={[
                { value: "list", label: "List" },
                { value: "grid", label: "Grid" },
              ]}
              value={view}
              onChange={setView}
            />
            {loading && (
              <span className="ml-auto inline-flex items-center gap-1.5 text-[11px] text-muted-foreground">
                <Spinner />
                Loading…
              </span>
            )}
          </div>

          {/* Dimmed, not blanked, while the next page is out — the rows on
              screen are the page you just left, and greying them says so
              without the table collapsing and jumping the pager out from under
              the cursor. */}
          <div
            className={`transition-opacity duration-150 motion-reduce:transition-none ${
              loading ? "opacity-45" : "opacity-100"
            }`}
            aria-busy={loading}
          >
            {view === "grid" ? (
              <div className="max-h-[60vh] overflow-y-auto scroll-thin">
                <VisitGrid
                  rows={rows}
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

          <div className="px-6 py-3.5 border-t border-divider flex items-center justify-between gap-3 flex-wrap">
            {/* The "not a pass" half stays however short this gets: "Not looked
                at" read as a clean bill is the one misreading this screen has to
                prevent. */}
            <span className="text-[11px] text-muted-foreground">
              {view === "grid" ? "Click a photo" : "Click a row"} for what happened to it.
              “Not looked at” is not a pass.
            </span>
            <span className="ml-auto mr-2 text-[11px] text-muted-foreground tabular-nums shrink-0">
              {total
                ? `${count(offset + 1)}–${count(Math.min(offset + PAGE, total))} of ${count(total)}`
                : null}
            </span>
            <Pager total={total} limit={PAGE} offset={offset} onOffset={setOffset} />
          </div>
        </Section>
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
