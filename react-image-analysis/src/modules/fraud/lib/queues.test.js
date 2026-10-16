import { describe, expect, it } from "vitest";

import { ageText, queueTone, spendText } from "./queues.js";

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
