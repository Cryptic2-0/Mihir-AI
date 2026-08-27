/**
 * Verdict — a worklist of flagged photo pairs, with an overlay for the open row.
 *
 * The table carries what you need to find a row; the overlay carries the rest.
 * The four possible findings are defined once, server-side, in
 * `app/core/verdict_model.FLAG_RULES` — this file never names a reason. Both
 * filters are applied in SQL (`flagged` and `flag` on `GET /compare`), never to
 * the page, and the counters are deliberately not narrowed by them.
 *
 * An empty verdict column is not a pass. It means nothing on the row said
 * otherwise, and the column says so in words rather than drawing a tick.
 *
 * Each fact is stated once. The flag detail is the model's sentence about this
 * row; `judgement.summary` is assembled from that same sentence plus the chips,
 * so it is drawn only when there is no flag detail above it to repeat.
 */
import { useCallback, useEffect, useMemo, useState } from "react";

import DataTable, { nextSort } from "../components/DataTable.jsx";
import JudgementPanel from "../components/JudgementPanel.jsx";
import {
  ApprovalButtons,
  Badge,
  Chip,
  Field,
  GhostButton,
  ImageFrame,
  Modal,
  Notice,
  Section,
  Segmented,
  Select,
  Stat,
  StatRow,
  fieldClass,
} from "../components/ui.jsx";
import { clearApproval, deleteVerdict, getVerdicts, setApproval } from "../api.js";
import { count, days, dayOnly, metres, shortDate } from "../lib/format.js";

const PAGE = 25;
const BADGES_IN_A_CELL = 2;

const SHOW = [
  { value: "flagged", label: "Needs a look" },
  { value: "all", label: "Everything" },
];

const ANY_REASON = { value: "", label: "Any of the four" };

const APPROVAL_WORD = { true: "Approved", false: "Disapproved" };

/** The label under the buttons, and the sortable word in the Decision column. */
function approvalLabel(approved) {
  return approved === true || approved === false ? APPROVAL_WORD[approved] : null;
}

function columns(render) {
  return [
    ["flags", "badge", "Verdict", render.flags],
    // The model's own sentence about the first flag: what decides which row to open.
    ["why", "text", "Why"],
    ["uploaded", "date", "Uploaded"],
    ["dealer_id", "id", "Dealer"],
    ["post_user", "id", "Logged by"],
    // A person's own tick or cross, apart from the model's verdict. Last because
    // it is the one column a reviewer acts on rather than reads.
    ["approval_label", "text", "Decision", render.approval],
  ];
}

/**
 * One saved verdict as a row. `uploaded` is the later of the two visit dates —
 * the upload being reviewed. `flags` is the labels, because the table sorts and
 * builds its tooltip from the cell value; the objects ride along as `flag_list`.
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
    flags: flags.map((flag) => flag.label).join(" · "),
    flag_list: flags,
    why: flags.find((flag) => flag.detail)?.detail || null,
    // `approved` itself stays a real boolean or null, so the buttons can tell
    // true, false and undecided apart.
    approval_label: approvalLabel(verdict.approved),
  };
}

function Shot({ url, place, day, user }) {
  return (
    <figure className="flex flex-col gap-2 min-w-0 m-0">
      <span className="text-[11px] font-semibold text-muted-foreground">{place}</span>
      <ImageFrame src={url} alt={`Visit photograph, ${day || "undated"}`} ratio="3/4" maxHeight="300px" />
      <div className="flex flex-wrap gap-1.5">
        <Chip label="on">{dayOnly(day)}</Chip>
        {user && <Chip label="by">{user}</Chip>}
      </div>
    </figure>
  );
}

/** The open row: the reasons in full, the two photographs, the facts behind them. */
function Details({ row, onClose, onRemove, removing, onApprove, onDisapprove, onClearApproval, approving }) {
  if (!row) return null;
  const flags = row.flag_list || [];
  const facts = [
    row.similarity_pct != null && ["alike", `${row.similarity_pct}%`],
    row.days_apart != null && ["taken", days(row.days_apart)],
    row.distance_m != null && ["apart", metres(row.distance_m)],
    row.dealer_id && ["dealer", row.dealer_id],
    row.same_user === false && ["logged by", "two different people"],
  ].filter(Boolean);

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
        <div className="flex items-center gap-3">
          {/* A person's own decision, apart from the flags above. Pressing the
              side already on clears it. */}
          <div className="flex flex-col items-end gap-1">
            <span className="text-[10px] uppercase tracking-wide text-muted-foreground">
              {approvalLabel(row.approved) || "Not decided"}
            </span>
            <ApprovalButtons
              value={row.approved}
              busy={approving === row.comparison_id}
              onApprove={() => onApprove(row)}
              onDisapprove={() => onDisapprove(row)}
              onClear={() => onClearApproval(row)}
            />
          </div>
          <GhostButton size="sm" onClick={() => onRemove(row)} title="Remove from list">
            {removing ? "Removing…" : "Remove"}
          </GhostButton>
        </div>
      }
    >
      {/* The label only where it disambiguates: with one flag the badge in the
          title already named it. `flag.reason` is never drawn — it is a constant
          per rule, so it says nothing about this row the label has not said. */}
      {flags.length > 0 ? (
        <div className="flex flex-col gap-3">
          {flags.map((flag) => (
            <div key={flag.key} className="flex flex-col gap-1 border-l-2 border-primary/40 pl-3">
              {flags.length > 1 && (
                <span className="text-sm font-semibold text-foreground">{flag.label}</span>
              )}
              {flag.detail && (
                <span className="text-sm text-foreground/85 leading-relaxed">{flag.detail}</span>
              )}
            </div>
          ))}
        </div>
      ) : (
        <p className="m-0 text-xs text-muted-foreground leading-relaxed">
          Nothing flagged. Not proof the visit is genuine — none of the four checks found
          anything in these photos or nearby records.
        </p>
      )}

      <div className="grid grid-cols-2 gap-5">
        <Shot url={row.left_url} place="First" day={row.left_visit_date} user={row.left_post_user} />
        <Shot url={row.right_url} place="Second" day={row.right_visit_date} user={row.right_post_user} />
      </div>

      <div className="flex flex-wrap gap-1.5">
        {facts.map(([label, value]) => (
          <Chip key={label} label={label}>
            {value}
          </Chip>
        ))}
        {row.same_dealer === false && (
          <span className="inline-flex items-center h-6 px-2 rounded-full text-[11px] font-semibold bg-destructive/10 text-destructive">
            filed against two different dealers
          </span>
        )}
      </div>

      {/* The rest of what the model decided: how sure it is of the fraud call,
          what the site is at, how long it has been at it, and the one-word
          readings. The same component Side by side draws, off the saved row —
          a reviewer who learned to read it there must not have to learn it
          again here.

          `hideRestated` only where the flags above already printed it: `summary`
          is assembled from the stage, the progress note and the model's own
          sentence, and `progress_note` IS the flag detail verbatim. With nothing
          flagged there is no such heading, so both stay. */}
      <JudgementPanel
        judgement={row.judgement}
        band={row.band}
        verdict={row.verdict}
        decidedBy={row.decided_by}
        hideRestated={flags.length > 0}
      />

      {row.note && (
        <p className="m-0 text-xs text-foreground/85 leading-relaxed border-l-2 border-border pl-3">
          {row.note}
          {row.reviewer && <span className="text-muted-foreground"> — {row.reviewer}</span>}
        </p>
      )}

      {!row.comparable && row.reasons?.length > 0 && (
        <Notice tone="warn">{row.reasons.join("; ")}</Notice>
      )}

      <div className="pt-3 border-t border-divider text-[11px] text-muted-foreground flex flex-wrap gap-x-4">
        <span>Checked {shortDate(row.compared_at)}</span>
        {row.approved != null && (
          <span>
            {row.approved ? "approved" : "disapproved"}
            {row.approved_by && ` by ${row.approved_by}`}
            {row.approved_at && ` · ${shortDate(row.approved_at)}`}
          </span>
        )}
      </div>
    </Modal>
  );
}

export default function VerdictPage({ baseUrl, live, revision, onChanged }) {
  // Opens on the work, not the archive: `flagged` is the question this screen asks.
  const [filters, setFilters] = useState({ show: "flagged", reason: "", dealerId: "", offset: 0 });
  const [data, setData] = useState({ rows: [], total: 0, flagMix: [], flaggedTotal: 0, saving: true });
  const [sort, setSort] = useState({ key: null, dir: "desc" });
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [removing, setRemoving] = useState("");
  // Which row is mid tick-or-cross, by id. One at a time, like `removing`.
  const [approving, setApproving] = useState("");
  // By id, not the row object: a remove re-reads the page and an object would go stale.
  const [openId, setOpenId] = useState("");

  const { show, reason, dealerId, offset } = filters;
  // A reason IS a flag, so picking one implies `flagged` and `all` clears it. The
  // two controls therefore cannot be put into a state that contradicts itself.
  const narrow = (patch) =>
    setFilters((current) => {
      const next = { ...current, ...patch, offset: patch.offset ?? 0 };
      if (next.reason) next.show = "flagged";
      if (next.show === "all") next.reason = "";
      return next;
    });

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
          // Omitted rather than false for `all`: false asks for the rows raising no reason.
          flagged: show === "flagged" ? true : undefined,
          flag: reason || undefined,
          dealer_id: dealerId.trim() || undefined,
        },
        signal,
      )
        .then((body) =>
          setData({
            rows: (body.verdicts || []).map(toRow),
            total: body.total || 0,
            flagMix: body.flag_mix || [],
            flaggedTotal: body.flagged_total || 0,
            saving: body.saving !== false,
          }),
        )
        .catch((exc) => {
          if (exc.name !== "AbortError") setError(exc.message);
        })
        .finally(() => setLoading(false));
    },
    [baseUrl, live, offset, show, reason, dealerId],
  );

  useEffect(() => {
    const controller = new AbortController();
    // Debounced: the dealer box fires this on every keystroke.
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
      load(); // Re-read: a page of 25 minus one is 24 plus whatever moved up.
      onChanged?.();
    } catch (exc) {
      setError(exc.message);
    } finally {
      setRemoving("");
    }
  }

  // Patches the approval fields onto the matching row in place, never a full
  // re-read: the server answers with a `ComparisonVerdict`, not this screen's
  // flattened row, so only the fields drawn here are lifted out of it.
  function applyApproval(comparisonId, patch) {
    setData((current) => ({
      ...current,
      rows: current.rows.map((row) =>
        row.comparison_id === comparisonId
          ? {
              ...row,
              approved: patch.approved ?? null,
              approved_by: patch.approved_by ?? null,
              approved_at: patch.approved_at ?? null,
              approval_label: approvalLabel(patch.approved ?? null),
            }
          : row,
      ),
    }));
  }

  async function decide(row, approved) {
    if (approving) return;
    setApproving(row.comparison_id);
    try {
      applyApproval(row.comparison_id, await setApproval(baseUrl, row.comparison_id, approved));
    } catch (exc) {
      setError(exc.message);
    } finally {
      setApproving("");
    }
  }

  async function clearDecision(row) {
    if (approving) return;
    setApproving(row.comparison_id);
    try {
      await clearApproval(baseUrl, row.comparison_id);
      applyApproval(row.comparison_id, { approved: null, approved_by: null, approved_at: null });
    } catch (exc) {
      setError(exc.message);
    } finally {
      setApproving("");
    }
  }

  const { rows, total, flagMix, flaggedTotal, saving } = data;
  const open = useMemo(() => rows.find((row) => row.comparison_id === openId) || null, [rows, openId]);
  const chosen = flagMix.find((one) => one.key === reason) || null;

  // Labels and counts as sent, so the dropdown, the verdict column and the
  // counters are the same strings out of FLAG_RULES. The count rides in the
  // label so an empty table under a selected reason doesn't read as a fault.
  const reasonOptions = useMemo(
    () => [ANY_REASON, ...flagMix.map((one) => ({ value: one.key, label: `${one.label} (${count(one.rows)})` }))],
    [flagMix],
  );

  const render = useMemo(
    () => ({
      // Drawn here rather than by the table's `badge` kind: a row can carry several.
      flags: (row) => {
        const flags = row.flag_list || [];
        if (!flags.length) return <Badge word="clear">Nothing flagged</Badge>;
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
      approval: (row) => (
        <ApprovalButtons
          size="sm"
          value={row.approved}
          busy={approving === row.comparison_id}
          onApprove={() => decide(row, true)}
          onDisapprove={() => decide(row, false)}
          onClear={() => clearDecision(row)}
        />
      ),
    }),
    // `baseUrl` too: the handlers close over it, and a memo keyed only on
    // `approving` would hand a stale base URL to a press made after a repoint.
    [approving, baseUrl],
  );

  // A queue emptied by the reason filter has to say which reason: "Nothing needs
  // a look" under a dropdown reading PPE not worn is the wrong statement.
  const emptyMessage = chosen
    ? `No rows raising “${chosen.label}”. Reset the reason to see the rest.`
    : show === "flagged"
      ? "Nothing needs a look. Switch to Everything for the full list."
      : "Nothing checked yet. Compare two photos and record a verdict, or leave Auto watch running.";

  return (
    <div className="flex flex-col gap-6">
      {/* Counted across the whole table, so they don't move while paging or
          filtering — and each tile sets the same state the dropdown does. */}
      <StatRow min="160px">
        <Stat
          label="Needs a look"
          value={count(flaggedTotal)}
          note="rows with a reason"
          tone={flaggedTotal > 0 ? "danger" : "default"}
          active={show === "flagged" && !reason}
          onClick={() => narrow({ show: "flagged", reason: "" })}
        />
        {flagMix.map((one) => (
          <Stat
            key={one.key}
            label={one.label}
            value={count(one.rows)}
            tone="muted"
            note={reason === one.key ? "showing only these" : undefined}
            active={reason === one.key}
            // Pressing the one already on turns it off: a control you can enter
            // and not leave is a trap.
            onClick={() => narrow({ reason: reason === one.key ? "" : one.key })}
          />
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
        {/* Warmed a shade off the card, so the controls read as one band rather
            than as the top of the table. */}
        <div className="px-6 py-4 border-b border-divider bg-primary/3 flex flex-wrap items-start gap-4">
          <Field label="Show me" hint="Flagged rows only, or everything checked." className="max-w-xs">
            <Segmented options={SHOW} value={show} onChange={(next) => narrow({ show: next })} className="w-full" />
          </Field>
          <Field
            label="Which reason"
            hint={chosen ? chosen.reason || "Rows raising this reason only." : "All four, or narrow to one."}
            className="max-w-xs"
          >
            <Select value={reason} options={reasonOptions} onChange={(next) => narrow({ reason: next })} />
          </Field>
          <Field label="One dealer only" hint="Blank shows every dealer." className="max-w-xs">
            <input
              value={dealerId}
              onChange={(event) => narrow({ dealerId: event.target.value })}
              placeholder="dealer number"
              spellCheck="false"
              className={fieldClass}
            />
          </Field>
        </div>

        {!live && (
          <div className="px-6 pt-4">
            <Notice tone="warn">Not connected — nothing to show.</Notice>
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
              Not being saved — no record database configured. Checks run but aren't kept until one is set.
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
          emptyMessage={emptyMessage}
        />

        <div className="px-6 py-3.5 border-t border-divider flex items-center justify-between gap-3 flex-wrap">
          <span className="text-[11px] text-muted-foreground leading-relaxed max-w-[80ch]">
            Click a row for photos and details. Empty verdict isn't a pass — just means none of the
            four checks found anything.
          </span>
          {total > PAGE && (
            <div className="flex items-center gap-2 shrink-0">
              <GhostButton
                size="sm"
                onClick={() => narrow({ offset: Math.max(0, offset - PAGE) })}
                active={offset > 0}
              >
                Newer
              </GhostButton>
              <span className="text-[11px] text-muted-foreground tabular-nums">
                {count(offset + 1)}–{count(Math.min(offset + PAGE, total))} of {count(total)}
              </span>
              <GhostButton
                size="sm"
                onClick={() => narrow({ offset: offset + PAGE < total ? offset + PAGE : offset })}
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
        onApprove={(row) => decide(row, true)}
        onDisapprove={(row) => decide(row, false)}
        onClearApproval={clearDecision}
        approving={approving}
      />
    </div>
  );
}
