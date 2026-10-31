# Architecture Hardening (batch 1) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Close the six verified safety and money gaps from the 2026-10-31 architecture review: tests reaching live stage tables, deploys stranding paid jobs, a paid judgement bought twice, two feeders racing, DB work at import, and a console that blanks on one bad screen. Rule edits will also carry a real author.

**Architecture:** Each task fixes one gap at the layer where it starts:
- the connection layer refuses non-test targets under pytest;
- the queue worker drains and hands back its job on shutdown;
- the verdict step records a paid judgement on its job before anything else can fail;
- the feeder works only in the process holding the existing queue lease;
- module constants that read the DB become lazy;
- the console's screen slot gets an error boundary;
- the API client fills in the signed-in author.

**Tech Stack:** Python 3.14 / FastAPI / psycopg 3 / pytest (asyncio_mode=auto); React + Vite / vitest + jsdom + @testing-library/react.

**Spec:** the review findings as reported to Soumya on 2026-10-31 (items 1–7 in "Worth doing first"). There is no separate spec file. Ledger rulings are provisional against that list.

## Global Constraints

- Work on branch `dev`. Never `main`. After each commit, run `git push uzi-image-analysis dev`.
- Commit messages are one line, at most 72 characters, conventional-commit style. No body. **No `Co-Authored-By`, no "Generated with" trailer, no AI attribution of any kind.**
- Never stage or commit `react-image-analysis/src/modules/fraud/pages/VerdictRulesPanel.jsx` (the owner's uncommitted work) or `exports/`. Always `git add` exact paths, never `git add -A` or `.`.
- Tests must never touch live tables. The suite uses schema `uzi_test` on the configured server (set up by `tests/conftest.py`).
- Never start Docker. Never run the API against stage. Never write to the stage DB outside the test schema. Never call Gemini.
- Do not edit any Gemini prompt text (judge, intake, vision), `node-retail-app`, or the Flutter repo.
- Runs are one image at a time per queue. Add no concurrency inside a queue.
- Backend tests: `cd py-image-analysis && venv/Scripts/python.exe -m pytest <paths> -q`. Frontend tests: `cd react-image-analysis && npx vitest run <paths>`. Frontend build: `npm run build`.
- The full backend suite is flaky on the shared Postgres: a different test can fail each run and pass alone. Before blaming your change, re-run any failure on its own.
- Match the surrounding code: comment density, names, idiom. Comments say *why* in plain sentences, as the existing ones do.

## Review Focus

1. **A job cancelled at shutdown after the judge was paid.** On restart it must be re-claimed and reuse the stored judgement. No second judge call, no attempt counted. This crosses Tasks 2 and 3 and is pinned in Task 3, Step 1, as test `test_a_cancelled_run_after_the_judge_reuses_it`.
2. **The record test DB given as `TEST_RECORD_DB_NAME`, a `_test` database rather than a schema.** The stage DB must follow it to that database. Pinned in Task 1, Step 1, as `test_stage_db_follows_a_test_database_name`.
3. **A requeued job (console "retry" on a `failed` job) whose meta carries a stored judgement.** It reuses it, and that is intended. A failure *before* the judge answered must store nothing. Pinned in Task 3, Step 1, as `test_a_failed_judge_stores_nothing`.
4. **A standby process during deploy overlap.** It must neither feed nor move the feed position. Pinned in Task 4, Step 1.
5. **A screen that throws, then the user navigates elsewhere.** The next screen must render, not stay stuck on the fallback. Pinned in Task 6, Step 1.

---

### Task 1: The stage database can never reach live tables under pytest

**Files:**
- Modify: `py-image-analysis/app/config.py` (add `stage_db_schema` next to `stage_db_name`, ~line 742)
- Create: `py-image-analysis/app/core/db_guard.py`
- Modify: `py-image-analysis/app/core/stage_db.py` (`StageDatabase._connect`, ~line 150)
- Modify: `py-image-analysis/app/core/record_db.py` (`RecordDatabase._connect`, ~line 205)
- Modify: `py-image-analysis/tests/conftest.py` (env block at lines ~72-82; autouse fixture next to `record_db_is_the_test_schema`, ~line 350)
- Test: `py-image-analysis/tests/test_db_guard.py` (new)

**Interfaces:**
- Produces:
  - `Settings.stage_db_schema: str = ""`
  - `app.core.db_guard.live_target_refusal(database: str, schema: str) -> Optional[str]`: returns a refusal message when `os.environ.get("UZI_TEST_SUITE") == "1"` and neither `database` nor `schema` ends in `"_test"`. Otherwise returns `None`.
  - Env var `UZI_TEST_SUITE=1`, set at the top of `tests/conftest.py`.

- [ ] **Step 1: Write the failing tests** in `tests/test_db_guard.py`:

```python
def test_refuses_a_live_target_under_the_suite(monkeypatch):
    monkeypatch.setenv("UZI_TEST_SUITE", "1")
    assert live_target_refusal("uzi_image_analysis", "") is not None
    assert live_target_refusal("uzi_image_analysis", "public") is not None

def test_allows_a_test_schema_or_database(monkeypatch):
    monkeypatch.setenv("UZI_TEST_SUITE", "1")
    assert live_target_refusal("uzi_image_analysis", "uzi_test") is None
    assert live_target_refusal("uzi_image_analysis_test", "") is None

def test_does_nothing_outside_the_suite(monkeypatch):
    monkeypatch.delenv("UZI_TEST_SUITE", raising=False)
    assert live_target_refusal("uzi_image_analysis", "") is None

def test_stage_db_connect_refuses_a_live_target(monkeypatch):
    # StageDatabase built on settings naming the live db with no schema:
    # _connect raises StageDatabaseError before psycopg.connect is called
    # (patch psycopg.connect to record calls; assert it was never called).

def test_record_db_connect_refuses_a_live_target(monkeypatch):
    # The same for RecordDatabase / RecordDatabaseError.

def test_the_suites_stage_db_is_the_test_schema():
    s = get_settings()
    assert (s.stage_db_schema.endswith("_test") or s.stage_db_name.endswith("_test"))

def test_stage_db_follows_a_test_database_name(monkeypatch):
    # Re-run conftest's env routine (factor it into a function
    # `point_suite_at_test_db(environ)` in conftest) with
    # TEST_RECORD_DB_NAME="x_test": environ["STAGE_DB_NAME"] == "x_test".
```

- [ ] **Step 2: Run them and watch them fail.**
  - Run: `venv/Scripts/python.exe -m pytest tests/test_db_guard.py -q`
  - Expected: FAIL, because `app.core.db_guard` does not exist.

- [ ] **Step 3: Implement.**
  - Write `db_guard.live_target_refusal`.
  - In both `_connect` methods, call it first with `(self.database, <schema>)`. If it returns a message, raise the class's own error with that message.
  - In `StageDatabase._connect`, append ` -c search_path={schema}` to `options` when `stage_db_schema` is set, exactly as `RecordDatabase._connect` does with `record_db_schema`.
  - In `conftest.py`, set `UZI_TEST_SUITE=1` before `get_settings()` is first read.
  - Move the existing RECORD_DB env routing into `point_suite_at_test_db(environ)` and extend it:
    - with `TEST_RECORD_DB_NAME`, it also sets `STAGE_DB_NAME` to the same value;
    - otherwise it sets `STAGE_DB_SCHEMA` to the same schema as `RECORD_DB_SCHEMA`.
  - Add an autouse fixture that resets `app.core.stage_db._stage_db` to `None` around each test, so the singleton is always built from the suite's settings.

- [ ] **Step 4: Run the new tests, then the whole suite.**
  - Run: `venv/Scripts/python.exe -m pytest tests/test_db_guard.py -q`. Expected: PASS.
  - Run: `venv/Scripts/python.exe -m pytest -q -x -p no:cacheprovider > ../.superpowers/t1-suite.txt 2>&1; tail -5 ../.superpowers/t1-suite.txt`. Expected: no new failures.
  - If a test now raises the refusal, that test was reaching a live target. Point it at the test schema; never weaken the guard.

- [ ] **Step 5: Commit**
  - Run: `git add py-image-analysis/app/config.py py-image-analysis/app/core/db_guard.py py-image-analysis/app/core/stage_db.py py-image-analysis/app/core/record_db.py py-image-analysis/tests/conftest.py py-image-analysis/tests/test_db_guard.py`
  - Run: `git commit -m "test: refuse any live database target under pytest"` then `git push uzi-image-analysis dev`.

---

### Task 2: Shutdown hands an unfinished job back instead of stranding it

**Files:**
- Modify: `py-image-analysis/app/core/job_store.py` (new `release` method next to `requeue`, ~line 451)
- Modify: `py-image-analysis/app/core/queue_worker.py` (`_work` ~line 195, `stop` ~line 297, `stop_workers` ~line 374)
- Modify: `py-image-analysis/app/api/v1/endpoints/intake.py` (`_running_checks`, ~line 600): add `async def stop_running_checks(timeout_s: float) -> None`
- Modify: `py-image-analysis/app/core/background.py` (`stop`, ~line 219): call it
- Test: `py-image-analysis/tests/test_queue_worker.py`, `py-image-analysis/tests/test_job_store.py`

**Interfaces:**
- Produces:
  - `JobStore.release(job_id: int, reason: str = "handed back at shutdown") -> bool`: moves a `running` job to `waiting` with `started_at = NULL`, `not_before = NULL` and `last_error = reason`. `attempts` is unchanged and `cost_usd` is kept. Returns False when the job was not running.
  - `QueueWorker.stop(drain_s: float = DRAIN_S) -> None`, with `DRAIN_S = 20.0` in `queue_worker.py`. That value sits under ECS's default 30 s `stopTimeout`. No task definition in this repo overrides it.
  - `stop_workers(drain_s: float = DRAIN_S)`, which stops all workers concurrently (`asyncio.gather`).

- [ ] **Step 1: Write the failing tests.**

```python
# test_job_store.py
def test_release_hands_a_running_job_back_without_an_attempt(store):
    job = store.add("intake", subject="s1"); store.claim("intake")
    assert store.release(job["job_id"]) is True
    got = store.get(job["job_id"])
    assert got["state"] == "waiting" and got["attempts"] == 0 and got["started_at"] is None

def test_release_leaves_a_job_that_is_not_running(store):
    job = store.add("intake", subject="s2")
    assert store.release(job["job_id"]) is False
```

```python
# test_queue_worker.py
def test_stop_lets_the_job_in_hand_finish(store):
    # run: awaits an Event released 0.1 s after stop() starts, then returns StepResult(None,...)
    # start the worker, wait until the job is running, call stop(drain_s=2)
    # assert the job's state == "done"

def test_stop_past_the_drain_hands_the_job_back_without_an_attempt(store):
    # run: awaits forever; stop(drain_s=0.1)
    # assert state == "waiting", attempts == 0, last_error mentions "shutdown"

def test_a_cancelled_run_now_hands_its_job_back(store):
    # task = create_task(run_now("intake", job_id, store=store, run=forever, switches=on))
    # cancel it after the job is running; assert state == "waiting", attempts == 0
```

- [ ] **Step 2: Run and watch them fail.**
  - Run: `venv/Scripts/python.exe -m pytest tests/test_job_store.py tests/test_queue_worker.py -q -k "release or stop or cancelled"`
  - Expected: FAIL, because `release` does not exist and the cancelled job is still `running`.

- [ ] **Step 3: Implement.**
  - **`_work`:** on `asyncio.CancelledError`, call `await asyncio.shield(asyncio.to_thread(self.store.release, job_id))`, log a warning, and re-raise. If that release itself raises, catch it and log it, then still re-raise the cancellation. This covers both the loop and `run_one`.
  - **`stop`:** set `self._stopping = True`. `_loop` checks the flag before each tick and returns. Await the task under `asyncio.wait_for(asyncio.shield(task), drain_s)`. On timeout, cancel the task and await it.
  - **Sleeps:** if `_loop` is sleeping when stop arrives, the stop must not wait the full sleep. Cancel the task when no job is in hand (`self._current is None`).
  - **`stop_running_checks(timeout_s)`:** wait for the tasks in `_running_checks` up to `timeout_s`, then cancel the rest and await them. Their own `_work` hands the job back.
  - **`background.stop`:** call `stop_running_checks(queue_worker.DRAIN_S)` together with `stop_workers()` (gathered), so the total shutdown stays near `DRAIN_S`.

- [ ] **Step 4: Run them and watch them pass.**
  - Run: the same command as Step 2. Expected: PASS.
  - Run: `venv/Scripts/python.exe -m pytest tests/test_queue_worker.py tests/test_job_store.py tests/test_background.py tests/test_queues_api.py -q`. Expected: PASS.

- [ ] **Step 5: Commit**
  - Run: `git add` the five files above plus the two test files.
  - Run: `git commit -m "fix(queues): hand an unfinished job back at shutdown, no attempt"` and push.

---

### Task 3: A retried verdict reuses the judgement it already paid for

**Files:**
- Modify: `py-image-analysis/app/core/job_store.py` (new `remember`)
- Modify: `py-image-analysis/app/core/step_verdict.py` (`run_verdict`, ~lines 101-125, and every later `found.cost_usd` use)
- Test: `py-image-analysis/tests/test_step_verdict.py`, `py-image-analysis/tests/test_job_store.py`

**Interfaces:**
- Consumes: `JobStore.release` (Task 2) is how a cancelled run comes back. Nothing else from Task 2.
- Produces:
  - `JobStore.remember(job_id: int, key: str, value: Any, *, cost_usd: float = 0.0) -> bool`. In one statement, while the job is `running`, it sets `meta = (meta::jsonb || jsonb_build_object(key, value::jsonb))::text` and `cost_usd = cost_usd + cost_usd_arg`.
  - The meta key is `"fraud_check"`, holding `dataclasses.asdict(FraudCheck)`.

- [ ] **Step 1: Write the failing tests** in `test_step_verdict.py`, using that file's existing fakes for `check_fraud`:

```python
async def test_a_paid_judgement_is_kept_on_the_job_before_routing(...):
    # check_fraud fake returns a clean FraudCheck with cost_usd=0.003
    # make _save_verdict raise StepFailure (patch SubmissionVerdictStore.put to raise)
    # run_verdict raises; the job's meta["fraud_check"]["cost_usd"] == 0.003
    # and the job row's cost_usd == 0.003 (counted once, at the moment it was spent)

async def test_a_retry_reuses_the_kept_judgement(...):
    # the job meta already holds fraud_check (flagged verdict); check_fraud fake counts calls
    # run_verdict -> check_fraud called 0 times; StepResult.cost_usd == 0.0; routed as flagged

async def test_a_failed_judge_stores_nothing(...):
    # check_fraud fake returns judge_failed=True -> StepFailure raised, meta has no "fraud_check"

async def test_a_cancelled_run_after_the_judge_reuses_it(...):
    # Review Focus 1: first run's check_fraud succeeds, then the next await is cancelled;
    # JobStore.release; second claim + run_verdict -> check_fraud called once in total
```

- [ ] **Step 2: Run and watch them fail.**
  - Run: `venv/Scripts/python.exe -m pytest tests/test_step_verdict.py -q -k "kept or reuses or stores_nothing or cancelled_run"`
  - Expected: FAIL, because `remember` does not exist and `check_fraud` is called on every run.

- [ ] **Step 3: Implement.**
  - **Reuse:** at the top of `run_verdict`, if `meta.get("fraud_check")` is a dict, rebuild `FraudCheck(**kept)`, ignoring unknown keys so an older shape cannot crash a run. Use it and skip `check_fraud`.
  - **Keep:** otherwise call `check_fraud`. Once it passes the three "could not be made" checks (`read_errors`, `judge_failed`, the unsaved-comparison check), call `store.remember(job_id, "fraud_check", asdict(found), cost_usd=found.cost_usd)` off the thread. After that, use `spent = 0.0` for every later `_failure(...)` and the returned `StepResult.cost_usd`, because the money is already on the row.
  - **If remembering fails:** log it and continue with `spent = found.cost_usd`. That is today's behaviour.
  - **Getting the store:** `run_verdict(job, *, settings=None, store=None)`, defaulting to `get_job_store()`. Do not change `RUNNERS`.
  - **Do not mutate the in-memory `job["meta"]`.** `queue_worker` passes it to the next step's job, and the stage job must not carry `fraud_check`.

- [ ] **Step 4: Run and watch them pass.**
  - Run: `venv/Scripts/python.exe -m pytest tests/test_step_verdict.py tests/test_job_store.py tests/test_queue_worker.py tests/test_submission_review_stage.py -q`
  - Expected: PASS.

- [ ] **Step 5: Commit**
  - Run: `git commit -m "fix(verdict): keep a paid judgement on the job so a retry reuses it"` and push.

---

### Task 4: Only the queue-lease holder feeds, and the feed never moves back

**Files:**
- Modify: `py-image-analysis/app/core/feeder.py` (`Feeder.__init__` ~line 246, `_poll_source` ~line 421, `FeedStore.advance` ~line 229)
- Test: `py-image-analysis/tests/test_feeder.py`

**Interfaces:**
- Consumes: `app.core.queue_lease.get_queue_lease()` and `QueueLease.holds() -> bool`. Both are synchronous; call them off the loop. This is the same lease instance the workers use, so one process holds both.
- Produces: `Feeder(..., lease=None)`. When `None`, the lease is resolved lazily from `get_queue_lease()`.

- [ ] **Step 1: Write the failing tests** in `test_feeder.py`, using its existing fakes:

```python
def test_advance_never_moves_the_position_back(feed_store):
    feed_store.advance("crm", 110); feed_store.advance("crm", 105)
    assert feed_store.position("crm") == 110

async def test_a_standby_process_does_not_feed(...):
    # Feeder(lease=SimpleNamespace(holds=lambda: False), switch on, a source with new rows)
    # run one _poll_source iteration (patch _sleep to cancel after first sleep)
    # assert no jobs added and position unchanged
```

- [ ] **Step 2: Run and watch them fail.**
  - Run: `venv/Scripts/python.exe -m pytest tests/test_feeder.py -q -k "never_moves or standby"`
  - Expected: FAIL.

- [ ] **Step 3: Implement.**
  - **`advance`:** `ON CONFLICT ... SET position = GREATEST({FEED_TABLE}.position, EXCLUDED.position)`. `skip_to_now` already never moves back, so nothing else changes.
  - **`_poll_source`:** before `_switched_on`, check `await asyncio.to_thread(self._lease_holds)`. When it is False, read nothing and sleep the normal poll interval.
  - **Status:** add `"standby": True/False` to `status()` so `/queues` can show it.
  - **Leave the other background loops alone.** crm-fill drains ids held in this process's memory, and the rest are idempotent. See the ruling.

- [ ] **Step 4: Run and watch them pass.**
  - Run: `venv/Scripts/python.exe -m pytest tests/test_feeder.py tests/test_queue_lease.py tests/test_queues_api.py -q`
  - Expected: PASS.

- [ ] **Step 5: Commit**
  - Run: `git commit -m "fix(feeder): feed only in the lease holder; position never moves back"` and push.

---

### Task 5: Importing the app opens no database connection

**Files:**
- Modify: `py-image-analysis/app/core/image_fields.py` (lines 700-701)
- Test: `py-image-analysis/tests/test_import_is_quiet.py` (new)

**Interfaces:**
- Produces: `image_fields.PROMPT` and `image_fields.RESPONSE_SCHEMA` become lazy, served by a module-level `__getattr__` (PEP 562) that calls `build_prompt()` / `build_schema()`. `scripts/extract_fields.py` and `scripts/compare_models.py` keep working unchanged.

- [ ] **Step 1: Write the failing test.**
  - It runs in a subprocess so module import state is fresh:

```python
def test_importing_the_app_opens_no_database_connection():
    code = (
        "import app.core.record_db as r, app.core.stage_db as s\n"
        "calls = []\n"
        "def no(self): calls.append(type(self).__name__); raise RuntimeError('no db at import')\n"
        "r.RecordDatabase._connect = no; s.StageDatabase._connect = no\n"
        "import app.main\n"
        "print('CALLS', len(calls), calls)\n"
    )
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env={**os.environ,
          "CONFIG_FROM_ENV": "true"}, capture_output=True, text=True, timeout=120)
    assert "CALLS 0" in out.stdout, out.stdout + out.stderr

def test_the_prompt_is_still_importable():
    from app.core.image_fields import PROMPT, RESPONSE_SCHEMA
    assert "data entry" in PROMPT and RESPONSE_SCHEMA["type"]
```

  - `ROOT` is the `py-image-analysis` directory.
  - `RecordDatabase._connect` / `StageDatabase._connect` raising is enough: `stage_ladder.current()` swallows the error, so the count is the evidence.

- [ ] **Step 2: Run and watch it fail.**
  - Run: `venv/Scripts/python.exe -m pytest tests/test_import_is_quiet.py -q`
  - Expected: FAIL with `CALLS 1` or more.

- [ ] **Step 3: Implement.**
  - Replace the two module constants with `__getattr__`.
  - If the test then names another import-time connection, fix that too by deferring it to first use. Each one fixed gets a one-line ledger note.
  - Do not touch the config-manager fetch in `config.py` (see the ruling).

- [ ] **Step 4: Run and watch it pass.**
  - Run: `venv/Scripts/python.exe -m pytest tests/test_import_is_quiet.py tests/test_image_fields.py tests/test_vision_client.py -q`
  - Use whichever of those files exist.
  - Expected: PASS.

- [ ] **Step 5: Commit**
  - Run: `git commit -m "fix: build the scene prompt on first use, not at import"` and push.

---

### Task 6: One failing screen no longer blanks the console

**Files:**
- Create: `react-image-analysis/src/modules/fraud/components/ScreenBoundary.jsx`
- Modify: `react-image-analysis/src/modules/fraud/routes.js` (export `safeDecode`; use it in `historySubject`)
- Modify: `react-image-analysis/src/modules/fraud/FraudModule.jsx` (`workflowSubject` ~line 60; wrap the screen slot ~lines 258-277)
- Modify: `react-image-analysis/src/modules/fraud/lib/dealerRun.js` (lines 5-17)
- Test: `react-image-analysis/src/modules/fraud/components/ScreenBoundary.test.jsx` (new), `react-image-analysis/src/modules/fraud/lib/dealerRun.test.js`

**Interfaces:**
- Produces:
  - `safeDecode(raw: string) -> string | null` from `routes.js`.
  - `<ScreenBoundary resetKey={string}>` is a class component. It catches a render error, logs it with `console.error`, and shows `<PageState kind="database" title="This screen hit an error" detail="The rest of the console still works. Open another screen, or reload this one." onRetry={reset} />`. It resets when `resetKey` changes.

- [ ] **Step 1: Write the failing tests.**

```jsx
// ScreenBoundary.test.jsx (// @vitest-environment jsdom, React global as in src/App.test.jsx)
it("shows the fallback instead of blanking", () => {
  const Boom = () => { throw new Error("watcher is not defined"); };
  render(<ScreenBoundary resetKey="/a"><Boom /></ScreenBoundary>);
  expect(screen.getByText("This screen hit an error")).toBeTruthy();
});
it("renders the next screen after navigating away", () => {
  // rerender with resetKey="/b" and a child that renders <p>fine</p>; expect "fine"
});
```

```js
// dealerRun.test.js
expect(dealerIdFromPath("/dealer-run/%E0")).toBe("");
expect(runSubjectFromPath("/dealer-run/user/%E0")).toEqual({ kind: "user", id: "" });
```

  - Also add to `FraudModule.test.js`, or a new `routes` test: `safeDecode("%E0") === null` and `safeDecode("a%20b") === "a b"`.

- [ ] **Step 2: Run and watch them fail.**
  - Run: `npx vitest run src/modules/fraud/components/ScreenBoundary.test.jsx src/modules/fraud/lib/dealerRun.test.js`
  - Expected: FAIL.

- [ ] **Step 3: Implement.**
  - Write the boundary.
  - In `FraudModule.jsx`, wrap the whole block of `{screen === ...}` lines in one `<ScreenBoundary resetKey={location.pathname + location.search}>`.
  - `workflowSubject` uses `safeDecode`, and a null result is treated as no subject.
  - `dealerRun.js` uses `safeDecode(...) ?? ""`.
  - `historySubject` uses `safeDecode` in place of its own try/catch, with no change in behaviour.

- [ ] **Step 4: Run and watch them pass, then run everything.**
  - Run: `npx vitest run`. Expected: all files pass.
  - Run: `npm run build`. Expected: success. A chunk-size warning is fine.

- [ ] **Step 5: Commit**
  - Run: `git commit -m "fix(web): contain a screen's crash and guard broken URL escapes"` and push.

---

### Task 7: Rule edits record who made them

**Files:**
- Modify: `react-image-analysis/src/modules/fraud/api.js` (`signedInReviewer` line 4; `addStage`, `renameStage`, `defineStage`, `deleteStage` and `moveStage` at ~1162-1199; `saveStageDraft` ~1111; `publishStageRules` ~1131; `publishVerdictRules` ~1405)
- Modify: `react-image-analysis/src/modules/fraud/pages/RulesPage.jsx` (lines ~990 and ~1021: drop the `"admin"` literals)
- Test: `react-image-analysis/src/modules/fraud/api.test.js` (new)

**Interfaces:**
- Produces: every rule-editing call defaults `author` to `signedInReviewer()`. `saveStageDraft(base, fields)` sends `author: fields.author ?? signedInReviewer()`. `publishStageRules(base, body, author = signedInReviewer(), summary, fromDraft)`. A blank name stays blank; it never becomes "admin".
- Do **not** touch `VerdictRulesPanel.jsx`. Its call `publishVerdictRules(baseUrl, draft, note)` picks up the new default as it stands.

- [ ] **Step 1: Write the failing test.**

```js
// api.test.js — vi.mock("@/context/AuthContext", () => ({ currentToken: () => "", currentUser: () => ({ name: "Soumya Sarkar" }) }))
// stub global fetch to capture (url, init) and resolve {ok:true, json:()=>({})}
it.each([
  ["addStage", (b) => addStage(b, { name: "x", definition: "d" })],
  ["renameStage", (b) => renameStage(b, "s1", "y")],
  ["defineStage", (b) => defineStage(b, "s1", "d")],
  ["moveStage", (b) => moveStage(b, "s1", 2)],
  ["publishVerdictRules", (b) => publishVerdictRules(b, { rules: [], settings: {} }, "n")],
  ["saveStageDraft", (b) => saveStageDraft(b, { body: "x" })],
])("%s records the signed-in name", async (_, call) => {
  await call("http://api");
  expect(JSON.parse(lastInit.body).author).toBe("Soumya Sarkar");
});
it("deleteStage records the signed-in name", async () => {
  await deleteStage("http://api", "s1");
  expect(new URL(lastUrl).searchParams.get("author")).toBe("Soumya Sarkar");
});
```

  - Match `send()`'s real response handling when stubbing fetch. Read `send` first.

- [ ] **Step 2: Run and watch it fail.**
  - Run: `npx vitest run src/modules/fraud/api.test.js`
  - Expected: FAIL with `"admin"` where `"Soumya Sarkar"` was expected, or `undefined` for `saveStageDraft`.

- [ ] **Step 3: Implement** the defaults as above, and remove the two literals in `RulesPage.jsx`.

- [ ] **Step 4: Run and watch it pass.**
  - Run: `npx vitest run`, then `npm run build`.
  - Expected: all pass, and the build succeeds.

- [ ] **Step 5: Commit**
  - Run: `git commit -m "fix(web): record the signed-in name on rule edits, not admin"` and push.

---

## Rulings made while planning

- **Ruling: review item 4 (naive local-clock queue timestamps) is dropped.** `py-image-analysis/Dockerfile` sets `TZ=Asia/Kolkata` and installs `tzdata`, and the office machines are IST, so every writer already agrees. A rewrite to `TIMESTAMPTZ` would be a live-table migration with no present failure behind it. *Cost if wrong:* a container started without that image config (or a UTC laptop) would skew stale-release and the daily cap by 5.5 h. That is visible on `/queues`, and a later task can fix it.
- **Ruling: only the feeder is gated by the lease; crm-fill, crm-refresh, visit-index, stage-catchup and queue-purge are not.** crm-fill drains ids held in *this* process's memory, so gating it would strand a standby process's pending names. The others are idempotent: duplicate adds are refused by the unique pending index, and rebuilds overwrite. *Cost if wrong:* during a 5-minute deploy overlap, a daily refresh that happens to fire in that window runs twice. That is CRM read load only.
- **Ruling: the config-manager fetch at import (`config.py:1752`) stays.** It is configuration, not data. The suite already disables it with `CONFIG_FROM_ENV=true`. Task 5 targets database connections.
- **Ruling: an empty author is sent when nobody is signed in, never `"admin"`.** Every rule-editing screen is behind `RequireAuth`, so in practice it is always a name.
- **Open question for Soumya, not in this plan:** `POST /intake/visit/{dh_id}` runs intake out of turn beside the intake worker, so two intake jobs can run at once. That is outside "one image at a time per queue". This plan leaves it unchanged.
