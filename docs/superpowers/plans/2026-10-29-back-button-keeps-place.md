# Back Button Keeps Your Place — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** In the fraud console, pressing Back (or reloading, or sharing a link) brings you back to exactly what you were looking at: the employee or IHB chosen on History, the row open in an overlay, the page of the list, and the scroll position.

**Architecture:** Today each screen keeps its selections in React state, and the URL holds only the screen (`/history`, `/report/verdict`). Back rebuilds a screen from its URL, so the selections are lost — History opens on "Nobody chosen yet". The fix moves each selection into the URL: the History subject into the path (`/history/user/4666`), the page offset and the open row into the query (`?offset=25&open=<id>`). Choosing a person is a new history entry; opening, stepping through and closing rows replace the current entry, so Back leaves the screen rather than replaying every row. Scroll position is saved per history entry for the console's scrolling `<main>` and restored on Back.

**Tech Stack:** React 18, react-router-dom (BrowserRouter — no data-router `ScrollRestoration`), vitest + @testing-library/react + jsdom.

**Spec:** Soumya's request, 2026-10-29 (no separate document): "fix the redirects, for example, when we scroll back, the previous employee we were seeing is not visible, make a proper plan."

## Global Constraints

- Work on branch `dev` of `uzi-image-analysis`; commit after each task and push `dev`. One-line conventional commit messages, ≤ 72 characters, no AI attribution trailers.
- No new dependencies.
- User-facing text says "IHB", never "dealer" (identifiers and API fields stay `dealer`).
- Existing links keep working: `navigate("history", { subject })` from any screen, `/report/*?pipeline_state=…` links from the Pipeline screen, and every URL the routing tests in `src/modules/fraud/FraudModule.test.js` and `pages/PipelinePage.test.jsx` already pin.
- Defaults stay out of the URL, as `routes.js` `reportParams` already does: `offset=0` and an empty `open` are never written.
- Run tests from `react-image-analysis/`: `npx vitest run <file>`; the whole suite is `npx vitest run`. Build check: `npx vite build --outDir <scratch dir> --emptyOutDir`.

## Review Focus

1. A link to a History subject that does not exist (`/history/user/999999`) — the page shows its existing error/empty state, never a blank screen or a loop.
2. `?open=<id>` naming a row not on the loaded page (stale bookmark, row since removed) — the param is dropped once the page has loaded and the overlay stays closed; no re-render loop.
3. Holding the arrow key through ten rows, then pressing Back — leaves the screen (one step), not ten rows back.
4. A name clicked on another screen (`navigate("history", { subject })`) still lands on that person, and its label shows before the fetch returns.
5. Back to a long list whose rows load after a delay — the scroll position is restored once the content is tall enough; a fresh navigation (not Back) starts at the top.

Each line has its test in the owning task below.

---

## File Structure

- `src/modules/fraud/routes.js` — URL shapes. Gains the History subject path.
- `src/modules/fraud/FraudModule.jsx` — passes the History subject parsed from the URL.
- `src/modules/fraud/lib/useOpenParam.js` (create) — one hook for "which row is open", kept in the query and written with `replace`.
- `src/modules/fraud/pages/HistoryPage.jsx` — subject, offset and open visit from the URL.
- `src/modules/fraud/pages/VerdictPage.jsx`, `StageDetectionPage.jsx`, `IntakeLogPage.jsx` — open row from the URL; Stage detection's filters through `useReportFilters`.
- `src/shared/layout/ConsoleLayout.tsx` + `src/shared/layout/useScrollMemory.ts` (create) — scroll position per history entry.
- Tests beside each file (`*.test.js[x]` / `*.test.tsx`).

---

### Task 1: History subject in the URL

**Files:**
- Modify: `src/modules/fraud/routes.js` (`screenFromLocation`, `routeFor`)
- Modify: `src/modules/fraud/FraudModule.jsx` (the `HistoryPage` render, ~line 266)
- Test: `src/modules/fraud/FraudModule.test.js`

**Interfaces:**
- Produces: `historySubject(pathname: string, state?: object) -> {kind: "user"|"dealer", id: string, label: string, at?: number} | null` exported from `routes.js`. `routeFor("history", { subject })` returns `/history/user/<id>` or `/history/dealer/<id>` (id URI-encoded), `/history` without a subject.

- [ ] **Step 1: Write the failing tests** in `FraudModule.test.js`:

```js
it("keeps the History subject in the URL", () => {
  expect(routeFor("history", { subject: { kind: "user", id: "4666", label: "Ruhul" } })).toBe("/history/user/4666");
  expect(routeFor("history", { subject: { kind: "dealer", id: "233114087" } })).toBe("/history/dealer/233114087");
  expect(routeFor("history")).toBe("/history");
  expect(screenFromLocation("/history/user/4666")).toBe("history");
  expect(historySubject("/history/dealer/233114087")).toEqual({ kind: "dealer", id: "233114087", label: "" });
  expect(historySubject("/history/user/4666", { subject: { kind: "user", id: "4666", label: "Ruhul" } }).label).toBe("Ruhul");
  expect(historySubject("/history")).toBeNull();
  expect(historySubject("/history/robot/1")).toBeNull();
});
```

- [ ] **Step 2: Run it** — `npx vitest run src/modules/fraud/FraudModule.test.js`. Expected: FAIL, `historySubject` is not exported.

- [ ] **Step 3: Implement** `historySubject` and the `routeFor`/`screenFromLocation` changes in `routes.js`. The label comes from `state.subject.label` only when `state.subject` names the same kind and id; otherwise `""`. In `FraudModule.jsx`, render `<HistoryPage … subject={historySubject(location.pathname, location.state)} />`, memoised on `location.pathname` and `location.state` so its identity is stable across renders.

- [ ] **Step 4: Run it** — same command. Expected: PASS.

- [ ] **Step 5: Commit** — `git commit -m "feat(web): keep the History subject in the URL"`

### Task 2: One hook for the open row

**Files:**
- Create: `src/modules/fraud/lib/useOpenParam.js`
- Test: create `src/modules/fraud/lib/useOpenParam.test.jsx`

**Interfaces:**
- Produces: `useOpenParam(name = "open") -> [id: string, setId: (id: string) => void]`. Reads `name` from the query; `setId` writes it with `setSearchParams(…, { replace: true })`, deleting the param for `""`, and keeps every other param untouched. Also exports `useDropMissingOpen(id: string, ids: string[], ready: boolean, setId)`: once `ready` is true and `id` is non-empty and not in `ids`, calls `setId("")` once.

- [ ] **Step 1: Write the failing tests:**

```js
it("writes the open row with replace, keeping the other params", () => {
  // mount under MemoryRouter at /report/verdict?reason=too_similar, setId("c7")
  // URL becomes /report/verdict?reason=too_similar&open=c7 and history length is unchanged
});
it("removes the param for an empty id", () => { /* setId("") → /report/verdict?reason=too_similar */ });
it("drops an open id that is not on the loaded page, once", () => {
  // useDropMissingOpen("gone", ["c1", "c2"], true, setId) → setId called once with ""
  // with ready=false → not called
});
```

Assert the history length through `window.history.length` is not usable under MemoryRouter; instead render a "Browser back" button and check one Back press leaves `/report/verdict` for the entry before it.

- [ ] **Step 2: Run** — `npx vitest run src/modules/fraud/lib/useOpenParam.test.jsx`. Expected: FAIL, module not found.
- [ ] **Step 3: Implement** both hooks with `useSearchParams`.
- [ ] **Step 4: Run** — Expected: PASS.
- [ ] **Step 5: Commit** — `git commit -m "feat(web): keep the open row in the URL with one hook"`

### Task 3: History writes its subject, page and open visit

**Files:**
- Modify: `src/modules/fraud/pages/HistoryPage.jsx` (`choose`, `switchKind`, the clear handler ~1108, the `asked` effect ~1080–1096, `offset`, `openRow`)
- Test: create `src/modules/fraud/pages/HistoryPage.test.jsx`

**Interfaces:**
- Consumes: `historySubject`, `routeFor("history", { subject })` (Task 1); `useOpenParam` (Task 2).
- Produces: nothing new for later tasks.

Behaviour:
- Choosing a person from the search pushes `routeFor("history", { subject: { kind, id, label } })` with `{ state: { subject } }` (a new Back step). The page's `chosen` is derived from the `subject` prop (the URL), not set directly; `choose` only navigates.
- `switchKind` and clearing the subject push `/history`.
- With a subject whose label is `""`, the header shows the name from the loaded history response (`data.user.name` for an employee, `data.dealer.dealer_name` for an IHB) and "…" until it arrives — never "name not on record" before the fetch.
- The visit list's page is `?offset=` (written with `replace`, omitted at 0); the open visit is `useOpenParam("visit")`.
- The visit filters (`narrow`: place and dates) stay in component state — out of scope.

- [ ] **Step 1: Write the failing tests** in `HistoryPage.test.jsx`, mounting `HistoryPage` under a `MemoryRouter` with a harness like `PipelinePage.test.jsx`'s (`Current URL` output, `Browser back` button, and a "Go elsewhere" button that navigates to `/workflow/x`). Mock `../api.js` history calls (`findFieldUsers`, the per-user history fetch) to resolve one employee `{ emp_id: 4666, label: "Ruhul Amin Sheikh" }` with two visits.

```js
it("brings the employee back after leaving the page and pressing Back", async () => {
  open("/history");
  fireEvent.change(screen.getByPlaceholderText(/employee/), { target: { value: "Ruhul" } });
  fireEvent.click(await screen.findByText("Ruhul Amin Sheikh"));
  expect(screen.getByLabelText("Current URL").textContent).toBe("/history/user/4666");
  fireEvent.click(screen.getByRole("button", { name: "Go elsewhere" }));
  fireEvent.click(screen.getByRole("button", { name: "Browser back" }));
  expect(await screen.findByText("Ruhul Amin Sheikh")).toBeTruthy();
  expect(screen.queryByText("Nobody chosen yet")).toBeNull();
});

it("opens a link to a person with no label in hand, and names them from the answer", async () => {
  open("/history/user/4666");
  expect(await screen.findByText("Ruhul Amin Sheikh")).toBeTruthy();
  expect(screen.queryByText("name not on record")).toBeNull();
});

it("shows the page's error state for a person who does not exist", async () => {
  // the per-user fetch rejects with a 404 Error for id 999999
  open("/history/user/999999");
  expect(await screen.findByText(/not found|could not/i)).toBeTruthy();
});

it("keeps the visit page and the open visit across Back", async () => {
  open("/history/user/4666?offset=25&visit=v2");
  // the per-user fetch is asked for offset 25, and visit v2's overlay is open
});
```

Fill the last test's assertions against the fetch mock's call arguments (`offset: 25`) and the overlay's dialog role, the way `VerdictPage.test.jsx` finds its overlay.

- [ ] **Step 2: Run** — `npx vitest run src/modules/fraud/pages/HistoryPage.test.jsx`. Expected: FAIL (URL stays `/history`; Back shows "Nobody chosen yet").

- [ ] **Step 3: Implement** the behaviour above in `HistoryPage.jsx`. Keep `asked?.at` handling out: the URL is now the only source, so the effect that copied `asked` into `chosen` becomes a derivation keyed on `asked.kind` + `asked.id`; resetting `offset`/`openId`/`breakdown`/`railFilter`/`narrow` happens when that key changes.

- [ ] **Step 4: Run** the History tests, then `npx vitest run`. Expected: all PASS.

- [ ] **Step 5: Commit** — `git commit -m "fix(web): History keeps the chosen person across Back"`

### Task 4: Open rows on Verdict, Stage detection and Turned away; Stage filters in the URL

**Files:**
- Modify: `src/modules/fraud/pages/VerdictPage.jsx` (`openId`/`openRow`/`openIdRef`, ~line 652)
- Modify: `src/modules/fraud/pages/StageDetectionPage.jsx` (`filters` ~line 290, `openId` ~312, `subject: asked`)
- Modify: `src/modules/fraud/pages/IntakeLogPage.jsx` (`openId` ~497)
- Test: `pages/VerdictPage.test.jsx`, `pages/PipelinePage.test.jsx` (its harness already renders Verdict and Turned away), create `pages/StageDetectionPage.test.jsx`

**Interfaces:**
- Consumes: `useOpenParam`, `useDropMissingOpen` (Task 2); `useReportFilters` (existing, `lib/useReportFilters.js`).

Behaviour:
- Each screen's open row is `useOpenParam("open")`. The synchronous `openIdRef` stays (it exists for held-down arrow keys) and is set alongside the URL write. `useDropMissingOpen` runs with the page's row ids and `ready` = the first load for the current offset has landed.
- Stage detection's `{ stages, dealerId, offset }` move to `useReportFilters` with URL names `stage` (repeated), `dealer_id`, `offset`; `/report/stage` already gets `reportParams` cleanup for `offset=0` and empty `dealer_id`.
- The step-to-next-page and move-on-after-ruling paths in `VerdictPage` keep working: they call the same `openRow`.

- [ ] **Step 1: Write the failing tests.** In `VerdictPage.test.jsx`:

```js
it("keeps the open row in the URL, and Back from another screen reopens it", async () => {
  // harness with Current URL / Go elsewhere / Browser back, as in Task 3
  // click the row → URL ends with ?open=c1; Go elsewhere; Browser back → dialog open on DETAIL
});
it("steps through rows without adding Back steps", async () => {
  // open c1, press ArrowRight to c2, Browser back → URL is the entry before /report/verdict
});
it("drops an open id that is not on the page", async () => {
  // start at /report/verdict?open=gone → after load, URL has no open and no dialog
});
```

In `StageDetectionPage.test.jsx`: `/report/stage?stage=plinth&dealer_id=2331&offset=25` asks the readings API with those three filters, and changing the IHB search writes `dealer_id` and drops `offset`. In `PipelinePage.test.jsx`: opening a Turned away row writes `?…&open=<intake_id>`.

- [ ] **Step 2: Run** the three files. Expected: FAIL (no `open` in URL; stage filters ignored).
- [ ] **Step 3: Implement** per the behaviour above.
- [ ] **Step 4: Run** `npx vitest run`. Expected: all PASS, including the existing pipeline-link tests unchanged.
- [ ] **Step 5: Commit** — `git commit -m "fix(web): keep open rows and stage filters across Back"`

### Task 5: Scroll position per history entry

**Files:**
- Create: `src/shared/layout/useScrollMemory.ts`
- Modify: `src/shared/layout/ConsoleLayout.tsx` (the `<main>` at ~line 285 gets a ref and the hook)
- Test: create `src/shared/layout/useScrollMemory.test.tsx`

**Interfaces:**
- Produces: `useScrollMemory(ref: React.RefObject<HTMLElement>): void`.

Behaviour (BrowserRouter has no `ScrollRestoration`, and the page scrolls `<main>`, not the window, so the browser's own restoration never applies):
- Saves `ref.current.scrollTop` under `location.key` in `sessionStorage` key `console.scroll` (one JSON map, at most 50 entries, oldest dropped), on scroll (throttled to one write per animation frame) and before the location changes.
- On a `POP` navigation (`useNavigationType() === "POP"`), restores the saved value: sets `scrollTop`, and if the content is not yet tall enough, retries each animation frame for up to 1500 ms, then gives up.
- On `PUSH`/`REPLACE` to a different pathname, scrolls to the top. A `REPLACE` that changes only the query (opening a row, paging) leaves the scroll alone.
- Every `sessionStorage` access is wrapped in try/catch; with storage unavailable it does nothing.

- [ ] **Step 1: Write the failing tests** (jsdom: stub `scrollHeight`/`clientHeight` with `Object.defineProperty`, drive navigation through a MemoryRouter harness, flush frames with `vi.useFakeTimers()` + `vi.advanceTimersByTime`):

```ts
it("restores the scroll position on Back", () => { /* scroll main to 800, push /b, Back → scrollTop 800 */ });
it("waits for slow content before restoring", () => { /* content 300 tall on Back, grows to 2000 after 400 ms → scrollTop 800 */ });
it("starts a new page at the top", () => { /* scrolled to 800, push /b → scrollTop 0 */ });
it("leaves the scroll alone when only the query is replaced", () => { /* replace ?open=c1 → scrollTop stays 800 */ });
it("does nothing when storage throws", () => { /* sessionStorage.getItem throws → no error */ });
```

- [ ] **Step 2: Run** — `npx vitest run src/shared/layout/useScrollMemory.test.tsx`. Expected: FAIL, module not found.
- [ ] **Step 3: Implement** the hook and wire it into `ConsoleLayout`.
- [ ] **Step 4: Run** `npx vitest run` and the build check. Expected: all PASS, build compiles.
- [ ] **Step 5: Commit** — `git commit -m "feat(web): restore the scroll position on Back"`

---

## Out of scope

- History's visit filters (place, date window) and its rail sort — still reset on Back.
- Workflow's open modal (`openModal`) — Workflow's subject is already in its path.
- Any API change.
