import { describe, expect, it } from "vitest";

import { comparedPhotos } from "./buildingCheck.js";

describe("comparedPhotos", () => {
  it("reads each stored entry as a day and a link, in order", () => {
    expect(
      comparedPhotos([
        "2026-04-06 https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI_1.png",
        "2026-03-20 https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI_2.png",
      ]),
    ).toEqual([
      { day: "2026-04-06", url: "https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI_1.png" },
      { day: "2026-03-20", url: "https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI_2.png" },
    ]);
  });

  it("keeps an undated photo without a day, and drops what is not an entry", () => {
    expect(comparedPhotos(["? https://x.example/a.jpg", "", "no-link", null])).toEqual([
      { day: "", url: "https://x.example/a.jpg" },
    ]);
    expect(comparedPhotos(undefined)).toEqual([]);
  });
});
