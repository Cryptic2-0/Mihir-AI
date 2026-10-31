# Architecture Hardening Follow-ups Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Close the leftovers from batch 1 ([2026-10-31-architecture-hardening.md](2026-10-31-architecture-hardening.md)). These are the deferred minors and `/code-review` notes that have a real effect, plus the small cleanups that come with them.

**Architecture:** Same layers as batch 1.
- The connection guard gains the CRM MySQL class.
- The queue hand-back is fenced on the claim that took the job, and shutdown is bounded end to end.
- A kept judgement that cannot be used is re-judged rather than failing for ever.
- The console gets a second error boundary around everything below the login.

**Tech Stack:** Python 3.14 / FastAPI / psycopg 3 / PyMySQL / pytest; React + Vite / vitest.

**Spec:** Soumya's answers on 2026-10-31:
- "Both, batch 1 first": do these leftovers, then the structural items.
- Add `--timeout-graceful-shutdown 5`.
- A kept judgement stays reusable "Forever": no age limit.
- Parallel intake is parked until after batch 2.

Also: the batch-1 ledger's deferred minors and the `/code-review` findings over `faf0faf..d367162`.

## Global Constraints

Batch 1's constraints all apply unchanged:
- Work on `dev` and push after each commit.
- Commit messages are one line, 72 characters or fewer, with no AI trailer.
- Never stage `VerdictRulesPanel.jsx`, `.gitignore` or `exports/`, and never `git stash`.
- Tests never touch live databases.
- No Docker runs. The Dockerfile *text* may change in Task 2 only.
- No Gemini calls and no prompt text edits.
- Keep one image at a time per queue: the parallel intake is parked.
- Backend tests: `cd py-image-analysis && venv/Scripts/python.exe -m pytest <paths> -q`. Frontend: `cd react-image-analysis && npx vitest run <paths>`, then `npm run build`.
- The full backend suite takes about 25 minutes. The known baseline failure is `tests/test_auto_watch.py::test_the_account_kind_label_never_waits_for_the_visit_database`.

## Review Focus

1. **A kept judgement must stay usable forever** (Soumya's ruling). Only a judgement that cannot be rebuilt or used is re-judged. Pinned in Task 3, Step 1, `test_an_old_kept_judgement_is_still_reused`.
2. **The CRM MySQL guard.** It must refuse every real connect under pytest, yet leave the many `test_visit_db*.py` tests that replace `_connect` untouched. Pinned in Task 1, Step 1.
3. **A release after a cross-process reclaim.** It must not flip the new holder's live run back. Pinned in Task 2, Step 1, `test_release_leaves_a_job_reclaimed_by_another_run`.
4. **After a crash, the boundary renders the new screen, not the fallback.** Navigating away must go straight to the new screen. Pinned in Task 4, Step 1.

---

### Task 1: The test suite can never reach the CRM MySQL either, and closes what it opens

**Files:**
- Modify: `py-image-analysis/app/core/visit_db.py` (`VisitDatabase._connect`, ~line 729)
- Modify: `py-image-analysis/tests/conftest.py` (`stage_db_is_built_fresh` ~line 389; the bootstrap `CREATE SCHEMA` f-string ~line 283)
- Modify: `py-image-analysis/tests/test_import_is_quiet.py` (assert `returncode == 0` and an exact `CALLS 0 []` line; also patch `VisitDatabase._connect`)
- Test: `py-image-analysis/tests/test_db_guard.py`

**Interfaces:**
- Consumes: `app.core.db_guard` from batch 1.
- Produces: `db_guard.crm_refusal() -> Optional[str]`. Under `UZI_TEST_SUITE=1` it always returns a message: there is no test CRM, so every real CRM connect is refused. Otherwise it returns None.

- [ ] **Step 1: Write the failing tests.**
  - `test_visit_db_connect_is_refused_under_the_suite`: build `VisitDatabase` with plausible settings and patch `pymysql.connect` to record calls. `_connect()` raises `VisitDatabaseError` and `pymysql.connect` is never called.
  - `test_crm_refusal_is_silent_outside_the_suite`: with `UZI_TEST_SUITE` deleted, `crm_refusal()` returns None.
  - `test_stage_pool_is_closed_between_tests`: a fixture-order test. Build `get_stage_db()`, record the instance, and let teardown run. In the next test, assert the recorded instance's pool is closed. A simpler alternative: assert the fixture calls `reset_stage_db` by patching it.
- [ ] **Step 2: Run the tests and watch them fail.**
  - Run: `venv/Scripts/python.exe -m pytest tests/test_db_guard.py -q`
  - Expected: FAIL.
- [ ] **Step 3: Implement.**
  - Add `crm_refusal()`, and call it first in `VisitDatabase._connect`.
  - Make `stage_db_is_built_fresh` call `reset_stage_db()` before and after the test, instead of a monkeypatch to None.
  - Use `psycopg.sql.Identifier` for the bootstrap schema.
  - Tighten `test_import_is_quiet.py` and add `VisitDatabase._connect` to its patched set.
- [ ] **Step 4: Run and check.**
  - Run: `venv/Scripts/python.exe -m pytest tests/test_db_guard.py tests/test_import_is_quiet.py tests/test_visit_db.py tests/test_visit_db_pool.py -q`. Expected: PASS.
  - Then run the full suite once in the background. Any test that now hits the refusal was reaching the real CRM. Point it at a fake; never weaken the guard.
- [ ] **Step 5: Commit** `test: refuse the CRM database under pytest; close stage pools` and push.

---

### Task 2: Shutdown is bounded end to end, and a hand-back can only return its own run

**Files:**
- Modify: `py-image-analysis/Dockerfile:71`: `exec uvicorn app.main:app --host 0.0.0.0 --port ${APP_PORT} --timeout-graceful-shutdown 5`
- Modify: `py-image-analysis/app/core/job_store.py` (`release`)
- Modify: `py-image-analysis/app/core/queue_worker.py` (`_hand_back`, `stop`, `status`)
- Modify: `py-image-analysis/app/core/feeder.py` (`standby`: None until the lease is first asked)
- Test: `py-image-analysis/tests/test_job_store.py`, `py-image-analysis/tests/test_queue_worker.py`, `py-image-analysis/tests/test_background.py`, `py-image-analysis/tests/test_feeder.py`

**Interfaces:**
- Produces: `JobStore.release(job_id, reason=..., *, cost_usd=0.0, started_at=None) -> bool`. When `started_at` is given, the UPDATE also requires `started_at = %s::timestamp`, so a job reclaimed by another run (which has a fresh `started_at`) is left alone. `_hand_back` passes the claimed job's `started_at`.

- [ ] **Step 1: Write the failing tests.**
  - `test_release_leaves_a_job_reclaimed_by_another_run`:
    1. Claim the job and remember its `started_at`.
    2. Simulate a stale release and reclaim with a later clock.
    3. Call `release(job_id, started_at=<old>)`, which returns False.
    4. Assert the job is still `running`.
  - `test_background_stop_drains_the_app_checks`: patch `intake.stop_running_checks` and `queue_worker.stop_workers` with recorders, `await background.stop()`, and assert both were awaited.
  - `test_status_says_running_while_draining`: while `stop()` drains a job in hand, `status()["running"]` is True.
  - `test_standby_is_unknown_before_the_lease_is_asked`: a new Feeder's `status()[source]["standby"]` is None.
  - `test_dockerfile_bounds_uvicorns_shutdown`: read `py-image-analysis/Dockerfile` and assert `--timeout-graceful-shutdown 5` appears in the CMD line.
- [ ] **Step 2: Run the tests and watch them fail.**
  - Run: `venv/Scripts/python.exe -m pytest tests/test_job_store.py tests/test_queue_worker.py tests/test_background.py tests/test_feeder.py -q -k "reclaimed or drains_the_app or running_while_draining or unknown_before or dockerfile"`
  - Expected: FAIL.
- [ ] **Step 3: Implement as in Interfaces.**
  - `status()["running"]` is true while a stop is draining a live task. Keep the task reference until the drain ends.
  - Update the `DRAIN_S` comment: uvicorn now gives requests 5 s, so 5 + 20 is under ECS's 30 s.
- [ ] **Step 4: Run and check.**
  - Run: the same four files without `-k`. Expected: PASS.
  - Then run the full suite in the background.
- [ ] **Step 5: Commit** `fix(queues): fence the hand-back on its claim; bound uvicorn's shutdown` and push.

---

### Task 3: A kept judgement that cannot be used is judged again, never stuck

**Files:**
- Modify: `py-image-analysis/app/core/step_verdict.py` (`_kept_check` ~line 115; the module docstring)
- Test: `py-image-analysis/tests/test_step_verdict.py`

**Interfaces:**
- Produces: `_kept_check(job) -> Optional[FraudCheck]` returns None, so the run re-judges, when any of these hold:
  - the kept value is not a dict;
  - building `FraudCheck` raises anything;
  - `kept.flagged` raises, for example when `fraud` is not a string;
  - the kept `image_id` differs from the job's `image_id`.

  It logs one WARNING naming the job and the reason. It never applies an age limit; that is Soumya's ruling.

- [ ] **Step 1: Write the failing tests.**
  - `test_a_malformed_kept_judgement_is_judged_again`: meta `fraud_check` has `fraud: None`. `check_fraud` is called once, and the run routes normally.
  - `test_a_kept_judgement_for_another_photo_is_ignored`: kept `image_id` differs from the job's. `check_fraud` is called once.
  - `test_an_old_kept_judgement_is_still_reused` (Review Focus 1): kept with no timestamp at all, or any age. `check_fraud` is called 0 times.
  - `test_a_failed_remember_still_routes_and_carries_the_cost`: `remember` raises. The run completes with `StepResult.cost_usd == found.cost_usd`.
- [ ] **Step 2: Run the tests and watch them fail.**
  - Run: `venv/Scripts/python.exe -m pytest tests/test_step_verdict.py -q -k "malformed or another_photo or old_kept or failed_remember"`
  - Expected: the first two FAIL. The last two may already pass; they pin existing behaviour, so note that in the report.
- [ ] **Step 3: Implement.** In the module docstring, add one sentence on why the unsaved-comparison failure still re-judges: the kept check cannot rebuild the pair rows the stage gate needs.
- [ ] **Step 4: Run and check.**
  - Run: `venv/Scripts/python.exe -m pytest tests/test_step_verdict.py tests/test_queue_worker.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** `fix(verdict): re-judge a kept judgement that cannot be used` and push.

---

### Task 4: The console survives a crash anywhere below the login, and the small leftovers

**Files:**
- Modify: `react-image-analysis/src/modules/fraud/components/ScreenBoundary.jsx`: reset through `static getDerivedStateFromProps` (state remembers the `resetKey` it failed under), not `componentDidUpdate`, so the first render on a new key is the new screen.
- Modify: `react-image-analysis/src/shared/layout/ConsoleLayout.tsx:290`: wrap `<Outlet />` in `<ScreenBoundary resetKey={location.pathname}>`.
- Modify: `react-image-analysis/src/modules/fraud/routes.js`: move `historySubject`'s JSDoc back onto it.
- Modify: `react-image-analysis/src/modules/fraud/FraudModule.jsx`: re-indent the children inside the boundary.
- Modify: `react-image-analysis/src/modules/fraud/api.js`:
  - `publishStageRules(base, body, author, summary, fromDraft)` resolves `author ?? signedInReviewer()` inside the function;
  - `saveStageDraft(base, fields = {})`.
- Modify: `react-image-analysis/src/modules/fraud/pages/RulesPage.jsx` (still passes `undefined`; no change needed unless tidier).
- Test: `ScreenBoundary.test.jsx`, `FraudModule.test.js` (or `routes.test.js`), `api.test.js`, `src/App.test.jsx`.

- [ ] **Step 1: Write the failing tests.**
  - `ScreenBoundary`:
    - "the first render after navigating away is the new screen": render a log of what rendered, and assert the fallback text never appears after the key change;
    - "Retry re-renders the same screen": click the PageState retry button and expect the child again;
    - "same key keeps the fallback".
  - `App.test.jsx`: "a crash in the console shell's outlet shows the fallback, not a blank page". Mock `ModuleRoute` to throw, and expect the fallback title.
  - `workflowSubject` broken escape: export it, or test it through `ModuleRoute`. `/workflow/%E0` yields no subject and no throw.
  - `api.test.js`: `publishStageRules(b, body, null, "s")` records the signed-in name; `saveStageDraft(b)` does not throw.
- [ ] **Step 2: Run them and watch them fail.**
  - Run: `npx vitest run src/modules/fraud/components/ScreenBoundary.test.jsx src/App.test.jsx src/modules/fraud/api.test.js`
- [ ] **Step 3: Implement as listed.**
- [ ] **Step 4: Run and check.**
  - Run: `npx vitest run`, then `npm run build`. Expected: all pass, and the build succeeds.
- [ ] **Step 5: Commit** `fix(web): a crash anywhere below the login stays contained` and push.

---

## Rulings made while planning

- **Ruling: intake and stage cancel costs stay uncounted.** The verdict step already carries its spend on a cancel: `check_fraud` catches `BaseException`. Counting intake's would mean threading a running budget through the 525-line `ingest_image`. That is batch-2 work, the "split ingest" item.
  - *Cost if wrong:* the daily cap under-reads by about one intake probe ($0.0006) per deploy-cancelled intake job.
- **Ruling: the thread overlap after a hand-back stays.** A cancelled `to_thread` call finishes in the old process while the new process re-claims the job. Money is no worse than the old 15-minute re-run, and the writes are upserts. Task 2's fence stops the one harmful case: the old process flipping the new run back.
  - *Cost if wrong:* a duplicate row write for one photo during a deploy.
- **Ruling: a cancel during claim, `next_exists`, add or finish stays on the 900 s sweep.** Releasing there could re-run a finished job; batch 1's reviewer confirmed this.
- **Ruling: the console's Start (`skip_to_now`) stays ungated by the lease.** Its position is now monotonic, and the ALB sends console traffic to the new task.
- **Ruling: these stay unchanged.**
  - The feeder can take the lease while the workers are off. Newest wins, so there is no regression.
  - The stale standby position in status is cosmetic.
  - `remember` committing and then the thread raising can count a cost twice. It errs safe for the cap.
  - `run_verdict` uses `get_job_store()`. It is the same singleton.
  - The guard's OR and `public.x`. No schema-qualified SQL exists.
  - The thin name-routing test is covered elsewhere.
- **Not this plan:**
  - Rule activations record no author. The backend activate routes take none, and adding it is a schema change for batch 2.
  - Parallel intake: Soumya's later item.
