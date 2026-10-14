import { describe, expect, it } from "vitest";

import { abortable } from "./api.js";

describe("a shared request seen through one caller's signal", () => {
  it("answers when nobody aborts", async () => {
    await expect(abortable(Promise.resolve(7), new AbortController().signal)).resolves.toBe(7);
  });

  it("lets one caller stop waiting without touching the shared request", async () => {
    let finish;
    const shared = new Promise((resolve) => {
      finish = resolve;
    });
    const mine = new AbortController();
    const theirs = abortable(shared, new AbortController().signal);
    const waiting = abortable(shared, mine.signal);
    mine.abort();
    await expect(waiting).rejects.toMatchObject({ name: "AbortError" });
    finish("status");
    await expect(theirs).resolves.toBe("status");
  });

  it("refuses at once when already aborted", async () => {
    const done = new AbortController();
    done.abort();
    await expect(abortable(Promise.resolve(1), done.signal)).rejects.toMatchObject({
      name: "AbortError",
    });
  });
});
