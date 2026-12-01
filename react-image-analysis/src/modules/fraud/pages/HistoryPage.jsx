/**
 * One person's or one IHB's filing history -- for an employee, their report.
 *
 * Every other screen in this section asks "what is in this photograph". This
 * one asks "what has this field employee been filing" -- the same records read
 * along the other axis. It is read by the person who oversees the field
 * employees, so it is laid out as a report that reads top to bottom: who they
 * are, the four numbers, how much of their filing has been examined, their
 * activity over the year and where they work, head office's findings, and last
 * the visits themselves as evidence. Each list that does not fit has a "See all"
 * that opens the whole of it in a popup (`SeeAllModal`).
 *
 * **The coverage line states what we have NOT looked at.** A field employee with
 * 3,364 visits whose photographs this service has examined eighteen of is the
 * normal case: ingestion has covered a few thousand images against 3.3 million
 * CRM rows. "9 turned away, 0 flagged" beside a name, on its own, reads as a
 * clean record when it means an unexamined one -- and somebody would make a
 * judgement about a person on it. So the ratio is stated in words, and it may
 * not be dropped for space.
 *
 * **Three things on this screen cannot be worked out from the visits on it.**
 * The IHB list, the month graph, and the counts on both, all describe the
 * subject's WHOLE filing -- and the photographs below them are twelve rows out
 * of three thousand. They come from `/history/{kind}/{id}/breakdown`, a second
 * read under the same indexed subject column, and a list derived in the browser
 * from the loaded page would draw whoever happened to be filed against most
 * recently and call it the top of the list.
 *
 * The popups are part of the address (`?all=visits|ihbs|findings`, and `?visit=`
 * for one visit opened over them) so Back, a reload and a shared link all land
 * where the reader was.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useDropMissingOpen } from "../lib/useOpenParam.js";
import { useSearchWriter } from "../lib/searchWriter.js";
import { useListLoad } from "../lib/listLoad.js";
import { useDelayed } from "../lib/useDelayed.js";
import { useEmployeeFacts } from "../lib/useEmployeeFacts.js";
import { ScreenSkeleton } from "../components/Skeleton.jsx";
import FraudReportModal from "../components/FraudReportModal.jsx";
import FindingsCard from "../components/FindingsCard.jsx";
import MonthGraph from "../components/MonthGraph.jsx";
import SeeAllModal from "../components/SeeAllModal.jsx";
import SubjectHeader from "../components/SubjectHeader.jsx";
import { CounterpartCard, CounterpartsModal } from "../components/Counterparts.jsx";
import {
  ActiveChips, MonthGroups, OutcomeTabs, VisitCard, VisitFilters,
} from "../components/VisitWall.jsx";
import { ReportPage } from "../components/ReportFrame.jsx";
import {
  STAGE_TONE, STAGE_WORD, Thumb, VisitDetail,
} from "../components/VisitParts.jsx";
import VisitVerdict, { opensAsVerdict } from "../components/VisitVerdict.jsx";
import PhotoGroups from "../components/PhotoGroups.jsx";

import DataTable, { nextSort } from "../components/DataTable.jsx";
import { DealerName, ProjectName } from "../components/Subject.jsx";
import {
  Badge,
  GhostButton,
  Notice,
  PageState,
  Pager,
  SearchInput,
  Section,
  Segmented,
  Spinner,
  Stat,
  StatRow,
} from "../components/ui.jsx";
import {
  findDealersForHistory,
  findFieldUsers,
  getHistory,
  getHistoryBreakdown,
  getHistoryGroups,
} from "../api.js";
import { EMPTY, MIN_DATE, count, dayOnly } from "../lib/format.js";
import { monthWord } from "../lib/months.js";

const PAGE = 50;
/** How many counterparts the card asks for. The rest are behind "See all". */
const TOP = 4;

/**
 * How much of this subject's filing has been examined here, in words.
 *
 * **This is the sentence the screen exists for** and it is why the counts above
 * are not a verdict on a person. It may be shortened but not removed -- the moment
 * it goes, "0 flagged" beside a name means something it does not. The bar over it
 * is the same fact drawn: how little of the filing has been read.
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
        {kind === "user" ? "person" : "IHB"} either way.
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
        The counts on this page describe those {count(examined)} and nothing else, so an
        empty flag column is not a clean record.
      </>
    );
  }

  // Drawn only when the fraction is true: never for an unknown, an empty or an
  // impossible ratio, where a bar would assert a share the sentence refuses to.
  const bar = known && visits > 0 && examined > 0 && examined <= visits;

  return (
    <div className="px-4 py-3 rounded-2xl border border-divider bg-subtle
      text-xs text-foreground/85 leading-relaxed flex flex-col gap-2">
      {bar && (
        <div
          className="h-1.5 w-full rounded-full bg-muted overflow-hidden"
          role="img"
          aria-label={`${count(examined)} of ${count(visits)} photographs examined`}
        >
          <div
            className="h-full rounded-full bg-primary"
            style={{ width: `${Math.max(1, Math.min(100, share))}%` }}
          />
        </div>
      )}
      <span>{body}</span>
    </div>
  );
}

/**
 * "1.1% of visits filed" for the Photos examined tile, in the coverage line's own words.
 * Only when the ratio is true: an unknown one says so, and an impossible one (more read
 * than filed -- see `CoverageLine`) gets no percentage at all.
 */
function shareOfFiled(coverage) {
  if (coverage?.known === false) return "not known";
  const filed = coverage?.visits ?? 0;
  const read = coverage?.examined ?? 0;
  if (filed <= 0 || read > filed) return "";
  if (read === 0) return "none read yet";
  const share = (read / filed) * 100;
  return `${share < 1 ? "under 1" : share.toFixed(share < 10 ? 1 : 0)}% of visits filed`;
}

/** The first and last day of `YYYY-MM`, as the date window the API takes. */
function monthWindow(stamp) {
  const [year, month] = String(stamp).split("-").map(Number);
  const last = new Date(Date.UTC(year, month, 0)).getUTCDate();
  return { from: `${stamp}-01`, to: `${stamp}-${String(last).padStart(2, "0")}` };
}

const NO_FILTERS = {
  q: "", photo: "", examined: "all", outcome: "all",
  counterpart: "", counterpartLabel: "", month: "", dateFrom: "", dateTo: "",
};

/** The popups the address can hold open. Anything else in `?all=` is ignored. */
const POPUPS = ["visits", "ihbs", "findings"];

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
  // The page, the popup and the open visit, in the URL (`?offset=50&all=visits&visit=<dh_id>`)
  // so Back reopens them. Replaced, never pushed: paging and stepping through visits are
  // one place on the screen. One writer for all of them, because a handler often moves
  // several at once and two separate writes in one click would lose the first.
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
  const popup = POPUPS.includes(params.get("all")) ? params.get("all") : "";
  const closePopup = useCallback(() => writeQuery({ all: "" }), [writeQuery]);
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
  // A ruling just saved in the open window: which visit, where it sat, and the
  // page it was ruled on. Resolved when the reload lands (see `moveOn`).
  const [moveAfter, setMoveAfter] = useState(null);
  const [sort, setSort] = useState({ key: null, dir: "desc" });
  // The graph and the IHB card: their own fetch. Separate state from the list's,
  // because they describe the whole history and do not move when the list is
  // narrowed -- a card that reshuffled under the click that narrowed it would be
  // unusable.
  const [breakdown, setBreakdown] = useState(null);
  const [railing, setRailing] = useState(false);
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

  // Who the employee is in the CRM, and what head office has ruled on them. Only
  // for a field employee: both are about a person, and an IHB has neither.
  const { profile, profileState, findings } = useEmployeeFacts(
    baseUrl, live, kind === "user" && chosen ? chosen.emp_id : "", revision,
  );

  // The graph and the IHB card. **Not on `narrow`**: they describe the whole
  // history, so a click that narrows the list must not also redraw the thing
  // that was clicked. The one filter they do follow is a window TYPED into the
  // date pickers, because that is a statement about which filing is being
  // looked at at all.
  //
  // A month CLICKED on the graph is not that, and must not reach here: it sets
  // the same two dates, and following them would collapse the graph to the one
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
        limit: TOP,
        // The graph follows the card's selection; the card does not follow its
        // own. The server narrows only `months` by this -- see the route.
        counterpart: narrow.counterpart || undefined,
        date_from: windowFrom || undefined,
        date_to: windowTo || undefined,
      },
      controller.signal,
    )
      .then(setBreakdown)
      .catch((exc) => {
        // A missing graph is not a missing history. The list below is what
        // somebody came for and it has its own error line.
        if (exc.name !== "AbortError") setBreakdown(null);
      })
      .finally(() => {
        if (!controller.signal.aborted) setRailing(false);
      });
    return () => controller.abort();
  }, [
    baseUrl, live, kind, chosen, idOf, narrow.counterpart,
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

  /** A month on the graph, as the date window the list takes. */
  const chooseMonth = useCallback((stamp) => {
    if (!stamp) {
      filter({ month: "", dateFrom: "", dateTo: "" });
      return;
    }
    const { from, to } = monthWindow(stamp);
    filter({ month: stamp, dateFrom: from, dateTo: to });
  }, [filter]);

  /** A row on the card or in its popup. `null` is "all of them". */
  const chooseCounterpart = useCallback((one) => {
    filter({
      counterpart: one ? String(one.id) : "",
      counterpartLabel: one ? one.label || "" : "",
    });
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
    setNarrow(NO_FILTERS);
    setStepTo(null);
  }, [subjectKey, asked?.id, asked?.kind]);

  /**
   * Switch between field employees and IHBs, clearing what belonged to the
   * other one: an employee id is not an IHB number, and showing one under the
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
    setNarrow(NO_FILTERS);
  }, [asked?.id, onNavigate]);

  const visits = data?.visits || [];
  const total = data?.total || 0;
  const pages = Math.max(Math.ceil(total / PAGE), 1);
  const page = Math.floor(offset / PAGE);
  const openAt = visits.findIndex((row) => row.dh_id === openId);
  const VisitWindow = opensAsVerdict(openAt >= 0 ? visits[openAt] : null, narrow.outcome)
    ? VisitVerdict : VisitDetail;
  // A visit in the URL that the loaded page does not hold (a stale link) closes.
  // Not while a visit just opened has yet to reach the URL: the router writes a
  // render later, and in between the visit being left -- off the page, or ruled
  // out of Flagged -- would be taken for a stale one and the window closed.
  const urlCaughtUp = String(openIdRef.current ?? "") === visitParam;
  useDropMissingOpen(
    visitParam,
    visits.map((row) => String(row.dh_id)),
    Boolean(data) && !loading && loadedKey === listKey && !stepTo && !moveAfter && urlCaughtUp,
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

  /**
   * After a ruling, the next visit, as the Verdict screen moves on. Waits for the
   * reload the ruling started: on Flagged the ruled visit leaves the list and the
   * next one slides into its place; elsewhere it stays and the next is the one
   * after it. Off the end of the page it turns the page; at the very end, closes.
   */
  function moveOn() {
    const at = visits.findIndex((row) => row.dh_id === openIdRef.current);
    if (at < 0) return;
    setMoveAfter({ id: visits[at].dh_id, at, data });
  }
  useEffect(() => {
    if (!moveAfter || data === moveAfter.data || loading || loadedKey !== listKey) return;
    const still = visits.findIndex((row) => row.dh_id === moveAfter.id);
    const next = still >= 0 ? still + 1 : moveAfter.at;
    setMoveAfter(null);
    if (next < visits.length) {
      openRow(visits[next].dh_id);
    } else if (page + 1 < pages) {
      const toOffset = (page + 1) * PAGE;
      setStepTo({ offset: toOffset, edge: "first" });
      setOffset(toOffset);
    } else {
      openRow(null);
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [moveAfter, data, loading, loadedKey, listKey]);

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
      ["dealer", "id", "IHB", (row) => (
        <DealerName id={row.dealer_id} name={row.dealer_name} />
      )],
      ["project", "id", "Project", (row) => (
        <ProjectName dealerId={row.dealer_id} />
      )],
      ["source_url", "id", "Photo", (row) => <Thumb row={row} height={32} />],
    ],
    [],
  );

  // The IHB number and name in one cell, as on Verdict and Turned away: the
  // number is what the row stores and the name is what a person recognises.
  const rows = useMemo(
    () =>
      visits.map((row) => ({
        ...row,
        // The name alone; the number is on the row and the overlay draws it.
        dealer: row.dealer_name || (row.dealer_id ? "unnamed IHB" : EMPTY),
      })),
    [visits],
  );

  // A list emptied BY a filter has to say so. "No visits in this window" under
  // a search box reading a village name is the wrong statement -- it reads as
  // "this person filed nothing", which is a claim about a person.
  const emptyMessage = filtered
    ? "No visits match these filters. Clear them to see the rest of the history."
    : "No visits are filed in this window.";

  // Groups: the Turned away, Flagged and Fraud tabs. Read when shown, for the whole tab --
  // the typed filters and the month do not narrow it, the tab and the subject do.
  const groupable = ["refused", "flagged", "fraud"].includes(narrow.outcome);
  const shownView = view === "groups" && !groupable ? "grid" : view;
  const groupKey = shownView === "groups" && chosen ? `${kind}|${idOf(chosen)}|${narrow.outcome}` : "";
  const [grouped, setGrouped] = useState({ key: "", groups: null, error: "" });
  const [groupPhoto, setGroupPhoto] = useState(null);
  useEffect(() => {
    if (!groupKey || !live) return undefined;
    const controller = new AbortController();
    setGrouped({ key: groupKey, groups: null, error: "" });
    getHistoryGroups(baseUrl, kind, idOf(chosen), narrow.outcome, controller.signal)
      .then((body) => setGrouped({ key: groupKey, groups: body.groups || [], error: "" }))
      .catch((exc) => {
        if (exc.name !== "AbortError") {
          setGrouped({ key: groupKey, groups: null, error: `The groups did not load: ${exc.message}` });
        }
      });
    return () => controller.abort();
  // `groupKey` carries the subject and the tab; `revision` re-reads after a change.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [groupKey, baseUrl, live, revision]);

  if (!live) {
    return <PageState kind="offline" title="Not connected" detail="Nothing to show." />;
  }

  // The group photos a window can open (those with a comparison), in card order:
  // what Previous and Next step through once one is open.
  const groupStops = (grouped.key === groupKey ? grouped.groups || [] : [])
    .flatMap((group) => group.photos)
    .filter((photo) => photo.comparison_id);
  const groupAt = groupPhoto
    ? groupStops.findIndex((photo) => photo.url === groupPhoto.url
      && photo.comparison_id === groupPhoto.comparison_id)
    : -1;

  const subject = data?.kind === "dealer" ? data.dealer : data?.user;
  const counterpartWord = kind === "user" ? "IHB" : "Field employee";
  // Which counterpart the list is narrowed to, as a NAME: the label kept when it was
  // chosen, else the card's own row for it, else the number the filter sends.
  const onCard = (breakdown?.counterparts || []).find(
    (one) => String(one.id) === String(narrow.counterpart),
  );
  const counterpartName = narrow.counterpart
    ? narrow.counterpartLabel || onCard?.label || `${counterpartWord} ${narrow.counterpart}`
    : "";

  /** The visits' subtitle: what is being counted, and under which narrowing. */
  const paneNote = [
    `${count(total)} visit${total === 1 ? "" : "s"}`,
    narrow.month ? monthWord(narrow.month, true)
      : narrow.dateFrom || narrow.dateTo
        ? `${narrow.dateFrom || "the floor"} to ${narrow.dateTo || "now"}`
        : "",
    narrow.outcome === "refused" ? "turned away only"
      : narrow.outcome === "flagged" ? "flagged only"
        : narrow.outcome === "fraud" ? "ruled fraud by head office" : "",
  ].filter(Boolean).join(" · ");

  // The narrowings that came from clicking elsewhere on the page, each removable
  // where it is shown. The typed filters are counted on the Filters button.
  const chips = [];
  if (narrow.counterpart) {
    chips.push({
      key: "counterpart",
      label: `${counterpartWord}: ${counterpartName}`,
      onClear: () => chooseCounterpart(null),
    });
  }
  if (narrow.month) {
    chips.push({
      key: "month", label: monthWord(narrow.month, true), onClear: () => chooseMonth(null),
    });
  } else if (narrow.dateFrom || narrow.dateTo) {
    chips.push({
      key: "dates",
      label: `${narrow.dateFrom || "the floor"} to ${narrow.dateTo || "now"}`,
      onClear: () => filter({ dateFrom: "", dateTo: "", month: "" }),
    });
  }
  const filterCount = [
    Boolean(narrow.q.trim()), narrow.photo !== "", narrow.examined !== "all",
  ].filter(Boolean).length;

  const hint = `Click a photograph for what happened to it. “Not looked at” is not a pass.`;

  const renderGroups = () => {
    const current = grouped.key === groupKey ? grouped : { groups: null, error: "" };
    return (
      <PhotoGroups
        groups={current.groups}
        error={current.error}
        loading={!current.error}
        onOpen={setGroupPhoto}
        emptyMessage={{
          refused: "No turned-away photos to group.",
          fraud: "Head office has not ruled any of these photos fraud.",
        }[narrow.outcome] || "No flagged photos to group."}
      />
    );
  };
  // The visits as a table: the card's preview and the See all popup draw the same one.
  const visitTable = (shown) => (
    <DataTable
      plain
      columns={columns}
      rows={shown}
      sort={sort}
      onSort={(key) => setSort((current) => nextSort(current, key))}
      onSelectRow={(row) => openRow(row.dh_id)}
      rowKey={(row, index) => row.dh_id || index}
      maxHeight="none"
      emptyMessage={emptyMessage}
    />
  );
  const filterPanel = (stacked) => (
    <VisitFilters
      narrow={narrow}
      onFilter={filter}
      filtered={filtered}
      onClear={clearFilters}
      onRefresh={() => load()}
      stacked={stacked}
    />
  );

  // The top of the page: who they are, as blocks. A fact read from the CRM shows "…"
  // until it arrives, a dash when the CRM has none, and the line under the blocks says so
  // when the CRM could not be read at all -- a row of dashes would read as "nothing on file".
  const waiting = profileState === "loading";
  const fact = (value) => (waiting ? "…" : value);
  const lastFiled = subject?.last_visit ? dayOnly(subject.last_visit) : "";
  const firstFiled = subject?.first_visit ? dayOnly(subject.first_visit) : "";
  const facts = kind === "user"
    ? [
      { label: "Code", value: fact(profile?.code || subject?.code) },
      { label: "Reports to", value: fact(profile?.manager) },
      { label: "Joined", value: fact(profile?.joined) },
      { label: "State", value: fact(profile?.state) },
      {
        label: "First to last visit",
        value: firstFiled && lastFiled ? `${firstFiled} – ${lastFiled}` : EMPTY,
      },
    ]
    : [
      { label: "IHB number", value: subject?.code || subject?.dealer_id },
      { label: "First visit", value: firstFiled },
      { label: "Last visit", value: lastFiled },
    ];
  const factsNotice = kind === "user" && (profileState === "unknown" || profileState === "failed")
    ? "The CRM could not be read, so the manager, state and joining date are unavailable."
    : "";

  const known = data?.coverage?.known !== false;
  const sharePhrase = shareOfFiled(data?.coverage);
  const frauds = findings.detail?.summary?.frauds ?? (findings.detail?.frauds || []).length;
  const fraudValue = findings.status === "ok" ? count(frauds)
    : findings.status === "none" ? "0"
      : findings.status === "loading" ? "…" : EMPTY;

  return (
    <ReportPage>
      {error && <Notice tone="bad">{error}</Notice>}

      {/* The search band, kept whole: it is how a subject is found, and the
          two kinds are not interchangeable. It collapses to one line once
          somebody is chosen -- see the switcher inside `SubjectHeader`. */}
      {!chosen && (
        <Section
          title="Whose history"
          subtitle="A field employee is found by id or by name; an IHB by number or by name.
            The list opens with whoever has filed the most."
        >
          <div className="flex flex-col gap-3">
            <div className="flex items-center gap-3 flex-wrap">
              <Segmented
                value={kind}
                onChange={switchKind}
                options={[
                  { value: "user", label: "Field employee" },
                  { value: "dealer", label: "IHB" },
                ]}
              />
              <SearchInput
                value={term}
                onChange={setTerm}
                placeholder={kind === "user" ? "name or employee id" : "name or IHB number"}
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

      {/* The skeleton only while there is nothing to replace, and only for a
          slow load. Once a subject is on screen, a page turn keeps the list as
          it is until the next page arrives -- the same call Verdict and Turned
          away make, and the CRM panel's. */}
      {slowSubjectLoad && <ScreenSkeleton label="Reading the history" />}

      {subject && (
        <SubjectHeader
          label={subject.label}
          kindWord={kind === "user" ? "field employee" : "IHB"}
          active={kind === "user" ? (subject.active ?? profile?.active) : undefined}
          facts={facts}
          notice={factsNotice}
        >
          {/* Switching subject without leaving the screen. One box, because the
              kind is already established by whoever is open -- changing it is
              the "back to the search" button beside it. */}
          <SearchInput
            value={term}
            onChange={setTerm}
            placeholder={kind === "user" ? "switch — name or id" : "switch — name or number"}
            className="w-56"
          />
          {searching && <Spinner />}
          <GhostButton size="sm" onClick={() => switchKind(kind === "user" ? "dealer" : "user")}>
            {kind === "user" ? "IHBs" : "Field employees"}
          </GhostButton>
        </SubjectHeader>
      )}

      {/* The switcher's results, under the header rather than over the page. */}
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

      {subject && (
        <StatRow min="170px">
          <Stat
            label="Visits filed"
            value={count(data.coverage?.visits ?? subject.visits ?? 0)}
            note={`from ${MIN_DATE}`}
          />
          <Stat
            label={kind === "user" ? "IHBs visited" : "Field employees"}
            value={breakdown ? count(breakdown.counterpart_total) : railing ? "…" : EMPTY}
            note={kind === "user" ? "different accounts" : "who have filed here"}
          />
          <Stat
            label="Photos examined"
            value={known ? count(data.coverage?.examined ?? 0) : EMPTY}
            note={sharePhrase}
          />
          {kind === "user" ? (
            <Stat
              label="Confirmed frauds"
              value={fraudValue}
              tone={findings.status === "ok" && frauds > 0 ? "danger" : "default"}
              note="head office's rulings"
            />
          ) : (
            <Stat
              label="Flagged"
              value={known ? count(data.coverage?.flagged ?? 0) : EMPTY}
              tone={known && (data.coverage?.flagged ?? 0) > 0 ? "danger" : "default"}
              note="by the comparison"
            />
          )}
        </StatRow>
      )}

      {subject && <CoverageLine coverage={data.coverage} kind={data.kind} />}

      {!chosen && (
        <PageState
          kind="empty"
          title="Nobody chosen yet"
          detail="Search for a field employee or an IHB above."
        />
      )}

      {subject && (
        <div className="grid gap-5 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
          <MonthGraph
            months={breakdown?.months}
            status={breakdown ? "ready" : railing ? "loading" : "unavailable"}
            known={breakdown?.known !== false}
            chosen={narrow.month}
            onChoose={chooseMonth}
            whose={counterpartName}
          />
          <CounterpartCard
            data={breakdown}
            status={breakdown ? "ready" : railing ? "loading" : "unavailable"}
            kind={data.kind}
            chosenId={narrow.counterpart}
            onChoose={chooseCounterpart}
            onSeeAll={() => writeQuery({ all: "ihbs" })}
          />
        </div>
      )}

      {subject && kind === "user" && (
        <FindingsCard state={findings} onSeeAll={() => writeQuery({ all: "findings" })} />
      )}

      {subject && (
        <div aria-busy={loading}>
          <VisitCard
            title={counterpartName ? `Visits · ${counterpartName}` : "Visits"}
            note={paneNote}
            rows={rows}
            total={total}
            outcome={narrow.outcome}
            onOutcome={(next) => filter({ outcome: next })}
            coverage={data.coverage}
            filters={filterPanel(true)}
            filterCount={filterCount}
            chips={chips}
            named={Boolean(narrow.counterpart)}
            onOpen={(row) => openRow(row.dh_id)}
            onSeeAll={() => writeQuery({ all: "visits" })}
            emptyMessage={emptyMessage}
            hint={hint}
            view={shownView}
            onView={setView}
            renderList={visitTable}
            renderGroups={groupable ? renderGroups : undefined}
          />
        </div>
      )}

      {/* ─── The popups ─── */}
      {popup === "ihbs" && subject && (
        <CounterpartsModal
          baseUrl={baseUrl}
          kind={kind}
          subjectId={idOf(chosen)}
          chosenId={narrow.counterpart}
          revision={revision}
          onChoose={(one) => {
            chooseCounterpart(one);
            closePopup();
          }}
          onClose={closePopup}
        />
      )}

      {popup === "findings" && kind === "user" && chosen && (
        <FraudReportModal
          person={{ emp_id: String(chosen.emp_id), name: subject?.label }}
          detail={findings.status === "ok" ? findings.detail : null}
          error={
            findings.status === "none"
              ? "Head office has not upheld any ruling on this employee's photographs."
              : findings.status === "error" ? findings.error : ""
          }
          onClose={closePopup}
        />
      )}

      {popup === "visits" && subject && (
        <SeeAllModal
          title="All visits"
          subtitle={counterpartName ? `${counterpartName} · ${paneNote}` : paneNote}
          // A single visit opened from here sits on top of this window and takes
          // Escape first; see `SeeAllModal`.
          covered={openAt >= 0 || Boolean(stepTo)}
          busy={loading}
          onClose={() => writeQuery({ all: "", offset: 0, visit: "" })}
          maxWidth="1100px"
          toolbar={(
            <div className="flex flex-col gap-2.5">
              <div className="flex items-center gap-2 flex-wrap">
                <OutcomeTabs
                  value={narrow.outcome}
                  onChange={(next) => filter({ outcome: next })}
                  coverage={data.coverage}
                />
                <Segmented
                  options={[
                    { value: "grid", label: "Photos" },
                    { value: "list", label: "List" },
                    ...(groupable ? [{ value: "groups", label: "Groups" }] : []),
                  ]}
                  value={shownView}
                  onChange={setView}
                />
              </div>
              {filterPanel(false)}
              <ActiveChips chips={chips} />
            </div>
          )}
          note={shownView === "list" ? hint.replace("photograph", "row") : hint}
          range={total
            ? `${count(offset + 1)}–${count(Math.min(offset + PAGE, total))} of ${count(total)}`
            : null}
          pager={<Pager total={total} limit={PAGE} offset={offset} onOffset={setOffset} />}
        >
          {shownView === "groups" ? renderGroups() : shownView === "grid" ? (
            <MonthGroups
              rows={rows}
              named={Boolean(narrow.counterpart)}
              onOpen={(row) => openRow(row.dh_id)}
              emptyMessage={emptyMessage}
              inset="px-0"
            />
          ) : visitTable(rows)}
        </SeeAllModal>
      )}

      {/* A photo opened from Groups: its comparison, in the Verdict window. Previous
          and Next walk the photos that open one, group by group, as on the cards. */}
      {groupPhoto && (
        <VisitVerdict
          row={{
            comparison_id: groupPhoto.comparison_id,
            stage: "flagged",
            source_url: groupPhoto.url,
            visit_date: groupPhoto.visit_date,
            dealer_id: groupPhoto.dealer_id,
            dealer_name: groupPhoto.dealer_name,
          }}
          baseUrl={baseUrl}
          onNavigate={onNavigate}
          onChanged={() => load()}
          onClose={() => setGroupPhoto(null)}
          // After a ruling, the next group photo; after the last, the window closes.
          onRuled={() => setGroupPhoto(groupStops[groupAt + 1] || null)}
          onPrev={groupAt > 0 ? () => setGroupPhoto(groupStops[groupAt - 1]) : null}
          onNext={groupAt >= 0 && groupAt < groupStops.length - 1
            ? () => setGroupPhoto(groupStops[groupAt + 1]) : null}
        />
      )}

      {/* A flagged or fraud visit opens in the Verdict screen's window; any other
          in the visit window. */}
      <VisitWindow
        row={openAt >= 0 ? rows[openAt] : null}
        baseUrl={baseUrl}
        onChanged={() => load()}
        onRuled={moveOn}
        onNavigate={onNavigate}
        loading={Boolean(stepTo || moveAfter)}
        onClose={() => {
          openRow(null);
          setStepTo(null);
          // Opened from the preview, stepping may have turned the page; the preview
          // is always the first page, so put it back.
          if (popup !== "visits" && offset) setOffset(0);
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
    </ReportPage>
  );
}
