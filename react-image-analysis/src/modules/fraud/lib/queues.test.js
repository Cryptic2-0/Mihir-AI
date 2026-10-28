import { describe, expect, it } from "vitest";

import {
  ageText,
  decoyStatus,
  feederOn,
  feederSwitchText,
  feederText,
  lastPassText,
  queueTone,
  spendText,
  tickText,
} from "./queues.js";

const queue = (over = {}) => ({
  switch: { enabled: true, source: "config-manager", ...(over.switch || {}) },
  cap_inr: 400,
  spent_today_inr: 10,
  waiting: 0,
  running: 0,
  failed: 0,
  ...over,
  ...(over.switch ? { switch: { enabled: true, source: "config-manager", ...over.switch } } : {}),
});

describe("queueTone", () => {
  it("is unreachable when the switch could not be read", () => {
    expect(queueTone(queue({ switch: { enabled: false, source: "unreachable" } }))).toBe(
      "unreachable",
    );
  });

  it("is failing when any job failed", () => {
    expect(queueTone(queue({ failed: 2 }))).toBe("failing");
  });

  it("is unreachable before failing", () => {
    expect(
      queueTone(queue({ failed: 2, switch: { enabled: false, source: "unreachable" } })),
    ).toBe("unreachable");
  });

  it("is off when the switch is off", () => {
    expect(queueTone(queue({ switch: { enabled: false, source: "config-manager" } }))).toBe("off");
  });

  it("is capped once the day's spend reaches the cap", () => {
    expect(queueTone(queue({ spent_today_inr: 400 }))).toBe("capped");
  });

  it("never caps a queue with no cap", () => {
    expect(queueTone(queue({ cap_inr: null, spent_today_inr: 9999 }))).toBe("idle");
  });

  it("is busy with work waiting or running, idle without", () => {
    expect(queueTone(queue({ waiting: 3 }))).toBe("busy");
    expect(queueTone(queue({ running: 1 }))).toBe("busy");
    expect(queueTone(queue())).toBe("idle");
  });
});

describe("ageText", () => {
  it("words hours and minutes", () => {
    expect(ageText("2026-10-15 09:00:00", "2026-10-15 11:10:00")).toBe("2 h 10 min");
  });

  it("words minutes alone", () => {
    expect(ageText("2026-10-15 09:00:00", "2026-10-15 09:03:30")).toBe("3 min");
  });

  it("words under a minute and the unknown", () => {
    expect(ageText("2026-10-15 09:00:00", "2026-10-15 09:00:20")).toBe("under 1 min");
    expect(ageText(null, "2026-10-15 09:00:20")).toBe("");
  });

  it("words days", () => {
    expect(ageText("2026-10-13 09:00:00", "2026-10-15 12:00:00")).toBe("2 d 3 h");
  });
});

describe("spendText", () => {
  it("shows spend against the cap, or no cap", () => {
    expect(spendText({ cap_inr: 400, spent_today_inr: 12.5 })).toBe("₹12.50 of ₹400");
    expect(spendText({ cap_inr: null, spent_today_inr: 3 })).toBe("₹3.00 · no cap");
  });
});

describe("tickText", () => {
  // `last_tick` is the result word of the worker's last pass, not a time.
  it("says what the last pass did, in words", () => {
    expect(tickText("off")).toBe("switched off");
    expect(tickText("capped")).toBe("stopped at today's cap");
    expect(tickText("idle")).toBe("nothing ready");
    expect(tickText("done")).toBe("finished a job");
    expect(tickText("retry")).toBe("a job failed and will be retried");
    expect(tickText("failed")).toBe("a job failed for good");
  });

  it("passes an unknown word through and says nothing for none", () => {
    expect(tickText("paused")).toBe("paused");
    expect(tickText("")).toBe("");
    expect(tickText(undefined)).toBe("");
  });

  it("says a job is in hand while one runs", () => {
    expect(tickText("running")).toBe("working on a job");
  });
});

describe("lastPassText", () => {
  // `last_tick_at` is the local time of that pass, so it is the one fed to `ageText`.
  it("says what the last pass did and how long ago", () => {
    const worker = { last_tick: "idle", last_tick_at: "2026-10-15 09:00:00" };
    expect(lastPassText(worker, "2026-10-15 09:05:00")).toBe("last pass: nothing ready, 5 min ago");
  });

  it("says how long the job in hand has run, not when a pass ended", () => {
    const worker = { last_tick: "running", last_tick_at: "2026-10-15 09:00:00" };
    expect(lastPassText(worker, "2026-10-15 09:12:00")).toBe("working on a job for 12 min");
    expect(lastPassText({ last_tick: "running" })).toBe("working on a job");
  });

  it("leaves the time out when there is none, and says nothing before the first pass", () => {
    expect(lastPassText({ last_tick: "done" })).toBe("last pass: finished a job");
    expect(lastPassText({ last_tick: "done", last_tick_at: "" })).toBe("last pass: finished a job");
    expect(lastPassText({})).toBe("");
    expect(lastPassText(undefined)).toBe("");
  });
});

describe("decoyStatus", () => {
  const data = (intake, decoy) => ({ feeder: { crm: {}, ...(decoy ? { decoy } : {}) }, queues: { intake } });

  it("names the intake switch and where switches live", () => {
    const { text, tone } = decoyStatus(data(queue({ switch: { enabled: false } })));
    expect(text).toBe(
      "Filed decoys are picked up by the intake queue. Intake: off. Queue switches are in config-manager.",
    );
    expect(tone).toBe("warn");
  });

  it("never words an unreadable switch as plain on or off", () => {
    const { text } = decoyStatus(
      data(queue({ switch: { enabled: false, source: "unreachable" } })),
    );
    expect(text).toContain("Intake: unreachable.");
    expect(decoyStatus(data(queue({ switch: { enabled: true, source: "stale" } }))).text).toContain(
      "Intake: on (stale).",
    );
  });

  it("speaks of the CRM feeder for visits filed into the CRM", () => {
    const { text } = decoyStatus(
      { feeder: { crm: { position: 14111209, last_poll_at: "2026-10-27 09:00:00" } }, queues: { intake: queue() } },
      "crm",
    );
    expect(text).toMatch(/^Visits filed into the CRM are picked up by the feeder/);
    expect(text).toContain("Feeder: up to date with the CRM, last visit 14111209");
  });

  it("adds the decoy feeder's place when /queues has one", () => {
    const { text, tone } = decoyStatus(
      data(queue(), { position: 900000012, last_poll_at: "2026-10-15 09:00:00" }),
    );
    expect(text).toContain("Intake: on.");
    expect(text).toContain("last visit 900000012");
    expect(tone).toBe("ok");
  });

  it("says so before the first answer", () => {
    expect(decoyStatus(null).text).toBe("Reading the queue status…");
  });

  it("warns that nothing is picked up while the feeder is stopped, even with intake on", () => {
    const { text, tone } = decoyStatus(
      {
        feeder: { crm: { position: 14111209 } },
        feeder_switch: { enabled: false, changed_at: "2026-10-28 09:00:00" },
        queues: { intake: queue() },
      },
      "crm",
    );
    expect(text).toContain("The feeder is stopped: start it on the Pipeline screen.");
    expect(text).toContain("Feeder: stopped at visit 14111209 of the CRM");
    expect(text).not.toContain("up to date");
    expect(tone).toBe("warn");
  });
});

describe("the feeder switch", () => {
  it("counts a missing switch as on: an API older than it always fed", () => {
    expect(feederOn({ feeder: {} })).toBe(true);
    expect(feederOn({ feeder_switch: { enabled: false } })).toBe(false);
    expect(feederOn({ feeder_switch: { enabled: true } })).toBe(true);
  });

  it("says who pressed Start or Stop and how long ago", () => {
    const now = new Date("2026-10-28T09:05:00");
    const at = "2026-10-28 09:00:00";
    expect(ageText(at, now)).toBe("5 min");
    expect(feederSwitchText({ enabled: true, changed_by: "ops", changed_at: at })).toMatch(
      /^Started by ops, .+ ago$/,
    );
    expect(feederSwitchText({ enabled: false, changed_by: "", changed_at: at })).toMatch(
      /^Stopped, .+ ago\. Nothing is read from the CRM until it is started$/,
    );
    expect(feederSwitchText({ enabled: false, changed_by: "", changed_at: null })).toBe(
      "Off: it has never been started, so nothing is read from the CRM",
    );
    expect(feederSwitchText(undefined)).toBe("No reading yet");
  });

  it("says where a stopped feeder stopped instead of calling it up to date", () => {
    expect(feederText("crm", { position: 42, last_poll_at: "2026-10-28 09:00:00" }, false)).toBe(
      "Feeder: stopped at visit 42 of the CRM",
    );
    expect(feederText("crm", undefined, false)).toBe("Feeder: stopped, not reading the CRM");
  });
});
