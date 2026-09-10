/**
 * Decoy upload: make a visit photo arrive, so Auto watch has something to do.
 *
 * ─── Why this screen exists ──────────────────────────────────────────────────
 *
 * **Auto watch cannot be demonstrated.** It picks up visit photos as the CRM
 * files them, and the CRM files them when a field user logs a visit — which
 * nobody here can make happen. On a quiet afternoon that screen sits on "waiting
 * for the first upload" and there is nothing on it to tell a watcher working
 * perfectly from one that is broken.
 *
 * This screen is the missing half. Paste a visit photo link, press the button,
 * and a row lands in a stand-in table the service owns; the watcher is pointed at
 * that table and picks it up on its next check, seconds later.
 *
 * ─── What is real about it, and what is not ──────────────────────────────────
 *
 * **Only the arrival is staged.** Everything after it is the ordinary pipeline:
 * the circle drawn where the photo was actually taken, the photos actually filed
 * near it, the same comparison, the same verdict, saved to the same place. So
 * paste a **real** visit photo link and the finding is a real finding — it shows
 * up on **Verdict** beside every other one, marked as the watcher's.
 *
 * A link from somewhere else is filable and will simply have no neighbours.
 *
 * ─── What the button commits to ──────────────────────────────────────────────
 *
 * Filing is free. The money is spent when the watcher reaches the row, at up to
 * the per-upload ceiling Auto watch states — which is why **Start watching it**
 * is a switch and not an assumption. Off, the row waits and the count of waiting
 * rows is on screen.
 */
import { useCallback, useEffect, useRef, useState } from "react";

import {
  Badge,
  Chip,
  Field,
  GhostButton,
  Notice,
  PrimaryButton,
  Section,
  Stat,
  StatRow,
  Toggle,
  fieldClass,
} from "../components/ui.jsx";
import DataTable, { nextSort } from "../components/DataTable.jsx";
import { DealerName } from "../components/Subject.jsx";
import {
  clearDecoyUploads,
  deleteDecoyUpload,
  fileDecoyUpload,
  getDecoyUploads,
  getWatcherStatus,
  stopWatcher,
} from "../api.js";
import { EMPTY, count, shortDate, shortUrl, usd } from "../lib/format.js";

/** How often to ask what the watcher is doing while it is on the decoy table. */
const STATUS_EVERY_MS = 2000;

/** And how often to re-read the filed rows. A database query, so slower. */
const ROWS_EVERY_MS = 4000;

const PAGE = 50;

/**
 * The finding, in the Verdict screen's own words.
 *
 * Copied rather than shared on purpose: a reviewer who learned to read a flag
 * there must not have to learn it again here, and `no_evidence` stays outlined
 * because "nothing said fraud" is not a finding that the visit was genuine.
 */
const FLAG_TONE = {
  fraud: "flagged",
  suspected: "near",
  no_evidence: "clear",
  indeterminate: "none",
};

const FLAG_WORD = {
  fraud: "Flagged",
  suspected: "Suspected",
  no_evidence: "Nothing found",
  indeterminate: "Cannot tell",
};

const STATUS_WORD = {
  done: ["clear", "went through"],
  no_circle: ["none", "nothing to compare"],
  stopped: ["near", "ceiling stopped it"],
  failed: ["flagged", "failed"],
};

/** One filed row, flattened so the table can sort on what the watcher concluded. */
function toRow(upload) {
  const run = upload.run || null;
  return {
    ...upload,
    run_status: run?.status || null,
    worst_fraud: run?.worst_fraud || null,
    compared: run?.compared ?? null,
    cost_usd: run?.cost_usd ?? null,
    __upload: upload,
  };
}

export default function DecoyPage({
  baseUrl,
  live,
  onChanged,
  revision,
  returnTo,
  onReturn,
  onNavigate,
}) {
  const [status, setStatus] = useState(null);
  const [uploads, setUploads] = useState([]);
  const [total, setTotal] = useState(0);
  const [pending, setPending] = useState(0);
  const [enabled, setEnabled] = useState(true);
  const [saving, setSaving] = useState(true);
  const [listMessage, setListMessage] = useState("");

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [said, setSaid] = useState("");

  // The form. `lookup` reads the visit behind the link and fills the rest in;
  // the three overrides are for the link the CRM has no row for, and for the
  // deliberate "what if this had been taken thirty kilometres away".
  const [url, setUrl] = useState("");
  // A photograph off this machine rather than a link. The two are alternatives:
  // whichever is set is what gets filed, and picking a file clears the link so
  // the form cannot say two things at once.
  const [file, setFile] = useState(null);
  // Run it whatever account it lands on, and let it borrow a real dealer and a
  // real fix when it has none. On by default for a file, because a photograph
  // off a phone has neither and without them the watcher records `no_circle`
  // and stops before anything is compared.
  const [force, setForce] = useState(true);
  const [lookup, setLookup] = useState(true);
  const [start, setStart] = useState(true);
  const [overriding, setOverriding] = useState(false);
  const [dealerId, setDealerId] = useState("");
  const [latitude, setLatitude] = useState("");
  const [longitude, setLongitude] = useState("");
  const [note, setNote] = useState("");
  const [radius, setRadius] = useState(300);

  const [sort, setSort] = useState({ key: null, dir: "desc" });

  const running = Boolean(status?.running);
  const onDecoy = running && status?.source === "decoy";
  const onLive = running && status?.source !== "decoy";

  const loadUploads = useCallback(
    (signal) => {
      if (!live) return;
      getDecoyUploads(baseUrl, { limit: PAGE }, signal)
        .then((body) => {
          setUploads(body.uploads || []);
          setTotal(body.total || 0);
          setPending(body.pending || 0);
          setEnabled(body.enabled !== false);
          setSaving(body.saving !== false);
          setListMessage(body.message || "");
          // The list carries the live status, so one poll keeps both current.
          if (body.watcher) setStatus(body.watcher);
          setError("");
        })
        .catch((exc) => {
          if (exc.name !== "AbortError") setError(exc.message);
        });
    },
    [baseUrl, live],
  );

  const loadStatus = useCallback(
    (signal) => {
      if (!live) return;
      getWatcherStatus(baseUrl, signal)
        .then((body) => {
          setStatus(body);
          setError("");
        })
        .catch((exc) => {
          if (exc.name !== "AbortError") setError(exc.message);
        });
    },
    [baseUrl, live],
  );

  useEffect(() => {
    const controller = new AbortController();
    loadUploads(controller.signal);
    return () => controller.abort();
  }, [loadUploads, revision]);

  useEffect(() => {
    const controller = new AbortController();
    loadStatus(controller.signal);
    return () => controller.abort();
  }, [loadStatus]);

  // ── The two clocks, and they only tick while something is being watched ────
  const statusRef = useRef(loadStatus);
  const rowsRef = useRef(loadUploads);
  statusRef.current = loadStatus;
  rowsRef.current = loadUploads;

  useEffect(() => {
    if (!running || !live) return undefined;
    const fast = window.setInterval(() => statusRef.current(), STATUS_EVERY_MS);
    const slow = window.setInterval(() => rowsRef.current(), ROWS_EVERY_MS);
    return () => {
      window.clearInterval(fast);
      window.clearInterval(slow);
    };
  }, [running, live]);

  async function send() {
    if (busy || (!url.trim() && !file)) return;
    setBusy(true);
    setError("");
    setSaid("");
    try {
      const body = await fileDecoyUpload(baseUrl, {
        // Sent as multipart the moment a File is in here — `form()` builds a
        // FormData, and a File appended to one is an upload. The endpoint takes
        // either, and refuses only when neither is given.
        file: file || undefined,
        url: url.trim() || undefined,
        force,
        lookup,
        start,
        // Only sent when the override panel is open. An empty box is not an
        // answer — it is a field nobody filled in — and sending it would blank
        // what the lookup found.
        dealer_id: overriding ? dealerId.trim() || undefined : undefined,
        latitude: overriding && latitude !== "" ? latitude : undefined,
        longitude: overriding && longitude !== "" ? longitude : undefined,
        note: note.trim() || undefined,
        radius_m: start ? radius : undefined,
      });
      setStatus(body.watcher);
      setSaid(body.message || "");
      setUrl("");
      loadUploads();
      // Verdicts start landing on the other screens the moment it is picked up.
      onChanged?.();
      // Somebody who came here from the Workflow screen came to file a photo and
      // then watch it go through. Leaving them on this list would be leaving the
      // errand half done -- so go back, and let that screen read the row that
      // now exists. Only when a screen actually asked to be returned to.
      if (returnTo && onReturn) onReturn(returnTo);
    } catch (exc) {
      setError(exc.message);
    } finally {
      setBusy(false);
    }
  }

  async function stop() {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      setStatus(await stopWatcher(baseUrl));
      loadUploads();
      onChanged?.();
    } catch (exc) {
      setError(exc.message);
    } finally {
      setBusy(false);
    }
  }

  async function remove(dhId) {
    setError("");
    try {
      await deleteDecoyUpload(baseUrl, dhId);
      loadUploads();
    } catch (exc) {
      setError(exc.message);
    }
  }

  async function clearAll() {
    if (!window.confirm("Remove every filed photo from the list? Verdicts already reached stay.")) {
      return;
    }
    setError("");
    try {
      await clearDecoyUploads(baseUrl);
      loadUploads();
    } catch (exc) {
      setError(exc.message);
    }
  }

  const rows = uploads.map(toRow);
  const checked = total - pending;

  /**
   * A row with no run is one of TWO things, and calling both "waiting" is a lie.
   *
   * The watcher starts *from now* by default: the watermark is set to the newest
   * upload, so only photographs filed after that moment are ever looked at (see
   * `auto_watch.py` — "from now (the default)"). It then advances the watermark
   * past every row it sees, processed or skipped. So a row whose `dh_id` is at or
   * below the watermark has been passed over permanently — the watcher is not
   * going to come back for it, and telling somebody it is "waiting to be picked
   * up" leaves them watching a queue that will never move.
   *
   * Null watermark means the watcher has not said yet, and then "waiting" is the
   * honest answer rather than a claim in either direction.
   */
  const watermark = status?.watermark ?? null;
  const passedOver = (row) =>
    onDecoy && watermark !== null && row.dh_id !== null && row.dh_id !== undefined
      && Number(row.dh_id) <= Number(watermark);
  // What the watcher genuinely still has to do, as opposed to what merely has no
  // run row. `status.behind` is the watcher's own count of the same thing.
  const stillComing = rows.filter((row) => !row.run_status && !passedOver(row)).length;
  const strandedCount = rows.filter((row) => !row.run_status && passedOver(row)).length;

  // The first column carries the link and the remove control; the rest is what
  // the watcher made of the row.
  const columns = [
    [
      "dh_id",
      "id",
      "Filed as",
      (row) => (
        <span className="flex items-center gap-2 min-w-0">
          <span className="font-mono text-[11px] text-muted-foreground">{row.dh_id}</span>
          <GhostButton size="sm" onClick={() => remove(row.dh_id)} title="Take it off the list">
            Remove
          </GhostButton>
          {/* The same photograph, followed through the whole pipeline -- the same
              handover Verdict, Stage detection and Turned away offer.

              Handed over as a LINK and not a corpus id, because this table has
              not got one: it is keyed by `dh_id`, and a photograph has no
              `image_id` until it has been READ. The server resolves the link
              against the comparisons and then the intake log, which keeps the
              browser out of the business of guessing which corpus row a link
              belongs to.

              Only once the watcher has run it. Before that there is genuinely
              nothing to follow, and offering the link would promise a pipeline
              that has not happened. */}
          {onNavigate && row.run_status && row.source_url && (
            <GhostButton
              size="sm"
              title="Follow this photograph through the pipeline"
              onClick={() =>
                onNavigate("workflow", {
                  subject: {
                    source_url: row.source_url,
                    comparison_ids: row.run?.comparison_ids || [],
                    label: `Decoy ${row.dh_id}`,
                  },
                })
              }
            >
              Workflow →
            </GhostButton>
          )}
        </span>
      ),
    ],
    [
      "run_status",
      "badge",
      "Outcome",
      (row) => {
        if (!row.run_status) {
          if (passedOver(row)) {
            return (
              <span
                className="text-[11px] text-muted-foreground"
                title={`The watcher is past this one — its watermark is ${watermark}. `
                  + "It starts from the newest upload, so anything filed before it "
                  + "started is never looked at. Re-file it to have it checked."}
              >
                passed over
              </span>
            );
          }
          return (
            <span className="text-[11px] text-muted-foreground">
              {onDecoy ? "waiting to be picked up" : "not checked yet"}
            </span>
          );
        }
        const found = STATUS_WORD[row.run_status];
        return found ? <Badge word={found[0]}>{found[1]}</Badge> : <Badge word="none">{row.run_status}</Badge>;
      },
    ],
    [
      "worst_fraud",
      "badge",
      "Finding",
      (row) =>
        row.worst_fraud ? (
          <Badge word={FLAG_TONE[row.worst_fraud] || "none"}>
            {FLAG_WORD[row.worst_fraud] || "Not judged"}
          </Badge>
        ) : (
          <span className="text-[11px] text-muted-foreground">{EMPTY}</span>
        ),
    ],
    ["compared", "num", "Compared against"],
    ["cost_usd", "num", "Cost"],
    ["dealer_id", "id", "Dealer", (row) => (
      <DealerName id={row.dealer_id} name={row.dealer_name} />
    )],
    [
      "source_url",
      "id",
      "Photo",
      (row) => (
        <a
          href={row.source_url}
          target="_blank"
          rel="noreferrer"
          title={row.source_url}
          className="font-mono text-[11px] text-primary hover:underline"
        >
          {shortUrl(row.source_url)}
        </a>
      ),
    ],
    ["filled_from", "id", "Filled from"],
    ["visit_date", "date", "Visited"],
    ["filed_at", "date", "Filed"],
    ["location", "id", "Where"],
    ["note", "id", "Note"],
  ];

  return (
    <div className="flex flex-col gap-6">
      {/* Said before they fill the form, not after they are moved: a screen that
          navigates away without warning reads as having lost the page. */}
      {strandedCount > 0 && (
        <Notice tone="warn">
          {count(strandedCount)} upload{strandedCount === 1 ? "" : "s"} on the list below
          {strandedCount === 1 ? " was" : " were"} filed before the watcher started, so it
          never looked at {strandedCount === 1 ? "it" : "them"} and never will — its watermark
          is {watermark}. They are marked <em>passed over</em>, not waiting. File the photo
          again to have it checked, or remove the row.
        </Notice>
      )}
      {returnTo && (
        <Notice tone="warn">
          Filing one from here goes back to the workflow screen, so the photograph can be
          watched through the pipeline it has just been put into.
        </Notice>
      )}
      <div className="grid grid-cols-1 xl:grid-cols-[minmax(340px,420px)_minmax(0,1fr)] gap-6 items-start">
        {/* ── The form ─────────────────────────────────────────────────────── */}
        <Section
          title="Make a photo arrive"
          aside={
            onDecoy ? (
              <Badge word="near">watching this</Badge>
            ) : (
              <span className="text-xs text-muted-foreground">not watching</span>
            )
          }
        >
          {/* A photograph off this machine. First, because it is the one that
              needs nothing else filled in: forced, it borrows a real dealer and
              a real fix and goes straight through the same pipeline. */}
          <Field
            label="Photo from this computer"
            hint={
              file
                ? `${file.name} — ${Math.round(file.size / 1024)} KB`
                : "Any image. It is stored on the row, so it needs no public link."
            }
          >
            <div className="flex items-center gap-2">
              <input
                type="file"
                accept="image/*"
                onChange={(event) => {
                  const chosen = event.target.files?.[0] || null;
                  setFile(chosen);
                  // One or the other, never both: the endpoint takes either and
                  // a form showing a link beside a chosen file says two things.
                  if (chosen) setUrl("");
                }}
                className="block w-full text-[11px] text-muted-foreground
                  file:mr-3 file:py-1.5 file:px-3 file:rounded-md file:border file:border-border
                  file:text-[11px] file:font-medium file:bg-card file:text-foreground
                  hover:file:bg-muted file:cursor-pointer cursor-pointer"
              />
              {file && (
                <GhostButton size="sm" onClick={() => setFile(null)} title="Clear the file">
                  Clear
                </GhostButton>
              )}
            </div>
          </Field>

          <Field
            label={file ? "Visit photo link (using the file instead)" : "Visit photo link"}
            hint="A real one — the check that follows is real."
          >
            <input
              value={url}
              onChange={(event) => {
                setUrl(event.target.value);
                if (event.target.value.trim()) setFile(null);
              }}
              placeholder="https://…/image/…"
              spellCheck="false"
              disabled={Boolean(file)}
              className={`${fieldClass} font-mono text-[11px] disabled:opacity-50`}
            />
          </Field>

          <Toggle
            label="Force it through"
            note="Runs whatever account it lands on, and borrows a real dealer and fix when it has none of its own."
            checked={force}
            onChange={setForce}
          />

          <Toggle
            label="Look up the visit behind this link"
            note="Fills in the dealer, the fix, the date and the field user."
            checked={lookup}
            onChange={setLookup}
          />

          <Toggle
            label="Type the visit details myself"
            note="What you type wins over the lookup."
            checked={overriding}
            onChange={setOverriding}
          />

          {overriding && (
            <div className="flex flex-col gap-3 pl-6 border-l-2 border-border">
              <Field label="Dealer number">
                <input
                  value={dealerId}
                  onChange={(event) => setDealerId(event.target.value)}
                  placeholder="233107804"
                  spellCheck="false"
                  className={`${fieldClass} font-mono`}
                />
              </Field>
              <div className="flex gap-2">
                <Field label="Latitude">
                  <input
                    value={latitude}
                    onChange={(event) => setLatitude(event.target.value)}
                    placeholder="22.5726"
                    inputMode="decimal"
                    className={`${fieldClass} tabular-nums`}
                  />
                </Field>
                <Field label="Longitude">
                  <input
                    value={longitude}
                    onChange={(event) => setLongitude(event.target.value)}
                    placeholder="88.3639"
                    inputMode="decimal"
                    className={`${fieldClass} tabular-nums`}
                  />
                </Field>
              </div>
            </div>
          )}

          <Field label="Note">
            <input
              value={note}
              onChange={(event) => setNote(event.target.value)}
              placeholder="Demo for Monish Agarwal"
              className={fieldClass}
            />
          </Field>

          <Toggle
            label="Start watching it straight away"
            note="Off, the row waits and costs nothing."
            checked={start}
            onChange={setStart}
          />

          {start && !running && (
            <Field label="Metres around the photo">
              <input
                type="number"
                min="50"
                step="50"
                value={radius}
                onChange={(event) => setRadius(Number(event.target.value))}
                className={`${fieldClass} tabular-nums`}
              />
            </Field>
          )}

          {/* The one thing being approved, stated before the press. Filing is
              free; being watched is not. */}
          {start && (
            <Notice tone="flag">
              Spends up to {usd(status?.max_cost_per_upload ?? 1, 2)} for this photo.
            </Notice>
          )}

          <PrimaryButton
            onClick={send}
            busy={busy}
            disabled={!live || (!url.trim() && !file) || !enabled}
          >
            {busy ? "Filing…" : start ? "File it and watch" : "File it"}
          </PrimaryButton>

          {said && (
            <p className="m-0 text-xs text-foreground/85 leading-relaxed border-l-2 border-border pl-3">
              {said}
            </p>
          )}

          {onLive && (
            <Notice tone="warn">
              Auto watch is on the real CRM table — stop it, or nothing picks this up.
            </Notice>
          )}
          {!enabled && (
            <Notice tone="warn">
              Switched off. Set <strong>DECOY_ENABLED</strong>.
            </Notice>
          )}
          {enabled && !saving && (
            <Notice tone="warn">
              No record database. Set <strong>RECORD_DB_HOST</strong>.
            </Notice>
          )}
          {!live && <Notice tone="warn">Not answering — nothing can be filed.</Notice>}
          {error && <Notice tone="bad">{error}</Notice>}
        </Section>

        {/* ── What is happening to them ─────────────────────────────────────── */}
        <div className="flex flex-col gap-4 min-w-0">
          <StatRow min="150px">
            <Stat label="Filed" value={count(total)} note="photos on the list" />
            <Stat
              label="Checked"
              value={count(checked)}
              note="been through the pipeline"
            />
            <Stat
              label="Waiting"
              // `stillComing`, not `pending`. `pending` is every row with no run
              // row, which counts the ones the watcher has already gone past --
              // so it read 9 while the watcher's own `behind` said 2.
              value={count(onDecoy ? stillComing : pending)}
              note={onDecoy ? "the watcher still has these" : "nothing watching them"}
              tone={pending > 0 && !onDecoy ? "muted" : "default"}
            />
            <Stat
              label="Spent"
              value={usd(status?.spent_usd || 0)}
              note="this watching session"
            />
          </StatRow>

          <Section
            title="What the watcher is doing"
            aside={
              running ? (
                <span className="text-xs text-muted-foreground">
                  checked {shortDate(status?.last_poll_at) || EMPTY}
                </span>
              ) : null
            }
          >
            {running ? (
              <>
                <div className="flex items-center gap-3 flex-wrap">
                  <span className="text-sm font-semibold text-foreground/85">
                    {status?.doing === "idle"
                      ? onDecoy
                        ? "Waiting for the next photo to be filed"
                        : "Waiting for the next upload"
                      : status?.doing || "Starting up"}
                  </span>
                  {status?.current_dh_id && <Chip label="photo">{status.current_dh_id}</Chip>}
                </div>
                <div className="flex flex-wrap gap-1.5">
                  <Chip label="watching">
                    {onDecoy ? "this list" : "the real CRM table"}
                  </Chip>
                  <Chip label="checked">{count(status?.polls || 0)} times</Chip>
                  <Chip label="flagged">{count(status?.flagged || 0)}</Chip>
                  {status?.judging ? (
                    <Chip label="deciding">the model</Chip>
                  ) : (
                    <Chip label="deciding">the fixed bars</Chip>
                  )}
                </div>
                <div>
                  <GhostButton onClick={stop} disabled={busy}>
                    {busy ? "Stopping…" : "Stop watching"}
                  </GhostButton>
                </div>
              </>
            ) : (
              <>
                <p className="m-0 text-xs text-muted-foreground">Nothing is watching.</p>
                {pending > 0 && (
                  <Notice tone="warn">{count(pending)} photo(s) filed and never checked.</Notice>
                )}
              </>
            )}
            {status?.error && <Notice tone="bad">{status.error}</Notice>}
          </Section>
        </div>
      </div>

      {/* ── The list ───────────────────────────────────────────────────────── */}
      <Section
        title="Photos filed here"
        aside={
          <span className="flex items-center gap-3">
            <span className="text-xs text-muted-foreground">{count(total)} filed</span>
            <GhostButton size="sm" onClick={() => loadUploads()}>
              Refresh
            </GhostButton>
            <GhostButton size="sm" onClick={clearAll} disabled={!total}>
              Clear list
            </GhostButton>
          </span>
        }
        bodyless
      >
        <DataTable
          columns={columns}
          rows={rows}
          sort={sort}
          onSort={(key) => setSort((current) => nextSort(current, key))}
          rowKey={(row) => row.dh_id}
          maxHeight="55vh"
          plain
          emptyMessage={
            listMessage ||
            "Nothing filed yet. Paste a visit photo link above to make one arrive."
          }
        />

        <div className="px-6 py-3.5 border-t border-divider">
          <span className="text-[11px] text-muted-foreground">
            <strong>Not checked yet</strong> is not <strong>nothing found</strong>. Verdicts are
            on <strong>Verdict</strong>.
          </span>
        </div>
      </Section>
    </div>
  );
}
