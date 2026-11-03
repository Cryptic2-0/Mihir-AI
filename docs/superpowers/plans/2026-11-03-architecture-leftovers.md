# Architecture Leftovers Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Close the minors deferred by architecture batch 1, its follow-ups and batch 2, in four independent tasks run in parallel.

**Architecture:** Each task owns a disjoint set of files and works in its own worktree. The controller rebases each branch onto `dev`, fast-forwards and pushes. Nothing here changes what a field user or a reviewer sees, except where a task says so.

**Tech Stack:** Python 3.14 / FastAPI / psycopg 3 / pytest; React + Vite + vitest + ESLint 9.

**Spec:** Soumya's 2026-11-03 "complete the rest of the things left now", applied to the deferred lines in `.superpowers/sdd/2026-10-31-architecture-hardening*/progress.md` and `.superpowers/sdd/2026-11-02-architecture-batch-2/progress.md`. The three items that need a design (migrations, per-visit pipeline key, connection pools) and parallel intake are NOT in this plan.

## Global Constraints

The batch-2 constraints apply unchanged (`.superpowers/sdd/2026-11-02-architecture-batch-2/constraints.md`), with these differences:
- Worktrees: L1 `.superpowers/wt/a` (branch `b3/queues`, schema `uzi_b3a_test`), L2 `.superpowers/wt/d` (`b3/settings-rest`, `uzi_b3d_test`), L3 `.superpowers/wt/b` (`b3/api-errors`, `uzi_b3b_test`), L4 `.superpowers/wt/e` (`b3/web`; its `node_modules` is a junction to the main checkout's). All four commit on their branch and **do not push**.
- No settings default may live outside `app/config.py` `Settings` (the batch-2 rule; `tests/test_settings_single_source.py` enforces it).
- One image at a time per queue. Tests never touch the live stage DB.

## Review Focus

1. **L1.** A worker stopped mid-job on a deploy must never lose the money it spent, and a run swept and re-claimed by another process must not finish, fail or overwrite the new holder's row.
2. **L2.** Every converted read keeps the exact value production used; a field added to `Settings` carries the getattr default it replaces.
3. **L3.** A 5xx answer never carries `str(exc)` (driver text can hold hosts and SQL); a caller mistake (400/409) keeps its plain reason.
4. **L4.** A crash in the header or watcher light shows a recoverable error panel, not a white page; nothing imported anywhere is deleted.

---

### Task L1: Queue hand-back and fencing

**Owns:** `py-image-analysis/app/core/job_store.py`, `app/core/queue_worker.py`, `tests/test_job_store.py`, `tests/test_queue_worker.py` (create tests where missing).

- [ ] **Fenced-out hand-back keeps its cost.** When `JobStore.release(job_id, reason, cost_usd=..., started_at=...)` matches no row because the fence (`started_at`) excludes it, the cancelled run's `cost_usd` is still added to the job (`UPDATE ... SET cost_usd = cost_usd + %s WHERE job_id = %s`, unfenced), and `QueueWorker._hand_back` logs a WARNING naming the job id and step. Test: claim, change `started_at` (simulating a re-claim), release with cost 0.01 → returns False, row's `cost_usd` grew by 0.01, warning logged (caplog).
- [ ] **finish / fail / remember fenced on the claim.** Each takes an optional `started_at` and, when given, adds `AND started_at = %s::timestamp` exactly as `release` does; the worker passes the claim's `started_at`. A fenced-out `finish`/`fail` returns False and the worker logs and moves on; a fenced-out `remember` still adds its cost (as above). Tests: one per method, re-claimed row untouched.
- [ ] **`QueueWorker(settings=None)` works again:** resolves `get_settings()` lazily, as before batch 2. Test constructs one with no settings.
- [ ] Full suite; commit `fix(queues): fence finish and fail on the claim; keep fenced-out cost`.

### Task L2: Settings single source, the rest

**Owns:** `app/core/fraud_check.py`, `app/core/step_verdict.py`, `app/api/v1/endpoints/decoy.py`, `app/api/v1/endpoints/intake.py` (settings reads only), `app/main.py`, `app/core/ingest_queue.py`, `app/config.py` (new fields only), `tests/test_settings_single_source.py`, and test doubles that need a new attribute.

- [ ] **Scan widened first (RED):** `test_settings_single_source.py` also flags `getattr(<call>(), "x", d)` where the call is `get_settings` or a `_settings` helper, and `LEFT_TO_OTHER_TASKS` is deleted. Run: it fails listing the remaining sites (fraud_check ~8, step_verdict 2, decoy 8, intake 4, any others).
- [ ] Convert each site to a field read. Where `Settings` lacks the field, add it with the getattr default and a one-line why-comment; where the defaults disagree, keep what production used (the `Settings` value) and list it in the report.
- [ ] `x or literal` guards on a field (e.g. `int(settings.intake_photo_px or 320)`) drop the literal when the field's type cannot be falsy-by-design; keep any that guard a real empty-string config value, and say which in the report.
- [ ] Full suite; commit `refactor(config): the last settings reads become fields`.

### Task L3: API error answers and two test leaks

**Owns:** `app/api/errors.py`, `app/api/main_api.py`, `app/api/v1/endpoints/stage_detection.py`, `app/api/v1/endpoints/area.py`, `app/api/v1/endpoints/history.py`, the stale comment block at `app/api/v1/endpoints/intake.py` ~494-499 (comment only — L2 owns its code), `tests/test_step_verdict.py`, `tests/test_api_errors.py` (or the existing errors test), `docs/audits/2026-10-26-reproductions.py`.

- [ ] **Caller mistakes keep their reason.** A record-DB error that is not an outage (a publish race / unique violation → 409, "Supply a dealer number"-style validation → 400) answers with its plain reason, not the generic 502. Tests for one of each through the app.
- [ ] **No `str(exc)` in a 5xx.** The 503/500 answers in `main_api`, `stage_detection` and `area` log the exception and answer a fixed sentence; 400s keep their validation message. History with `DB_HOST` unset answers 503 like the other screens (not 502). Tests per route family.
- [ ] **`test_step_verdict` stops reaching the real visit DB:** the tests that reach `_fix_for` give the job coordinates or patch `_fix_for`, so they pass with the stage DB unreachable (today `test_a_retry_buys_no_embeds_of_its_own` and `test_a_job_with_no_position_is_judged_at_its_visit_rows_fix` fail when it is down).
- [ ] `docs/audits/2026-10-26-reproductions.py` imports nothing deleted (`python -c "import ast"` parse + a grep for `auto_watch|ingest_worker`); fix the import to the current module.
- [ ] Delete the stale comment in `intake.py`. Full suite; commit `fix(api): plain reasons for caller errors, no driver text in 5xx`.

### Task L4: Console shell boundary and dead code

**Owns:** `react-image-analysis/src/App.tsx`, `src/layouts/ConsoleLayout.tsx`, `src/modules/fraud/components/ScreenBoundary.jsx`, `src/modules/fraud/routes.js`, `src/modules/fraud/FraudModule.*` (the `workflowSubject` export only), the dead files listed below, their tests. Never `VerdictRulesPanel.jsx`.

- [ ] **Root boundary:** the shell chrome (`WatcherLight`, `ConsoleTopHeader`) sits inside a `ScreenBoundary` in `App.tsx`; the outer layout boundary resets on `pathname + search`, not pathname alone. Test: a header child that throws renders the boundary's panel with its retry button, and the retry re-mounts.
- [ ] **`workflowSubject` moves to `routes.js`** beside `historySubject`; FraudModule re-exports nothing it no longer needs; the test imports it from `routes.js`.
- [ ] **Dead code:** delete `src/api/console.ts`, `src/lib/format.ts`, `src/modules/fraud/lib/fields.js`, `RoleDropdown`, `StatusDropdown`, `useHideHeaderOnScroll`, `Pagination`, `PartyUserLink`, `Skeleton`, `Toggle` and `india-states.geo.json` — each only after a repo-wide grep shows no import (including dynamic imports and `public/` references); anything still referenced stays and is listed in the report.
- [ ] `npm run lint` clean, `npx vitest run`, `npm run build`. Commit `chore(web): root error boundary; delete unreachable console code`.
