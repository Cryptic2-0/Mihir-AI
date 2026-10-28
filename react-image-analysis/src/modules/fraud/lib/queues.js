/**
 * What the Queues panel and the sidebar light say about the step queues.
 *
 * Pure functions over the shape `GET /api/v1/queues` answers, so the wording is
 * testable without a screen.
 */

/** Where the three switches live. Said on screen wherever a switch is shown. */
export const SWITCH_KEYS = ["queueIntakeEnabled", "queueVerdictEnabled", "queueStageEnabled"];
export const SWITCH_LINE = `Switches are in config-manager: ${SWITCH_KEYS.join(", ")}`;

export const STEPS = [
  ["intake", "Intake"],
  ["verdict", "Verdict"],
  ["stage", "Stage"],
];

/**
 * One word for a queue's condition, worst first.
 *
 * `unreachable` outranks everything: when the switch cannot be read the other
 * figures describe a queue whose state is not known. `failing` comes next because
 * a failed job needs a person whether or not the queue is on.
 */
export function queueTone(queue) {
  if (queue?.switch?.source === "unreachable") return "unreachable";
  if (Number(queue?.failed) > 0) return "failing";
  if (!queue?.switch?.enabled) return "off";
  const cap = queue?.cap_inr;
  if (cap !== null && cap !== undefined && Number(queue?.spent_today_inr) >= Number(cap)) {
    return "capped";
  }
  if (Number(queue?.waiting) > 0 || Number(queue?.running) > 0) return "busy";
  return "idle";
}

/** A local `YYYY-MM-DD HH:MM:SS` (or a Date, or epoch ms) as epoch ms, or NaN. */
function toMs(value) {
  if (value instanceof Date) return value.getTime();
  if (typeof value === "number") return value;
  return new Date(String(value || "").trim().replace(" ", "T")).getTime();
}

/** How long ago `isoLocal` was, as of `now` (default: the present). "" if unknown. */
// Server timestamps are zone-less IST strings; the age assumes the browser is in IST.
export function ageText(isoLocal, now = new Date()) {
  if (!isoLocal) return "";
  const then = toMs(isoLocal);
  const at = toMs(now);
  if (!Number.isFinite(then) || !Number.isFinite(at)) return "";
  const minutes = Math.max(0, Math.floor((at - then) / 60000));
  if (minutes < 1) return "under 1 min";
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  if (hours < 24) return rest ? `${hours} h ${rest} min` : `${hours} h`;
  const days = Math.floor(hours / 24);
  const hoursLeft = hours % 24;
  return hoursLeft ? `${days} d ${hoursLeft} h` : `${days} d`;
}

/** The words for a worker's `last_tick`: what its last pass did (queue_worker.py). */
const TICK_WORDS = {
  running: "working on a job",
  off: "switched off",
  capped: "stopped at today's cap",
  idle: "nothing ready",
  done: "finished a job",
  retry: "a job failed and will be retried",
  failed: "a job failed for good",
};

/**
 * A worker's last pass as words. `last_tick` is the result of the pass ("off",
 * "idle", "done"...), not a time, so it is never fed to `ageText`.
 */
export function tickText(word) {
  const key = String(word || "").trim();
  return TICK_WORDS[key] || key;
}

/**
 * "last pass: nothing ready, 5 min ago". The words come from `last_tick`, the age
 * from `last_tick_at` (the local time of that pass). While a job is in hand
 * `last_tick_at` is when it was claimed, so it reads "working on a job for 12 min".
 * "" before the first pass.
 */
export function lastPassText(worker, now = new Date()) {
  const words = tickText(worker?.last_tick);
  if (!words) return "";
  const age = ageText(worker?.last_tick_at, now);
  if (String(worker?.last_tick || "").trim() === "running") {
    return age ? `${words} for ${age}` : words;
  }
  return `last pass: ${words}${age ? `, ${age} ago` : ""}`;
}

const rupees = (value) => `₹${Number(value || 0).toFixed(2)}`;

/** Today's spend against the cap, or "no cap" for a queue without one. */
export function spendText(queue) {
  const spent = rupees(queue?.spent_today_inr);
  const cap = queue?.cap_inr;
  if (cap === null || cap === undefined) return `${spent} · no cap`;
  return `${spent} of ₹${Number(cap).toFixed(0)}`;
}

/** The three-word switch state, with the source made visible when it is not live. */
export function switchText(queue) {
  const source = queue?.switch?.source;
  if (source === "unreachable") return "unreachable";
  if (source === "unset") return "unset (off)";
  if (source === "stale") return queue?.switch?.enabled ? "on (stale)" : "off (stale)";
  return queue?.switch?.enabled ? "on" : "off";
}

/**
 * One feeder line, per source: "Feeder: up to date with the CRM, last visit 123, 5 min ago".
 * `on` false is the feeder stopped: it says where it stopped, not that it is up to date.
 */
export function feederText(name, feeder, on = true) {
  const source = name === "decoy" ? "the decoy table" : "the CRM";
  if (!on) {
    return feeder?.position != null
      ? `Feeder: stopped at visit ${feeder.position} of ${source}`
      : `Feeder: stopped, not reading ${source}`;
  }
  if (!feeder) return `Feeder: no reading yet from ${source}`;
  if (feeder.last_error) return `Feeder: failing to read ${source} — ${feeder.last_error}`;
  const where = feeder.position ?? "—";
  const age = ageText(feeder.last_poll_at);
  return `Feeder: up to date with ${source}, last visit ${where}, ${age ? `${age} ago` : "no poll yet"}`;
}

/**
 * Whether the feeder is on, from `GET /queues`'s `feeder_switch`. An API without
 * the switch (older than it) always fed, so a missing switch counts as on.
 */
export function feederOn(data) {
  const sw = data?.feeder_switch;
  return sw ? Boolean(sw.enabled) : true;
}

/** Who last pressed Start or Stop, and when: "Started by ops, 5 min ago". */
export function feederSwitchText(sw) {
  if (!sw) return "No reading yet";
  if (!sw.changed_at) return "Off: it has never been started, so nothing is read from the CRM";
  const age = ageText(sw.changed_at);
  const who = sw.changed_by ? ` by ${sw.changed_by}` : "";
  const when = age ? `, ${age} ago` : "";
  return sw.enabled
    ? `Started${who}${when}`
    : `Stopped${who}${when}. Nothing is read from the CRM until it is started`;
}

/**
 * The one honest status line on the Decoy screen, built from `GET /queues`.
 *
 * A filed decoy is carried onto the intake queue by the feeder, so what matters is
 * the intake switch -- worded by `switchText`, which never draws `unreachable`,
 * `stale` or `unset` as a plain on or off -- and, where `/queues` has one, how far
 * the decoy feeder has read. `tone` is a Notice tone: `ok` only when the feeder
 * and intake are both on and intake is readable, `warn` otherwise.
 */
export function decoyStatus(data, source = "decoy") {
  const intake = data?.queues?.intake;
  if (!intake) return { text: "Reading the queue status…", tone: "ok" };
  const feeder = data.feeder?.[source];
  const on = feederOn(data);
  const text =
    (source === "crm"
      ? "Visits filed into the CRM are picked up by the feeder and the intake queue. "
      : "Filed decoys are picked up by the intake queue. ") +
    (on ? "" : "The feeder is stopped: start it on the Pipeline screen. ") +
    `Intake: ${switchText(intake)}. ` +
    (feeder || !on ? `${feederText(source, feeder, on)}. ` : "") +
    "Queue switches are in config-manager.";
  const live = on && intake.switch?.source === "config-manager" && intake.switch?.enabled;
  return { text, tone: live ? "ok" : "warn" };
}
