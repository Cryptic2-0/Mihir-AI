# Step queues: intake, verdict and stage run independently

Design approved by Soumya Sarkar on 2026-10-15, section by section. Built on `dev` at
`0840605`, which is what stage runs. The workflow it changes is drawn at
https://claude.ai/artifact/QgdMVz6apqEBeAYxbL4hnX (boxes 1–30, broken points A–G).

## The problem

With the auto watcher on, photos arrive continuously. Some are held at the front door,
some pass, and the verdict step works on the ones that pass. Today a slow step stops
every step behind it:

- The watcher takes one CRM visit and carries it through the door, the description,
  the comparison, the building check and the judge before it reads the next visit
  (`for visit in rows: await self._handle(visit)`). On stage that took a median of 25 s
  a visit and up to 106 s (79 runs). While one verdict is being reached, the next photo
  has not reached the front door.
- The queue worker (direct uploads and challenges) runs only while the watcher is on.
  On stage it is off, so a queued photo is never checked (broken point A).
- The one queue is first-in-first-out with no lines of its own (B).
- Direct uploads are queued before they are described, and the worker no longer
  describes, so their check runs without the photo's own vector or answers (C).
- `described` holds three different things: photos waiting for the door, the watcher's
  clean photos, and 2,715 backfill photos (D).
- A head-office review does not carry its verdict (E).
- Stage detection waits for a 10-minute loop (F).
- The watcher's position in the CRM feed lives only in memory and starts "from now",
  so visits filed while it is off or restarting are skipped.

Measured on stage on 2026-10-15 (₹0.84): a direct upload answered in 4.2 s and then sat
in the queue until drained by hand; its check took 9.2 s and ran blind. A challenge
took 57 ms, its check 53.4 s, head-office approval 1.3 s, and its floor-stage reading
waited for the loop.

## Goal

One queue per step, each with its own worker, so a backlog or a slowdown at one step
never stops the others. Success: with the verdict step slow or switched off, intake
keeps finishing photos, and stage readings keep being made for photos already cleared.

## Decisions (confirmed by Soumya)

| Question | Decision |
|---|---|
| Queues | One per step: **intake**, **verdict**, **stage** |
| Switching | **A switch per queue**, kept in **config-manager** (the global config), not in the console |
| Order inside a queue | **Strictly arrival order**; challenges do not jump the line |
| Code base | The deployed code. The 2026-10-14 "fraud hardening" changes are parked on the local branch `wip/fraud-hardening` (`76ff104`, unreviewed); their sound ideas are folded in here |
| Infrastructure | **Postgres job table, workers inside the API process.** No Celery, no Redis queue. Written so the workers can move to a separate service later by configuration |
| Tests | Queue mechanics on the real stage database (free); worker outcomes and the end-to-end requirement on **real CRM photos with real Gemini** |

## 1. Architecture

```
 CRM visits ──▶ Feeder ─────────────────────────────────────────────┐
 Test decoys ─▶ Feeder                                              │
 Direct upload (door already answered in the request) ──────────────┤
                                                                    ▼
 INTAKE queue ── worker: local check → describe → front door
        refused → Held (Turned away) ── challenge ──┐
        passed ─────────────────────────────────────┤
                                                    ▼
 VERDICT queue ─ worker: look nearby → pick photos → copy checks → building → judge → rules
        flagged or challenged → Head office review ── approve ──┐    reject → Closed
        clean ──────────────────────────────────────────────────┤
                                                                ▼
 STAGE queue ─── worker: floor-stage reading → Staged
```

- **Job table** `pipeline_jobs`: one row per job. A job belongs to one step and moves
  through `waiting → running → done`, or `failed` after its last attempt.
- **Three workers**, one per step, each an asyncio task in the API process. Each works
  on one photo at a time, so at most three photos are in progress at once, one per step.
  A worker takes the oldest ready job at its step and, when it finishes, adds the photo
  to the next step's queue.
- **Feeder** replaces the watcher's inline processing. It only adds jobs.
- **Switches and daily caps** live in config-manager and are read live.
- **`image_pipeline`** stays the record of where each photo is. The jobs are the work
  lists behind it.

### Job table

`pipeline_jobs`, created by the app with `CREATE TABLE IF NOT EXISTS` and mirrored in
`scripts/postgres_init.sql`, following the record tables' conventions (timestamps as
local strings at one-second resolution):

| Column | Meaning |
|---|---|
| `job_id` BIGSERIAL PK | Insertion order. **This is arrival order.** A retried job keeps its id, so it keeps its place |
| `step` | `intake`, `verdict` or `stage` |
| `subject` | The photo's `image_id` once known, otherwise its link. One pending job per (`step`, `subject`) |
| `image_id`, `dh_id`, `source_url`, `dealer_id`, `post_user` | Who and what. `image_id` is empty for an intake job until the photo is read |
| `meta` | JSON: visit date, position, decoy id, `door_answered`, `released_by` |
| `state` | `waiting`, `running`, `done`, `failed` |
| `attempts`, `not_before` | Retry count and the earliest time a retry may run |
| `queued_at`, `started_at`, `finished_at` | Timestamps |
| `last_error`, `cost_usd` | Why the last attempt failed; what the job spent |

- A partial unique index on (`step`, `subject`) where `state IN ('waiting','running')`
  makes adding the same photo to a pending step a no-op.
- Claim: `WHERE step = $1 AND state = 'waiting' AND (not_before IS NULL OR not_before <= now)
  ORDER BY job_id LIMIT 1 FOR UPDATE SKIP LOCKED`.
- Done jobs older than 30 days are deleted by the existing background loop. At about
  700 photos a day this keeps the table near 60,000 rows.

### Feeder

- Uses **the watcher's own CRM query** (`VisitDatabase.new_since`: new visits carrying a
  photo link, by `dh_id`), with the same account-type filter. The visit index is not
  used, because it only holds visits that have a map position.
- For decoys it reads the decoy table the same way, by decoy id.
- Keeps its position per source (`crm`, `decoy`) in a small table `pipeline_feed`
  (`source` PK, `position`, `updated_at`). The position advances only after the job is
  written. The first run starts "from now"; every later run resumes from the stored
  position, so nothing is skipped across deploys or while intake is switched off.
- Runs whenever the service runs, whatever the switches say. It costs nothing (a CRM
  read, no Gemini) and keeps the backlog visible. It keeps the watcher's settings:
  every `AUTO_WATCHER_POLL_INTERVAL_S` (5 s), `AUTO_WATCHER_BATCH` (10) visits per read,
  going straight round while a read comes back full. The account filter is
  `ACCOUNT_TYPE_ID` (10, IHB owner). So the CRM load does not change.

### Switches and caps (config-manager)

New keys under `py-image-analysis.v1`:

| Key | Meaning | When unset |
|---|---|---|
| `queueIntakeEnabled`, `queueVerdictEnabled`, `queueStageEnabled` | `true` / `false` | **off** |
| `queueIntakeDailyCapInr` | Daily spend cap for intake | ₹400 (about 1.5× today's volume) |
| `queueVerdictDailyCapInr` | Daily spend cap for verdict | ₹1,000 |

- The stage step makes no Gemini call (the floor reading is arithmetic over answers the
  photo already has), so it has no cap.
- Each worker re-reads its own keys about every 30 seconds through a live reader built
  on `config_manager.KvStore` (same three-scope lookup, stale value kept when
  config-manager cannot be reached). Today config-manager is read only at startup.
- A switch turned off takes effect after the current photo; turned on, within the
  interval. A switch stays as set across deploys and restarts.
- Rows are added to `setup/db_scripts/global_config.sql` with blank values, as for the
  other keys.

## 2. Data flow

| Event | Job created | Arrival order set by |
|---|---|---|
| A visit is filed in the CRM, or a test decoy | intake, by the feeder | the order the feeder reads them (`dh_id`) |
| A direct upload, `POST /main/ingest` | intake, with `door_answered` | when it arrived |
| Intake passes the photo | verdict | when intake finished |
| A field user challenges a refusal | verdict, `released_by: challenge` | when the challenge was made |
| The verdict is clean, or head office approves | stage | when it cleared |

**Intake worker.**
1. The free local check.
2. Describe: upright, the 59 answers, the vector and the print.
3. The front door, unless the job says it was already answered.

A photo the backfill already stored reuses its vector and print and only gets what is
missing. Refused: pipeline `held`, job done. Passed: verdict job. Direct uploads now get
described here, which fixes C.

**Verdict worker.** The watcher's full check, in this order:
1. Look nearby, the 300 m circle with its own embed allowance.
2. Pick the photos to compare, reading up to 5 unread candidates.
3. The copy checks.
4. The building check.
5. The judge and the verdict rules.

It is the one copy of that sequence; `ingest_worker.check_fraud` and the watcher's
`_process` are folded into it. Flagged or challenged: pipeline `in_review` and a review
opened. Clean: pipeline `cleared` and a stage job.

**Head office.** Approve: `cleared` and a stage job. Reject: `closed`. People's decisions
are not queued.

**Stage worker.** The floor-stage reading, then `staged`. The 10-minute loop stays only
as an hourly safety net that adds any missing stage job. This fixes F.

**Backfill** (`scripts/fill_corpus.py`) writes to the corpus only, with pipeline state
`corpus`. It creates no jobs. This fixes D for backfill photos.

## 3. Failures, retries, caps

**Two kinds of outcome.** This is the lesson of the parked hardening branch, without
its mistakes.

| What happened | Examples | Result |
|---|---|---|
| The work could not be done | Gemini error or timeout, a database read failed, the photo itself could not be downloaded, the candidate search raised | Two retries, after 1 and 5 minutes; the third failure is final: the job is `failed`, shown with its last error, and a person can re-queue it |
| The work was done; the evidence is thin | No photos nearby, the dealer has no indexed visits, the judge declined an unusable photo, the building check said `unsure`, one earlier photo was missing, OpenCV not installed | Done; the gap is written on the verdict; never retried |

- A missing OpenCV install is reported once at startup, not as a failure on every photo.
- A rate limit (429) waits for the time Gemini asks for and does not use an attempt.
- Retries keep arrival order: a job waiting for `not_before` is skipped, not moved, so
  the worker takes the oldest ready job. A stuck job never blocks the line.
- A job left `running` for 15 minutes (a deploy or a crash) returns to `waiting` and
  counts one attempt. Re-running a step is safe:
  - describing reuses what is stored;
  - a review opens once per photo;
  - comparison rows are replaced, not duplicated;
  - the verdict log gains one row per completed run.
- Daily caps reset at midnight IST. A queue that reaches its cap pauses itself and shows
  "paused: daily cap"; its jobs wait and the other queues carry on. The ₹2 per-upload
  ceiling stays.

## 4. Screens and API

**Pipeline states.**
- New: `queued_intake` and `corpus`.
- `queued_fraud` is shown as "waiting for verdict".
- `described` is only passed through.
- The resting states are: `queued_intake`, `rejected_local`, `held`, `released`,
  `queued_fraud`, `in_review`, `cleared`, `closed`, `staged`, `corpus`.
- `corpus` is counted apart from the funnel.
- A failed job shows on its photo's row with the step and last error.

**Queues panel** at the top of the Pipeline screen, one row per queue:
- the switch, read from config-manager;
- waiting count and the oldest waiting age;
- the job in progress and for how long;
- failed jobs, with re-queue;
- spend today against the cap.

Above it, the feeder line: its position and when it last read the CRM.

**Other screens.**
- The Auto watch light and controls become this status in compact form. The start and
  stop buttons are removed.
- Head-office reviews show their verdict: the rules that fired, the judge's reason and
  the comparison. The review response includes the photo's latest logged verdict. This
  fixes E.
- Turned away shows a challenged photo as "waiting for verdict, N ahead".

**API.**

| Route | What it does |
|---|---|
| `GET /api/v1/queues` | Each queue's switch, depth, oldest, current job, failures and spend today, plus the feeder's position |
| `GET /api/v1/queues/{step}/jobs?state=failed` | Failed jobs at a step |
| `POST /api/v1/queues/jobs/{job_id}/requeue` | Put a failed job back, keeping its place |
| `GET /api/v1/auto/status` | Kept, filled from the queues |
| `POST /api/v1/auto/start`, `/stop` | Answer that switches are in config-manager, naming the keys |

## 5. Testing and rollout

**Queue mechanics. Free, on the real stage Postgres, every run.**
- Claim order, and a retry that is skipped but keeps its place.
- One pending job per photo per step.
- A stale job's release and its attempt count.
- A rate limit that uses no attempt.
- The live switch reader: change within the interval, stale on outage, unset means off.
- The feeder's stored position: resume after a restart, and nothing skipped while intake
  is off.
- Caps: pause at the cap, resume after midnight IST.

**Worker outcomes and the requirement. Real CRM photos, real Gemini.** These run as a
marked suite (`pytest -m live`), opted into per run. Fresh real visits are picked each
run and filed as test decoys (ids from 900,000,000 up), then cleared afterwards. Each run
has a hard cap of ₹40 and stops before going over.

| Test | Photos | Cost |
|---|---|---|
| Intake: site photo passes, selfie, shop photo, blurred, direct upload, backfill photo | 6 | ~₹2 |
| Verdict: clean, identical copy, edited copy, different building, challenged, nothing nearby | 6 | ₹1.30–₹7 |
| Stage: readings for cleared photos | 2 | ₹0 |
| Requirement: 10 photos through all three queues with the verdict step held back; intake keeps finishing | 10 | ₹7–₹21 |
| One run | | ≈ ₹10–₹30, typically ~₹15 |

Candidate reads are paid once per candidate, so later runs cost less. Budget for the
implementation: about ten runs, **₹150–₹300**.

**Rollout.**
1. Add the config-manager keys, all switches off.
2. Data move, as a script with a dry run first:
   - waiting rows in `image_ingest_queue` become verdict jobs;
   - `described` pipeline rows are re-labelled: backfill photos (`source: fill_corpus`)
     become `corpus`, the watcher's clean photos with a logged verdict become `cleared`.
   - `image_ingest_queue` is left in place, since its DDL is pinned by a test, and is
     dropped in a later migration.
3. Deploy with every switch off. Turn on **stage**, then **verdict**, then **intake**.
4. Stage check, about ₹2:
   - file 3 decoys, 1 direct upload and 1 challenge with verdict off, and confirm intake
     finishes all of them;
   - switch verdict on and confirm they drain in arrival order;
   - approve one and confirm its stage reading arrives within a minute.
5. Remove the watcher's inline processing once the stage check passes. Rollback is
   redeploying the previous image; the new tables are harmless left in place.

## What this changes

- "One image at a time everywhere" becomes **one image at a time per queue**: up to
  three Gemini calls can run at once. Sequential runs hit 3 rate-limit retries in 2,400
  calls on 2026-10-14, so there is headroom; a 429 waits as Gemini asks.
- The watcher's start/stop buttons and its in-memory position go away.

## From the parked hardening branch

**Taken:**
- Real read failures are kept apart from ordinary gaps; a candidate search that raised
  must not look like "no candidates".
- Incomplete work is retried.
- Direct uploads' own bytes reach the checks.
- Review reasons stay whole tokens. A challenge's status was being lost by splitting a
  reason into characters.

**Not taken:** turning ordinary conditions into failures. That covers no nearby visits,
a soft building-check failure, the judge declining, and a missing OpenCV. It also means
not throwing away comparisons already made, and not dropping the `no_circle` outcome.

## Out of scope

- The front door's refusal rate.
- Aligning the legacy `POST /api/v1/fraud/check` with the verdict rules.
- pgvector.
- The corpus-fill speed.
- The mobile app.

## Risks

- The workers share the API process with the screens. They mostly wait on Gemini; if
  screens slow down, the workers move to their own service (approach B) without a rewrite.
- Three concurrent Gemini calls could meet a rate limit under a burst. 429s wait without
  using attempts, and each queue stays one-at-a-time.
- The stage database server's disk filled on 2026-10-14. The job table is small (about
  1 KB a job, trimmed at 30 days).
