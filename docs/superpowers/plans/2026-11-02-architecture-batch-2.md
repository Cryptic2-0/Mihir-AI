# Architecture Batch 2 (parallel five) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax for tracking. **These five tasks run in parallel.** Each owns the files listed under its *Owns* line, and must not edit any other file.

**Goal:** Do the five structural items from the 2026-10-31 architecture review that need no separate design:
- **Item 8:** delete the dead watcher pipeline.
- **Item 10:** keep one route table in the console.
- **Item 13:** add lint and delete dead console code.
- **Item 14:** handle database errors in one place.
- **Item 15:** stop settings defaults from drifting.

**Architecture:** Each task removes a duplicate or a second source of truth.
- One fraud-check module instead of a live module that borrows from a dead one.
- One place that turns a DB error into an HTTP answer.
- One source of setting defaults (`Settings`).
- One route table for the console.
- A lint gate over the JS the TypeScript check never sees.

**Tech Stack:** Python 3.14 / FastAPI / pytest; React + Vite / vitest / ESLint.

**Spec:** Soumya, 2026-11-02: "start 5 in parallel", after batch 1 and its follow-ups. The items and their evidence are in the 2026-10-31 review, as recorded in the batch-1 plan's context. Items 9 (migrations), 11 (per-visit pipeline key) and 12 (connection pools) are not here; each gets a design first.

## Global Constraints
- **Branches and pushing.**
  - Backend tasks (A, B, C) each work in their **own git worktree**, on their own branch, created by the controller. They commit there and **do not push**. The controller rebases each branch onto `dev`, fast-forwards `dev` and pushes.
  - Frontend tasks (D, E) work in the main checkout on `dev`, commit only their own paths, and push `dev`. If the push is rejected, run `git pull --rebase uzi-image-analysis dev` and push again. If `git commit` hits `index.lock`, wait and retry.
- **Commits.** One line, 72 characters or fewer, no trailer of any kind. Never `git add -A` or `.`. Never stage `react-image-analysis/src/modules/fraud/pages/VerdictRulesPanel.jsx` (the owner's uncommitted work), `.gitignore` or `exports/`. Never `git stash`.
- **Backend tests.** Run from the task's worktree `py-image-analysis` directory with the main checkout's Python, using the task's own test schema:
  `TEST_RECORD_DB_SCHEMA=<schema> "C:/Users/soumya.sarkar/OneDrive - SHYAM STEEL INDUSTRIES LIMITED/Desktop/Embedded Fraud Detection Api/py-image-analysis/venv/Scripts/python.exe" -m pytest <paths> -q -p no:cacheprovider`
  - Run the full suite once before reporting, in the background, with output redirected to a file. Poll the file. It takes about 30 minutes.
  - The known flaky baseline test is `tests/test_auto_watch.py::test_the_account_kind_label_never_waits_for_the_visit_database`. Re-run any other failure on its own before blaming your change.
- **Frontend tests.** From `react-image-analysis`: `npx vitest run <paths>`, then `npx vitest run` and `npm run build`. `HistoryPage.test.jsx` can flake under load; re-run it alone.
- **No behaviour change for a user** unless the task says so. No Gemini calls, no prompt-text edits, no Docker. Tests never touch live databases (the suite guards this). One image at a time per queue.
- **Comments say *why*,** in plain sentences, matching the surrounding code.

## Review Focus
1. **Task A.** After the watcher code is deleted, `/api/v1/auto/status` and `/auto/runs` must still answer exactly as before, from the queues. The console's watcher light reads them.
2. **Task B.** A DB failure must still answer 502, but without raw psycopg or pymysql text in `detail`. A malformed history date must answer 400, not 502.
3. **Task C.** For every `getattr(settings, "x", d)` replaced, production behaviour must stay identical. `Settings` already has every field, so only the *test doubles* change. Any default that disagreed is listed in the report, with the value production actually used.
4. **Task D.** Every path that resolves today still resolves to the same screen, including old bookmarks that `canonicalLocation` redirects. The nav highlights the right item on `/history/user/…` and `/report/challenged`.
5. **Task E.** Deleting dead files must not delete anything imported anywhere. The build and every test must pass after deletion.

---

### Task A: One fraud-check module; the dead watcher pipeline is gone (item 8)

**Worktree:** `.superpowers/wt/a`, branch `b2/dead-pipeline`, test schema `uzi_b2a_test`.

**Owns:**
- `app/core/auto_watch.py`, `app/core/ingest_worker.py`, `app/core/ingest_queue.py`, and a new `app/core/fraud_check.py`;
- `app/core/step_verdict.py` (import lines only);
- `app/api/v1/endpoints/auto.py` (watcher references only);
- `app/main.py` (the lifespan's watcher-stop block only, about lines 167-180);
- `scripts/fraud_bench.py`;
- the tests that import these modules.

**What:**
- Move the live parts of `ingest_worker.py` into `app/core/fraud_check.py`: `FraudCheck`, `check_fraud`, `look_nearby`, `_open_review`, `_decided_review`, `_fix_for`, `_reviews_kept` and anything they need.
- Delete the `AutoWatcher` loop and its machinery from `auto_watch.py`, and `IngestQueueWorker` from `ingest_worker.py`. Delete each whole file when nothing live remains in it.
- Keep `ingest_queue.py`'s **read** side (`get_ingest_queue_store` used by `intake.py:110`, and the constants used by `scripts/backfill_pipeline.py` and `scripts/migrate_step_queues.py`). The historical `image_ingest_queue` rows stay readable. Delete its write side if nothing live calls it.
- Make `/auto/status` and `/auto/runs` read only from the queues. `auto.py` already has `_queue_watcher_status`. `/auto/start` and `/auto/stop` stay as 409s.
- `auto.py` uses `get_watcher()._account_kind()`. Replace it with the feeder's `account_kind(settings)` in `app/core/feeder.py`.
- Remove the lifespan's watcher stop.

**Do not** rename the `auto_watcher_*` settings keys. They live in config-manager on stage; renaming them is an ops change.

**Tests:**
- Delete tests that test only the deleted loop.
- Move tests of moved functions so they import from `fraud_check`.
- Add `test_auto_status_reads_the_queues_without_a_watcher`, which asserts the `/auto/status` response shape is unchanged.
- Add an import test asserting that `app.core.auto_watch` either does not exist or defines no `AutoWatcher`.
- Expected: the full suite passes, with the line count down by roughly 2,000.

**Commit:** `refactor: one fraud-check module; delete the dead watcher pipeline`

---

### Task B: Database errors become HTTP answers in one place (item 14)

**Worktree:** `.superpowers/wt/b`, branch `b2/db-errors`, test schema `uzi_b2b_test`.

**Owns:**
- `app/api/v1/endpoints/*.py` (except watcher references in `auto.py`, which belong to Task A);
- `app/api/v1/main_api.py`;
- a new `app/api/errors.py`;
- `app/main.py` (the `create_app` exception-handler block only, about lines 263-275);
- their tests.

**What:**
- Add `app/api/errors.py` with `install(app)`. It registers handlers for `RecordDatabaseError`, `StageDatabaseError` and `VisitDatabaseError`. Each handler logs the method, path and full error, and answers `502` with a **clean** `detail`: `"The record database could not answer."` / `"The stage database could not answer."` / `"The CRM visit database could not answer."`, never the driver text.
- Call `install(app)` from `create_app`.
- Remove the hand-written `except <DbError>: raise HTTPException(502, str(exc))` blocks that only re-map. There are about 70. Keep any block that answers something *else*, such as a 503, a fallback value, or a different message a screen relies on, and say why in the report.
- Add one shared date-window dependency, or typed `date` query parameters, for the three copies of `_checked_dates` (`main_api.py:1867`, `brands.py:40`, `progress.py:65`), and use it for `history.py`'s `date_from`/`date_to`. A malformed date answers 400.

**Tests:**
- `test_a_record_db_failure_answers_502_without_driver_text`
- `test_a_visit_db_failure_answers_502_without_driver_text`
- `test_history_rejects_a_malformed_date_with_400`
- Existing tests that asserted the driver text in `detail` change to assert the clean text.

**Commit:** `refactor(api): map database errors to 502 in one place`

---

### Task C: `Settings` is the only source of a setting's default (item 15)

**Worktree:** `.superpowers/wt/c`, branch `b2/settings`, test schema `uzi_b2c_test`.

**Owns:** `app/config.py` and every `getattr(settings…, "x", default)` site under `app/`, **except** files owned by Task A (`auto_watch.py`, `ingest_worker.py`, `ingest_queue.py`, `fraud_check.py`, `step_verdict.py`, `main.py`) and Task B (`app/api/**`). List the skipped sites in the report as a leftover.

**What:**
- Replace `getattr(settings, "x", default)` with `settings.x` wherever `x` is a `Settings` field.
- Where `x` is **not** a field (for example `db_employee_table` in `visit_db.py:549`), add it to `Settings` with the default the code used, so an environment variable can set it.
- Where a test double lacks a field, build it from the real `Settings` with `model_copy(update=...)` instead of a bare namespace, or give the double the field.
- In the report, list every default that disagreed with `Settings`, with the value production actually used. Known ones:
  - `judge_enabled`: False in code, True in Settings.
  - `near_copy_enabled`: False vs True.
  - `pipeline_state_enabled`: inconsistent between files.

**Tests:**
- `test_every_settings_read_is_a_field`: a static scan of `app/` (excluding Task A's and Task B's files) asserting there is no `getattr(settings` with a default. Implement it with `ast`, not regex.
- Existing tests must pass. Fix the ones whose doubles relied on the code default by giving them the field.

**Commit:** `refactor(config): read settings as fields, defaults only in Settings`

---

### Task D: One console route table (item 10)

**Main checkout, branch `dev`.**

**Owns:**
- `react-image-analysis/src/App.tsx`;
- `src/modules/fraud/routes.js`, `FraudModule.jsx`, `lib/dealerRun.js`;
- `src/shared/layout/ConsoleLayout.tsx`;
- `src/modules/fraud/pages/PipelinePage.test.jsx`;
- their tests.

**What:**
- Export one screen table from `routes.js`: each entry carries path pattern, screen id, nav label/group and param parser.
- Use the table for:
  - `screenFromLocation`, `routeFor` and `canonicalLocation`;
  - ConsoleLayout's nav `match`/`exact` rules;
  - `workflowSubject`, `historySubject` and `dealerRun`'s parsers.
- In `App.tsx`, mount `ModuleRoute` once under the shell at `path="*"`, keeping `account`, `login`, `signup` and `reset-password` as they are, so `screenFromLocation` is the only dispatcher.
- Unknown paths still land on `/rules`.
- Replace the Harness in `PipelinePage.test.jsx` with the real `ConsoleRoutes` where it only re-implemented the dispatch.

**Tests:**
- A table-driven test that pushes every route-table entry, and every old-bookmark redirect `canonicalLocation` handles today, through `ConsoleRoutes`. Each must reach the same screen as before. Capture the expected list from the current code first.
- Nav highlight tests: `/history/user/4384` highlights History, and `/report/challenged` highlights Detection.

**Commit:** `refactor(web): one route table drives routing, nav and params`

---

### Task E: Lint the console's JS and delete the dead template code (item 13)

**Main checkout, branch `dev`.**

**Owns:**
- `react-image-analysis/package.json`, `package-lock.json`, a new `eslint.config.js`, `tsconfig.json`;
- the dead files below (deletions);
- lint fixes in any `src/` file **not** owned by Task D, and never `VerdictRulesPanel.jsx`.

**What:**
- **Delete the unused CRM-template code.** Verify each file with a grep that nothing imports it before deleting.
  - `src/api/{aggregates,approvals,branding,catalogueDealer,dashboard,dealer,ifsc,images,kyc,operations,priceRules,pricing,projectTagging,quoteShipping,workflowApprovals}.ts`
  - `src/shared/ui/{Picker,Kpi,Heatmap,PieBreakdown,RankedTable,FunnelSteps,BreakdownBars,AmountInput,ConfirmDialog,IndiaChoropleth,DataTable}.tsx`
  - `src/lib/{lineItemCalc,blurhash}.ts`
  - `src/shared/hooks/useLobs.ts`
  - `useDebounced.ts` and its test, only if nothing else uses it
  - `MetaProvider`/`FkLabel`, if unmounted and unused
  - `recharts` and `blurhash` from `package.json`, if nothing else imports them
- **Add ESLint 9 flat config** with `eslint-plugin-react-hooks` and `no-undef` over `src/**/*.{js,jsx}`. Add `"lint": "eslint src"`.
- **Fix the errors it reports.** In Task D's files and in `VerdictRulesPanel.jsx`, do not fix; list them in the report.
- **Warnings stay warnings.** Do not mass-fix `exhaustive-deps` warnings, because changing effect deps changes behaviour. List them by count instead.

**Tests:**
- `npm run lint` exits 0 (errors fixed; warnings allowed).
- `npm run build` and `npx vitest run` pass.
- Report the line count deleted.

**Commit:** `chore(web): lint the console JS; delete unused template code`
