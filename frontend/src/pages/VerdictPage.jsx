/**
 * Verdict: a worklist of four possible findings, and a page on top for the rest.
 *
 * **The table shows what you need to find the row. The overlay shows everything
 * else.** That split is the whole screen. This used to be twenty stacked cards,
 * each carrying two photographs, a model paragraph, a chip row and a fourteen-field
 * panel — which is the right amount of detail for the one row somebody is working
 * on and far too much for the nineteen they are scrolling past to reach it.
 *
 * ─── The verdict column has four possible answers, and no others ─────────────
 *
 *   Same photograph      one picture filed against two visits
 *   Not progressing      the site is no further on than the earlier photographs
 *   PPE not worn         work is going on and the equipment is not being worn
 *   Too blurred to read  there is nothing in the photograph to read
 *
 * **None of those words are decided here.** `app/core/verdict_model.FLAG_RULES` is
 * the one definition; the API computes each row's flags from it and sends them with
 * their labels. So the SQL that narrows the table to the flagged rows, the counters
 * above it and the words in the column cannot drift apart — and a fifth reason is
 * one edit on the server and none here.
 *
 * A row can carry several. They come back worst-first and are drawn in that order.
 *
 * **An empty verdict column is not a pass.** It means nothing on the row said
 * otherwise, which is the honest ceiling on two photographs and their neighbours,
 * and the column says so in those words rather than drawing a tick.
 *
 * ─── Why it opens flagged ────────────────────────────────────────────────────
 *
 * Because that is the question. Every other screen in this app is a log you go and
 * read; this is a queue of work, and a queue that opens on everything ever recorded
 * asks a reviewer to filter before they can start. `Everything` is one press away
 * for the times somebody wants to check what was *not* flagged.
 *
 * The filter is applied in the database, not to the page — see the `flagged`
 * parameter on `GET /compare`. Twenty rows with three flagged ones in them is not a
 * page of three flagged rows, and paging over that difference skips work silently.
 *
 * The counters are deliberately NOT narrowed by the filter: they answer "how much
 * work is there", and a count that moved with the filter would only ever tell a
 * reviewer what they had just selected.
 *
 * Newest first, because the row somebody wants is the one just recorded.
 */
import { useCallback, useEffect, useMemo, useState } from "react";

import DataTable, { nextSort } from "../components/DataTable.jsx";
import {
  Badge,
  Chip,
  Field,
  GhostButton,
  ImageFrame,
  Modal,
  Notice,
  Section,
  Segmented,
  Stat,
  StatRow,
  fieldClass,
} from "../components/ui.jsx";
import JudgementPanel from "../components/JudgementPanel.jsx";
import { deleteVerdict, getVerdicts } from "../api.js";
import { count, days, dayOnly, humanize, metres, shortDate } from "../lib/format.js";

/** How many to draw at once. Rows are cheap now — no photographs until one is opened. */
const PAGE = 25;

/** The one filter. Two values, and it opens on the first. */
const SHOW = [
  { value: "flagged", label: "Needs a look" },
  { value: "all", label: "Everything" },
];

/** How many reason badges fit in a cell before the rest become a count. */
const BADGES_IN_A_CELL = 2;

/**
 * The columns. Five, and each one is a question a reviewer asks of every row.
 *
 * `plain` on the table, so the stored field name is not printed under the heading:
 * on the wide tables that subtitle is what lets an engineer and a reviewer talk
 * about the same column, and on a five-column worklist it is machinery on a screen
 * whose whole point is that it shows none.
 */
function columns(render) {
  return [
    ["flags", "badge", "Verdict", render.flags],
    // The model's own sentence about the first flag, cut to the cell. Not a
    // summary of the row: a reviewer scanning twenty of these is deciding which
    // one to open, and "the same bare frame as three weeks ago" decides that
    // where "Not progressing" alone does not.
    ["why", "text", "Why"],
    ["uploaded", "date", "Uploaded"],
    ["dealer_id", "id", "Dealer"],
    ["post_user", "id", "Logged by"],
  ];
}

/**
 * One saved verdict as a table row.
 *
 * `uploaded` is the later of the two visit dates, and that is the upload being
 * reviewed: a pair is a new photograph checked against an older one, so the newer
 * date is the thing that just came in. Both dates are on screen in the overlay,
 * because which one is which is exactly the question on a reused photograph.
 */
function toRow(verdict) {
  const left = verdict.left_visit_date || "";
  const right = verdict.right_visit_date || "";
  const newerIsRight = right >= left;
  const flags = verdict.flags || [];
  return {
    ...verdict,
    uploaded: (newerIsRight ? right : left) || null,
    post_user: (newerIsRight ? verdict.right_post_user : verdict.left_post_user) || null,
    // The cell's value is the LABELS, and the objects sit beside it under another
    // name. The table sorts and builds its tooltip out of the value it is given,
    // and an array of objects sorts as "[object Object]" and hovers as the same —
    // so what it is given is the words, and the renderer reads the rest.
    flags: flags.map((flag) => flag.label).join(" · "),
    flag_list: flags,
    why: flags.find((flag) => flag.detail)?.detail || null,
  };
}

/** One photograph, with what the visit table says under it. */
function Shot({ url, place, day, user }) {
  return (
    <div className="flex flex-col gap-2 min-w-0">
      <span className="text-[11px] font-semibold text-muted-foreground">{place}</span>
      <ImageFrame
        src={url}
        alt={`Visit photograph, ${day || "undated"}`}
        ratio="3/4"
        maxHeight="300px"
      />
      <div className="flex flex-wrap gap-1.5">
        <Chip label="on">{dayOnly(day)}</Chip>
        {user && <Chip label="by">{user}</Chip>}
      </div>
    </div>
  );
}

/**
 * The page on top: everything the table left out, for the one row being worked on.
 *
 * The reasons lead, then the two photographs, then the model's own words, then
 * everything it read. In that order because a reviewer opening this has already
 * seen the flag and is here to check it — so what they need first is the claim in
 * full, and the pictures to check it against.
 */
function Details({ row, onClose, onRemove, removing }) {
  if (!row) return null;
  const judgement = row.judgement || {};
  const flags = row.flag_list || [];

  return (
    <Modal
      open
      onClose={onClose}
      title={
        <div className="flex items-center gap-1.5 flex-wrap min-w-0">
          {flags.length ? (
            flags.map((flag) => (
              <Badge key={flag.key} word="flagged">
                {flag.label}
              </Badge>
            ))
          ) : (
            <Badge word="clear">Nothing flagged</Badge>
          )}
        </div>
      }
      aside={
        <GhostButton size="sm" onClick={() => onRemove(row)} title="Take this off the list">
          {removing ? "Removing…" : "Remove"}
        </GhostButton>
      }
    >
      {/* ── the reasons, in full ─────────────────────────────────────────────── */}
      {flags.length > 0 ? (
        <div className="flex flex-col gap-3">
          {flags.map((flag) => (
            <div key={flag.key} className="flex flex-col gap-1 border-l-2 border-primary/40 pl-3">
              <span className="text-sm font-semibold text-foreground">{flag.label}</span>
              <span className="text-xs text-muted-foreground leading-relaxed">{flag.reason}</span>
              {flag.detail && (
                <span className="text-sm text-foreground/85 leading-relaxed">
                  {flag.which ? `${humanize(flag.which)} photograph: ` : ""}
                  {flag.detail}
                </span>
              )}
            </div>
          ))}
        </div>
      ) : (
        <p className="m-0 text-xs text-muted-foreground leading-relaxed">
          Nothing here was flagged. That is not a finding that the visit was genuine — it
          means none of the four things this service looks for was found in these two
          photographs or in what is filed near them.
        </p>
      )}

      {/* ── the two photographs ─────────────────────────────────────────────── */}
      <div className="grid grid-cols-2 gap-5">
        <Shot
          url={row.left_url}
          place="First"
          day={row.left_visit_date}
          user={row.left_post_user}
        />
        <Shot
          url={row.right_url}
          place="Second"
          day={row.right_visit_date}
          user={row.right_post_user}
        />
      </div>

      {/* ── the facts that make a finding legible ───────────────────────────── */}
      <div className="flex flex-wrap gap-1.5">
        {row.similarity_pct !== null && row.similarity_pct !== undefined && (
          <Chip label="alike">{row.similarity_pct}%</Chip>
        )}
        {row.days_apart !== null && row.days_apart !== undefined && (
          <Chip label="taken">{days(row.days_apart)}</Chip>
        )}
        {row.distance_m !== null && row.distance_m !== undefined && (
          <Chip label="apart">{metres(row.distance_m)}</Chip>
        )}
        {row.dealer_id && <Chip label="dealer">{row.dealer_id}</Chip>}
        {row.same_dealer === false && (
          <span className="inline-flex items-center gap-1.5 h-6 px-2 rounded-full text-[11px] font-semibold bg-destructive/10 text-destructive">
            filed against two different dealers
          </span>
        )}
        {row.same_user === false && <Chip label="logged by">two different people</Chip>}
      </div>

      {judgement.summary && (
        <p className="m-0 text-sm text-foreground/85 leading-relaxed border-l-2 border-border pl-3">
          {judgement.summary}
        </p>
      )}

      {row.note && (
        <p className="m-0 text-xs text-foreground/85 leading-relaxed border-l-2 border-border pl-3">
          {row.note}
          {row.reviewer && <span className="text-muted-foreground"> — {row.reviewer}</span>}
        </p>
      )}

      {!row.comparable && row.reasons?.length > 0 && (
        <Notice tone="warn">{row.reasons.join("; ")}</Notice>
      )}

      {/* Everything the model read, including its own fraud call. Below the four
          reasons because it explains them rather than competing with them. */}
      <div className="-mx-6">
        <JudgementPanel
          judgement={judgement}
          band={row.band}
          verdict={row.verdict}
          decidedBy={row.decided_by}
        />
      </div>

      {/* When it was decided. Last and small: it is not the finding. */}
      <div className="pt-3 border-t border-divider text-[11px] text-muted-foreground leading-relaxed flex flex-wrap gap-x-4 gap-y-1">
        <span>Checked {shortDate(row.compared_at)}</span>
        {row.first_saved_at && row.first_saved_at !== row.compared_at && (
          <span>first recorded {shortDate(row.first_saved_at)}</span>
        )}
        <span>the two photographs are {humanize(row.verdict).toLowerCase()}</span>
      </div>
    </Modal>
  );
}

export default function VerdictPage({ baseUrl, live, revision, onChanged }) {
  const [rows, setRows] = useState([]);
  const [total, setTotal] = useState(0);
  const [flagMix, setFlagMix] = useState([]);
  const [flaggedTotal, setFlaggedTotal] = useState(0);
  const [saving, setSaving] = useState(true);
  // Opens on the work, not on the archive. See the header.
  const [show, setShow] = useState("flagged");
  const [dealerId, setDealerId] = useState("");
  const [offset, setOffset] = useState(0);
  const [sort, setSort] = useState({ key: null, dir: "desc" });
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [removing, setRemoving] = useState("");
  // Which row the overlay is showing, by id — not the row object. A remove
  // re-reads the page, and holding the object would leave a stale copy open.
  const [openId, setOpenId] = useState("");

  const load = useCallback(
    (signal) => {
      if (!live) return;
      setLoading(true);
      setError("");
      getVerdicts(
        baseUrl,
        {
          limit: PAGE,
          offset,
          // Narrowed in SQL over the whole table, never on the page — see the
          // header. Omitted entirely for `all`, which is not the same as false:
          // false would ask for the rows raising NO reason.
          flagged: show === "flagged" ? true : undefined,
          dealer_id: dealerId.trim() || undefined,
        },
        signal,
      )
        .then((body) => {
          setRows((body.verdicts || []).map(toRow));
          setTotal(body.total || 0);
          setFlagMix(body.flag_mix || []);
          setFlaggedTotal(body.flagged_total || 0);
          setSaving(body.saving !== false);
        })
        .catch((exc) => {
          if (exc.name !== "AbortError") setError(exc.message);
        })
        .finally(() => setLoading(false));
    },
    [baseUrl, live, offset, show, dealerId],
  );

  useEffect(() => {
    const controller = new AbortController();
    // Debounced, because the dealer box fires this on every keystroke.
    const timer = window.setTimeout(() => load(controller.signal), 250);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [load, revision]);

  async function remove(row) {
    if (removing) return;
    setRemoving(row.comparison_id);
    try {
      await deleteVerdict(baseUrl, row.comparison_id);
      setOpenId("");
      // Re-read rather than splice: a page of twenty-five with one removed is
      // twenty-four plus whatever moved up into it, and guessing is worse than
      // one more local query.
      load();
      onChanged?.();
    } catch (exc) {
      setError(exc.message);
    } finally {
      setRemoving("");
    }
  }

  const open = useMemo(
    () => rows.find((row) => row.comparison_id === openId) || null,
    [rows, openId],
  );

  // The verdict cell. Drawn here rather than by the table's `badge` kind, because
  // the value is a list and a row can carry more than one finding.
  const render = useMemo(
    () => ({
      flags: (row) => {
        const flags = row.flag_list || [];
        if (!flags.length) {
          // Outlined, never a tick. Nothing said otherwise is not a pass.
          return <Badge word="clear">Nothing flagged</Badge>;
        }
        const shown = flags.slice(0, BADGES_IN_A_CELL);
        const rest = flags.length - shown.length;
        return (
          <span className="inline-flex items-center gap-1.5">
            {shown.map((flag) => (
              <Badge key={flag.key} word="flagged">
                {flag.label}
              </Badge>
            ))}
            {rest > 0 && <span className="text-[11px] text-muted-foreground">+{rest} more</span>}
          </span>
        );
      },
    }),
    [],
  );

  return (
    <div className="flex flex-col gap-6">
      {/* The work, then what it is made of. Counted across the whole table, so
          these do not move while somebody pages or filters. */}
      <StatRow min="160px">
        <Stat
          label="Needs a look"
          value={count(flaggedTotal)}
          note="rows with a reason"
          tone={flaggedTotal > 0 ? "danger" : "default"}
        />
        {flagMix.map((one) => (
          <Stat key={one.key} label={one.label} value={count(one.rows)} tone="muted" />
        ))}
      </StatRow>

      <Section
        title="What has been checked"
        aside={
          <div className="flex items-center gap-2">
            <span className="text-xs text-muted-foreground">
              {loading ? "reading…" : `${count(total)} shown`}
            </span>
            <GhostButton size="sm" onClick={() => load()}>
              Refresh
            </GhostButton>
          </div>
        }
        bodyless
      >
        <div className="px-6 py-4 border-b border-divider flex flex-wrap items-end gap-4">
          <Field
            label="Show me"
            hint="Only the rows with something to look at, or everything that has been checked."
            className="max-w-xs"
          >
            <Segmented
              options={SHOW}
              value={show}
              onChange={(next) => {
                setShow(next);
                setOffset(0);
              }}
              className="w-full"
            />
          </Field>
          <Field label="One dealer only" hint="Leave it blank for every dealer." className="max-w-xs">
            <input
              value={dealerId}
              onChange={(event) => {
                setDealerId(event.target.value);
                setOffset(0);
              }}
              placeholder="dealer number"
              spellCheck="false"
              className={fieldClass}
            />
          </Field>
        </div>

        {!live && (
          <div className="px-6 pt-4">
            <Notice tone="warn">Nothing is answering, so there is nothing to show.</Notice>
          </div>
        )}
        {error && (
          <div className="px-6 pt-4">
            <Notice tone="bad">{error}</Notice>
          </div>
        )}
        {!saving && (
          <div className="px-6 pt-4">
            <Notice tone="warn">
              Nothing is being kept — there is no record database configured, so a check is
              answered and then forgotten. This list will stay empty until one is set.
            </Notice>
          </div>
        )}

        <DataTable
          plain
          columns={columns(render)}
          rows={rows}
          sort={sort}
          onSort={(key) => setSort((current) => nextSort(current, key))}
          onSelectRow={(row) => setOpenId(row.comparison_id)}
          rowKey={(row, index) => row.comparison_id || index}
          maxHeight="60vh"
          emptyMessage={
            show === "flagged"
              ? "Nothing needs a look. Switch to Everything to see what has been checked."
              : "Nothing has been checked yet. Put two photographs side by side and record the answer, or leave Auto watch running."
          }
        />

        <div className="px-6 py-3.5 border-t border-divider flex items-center justify-between gap-3 flex-wrap">
          <span className="text-[11px] text-muted-foreground leading-relaxed max-w-[80ch]">
            Click a row for the photographs and everything behind the finding. An empty
            verdict is not a pass — it means none of the four things this looks for was
            found, which is a different statement from the visit being genuine.
          </span>
          {total > PAGE && (
            <div className="flex items-center gap-2 shrink-0">
              <GhostButton
                size="sm"
                onClick={() => setOffset((current) => Math.max(0, current - PAGE))}
                active={offset > 0}
              >
                Newer
              </GhostButton>
              <span className="text-[11px] text-muted-foreground tabular-nums">
                {count(offset + 1)}–{count(Math.min(offset + PAGE, total))} of {count(total)}
              </span>
              <GhostButton
                size="sm"
                onClick={() => setOffset((current) => (current + PAGE < total ? current + PAGE : current))}
                active={offset + PAGE < total}
              >
                Older
              </GhostButton>
            </div>
          )}
        </div>
      </Section>

      <Details
        row={open}
        onClose={() => setOpenId("")}
        onRemove={remove}
        removing={Boolean(removing)}
      />
    </div>
  );
}
