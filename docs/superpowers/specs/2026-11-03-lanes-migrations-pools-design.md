# Queue lanes, numbered migrations, one pool — design

Soumya Sarkar · 2026-11-03

Three changes Soumya chose on 2026-11-03 after the architecture leftovers. Item 11 (a per-visit
pipeline key) is dropped: CRM links are never shared between visits (0 of 364,894 since
1 April), and the same bytes appear on two visits for 5 of 1,662 queued images, all of them
decoys or deliberate re-filings. That is the fraud case, which the verdict's candidate
filter already judges per filing.

## 1. Queue lanes: intake 2, verdict 3, stage 1

**Why.** Measured on stage (14 days):

| | per photo | photos/day | 1 lane busy |
|---|---|---|---|
| intake | 7 s (p90 8 s) | ~2,300 | ~4.5 h |
| verdict | 34 s (p90 39 s) | ~1,650 (73% pass intake) | ~15.7 h |
| stage | ~0 s | — | — |

About 95% of photos arrive within roughly 10 hours, with a peak of ~230 an hour. One verdict lane falls behind by
~1.6 h for every peak hour and cannot finish a day in the 12-hour window. Three verdict lanes
clear a peak hour in ~0.55 h; two intake lanes leave room for Gemini slow spells.

**Goals.**
- Lanes are counted per step: `queue_lanes_intake=2`, `queue_lanes_verdict=3` and `queue_lanes_stage=1` in `Settings`. They are also read from config-manager, so they can be tuned without a deploy.
- Every lane is still strictly one photo at a time.

**Non-goals.** No change to the batch paths (`/main/ingest`, the fill), the caps' values, or the
judge.

**Anti-goal.** Two photos of the **same IHB**, or filed by the **same field employee**, must never
be checked at the same moment. Each would miss the other as a candidate (the account's own visits
and the `same_user` bucket), and that miss is exactly the reuse this service exists to catch.
Soumya, 2026-11-03: "we are also going to make the exception for user, not only dealer".

**How (decided):**
- **Claim.** A lane claims the oldest ready job of its step whose `dealer_id` and whose `post_user` each have no `running` job in that step. Claims are serialised per step with `pg_advisory_xact_lock(hashtext('claim:' || step))`, so two lanes cannot both see "nothing running" for one IHB.
  - This works across processes too, which covers the deploy overlap.
  - A blank `dealer_id` or `post_user` does not count as a shared value.
  - Approaches considered: fixed partitions by IHB hash (which cannot also partition by employee), which can leave a lane idle while another lane has a queue; and a single dispatcher feeding the lanes, which adds a new component. Rejected for those reasons.
- **Lanes are asyncio tasks** inside the one process that holds the queue lease. They share the step's switch, cap and back-off. `QueueWorker` gains a `lanes` count; drain and hand-back stop every lane.
- **Daily cap.** It is checked before each claim, as today. Lanes can overshoot it by at most one photo each, which is ≤ ₹2 × lanes. That overshoot is stated on the Queues screen.
- **App's out-of-turn call.** `POST /intake/visit/{dh_id}` still runs its own job beside the lanes. At most 3 intakes then run at once.
- **Connections.** `record_db_pool_size` goes from 5 to 10, so six lanes and the screens do not queue on the pool. That stays well under the shared Postgres limit of 100.
- **Container.** It stays at 1 CPU / 1 GB. The lanes mostly wait on Gemini, and the only CPU work is pHash and ORB in verdict.
  - Raise it to 2 CPU only if verdict p50 rises above 45 s in the first stage run.
  - The `--timeout-graceful-shutdown 5` budget is unchanged. The drain waits for all lanes together, not one after another.

**Left to the builder:** the lane task names and log lines; the screen copy for the per-lane rows.

## 2. Numbered migrations at startup

**Why.**
- Tables are created and altered on first use, from 43 `ensure_table` sites and 26 `ALTER TABLE`s across modules.
- A table's shape therefore depends on which code ran first.
- An older deploy overlapping a newer one can re-key a table mid-request (the 26 October `image_reviews` incident).
- There is no one place to review a schema change.

**How (decided):**
- **Files.** `py-image-analysis/migrations/record/NNNN_name.sql`, plus `.py` for data moves.
  - `migrations/stage/` exists only if the stage DB is a different database from the record DB. Today it falls back to the record DB.
- **Runner.** `app/core/migrations.py` keeps a table `schema_migrations(version, name, checksum, applied_at)`.
  - At API start it takes `pg_advisory_lock`, then applies pending steps, each in its own transaction, before the queues start.
  - A checksum mismatch on an applied step refuses to start.
- **`0001_baseline`** is today's schema exactly: every `CREATE TABLE IF NOT EXISTS`, `CREATE INDEX IF NOT EXISTS` and `ADD COLUMN IF NOT EXISTS`, including the `(image_id, subject)` key moves.
  - It is written so that on the existing stage DB it changes nothing and only records version 1.
  - A test proves this by applying it to a schema built by today's code and diffing `information_schema`.
- **The per-module `ensure_table` / `_ensure_columns` / `ensure_subject_key` calls are deleted.** The modules' `CREATE_TABLE_SQL` constants go too, and `tests/test_record_db.py` compares migrations instead.
- **Tests.** The suite's schema bootstrap (`conftest`) runs the same runner on `uzi_test`.
- **Effect on stage.** The first deploy after this writes one row to `schema_migrations` and nothing else. That deploy is Soumya's call, as always.

## 3. One pool module

**Why.** `record_db`, `stage_db` and `visit_db` each carry their own copy of the same LIFO pool: a semaphore, discard-on-error, idle and age limits. Fixes land in one copy and not the others; the 2026-10-31 pool test reads private `_pool` state.

**How (decided):**
- **New `app/core/db_pool.py`:** `ConnectionPool(open, size, *, max_idle_s, max_age_s, is_alive)` with `borrow()` as a context manager, plus `close()`.
- **Behaviour** is identical to today's record pool: LIFO; a connection that raised is discarded and frees its slot; a borrow over capacity raises the store's own "every connection is in use" error after the same wait.
- **The three stores use it.** Their public methods and error types are unchanged.
- **Sizes stay in `Settings`:** record 10 (raised for the lanes), stage `record_db_pool_size` as today, CRM `visit_db_pool_size=4`.
- **No `psycopg_pool`.** It would cover only two of the three stores, and pymysql has no equivalent.

**Approved** by Soumya on 2026-11-03, with the same-employee rule added.

## Order

1. Pools, because lanes depend on the record pool size.
2. Migrations.
3. Lanes, after the leftovers task L1 lands, since both edit `job_store.py` and `queue_worker.py`.
