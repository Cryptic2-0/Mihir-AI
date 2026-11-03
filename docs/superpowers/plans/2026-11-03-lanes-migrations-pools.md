# Queue Lanes, Numbered Migrations, One Pool Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run the step queues in lanes (intake 2, verdict 3, stage 1) without ever checking two photos of one IHB or one employee at once; apply schema changes from numbered migrations at startup; share one connection-pool implementation across the three databases.

**Architecture:** Task P extracts the LIFO pool the three stores each copy into `app/core/db_pool.py`. Task N (lanes) changes only the claim and the worker. Both run in parallel, on disjoint files. Task M (migrations) touches every module that creates a table, so it runs last, on top of both.

**Tech Stack:** Python 3.14 / FastAPI / psycopg 3 / pymysql / pytest (asyncio_mode=auto).

**Spec:** `docs/superpowers/specs/2026-11-03-lanes-migrations-pools-design.md` (approved 2026-11-03, with the same-employee rule).

## Global Constraints

- Each task works in its own worktree and branch, commits there, and does not push. The controller rebases, fast-forwards `dev` and pushes.
  - P: `.superpowers/wt/c`, branch `b4/pool`, schema `uzi_b4p_test`.
  - N: `.superpowers/wt/a`, branch `b4/lanes`, schema `uzi_b4n_test`. It starts after L1 (`b3/queues`) is on dev.
  - M: `.superpowers/wt/d`, branch `b4/migrations`, schema `uzi_b4m_test`. It starts after P and N are on dev.
- Settings defaults live only in `app/config.py` `Settings`. `tests/test_settings_single_source.py` must stay green.
- Within a lane, one photo at a time. No `asyncio.gather` over photos.
- Tests never touch the live stage DB; the suite's guards stay. No Gemini calls, no Docker, no prompt edits.
- One-line commits of 72 characters or fewer, with no AI attribution. Never `git add -A`, never `git stash`. Never touch `VerdictRulesPanel.jsx`, `.gitignore` or `exports/`.
- Common worker rules: `.superpowers/sdd/2026-11-03-architecture-leftovers/dispatch-common.md`. Same contract; the worktrees and schemas are as above.

## Review Focus

1. **N. One IHB or one employee, two lanes.** Three waiting jobs share one `dealer_id`, or one `post_user`, and three lanes claim at the same instant. Exactly one may run; the others wait, while a job of an unrelated IHB and employee is claimed.
2. **N. Deploy with lanes.** On SIGTERM, every lane's job is handed back within the drain budget. The drain runs in parallel, not one lane after another.
3. **M. First start on the existing stage schema.** `0001` changes no column, index or key. It writes only the version row, and the next start applies nothing.
4. **M. Two processes start together.** Exactly one applies the migrations. The other waits on the lock, then finds nothing pending.
5. **P. A connection that raised mid-borrow.** It is closed and its slot freed. A pool of size N never lends more than N at once, for each of the three stores.

---

### Task P: One pool module

**Owns:** create `app/core/db_pool.py`, `tests/test_db_pool.py`; modify the pool parts of `app/core/record_db.py`, `app/core/stage_db.py` and `app/core/visit_db.py`, and the tests that read their private `_pool`.

**Interfaces — Produces:**
`ConnectionPool(open: Callable[[], Any], size: int, *, max_idle_s: float, max_age_s: Optional[float], is_alive: Callable[[Any], bool], exhausted: Callable[[], Exception], wait_s: float)`, with:
- `borrow()`, a context manager that yields a connection and discards it if the body raised;
- `close()`;
- the read-only properties `size` and `idle`.

Its behaviour copies `RecordDatabase` today:
- LIFO reuse;
- a semaphore of `size` permits, freed by release and by discard alike;
- an idle connection older than `max_idle_s` is liveness-probed with `is_alive` before reuse;
- `max_age_s`, when set, retires a connection by age, as `visit_db` does;
- after `wait_s` with no permit, it raises `exhausted()`.

- [ ] **Step 1: Write `tests/test_db_pool.py` with a fake opener** (no database). Tests:
  - `test_lends_most_recent_first`
  - `test_never_lends_more_than_size`: a thread holds `size` connections, and the next borrow raises `exhausted()` after `wait_s`.
  - `test_a_connection_that_raised_is_closed_and_frees_its_slot`
  - `test_an_idle_connection_is_probed_and_replaced_when_dead`
  - `test_max_age_retires_an_old_connection`
  - `test_close_closes_idle_only`

  Run them and see the ImportError.
- [ ] **Step 2: Implement `db_pool.py`.** Run Step 1's tests and see them pass.
- [ ] **Step 3: Make `RecordDatabase`, `StageDatabase` and `VisitDatabase` hold a `ConnectionPool`.**
  - Their public methods, error types and messages ("Every connection is in use", and so on) are unchanged.
  - Their own `_borrow`/`_release`/`_discard` and `queue.LifoQueue` code is deleted.
  - Each passes its existing timeouts and probe.
- [ ] **Step 4: Run the pool and store tests, then the full suite.** Any test that read `_pool` now asserts through the pool's `idle`/`size`.
- [ ] **Step 5: Commit** `refactor(db): one connection pool for record, stage and CRM`.

### Task N: Queue lanes

**Owns:**
- `app/core/job_store.py` (the claim only);
- `app/core/queue_worker.py`;
- `app/config.py` (three new fields and the pool size);
- `app/core/config_manager.py` (three keys);
- `app/api/v1/endpoints/queues.py` and the queue status code it reads (the per-lane rows);
- `tests/test_job_store.py`, `tests/test_queue_worker.py`.

**Interfaces:**
- **Produces** `Settings.queue_lanes_intake: int = 2`, `queue_lanes_verdict: int = 3` and `queue_lanes_stage: int = 1`. They are read from config-manager keys `queueLanesIntake`, `queueLanesVerdict` and `queueLanesStage`. A value below 1 is treated as 1.
- **Produces** `record_db_pool_size: int = 10` (was 5), with a why-comment.
- **Produces** `JobStore.claim(step)`, unchanged in signature.
  - Claiming now runs in one transaction: `SELECT pg_advisory_xact_lock(hashtext('claim:' || %s))`, then the claim UPDATE.
  - The claim's subquery adds `AND NOT EXISTS (SELECT 1 FROM pipeline_jobs r WHERE r.step = j.step AND r.state = 'running' AND ((j.dealer_id <> '' AND r.dealer_id = j.dealer_id) OR (j.post_user <> '' AND r.post_user = j.post_user)))`.
  - It keeps `ORDER BY job_id` and `FOR UPDATE SKIP LOCKED`.
- **Consumes** L1's fenced `finish`/`fail`/`release`/`remember(..., started_at=)` unchanged.

- [ ] **Step 1: Store tests (record DB, RED).**
  - `test_a_running_ihb_holds_back_its_next_photo`
  - `test_a_running_employee_holds_back_their_next_photo`
  - `test_blank_ihb_and_employee_are_not_shared`
  - `test_another_ihb_is_claimed_past_a_held_one`
  - `test_concurrent_claims_never_pair_one_ihb`: three threads claim at once over three same-IHB jobs plus one other; exactly two jobs end up `running`, and they belong to different IHBs.
- [ ] **Step 2: Implement the claim.** Step 1 goes GREEN. `claim_job` (the app's out-of-turn call) is unchanged.
- [ ] **Step 3: Worker tests (RED).**
  - `test_a_step_starts_its_lanes`: the intake step with lanes=2 runs two photos at once, and each lane runs one at a time.
  - `test_stop_hands_back_every_lane_within_the_drain`: three verdict lanes each hold a job, and stop hands back all three within `DRAIN_S`. The drain runs in parallel.
  - `test_the_switch_and_cap_stop_every_lane`
  - `test_lanes_below_one_mean_one`
- [ ] **Step 4: Implement.**
  - `QueueWorker` gains `lanes: int`, and runs that many asyncio tasks over the existing tick.
  - Each lane tracks its own current job for hand-back.
  - `start_workers` reads the three fields.
  - The queues status shows the lanes per step and the job each lane holds.
- [ ] **Step 5: Run the queue tests, then the full suite.** Commit `feat(queues): lanes per step; never one IHB or employee twice`.

### Task M: Numbered migrations at startup

**Owns:**
- create `py-image-analysis/migrations/record/0001_baseline.sql`, `app/core/migrations.py`, `tests/test_migrations.py`;
- remove the table-creation calls (`ensure_table`, `_ensure_columns`, `ensure_subject_key`, `CREATE_TABLE_SQL` users) from every module under `app/`;
- `app/main.py` (lifespan), `tests/conftest.py` (bootstrap), `tests/test_record_db.py`.

**Interfaces:**
- **Produces** `migrations.apply(db, folder) -> List[str]`, which returns the versions it applied.
  - It takes `pg_advisory_lock(hashtext('uzi-migrations'))`.
  - It creates `schema_migrations(version TEXT PRIMARY KEY, name TEXT, checksum CHAR(64), applied_at TIMESTAMP)`.
  - It applies each pending `NNNN_*.sql` file, or `NNNN_*.py` with `def up(cursor)`, in its own transaction, in order.
  - It raises `MigrationError` when an applied version's checksum differs.
- **Produces** the API lifespan, which calls `apply` on the record DB before `background.start`. A failure stops start-up with the error logged.

- [ ] **Step 1: Snapshot today's schema, then write the baseline-equivalence test (RED).**
  - Before deleting anything, add `scripts/schema_snapshot.py`. It builds a fresh test schema by calling every store's `db` property and every other ensure path as today's code does, then writes its columns (name, type, nullability, default), indexes (`pg_indexes.indexdef`) and primary keys to `tests/fixtures/schema_before_migrations.json`. Commit the JSON.
  - `test_baseline_matches_the_schema_the_code_built`: build a schema with `apply(0001)`, then diff it against the JSON. They must be equal.
  - Tables the stage store creates (floor readings) are in `0001` too. Today the stage DB falls back to the record DB, so `apply` runs once per distinct database.
- [ ] **Step 2: Write `0001_baseline.sql`.** It is every table, index and column-add as `IF NOT EXISTS`, plus the `(image_id, subject)` keys, so it is a no-op on a schema at today's shape.
  - `test_baseline_on_an_existing_schema_changes_nothing`: build a schema the old way (via the snapshot script's builder, kept in `scripts/` for this test), apply `0001`, check the diff is empty, check one version row exists, then apply again and check nothing is applied.
  - The controller also compares `0001` read-only against the live stage schema's `information_schema` before merging. Live tables have been through older ALTERs that the code no longer runs.
- [ ] **Step 3: Runner tests (RED, then implement).**
  - `test_pending_steps_apply_in_order`
  - `test_a_failed_step_rolls_back_and_stops`
  - `test_checksum_mismatch_refuses`
  - `test_two_processes_apply_once`: two threads, each with its own connection.
- [ ] **Step 4: Delete the per-module table creation.**
  - Every store assumes its tables exist.
  - `conftest` bootstraps `uzi_test` (and each task schema) with `apply`.
  - `tests/test_record_db.py` compares against the migration, not the deleted constants.
  - A grep for `ensure_table(`, `_ensure_columns`, `ensure_subject_key` and `CREATE TABLE` under `app/` must return only `migrations.py`.
- [ ] **Step 5: Run the migration tests, then the full suite.** Commit `feat(db): numbered migrations at startup; tables made in one place`.
