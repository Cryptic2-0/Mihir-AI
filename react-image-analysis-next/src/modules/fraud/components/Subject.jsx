/**
 * People and accounts, by name — and openable wherever they appear.
 *
 * **Numbers are not shown any more.** Every table in this app used to print
 * `233147021 · NITU DADRI` or a bare `3744`, because that is what the records
 * store: our own rows carry `dealer_id` and `post_user` and no name at all. A
 * reviewer does not read those numbers; they read the name and then go and look
 * the subject up. So the number stays the KEY — it is still what the filters
 * search, what the API takes and what the row is identified by — and the NAME is
 * what the cell draws.
 *
 * The number is still reachable: it is on the overlay a click away, and typing
 * one into any of these screens' search boxes still finds the row.
 *
 * **One provider, one overlay, one cache.** Resolving a name needs a call the
 * record does not carry, so doing it per cell would be a request per row. The
 * provider batches every id a page asks about into one `GET /history/names`,
 * caches it for the session, and owns the single overlay that opens when a name
 * is clicked. That is why converting a table is a one-line change at the cell
 * and needs no new state on the page.
 *
 * **A number is never drawn, in any state.** Not while the name is in flight —
 * the obvious placeholder (`user 4666`) put the id on screen for the second
 * before the name arrived — and not when there is no name at all, which reads
 * "name not on record". Never blank either: a cell that renders nothing reads
 * as a missing row rather than a missing name.
 *
 * The id survives where it is USEFUL rather than where it is read: in the
 * tooltip on the name, in the filters that search by it, and in every API call.
 */
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";

import {
  Badge,
  Chip,
  Eyebrow,
  GhostButton,
  Modal,
  Notice,
  Spinner,
  Stat,
  StatRow,
} from "./ui.jsx";
import { getHistory, resolveNames } from "../api.js";
import { count, dayOnly, shortDate } from "../lib/format.js";

const SubjectContext = createContext(null);

/** How long to gather ids before asking. One frame's worth of rows, in effect. */
const BATCH_MS = 60;

/**
 * Holds the name cache, the batching, and the overlay.
 *
 * Mounted once, in `App`. Everything below reads it through `useSubject`.
 */
export function SubjectProvider({ baseUrl, children, onNavigate }) {
  // `${kind}:${id}` -> name, or null for "asked, and there is no name". Null is
  // a real answer and must be cached: without it, an id with no employee row is
  // re-requested by every render of every table it appears in.
  const [names, setNames] = useState({});
  // dealer number -> {project_id, name, projects}. Its own map rather than a
  // `names` entry, because the answer is not a name: how MANY projects an
  // account has decides whether naming one is honest at all.
  const [dealerProjects, setDealerProjects] = useState({});
  const [open, setOpen] = useState(null);
  const pending = useRef({
    users: new Set(), dealers: new Set(), projects: new Set(), dealerProjects: new Set(),
  });
  const timer = useRef(null);
  const asked = useRef(new Set());

  const flush = useCallback(() => {
    const users = [...pending.current.users];
    const dealers = [...pending.current.dealers];
    const projects = [...pending.current.projects];
    const forDealers = [...pending.current.dealerProjects];
    pending.current = {
      users: new Set(), dealers: new Set(), projects: new Set(), dealerProjects: new Set(),
    };
    if (!users.length && !dealers.length && !projects.length && !forDealers.length) return;
    resolveNames(baseUrl, users, dealers, projects, forDealers)
      .then((body) => {
        setNames((current) => {
          const next = { ...current };
          // Every id ASKED about is written, not every id answered: an id the
          // lookup had no row for has to be remembered as "no name", or it is
          // requested again for ever.
          for (const id of users) next[`user:${id}`] = body.users?.[id] ?? null;
          for (const id of dealers) next[`dealer:${id}`] = body.dealers?.[id] ?? null;
          for (const id of projects) next[`project:${id}`] = body.projects?.[id] ?? null;
          return next;
        });
        if (forDealers.length) {
          setDealerProjects((current) => {
            const next = { ...current };
            for (const id of forDealers) next[id] = body.dealer_projects?.[id] ?? null;
            return next;
          });
        }
      })
      .catch(() => {
        // **Recorded as failed, and NOT retried.** Dropping the ids from `asked`
        // so a later render could try again looked generous and was a request
        // storm: an API without this route -- an older build, a proxy, anything
        // answering 404 -- failed every call, every cell re-asked on every
        // render, and the table sat on "…" for ever while hammering the server.
        //
        // `false` is the fourth state, distinct from `undefined` (not asked),
        // `null` (asked, no name on record) and a string. It draws as "name
        // unavailable", which is the truth: the lookup did not answer, so this
        // is not a subject without a name.
        setNames((current) => {
          const next = { ...current };
          for (const id of users) next[`user:${id}`] = false;
          for (const id of dealers) next[`dealer:${id}`] = false;
          for (const id of projects) next[`project:${id}`] = false;
          return next;
        });
        if (forDealers.length) {
          setDealerProjects((current) => {
            const next = { ...current };
            for (const id of forDealers) next[id] = false;
            return next;
          });
        }
      });
  }, [baseUrl]);

  const want = useCallback(
    (kind, id) => {
      const key = `${kind}:${id}`;
      if (!id || asked.current.has(key)) return;
      asked.current.add(key);
      const bucket = {
        user: "users",
        dealer: "dealers",
        project: "projects",
        dealerProject: "dealerProjects",
      }[kind];
      if (!bucket) return;
      pending.current[bucket].add(String(id));
      window.clearTimeout(timer.current);
      timer.current = window.setTimeout(flush, BATCH_MS);
    },
    [flush],
  );

  // A repointed API is a different corpus and a different CRM: the cache cannot
  // survive it.
  useEffect(() => {
    setNames({});
    setDealerProjects({});
    asked.current = new Set();
    pending.current = {
      users: new Set(), dealers: new Set(), projects: new Set(), dealerProjects: new Set(),
    };
  }, [baseUrl]);

  useEffect(() => () => window.clearTimeout(timer.current), []);

  const value = useMemo(
    () => ({
      names,
      dealerProjects,
      want,
      openSubject: (kind, id) => id && setOpen({ kind, id: String(id) }),
    }),
    [names, dealerProjects, want],
  );

  return (
    <SubjectContext.Provider value={value}>
      {children}
      {open && (
        <SubjectPeek
          kind={open.kind}
          id={open.id}
          baseUrl={baseUrl}
          onClose={() => setOpen(null)}
          onNavigate={onNavigate}
        />
      )}
    </SubjectContext.Provider>
  );
}

export function useSubject() {
  // Not an error when absent: a page rendered outside the provider (a test, a
  // story) should draw its fallback labels rather than throw.
  return (
    useContext(SubjectContext)
    || { names: {}, dealerProjects: {}, want: () => {}, openSubject: () => {} }
  );
}

/**
 * The name of one subject, resolved lazily.
 *
 * Returns the label to draw, which is the name when it is known and the
 * fallback while it is not. Never empty.
 */
export function useSubjectName(kind, id, given) {
  const { names, want } = useSubject();
  useEffect(() => {
    if (!given && id) want(kind, id);
  }, [kind, id, given, want]);
  if (given) return given;
  if (!id) return "";
  // Three states, and none of them prints the number.
  //
  //   undefined  not asked yet, or in flight -- a placeholder, because the
  //              obvious fallback (`user 4666`) put the number on screen for
  //              the second before the name arrived, which is exactly what a
  //              screen showing names is not supposed to do
  //   null       asked, and the CRM has no name for this id
  //   string     the name
  //
  // `null` does not occur in the current corpus -- all 205 field users in our
  // records resolve -- but an id can outlive an employee record, and the honest
  // sentence for that is not a number.
  const found = names[`${kind}:${id}`];
  if (found) return found;
  // The lookup answered and had no name for this id.
  if (found === null) return kind === "user" ? "name not on record" : "unnamed dealer";
  // The lookup itself failed -- see the catch in `flush`. Not the same sentence:
  // "no name on record" is a fact about the subject, this is a fact about us.
  if (found === false) return "name unavailable";
  return "…";
}

/**
 * A subject's name, as the thing you click to see everything about them.
 *
 * `name` short-circuits the lookup where the row already carries one — several
 * endpoints do return `dealer_name`, and asking again for what is already in
 * hand would be a request per page for nothing.
 */
function SubjectName({ kind, id, name, className = "" }) {
  const { openSubject } = useSubject();
  const label = useSubjectName(kind, id, name);
  if (!id && !name) return <span className="text-muted-foreground">—</span>;
  return (
    <button
      type="button"
      onClick={(event) => {
        // Inside a table row that opens its own overlay on click.
        event.stopPropagation();
        openSubject(kind, id);
      }}
      title={`${label} · ${kind === "user" ? "employee" : "dealer"} ${id}`}
      className={`text-left underline decoration-dotted decoration-muted-foreground/50
        underline-offset-2 hover:decoration-primary hover:text-primary rounded
        focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring/40
        ${className}`}
    >
      {label}
    </button>
  );
}

/**
 * The CRM project a row is about, by name.
 *
 * Two ways in, and the difference matters:
 *
 *   `id`        the row carries a `project_id` -- a floor reading, a stage
 *               detection. Unambiguous: that IS the site, and it is named.
 *   `dealerId`  the row carries only an account. A project is then a guess,
 *               and how bad a guess depends entirely on the account: every one
 *               of 33 IHB accounts sampled had exactly one project, and dealer
 *               2242885 has **276**. So one is named only when it is the only
 *               one; otherwise the cell says how many there are, which is true
 *               and explains itself.
 *
 * An account with no project at all is the ordinary case, not a fault -- 27 of
 * 60 sampled are dealers and masons with no IHB site -- and draws a dash.
 */
export function ProjectName({ id, dealerId, name, className = "" }) {
  const { names, dealerProjects, want } = useSubject();

  useEffect(() => {
    if (name) return;
    if (id) want("project", id);
    else if (dealerId) want("dealerProject", dealerId);
  }, [id, dealerId, name, want]);

  if (name) return <span className={className}>{name}</span>;

  if (id) {
    const found = names[`project:${id}`];
    if (found) return <span className={className}>{found}</span>;
    if (found === null) {
      return <span className="text-muted-foreground">unnamed project</span>;
    }
    if (found === false) {
      return <span className="text-muted-foreground">unavailable</span>;
    }
    return <span className="text-muted-foreground">…</span>;
  }

  if (!dealerId) return <span className="text-muted-foreground">—</span>;
  const mapped = dealerProjects[String(dealerId)];
  if (mapped === undefined) return <span className="text-muted-foreground">…</span>;
  if (mapped === false) return <span className="text-muted-foreground">unavailable</span>;
  if (mapped === null) return <span className="text-muted-foreground">—</span>;
  if ((mapped.projects || 0) > 1) {
    // Naming one of 276 would read as "this row is about that site", which is
    // a claim nothing on the row supports.
    return (
      <span className="text-muted-foreground" title="This account has more than one CRM project">
        {count(mapped.projects)} projects
      </span>
    );
  }
  return <span className={className}>{mapped.name || "unnamed project"}</span>;
}

/**
 * A subject's name as PLAIN TEXT, with no click.
 *
 * For the places a button cannot go: inside a grid tile, which is itself a
 * button, and inside a `<select><option>`, which may hold no elements at all.
 * Nested buttons are invalid HTML and the browser silently drops the inner one,
 * so those callers get the label without the affordance rather than a control
 * that looks clickable and is not.
 */
export function SubjectLabel({ kind, id, name, fallback = "—" }) {
  const label = useSubjectName(kind, id, name);
  return <>{label || fallback}</>;
}

/** One dealer, by name. The number is the title and the overlay, never the cell. */
export function DealerName({ id, name, className }) {
  return <SubjectName kind="dealer" id={id} name={name} className={className} />;
}

/** One field employee, by name. */
export function UserName({ id, name, className }) {
  return <SubjectName kind="user" id={id} name={name} className={className} />;
}

/**
 * Everything about one subject, without leaving the screen you are on.
 *
 * The short form of the History page: who they are, how much of their filing
 * this service has examined, and the five most recent visits. The full history
 * is one press away — this exists so that following a name out of a worklist
 * does not cost you the worklist.
 *
 * **It states what it has not looked at**, exactly as the History page does.
 * Four counts beside a person's name, with no denominator, read as a verdict on
 * that person; ingestion has covered a few thousand photographs against 3.3M
 * CRM rows, so the ratio is the fact that keeps the rest honest.
 */
export function SubjectPeek({ kind, id, baseUrl, onClose, onNavigate }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    getHistory(baseUrl, kind, id, { limit: 5 }, controller.signal)
      .then((body) => setData(body))
      .catch((exc) => {
        if (exc.name !== "AbortError") setError(exc.message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [baseUrl, kind, id]);

  const subject = kind === "dealer" ? data?.dealer : data?.user;
  const coverage = data?.coverage;
  const known = coverage?.known !== false;
  const visits = coverage?.visits ?? subject?.visits ?? 0;
  const examined = coverage?.examined ?? 0;
  const flagged = coverage?.flagged ?? 0;
  // Two shapes, deliberately: a field employee carries `label` (the server
  // builds it, so a nameless id still reads as something), a dealer carries
  // `dealer_name` and nothing else. Reading `label` for both is what made this
  // overlay title itself "dealer 233126662" while the row it opened from was
  // showing the name perfectly well.
  const label =
    kind === "dealer"
      ? subject?.dealer_name || "unnamed dealer"
      : subject?.label || "name not on record";

  return (
    <Modal
      open
      onClose={onClose}
      maxWidth="720px"
      title={
        <span className="flex items-center gap-2 flex-wrap min-w-0">
          <span className="text-sm font-semibold text-foreground truncate">{label}</span>
          {/* The kind, not the number. The id is the key this overlay was opened
              with and is still in the tooltip on the name that opened it; a
              screen that shows names does not print the number beside them. */}
          <Chip label="subject">{kind === "user" ? "field employee" : "dealer"}</Chip>
          {kind === "user" && subject?.active === true && <Badge word="clear">active</Badge>}
          {flagged > 0 && <Badge word="flagged">{count(flagged)} flagged</Badge>}
        </span>
      }
      aside={
        onNavigate ? (
          <GhostButton
            size="sm"
            title="Open the full history for this subject"
            onClick={() => {
              onClose?.();
              onNavigate("history", { subject: { kind, id: String(id), label } });
            }}
          >
            Full history →
          </GhostButton>
        ) : null
      }
    >
      {loading && (
        <div className="py-12 grid place-items-center gap-3 text-muted-foreground">
          <Spinner className="w-5 h-5" />
          <span className="text-xs">Reading the record.</span>
        </div>
      )}
      {!loading && error && <Notice tone="bad">{error}</Notice>}

      {!loading && !error && (
        <div className="flex flex-col gap-4">
          <div className="flex items-center gap-2 flex-wrap">
            {subject?.code && kind === "user" && <Chip label="code">{subject.code}</Chip>}
            {subject?.first_visit && (
              <span className="text-[11px] text-muted-foreground">
                filing since {shortDate(subject.first_visit)}
                {subject.last_visit ? ` · last ${shortDate(subject.last_visit)}` : ""}
              </span>
            )}
          </div>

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
              note="at intake"
            />
            <Stat
              label="Flagged"
              value={known ? count(flagged) : "—"}
              note="fraud or suspected"
              tone={flagged > 0 ? "danger" : "muted"}
            />
          </StatRow>

          <span className="text-[11px] text-muted-foreground leading-relaxed">
            {!known
              ? "The record database could not be read, so what has been examined is not known."
              : examined === 0
                ? `No photograph of ${label}'s ${count(visits)} visits has been through the `
                  + "pipeline, so this service has nothing to say about them either way."
                : examined > visits
                  ? `${count(examined)} photographs examined; the CRM lists ${count(visits)} `
                    + "visit(s) in the window this service reads, so some belong outside it."
                  : `${count(examined)} of ${count(visits)} filed visits have been examined `
                    + "here. An empty flag count describes those and nothing else."}
          </span>

          {(data?.visits || []).length > 0 && (
            <div className="flex flex-col gap-1.5">
              <Eyebrow>The five most recent</Eyebrow>
              <div className="divide-y divide-divider border-y border-divider">
                {data.visits.map((row) => (
                  <div
                    key={row.dh_id}
                    className="py-2 flex items-center justify-between gap-3 min-w-0"
                  >
                    <span className="flex items-center gap-2 min-w-0">
                      <span className="font-mono text-[11px] text-muted-foreground shrink-0">
                        {dayOnly(row.visit_date)}
                      </span>
                      <span className="text-xs text-foreground/85 truncate">
                        {kind === "user" ? (
                          row.dealer_name ? (
                            row.dealer_name
                          ) : (
                            <DealerName id={row.dealer_id} />
                          )
                        ) : row.user_label ? (
                          row.user_label
                        ) : (
                          <UserName id={row.post_user} />
                        )}
                      </span>
                    </span>
                    <span className="text-[11px] text-muted-foreground shrink-0">
                      {row.stage === "not_examined" ? "not looked at" : row.stage_detail}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      )}
    </Modal>
  );
}
