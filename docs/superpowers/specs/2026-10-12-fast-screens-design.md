# Fast screens: our screens read only our own database

Date: 2026-10-12 · Author: Soumya Sarkar · Status: approved in conversation

## Why

The CRM panel (`buildyn-crm`) shows data almost instantly. Our screens take seconds to load, and sometimes tens of seconds. The causes are on our side:

- **A new MySQL connection for every CRM query.** The TCP connect alone measured 151 ms on 2026-10-12, and a single screen opens 4–9 of these connections.
- **Live CRM lookups on every page load:** dealer names, states and districts, employee names, and project names.
- **Heavy scans on the CRM.** A dealer-name search scans 566,934 rows (37 s). The stage-detection catch-up can trigger a ~4 s unindexed scan of `dealerhistory`.
- **Uncached aggregates.** About 9 whole-table COUNT and GROUP BY queries run on every Verdict page or filter change.
- **A blocking waterfall in the browser:** 250 ms, then `/stats`, then `/health?deep`, then another 250 ms, then the list, then `/names`.
- **Photo bytes read by the Decoy list,** every 4 s.

The CRM is fast for four reasons:

- small single-table pages;
- pooled connections;
- Redis caching;
- the screens read only its own tables.

## Goal and success criteria

- Each list screen shows data in **under 1 s** when warm. The list screens are Verdict, Turned away, Pipeline, Stage detection and Decoy.
- **No CRM query runs** when any of those screens opens. A per-request query counter in the log proves it.
- Timings are measured before and after each step by `scripts/time_screens.py`.

## Constraints

- Change only this repo (py-image-analysis and react-image-analysis). Never touch `buildyn-repos/*` or another repo's services.
- Use the services this repo already uses:
  - the stage record Postgres, `db.prv.stage.buildyn.com:5432`;
  - the CRM MySQL, read-only.
- **Cache:** a local Redis in Docker (`redis:7-alpine`, container `py-image-analysis-redis`, localhost:6379). It moves to the stage Redis later by changing `REDIS_URL` only.
- Nothing is pushed or deployed. Soumya chooses where it goes.
- The API stays one process with one worker. The watcher and the ingest queue are singletons.

## Design

### 1. CRM lookup tables in our Postgres

| Table | Key | Columns | Filled from (indexed CRM lookups) |
|---|---|---|---|
| `crm_dealers` | `dealer_id` | name, code, account type id and title, dealer type, state id and name, district, the place line (area · city · pin), registered lat/lng, `refreshed_at` | `VisitDatabase.dealer_profiles` |
| `crm_users` | `emp_id` | name, `refreshed_at` | `VisitDatabase.user_names` |
| `crm_projects` | `project_id` | name, dealer_id, site fields, `refreshed_at` | `project_names`, `project_sites` |

A new module, `app/core/crm_directory.py`, owns these tables.

**Reads (Postgres only):**
- `dealers(ids)`, `users(ids)`, `projects(ids)`
- `dealer_names(ids)`, `places(ids)`, `states_of(ids)`
- `search_dealers(q)`, `search_users(q)`

**Writes:**
- `remember(dealer_ids, user_ids, project_ids)` fetches only the IDs not already present, in one batched CRM query per kind, then upserts them.
- `refresh_all()` re-reads every row in batches of 500.

**An ID not yet in the tables** reads as missing: the screen shows the bare number, and the ID is queued for `remember`.

**When the tables are filled:**
- **At ingest.** After a photo's records are saved, its dealer, user and project IDs go to a background queue that calls `remember`. A screen never waits for this.
- **Daily.** `refresh_all()` runs at 03:00 IST inside the API process.
- **Backfill.** `scripts/backfill_crm_directory.py` covers every ID already in our record tables. It also runs before the refill.

**Screens switch to the directory:**
- `dealer_search.names_for`, `places_for`, `states_present` and `dealers_in_states`.
- History `/names`, covering users, projects and the projects of dealers.
- Pipeline and Review names.
- The Verdict and Intake state dropdowns and dealer filter.

**Search:**
- Dealer and user search boxes query the directory with `ILIKE`.
- History keeps the old CRM search behind an explicit `scope=crm` parameter, used by a "Search the whole CRM" button.
- History's visit lists stay on the CRM. They use queries filtered by subject ID.

### 2. Server request path

**MySQL pool.**
- `VisitDatabase` borrows from a LIFO pool, `VISIT_DB_POOL_SIZE` (default 4).
- A connection idle for 30 s or more is `ping(reconnect=True)`'d on borrow. A connection that is broken or older than `VISIT_DB_POOL_MAX_AGE_S` (default 600) is replaced.
- Every query borrows and returns. The watcher never holds a connection across Gemini calls.

**Redis cache.**
- `app/core/cache.py` provides `cached(key, ttl, fn)`, `invalidate(prefix)` and `available()`.
- It uses `redis` (redis-py) at `REDIS_URL` (default `redis://localhost:6379/0`), with key prefix `pia:`.
- If Redis is down or `REDIS_URL` is empty, it falls through to calling `fn`, and a screen never fails because of the cache. Invalidation uses SCAN on `pia:<prefix>*`.
- Values are JSON.

**What is cached:**
- the Verdict, Intake and Pipeline counts and mixes;
- the state dropdowns and recent dealers;
- `/stats`;
- the stage ladder.

The default TTL is 60 s (`CACHE_TTL_S`).

**Invalidation on write:**
- `save_comparison` and approvals invalidate `compare:`;
- intake writes and challenges invalidate `intake:`;
- pipeline transitions invalidate `pipeline:`;
- decoy writes invalidate `decoy:`;
- ladder publish and activate invalidate `ladder:`;
- every write also invalidates `stats:`.

**Heavy work out of GETs.**
- **Stage-detection catch-up:** `floor_stage_source.reconcile` runs in a background task every 10 min and after each watcher upload. `GET /progress/floor-readings` only reads.
- **Decoy list and workflow decoy lookup:** select named columns and never `photo`.
- **`/progress/stages`:** the ladder read runs in the threadpool.
- **Record DB `SELECT 1` probe:** only on connections idle for 30 s or more.
- **New indexes:** `image_comparisons (left_image_id)` and `(left_url)`.

**Background tasks.** A small scheduler is started and stopped in `lifespan`, next to the watcher shutdown. It runs:
- the directory refresh, daily at 03:00 IST;
- the directory fill queue, continuously;
- the stage-detection catch-up, every 10 min.

### 3. Frontend (react-image-analysis only)

- **Module start:**
  - `FraudModule` renders pages at once;
  - `/stats` and `/health` run in parallel;
  - an unreachable API shows a non-blocking banner.
- **First fetch:** the 250 ms delay before each page's first fetch is removed. Typed filters keep their debounce.
- **Names:** lists that now carry names from the server skip the `/history/names` follow-up.
- **Watcher status:** one shared poller for `/auto/status` replaces three.
- **History:** search uses the directory, with a "Search the whole CRM" button.
- **Out of scope:** image thumbnails and browser data caching.

### 4. Testing and rollout

- **Unit tests** use the suite's fakes: cache fallthrough and invalidation, pool reuse and replacement, `remember` and `refresh_all`, and the endpoints reading names locally.
- **Record-backed tests** run against a recreated `uzi_image_analysis_test` on the stage Postgres.
- **Timings:** `scripts/time_screens.py` records a baseline first, then runs after each step.
- **Order:** one commit per step:
  1. pool
  2. cache
  3. directory, backfill and screens
  4. background tasks and GET cleanups
  5. frontend
- **Schema:** created at startup (`CREATE … IF NOT EXISTS`) and added to `scripts/postgres_init.sql`.
- **Refill, last:** directory backfill (free), then price the refill (about $0.0082 an upload). It runs only after Soumya approves the number.
