import { beforeEach, describe, expect, it, vi } from "vitest";

let user = { name: "Soumya Sarkar" };
vi.mock("@/context/AuthContext", () => ({
  currentToken: () => "",
  currentUser: () => user,
}));

import {
  addStage, renameStage, defineStage, deleteStage, moveStage,
  publishVerdictRules, saveStageDraft, publishStageRules,
} from "./api";

let lastUrl;
let lastInit;

beforeEach(() => {
  user = { name: "Soumya Sarkar" };
  lastUrl = undefined;
  lastInit = undefined;
  vi.stubGlobal("fetch", vi.fn(async (url, init) => {
    lastUrl = url;
    lastInit = init;
    return { ok: true, json: async () => ({}) };
  }));
});

describe("rule edits record who made them", () => {
  it.each([
    ["addStage", (b) => addStage(b, { name: "x", definition: "d" })],
    ["renameStage", (b) => renameStage(b, "s1", "y")],
    ["defineStage", (b) => defineStage(b, "s1", "d")],
    ["moveStage", (b) => moveStage(b, "s1", 2)],
    ["publishVerdictRules", (b) => publishVerdictRules(b, { rules: [], settings: {} }, "n")],
    ["saveStageDraft", (b) => saveStageDraft(b, { body: "x" })],
    ["publishStageRules", (b) => publishStageRules(b, "body", undefined, "s")],
  ])("%s records the signed-in name", async (_, call) => {
    await call("http://api");
    expect(JSON.parse(lastInit.body).author).toBe("Soumya Sarkar");
  });

  it("deleteStage records the signed-in name", async () => {
    await deleteStage("http://api", "s1");
    expect(new URL(lastUrl).searchParams.get("author")).toBe("Soumya Sarkar");
  });

  it("a blank name stays blank and never becomes admin", async () => {
    user = { name: "" };
    await renameStage("http://api", "s1", "y");
    expect(JSON.parse(lastInit.body).author).toBe("");
    await publishVerdictRules("http://api", { rules: [], settings: {} }, "n");
    expect(JSON.parse(lastInit.body).author).toBe("");
  });

  it("a null author falls back to the signed-in name; a blank one stays blank", async () => {
    await publishStageRules("http://api", "body", null, "s");
    expect(JSON.parse(lastInit.body).author).toBe("Soumya Sarkar");
    await publishStageRules("http://api", "body", "", "s");
    expect(JSON.parse(lastInit.body).author).toBe("");
  });

  it("saveStageDraft without fields does not throw", async () => {
    await saveStageDraft("http://api");
    expect(JSON.parse(lastInit.body).author).toBe("Soumya Sarkar");
  });

  it("an explicit author still wins", async () => {
    await saveStageDraft("http://api", { body: "x", author: "Someone" });
    expect(JSON.parse(lastInit.body).author).toBe("Someone");
  });
});
