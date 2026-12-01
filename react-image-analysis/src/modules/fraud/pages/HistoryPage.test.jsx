// @vitest-environment jsdom
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";

import {
  findFieldUsers, getEmployeeProfile, getFraudEmployee, getFraudEmployees, getHistory,
  getHistoryBreakdown, getHistoryGroups, getVerdict, decideReview, getReviewItem,
} from "../api.js";
import { historySubject, routeFor, screenFromLocation } from "../routes.js";
import HistoryPage from "./HistoryPage.jsx";

vi.hoisted(async () => { globalThis.React = (await import("react")).default; });
vi.mock("../api.js", async (importOriginal) => ({
  ...await importOriginal(),
  findFieldUsers: vi.fn(), findDealersForHistory: vi.fn(), getHistory: vi.fn(), getHistoryBreakdown: vi.fn(),
  getFraudEmployees: vi.fn(), getEmployeeProfile: vi.fn(), getFraudEmployee: vi.fn(),
  getHistoryGroups: vi.fn(), getVerdict: vi.fn(), decideReview: vi.fn(), getReviewItem: vi.fn(),
}));
vi.mock("../components/Subject.jsx", () => ({
  DealerName: () => null, ProjectName: () => null, UserName: () => null,
}));

const NAME = "Ruhul Amin Sheikh";
const PERSON = { emp_id: 4666, name: NAME, label: NAME, code: "EMP4666" };
const visit = (dh_id) => ({ dh_id, visit_date: "2026-10-01", entry_timestamp: "2026-10-01 10:00:00" });
const PROFILE = {
  emp_id: "4666", name: NAME, code: "RAS-4666", active: true, state: "Bihar",
  manager: "R. Sen", joined: "2021-06-01", known: true,
};
const fraudCase = (n) => ({
  dh_id: n, comparison_id: `c${n}`, headline: `Headline ${n}`,
  filed: { url: "https://x/a.png", turn: 0, date: "2026-04-24", ihb_id: "233", ihb_name: "ADEEB ANJUM" },
  matched: { url: "https://x/b.png", turn: 0, date: "2026-04-03", ihb_id: "234", ihb_name: "TAUSIK" },
  ruling: { reviewer: "soumya", decided_at: "2026-10-29 14:23:28", note: "Fraud", note_is_default: true },
});
const REPORT = (frauds) => ({
  emp_id: "4666", name: NAME,
  employee: { code: "RAS-4666", active: true, state: "Bihar", manager: "R. Sen", joined: "2021-06-01" },
  activity: null,
  summary: { frauds, different_ihb: 0, same_ihb: 0, first_filed: null, last_filed: null,
             first_ruled: null, last_ruled: null },
  frauds: Array.from({ length: frauds }, (_, at) => fraudCase(at + 1)),
  refusals: [], coverage: {}, sources: { crm: "ok" },
});
const counterpart = (n) => ({
  id: `D${n}`, label: `IHB ${n}`, visits: 100 - n, examined: 4, refused: 1, flagged: n === 2 ? 2 : 0,
});

function Harness() {
  const location = useLocation();
  const navigate = useNavigate();
  const onNavigate = (screen, options = {}) =>
    navigate(routeFor(screen, options), { state: { subject: options.subject || null } });
  return (
    <>
      <output aria-label="Current URL">{location.pathname}{location.search}</output>
      <button onClick={() => navigate("/workflow/x")}>Go elsewhere</button>
      <button onClick={() => navigate("/history/dealer/99")}>Go to IHB 99</button>
      <button onClick={() => navigate(-1)}>Browser back</button>
      {screenFromLocation(location.pathname) === "history" && (
        <HistoryPage
          baseUrl="/api"
          live
          revision={0}
          onNavigate={onNavigate}
          subject={historySubject(location.pathname, location.state)}
        />
      )}
    </>
  );
}

function open(url = "/history") {
  return render(<MemoryRouter initialEntries={[url]}><Harness /></MemoryRouter>);
}

const url = () => screen.getByLabelText("Current URL").textContent;

beforeEach(() => {
  findFieldUsers.mockResolvedValue({ users: [PERSON] });
  getHistory.mockImplementation(async (_base, kind, id) => {
    if (String(id) === "999999") throw new Error("No such field employee");
    if (kind === "dealer") {
      return { kind: "dealer", dealer: { dealer_id: "99", code: "99", label: "An IHB" },
        visits: [visit(7)], total: 1, coverage: { known: true, visits: 1, flagged: 0 } };
    }
    return {
      kind: "user", user: PERSON, visits: [visit(1), visit(2)], total: 60,
      coverage: { known: true, visits: 60, flagged: 0 },
    };
  });
  getHistoryBreakdown.mockResolvedValue({ counterparts: [], months: [], counterpart_total: 0 });
  getFraudEmployees.mockResolvedValue({ employees: [
    { emp_id: "3453", name: "Ekramul Haque", frauds: 23, refusals_upheld: 0, items: [] },
  ], untied: 0, excluded_reviewers: [] });
  getEmployeeProfile.mockResolvedValue(PROFILE);
  getFraudEmployee.mockRejectedValue(Object.assign(new Error("No upheld ruling"), { status: 404 }));
});

afterEach(() => {
  window.localStorage.removeItem("vv.historyView");
  cleanup();
  vi.resetAllMocks();
});

describe("History keeps its place", () => {
  it("brings the employee back after leaving the page and pressing Back", async () => {
    open("/history");
    fireEvent.change(screen.getByPlaceholderText("name or employee id"), { target: { value: "Ruhul" } });
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(NAME) }));
    await waitFor(() => expect(url()).toBe("/history/user/4666"));
    expect(await screen.findByRole("heading", { name: NAME })).toBeTruthy();

    fireEvent.click(screen.getByText("Go elsewhere"));
    fireEvent.click(screen.getByText("Browser back"));

    expect(await screen.findByRole("heading", { name: NAME })).toBeTruthy();
    expect(screen.queryByText("Nobody chosen yet")).toBeNull();
  });

  it("opens a link to a person with no label in hand, and names them from the answer", async () => {
    open("/history/user/4666");
    expect(await screen.findByRole("heading", { name: NAME })).toBeTruthy();
    expect(getHistory.mock.calls[0][2]).toBe(4666);
  });

  it("shows the error for a person who does not exist", async () => {
    open("/history/user/999999");
    expect(await screen.findByText(/No such field employee/)).toBeTruthy();
  });

  it("keeps the visit page and the open visit across Back", async () => {
    open("/history/user/4666?offset=50&visit=2");
    await waitFor(() => expect(getHistory).toHaveBeenCalled());
    expect(getHistory.mock.calls.at(-1)[3]).toMatchObject({ offset: 50 });
    expect(await screen.findByRole("dialog")).toBeTruthy();
  });

  it("keeps the person when a visit is opened after choosing them", async () => {
    open("/history");
    fireEvent.change(screen.getByPlaceholderText("name or employee id"), { target: { value: "Ruhul" } });
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(NAME) }));
    await screen.findByRole("heading", { name: NAME });
    fireEvent.click(document.querySelector("[data-visit='1']") || screen.getAllByRole("button", { name: /2026-10-01/ })[0]);
    await waitFor(() => expect(url()).toMatch(/^\/history\/user\/4666\?visit=/));
    expect(screen.queryByText("Nobody chosen yet")).toBeNull();
  });

  it("keeps the open visit when Back returns from another person", async () => {
    open("/history/user/4666?visit=1");
    expect(await screen.findByRole("dialog")).toBeTruthy();
    fireEvent.click(screen.getByText("Go to IHB 99"));
    await screen.findByRole("heading", { name: "An IHB" });
    fireEvent.click(screen.getByText("Browser back"));
    await screen.findByRole("heading", { name: NAME });
    expect(url()).toBe("/history/user/4666?visit=1");
    expect(await screen.findByRole("dialog")).toBeTruthy();
  });

  it("reads the history once when a visit is opened", async () => {
    open("/history");
    fireEvent.change(screen.getByPlaceholderText("name or employee id"), { target: { value: "Ruhul" } });
    fireEvent.click(await screen.findByRole("button", { name: new RegExp(NAME) }));
    await screen.findByRole("heading", { name: NAME });
    await waitFor(() => expect(getHistoryBreakdown).toHaveBeenCalled());
    const before = getHistory.mock.calls.length;
    fireEvent.click(screen.getAllByRole("button", { name: /2026-10-01/ })[0]);
    await screen.findByRole("dialog");
    await new Promise((resolve) => setTimeout(resolve, 400));
    expect(getHistory.mock.calls.length).toBe(before);
  });

  it("never asks for employee 0 on an IHB link", async () => {
    open("/history/dealer/99");
    await screen.findByRole("heading", { name: "An IHB" });
    expect(getHistoryBreakdown.mock.calls.every((call) => call[1] === "dealer")).toBe(true);
    expect(getHistory.mock.calls.every((call) => call[1] === "dealer")).toBe(true);
  });

  it("keeps the search while nobody is chosen; the fraud employees moved to Employees", async () => {
    open("/history");
    expect(await screen.findByRole("heading", { name: "Whose history" })).toBeTruthy();
    expect(screen.getByPlaceholderText("name or employee id")).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Fraud employees" })).toBeNull();
  });

  it("does not show them with somebody open", async () => {
    open("/history/user/4666");
    await screen.findByRole("heading", { name: NAME });
    expect(screen.queryByRole("heading", { name: "Fraud employees" })).toBeNull();
  });
});

describe("An employee's page reads as a report", () => {
  const MONTH_BUTTON = /^(Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec|Jan|Feb|Mar) \d{4},/;

  it("sets the employee's facts out as labelled blocks", async () => {
    open("/history/user/4666");
    await screen.findByRole("heading", { name: NAME });

    for (const [label, value] of [
      ["Code", "RAS-4666"], ["Reports to", "R. Sen"], ["Joined", "2021-06-01"], ["State", "Bihar"],
    ]) {
      const block = (await screen.findByText(label)).parentElement;
      expect(within(block).getByText(value)).toBeTruthy();
    }
  });

  it("keeps the blocks and says why when the CRM could not be read", async () => {
    getEmployeeProfile.mockResolvedValue({ emp_id: "4666", known: false });
    open("/history/user/4666");

    expect(await screen.findByText(/the CRM could not be read, so the manager, state/i)).toBeTruthy();
    expect(screen.getByText("Reports to")).toBeTruthy();
  });

  it("always draws the twelve months of April 2026 to March 2027", async () => {
    open("/history/user/4666");
    await screen.findByRole("heading", { name: NAME });
    await waitFor(() => expect(getHistoryBreakdown).toHaveBeenCalled());

    const months = await screen.findAllByRole("button", { name: MONTH_BUTTON });
    expect(months).toHaveLength(12);
    expect(months[0].getAttribute("aria-label")).toMatch(/^Apr 2026,/);
    expect(months[11].getAttribute("aria-label")).toMatch(/^Mar 2027,/);
  });

  it("does not draw a failed read as an empty year", async () => {
    getHistoryBreakdown.mockRejectedValue(new Error("boom"));
    open("/history/user/4666");

    expect(await screen.findByText("The monthly figures could not be read.")).toBeTruthy();
  });

  it("narrows the visits to a month clicked on the graph", async () => {
    getHistoryBreakdown.mockResolvedValue({
      counterparts: [], months: [{ month: "2026-04", visits: 5 }], counterpart_total: 0,
    });
    open("/history/user/4666");
    await screen.findByRole("heading", { name: NAME });

    fireEvent.click(await screen.findByRole("button", { name: /^Apr 2026, 5 visits/ }));

    await waitFor(() => expect(getHistory.mock.calls.at(-1)[3]).toMatchObject({
      date_from: "2026-04-01", date_to: "2026-04-30",
    }));
  });
});

describe("Findings on the employee's page", () => {
  it("lists the confirmed frauds and opens the whole report from See all", async () => {
    getFraudEmployee.mockResolvedValue(REPORT(4));
    open("/history/user/4666");

    expect(await screen.findByText("4 confirmed frauds")).toBeTruthy();
    expect(screen.getByText("Headline 1")).toBeTruthy();
    expect(screen.queryByText("Headline 4")).toBeNull();          // three on the card, the rest behind See all
    fireEvent.click(screen.getByRole("button", { name: "See all 4" }));

    const report = await screen.findByRole("dialog");
    expect(await within(report).findByText("Confirmed frauds (4)")).toBeTruthy();
    expect(url()).toContain("all=findings");
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(url()).not.toContain("all="));
  });

  it("tells an employee with no ruling so, and does not call it an error", async () => {
    open("/history/user/4666");

    expect(await screen.findByText(/has not upheld any ruling on this employee/)).toBeTruthy();
    expect(screen.queryByText(/could not be read:/)).toBeNull();
  });

  it("does not mistake a failed read for no ruling", async () => {
    getFraudEmployee.mockRejectedValue(Object.assign(new Error("boom"), { status: 502 }));
    open("/history/user/4666");

    expect(await screen.findByText(/The findings could not be read: boom/)).toBeTruthy();
    expect(screen.queryByText(/has not upheld any ruling/)).toBeNull();
  });

  it("is not asked for on an IHB's page", async () => {
    open("/history/dealer/99");
    await screen.findByRole("heading", { name: "An IHB" });

    expect(getFraudEmployee).not.toHaveBeenCalled();
    expect(getEmployeeProfile).not.toHaveBeenCalled();
    expect(screen.queryByText("Findings")).toBeNull();
  });
});

describe("See all", () => {
  const manyIhbs = () => getHistoryBreakdown.mockImplementation(async (_base, _kind, _id, params) => ({
    counterparts: Array.from({ length: params.limit <= 5 ? params.limit : 50 }, (_, at) => counterpart(at + 1)),
    counterpart_total: 40, rest_visits: 900, months: [], known: true,
    offset: params.offset || 0,
  }));

  it("opens every IHB in a popup and narrows the visits to the one chosen", async () => {
    manyIhbs();
    open("/history/user/4666");
    await screen.findByRole("heading", { name: NAME });

    fireEvent.click(await screen.findByRole("button", { name: "See all 40" }));
    const popup = await screen.findByRole("dialog");
    expect(within(popup).getByRole("heading", { name: "All IHBs" })).toBeTruthy();
    expect(url()).toContain("all=ihbs");
    await waitFor(() => expect(getHistoryBreakdown.mock.calls.at(-1)[3]).toMatchObject({
      limit: 50, offset: 0, sort: "visits",
    }));

    fireEvent.click(await within(popup).findByRole("button", { name: "IHB 2" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(url()).not.toContain("all=");
    await waitFor(() => expect(getHistory.mock.calls.at(-1)[3]).toMatchObject({ counterpart: "D2" }));
    // The narrowing is named, and can be taken off again where it is shown.
    expect(await screen.findByText("IHB: IHB 2")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Remove IHB: IHB 2" }));
    await waitFor(() => expect(getHistory.mock.calls.at(-1)[3].counterpart).toBeUndefined());
  });

  it("asks for the next fifty when the list is paged, and in another order when told", async () => {
    manyIhbs();
    open("/history/user/4666?all=ihbs");
    const popup = await screen.findByRole("dialog");
    await within(popup).findByRole("button", { name: "IHB 1" });

    fireEvent.click(within(popup).getByRole("button", { name: "Most flagged" }));

    await waitFor(() => expect(getHistoryBreakdown.mock.calls.at(-1)[3]).toMatchObject({
      sort: "flagged", offset: 0,
    }));
  });

  it("opens the whole visit wall, and a visit opened over it takes Escape first", async () => {
    open("/history/user/4666");
    await screen.findByRole("heading", { name: NAME });

    fireEvent.click(await screen.findByRole("button", { name: "See all 60 visits" }));
    const wall = await screen.findByRole("dialog");
    expect(within(wall).getByRole("heading", { name: "All visits" })).toBeTruthy();
    expect(within(wall).getByRole("navigation", { name: "Pages" })).toBeTruthy();
    expect(url()).toContain("all=visits");

    fireEvent.click(within(wall).getAllByRole("button", { name: /2026-10-01/ })[0]);
    await waitFor(() => expect(url()).toContain("visit="));
    expect(screen.getAllByRole("dialog")).toHaveLength(2);

    fireEvent.keyDown(window, { key: "Escape" });               // closes the visit only
    await waitFor(() => expect(url()).not.toContain("visit="));
    expect(url()).toContain("all=visits");
    expect(screen.getAllByRole("dialog")).toHaveLength(1);

    fireEvent.keyDown(window, { key: "Escape" });               // then the wall
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(url()).not.toContain("all=");
  });

  it("draws the visits card's switch as every report does: List, then Grid", async () => {
    window.localStorage.removeItem("vv.historyView");
    open("/history/user/4666");
    await screen.findByRole("heading", { name: NAME });
    const card = (await screen.findByRole("heading", { name: "Visits" })).closest("section");
    const list = within(card).getByRole("button", { name: "List" });
    const grid = within(card).getByRole("button", { name: "Grid" });
    expect(Boolean(list.compareDocumentPosition(grid) & Node.DOCUMENT_POSITION_FOLLOWING)).toBe(true);
    expect(within(card).queryByRole("button", { name: "Photos" })).toBeNull();
  });

  it("shows the page's visits as a list when List is chosen, and opens a visit from a row", async () => {
    window.localStorage.removeItem("vv.historyView");
    open("/history/user/4666");
    await screen.findByRole("heading", { name: NAME });
    const card = (await screen.findByRole("heading", { name: "Visits" })).closest("section");
    expect(within(card).queryByRole("table")).toBeNull();

    fireEvent.click(within(card).getByRole("button", { name: "List" }));
    const table = within(card).getByRole("table");
    expect(within(table).getByText("What happened")).toBeTruthy();
    expect(within(table).getAllByRole("row")).toHaveLength(3);       // header + two visits
    expect(screen.queryByRole("dialog")).toBeNull();                 // on the page, not a popup

    fireEvent.click(within(table).getAllByRole("row")[1]);
    await waitFor(() => expect(url()).toContain("visit=1"));
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(url()).not.toContain("visit="));

    // The choice is one for the screen: See all opens in the list too.
    fireEvent.click(screen.getByRole("button", { name: "See all 60 visits" }));
    expect(within(await screen.findByRole("dialog")).getByRole("table")).toBeTruthy();
  });

  it("is part of the address, so a link or a reload lands on the open popup", async () => {
    open("/history/user/4666?all=visits");

    const wall = await screen.findByRole("dialog");
    expect(within(wall).getByRole("heading", { name: "All visits" })).toBeTruthy();
  });

  it("ignores a popup name it does not know", async () => {
    open("/history/user/4666?all=nonsense");
    await screen.findByRole("heading", { name: NAME });

    expect(screen.queryByRole("dialog")).toBeNull();
  });
});


describe("Groups on the Flagged and Fraud tabs", () => {
  it("groups the Fraud tab's photos, and offers Groups on every tab but All", async () => {
    getHistoryGroups.mockResolvedValue({ outcome: "fraud", photos: 2, groups: [{
      own: 2, ihbs: 1, first_visit: "2026-05-14", last_visit: "2026-06-05",
      photos: [
        { url: "https://x/a.png", own: true, comparison_id: "c1", dealer_id: "D1", dealer_name: "Tausik",
          post_user: "4666", visit_date: "2026-05-14" },
        { url: "https://x/b.png", own: true, comparison_id: "c2", dealer_id: "D1", dealer_name: "Tausik",
          post_user: "4666", visit_date: "2026-06-05" },
      ],
    }] });
    open("/history/user/4666");
    expect(await screen.findByRole("heading", { name: NAME })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Groups" })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /^Fraud/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Groups" }));

    await waitFor(() => expect(screen.getByText(/2 of theirs/)).toBeTruthy());
    expect(getHistoryGroups.mock.calls[0].slice(0, 4)).toEqual(["/api", "user", 4666, "fraud"]);

    fireEvent.click(screen.getByRole("button", { name: /^Turned away/ }));
    await waitFor(() => expect(getHistoryGroups.mock.calls.at(-1)[3]).toBe("refused"));
    expect(screen.getByRole("button", { name: "Groups" })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /^All/ }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Groups" })).toBeNull());
  });
  it("steps through the group photos with Previous and Next, as the other views do", async () => {
    getVerdict.mockImplementation(async (base, id) => ({ comparison_id: id, review_state: "upheld" }));
    getHistoryGroups.mockResolvedValue({ outcome: "fraud", photos: 3, groups: [
      { own: 1, ihbs: 1, first_visit: "2026-05-14", photos: [
        { url: "https://x/a.png", own: true, comparison_id: "c1", dealer_id: "D1", visit_date: "2026-05-14" },
        { url: "https://x/m.png", own: false, comparison_id: null, dealer_id: "D9", visit_date: "2026-05-01" },
      ] },
      { own: 1, ihbs: 1, first_visit: "2026-06-05", photos: [
        { url: "https://x/b.png", own: true, comparison_id: "c2", dealer_id: "D1", visit_date: "2026-06-05" },
      ] },
    ] });
    open("/history/user/4666");
    await screen.findByRole("heading", { name: NAME });
    fireEvent.click(screen.getByRole("button", { name: /^Fraud/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Groups" }));
    await waitFor(() => expect(screen.getAllByText(/1 of theirs/).length).toBe(2));

    const tiles = screen.getAllByRole("group").map((one) => within(one).queryByRole("button"));
    fireEvent.click(tiles[0]);
    await waitFor(() => expect(getVerdict.mock.calls.at(-1)[1]).toBe("c1"));
    expect(screen.getByRole("button", { name: "Previous" }).disabled).toBe(true);

    // The matched photo with no comparison is a picture, not a stop.
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() => expect(getVerdict.mock.calls.at(-1)[1]).toBe("c2"));
    expect(screen.getByRole("button", { name: "Next" }).disabled).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: "Previous" }));
    await waitFor(() => expect(getVerdict.mock.calls.at(-1)[1]).toBe("c1"));
  });
});
describe("after a ruling, History moves on as the Verdict screen does", () => {
  const flagged = (dh_id) => ({ ...visit(dh_id), stage: "flagged", comparison_id: `c${dh_id}` });
  const PAGE_ROWS = (from, to) => Array.from({ length: to - from + 1 }, (_, at) => flagged(from + at));

  function serve(before, after) {
    let ruled = false;
    decideReview.mockImplementation(async () => { ruled = true; return {}; });
    getHistory.mockImplementation(async (_base, _kind, _id, terms) => {
      const page = (ruled ? after : before)(terms.offset || 0);
      return { kind: "user", user: PERSON, ...page, coverage: { known: true, visits: 60, flagged: 0 } };
    });
    getVerdict.mockImplementation(async (_base, id) => ({
      comparison_id: id, review_state: "awaiting", review_image_id: `img-${id}`, review_subject: "",
    }));
    getReviewItem.mockResolvedValue({ rules: [], judge_reason: "" });
  }

  async function ruleFraud() {
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(await within(dialog).findByRole("button", { name: "Fraud" }));
    await waitFor(() => expect(decideReview).toHaveBeenCalled());
  }

  it("opens the visit after it when the ruled one stays in the list", async () => {
    const page = () => ({ visits: [flagged(1), flagged(2)], total: 2 });
    serve(page, page);
    open("/history/user/4666?visit=1");
    await ruleFraud();
    await waitFor(() => expect(url()).toBe("/history/user/4666?visit=2"));
  });

  it("opens the one that slid into its place when the ruled one leaves Flagged", async () => {
    serve(() => ({ visits: [flagged(1), flagged(2)], total: 2 }),
      () => ({ visits: [flagged(2)], total: 1 }));
    open("/history/user/4666?visit=1");
    await ruleFraud();
    await waitFor(() => expect(url()).toBe("/history/user/4666?visit=2"));
    expect(screen.getByRole("dialog")).toBeTruthy();
  });

  it("turns the page after the last visit on it", async () => {
    const page = (offset) => (offset ? { visits: [flagged(51)], total: 51 }
      : { visits: PAGE_ROWS(1, 50), total: 51 });
    serve(page, page);
    open("/history/user/4666?visit=50");
    await ruleFraud();
    await waitFor(() => expect(url()).toMatch(/visit=51/));
    expect(url()).toMatch(/offset=50/);
  });

  it("keeps the window open when Next turns the page, ruling or not", async () => {
    const page = (offset) => (offset ? { visits: [flagged(51)], total: 51 }
      : { visits: PAGE_ROWS(1, 50), total: 51 });
    serve(page, page);
    open("/history/user/4666?visit=50");
    fireEvent.click(await screen.findByRole("button", { name: "Next" }));
    await waitFor(() => expect(url()).toMatch(/visit=51/));
  });

  it("closes after the very last visit", async () => {
    serve(() => ({ visits: [flagged(1)], total: 1 }), () => ({ visits: [], total: 0 }));
    open("/history/user/4666?visit=1");
    await ruleFraud();
    await waitFor(() => expect(url()).toBe("/history/user/4666"));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("goes to the next group photo when ruled from Groups", async () => {
    const page = () => ({ visits: [flagged(1)], total: 1 });
    serve(page, page);
    getHistoryGroups.mockResolvedValue({ outcome: "flagged", photos: 2, groups: [
      { own: 2, ihbs: 1, first_visit: "2026-05-14", photos: [
        { url: "https://x/a.png", own: true, comparison_id: "c1", dealer_id: "D1", visit_date: "2026-05-14" },
        { url: "https://x/b.png", own: true, comparison_id: "c2", dealer_id: "D1", visit_date: "2026-06-05" },
      ] },
    ] });
    open("/history/user/4666");
    await screen.findByRole("heading", { name: NAME });
    fireEvent.click(screen.getByRole("button", { name: /^Flagged/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Groups" }));
    const group = await screen.findByRole("group");
    fireEvent.click(within(group).getAllByRole("button")[0]);
    await ruleFraud();
    await waitFor(() => expect(getVerdict.mock.calls.at(-1)[1]).toBe("c2"));
  });
});
