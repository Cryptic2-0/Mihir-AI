/**
 * Decoy upload: file a visit photo into the CRM, so the step queues have something to do.
 *
 * ─── Why this screen exists ──────────────────────────────────────────────────
 *
 * **The pipeline cannot be demonstrated on demand.** The feeder picks up visit
 * photos as the CRM files them, and the CRM files them when a field user logs a
 * visit — which nobody here can make happen. On a quiet afternoon the queues sit
 * empty and there is nothing to tell a pipeline working perfectly from one that
 * is broken.
 *
 * ─── What it does ─────────────────────────────────────────────────────────────
 *
 * **It files a real visit.** Choose the photo, the field employee who took it and
 * the IHB it is for — real ones, out of the CRM — and Upload writes the
 * `dealerhistory` row the Retail CRM app would have written (app/core/decoy_crm.py).
 * The feeder picks it up off the CRM like any upload, and everything after is the
 * ordinary pipeline: the door, the circle round the IHB's place, the photos filed
 * near it, the same verdict, saved to the same place.
 *
 * The photo itself is kept by this service; the CRM row links to it. Remove takes
 * the visit back out of the CRM.
 *
 * ─── What the button commits to ──────────────────────────────────────────────
 *
 * Filing writes the row and nothing else. The money is spent as each queue's
 * worker reaches it, under that queue's daily cap; the switches are in
 * config-manager (queueIntakeEnabled, queueVerdictEnabled, queueStageEnabled).
 */
import { useCallback, useEffect, useState } from "react";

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
  fieldClass,
} from "../components/ui.jsx";
import DataTable, { nextSort } from "../components/DataTable.jsx";
import { useQueues } from "../components/QueuesPanel.jsx";
import { decoyStatus } from "../lib/queues.js";
import { DealerName, UserName } from "../components/Subject.jsx";
import {
  addDecoyEmployee,
  addDecoyIhb,
  deleteDecoyCrmUpload,
  deleteDecoyEmployee,
  deleteDecoyIhb,
  fileDecoyIntoCrm,
  findRealDecoyEmployees,
  findRealDecoyIhbs,
  getDecoyCrmUploads,
  getDecoyEmployees,
  getDecoyIhbs,
  suggestDecoyEmployee,
  suggestDecoyIhb,
} from "../api.js";
import {
  NONE,
  REAL,
  decoyVisitFields,
  employeeLabel,
  ihbLabel,
  missingChoice,
  realEmployeeLabel,
  realIhbLabel,
} from "../lib/decoyForm.js";
import { EMPTY, count } from "../lib/format.js";

/** How often to re-read the filed visits while one is still going through. */
const ROWS_EVERY_MS = 4000;

const PAGE = 50;

/** The empty forms that save an IHB and an employee to the two lists. */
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

/** What each step's outcome means, worded for this list. */
const OUTCOME_WORD = {
  rejected_local: ["near", "unreadable"],
  held: ["near", "refused at intake"],
  queued_fraud: ["clear", "passed intake"],
  in_review: ["flagged", "sent for review"],
  cleared: ["clear", "cleared"],
  staged: ["clear", "stage read"],
};

/** Where a filed visit is: not yet fed, on a queue, finished at a step, or failed. */
function whereItIs(queue) {
  if (!queue?.step) return "waiting for the feeder";
  if (queue.state === "waiting" || queue.state === "running") return `${queue.step}: ${queue.state}`;
  if (queue.state === "failed") return `${queue.step}: failed`;
  return `${queue.step}: done`;
}

/** Still going through: the list keeps re-reading while any row is. */
function inFlight(row) {
  return !row.queue?.step || row.queue.state === "waiting" || row.queue.state === "running";
}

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

export default function DecoyPage({
  baseUrl,
  live,
  onChanged,
  revision,
  returnTo,
  onReturn,
  onNavigate,
}) {
  // The queues, read-only: the intake switch and the CRM feeder's place.
  const queues = useQueues(baseUrl, live);
  const [uploads, setUploads] = useState([]);
  const [total, setTotal] = useState(0);
  const [enabled, setEnabled] = useState(true);
  const [listMessage, setListMessage] = useState("");

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [said, setSaid] = useState("");

  // The form: the photo, who took it, which IHB it is for, when, and a note.
  const [file, setFile] = useState(null);
  const [employeeId, setEmployeeId] = useState(NONE);
  const [ihbId, setIhbId] = useState(NONE);
  const [realEmployee, setRealEmployee] = useState(null);
  const [realIhb, setRealIhb] = useState(null);
  const [visitDate, setVisitDate] = useState("");
  const [note, setNote] = useState("");
  const notReady = file ? missingChoice({ ihbId, employeeId, realIhb, realEmployee }) : "Choose the photo.";

  // The two saved lists, and the small forms that add to them.
  const [ihbs, setIhbs] = useState([]);
  const [employees, setEmployees] = useState([]);
  const [presetMax, setPresetMax] = useState(10);
  const [newIhb, setNewIhb] = useState(BLANK_IHB);
  const [newEmployee, setNewEmployee] = useState(BLANK_EMPLOYEE);
  const [presetError, setPresetError] = useState("");

  const [sort, setSort] = useState({ key: null, dir: "desc" });

  const loadUploads = useCallback(
    (signal) => {
      if (!live) return;
      getDecoyCrmUploads(baseUrl, { limit: PAGE }, signal)
        .then((body) => {
          setUploads(body.uploads || []);
          setTotal(body.total || 0);
          setEnabled(body.enabled !== false);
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

  // Re-read while anything filed is still going through, so the list follows it.
  const moving = uploads.some(inFlight);
  useEffect(() => {
    if (!moving) return undefined;
    const timer = setInterval(() => loadUploads(), ROWS_EVERY_MS);
    return () => clearInterval(timer);
  }, [moving, loadUploads]);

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

  // Fill an IHB's place and name from the CRM before saving it.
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
    if (busy || notReady) return;
    setBusy(true);
    setError("");
    setSaid("");
    try {
      const body = await fileDecoyIntoCrm(baseUrl, {
        // Multipart, because a File is in here: `form()` builds a FormData.
        file,
        ...decoyVisitFields({ ihbId, employeeId, ihbs, employees, visitDate, realIhb, realEmployee }),
        note: note.trim() || undefined,
      });
      setSaid(body.message || "");
      setFile(null);
      loadUploads();
      // Verdicts start landing on the other screens the moment it is picked up.
      onChanged?.();
      // Somebody who came here from the Workflow screen came to file a photo and
      // then watch it go through, so go back once it is filed.
      if (returnTo && onReturn) onReturn(returnTo);
    } catch (exc) {
      setError(exc.message);
    } finally {
      setBusy(false);
    }
  }

  async function remove(row) {
    if (!window.confirm(`Take visit ${row.crm_dh_id} back out of the CRM? Verdicts already reached stay.`)) {
      return;
    }
    setError("");
    try {
      const body = await deleteDecoyCrmUpload(baseUrl, row.id);
      setUploads(body.uploads || []);
      setTotal(body.total || 0);
    } catch (exc) {
      setError(exc.message);
    }
  }

  const queueLine = decoyStatus(queues.data, "crm");
  const rows = uploads.map((upload) => ({
    ...upload,
    where: whereItIs(upload.queue),
    outcome: upload.queue?.outcome || "",
    fraud: upload.queue?.fraud || "",
  }));
  const going = rows.filter(inFlight).length;
  const failed = rows.filter((row) => row.queue?.state === "failed").length;

  const columns = [
    [
      "crm_dh_id",
      "id",
      "CRM visit",
      (row) => (
        <span className="flex items-center gap-2 min-w-0">
          <span className="font-mono text-[11px] text-muted-foreground">{row.crm_dh_id ?? EMPTY}</span>
          <GhostButton size="sm" onClick={() => remove(row)} title="Take it back out of the CRM">
            Remove
          </GhostButton>
          {/* The same photograph, followed through the whole pipeline -- once the
              feeder has picked it up, so there is something to follow. */}
          {onNavigate && row.queue?.step && (
            <GhostButton
              size="sm"
              title="Follow this photograph through the pipeline"
              onClick={() =>
                onNavigate("workflow", {
                  subject: { source_url: row.photo_url, comparison_ids: [], label: `Visit ${row.crm_dh_id}` },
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
      "where",
      "id",
      "Queue",
      (row) => (
        <span className="text-[11px]" title={row.queue?.error || ""}>
          {row.where}
        </span>
      ),
    ],
    [
      "outcome",
      "badge",
      "Outcome",
      (row) => {
        if (!row.outcome) return <span className="text-[11px] text-muted-foreground">{EMPTY}</span>;
        const found = OUTCOME_WORD[row.outcome];
        return found ? <Badge word={found[0]}>{found[1]}</Badge> : <Badge word="none">{row.outcome}</Badge>;
      },
    ],
    [
      "fraud",
      "badge",
      "Finding",
      (row) =>
        row.fraud ? (
          <Badge word={FLAG_TONE[row.fraud] || "none"}>{FLAG_WORD[row.fraud] || row.fraud}</Badge>
        ) : (
          <span className="text-[11px] text-muted-foreground">{EMPTY}</span>
        ),
    ],
    ["dealer_id", "id", "IHB", (row) => <DealerName id={row.dealer_id} />],
    ["post_user", "id", "Employee", (row) => <UserName id={row.post_user} />],
    ["visit_date", "date", "Visited"],
    ["filed_at", "date", "Filed"],
    [
      "photo_url",
      "id",
      "Photo",
      (row) => (
        <a
          href={row.photo_url}
          target="_blank"
          rel="noreferrer"
          title={row.photo_url}
          className="text-[11px] text-primary hover:underline"
        >
          open
        </a>
      ),
    ],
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
        <Section title="File a visit into the CRM">
          <Field
            label="Photo"
            hint={file ? `${file.name} — ${Math.round(file.size / 1024)} KB` : "As the field employee took it."}
          >
            <input
              type="file"
              accept="image/*"
              onChange={(event) => setFile(event.target.files?.[0] || null)}
              className="block w-full text-[11px] text-muted-foreground
                file:mr-3 file:py-1.5 file:px-3 file:rounded-xl file:border file:border-border
                file:text-[11px] file:font-medium file:bg-card file:text-foreground
                hover:file:bg-muted file:cursor-pointer cursor-pointer"
            />
          </Field>

          <Field
            label="Employee"
            hint={
              employeeId === REAL
                ? "A real field employee who files IHB visits, by id or name."
                : "Who took it: a saved one, or any real one."
            }
          >
            <Select
              value={employeeId}
              onChange={setEmployeeId}
              options={[
                { value: NONE, label: "Choose an employee…" },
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
                : "The account it is filed under, at its place: a saved one, or any real one."
            }
          >
            <Select
              value={ihbId}
              onChange={setIhbId}
              options={[
                { value: NONE, label: "Choose an IHB…" },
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
          <Field label="Visit date" hint="Blank: today. Not before 1 April, and not in the future.">
            <input
              type="date"
              value={visitDate}
              onChange={(event) => setVisitDate(event.target.value)}
              className={fieldClass}
            />
          </Field>

          <Field label="Note" hint={'Shown in the visit\'s remarks, after "Decoy test".'}>
            <input
              value={note}
              onChange={(event) => setNote(event.target.value)}
              placeholder="Demo for Monish Agarwal"
              className={fieldClass}
            />
          </Field>

          <PrimaryButton onClick={send} busy={busy} disabled={!live || !enabled || Boolean(notReady)}>
            {busy ? "Uploading…" : "Upload"}
          </PrimaryButton>
          {notReady && <p className="m-0 text-[11px] text-muted-foreground">{notReady}</p>}

          {said && (
            <p className="m-0 text-xs text-foreground/85 leading-relaxed border-l-2 border-border pl-3">
              {said}
            </p>
          )}

          {!enabled && <Notice tone="warn">{listMessage || "Switched off."}</Notice>}
          {!live && <Notice tone="warn">Not answering — nothing can be filed.</Notice>}
          {error && <Notice tone="bad">{error}</Notice>}
        </Section>

        {/* ── The two saved lists ───────────────────────────────────────────── */}
        <Section
          title="Saved IHBs"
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
                  title="Fill the name and place from the CRM"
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
          title="Saved employees"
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
                title="Fill the name from the CRM"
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
            <Stat label="Filed" value={count(total)} note="visits in the CRM" />
            <Stat
              label="Going through"
              value={count(going)}
              note="not yet fed, or on a queue"
              tone={going > 0 ? "muted" : "default"}
            />
            <Stat label="Failed" value={count(failed)} note="a step gave up" tone={failed > 0 ? "muted" : "default"} />
          </StatRow>

          {/* What picks the rows up: the CRM feeder and the intake queue, from /queues. */}
          <Section title="Queue status">
            <Notice tone={queueLine.tone}>{queueLine.text}</Notice>
            {queues.error && <Notice tone="bad">{queues.error}</Notice>}
          </Section>
        </div>
      </div>

      {/* ── The list ───────────────────────────────────────────────────────── */}
      <Section
        title="Visits filed into the CRM"
        aside={
          <span className="flex items-center gap-3">
            <span className="text-xs text-muted-foreground">{count(total)} filed</span>
            <GhostButton size="sm" onClick={() => loadUploads()}>
              Refresh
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
          rowKey={(row) => row.id}
          maxHeight="55vh"
          plain
          emptyMessage={listMessage || "Nothing filed yet. Choose a photo, an employee and an IHB above."}
        />

        <div className="px-6 py-3.5 border-t border-divider">
          <span className="text-[11px] text-muted-foreground">
            Each is a real CRM visit, so it also shows on <strong>Verdict</strong> and in the CRM
            itself. <strong>Remove</strong> takes it back out.
          </span>
        </div>
      </Section>
    </div>
  );
}
