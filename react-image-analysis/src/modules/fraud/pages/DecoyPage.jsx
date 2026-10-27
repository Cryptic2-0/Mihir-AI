/**
 * Decoy upload: make a visit photo arrive, so the step queues have something to do.
 *
 * ─── Why this screen exists ──────────────────────────────────────────────────
 *
 * **The pipeline cannot be demonstrated on demand.** The feeder picks up visit
 * photos as the CRM files them, and the CRM files them when a field user logs a
 * visit — which nobody here can make happen. On a quiet afternoon the queues sit
 * empty and there is nothing to tell a pipeline working perfectly from one that
 * is broken.
 *
 * This screen is the missing half. Paste a visit photo link, press the button,
 * and a row lands in a stand-in table the service owns; the feeder reads that
 * table beside the CRM and adds an intake job for it within seconds.
 *
 * ─── What is real about it, and what is not ──────────────────────────────────
 *
 * **Only the arrival is staged.** Everything after it is the ordinary pipeline:
 * the door, the circle drawn where the photo was actually taken, the photos
 * actually filed near it, the same comparison, the same verdict, saved to the
 * same place. So paste a **real** visit photo link and the finding is a real
 * finding — it shows up on **Verdict** beside every other one.
 *
 * A link from somewhere else is filable and will simply have no neighbours.
 *
 * ─── What the button commits to ──────────────────────────────────────────────
 *
 * Filing is free, and it is all the button does. The feeder carries the row onto
 * the step queues and the money is spent as each queue's worker reaches it, under
 * that queue's daily cap. There is no start and no stop: the switches are in
 * config-manager (queueIntakeEnabled, queueVerdictEnabled, queueStageEnabled).
 */
import { useCallback, useEffect, useRef, useState } from "react";

import {
  Badge,
  Field,
  GhostButton,
  Notice,
  PrimaryButton,
  Section,
  Select,
  Stat,
  StatRow,
  Toggle,
  fieldClass,
} from "../components/ui.jsx";
import DataTable, { nextSort } from "../components/DataTable.jsx";
import { useQueues } from "../components/QueuesPanel.jsx";
import { decoyStatus } from "../lib/queues.js";
import { DealerName } from "../components/Subject.jsx";
import {
  addDecoyEmployee,
  addDecoyIhb,
  clearDecoyUploads,
  deleteDecoyEmployee,
  deleteDecoyIhb,
  deleteDecoyUpload,
  fileDecoyUpload,
  findRealDecoyEmployees,
  findRealDecoyIhbs,
  getDecoyEmployees,
  getDecoyIhbs,
  getDecoyUploads,
  suggestDecoyEmployee,
  suggestDecoyIhb,
} from "../api.js";
import {
  NONE,
  REAL,
  decoyVisitFields,
  employeeLabel,
  ihbLabel,
  missingRealChoice,
  realEmployeeLabel,
  realIhbLabel,
} from "../lib/decoyForm.js";
import { EMPTY, count, shortUrl } from "../lib/format.js";


/** And how often to re-read the filed rows. A database query, so slower. */
const ROWS_EVERY_MS = 4000;

const PAGE = 50;

/** The empty forms that add a decoy IHB and a decoy employee. */
const BLANK_IHB = { dealer_id: "", name: "", latitude: "", longitude: "", location: "" };
const BLANK_EMPLOYEE = { post_user: "", name: "" };

/** How the two real searches answer, and what keys a row. Stable, for the effect. */
const REAL_IHBS = { find: findRealDecoyIhbs, rows: (body) => body.ihbs || [], key: (one) => one.dealer_id };
const REAL_EMPLOYEES = {
  find: findRealDecoyEmployees,
  rows: (body) => body.employees || [],
  key: (one) => one.post_user,
};

/**
 * Search the visit index for a real IHB or employee, and pick one. Debounced: each
 * keystroke would otherwise be a query.
 */
function RealPicker({ baseUrl, live, search, labelOf, placeholder, chosen, onChoose }) {
  const [term, setTerm] = useState("");
  const [options, setOptions] = useState([]);
  const [message, setMessage] = useState("");
  const [searching, setSearching] = useState(false);

  useEffect(() => {
    const text = term.trim();
    if (!live || !text) {
      setOptions([]);
      setMessage("");
      return undefined;
    }
    const controller = new AbortController();
    const timer = setTimeout(() => {
      setSearching(true);
      search
        .find(baseUrl, text, controller.signal)
        .then((body) => {
          setOptions(search.rows(body));
          setMessage(body.message || "");
        })
        .catch((exc) => {
          if (exc.name !== "AbortError") setMessage(exc.message);
        })
        .finally(() => {
          if (!controller.signal.aborted) setSearching(false);
        });
    }, 350);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [baseUrl, live, term, search]);

  if (chosen) {
    return (
      <div className="flex items-center gap-2 text-xs">
        <span className="min-w-0 truncate">{labelOf(chosen)}</span>
        <span className="ml-auto">
          <GhostButton size="sm" onClick={() => onChoose(null)} title="Search for another">
            Change
          </GhostButton>
        </span>
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-1.5">
      <input
        value={term}
        onChange={(event) => setTerm(event.target.value)}
        placeholder={placeholder}
        spellCheck="false"
        className={fieldClass}
      />
      {options.length > 0 && (
        <ul className="m-0 p-0 list-none flex flex-col max-h-56 overflow-auto rounded-xl border border-border">
          {options.map((one) => (
            <li key={search.key(one)}>
              <button
                type="button"
                onClick={() => {
                  onChoose(one);
                  setTerm("");
                  setOptions([]);
                }}
                className="w-full text-left px-3 py-1.5 text-xs hover:bg-muted truncate"
              >
                {labelOf(one)}
              </button>
            </li>
          ))}
        </ul>
      )}
      {(searching || message) && (
        <span className="text-[11px] text-muted-foreground">{searching ? "Searching…" : message}</span>
      )}
    </div>
  );
}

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
  held: ["near", "held at the front door"],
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
  // The queues, read-only: the intake switch and the decoy feeder's place.
  const queues = useQueues(baseUrl, live);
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
  // Who filed it, under which IHB, and when: one of the ten decoy employees and one
  // of the ten decoy IHBs (app/core/decoy_presets.py), or a real one searched out
  // of the visit index (REAL), sent as the visit's own. None chosen: the link's
  // visit row, or the home site when forced. A blank date is today.
  const [employeeId, setEmployeeId] = useState(NONE);
  const [ihbId, setIhbId] = useState(NONE);
  const [realEmployee, setRealEmployee] = useState(null);
  const [realIhb, setRealIhb] = useState(null);
  const [visitDate, setVisitDate] = useState("");
  const notReady = missingRealChoice({ ihbId, employeeId, realIhb, realEmployee });

  // The two lists, and the small forms that add to them.
  const [ihbs, setIhbs] = useState([]);
  const [employees, setEmployees] = useState([]);
  const [presetMax, setPresetMax] = useState(10);
  const [newIhb, setNewIhb] = useState(BLANK_IHB);
  const [newEmployee, setNewEmployee] = useState(BLANK_EMPLOYEE);
  const [presetError, setPresetError] = useState("");
  const [note, setNote] = useState("");

  const [sort, setSort] = useState({ key: null, dir: "desc" });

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

  const loadPresets = useCallback(
    (signal) => {
      if (!live) return;
      Promise.all([getDecoyIhbs(baseUrl, signal), getDecoyEmployees(baseUrl, signal)])
        .then(([ihbBody, employeeBody]) => {
          setIhbs(ihbBody.ihbs || []);
          setEmployees(employeeBody.employees || []);
          setPresetMax(ihbBody.max || 10);
        })
        .catch((exc) => {
          if (exc.name !== "AbortError") setPresetError(exc.message);
        });
    },
    [baseUrl, live],
  );

  useEffect(() => {
    const controller = new AbortController();
    loadPresets(controller.signal);
    return () => controller.abort();
  }, [loadPresets]);

  // Fill a new IHB's place and name from the CRM, when it is a real one.
  async function fillIhb() {
    setPresetError("");
    try {
      const found = await suggestDecoyIhb(baseUrl, newIhb.dealer_id.trim());
      setNewIhb((current) => ({
        ...current,
        name: current.name || found.name || "",
        latitude: String(found.latitude),
        longitude: String(found.longitude),
        location: current.location || found.location || "",
      }));
    } catch (exc) {
      setPresetError(exc.message);
    }
  }

  async function fillEmployee() {
    setPresetError("");
    try {
      const found = await suggestDecoyEmployee(baseUrl, newEmployee.post_user.trim());
      setNewEmployee((current) => ({ ...current, name: current.name || found.name || "" }));
    } catch (exc) {
      setPresetError(exc.message);
    }
  }

  async function saveIhb() {
    setPresetError("");
    try {
      const saved = await addDecoyIhb(baseUrl, { ...newIhb, dealer_id: newIhb.dealer_id.trim() });
      setIhbs((current) => [...current, saved]);
      setNewIhb(BLANK_IHB);
    } catch (exc) {
      setPresetError(exc.message);
    }
  }

  async function saveEmployee() {
    setPresetError("");
    try {
      const saved = await addDecoyEmployee(baseUrl, { ...newEmployee, post_user: newEmployee.post_user.trim() });
      setEmployees((current) => [...current, saved]);
      setNewEmployee(BLANK_EMPLOYEE);
    } catch (exc) {
      setPresetError(exc.message);
    }
  }

  async function removeIhb(ihb) {
    setPresetError("");
    try {
      setIhbs((await deleteDecoyIhb(baseUrl, ihb.id)).ihbs || []);
      if (String(ihbId) === String(ihb.id)) setIhbId(NONE);
    } catch (exc) {
      setPresetError(exc.message);
    }
  }

  async function removeEmployee(employee) {
    setPresetError("");
    try {
      setEmployees((await deleteDecoyEmployee(baseUrl, employee.id)).employees || []);
      if (String(employeeId) === String(employee.id)) setEmployeeId(NONE);
    } catch (exc) {
      setPresetError(exc.message);
    }
  }

  async function send() {
    if (busy || (!url.trim() && !file) || notReady) return;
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
        // Only the visit fields that were answered. An empty box is a field
        // nobody filled in, and sending it would blank what the lookup found.
        ...decoyVisitFields({ ihbId, employeeId, ihbs, employees, visitDate, realIhb, realEmployee }),
        note: note.trim() || undefined,
      });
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

  const queueLine = decoyStatus(queues.data);
  const rows = uploads.map(toRow);
  const checked = total - pending;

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
          return (
            <span className="text-[11px] text-muted-foreground">
              not checked yet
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
      {returnTo && (
        <Notice tone="warn">
          Filing one from here goes back to the workflow screen, so the photograph can be
          watched through the pipeline it has just been put into.
        </Notice>
      )}
      <div className="grid grid-cols-1 xl:grid-cols-[minmax(340px,420px)_minmax(0,1fr)] gap-6 items-start">
        <div className="flex flex-col gap-6 min-w-0">
        {/* ── The form ─────────────────────────────────────────────────────── */}
        <Section
          title="Make a photo arrive"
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
                  file:mr-3 file:py-1.5 file:px-3 file:rounded-xl file:border file:border-border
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

          <Field
            label="Employee"
            hint={
              employeeId === REAL
                ? "A real field employee who files IHB visits, by id or name."
                : "Who filed it: a decoy employee, or a real one."
            }
          >
            <Select
              value={employeeId}
              onChange={setEmployeeId}
              options={[
                { value: NONE, label: "From the link's visit, or the home site" },
                ...employees.map((one) => ({ value: String(one.id), label: employeeLabel(one) })),
                { value: REAL, label: "A real employee from the CRM…" },
              ]}
            />
          </Field>
          {/* Beside the field, not in it: the field is a <label>, and a label
              holds one control. */}
          {employeeId === REAL && (
            <RealPicker
              baseUrl={baseUrl}
              live={live}
              search={REAL_EMPLOYEES}
              labelOf={realEmployeeLabel}
              placeholder="4049, or Sachin"
              chosen={realEmployee}
              onChoose={setRealEmployee}
            />
          )}
          <Field
            label="IHB"
            hint={
              ihbId === REAL
                ? "A real IHB with a visit since 1 April, filed at its latest visit's place."
                : "The account it is filed under, and where it is: a decoy IHB, or a real one."
            }
          >
            <Select
              value={ihbId}
              onChange={setIhbId}
              options={[
                { value: NONE, label: "From the link's visit, or the home site" },
                ...ihbs.map((one) => ({ value: String(one.id), label: ihbLabel(one) })),
                { value: REAL, label: "A real IHB from the CRM…" },
              ]}
            />
          </Field>
          {ihbId === REAL && (
            <RealPicker
              baseUrl={baseUrl}
              live={live}
              search={REAL_IHBS}
              labelOf={realIhbLabel}
              placeholder="233154296, or a name"
              chosen={realIhb}
              onChoose={setRealIhb}
            />
          )}
          <Field label="Visit date" hint="Blank: today. Set an earlier date to mimic a gap between visits.">
            <input
              type="date"
              value={visitDate}
              onChange={(event) => setVisitDate(event.target.value)}
              className={fieldClass}
            />
          </Field>

          <Field label="Note">
            <input
              value={note}
              onChange={(event) => setNote(event.target.value)}
              placeholder="Demo for Monish Agarwal"
              className={fieldClass}
            />
          </Field>

          <PrimaryButton
            onClick={send}
            busy={busy}
            disabled={!live || (!url.trim() && !file) || !enabled || Boolean(notReady)}
          >
            {busy ? "Uploading…" : "Upload"}
          </PrimaryButton>
          {notReady && <p className="m-0 text-[11px] text-muted-foreground">{notReady}</p>}

          {said && (
            <p className="m-0 text-xs text-foreground/85 leading-relaxed border-l-2 border-border pl-3">
              {said}
            </p>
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

        {/* ── The ten decoy IHBs and the ten decoy employees ─────────────────── */}
        <Section
          title="Decoy IHBs"
          aside={<span className="text-xs text-muted-foreground">{ihbs.length} of {presetMax}</span>}
        >
          {ihbs.length > 0 && (
            <ul className="m-0 p-0 list-none flex flex-col gap-1.5">
              {ihbs.map((one) => (
                <li key={one.id} className="flex items-center gap-2 text-xs">
                  <span className="min-w-0 truncate">{ihbLabel(one)}</span>
                  <span className="ml-auto">
                    <GhostButton size="sm" onClick={() => removeIhb(one)} title="Remove this IHB">
                      Remove
                    </GhostButton>
                  </span>
                </li>
              ))}
            </ul>
          )}
          {ihbs.length < presetMax && (
            <div className="flex flex-col gap-2">
              <div className="flex gap-2 items-end">
                <Field label="IHB number">
                  <input
                    value={newIhb.dealer_id}
                    onChange={(event) => setNewIhb({ ...newIhb, dealer_id: event.target.value })}
                    placeholder="233154296"
                    spellCheck="false"
                    className={`${fieldClass} font-mono`}
                  />
                </Field>
                <GhostButton
                  onClick={fillIhb}
                  disabled={!live || !newIhb.dealer_id.trim()}
                  title="Fill the name and place from the CRM, for a real IHB"
                >
                  Fill from CRM
                </GhostButton>
              </div>
              <Field label="Name">
                <input
                  value={newIhb.name}
                  onChange={(event) => setNewIhb({ ...newIhb, name: event.target.value })}
                  className={fieldClass}
                />
              </Field>
              <div className="flex gap-2">
                <Field label="Latitude">
                  <input
                    value={newIhb.latitude}
                    onChange={(event) => setNewIhb({ ...newIhb, latitude: event.target.value })}
                    placeholder="22.5726"
                    inputMode="decimal"
                    className={`${fieldClass} tabular-nums`}
                  />
                </Field>
                <Field label="Longitude">
                  <input
                    value={newIhb.longitude}
                    onChange={(event) => setNewIhb({ ...newIhb, longitude: event.target.value })}
                    placeholder="88.3639"
                    inputMode="decimal"
                    className={`${fieldClass} tabular-nums`}
                  />
                </Field>
              </div>
              <Field label="Location">
                <input
                  value={newIhb.location}
                  onChange={(event) => setNewIhb({ ...newIhb, location: event.target.value })}
                  placeholder="Salt Lake, Sector V"
                  className={fieldClass}
                />
              </Field>
              <GhostButton
                onClick={saveIhb}
                disabled={!live || !newIhb.dealer_id.trim() || newIhb.latitude === "" || newIhb.longitude === ""}
              >
                Save IHB
              </GhostButton>
            </div>
          )}
        </Section>

        <Section
          title="Decoy employees"
          aside={<span className="text-xs text-muted-foreground">{employees.length} of {presetMax}</span>}
        >
          {employees.length > 0 && (
            <ul className="m-0 p-0 list-none flex flex-col gap-1.5">
              {employees.map((one) => (
                <li key={one.id} className="flex items-center gap-2 text-xs">
                  <span className="min-w-0 truncate">{employeeLabel(one)}</span>
                  <span className="ml-auto">
                    <GhostButton size="sm" onClick={() => removeEmployee(one)} title="Remove this employee">
                      Remove
                    </GhostButton>
                  </span>
                </li>
              ))}
            </ul>
          )}
          {employees.length < presetMax && (
            <div className="flex gap-2 items-end flex-wrap">
              <Field label="Employee id">
                <input
                  value={newEmployee.post_user}
                  onChange={(event) => setNewEmployee({ ...newEmployee, post_user: event.target.value })}
                  placeholder="4049"
                  spellCheck="false"
                  className={`${fieldClass} font-mono`}
                />
              </Field>
              <Field label="Name">
                <input
                  value={newEmployee.name}
                  onChange={(event) => setNewEmployee({ ...newEmployee, name: event.target.value })}
                  className={fieldClass}
                />
              </Field>
              <GhostButton
                onClick={fillEmployee}
                disabled={!live || !newEmployee.post_user.trim()}
                title="Fill the name from the CRM, for a real employee"
              >
                Fill from CRM
              </GhostButton>
              <GhostButton onClick={saveEmployee} disabled={!live || !newEmployee.post_user.trim()}>
                Save employee
              </GhostButton>
            </div>
          )}
          {presetError && <Notice tone="bad">{presetError}</Notice>}
        </Section>
        </div>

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
              value={count(pending)}
              note="filed, no run yet"
              tone={pending > 0 ? "muted" : "default"}
            />
          </StatRow>

          {/* What picks the rows up: the intake queue, read from /queues. */}
          <Section title="Queue status">
            <Notice tone={queueLine.tone}>{queueLine.text}</Notice>
            {queues.error && <Notice tone="bad">{queues.error}</Notice>}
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
