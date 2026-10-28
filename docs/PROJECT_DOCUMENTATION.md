# Visit-Photo Fraud Detection — Week-by-Week Project History

Author: Soumya Sarkar, intern at Shyam Steel Industries Limited, under Mr. Monish Agarwal
Period: 5 August 2026 (first commit) to 27 October 2026 (158 commits on `dev`: 150 by Soumya Sarkar, 5 by monish.agarwal, 3 by Rakesh Haldar)
Sources: every commit message and diff summary, `README.md`, everything in `docs/` (design specs, measured findings, the 26 Oct audit), and the code in `py-image-analysis/` and `react-image-analysis/`.

How to read this: each week has **What was done**, **Why**, and **What it showed / what changed because of it**. Weeks are Monday to Sunday. Where a commit message is only a one-liner, the scope is taken from the diff summary and the reasoning is marked as inferred. Nothing here is invented from outside the repository.

---

## 0. The problem and the shape of the solution

Shyam Steel's field staff visit dealers and influencers (IHBs) and file a **visit photograph** in the Retail CRM app. Some photographs are not honest: the same file filed twice, a photo lifted from another account, an edited copy, a photo of a different building, a selfie, a shop interior. A person cannot look at tens of thousands of photographs, and the CRM only stores a link to each one (an S3 URL, no index on it).

The service built over these twelve weeks answers three questions about each photograph, in order:

1. **Intake (the "front door").** May this photograph enter at all: is it legible, is it construction, is enough of the work in frame?
2. **Verdict.** Is it fraud (reused, copied, edited, different building)? The answer is a flag and a reason.
3. **Stage.** What construction stage, floor by floor, does it show? Only photographs that passed the verdict feed this.

Head office (HO) reviews what is flagged or challenged. A React console shows every step.

Everything below is the story of how that shape was reached, and why each piece looks the way it does.

---

## Week 32 — 3 to 9 Aug 2026: Baseline, and making the first screens honest
*10 commits*

### What was done
- **5 Aug:** the repository was initialised from an already-working service (`1848354`). The baseline held the FastAPI app with fraud, match, scenes and search endpoints, Gemini embedding and vision clients, geo and scene matching, a vector store, a 21-module pytest suite using fakes for Gemini, scripts for ingestion, threshold analysis and cost modelling, and a Vite + React check/upload UI. `.env`, the 1.4 GB of test selfies, `venv` and per-machine Claude settings were deliberately excluded (`091f48f` also stopped tracking `settings.local.json`).
- **7 Aug**, the DB-ingest path and its screens:
  - `docs(env)`: the visit-database settings were documented in `.env.example`. The DB ingest path had shipped without them, so the only record of `DB_TABLE`/`DB_URL_COLUMN` was the code that read them. Host and credentials stay blank on purpose: an empty `DB_HOST` disables the database path, the right default for a fresh clone.
  - `design:` the design reference was rebuilt around four screens and five themes, because it still described two screens while the API had grown the DB ingest, the match log and the corpus report.
  - `fix(frontend)`: **stat totals read from the server.** Both screens counted their own rows, and both fetched at most 1,000, so every headline number silently capped at the page size once a log grew. Ingest was worse: it counted successes over fetched rows while the server had already de-duplicated retries per URL.
  - `chore(scripts)`: `restart.bat`/`restart.sh` now stop and start both servers, run `npm install` if needed, wait until both answer, and open the browser only at a server that answered. The POSIX version signals the whole process group, because killing only the parent let `npm run dev` exit while its node child kept the port. Vite got `strictPort` so it never quietly moves to 5174.
  - `feat(history)`: the closest candidate (id **and** URL) is carried through the fold, because a log that says what was checked but not what it was matched against is half a log.
  - `chore(ingest)`: DB-run concurrency default lowered from 8 to 3. Each image costs a generate call and one or two embed calls; 8 in flight is 8 to 24 requests against a per-minute quota, so 3 finishes where 8 trips the limit part-way through a priced run.
  - `feat(match)`: **the duplicate bar became a slider on the Match screen**, sent as `threshold` on every run, so the bar the API judges against, the bar written to the match log and the bar shown are one number. Rotate/straighten controls were added because field selfies often arrive on their side and comparing them meant tilting your head (a viewing control only; the stored bytes never change).

### Why
The service already worked, so the week's job was to make what a reviewer *sees* trustworthy: no silently capped numbers, a threshold that is visible rather than decided in someone's head, and servers that start and stop reliably.

### What it showed
Early signs of the project's habit: write the reason in the commit, and prefer one source of truth (server totals, one threshold) over two that can drift.

---

## Week 33 — 10 to 16 Aug: Adopting the CRM look; first outside contributions
*3 commits, all by Rakesh Haldar, from a second machine*

### What was done
- `c58d15b` Reskinned the shell to the **buildyn-crm** layout (fixed white sidebar, sticky header, slate ground), adding Tailwind for the shell only, with a new default theme "shyam".
- `5c41de6` A debug echo of the incoming form payload on `/main/ingest`.
- `4796df4` The OpenAPI spec (generated from the live `/openapi.json`) and a **Pinecone/MySQL sync design**. The design argued for writing the database row *before* the vector, because a vector MySQL does not know about cannot be found or retried while a pending row is only a work item. It also recorded two surprises in the sample data: `entry_timestamp` is the backfill time, not the capture time, and the file spans five years, not one month.

### Why
The console is meant to be a section of the CRM admin panel, not a standalone app, so it should look and behave like the panel. The sync note records an early decision to keep durable records before derived indexes.

### What happened next
The frontend collided with the other machine's work (see week 35). The debug print was dropped in the merge because it referenced a parameter that did not exist and broke 59 tests.

---

## Week 34 — 17 to 23 Aug: Records move into a real database
*3 commits*

### What was done
- **17 Aug `feat(records)`:** the URL log and the match log, previously CSV files written in the dialect LOAD DATA reads, became **database tables**. The commit reasons: the CSV was always a staging post on the way to a table.
  - A separate **record database** (`RECORD_DB_*`) was kept distinct from the visit database (`DB_*`) on purpose: `DB_*` is a read of one column of someone else's table, `RECORD_DB_*` is a database this service owns and writes. "Conflating them is how a read-only credential ends up being asked to write."
  - `record_db.py` is a small LIFO connection pool that pings on every borrow so an idle pool rebuilds instead of handing out a dead socket.
  - Filters and the date window moved into SQL: `/main/urls` and `/main/matches` used to read every row into Python then paginate, which is free in memory and not free against a table that grows by ten rows a check.
  - CSV export endpoints were removed with the files they served; `URL_CSV_ENABLED`/`MATCH_CSV_ENABLED` remain as aliases so an existing `.env` keeps working. A blank `RECORD_DB_HOST` disables logging but not the API.
  - Tests that need a real database refuse to run against any database whose name does not end in `_test`, because they empty every table they touch.
- **17 Aug `feat(frontend)`:** screens rebuilt on the CRM panel's own design language (`index.css`, `ThemeContext`, shared `Sidebar`/`ui` components), since the frontend is a section of the panel and its visual decisions come from there.
- **19 Aug "Postgresql migration" (`8076ea3`):** the record database moved from MySQL to **PostgreSQL** (`record_db.py` rewritten, `record_db_local.py` added, every `*_record.py` reworked, README +226 lines).

### Why
Judgements, scene answers and vectors had to outlive a process and be queryable in SQL. PostgreSQL was chosen for the record store (and later, with pgvector, for vector search), so that one database could hold the logs, the vectors and the pipeline state.

### What it showed
The MySQL tests had been skipped for lack of a server (380 passed, 66 skipped, the SQL itself unverified), which is why the project later ran its tests against real Postgres schemas.

---

## Week 35 — 24 to 30 Aug: Judgement, the area search, the watcher, approvals, the front door
*4 commits (very large ones)*

### What was done
- **25 Aug `490c82c` "side-by-side judgement, the area search, and the watcher"**, in one commit because `config.py`, `router.py`, `schemas.py` and `conftest.py` were shared by all of it:
  - **`POST /compare`**: runs three fixed bars (geo gate, image cosine, scene agreement), then unless told not to puts the whole dossier to Gemini for the flag and the reason. New modules: `comparison.py`, `judgement.py`, `scene_verdict.py`, `verdict_model.py`, `candidates.py` (four ways to choose an upload's opponents).
  - **`POST /area/search`**: give a dealer and a radius, get the circle's selfies ranked by resemblance. It reserves spend up front through `Budget`.
  - **The watcher (`POST /auto/start`)**: tails the visit database by `dh_id` and runs the same pipeline on each new selfie. It is bounded twice, in dollars (`AUTO_WATCHER_MAX_COST_PER_UPLOAD`) and in time (`AUTO_WATCHER_MAX_EMBEDS`), because a $1.00 ceiling is half an hour of wall clock on one upload.
  - **The quality gate**: 8.7 ms of local Laplacian blur and tone checks before any paid call, so a photograph of a pocket is not billed $0.0026 to be told it is a pocket. Bytes that Pillow cannot decode are *passed*, not refused.
  - Also brand rollup, site progress, drawing take-off endpoints, the Postgres vector store, the compose file for the record DB, the Side by side / Verdict / watcher screens.
  - `.gitattributes` pinned `*.sh` and `*.sql` to LF after a Windows clone handed the container CRLF ("exec /docker-entrypoint-initdb.d/...: no such file or directory").
  - `.env.example` now documents every setting (29 had been missing) and **`PRICE_EMBED_PER_M` was corrected from 0.15 to 0.45**, the real rate for `gemini-embedding-2`. 1,249 tests passed.
- **25 Aug `4d33d4d` merge** of the other machine's docs. The frontend collided "as it did on 2026-08-17": the newer rebuild won, `react-icons` went, and the debug-print commit was dropped.
- **27 Aug `518688d`:**
  - **Approvals are their own table (`image_approvals`)**, keyed on the comparison id, because "a reviewer's tick or cross is a different fact from a different place" than what the pipeline concluded. A re-judged pair recomputes its verdict without erasing the person's decision.
  - A **schedule forecast** (scope and stage from photos already read, then one text-only call per site), off by default behind `FORECAST_ENABLED`.
  - Two guards on findings: a pair whose visit fixes are further apart than `SITE_CLUSTER_RADIUS_M` cannot support a `progress` finding. `scripts/repair_unsupported_findings.py` struck the already-written rows from their own columns at no cost.
  - `scripts/bootstrap_server_db.py` creates the database and roles on a server that already holds other databases (the docker init hooks never fire there). Passwords go in over the same channel as the SQL because the official postgres image ships with `ssl = off`.
- **29 Aug `1f38a92` "an intake gate in front of the pipeline, and a decoy the watcher can see"**:
  - **The front door** (`intake_gate.py`): layer 0 is local (decode, blur, exposure, ~4 ms, free); layer 1 is one cheap Gemini call (`intake_model.py`, about $0.0003, **7 fields** against the 58-field questionnaire's 2,145 prompt and 694 output tokens). "A refusal costs about a fifth of what admitting a bad photograph costs."
  - **The intake log keeps passes as well as refusals** (`intake_record.py`), because a threshold can only be re-argued against the answers behind images that passed. Before this, `quality_gate.md` had to re-buy a corpus to make that argument once.
  - **Refused photographs are stored, and only those** (`intake_photo.py`). Everywhere else the link is the copy, but a refused photo has no link (3 of 709 intake rows could be resolved to one) so the Turned away screen could show a verdict about a picture and not the picture.
  - **A decoy table** (`decoy_db.py`): the watcher polls a CRM table this service holds SELECT on only, so no upload could be made on demand and "a working watcher and a broken one look identical". The decoy table has the same shape and is owned by the service.

### Why
The first measurable need was a verdict a reviewer could trust and a way to see a pipeline working. The cosine alone could not decide, so a model sees the dossier. The front door exists because everything downstream (stage, scope, forecast) assumed a legible, whole building and nothing enforced it.

---

## Week 36 — 31 Aug to 6 Sep: Fitting the door, six gates, head office, floors
*3 commits*

### What was done
- **1 Sep `7125900` "a foundation is not a badly framed building"**: the framing rule `building_incomplete` tested `building_framing != "whole_building"`, refusing five of the six enum answers. A site at excavation level has no building to be whole, so the model answered "close_up_detail" and the gate told the field user to step back. Measured on 908 logged checks: **551 refusals carried that rule and every one was legible, construction, not a selfie, and tripped nothing else**; 493 were refused only because the building ran past the edge of the frame.
  - Fix: a new enum value `groundworks_no_building_yet`, and a new field `work_framing` ("is there enough of the work in frame to say what stage it has reached"). `building_incomplete` now lists the three clipping values positively and ships **off**. The new value is sixth of seven, never last, because an unparseable answer falls back to the last member and that must remain a refusing one.
  - **Fitted, not guessed**: `scripts/refit_intake_framing.py` replayed 213 stored photographs against the candidate questionnaire. 106/107 framing refusals now accepted; not_construction 0/65, selfie 0/27, unreadable 0/6, blurred 0/5 changed; 3/3 previously accepted still accepted. Cost per check rose from $0.000582 to $0.000776, moving break-even refusal from about 21% to about 27%.
  - **Eight bugs found reviewing the diff**, each with a failing test first: every save re-ran the connection probe and unmounted the screen; an aborted probe was shown as "server down"; `flag_mix` took only the dealer number; `details_for_urls` never selected `dh_id` so intake lost its link to the CRM row; a down CRM blanked all nine screens including ones that read only Postgres; `state` dropped from three disabled-path responses; a debug `console.log`. 1,517 tests.
- **1 Sep `8fecaa5`**: **a decoy can be a file**, bytes stored in the decoy row (`photo`, `photo_mime`), exposed through a resolvable scheme so downstream still takes a link. `force` runs an upload regardless of account type (the watcher narrows the CRM flood to one account kind, right for the flood and wrong for a hand-filed test row) and a forced upload borrows a real dealer and fix. `restart.sh` now signals the process group.
- **3 Sep `f5d4f18` "six gates, a head office queue, and a slab that no longer claims to be a roof"**:
  - The pipeline became: local check, embed and scenes, intake accept/reject, fraud check, head-office approval, per-floor stage detection.
  - **Probe before gate** (`INGEST_PROBE_BEFORE_GATE`): embed and describe *before* the intake verdict, so a refusal arrives already described. A refusal then costs $0.002828 instead of $0.000776; what it buys is that **a challenge is a flag flip, not a re-ingest**, and every refusal carries the data a rule re-fit reads.
  - **The bug that reorder created, and its fix**: a refused photo now has a vector, and `_already_held` treated a stored vector as "past the door", so re-POSTing a refused link would have laundered it into an accept. The truth is now `image_pipeline.state`, never the presence of a vector.
  - **Challenges release, never overwrite**: the refusal stays as evidence; `released`/`released_at` sit beside it. A released photo goes to head office whatever the fraud check said.
  - **`image_reviews`** (head office) is keyed on the *photograph*, because a challenged photo may have no comparison at all.
  - `roof_slab` became `slab_cast`: whether a slab is *the roof* is positional, not visual, so the roof is now derived from the CRM's planned floor count (resolvable on 86.7% of projects). Old rows keep `roof_slab` and are not aliased forward.
  - Measured, not assumed: deriving the intake verdict from the 58-field questionnaire agreed 86.5% and would invent 57 refusals in 423; the sample was biased because only accepted photos ever got a questionnaire. So `INTAKE_VERDICT_FROM_SCENE` ships off.
  - Also fixed: `postgres_init.sql` created a dead table copied from a removed module; three endpoint helpers were defined and called by nothing so a release opened no review; tests could reach the live DB through stores the guard did not cover.
  - **Per-floor stage detection** landed: `floor_stage`, a stage database, the CRM floor estimate (`total_floor` is a **foreign key, not a count**; `noofFloor` is not the floor count either), and the screens. 1,725 tests.

### Why
The week turned a gate that was refusing honest field photos into one fitted on data, and turned a pipeline with a single verdict into one with a human in the loop. The recurring theme: every change was measured on stored real photographs before it shipped.

---

## Week 37 — 7 to 13 Sep: Moving into the Buildyn platform
*2 commits (one-line messages; scope from diff stats)*

### What was done
- **10 Sep** `dfa7c76` "migrate fraud detection to Buildyn console" and `0568f41` "finalize project directory migration". The project was restructured into the company platform layout: the API moved to `py-image-analysis/` (originally `fastapi-image-analysis/`) and the UI to `react-image-analysis/`; the `docs/` and agent files stayed at the root.

### Why (inferred from the move)
The console was always meant to be a section of the Buildyn CRM admin panel and the API to be deployed by the company's pipeline. Both needed the standard layout.

---

## Week 38 — 14 to 20 Sep: Deployability, Pinecone and Docker out, stages from the database
*4 commits*

### What was done
- **14 Sep `8486beb` "deployable via ssml fastapi pipeline, config from config-manager"**: a `Jenkinsfile`, a Graviton-ready Dockerfile, `.dockerignore`, and `app/core/config_manager.py` (+304 lines) so a deployed host reads its credentials from **config-manager** (`APP_ENV=stage` baked into the image), with `setup/db_scripts/global_config.sql` seeding the keys and `tests/test_config_manager.py`.
- **16 Sep `5dc85b0` "drop Docker and Pinecone from the pipeline"**: vectors live wholly in PostgreSQL `image_vectors` and `.env.example` collapsed from 1,283 lines. The README gives the reason: the Pinecone index had been created at 3072 dimensions against the 1536 this service embeds, so every write raised at construction, and the free tier's 1 GiB monthly reads were spent, so every read answered 429. A store that can be neither written nor read is not a backend to keep a switch for. The earlier dual write had existed so a lapsed free tier would not cost ~59,000 embeddings (about $167 to produce again).
- **17 Sep `25c5daf` "guard same-dealer resemblance, merge watch/review into workflow"** (30 files, −2,598 lines): the same-dealer rule was inverted (flag a photo that is unlike all the dealer's own photos, on both image and scene; "too similar" only across dealers or identical files), and the separate watch and review screens were merged into one **Workflow** screen.
- **17 Sep `66c1bff` "construction stages come from the database"**: `stage_ladder.py` (+1,026 lines) so the stage ladder is data that can be edited and published, not a constant in code; stage, scope and prompt modules and the rules routes follow.

### Why
Deploying on the company's pipeline required externalised config and no second vector store. Same-dealer resemblance had been producing the wrong flags: two photographs of the same site by the same user are *supposed* to look alike, so the rule needed the opposite sense for the same dealer.

---

## Week 39 — 21 to 27 Sep: "v1" release and review queue from the watcher
*3 commits*

### What was done
- **21 Sep `cb2d589`, `013c79c` "v1: clean working code fixed errors in model"**: changes across `compare.py`, a much larger `history.py` endpoint (+386), `candidates.py`, `scene_verdict.py`, and a History page redesign kept under `design/history-redesign/`.
- **22 Sep `78122d8`**: the auto watcher now **opens head-office review rows** itself, and the Verdict page gained approvals.
- Around this week (not in commit messages but from the docs) the near-copy investigation was measured on real visit photographs (25 Sep): editing a photo before refiling defeated byte hashes completely and the judge caught 0 of 24 recoloured copies (full story in week 42).

### Why (inferred)
The work was tagging a stable v1 (`v1` through `v4` branches exist) and closing the loop so that something the watcher flags lands in a queue a person works, instead of living only in a table.

---

## Week 40 — 28 Sep to 4 Oct: Console wiring, spend cap
*5 commits; the first two by monish.agarwal*

### What was done
- **29 Sep** `6ef2714` "jenkins fix" and `e416772` "console" (monish.agarwal): pipeline fix plus `AuthContext`, `App.tsx` and `vite.config.ts` changes to wire the fraud module into the Buildyn console shell.
- **30 Sep** `5134045` "restyle console to CRM panel look" (16 files), `f995bd2` "watcher status light and CRM console link", `c76411b` "added spend cap, redirect console": the console now shows whether the watcher is running, links back to the CRM console, and the **watcher has a spend cap** (`auto_watch.py` +63, `WatchControls.jsx`).

### Why
Once the watcher could run unattended, it needed a visible heartbeat and a hard spend ceiling.

---

## Week 41 — 5 to 11 Oct: Merges and a threading fix
*4 commits*

### What was done
- **7 Oct** three "console" commits by monish.agarwal (one a merge with a `global_config.sql` conflict) and `1261975` "fix threading" by Soumya.

### Why (inferred)
The two lines of work (platform wiring and the pipeline code) were reconciled, and a threading defect in the watcher/worker was fixed (194 added lines across 4 files). This is the quietest week, and the calm before the biggest one.

---

## Week 42 — 12 to 18 Oct: The biggest week (84 commits)

Seven separate pieces of work happened in this week. They are listed in order.

### 12 Oct — Fast screens (design + six commits)
**Problem (measured):** our screens took seconds, sometimes tens of seconds, while the CRM panel is near-instant. Causes: a new MySQL connection for every query (TCP connect alone 151 ms; 4 to 9 connections per screen), live CRM lookups for names on each page load, a dealer-name search scanning 566,934 rows (37 s), roughly nine whole-table aggregates per Verdict page, a blocking waterfall in the browser (250 ms, then stats, then health, then another 250 ms, then the list), and the Decoy list reading photo bytes every 4 s.
**Goal:** every list screen under 1 s warm, with no CRM query when a screen opens, proven by a per-request query counter.
**What was built:**
- `perf(db)`: a pooled, health-probed CRM connection layer; the query counter.
- `perf(cache)`: a Redis cache for counts, cleared on every write (key prefixes per screen: `compare:`, `intake:`, `pipeline:`, `decoy:`, `ladder:`, `stats:`). If Redis is down it falls through; a screen never fails because of the cache.
- `feat(crm)`: **our own copy of the CRM names** (`crm_dealers`, `crm_users`, `crm_projects` in Postgres; `crm_directory.py`), filled at ingest by a background queue, refreshed daily at 03:00 IST, backfilled by script.
- `perf(api)`: heavy work moved out of GETs (the stage catch-up runs in the background every 10 min); new indexes on `image_comparisons (left_image_id)` and `(left_url)`.
- `perf(console)` and `feat(console)`: screens open at once, one shared poller for watcher status, a "Search the whole CRM" button, skeleton loaders only for slow loads.
**Result:** list screens under 100 ms warm.

### 13 Oct — Data floor, tamper check, near-copy, and the rule-engine design
- `feat(search)`: **a visit-location index** (a 1.8 s scan became about 40 ms) and the **data floor set to 1 April 2026** (moved from 1 June 2025), so the corpus is recent work only.
- **Tamper check** (`tamper_check.py`, `image_tamper_checks`, console findings): looks for AI-edited photos. Four methods were tried on the same cases (five real photos edited by `gemini-2.5-flash-image` plus one generated image):

  | Method | AI edits caught | False flags on real | Cost |
  |---|---|---|---|
  | The picture's shape | 4 of 5 | 0 of 469 | free |
  | Lining up with the original | 4 of 5 | 0 of 358 honest pairs | free |
  | Asking a Flash model | 0 of 6 | 0 of 200 | $0.000475 |
  | Asking a Pro model | 0 of 5 edits, 1 of 1 generated | 0 of 8 | $0.0044 |

  The "shape" signal exists because an image tool writes sizes from its own short list (Gemini "3:4" is 864×1184, ratio 0.730, against a phone's 0.750). The model route (asking a model "is this AI?") was switched off by default on the same day (`18dab1f`). The whole check was **parked on 14 Oct** (off by default, code kept).
- **Near-copy** (`near_copy.py`, `print_record.py`): brought onto the current pipeline. Reason: an edited copy has a different byte hash, so identity by hash gives 0 detections; the judge (text-only) caught 0 of 24 recoloured copies; with both pictures 13 of 20. And Gemini is the *wrong* judge for "same photo": shown two real back-to-back shots by two field users minutes apart, it called both pairs fraud. Alignment shows the camera moved. So the decision is made from pixels, locally: a 63-bit DCT perceptual hash plus thumbnail per photo at ingest (~4 ms), a hash search over all 8 turns/flips to find candidates, then ORB keypoints + RANSAC + whole-picture edge agreement on each shortlisted candidate (~86 ms). Validated at 594 of 600 edited copies detected, 0 false `same_frame` across 164 same-dealer and 4,000 unrelated pairs; measured again on 358 live honest pairs: 0 false matches. The first design (points + homography only) wrongly matched two different photos of one banner, so whole-picture agreement was added.
- `feat(fraud)`: **other filings of the same file** are found as a candidate source.
- **Verdict rule-engine** design and implementation plan written, then built in tasks: rule model and evaluation over named facts (`verdict_rules.py`), facts for one upload (`verdict_facts.py`), versioned rule sets and a log of every verdict (`verdict_rule_store.py`, `verdict_record.py`).

### 14 Oct — Rules finished, the bench, the door, cheap candidates
- `feat(verdict)`: **the rule engine decides the verdict.** Before, a verdict was decided in four places (a settle step for identical files, the judge's instructions, five fixed functions in a set order, a table of labels) and nothing recorded which produced a call. Now facts + rules, verdict = worst outcome among fired rules, each with its reason. Routes to read, publish and *try* rule sets (free replay over the newest 500 verdicts), and a console editor for them (`2918a44`).
- **The judge prompt is load-bearing** (found while designing the rules): adding any "this is not fraud" rule to the judge's instructions dropped duplicate detection from 18 of 19 to between 1 and 5 of 19, measured three times and reverted each time. That is why such logic lives in rules, not in the prompt. A related check found the rule "storeys went up is not fraud" already holds at 0/19 false flags unmodified.
- `feat(stage)`: sites with no progress are no longer a fraud flag; they are labelled **Not on priority list** when a site shows no progress over at least 3 visits and 60 days (a site that has not moved is not a fraud).
- `feat(verdict)`: the 300 m circle is planned on the queue route too (before, its "nearby" source was always empty).
- **The fraud bench** (`scripts/fraud_bench.py`): 81 IHB accounts with ≥4 visits (31 Jul to 3 Oct); the three oldest visits of each (243 photos) into the corpus; 67 made-up frauds and honest controls filed as decoys on real accounts and run through the real watcher on stage; spend ₹90.9 of ₹140 approved.

  | Case | Must fire | Result |
  |---|---|---|
  | Honest control | nothing | 11 / 14 clean |
  | Own photo, identical | `own_photo_repeated` | 8 / 8 |
  | Own photo, edited | `edited_copy_own_photo` | 8 / 8 |
  | Other account, identical | `same_file_other_account` | 6 / 6 |
  | Other account, edited | `edited_copy_other_account` | 2 / 2 |
  | Different building | `different_building` | **0 / 7** |

  Findings: copies are caught 24 of 24 once past the door; `different_building` never fired as shipped (it needed similarity < 0.75 and agreement < 0.70, but different buildings scored 0.72–0.87 and honest controls 0.74–1.00, so the two overlap); the judge's own "other fraud" calls flagged 3 of 14 clean controls (all as "wrong time"); and **the front door refused 11 of 25 honest controls (44% of honest visit photos)**. The stage DB server also ran out of disk at about 13:10 mid-run and the CRM answered lookups in 56–107 s instead of 4 s, so 12 cases were re-run.
- **Fixes because of the bench**: `fix(watch)` a refused photo stopped going on to judgement with no image id and logging a meaningless "no evidence"; it now stops at the door as `held`. `fix(verdict)` the judge's "other fraud" rule was **switched off** (only false alarms). `feat(door)` selfies let through until a date set in the rules, flagged, instead of refused. `feat(verdict)` **"different building" became Gemini's word alone**: one call shown the new photo and the account's 3 most recent photos, nothing else, answering same/different/unsure; only "different" flags. Measured: thinking budget 1024 caught 8 of 10 different buildings, flagged 3 of 25 honest visits (two of which looked like another building by eye: a finished painted house and a tin shed), about ₹0.18 a check. (Pure embedding similarity had caught 0 of 7.)
- `perf(visits)`: a photo's visit is looked up in **our own visit index**, not the CRM (the CRM column `selfieimage_s3` has no index, so each lookup scanned 3.3M rows, about 4 s). `fix(candidates)`: look-alikes are kept when the candidate cap cuts (10 of 30 slots). `feat(candidates)`: **candidates read on demand and the corpus filled cheaply**: vector-only fill at about ₹0.021 a photo instead of paying for the full questionnaire on every historical photo.
- `docs(vectors)`: **pgvector plan and the stage disk findings.** The look-alike search downloaded *every* stored vector to Python per upload (2 MB at 314 photos, ~60 MB at 10,000, ~800 MB at 132,000, "not workable"). The stage database server had no pgvector, and its 80 GiB disk had filled up at 13:10 with nothing alerting because **disk usage was not monitored** (about 46 GiB of it invisible from the databases). The doc gives options (swap to the `pgvector/pgvector:pg15` image, apt-install, in-memory vectors, or RDS) and a 10-step runbook with rollback.
- `feat(near-copy)`: each photo's **centre, edges and corners** are fingerprinted, so crops, stickers and screenshots can be found, not only recolours.
- `feat(cache)`: the shared stage Redis (from config-manager, database 4) replaces the local Docker Redis.

### 15 Oct — Three queues: design, plan, and the first nine tasks
**Problem (measured on stage, 15 Oct, ₹0.84):** the watcher processed one CRM visit end to end before reading the next (median 25 s, up to 106 s over 79 runs), so while a verdict was being reached the next photo had not even reached the front door; the queue worker ran only while the watcher was on (on stage it was off, so a queued photo was never checked); one FIFO queue with no lines of its own; direct uploads were queued before they were described so their check ran blind; the word `described` meant three different things; HO review did not carry its verdict; stage detection waited for a 10-minute loop; and the watcher's CRM position lived only in memory so visits filed while it was off were skipped. A direct upload answered in 4.2 s then sat until drained by hand.
**Decisions (Soumya, section by section):** one queue per step (**intake, verdict, stage**); a switch per queue in config-manager, not the console; strict arrival order (challenges do not jump the line); Postgres job table with workers inside the API process (no Celery, no Redis queue) written so they can move to a separate service later; mechanics tested on the real stage DB, worker outcomes on real photos with real Gemini.
**Built** (`docs/superpowers/plans/2026-10-15-step-queues.md`, 14 tasks): the `pipeline_jobs` store (partial unique index on step+subject makes adding the same photo twice a no-op; claim with `FOR UPDATE SKIP LOCKED`); switches read live from config-manager (30 s interval, short timeout, no lock across the call); "tell failed work from thin evidence" (a failure retries; thin evidence is a result); the intake step (describe and ask the door), the verdict step (on the one copy of the check) and the stage step (writes the floor reading; an unreadable gate no longer deletes an existing reading); one worker per step with switch and daily cap; "queue next job before finish"; a reclaimed job whose next job already exists is not re-run; the **feeder keeps its place in the CRM feed** (`pipeline_feed` table). A live-test harness with a Rs 40 cap and a fail-closed spend ledger was built first (`tests_live`).

### 16 Oct — Queues finished, hardened and exposed in the console
- Routed direct uploads, challenges and approvals to jobs; queue status and requeue routes; a console **Queues panel** with each worker's last pass and each job's outcome; a script to move existing work into jobs; live tests proving **intake keeps flowing while verdict is slow**.
- Fixes found by running it: failed steps carry their cost and a 429 waits (instead of burning attempts); record writes moved off the event loop; retry waits are 1 and 5 minutes and the third failure is final; withdrawing an objection cancels its waiting job; challenge release relinks and positions correctly; stage hourly safety net adds *jobs* rather than readings; the status route peeks at switches and logs loop lag and slow reads.
- Candidates: keep two reads for the dealer's own photos. Judgement: label overruled model text and cut stored reasons at a sentence boundary. Console: a clean verdict shows the upload alone, not its pair.
- First live 3-queue test: no breakage, but 19 of 20 test photos were refused at intake so verdict and stage were untested under load; 6 open findings were recorded.

### Why this week mattered
Three separate problems were solved with the same method: *measure on real data, find the structural cause, then build the smallest thing that removes it.* Slow screens (pool + cache + local CRM copy), a rule nobody could change (rule engine), and a pipeline where one slow step blocked all others (queues).

---

## Week 43 — 19 to 25 Oct: Quiet, two judgement fixes
*2 commits (21 Oct)*

- `752f58a` the judgement now **quotes the model's own reason** and labels only a *changed* flag (146 added lines), so a reviewer reads Gemini's words rather than a code-generated paraphrase.
- `f08bbeb` the stage safety net batches its visit reads and rate-limits stall warnings.

### Why
After the queues went live, the noise and the reasons shown to reviewers were what needed tightening.

---

## Week 44 — 26 to 27 Oct (so far): Vectors, audit, hardening, decoys (31 commits)

### 26 Oct — Correctness, pgvector, and the audit
- **Floor and history fixes**: `914dcc1` the data floor now bounds the **visit date as well as `entry_timestamp`** (the stage database rewrote `entry_timestamp`, so it alone no longer meant "when"); `44591ef` candidates and circle neighbours are read as history; `ebdd237` a flag's stored reason is clipped at a sentence.
- **Worklist and console**: `2fa39ff` a waiting photo is **one worklist row, not one per pair**; `d92bfa8` the console says "challenged" only when somebody challenged; `3ee5821` "Needs a look" counts its own list, not flagged rows.
- **Queue lease**: `373ca09` only the newest process works the queues (a deploy briefly runs two processes), and `bf49f0d` re-takes a lease whose row disappeared.
- **pgvector** (`d533c8d`, `efa7979`): search goes through pgvector where the server has it, then through the **HNSW index iterating past dead rows**, so the look-alike search no longer pulls the corpus into Python. Stage now has PG 18.6 with pgvector 0.8.7.
- **Corpus fill in lanes** (`e01310b`, `4497b4b`): the offline fill runs in parallel lanes with retry of failed photos, each lane's numpy pinned to one thread (20 lanes = about 300 photos a minute). `7fd11b7` **every Gemini call's cost is logged to a local ledger**.
- `15cdc41` `postgres_init.sql` made re-runnable and correctly ordered (the record DB was rebuilt on PG18 and all data was gone, so it had to bootstrap from scratch).
- `c076dc5` **Postman collection** for the Retail CRM app's visit-photo check, so the app team has the exact contract.
- **The audit (`0959315`)**: an independent system review (`docs/audits/2026-10-26-system-review.md`) concluded the system "has a useful foundation, but I would not approve it as a dependable production fraud-control pipeline yet." Its eleven findings and the fix (`f34db7f` "harden the visit workflow"):

  | # | Finding | Fix |
  |---|---|---|
  | 1 | No authentication/authorisation on review, rules, queues, deletes | CAS check added, then withdrawn on 27 Oct (below) |
  | 2 | Intake 429/503 passed as success | Unavailable stays a failure and is retried; cannot mark the door answered |
  | 3 | An old approval of an image clears a *new* fraudulent visit | Reviews, verdicts and floor readings keyed by **(image_id, subject)** |
  | 4 | Deferred jobs trusted the old decision after downloading different bytes | Jobs keep the checked content hash and verify it |
  | 5 | Workflow-page "approve" wrote the pair table, not the photo review | Decides the scoped photo review, requires a note, re-reads state |
  | 6 | A valid first photo with no candidates never reached stage | Every verdict writes a submission record even with no pair |
  | 7 | Reopen/reject left an existing stage reading active | Approve/reject/reopen enqueue stage reconciliation atomically |
  | 8 | A failed review write marked the job finished | The worker fails/retries until review and verdict are saved |
  | 9 | Sync DB work blocked the event loop (a 200 ms lookup delayed a heartbeat by ~200 ms) | Moved to worker threads |
  | 10 | SSRF DNS check/use gap | Connect to validated numeric addresses; redirects rechecked |
  | 11 | Corpus search transfers every vector (614 MB per 100k vectors) | Already addressed by pgvector/HNSW (`efa7979`) |

  Validation: **2,517 backend tests passed**, 34 skipped, 17 deselected; **90 frontend tests**, TypeScript and production build clean; run on a disposable PG18 on a loopback port, with CRM/stage hosts deliberately invalid. The audit also recorded what stayed open: job heartbeats and fencing for runs over 900 s, overlapping deployments, and untested load at scale.

### 27 Oct — Auth withdrawn, guard rails, drill-downs, decoys in the CRM
- `f347fe3`, `daef09e`, `b6ac8c8`: a **CAS admin check** was added for approvals, adjusted (CAS's 421 treated as an invalid login, not an outage), then **dropped** at Soumya's instruction: CAS is to be set up later with the CAS team. Anyone using the console can approve; the reviewer recorded is the signed-in name.
- `d37b1fb` **the test suite is kept off the live record database.** The suite had leaked into live stage tables through `get_record_db()` because `.env` points at stage. A guard now stops it, and live tables are snapshotted around suite runs.
- `e2279d1`, `1c46591`, `36807ad`: **filtered pipeline drill-downs** and simpler report URLs (default filters are omitted so links are short and shareable).
- `a2e0b5a` **"run every visit of one dealer through the queues"**: a Dealer run screen.
- **The top-50 dealers run** (not a commit; saved under `py-image-analysis/backups/2026-10-27-queue-pause`): 1,629 visits of 50 dealers since 1 April, started 13:10, **stopped at Rs 759.31** (intake Rs 329.60, verdict Rs 429.72, stage Rs 0), cap Rs 2,000. Outcomes: 348 refused at the door, 37 unreadable by the free check, 11 fraud, 108 suspected, 136 cleared and staged, 454 not run. 988 jobs saved for restoring; the queues are paused until asked.
- **Decoys filed into the CRM** (`cf06aa7`, `faa9211`, `3f6c0fe`, `388b252`, `6c48445`): up to 10 coordinates saved per decoy; ten decoy employees and ten decoy IHBs to file as; employee and IHB lists for the form; and finally a decoy upload becomes a **real `dealerhistory` visit** (real IHB, real employee, the photo served by our own route). Remove deletes them. These are the only CRM writes this service makes. Reason: a test that never reaches the CRM does not prove the real path (app, CRM, our API) works end to end.

---

## Cross-cutting threads (why the system is shaped this way)

| Thread | Where it started | Where it ended |
|---|---|---|
| **Cosine is evidence, not a verdict** | Week 35: one number cannot separate a filing duplicate from a reused selfie | A model decides with the dossier, the band is stored beside it, and rules make the final call |
| **Pixels beat models for copies** | Week 42: judge caught 0/24 recolours | Local pHash + ORB near-copy: 594/600 edits, 0 false matches |
| **Everything fitted on stored real data** | Week 36: 551 refusals were wrong, found by replay | Fraud bench, replay of rules over the last 500 verdicts, replay scripts |
| **Free checks first, paid checks last** | Weeks 35–36 | Local quality gate, local near-copy, local cosine, then one cheap door call, then the judge |
| **Humans outrank the model in both directions** | Week 35/36: approvals as their own table | HO review, scoped per visit after the audit |
| **Never launder a refusal** | Week 36: re-POST of a refused link | State comes from `image_pipeline.state`, never "has a vector" |
| **One slow thing must not stop the rest** | Week 42: screens, then pipeline | Pooled CRM, local CRM copy, Redis; one queue per step |
| **Cost is a first-class output** | Week 32: costs.md and budget | Per-call ledger, caps per queue, per-image budget, break-even maths for the door |
| **Honest nulls** | Throughout: `not_comparable` is never a low score; `no_evidence` is never a clean bill; completion percent ships blank | The UI never invents a number it does not have |

---

## Measured numbers worth remembering

| Item | Value |
|---|---|
| Cost per image, live | $0.002828 (vision output is 67% of it); full 59k corpus about $167 |
| Door check cost | $0.000582 per check, then $0.000776 after the framing fit; break-even refusal rate 21% then 27% |
| Different-building call | ₹0.18 a check; caught 8/10, flagged 3/25 honest |
| Fraud bench | copies 24/24; different building 0/7 as first shipped; door refused 11/25 honest controls |
| Near-copy | 594/600 edits; 0 false `same_frame` on 4,164 pairs and on 358 live honest pairs |
| Screens | list screens under 100 ms warm |
| Corpus-fill | 20 lanes ≈ 300 photos/min; vector-only fill ₹0.021 a photo |
| Look-alike search | was ~800 MB per search at 132k photos; now HNSW |
| Tests | 2,517 backend and 90 frontend passing at the audit fix |
| Top-50 run | 1,629 visits, Rs 759.31 before pause |

---

## State at the end of the period

- Branch `dev` is ahead of `main`; `feat/near-copy-check`, `fix/fraud-workflow-hardening`, `restyle-console`, `v1`–`v4` exist as other branches.
- The queues are **paused** (switches untouched); 988 saved jobs can be restored with `queue_restore.py`.
- The record database was rebuilt on PostgreSQL 18 with pgvector and refilled in part; the full corpus refill since 1 April (about ₹2,400) was approved.
- Parked on purpose: the AI-edit (tamper) check, CAS authorisation, per-job heartbeat/fencing for very long jobs, and load testing at 100k+ photos.
- Untracked on the working tree: `py-image-analysis/reports/` and `py-image-analysis/research_notes/` (a tampering-detection research report).

## Where the evidence lives

| Need | File |
|---|---|
| API reference, configuration, every setting | `README.md` |
| How a verdict is decided; the bench | `docs/verdict_rules.md` |
| Queue design and 14-task plan | `docs/superpowers/specs/2026-10-15-step-queues-design.md`, `docs/superpowers/plans/2026-10-15-step-queues.md` |
| Rule-engine design and plan | `docs/superpowers/specs/2026-10-13-verdict-rules-design.md`, `.../plans/2026-10-13-verdict-rules.md` |
| Fast screens design | `docs/superpowers/specs/2026-10-12-fast-screens-design.md` |
| Near-copy and tamper measurements | `docs/near_copy.md`, `docs/tamper_check.md` |
| Door fit and cost | `docs/quality_gate.md`, `docs/vision_probe_findings.md`, `docs/image_fields.md` |
| Stage ladder and floors | `docs/stage_detection_plan.md`, `docs/floor_stage_spec.md` |
| pgvector and the disk incident | `docs/pgvector_plan.md` |
| Audit and remediation | `docs/audits/2026-10-26-system-review.md`, `docs/audits/2026-10-26-remediation.md` |
| Stage deployment | `py-image-analysis/deploy/stage/README.md` |
