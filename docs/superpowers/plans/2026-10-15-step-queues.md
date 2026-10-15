# Step Queues Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run intake, verdict and stage as three independent queues with their own
workers, so a slow or switched-off step never stops the others.

**Architecture:**
- A Postgres job table (`pipeline_jobs`) holds the work; one asyncio worker per step
  runs inside the API process.
- A feeder replaces the auto watcher's inline processing.
- Each queue's on/off switch and daily cap are read live from config-manager.
- `image_pipeline` stays the record of where each photo is.

**Tech Stack:** Python 3 / FastAPI / psycopg (PostgreSQL 15 on the stage server),
pytest; React + Vite + vitest for the console.

**Spec:** `docs/superpowers/specs/2026-10-15-step-queues-design.md` (approved 2026-10-15).

## Global Constraints

**Commands and commits**
- Paths below are relative to the repo root. Python commands run from
  `py-image-analysis/` with `venv/Scripts/python.exe -m pytest`.
- Steps are `intake`, `verdict`, `stage`. Job states are `waiting`, `running`, `done`,
  `failed`.
- Commit messages: one line, at most 72 characters, conventional style, **no AI
  attribution**. Push `dev` (`git push uzi-image-analysis dev`) after each commit.
  Never push `main`.
- Files mix CRLF and LF: edit with the editor tool, never `sed -i`.

**Queue rules**
- Arrival order is `job_id` (BIGSERIAL). A worker claims the oldest *ready* job: state
  `waiting` and `not_before` empty or past.
- One pending job (`waiting` or `running`) per (`step`, `subject`).
- `subject` is **the visit, not the photo**: `dh:<dh_id>`, or `url:<source_url>` when
  there is no `dh_id`. This refines the spec, so that two visits carrying the same file
  are both judged.
- Retry waits are 60, 300 and 900 s; `MAX_ATTEMPTS = 3`. A job `running` for 900 s
  returns to `waiting` and counts one attempt.
- A rate limit (429) waits the time Gemini gives (60 s when none) and uses no attempt.
- Done jobs are deleted after 30 days.

**Switches and caps (config-manager, read live)**
- The switch keys are `py-image-analysis.v1.queueIntakeEnabled`, `queueVerdictEnabled`
  and `queueStageEnabled`. The values `true`, `1`, `yes` and `on` (any case) mean on.
  Unset or anything else means off.
- The cap keys are `queueIntakeDailyCapInr` (default 400) and `queueVerdictDailyCapInr`
  (default 1000). Stage has no cap.
- Values are re-read every 30 s. On an outage the last value read is kept; a value never
  read means off.
- Caps reset at midnight IST. Convert at `INR_PER_USD = 88.0`.

**Feeder**
- Reads `VisitDatabase.new_since` and `DecoyStore.new_since`, every
  `AUTO_WATCHER_POLL_INTERVAL_S` (5 s), in batches of `AUTO_WATCHER_BATCH` (10).
- Filters by `ACCOUNT_TYPE_ID` (10). On its first run it starts from
  `latest_dh_id()`; after that it resumes from its stored position.

**Database**
- New tables are created with `CREATE TABLE IF NOT EXISTS` in the module, copied
  verbatim into `scripts/postgres_init.sql`, and added to the parametrisation in
  `tests/test_record_db.py::test_the_migration_and_the_module_define_the_same_table`.
- Timestamps are local strings at one-second resolution, as in `pipeline_record._now()`.

**Tests**
- Queue mechanics run on the test database, which is free.
- **Free tests run in the real stage database** (`uzi_image_analysis`) but inside their
  own schema, `uzi_test` (Soumya, 2026-10-15: "use the real database, we can delete after
  tests done"). The suite empties every table it touches before each test, so it must
  never see the live `public` tables. The guard in `tests/conftest.py` refuses to run
  unless the database name or the schema ends in `_test`. The schema is dropped at the
  end (Task 14).
- Anything whose behaviour is a Gemini answer is tested **live**: `pytest tests_live
  -m live` with `LIVE_TESTS=1`. Those tests use real fresh CRM visits filed under decoy
  ids of 900,000,000 and up, against the live tables, with cleanup afterwards.
- **Money:** a hard **₹40 cap per live run**, and **₹100 for the whole
  implementation** (Soumya, 2026-10-15). The harness keeps a cumulative ledger in
  `py-image-analysis/tests_live/.spend.json` (gitignored) and refuses to start a run
  once the ledger reaches ₹100. Run each live test file once, after its code passes the
  free tests; do not loop live runs.
- Error paths a real API cannot produce on demand (500, 429) keep the suite's existing
  stand-in clients.

## Review Focus

1. **Config-manager unreachable from boot.** The Queues panel must say "unreachable",
   not "off". Test: `test_never_read_outage_reports_unreachable` (Task 2).
2. **A visit whose S3 photo is gone (404).** Intake must fail it after three attempts
   with "photo could not be downloaded", spending nothing. Test:
   `test_dead_link_fails_without_spending` (Task 4).
3. **The same file filed on two visits seconds apart.** Both must get a verdict job.
   Test: `test_two_visits_of_one_file_are_both_queued` (Task 1).
4. **A job that crosses the daily cap mid-run.** It finishes, and the next job waits.
   Test: `test_cap_reached_mid_job_pauses_the_next` (Task 7).
5. **A deploy in the middle of a verdict.** The job comes back once and is re-run, and a
   review is not opened twice. Tests: `test_stale_running_job_returns_and_counts_an_attempt`
   (Task 1), `test_rerun_does_not_open_a_second_review` (Task 5).

Decisions made while planning, for Soumya's review:
- `subject` is the visit (see Global Constraints).
- "Waiting for intake" is counted from the job table, because a CRM photo has no
  `image_id` until intake reads it.
- The hourly safety net keeps using `floor_stage_source.reconcile` rather than adding
  stage jobs: the same effect, with less code.
- Visits with no GPS fix are no longer skipped. Intake and the door run as usual, and
  the verdict runs without the nearby search, which is written down as a gap.

---

### Task 0: Test schema in the real database, and the live-test harness

**Files:**
- Create: `py-image-analysis/tests_live/__init__.py`, `py-image-analysis/tests_live/conftest.py`,
  `py-image-analysis/tests_live/test_harness_live.py`
- Modify:
  - `py-image-analysis/app/config.py`: `record_db_schema: str = ""`.
  - `py-image-analysis/app/core/record_db.py`: in `_connect`, when `record_db_schema` is
    set, append ` -c search_path=<schema>` to `options`.
  - `py-image-analysis/tests/conftest.py`: `_test_settings` uses `TEST_RECORD_DB_NAME`
    when set (it must end in `_test`, as now). Otherwise it uses the configured
    `RECORD_DB_NAME` with `record_db_schema = os.environ.get("TEST_RECORD_DB_SCHEMA",
    "uzi_test")`, which must end in `_test`. The `record_db` fixture first runs
    `CREATE SCHEMA IF NOT EXISTS <schema>` on a connection without the schema.
  - `py-image-analysis/pytest.ini`: add marker `live: real Gemini and real CRM photos; costs money`.
  - `.gitignore`: add `py-image-analysis/tests_live/.spend.json`.

**Interfaces — Produces** (fixtures in `tests_live/conftest.py`):
- `live_settings` (session) is the real `app.config.get_settings()`, with config-manager
  enabled and the stage record database.
- `spend` (session) is a `Spend` object:
  - `charge(usd: float) -> None` fails the test when the run's total passes $0.4545
    (₹40), or the ledger's total passes $1.1364 (₹100). Each charge is added to
    `tests_live/.spend.json`.
  - `total_inr() -> float`, `ledger_inr() -> float`.
  - At session start, the session is skipped when `ledger_inr() >= 100`.
- `fresh_visits(n: int) -> List[dict]` returns the newest `visit_points` rows whose link
  is not in `image_urls`, with keys `source_url, dealer_id, post_user, visit_date,
  latitude, longitude`.
- `decoy_ids(n: int) -> List[int]` returns ids above `max(dh_id)` in `decoy_uploads`
  and at least 900,000,000. A finalizer deletes their `pipeline_jobs`, `image_pipeline`,
  `image_reviews` and `decoy_uploads` rows. The append-only logs are left in place.
- The whole directory is skipped unless `LIVE_TESTS=1`.

- [ ] **Step 1: Write the failing test.** `tests/test_record_db.py::test_a_schema_setting_puts_tables_in_that_schema`:
  with `record_db_schema="uzi_test"`, `ensure_table` creates the table in `uzi_test`
  (`SELECT table_schema FROM information_schema.tables WHERE table_name = ...` gives
  `uzi_test`), and `public` is untouched.
- [ ] **Step 2: Implement** the setting, the `_connect` option and the conftest guard.
  Run `venv/Scripts/python.exe -m pytest tests/test_record_db.py -q`. Expected: PASS, and
  the full suite's skip count drops from ~390 to roughly the tests that need other
  services.
- [ ] **Step 2b: Prove the live tables are safe.** Before and after one full suite run,
  record `SELECT count(*) FROM public.image_urls` and `public.image_verdicts`. The
  counts must not drop.
- [ ] **Step 3: Write the harness test.** `test_harness_picks_fresh_visits_and_cleans_up`
  asserts that `fresh_visits(2)` returns 2 rows with https links not in `image_urls`,
  and that `decoy_ids(2)` returns ids ≥ 900,000,000.
- [ ] **Step 4: Run it.** `LIVE_TESTS=1 venv/Scripts/python.exe -m pytest tests_live -m live -q`.
  Expected: it fails because the fixtures do not exist.
- [ ] **Step 5: Implement the fixtures and the marker.**
- [ ] **Step 6: Run again.** Expected: PASS, ₹0 spent. Without `LIVE_TESTS=1` the
  directory is skipped.
- [ ] **Step 7: Commit.** `test(live): harness for real-Gemini tests with a Rs 40 cap`, then push.

### Task 1: Job store

**Files:**
- Create: `py-image-analysis/app/core/job_store.py`, `py-image-analysis/tests/test_job_store.py`
- Modify: `py-image-analysis/scripts/postgres_init.sql` (append the DDL and indexes),
  `py-image-analysis/tests/test_record_db.py` (add `(JOB_TABLE, JOB_DDL)` and its id)

**Interfaces — Produces:**
- Constants: `TABLE = "pipeline_jobs"`, `STEPS = ("intake", "verdict", "stage")`,
  `STATE_WAITING`, `STATE_RUNNING`, `STATE_DONE`, `STATE_FAILED`, `MAX_ATTEMPTS = 3`,
  `RETRY_WAITS_S = (60, 300, 900)`, `CREATE_TABLE_SQL`.
- `visit_subject(dh_id: Optional[int], source_url: str) -> str`
- `class JobStore`:
  - `add(step, *, subject, image_id="", dh_id=None, source_url="", dealer_id="", post_user="", meta=None) -> dict`
    returns the existing pending row unchanged when there is one.
  - `claim(step) -> Optional[dict]`
  - `finish(job_id, *, cost_usd=0.0) -> bool`
  - `fail(job_id, error, *, count_attempt=True, wait_s=None) -> str` returns the new
    state, `waiting` or `failed`.
  - `requeue(job_id) -> bool` keeps `job_id` and resets `attempts`.
  - `release_stale(older_than_s=900) -> int`
  - `get(job_id) -> Optional[dict]`
  - `jobs(step, state=None, limit=50, offset=0) -> List[dict]`
  - `summary(step) -> dict` with keys `waiting, running, failed, oldest_queued_at, current`.
  - `ahead(step, job_id) -> int`
  - `pending_for(step, subject) -> Optional[dict]`
  - `spent_since(step, since: str) -> float`
  - `purge_done(older_than_days=30) -> int`
  - `clear() -> int`
- `get_job_store()`, `reset_job_store()`.
- Columns are as in the spec's job table, plus `subject TEXT NOT NULL`.
- Indexes: a partial unique index `pipeline_jobs_pending` on (`step`, `subject`) where
  `state IN ('waiting','running')`, and an index `pipeline_jobs_claim` on
  (`step`, `state`, `job_id`).
- Claim SQL: `... WHERE step = %s AND state = 'waiting' AND (not_before IS NULL OR not_before <= %s) ORDER BY job_id LIMIT 1 FOR UPDATE SKIP LOCKED`.

- [ ] **Step 1: Write the failing tests** (they use the `record_tables` fixture).

```python
def test_claim_takes_the_oldest_ready_job(store):
    a = store.add("verdict", subject="dh:1"); b = store.add("verdict", subject="dh:2")
    assert store.claim("verdict")["job_id"] == a["job_id"]

def test_a_job_waiting_for_its_retry_is_skipped_but_keeps_its_place(store):
    a = store.add("verdict", subject="dh:1"); b = store.add("verdict", subject="dh:2")
    store.claim("verdict"); assert store.fail(a["job_id"], "timeout") == "waiting"
    assert store.claim("verdict")["job_id"] == b["job_id"]   # a not ready yet
    # once a's not_before has passed it is claimed before anything newer
    ...

def test_adding_a_pending_subject_twice_is_a_no_op(store): ...
def test_two_visits_of_one_file_are_both_queued(store):
    store.add("verdict", subject="dh:1", image_id="img-x"); store.add("verdict", subject="dh:2", image_id="img-x")
    assert store.summary("verdict")["waiting"] == 2

def test_stale_running_job_returns_and_counts_an_attempt(store): ...   # attempts == 1, state waiting
def test_third_failure_marks_the_job_failed(store): ...                # fail() x3 -> "failed"
def test_a_rate_limit_uses_no_attempt(store): ...                      # fail(count_attempt=False, wait_s=60)
def test_requeue_keeps_the_place_and_resets_attempts(store): ...
def test_done_jobs_older_than_30_days_are_purged(store): ...
```

- [ ] **Step 2: Run them.** `venv/Scripts/python.exe -m pytest tests/test_job_store.py -q`.
  Expected: fail with `ModuleNotFoundError: app.core.job_store`.
- [ ] **Step 3: Implement `job_store.py`.** Follow the patterns in `ingest_queue.py`:
  `to_row`/`normalise`, `meta` as JSON text, and the `db` property via
  `record_db.get_record_db()`. Then append the DDL to `postgres_init.sql` and add the
  table to `test_record_db.py`.
- [ ] **Step 4: Run** `tests/test_job_store.py` and `tests/test_record_db.py`. Expected: PASS.
- [ ] **Step 5: Commit.** `feat(queues): add the pipeline_jobs store`, then push.

### Task 2: Live switches from config-manager

**Files:**
- Create: `py-image-analysis/app/core/queue_switches.py`, `py-image-analysis/tests/test_queue_switches.py`
- Modify: `py-image-analysis/app/core/config_manager.py` (extract the three-scope loop),
  `py-image-analysis/setup/db_scripts/global_config.sql` (add five rows; values blank,
  default values `false`/`400`/`1000`)

**Interfaces — Produces:**
- `config_manager.lookup(key: str, *, client: httpx.Client) -> Optional[str]` is the
  `<prefix>.key → global.v1.key → global.key` loop, with no cache. It raises on HTTP
  failure. `KvStore._resolve` calls it.
- `KEYS = {"intake": ("queueIntakeEnabled", "queueIntakeDailyCapInr"), "verdict": ("queueVerdictEnabled", "queueVerdictDailyCapInr"), "stage": ("queueStageEnabled", None)}`
- `DEFAULT_CAPS_INR = {"intake": 400.0, "verdict": 1000.0}`
- `class QueueSwitches(*, url=None, transport=None, ttl_s=30.0, clock=time.monotonic)`:
  - `enabled(step) -> bool`
  - `cap_inr(step) -> Optional[float]`
  - `state(step) -> dict` with keys `enabled`, `source` and `cap_inr`. `source` is one
    of `"config-manager"`, `"stale"`, `"unset"`, `"unreachable"`.
- `get_queue_switches()`, `reset_queue_switches()`.

- [ ] **Step 1: Write the failing tests.** Use `httpx.MockTransport`, as
  `tests/test_config_manager.py` does.
  - `test_true_means_on_and_anything_else_off`: `"TRUE"` gives on; `"0"` and `"no"` give off.
  - `test_unset_is_off`: `state("verdict")` gives `{"enabled": False, "source": "unset", ...}`.
  - `test_an_outage_keeps_the_last_value`: read on, then the transport raises; result is
    `enabled` with source `"stale"`.
  - `test_never_read_outage_reports_unreachable`
  - `test_value_is_read_again_after_30_seconds`: inject `clock`.
  - `test_caps_default_and_parse`: unset gives 400 and 1000; `"250"` gives 250.0; stage
    gives `None`.
- [ ] **Step 2: Run.** `venv/Scripts/python.exe -m pytest tests/test_queue_switches.py tests/test_config_manager.py -q`.
  Expected: the new tests FAIL; the existing ones still pass.
- [ ] **Step 3: Implement** `lookup` and `QueueSwitches`, then add the
  `global_config.sql` rows.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit.** `feat(queues): read queue switches live from config-manager`, then push.

### Task 3: Telling "could not do the work" from "thin evidence"

**Files:**
- Create: `py-image-analysis/app/core/steps.py`
- Modify:
  - `py-image-analysis/app/core/judgement.py`: `Judgement` fields; the `GeminiAPIError`
    branch of `_decide`.
  - `py-image-analysis/app/core/candidates.py`: `CandidateSet.read_errors` and the
    `gather` store-read handlers.
  - `py-image-analysis/tests/test_judgement.py`, `py-image-analysis/tests/test_candidates.py`.

**Interfaces — Produces:**
- `class StepFailure(Exception)`: the work could not be done; retry.
- `class RateLimited(StepFailure)`, with `wait_s: float`.
- `@dataclass StepResult` with fields `next_step: Optional[str]`, `pipeline_state: str`,
  `image_id: str = ""`, `cost_usd: float = 0.0`, `note: str = ""`.
- `Judgement.failed: bool = False` is True only when the judge call itself failed.
- `Judgement.rate_limited_s: Optional[float] = None` is set when that failure was a 429.
- `CandidateSet.read_errors: List[str]` is filled only when a store read raises
  `RecordDatabaseError`, `VisitDatabaseError` or `VectorStoreError`.
- These are **not** read errors: `AreaSearchError` (no visits nearby), OpenCV missing
  (a one-time warning at startup instead), and a building-check `unsure` or error.

- [ ] **Step 1: Write the failing tests.**
  - `test_a_judge_call_that_failed_is_marked_failed`: the existing stand-in client
    raises `GeminiAPIError(status_code=500)`; assert `failed`.
  - `test_a_429_carries_its_wait`
  - `test_a_declined_judgement_is_not_a_failure`: `image_usable=False` gives
    `failed is False`.
  - `test_a_store_read_that_raises_is_a_read_error`
  - `test_no_visits_nearby_is_a_gap_not_a_read_error`
  - `test_missing_opencv_is_not_a_read_error`
- [ ] **Step 2: Run** `tests/test_judgement.py` and `tests/test_candidates.py`.
  Expected: the new tests FAIL.
- [ ] **Step 3: Implement.** For the 429 wait, use the `Retry-After` value that
  `GeminiAPIError` carries when present.
- [ ] **Step 4: Run.** Expected: PASS, and the full suite shows no new failures.
- [ ] **Step 5: Commit.** `feat(queues): tell failed work from thin evidence`, then push.

### Task 4: Intake step

**Files:**
- Create: `py-image-analysis/app/core/step_intake.py`, `py-image-analysis/tests/test_step_intake.py`,
  `py-image-analysis/tests_live/test_intake_live.py`

**Interfaces:**
- Consumes: `StepResult`, `StepFailure` (Task 3); `EmbeddingService.ingest_image(image_bytes,
  mime_type, image_id=None, metadata=None, with_scene=None, with_intake=None)`;
  `image_fetch.fetch_image(url)`; `PipelineStore.mark`.
- Produces: `async def run_intake(job: dict, *, settings=None, service=None) -> StepResult`.

Behaviour:
1. Fetch the bytes. An `ImageFetchError` raises `StepFailure("photo could not be downloaded: …")`.
2. Call `validate_image`.
3. Call `ingest_image(..., with_intake=not job["meta"].get("door_answered"))`. The
   metadata carries `dh_id`, `dealer_id`, `post_user`, `visit_date`, `latitude`,
   `longitude` and `source`.
4. Route on the status:
   - `refused` gives `StepResult(None, "held")`.
   - a local rejection gives `StepResult(None, "rejected_local")`.
   - `success` marks the pipeline `queued_fraud` and gives `StepResult("verdict",
     "queued_fraud", image_id=…)`.
   - `error` raises `StepFailure(result.message)`.
5. `cost_usd` comes from `result.usage`.

- [ ] **Step 1: Write the failing free test.** `test_dead_link_fails_without_spending`:
  a link that returns 404 raises `StepFailure`, and no `ingest_image` call happens.
- [ ] **Step 2: Write the failing live tests** (real Gemini, `fresh_visits`, about ₹2):
  - `test_a_site_photo_passes_to_verdict`
  - `test_a_selfie_is_held`: pick a visit whose door answer is a selfie from
    `image_intake` history; the selfie window closed on 2026-10-15.
  - `test_a_door_already_answered_is_not_asked_again`: the usage has no intake tokens.
  - `test_a_backfill_photo_reuses_its_vector`: the usage has 0 embed tokens.
- [ ] **Step 3: Run both.** Expected: FAIL (no module).
- [ ] **Step 4: Implement `run_intake`.**
- [ ] **Step 5: Run.** `venv/Scripts/python.exe -m pytest tests/test_step_intake.py -q`, then
  `LIVE_TESTS=1 venv/Scripts/python.exe -m pytest tests_live/test_intake_live.py -m live -q`.
  Expected: PASS; the live run reports its spend (about ₹2).
- [ ] **Step 6: Commit.** `feat(queues): intake step describes and asks the door`, then push.

### Task 5: Verdict step (the one copy of the check)

**Files:**
- Create: `py-image-analysis/app/core/step_verdict.py`, `py-image-analysis/tests/test_step_verdict.py`,
  `py-image-analysis/tests_live/test_verdict_live.py`
- Modify:
  - `py-image-analysis/app/core/ingest_worker.py`: `check_fraud` and `FraudCheck` become
    the single check.

**Interfaces:**
- Consumes: Task 3 types; `plan_area`, `embed_missing`, `gather`, `read_unread`,
  `compare_pair`, `judge_upload`, `save_comparison`; `ingest_worker._open_review(image_id,
  grounds, found, intake_id)`.
- Produces:
  - `check_fraud(image_id, *, source_url="", dealer_id="", post_user="", visit_date="", latitude=None, longitude=None, embed_allowance=0, note="", settings=None) -> FraudCheck`
  - `FraudCheck` gains `read_errors: List[str]`, `judge_failed: bool`,
    `rate_limited_s: Optional[float]` and `flagged: bool`.
  - `async def run_verdict(job: dict, *, settings=None) -> StepResult`

Behaviour:
- **The nearby search.** `check_fraud` takes over the watcher's circle from
  `AutoWatcher._process`: `plan_area(..., allow_embed=True)`, then
  `embed_missing(report, ceiling, concurrency=1, budget=budget)` on up to
  `embed_allowance` missing neighbours (`AUTO_WATCHER_MAX_EMBEDS`, 10), never the
  upload's own link. With no position, it skips the circle and notes the gap.
  The spend ceiling stays `AUTO_WATCHER_MAX_COST_PER_UPLOAD`, as in the watcher today.
- **Failures:**
  - `read_errors` raises `StepFailure`;
  - `judge_failed` raises `StepFailure`, or `RateLimited(rate_limited_s)` when the
    judge was rate limited.
- **Routing:**
  - Flagged, or `meta.released_by == "challenge"`: open a review (idempotent; the
    primary key is `image_id`), giving `StepResult(None, "in_review")`.
  - Otherwise: `StepResult("stage", "cleared")`.

- [ ] **Step 1: Write the failing free tests** (stand-ins only for the error paths):
  - `test_a_read_error_is_retried`
  - `test_a_failed_judge_is_retried`
  - `test_a_rate_limited_judge_waits`
  - `test_rerun_does_not_open_a_second_review`
- [ ] **Step 2: Write the failing live tests** (real CRM photos, real Gemini, ₹1.30–₹7),
  each filed under a decoy id:
  - `test_clean_photo_goes_to_stage`
  - `test_identical_file_on_another_account_is_settled_without_the_judge`: cost ₹0 at
    this step.
  - `test_edited_copy_is_settled_without_the_judge`
  - `test_different_building_is_flagged`: use a bench `different_building` pair.
  - `test_a_challenged_photo_always_goes_to_head_office`
  - `test_nothing_nearby_is_done_with_a_gap`
- [ ] **Step 3: Run.** Expected: FAIL.
- [ ] **Step 4: Implement.** Move the circle code out of `AutoWatcher._process` (lines
  ~1155–1240) into `check_fraud`; do not copy it. Leave the watcher calling the old path
  until Task 14 removes it.
- [ ] **Step 5: Run** the free and live tests, plus `tests/test_ingest_queue.py`,
  `tests/test_queue_circle.py` and `tests/test_auto_watch.py`. Expected: PASS, with no new failures.
- [ ] **Step 6: Commit.** `feat(queues): verdict step on the one copy of the check`, then push.

### Task 6: Stage step

**Files:**
- Create: `py-image-analysis/app/core/step_stage.py`, `py-image-analysis/tests/test_step_stage.py`
- Modify: `py-image-analysis/app/config.py` (`stage_catchup_every_s` default 600 → 3600)

**Interfaces — Produces:** `async def run_stage(job: dict, *, settings=None) -> StepResult`.
It runs `floor_stage_source.refresh_for_image(job["image_id"])` in the thread pool.
- A reading was written: mark `staged` and return `StepResult(None, "staged")`.
- The gate refused the photo: `StepResult(None, "cleared", note=…)`.
- `RecordDatabaseError` raises `StepFailure`.

- [ ] **Step 1: Write the failing tests.** `test_a_passing_photo_gets_its_reading`,
  `test_a_photo_the_gate_refuses_is_done_without_a_reading` and
  `test_a_database_error_is_retried` (all free; the stage reading makes no model call).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement**, and change the default.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit.** `feat(queues): stage step writes the floor reading`, then push.

### Task 7: Queue workers

**Files:**
- Create: `py-image-analysis/app/core/queue_worker.py`, `py-image-analysis/tests/test_queue_worker.py`
- Modify:
  - `py-image-analysis/app/core/background.py`: start and stop the workers; a daily
    `purge_done`.
  - `py-image-analysis/app/config.py`: `queue_idle_sleep_s=2.0`,
    `queue_stale_after_s=900`, `queue_purge_days=30`.

**Interfaces — Produces:**
- `class QueueWorker(step, run, *, store=None, switches=None, settings=None)`:
  - `async def tick() -> str` returns one of `off`, `capped`, `idle`, `done`, `retry`,
    `failed`.
  - `start()`, `stop()`, `status() -> dict`
- `RUNNERS = {"intake": run_intake, "verdict": run_verdict, "stage": run_stage}`
- `start_workers(settings)`, `async stop_workers()`, `worker_status() -> Dict[str, dict]`

The order of one `tick`:
1. The switch is off: return `off`.
2. `spent_since(step, midnight IST) * 88 >= cap`: return `capped`.
3. `release_stale` (at most once a minute), then `claim`.
4. `run(job)`.
5. Route the outcome:
   - success: `finish`, and add the next job (same `subject`, the new `image_id`);
   - `RateLimited`: `fail(count_attempt=False, wait_s=…)`;
   - `StepFailure` or any other exception: `fail(error)`.

The workers start at boot. The switch, not the process, decides whether they run.

- [ ] **Step 1: Write the failing tests.** These are free: real database, plain async run
  functions, no Gemini.
  - `test_an_off_switch_claims_nothing`
  - `test_a_reached_cap_claims_nothing`
  - `test_cap_reached_mid_job_pauses_the_next`
  - `test_a_failure_waits_then_retries`
  - `test_a_rate_limit_waits_without_an_attempt`
  - `test_success_adds_the_next_steps_job`
  - `test_a_slow_verdict_does_not_stop_intake`: two workers run concurrently; the verdict
    run sleeps 2 s per job, and 5 intake jobs finish before the second verdict does.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement**, and wire `background.start`/`stop`.
- [ ] **Step 4: Run.** Expected: PASS. The test suite keeps `BACKGROUND_TASKS_ENABLED=false`.
- [ ] **Step 5: Commit.** `feat(queues): one worker per step with switch and cap`, then push.

### Task 8: Feeder

**Files:**
- Create: `py-image-analysis/app/core/feeder.py`, `py-image-analysis/tests/test_feeder.py`
- Modify:
  - `py-image-analysis/app/core/auto_watch.py`: move `_of_kind` out as a function the
    feeder shares.
  - `scripts/postgres_init.sql` and `tests/test_record_db.py`: the `pipeline_feed` table.
  - `background.py`: start the feeder.

**Interfaces — Produces:**
- `FEED_TABLE = "pipeline_feed"`, with columns `source TEXT PK`, `position BIGINT` and
  `updated_at`.
- `class FeedStore`: `position(source) -> Optional[int]`, `advance(source, dh_id) -> None`.
- `visits_of_kind(db, rows, account_type_id) -> Tuple[Set[int], int]`, moved from
  `AutoWatcher._of_kind`.
- `class Feeder(*, store=None, jobs=None, settings=None, sources=None)`:
  `async def poll_once(source) -> int` (jobs added), `start()`, `stop()`, `status() -> dict`.
  The sources default to `{"crm": get_visit_db, "decoy": get_decoy_store}`.
- `get_feeder() -> Feeder` returns the single feeder that `background.start` starts.
  Task 10 reads its `status()`.

Per visit, in `dh_id` order:
- A kept visit with a link: `jobs.add("intake", subject=visit_subject(dh_id, link), …,
  meta={visit_date, latitude, longitude, location, source})`.
- Advance the position after the add, and also past skipped visits.
- When `add` raises, the position does not move.

- [ ] **Step 1: Write the failing tests.** These are free; the decoy table in the test
  database is the source.
  - `test_the_first_poll_starts_from_now`
  - `test_a_restart_resumes_where_it_stopped`
  - `test_visits_of_another_account_type_advance_without_a_job`
  - `test_a_failed_add_does_not_move_the_position`
  - `test_a_full_batch_is_followed_at_once`
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new tests and `tests/test_auto_watch.py`. Expected: PASS.
- [ ] **Step 5: Commit.** `feat(queues): feeder keeps its place in the CRM feed`, then push.

### Task 9: Entry points and pipeline states

**Files:**
- Modify:
  - `py-image-analysis/app/core/pipeline_record.py`: `STATE_CORPUS = "corpus"`; `counts()`
    returns `corpus` apart from the funnel.
  - `py-image-analysis/app/api/v1/main_api.py`: the deferred ingest adds an intake job
    with `door_answered: True`, instead of an `image_ingest_queue` row.
  - `py-image-analysis/app/api/v1/endpoints/intake.py`: `_release_challenged` adds a
    verdict job with `meta.released_by = "challenge"`.
  - `py-image-analysis/app/api/v1/endpoints/review.py`: approval also adds a stage job.
    The review response fills `verdict`, `fraud_kind`, `comparison_id`, the new `rules:
    List[str]` and `reason: str` from `get_verdict_record_store().latest(image_id)`.
  - `py-image-analysis/app/models/schemas.py`: the `ReviewItem` fields.
  - `py-image-analysis/scripts/fill_corpus.py`: marks `corpus` after a success.
- Test: `tests/test_pipeline_record.py`, `tests/test_ingest_queue.py` (route parts),
  `tests/test_intake_challenge.py`, `tests/test_review_api.py`.

- [ ] **Step 1: Write the failing tests.** These are wiring tests that assert database
  rows; the door's model call uses the suite's existing stand-in.
  - `test_corpus_is_counted_outside_the_funnel`
  - `test_a_deferred_upload_becomes_an_intake_job_with_the_door_answered`
  - `test_a_challenge_becomes_a_verdict_job`
  - `test_approval_adds_a_stage_job`
  - `test_a_review_carries_its_verdict`: the rules, the reason and the comparison id.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the touched test files and the full suite. Expected: PASS, with no
  new failures.
- [ ] **Step 5: Commit.** `feat(queues): route uploads, challenges and approvals to jobs`, then push.

### Task 10: Queues API and the auto routes

**Files:**
- Create: `py-image-analysis/app/api/v1/endpoints/queues.py`, `py-image-analysis/tests/test_queues_api.py`
- Modify:
  - `py-image-analysis/app/api/v1/router.py`: register the router with prefix `/queues`;
  - `endpoints/auto.py`: `/status` is filled from `worker_status()` and
    `get_feeder().status()`. `/start` and `/stop` answer **409** naming the three switch keys.
    `/queue`, `/queue/drain` and `/queue/{image_id}/requeue` are removed.
  - `endpoints/intake.py`: list rows gain `verdict_ahead: Optional[int]` for challenged
    photos.
  - `schemas.py`

**Interfaces — Produces:**
- `GET /api/v1/queues` returns `{feeder: {...}, queues: {intake|verdict|stage: {switch:
  {enabled, source}, cap_inr, spent_today_inr, waiting, running, failed,
  oldest_queued_at, current}}}`.
- `GET /api/v1/queues/{step}/jobs?state=&limit=&offset=`
- `POST /api/v1/queues/jobs/{job_id}/requeue` returns **404** when the job is not failed.

- [ ] **Step 1: Write the failing tests.**
  - `test_queues_report_switch_depth_and_spend`
  - `test_failed_jobs_are_listed_and_requeued`
  - `test_start_and_stop_name_the_config_keys`
  - `test_a_challenged_photo_shows_how_many_are_ahead`
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: PASS, and the route tests in `tests/test_auto_watch.py` are
  updated for the removed routes.
- [ ] **Step 5: Commit.** `feat(queues): queue status and requeue routes`, then push.

### Task 11: Console

**Files:**
- Create: `react-image-analysis/src/modules/fraud/components/QueuesPanel.jsx`,
  `react-image-analysis/src/modules/fraud/lib/queues.js`, `react-image-analysis/src/modules/fraud/lib/queues.test.js`
- Modify:
  - `api.js`: add `getQueues`, `getQueueJobs` and `requeueJob`; remove `startWatcher`,
    `stopWatcher`, `getIngestQueue`, `drainIngestQueue` and `requeueIngestItem`.
  - `pages/PipelinePage.jsx`: render `QueuesPanel` above the funnel. The funnel's first
    bucket, "Waiting for intake", comes from the queues; "Corpus" is shown apart.
  - `components/WatcherLight.jsx`, `components/WatchControls.jsx`: read-only queue
    status, and a line "Switches are in config-manager: queueIntakeEnabled,
    queueVerdictEnabled, queueStageEnabled".
  - `pages/IntakeLogPage.jsx`: "Waiting for verdict, N ahead".
  - `pages/VerdictPage.jsx`: the review overlay shows the rules and the reason.

**Interfaces — Produces** (`lib/queues.js`):
- `queueTone(queue) -> "off" | "capped" | "busy" | "idle" | "failing" | "unreachable"`
- `ageText(isoLocal, now) -> string`, for example `"3 min"` or `"2 h 10 min"`.

- [ ] **Step 1: Write the failing vitest tests.**
  - `queueTone` returns `"unreachable"` when `switch.source === "unreachable"`, and
    `"failing"` when `failed > 0`.
  - `ageText("2026-10-15 09:00:00", "2026-10-15 11:10:00") === "2 h 10 min"`.
- [ ] **Step 2: Run** `npx vitest run src/modules/fraud/lib/queues.test.js`. Expected: FAIL.
- [ ] **Step 3: Implement** the helpers and components in the CRM-panel style already in
  use: slate, `rounded-2xl` bordered cards.
- [ ] **Step 4: Run.** The vitest tests pass and `npx vite build` succeeds. Take one
  screenshot of the Pipeline screen against the local API to check the layout.
- [ ] **Step 5: Commit.** `feat(console): queues panel and read-only queue status`, then push.

### Task 12: The requirement, live

**Files:**
- Create: `py-image-analysis/tests_live/test_requirement_live.py`

- [ ] **Step 1: Write the test** `test_intake_keeps_flowing_while_verdict_is_slow`, at
  ₹7–₹21:
  1. File 10 `fresh_visits` as intake jobs under `decoy_ids`.
  2. Run the three `QueueWorker`s in-process. Their switches are a fixed `QueueSwitches`
     subclass (all on). The verdict runner is wrapped to wait 20 s before each job.
  3. Assert that within 120 s all 10 intake jobs are `done` or held, while 3 or fewer
     verdict jobs are done. After each check, `spend.charge()` the new `cost_usd` of
     the decoy subjects' jobs, so the ₹40 cap holds mid-run.
  4. Release the wait. Assert that every verdict and stage job finishes, and that
     `spend.total_inr() <= 40`.
- [ ] **Step 2: Run.** `LIVE_TESTS=1 venv/Scripts/python.exe -m pytest tests_live/test_requirement_live.py -m live -q -s`.
  Expected: PASS, printing the spend.
- [ ] **Step 3: Commit.** `test(live): intake keeps flowing while verdict is slow`, then push.

### Task 13: Data move script

**Files:**
- Create: `py-image-analysis/scripts/migrate_step_queues.py`, `py-image-analysis/tests/test_migrate_step_queues.py`

**Interfaces — Produces:** `python scripts/migrate_step_queues.py [--apply]`. The dry run
is the default and prints the counts of each change.
- Waiting rows in `image_ingest_queue` become verdict jobs (subject from
  `meta.dh_id`, otherwise the link).
- `described` pipeline rows whose `image_urls.metadata_json` source is `fill_corpus`
  become `corpus`.
- `described` rows with a latest logged verdict that is neither `fraud` nor `suspected`
  become `cleared`.
- Everything else is left unchanged.

- [ ] **Step 1: Write the failing tests.** `test_dry_run_changes_nothing`,
  `test_apply_moves_waiting_rows_to_verdict_jobs` and
  `test_apply_relabels_backfill_and_clean_watcher_rows`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit.** `feat(queues): script to move existing work into jobs`, then push.

### Task 14: Rollout, stage check, retire the watcher

- [ ] **Step 1: Soumya adds the five keys in config-manager,** with all switches `false`.
- [ ] **Step 1b: Drop the test schema** once the suite is no longer needed against it:
  `DROP SCHEMA uzi_test CASCADE;` as `uzi_app`, after Soumya confirms.
- [ ] **Step 2: Dry run on stage.** `venv/Scripts/python.exe scripts/migrate_step_queues.py`.
  Show the counts to Soumya, then run it again with `--apply`.
- [ ] **Step 3: Soumya deploys `dev`.** Check that `GET /api/v1/queues` reports every
  switch off and the feeder current.
- [ ] **Step 4: Switch on in order.** Soumya turns on stage, then verdict, then intake.
- [ ] **Step 5: Stage check** (about ₹2):
  1. With verdict switched **off**, file 3 decoys and 1 direct upload, and challenge one
     refusal.
  2. Confirm intake finishes all of them.
  3. Switch verdict on and confirm the jobs drain in arrival order.
  4. Approve one and confirm its floor reading appears within a minute.
- [ ] **Step 6: Remove the dead code.** Delete the watcher's inline path
  (`AutoWatcher._loop`, `_handle`, `_process`) and `IngestQueueWorker` with their tests.
  Keep `auto_watcher_runs` as history. Run the full suite; expect no new failures.
- [ ] **Step 7: Commit.** `refactor(queues): remove the watcher's inline processing`, then push.
- [ ] **Step 8: Update the docs and memory.** In `docs/verdict_rules.md` and the README,
  describe how the queues run and how they are switched.
