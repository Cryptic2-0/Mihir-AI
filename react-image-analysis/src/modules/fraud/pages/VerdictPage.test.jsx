// @vitest-environment jsdom
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";

import { decideReview, getReviewItem, getVerdicts } from "../api.js";
import VerdictPage from "./VerdictPage.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });
vi.mock("../api.js", async (importOriginal) => ({
  ...await importOriginal(), getVerdicts: vi.fn(), getReviewItem: vi.fn(), decideReview: vi.fn(),
}));

const DETAIL = "Candidate 8 is this same photograph, edited.";
const FIRST = "https://example.invalid/first.jpg";
const SECOND = "https://example.invalid/second.jpg";
const OLDER = "https://example.invalid/older.jpg";

// A pair filed against two IHBs and waiting on head office: the screenshot's row.
const ROW = {
  comparison_id: "c1",
  compared_at: "2026-10-28 10:00:00",
  flags: [{ key: "same_photo", label: "Same photograph", detail: DETAIL }],
  rules: [{ id: 1, name: "Edited copy of own photo", outcome: "fraud" }],
  verdict: "same_photo",
  band: "same_photo",
  comparable: true,
  similarity: 0.81,
  similarity_pct: 81,
  days_apart: 130,
  distance_m: 28,
  left_url: FIRST,
  right_url: SECOND,
  left_visit_date: "2026-10-01",
  right_visit_date: "2026-06-23",
  dealer_id: "233120077",
  left_dealer_id: "233120077",
  right_dealer_id: "233114087",
  same_dealer: false,
  same_user: true,
  approved: null,
  judgement: {
    answered: true,
    fraud: "fraud",
    fraud_confidence: 0.9,
    pair_reason: "One photograph filed twice.",
    dealer_match: "matches",
    dealer_compared: [`2026-05-01 ${OLDER}`],
  },
  review_state: "awaiting",
  review_reason: ["fraud"],
  review_image_id: "img-1",
  subject: "dh:1",
  needs_approval: true,
};

async function openOverlay() {
  getVerdicts.mockResolvedValue({ verdicts: [ROW], total: 1 });
  getReviewItem.mockResolvedValue({ rules: [], judge_reason: "" });
  render(
    <MemoryRouter initialEntries={["/report/verdict"]}>
      <VerdictPage baseUrl="/api" live revision={0} onNavigate={() => {}} />
    </MemoryRouter>,
  );
  fireEvent.click(await screen.findByText(DETAIL));
  return screen.getByRole("dialog");
}

const before = (a, b) => Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

describe("the verdict list and its overlay", () => {
  it("has no quick approve buttons, in the list or the overlay", async () => {
    await openOverlay();
    expect(screen.queryByTitle("Approve")).toBeNull();
    expect(screen.queryByTitle("Disapprove")).toBeNull();
    expect(screen.queryByTitle("Decision")).toBeNull();
    expect(screen.queryByText("Not decided")).toBeNull();
  });

  it("opens a photograph bigger in the page, never in another tab", async () => {
    const overlay = await openOverlay();
    expect(document.querySelector('a[target="_blank"]')).toBeNull();

    fireEvent.click(within(overlay).getByRole("button", { name: "Open the second photograph bigger" }));
    const big = screen.getByRole("dialog", { name: "Second photograph" });
    expect(within(big).getByRole("img").getAttribute("src")).toBe(SECOND);

    // Escape closes the photograph and leaves the overlay open.
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "Second photograph" })).toBeNull();
    expect(screen.getByRole("dialog")).toBe(overlay);

    fireEvent.click(within(overlay).getByRole("button", { name: "Open the IHB photo of 2026-05-01 bigger" }));
    const older = screen.getByRole("dialog", { name: "IHB photo of 2026-05-01" });
    expect(within(older).getByRole("img").getAttribute("src")).toBe(OLDER);
  });

  it("puts the features first and the verdict texts at the bottom", async () => {
    const overlay = await openOverlay();
    const rules = within(overlay).getByText("Rules that fired");
    const photo = within(overlay).getByRole("button", { name: "Open the second photograph bigger" });
    const readings = within(overlay).getByText("This pair");
    const call = within(overlay).getByText("What the model decided");
    const detail = within(overlay).getByText(DETAIL);
    const standing = within(overlay).getByText(/held out of a stage reading/);

    expect(before(rules, photo)).toBe(true);
    expect(before(photo, readings)).toBe(true);
    for (const text of [call, detail, standing]) expect(before(readings, text)).toBe(true);
  });

  // Stage, 2026-11-19: a fraud flag waiting on head office was told it had been
  // "turned away at intake and somebody at the site objected" -- the sentence the
  // queue had when it held only objections. The wording follows the reason now.
  async function openWith(row) {
    getVerdicts.mockResolvedValue({ verdicts: [row], total: 1 });
    getReviewItem.mockResolvedValue({ rules: [], judge_reason: "" });
    render(
      <MemoryRouter initialEntries={["/report/verdict"]}>
        <VerdictPage baseUrl="/api" live revision={0} onNavigate={() => {}} />
      </MemoryRouter>,
    );
    fireEvent.click(await screen.findByText(DETAIL));
    return screen.getByRole("dialog");
  }

  it("says a fraud flag is a fraud flag, not an objection, while it waits", async () => {
    const overlay = await openWith({ ...ROW, challenged: false, review_reason: ["fraud"] });
    expect(within(overlay).getByText(/The fraud check flagged this photograph/)).toBeTruthy();
    expect(within(overlay).getByText(/held out of a stage reading until head office rules/)).toBeTruthy();
    expect(within(overlay).queryByText(/somebody at the site objected/)).toBeNull();
  });

  it("keeps the objection wording for a photograph that came through on an objection", async () => {
    const overlay = await openWith({
      ...ROW, challenged: true, review_reason: ["challenge"], challenger: "field officer",
    });
    expect(within(overlay).getByText(/somebody at the site objected/)).toBeTruthy();
    expect(within(overlay).queryByText(/The fraud check flagged this photograph/)).toBeNull();
  });

  it("names the IHB behind each photograph, and calls it an IHB", async () => {
    expect(await openOverlay()).toBeTruthy();
    const card = (side) =>
      screen.getByRole("button", { name: `Open the ${side} photograph bigger` }).closest("figure");
    expect(within(card("first")).getByTitle(/IHB 233120077$/)).toBeTruthy();
    expect(within(card("second")).getByTitle(/IHB 233114087$/)).toBeTruthy();

    expect(screen.getByText("IHB's visits →")).toBeTruthy();
    expect(screen.queryByText(/Dealer's visits/)).toBeNull();
    expect(screen.getByTitle("IHB")).toBeTruthy();
    expect(screen.queryByTitle("Dealer")).toBeNull();
    expect(screen.getByPlaceholderText("IHB or FE — number or name")).toBeTruthy();
  });

  it("keeps ruled photographs off Needs a look and lists them under Decided", async () => {
    getVerdicts.mockResolvedValue({ verdicts: [ROW], total: 1, decided_total: 4 });
    getReviewItem.mockResolvedValue({ rules: [], judge_reason: "" });
    render(
      <MemoryRouter initialEntries={["/report/verdict?reason=too_similar&pipeline_state=in_review"]}>
        <VerdictPage baseUrl="/api" live revision={0} onNavigate={() => {}} />
      </MemoryRouter>,
    );
    await screen.findByText(DETAIL);
    expect(getVerdicts.mock.calls.at(-1)[1]).toMatchObject({ needs_person: true, flag: "too_similar" });

    fireEvent.click(screen.getByRole("button", { name: "Decided" }));

    await waitFor(() => expect(getVerdicts.mock.calls.at(-1)[1].decided).toBe(true));
    const asked = getVerdicts.mock.calls.at(-1)[1];
    expect(asked.needs_person).toBeUndefined();
    // The reason and the pipeline status stay: "the decided reused photographs".
    expect(asked).toMatchObject({ flag: "too_similar", pipeline_state: "in_review" });
  });

  it("moves on to the next row once a photograph is ruled on, and closes after the last", async () => {
    const NEXT_DETAIL = "Candidate 3 is the same scaffold, recoloured.";
    const next = {
      ...ROW, comparison_id: "c2", review_image_id: "img-2", subject: "dh:2",
      flags: [{ key: "same_photo", label: "Same photograph", detail: NEXT_DETAIL }],
    };
    getVerdicts.mockResolvedValue({ verdicts: [ROW, next], total: 2 });
    getReviewItem.mockResolvedValue({ rules: [], judge_reason: "" });
    decideReview.mockResolvedValue({ note: "Fraud", reviewer: "soumya" });
    render(
      <MemoryRouter initialEntries={["/report/verdict"]}>
        <VerdictPage baseUrl="/api" live revision={0} onNavigate={() => {}} />
      </MemoryRouter>,
    );
    fireEvent.click(await screen.findByText(DETAIL));

    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Fraud" }));
    await waitFor(() => expect(within(screen.getByRole("dialog")).getByText(NEXT_DETAIL)).toBeTruthy());
    expect(decideReview.mock.calls[0][1]).toBe("img-1");

    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Not fraud" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(decideReview.mock.calls[1][1]).toBe("img-2");
  });

  it("keeps the reason, state and status in one Filters menu, with no Refresh", async () => {
    getVerdicts.mockResolvedValue({ verdicts: [ROW], total: 1 });
    getReviewItem.mockResolvedValue({ rules: [], judge_reason: "" });
    render(
      <MemoryRouter initialEntries={["/report/verdict?reason=too_similar&pipeline_state=in_review"]}>
        <VerdictPage baseUrl="/api" live revision={0} onNavigate={() => {}} />
      </MemoryRouter>,
    );
    await screen.findByText(DETAIL);
    expect(screen.queryByRole("button", { name: "Refresh" })).toBeNull();
    expect(screen.queryByText("All states")).toBeNull();

    expect(screen.getByText("Status: In review")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Filters (1)" }));
    expect(screen.getByText("All states")).toBeTruthy();
    expect(screen.queryByText("All statuses")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));

    await waitFor(() => expect(getVerdicts.mock.calls.at(-1)[1].flag).toBeUndefined());
    expect(getVerdicts.mock.calls.at(-1)[1].pipeline_state).toBeUndefined();
    expect(screen.getByRole("button", { name: "Filters" })).toBeTruthy();
  });

  describe("the open row survives Back", () => {
    function Harness() {
      const location = useLocation();
      const navigate = useNavigate();
      return (
        <>
          <output aria-label="Current URL">{location.pathname}{location.search}</output>
          <button onClick={() => navigate("/workflow/x")}>Go elsewhere</button>
          <button onClick={() => navigate(-1)}>Browser back</button>
          {location.pathname === "/report/verdict" && (
            <VerdictPage baseUrl="/api" live revision={0} onNavigate={() => {}} />
          )}
        </>
      );
    }
    const NEXT = { ...ROW, comparison_id: "c2", review_image_id: "img-2",
      flags: [{ key: "same_photo", label: "Same photograph", detail: "The second pair." }] };
    function mount(url) {
      getVerdicts.mockResolvedValue({ verdicts: [ROW, NEXT], total: 2 });
      getReviewItem.mockResolvedValue({ rules: [], judge_reason: "" });
      render(
        <MemoryRouter initialEntries={["/report/pipeline", url]} initialIndex={1}>
          <Harness />
        </MemoryRouter>,
      );
    }
    const url = () => screen.getByLabelText("Current URL").textContent;

    it("keeps the open row in the URL, and Back from another screen reopens it", async () => {
      mount("/report/verdict");
      fireEvent.click(await screen.findByText(DETAIL));
      expect(url()).toBe("/report/verdict?open=c1");
      fireEvent.click(screen.getByText("Go elsewhere"));
      fireEvent.click(screen.getByText("Browser back"));
      const overlay = await screen.findByRole("dialog");
      expect(within(overlay).getByText(DETAIL)).toBeTruthy();
    });

    it("steps through rows without adding Back steps", async () => {
      mount("/report/verdict");
      fireEvent.click(await screen.findByText(DETAIL));
      fireEvent.keyDown(window, { key: "ArrowRight" });
      expect(url()).toBe("/report/verdict?open=c2");
      fireEvent.click(screen.getByText("Browser back"));
      expect(url()).toBe("/report/pipeline");
    });

    it("drops an open id that is not on the page", async () => {
      mount("/report/verdict?open=gone");
      await screen.findByText(DETAIL);
      await waitFor(() => expect(url()).toBe("/report/verdict"));
      expect(screen.queryByRole("dialog")).toBeNull();
    });
  });

  describe("opening a row keeps the rest of the address", () => {
    function Harness() {
      const location = useLocation();
      return (
        <>
          <output aria-label="Current URL">{location.pathname}{location.search}</output>
          <VerdictPage baseUrl="/api" live revision={0} onNavigate={() => {}} />
        </>
      );
    }
    const NEXT = { ...ROW, comparison_id: "c2", review_image_id: "img-2",
      flags: [{ key: "same_photo", label: "Same photograph", detail: "The second pair." }] };
    function mount(url) {
      getVerdicts.mockResolvedValue({ verdicts: [ROW, NEXT], total: 2 });
      getReviewItem.mockResolvedValue({ rules: [], judge_reason: "" });
      render(<MemoryRouter initialEntries={[url]}><Harness /></MemoryRouter>);
    }
    const url = () => screen.getByLabelText("Current URL").textContent;

    it("keeps the chosen tab when a row is opened", async () => {
      mount("/report/verdict");
      await screen.findByText(DETAIL);
      fireEvent.click(screen.getByRole("button", { name: "All" }));
      await waitFor(() => expect(url()).toBe("/report/verdict?show=all"));
      fireEvent.click(await screen.findByText(DETAIL));
      expect(url()).toBe("/report/verdict?show=all&open=c1");
    });

    it("steps on from the row a link opened", async () => {
      mount("/report/verdict?open=c1");
      await screen.findByRole("dialog");
      fireEvent.keyDown(window, { key: "ArrowRight" });
      expect(url()).toBe("/report/verdict?open=c2");
    });
  });

  it("filters by fraud type: each verdict rule that fired", async () => {
    getVerdicts.mockResolvedValue({ verdicts: [ROW], total: 1, rule_mix: [
      { id: "edited_copy_own_photo", name: "Edited copy of own photo", outcome: "suspected", photos: 82 },
      { id: "edited_copy_other_account", name: "Edited copy on another account", outcome: "fraud", photos: 71 },
    ] });
    getReviewItem.mockResolvedValue({ rules: [], judge_reason: "" });
    render(
      <MemoryRouter initialEntries={["/report/verdict"]}>
        <VerdictPage baseUrl="/api" live revision={0} onNavigate={() => {}} />
      </MemoryRouter>,
    );
    await screen.findByText(DETAIL);
    fireEvent.click(screen.getByRole("button", { name: "Filters" }));
    fireEvent.click(screen.getByRole("button", { name: "All fraud types" }));
    fireEvent.click(screen.getByRole("option", { name: /Edited copy on another account/ }));

    await waitFor(() => expect(getVerdicts.mock.calls.at(-1)[1].rule).toBe("edited_copy_other_account"));
    expect(screen.getByRole("button", { name: "Filters (1)" })).toBeTruthy();
  });

  it("shows the evidence of a row only a verdict rule flagged", async () => {
    const RULE = "The AI judge called this a reused photo, and the two are 0.95 alike.";
    const JUDGE = "Candidate 1 shows the same scaffold, re-photographed off a screen.";
    const ruled = {
      ...ROW, comparison_id: "c9", flags: [],
      rules: [{ id: "judge_reused", name: "AI judge says reused", outcome: "suspected", reason: RULE }],
      judgement: { ...ROW.judgement, fraud: "suspected", pair_reason: JUDGE },
    };
    getVerdicts.mockResolvedValue({ verdicts: [ruled], total: 1 });
    getReviewItem.mockResolvedValue({ rules: [], judge_reason: "" });
    render(
      <MemoryRouter initialEntries={["/report/verdict?open=c9"]}>
        <VerdictPage baseUrl="/api" live revision={0} onNavigate={() => {}} />
      </MemoryRouter>,
    );
    const overlay = await screen.findByRole("dialog");

    expect(within(overlay).getByRole("heading", { level: 2 }).textContent).toBe("AI judge says reused");
    expect(within(overlay).queryByText("Nothing flagged")).toBeNull();
    expect(within(overlay).getByText(RULE)).toBeTruthy();
    expect(within(overlay).getByText(JUDGE)).toBeTruthy();
    // The photo the rule set it beside, not the upload alone.
    expect(within(overlay).getByRole("button", { name: "Open the second photograph bigger" })).toBeTruthy();
    // And the list behind says the same: the rule as the verdict, its sentence as the Why.
    expect(screen.getAllByText(RULE).length).toBe(2);
  });

  describe("draws the second photo only for a rule about a second photo", () => {
    async function openRuled(rules) {
      const row = { ...ROW, comparison_id: "c7", flags: [], rules };
      getVerdicts.mockResolvedValue({ verdicts: [row], total: 1 });
      getReviewItem.mockResolvedValue({ rules: [], judge_reason: "" });
      render(
        <MemoryRouter initialEntries={["/report/verdict?open=c7"]}>
          <VerdictPage baseUrl="/api" live revision={0} onNavigate={() => {}} />
        </MemoryRouter>,
      );
      return screen.findByRole("dialog");
    }

    it("shows the upload alone for a finding about the upload itself", async () => {
      const overlay = await openRuled([
        { id: "no_building_work", name: "No building work", outcome: "suspected",
          kind: "staged_or_unrelated", reason: "The photo shows no building work." },
      ]);
      expect(within(overlay).getByRole("heading", { level: 2 }).textContent).toBe("No building work");
      expect(within(overlay).getByRole("button", { name: "Open the upload photograph bigger" })).toBeTruthy();
      expect(within(overlay).queryByRole("button", { name: "Open the second photograph bigger" })).toBeNull();
    });

    it("shows both photos when any raised rule matched another photo", async () => {
      const overlay = await openRuled([
        { id: "no_building_work", name: "No building work", outcome: "suspected", kind: "staged_or_unrelated" },
        { id: "shared_between_accounts", name: "Shared between accounts", outcome: "suspected", kind: "wrong_place" },
      ]);
      expect(within(overlay).getByRole("button", { name: "Open the second photograph bigger" })).toBeTruthy();
    });

    it("leaves a note out of it: a note alongside an upload finding is still the upload alone", async () => {
      const overlay = await openRuled([
        { id: "selfie_let_through", name: "Selfie let through at the door", outcome: "suspected",
          kind: "staged_or_unrelated" },
        { id: "nothing_to_compare", name: "Nothing to compare against", outcome: "note", kind: "none" },
      ]);
      expect(within(overlay).queryByRole("button", { name: "Open the second photograph bigger" })).toBeNull();
    });
  });
});
