/**
 * Turned away — the photos that never entered the corpus.
 *
 * The front door runs before a photo is worth embedding: one small model call
 * decides whether it is legible, of construction, not a selfie, and shows the
 * whole building. A refusal leaves no vector, no questionnaire and no scene row,
 * so `image_intake` is the only place it exists at all — without this screen a
 * photo that was sent back looks exactly like one nobody ever submitted.
 *
 * Opens on the refusals, because that is what anybody comes here for. Accepts are
 * one click away and are not padding: three of the five rules are POLICY rather
 * than fact, and how often a rule fired is only half of whether it is set right —
 * the other half is what the photos that passed looked like.
 */
import { useCallback, useEffect, useState } from "react";

import DataTable, { nextSort } from "../components/DataTable.jsx";
import {
  Badge,
  Chip,
  GhostButton,
  ImageFrame,
  Modal,
  Notice,
  Pager,
  Section,
  Segmented,
  Stat,
  StatRow,
  fieldClass,
} from "../components/ui.jsx";
import { getIntakeChecks, intakePhotoUrl } from "../api.js";
import { EMPTY, count, humanize, shortDate, usd } from "../lib/format.js";

const PAGE = 25;

const VERDICTS = [
  { value: "reupload", label: "Turned away" },
  { value: "accept", label: "Let through" },
  { value: "", label: "Everything" },
];

/** `accept` is outlined, never a tick: it means no rule fired, not that the
 *  photo is good. `error` is its own state — neither accepted nor refused. */
const VERDICT_TONE = { reupload: "flagged", accept: "clear", error: "none" };
const VERDICT_WORD = { reupload: "Turned away", accept: "Let through", error: "Check failed" };

/** Which layer decided. The free look at the bytes costs nothing; the model does. */
const STAGE_WORD = { quality: "local look", model: "model", disabled: "off" };

// What a refusal is scanned for, and nothing else. The model's name, its
// confidence, what the call cost and what the free local look measured are all
// on the row — they are in the overlay, where somebody arguing about one
// refusal needs them. In the table they were four columns of machinery that
// pushed the photograph and the reason off the side of the screen.
const COLUMNS = [
  ["verdict", "badge", "Verdict"],
  ["primary_reason", "id", "Why"],
  ["stage", "id", "Decided by"],
  ["checked_at", "date", "Checked"],
  ["dealer_id", "id", "Dealer"],
  ["source_url", "id", "Photo"],
  ["message", "id", "Message"],
];

/** Where one check's picture comes from, or null when there is none to draw. */
function photoSrc(check, baseUrl) {
  if (check.has_photo) return intakePhotoUrl(baseUrl, check.intake_id);
  return check.source_url || null;
}

/**
 * One check's photograph at a fixed height, or a dash.
 *
 * `object-cover` and a fixed height rather than `contain`: this is a row in a
 * scan, and a column where every picture is a different shape is a column the
 * eye cannot run down. The overlay shows the whole frame uncropped, which is
 * where the framing actually has to be judged.
 */
function Thumb({ check, baseUrl, height = 32 }) {
  const src = photoSrc(check, baseUrl);
  if (!src) return <span className="text-muted-foreground">{EMPTY}</span>;
  return (
    <img
      src={src}
      alt=""
      loading="lazy"
      style={{ height: `${height}px` }}
      className="w-auto max-w-20 rounded-sm border border-border bg-subtle object-cover"
    />
  );
}

/**
 * The same rows as tiles: the photograph first, the verdict over it.
 *
 * A different question from the table's. The table is for *finding* a row —
 * sorted, filtered, every field on it. This is for reading a refusal RULE: two
 * dozen photographs at once is how you see that `building_incomplete` is firing
 * on ordinary site shots, and no column of text shows that.
 *
 * `auto-fill` rather than a fixed count, so the wall reflows instead of
 * scrolling sideways on a narrow window.
 */
function PhotoGrid({ checks, baseUrl, onOpen, emptyMessage }) {
  if (!checks.length) {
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
      {checks.map((check) => {
        const src = photoSrc(check, baseUrl);
        return (
          <button
            key={check.intake_id}
            type="button"
            onClick={() => onOpen(check.intake_id)}
            title={check.primary_reason || check.verdict || ""}
            className="group flex flex-col gap-1.5 p-0 rounded-lg border border-border bg-card
              overflow-hidden text-left cursor-pointer transition-colors
              hover:border-primary/50 focus-visible:outline-none focus-visible:border-ring
              focus-visible:ring-[3px] focus-visible:ring-ring/40"
          >
            <div className="relative w-full aspect-4/3 bg-subtle overflow-hidden">
              {src ? (
                <img
                  src={src}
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
                <Badge word={VERDICT_TONE[check.verdict || "error"] || "none"}>
                  {VERDICT_WORD[check.verdict || "error"] || humanize(check.verdict)}
                </Badge>
              </span>
            </div>
            <span className="px-2 pb-2 flex flex-col gap-px min-w-0">
              <span className="font-mono text-[11px] text-foreground/85 truncate">
                {check.primary_reason || "no rule fired"}
              </span>
              <span className="text-[10px] text-muted-foreground truncate">
                {shortDate(check.checked_at)}
              </span>
            </span>
          </button>
        );
      })}
    </div>
  );
}

/** One `label: value` line, drawn only when there is a value. */
function Line({ label, children }) {
  if (children === null || children === undefined || children === "") return null;
  return (
    <div className="flex items-baseline justify-between gap-3 py-1 border-b border-divider last:border-0">
      <span className="text-[11px] text-muted-foreground">{label}</span>
      <span className="font-mono text-[11px] text-foreground/85 text-right">{children}</span>
    </div>
  );
}

function yesNo(value) {
  if (value === null || value === undefined) return null;
  return value ? "yes" : "no";
}

/**
 * One check, opened from its row: the photograph, and everything read off it.
 *
 * **The photograph is only here when a link was kept.** A check on an uploaded
 * file records no `source_url` — the bytes were read, judged and dropped, which
 * is what makes a refusal cost one small call and leave nothing behind. So the
 * frame says so rather than showing a broken image, and the readings underneath
 * are the whole of what survives for those.
 */
function CheckDetail({ check, onClose, baseUrl }) {
  if (!check) return null;
  const accepted = check.verdict === "accept";
  return (
    <Modal
      open
      onClose={onClose}
      maxWidth="820px"
      title={
        <span className="flex items-center gap-3 min-w-0">
          <Badge word={VERDICT_TONE[check.verdict || "error"] || "none"}>
            {VERDICT_WORD[check.verdict || "error"] || humanize(check.verdict)}
          </Badge>
          <span className="font-mono text-xs text-muted-foreground truncate">
            {check.primary_reason || (accepted ? "no rule fired" : EMPTY)}
          </span>
        </span>
      }
    >
      <div className="grid grid-cols-1 sm:grid-cols-[minmax(200px,280px)_minmax(0,1fr)] gap-5">
        <div className="flex flex-col gap-2 min-w-0">
          {/* The kept thumbnail first, and the original link only as a fallback:
              a refused upload has no link at all, and where there IS one the
              thumbnail still loads without a round trip to S3. */}
          <ImageFrame
            src={
              check.has_photo
                ? intakePhotoUrl(baseUrl, check.intake_id)
                : check.source_url || ""
            }
            alt=""
            maxHeight="340px"
          />
          {check.source_url ? (
            <a
              href={check.source_url}
              target="_blank"
              rel="noreferrer"
              className="font-mono text-[10px] text-primary hover:underline break-all"
            >
              {check.source_url}
            </a>
          ) : check.has_photo ? (
            <span className="text-[11px] text-muted-foreground">
              Uploaded as a file. This is the thumbnail kept at check time.
            </span>
          ) : (
            <span className="text-[11px] text-muted-foreground">
              No photo kept — this check was taken before thumbnails were stored.
            </span>
          )}
        </div>

        <div className="flex flex-col gap-4 min-w-0">
          {check.reasons?.length > 0 && (
            <div className="flex flex-col gap-1">
              <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                Rules tripped
              </span>
              <div className="flex flex-wrap gap-1.5">
                {check.reasons.map((rule) => (
                  <Badge key={rule} word={rule === check.primary_reason ? "flagged" : "none"}>
                    {humanize(rule)}
                  </Badge>
                ))}
              </div>
            </div>
          )}

          <div>
            <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
              What the model read
            </span>
            <Line label="legibility">{check.legibility}</Line>
            <Line label="anything in frame">{yesNo(check.frame_has_content)}</Line>
            <Line label="shows construction">{yesNo(check.shows_construction)}</Line>
            <Line label="selfie framing">{check.selfie_framing}</Line>
            <Line label="building framing">{check.building_framing}</Line>
            <Line label="confidence">
              {check.confidence === null || check.confidence === undefined
                ? null
                : check.confidence.toFixed(4)}
            </Line>
            <Line label="note">{check.intake_note}</Line>
          </div>

          <div>
            <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
              The free local look
            </span>
            <Line label="verdict">{check.quality_status}</Line>
            <Line label="why">{check.quality_reason}</Line>
            <Line label="blur">
              {check.quality_blur === null || check.quality_blur === undefined
                ? null
                : check.quality_blur.toFixed(1)}
            </Line>
            <Line label="brightness">
              {check.quality_brightness === null || check.quality_brightness === undefined
                ? null
                : check.quality_brightness.toFixed(1)}
            </Line>
            <Line label="pixels">{check.quality_pixels}</Line>
          </div>

          <div className="flex flex-wrap gap-1.5">
            <Chip label="decided by">{STAGE_WORD[check.stage] || check.stage || EMPTY}</Chip>
            <Chip label="checked">{shortDate(check.checked_at)}</Chip>
            {check.dealer_id && <Chip label="dealer">{check.dealer_id}</Chip>}
            {check.dh_id && <Chip label="visit">{check.dh_id}</Chip>}
            {check.intake_model && <Chip label="model">{check.intake_model}</Chip>}
            {check.total_tokens ? <Chip label="tokens">{count(check.total_tokens)}</Chip> : null}
            <Chip label="cost">{usd(check.cost_usd || 0, 6)}</Chip>
            {check.truncated && <Badge word="near">answer was cut off</Badge>}
          </div>

          {check.message && (
            <p className="m-0 text-xs text-foreground/85 border-l-2 border-border pl-3">
              {check.message}
            </p>
          )}
        </div>
      </div>
    </Modal>
  );
}

export default function IntakeLogPage({ baseUrl, live, revision }) {
  const [checks, setChecks] = useState([]);
  const [total, setTotal] = useState(0);
  const [verdictMix, setVerdictMix] = useState([]);
  const [enabled, setEnabled] = useState(true);
  const [saving, setSaving] = useState(true);
  const [reasonMix, setReasonMix] = useState([]);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");

  const [verdict, setVerdict] = useState("reupload");
  const [reason, setReason] = useState("");
  const [dealerId, setDealerId] = useState("");
  const [offset, setOffset] = useState(0);
  const [sort, setSort] = useState({ key: null, dir: "desc" });
  // The row whose photograph and readings are open. Held by id rather than by the
  // object, so a refresh behind the overlay reopens the fresh row instead of
  // pinning the one that was on screen when it was clicked.
  const [openId, setOpenId] = useState(null);
  // Table or wall. Kept in localStorage because it is a reading preference, not
  // a filter — somebody who works in the grid should not have to choose it again
  // every time they come back to the screen.
  const [view, setView] = useState(
    () => window.localStorage.getItem("vv.intakeView") || "list",
  );
  useEffect(() => window.localStorage.setItem("vv.intakeView", view), [view]);

  const load = useCallback(
    (signal) => {
      if (!live) return;
      getIntakeChecks(
        baseUrl,
        {
          limit: PAGE,
          offset,
          verdict: verdict || undefined,
          reason: reason || undefined,
          dealer_id: dealerId.trim() || undefined,
        },
        signal,
      )
        .then((body) => {
          setChecks(body.checks || []);
          setTotal(body.total || 0);
          setVerdictMix(body.verdict_mix || []);
          setReasonMix(body.reason_mix || []);
          setEnabled(body.enabled !== false);
          setSaving(body.saving !== false);
          setMessage(body.message || "");
          setError("");
        })
        .catch((exc) => {
          if (exc.name !== "AbortError") setError(exc.message);
        });
    },
    [baseUrl, live, offset, verdict, reason, dealerId],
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

  const byVerdict = Object.fromEntries(verdictMix.map((one) => [one.verdict, one.checks]));
  const refused = byVerdict.reupload || 0;
  const accepted = byVerdict.accept || 0;
  const errored = byVerdict.error || 0;
  const checked = refused + accepted + errored;
  const spent = checks.reduce((sum, row) => sum + (row.cost_usd || 0), 0);

  // Anything narrowing the list away from what it opens on. `reason` is included
  // even though nothing on screen sets it any more: the API still takes it, and a
  // filter that cannot be cleared is worse than one that cannot be set.
  const filtered = verdict !== "reupload" || Boolean(reason) || Boolean(dealerId.trim());

  function clearFilters() {
    setVerdict("reupload");
    setReason("");
    setDealerId("");
    setOffset(0);
  }

  const rows = checks.map((row) => ({
    ...row,
    verdict: row.verdict || "error",
    primary_reason: row.primary_reason || EMPTY,
    stage: STAGE_WORD[row.stage] || row.stage || EMPTY,
  }));

  const columns = COLUMNS.map((column) => {
    if (column[0] === "verdict") {
      return [
        ...column.slice(0, 3),
        (row) => (
          <Badge word={VERDICT_TONE[row.verdict] || "none"}>
            {VERDICT_WORD[row.verdict] || humanize(row.verdict)}
          </Badge>
        ),
      ];
    }
    // The photograph itself rather than its link. A row is 44px, so the frame is
    // 32 — enough to tell a shop front from a house going up, which is the
    // question this screen is scanned for, and small enough that the table is
    // still a table.
    if (column[0] === "source_url") {
      return [
        ...column.slice(0, 3),
        (row) => <Thumb check={row} baseUrl={baseUrl} height={32} />,
      ];
    }
    return column;
  });

  return (
    <div className="flex flex-col gap-6">
      <StatRow min="130px" size="sm">
        <Stat
          label="Turned away"
          value={count(refused)}
          note="never entered the corpus"
          tone={refused > 0 ? "danger" : "default"}
        />
        <Stat label="Let through" value={count(accepted)} note="no rule fired" />
        <Stat label="Check failed" value={count(errored)} note="neither" tone="muted" />
        <Stat
          label="Refused"
          value={checked ? `${Math.round((refused / checked) * 100)}%` : EMPTY}
          note="of everything checked"
        />
      </StatRow>

      {/* One button per refusal rule, with how often it fired. No heading: the
          words on the buttons say what they are, and the row sits directly under
          the counters it breaks down. */}
      {reasonMix.length > 0 && (
        <Section bodyLayout="flex flex-wrap gap-2">
          {reasonMix.map((one) => {
            const on = reason === one.reason;
            return (
              <GhostButton
                key={one.reason}
                size="sm"
                active={on}
                onClick={() => {
                  setReason(on ? "" : one.reason);
                  setOffset(0);
                }}
              >
                {humanize(one.reason)} · {count(one.checks)}
              </GhostButton>
            );
          })}
        </Section>
      )}

      <Section
        title="Every check"
        aside={<span className="text-xs text-muted-foreground">{count(total)} row(s)</span>}
        bodyless
      >
        <div className="px-6 py-3.5 border-b border-divider flex flex-wrap items-center gap-3">
          <Segmented
            options={VERDICTS}
            value={verdict}
            onChange={(next) => {
              setVerdict(next);
              setOffset(0);
            }}
          />
          <input
            value={dealerId}
            onChange={(event) => {
              setDealerId(event.target.value);
              setOffset(0);
            }}
            placeholder="dealer number"
            spellCheck="false"
            className={`${fieldClass} w-40`}
          />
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
          <span className="ml-auto text-[11px] text-muted-foreground font-mono">
            {usd(spent, 6)} on this page
          </span>
        </div>

        {!enabled && (
          <div className="px-6 pt-4">
            <Notice tone="warn">
              Front door is off. Set <strong>INTAKE_ENABLED</strong> — nothing new is written.
            </Notice>
          </div>
        )}
        {!saving && (
          <div className="px-6 pt-4">
            <Notice tone="warn">{message || "Nothing is being kept."}</Notice>
          </div>
        )}
        {error && (
          <div className="px-6 pt-4">
            <Notice tone="bad">{error}</Notice>
          </div>
        )}

        {view === "grid" ? (
          <div className="max-h-[60vh] overflow-y-auto scroll-thin">
            <PhotoGrid
              checks={checks}
              baseUrl={baseUrl}
              onOpen={setOpenId}
              emptyMessage={
                saving
                  ? "Nothing checked yet."
                  : "Nothing is being kept, so there is nothing to show."
              }
            />
          </div>
        ) : (
          <DataTable
            columns={columns}
            rows={rows}
            sort={sort}
            onSort={(key) => setSort((current) => nextSort(current, key))}
            onSelectRow={(row) => setOpenId(row.intake_id)}
            rowKey={(row) => row.intake_id}
            maxHeight="60vh"
            plain
            emptyMessage={
              saving
                ? "Nothing checked yet."
                : "Nothing is being kept, so there is nothing to show."
            }
          />
        )}

        <div className="px-6 py-3.5 border-t border-divider flex items-center justify-between gap-3 flex-wrap">
          <span className="text-[11px] text-muted-foreground">
            One row per check, not per photo — a retaken photo is checked again.
          </span>
          {/* The range stays: the page numbers say WHERE you are, not how much
              of the whole this page is, and on a filtered list that second
              number is the one being read. */}
          <span className="ml-auto mr-2 text-[11px] text-muted-foreground tabular-nums shrink-0">
            {total ? `${offset + 1}–${Math.min(offset + PAGE, total)} of ${count(total)}` : null}
          </span>
          <Pager
            total={total}
            limit={PAGE}
            offset={offset}
            onOffset={setOffset}
          />
        </div>
      </Section>

      <CheckDetail
        check={checks.find((row) => row.intake_id === openId) || null}
        baseUrl={baseUrl}
        onClose={() => setOpenId(null)}
      />
    </div>
  );
}
