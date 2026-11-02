# My Photos List Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `GET /api/v1/intake/mine` returns a slim list of one field executive's submitted photos with status, including photos still being checked.

**Architecture:** Collect the user's `dh_id`s from their intake jobs (`pipeline_jobs`, which exist from the moment a visit is queued) and their checks (`image_intake`), then answer each with the existing `visit_status()` so the vocabulary is identical to `GET /intake/visit/{dh_id}`. Map each answer to a slim item. No new writes, no model calls.

**Tech Stack:** FastAPI, Pydantic, Postgres via `app.core.record_db`, pytest (fixtures `record_tables`, `wired` in `tests/`).

**Spec:** `docs/superpowers/specs/2026-11-02-my-photos-list-design.md`

## Global Constraints

- Existing routes and their response shapes do not change.
- Status values are exactly `checking`, `accepted`, `refused`, `failed` (from `app/core/visit_check.py`); `not_seen` is never listed.
- Window: last 7 days by default, newest first, `limit` default 50 (max 200).
- Empty `post_user` -> 400. Record DB not configured -> 503 (same text as `/intake/visit`).
- `photo_url` is `/api/v1/intake/{intake_id}/photo` when a check row with a kept photo exists, else the CRM `source_url`.
- Never expose model answers, queue state, dealer fields or challenge internals.
- Commit messages: one line, conventional style, no AI attribution (user's CLAUDE.md). Work on `dev`.

## Review Focus

- A visit whose photo was replaced (same `dh_id`, new link): list one item, never two.
- A user with no jobs and no checks: `200` with `items: []`, not an error.
- A failed job with no check row: listed as `failed` with `photo_url` = CRM link.
- Jobs released by a challenge (`meta.released_by == "challenge"`) must not create a second item for the visit.
- A `dh_id`-less job (subject `url:...`): skipped, not a crash.

---

### Task 1: Collect a user's visits and build slim items

**Files:**
- Modify: `py-image-analysis/app/core/job_store.py` (add method after `latest_for_dh`)
- Create: `py-image-analysis/app/core/my_photos.py`
- Test: `py-image-analysis/tests/test_my_photos.py`

**Interfaces:**
- Produces: `JobStore.dh_ids_for_user(step: str, post_user: str, since: str, limit: int) -> List[int]` — distinct non-null `dh_id`s of that step's jobs for `post_user` with `queued_at >= since`, newest job first.
- Produces: `my_photos.list_for_user(post_user: str, since: str, limit: int, jobs, intakes) -> List[Dict[str, Any]]` — items with keys `dh_id, state, ahead, submitted_at, photo_url, reasons (list of {rule, message}), intake_id, challenged`.

- [ ] **Step 1: Write failing tests** in `tests/test_my_photos.py`, reusing `check`, `done`, `jobs` helpers/fixtures from `tests/test_visit_check.py` (import them by name like that file does). Tests, each asserting on `list_for_user(...)` output:
  - `test_waiting_job_is_listed_as_checking`: a waiting intake job (`post_user="ravi.k"`, `dh_id=1`) -> one item, `state == "checking"`, `ahead == 0`, `intake_id is None`, `photo_url == job source_url`.
  - `test_refused_check_carries_reasons_and_our_photo_url`: seeded `reupload` check for `dh_id=2` -> `state == "refused"`, `reasons` non-empty, `photo_url == f"/api/v1/intake/{intake_id}/photo"`.
  - `test_accepted_check_has_no_reasons`: `reasons == []`.
  - `test_other_users_visits_are_not_listed`.
  - `test_visit_with_job_and_check_is_listed_once`.
  - `test_empty_user_has_no_items` (returns `[]`).
  - `test_challenge_release_job_does_not_duplicate`.
  - `test_url_subject_job_without_dh_id_is_skipped`.
- [ ] **Step 2: Run** `pytest tests/test_my_photos.py -v` — Expected: FAIL (module not found).
- [ ] **Step 3: Implement** `JobStore.dh_ids_for_user` (single SELECT DISTINCT-style over `pipeline_jobs`, parameterised, ordered by `MAX(job_id) DESC`) and `list_for_user`: union of `dh_ids_for_user("intake", ...)` and `{r["dh_id"] for r in intakes.all(limit=limit, since=since, post_user=post_user) if r["dh_id"]}`, order by newest activity, truncate to `limit`, call `visit_status(dh_id, jobs, intakes)` per id, drop `not_seen`, map to the item keys. `submitted_at` = job `queued_at` else check `checked_at`. `reasons` only when `state == "refused"`, wording from `REUPLOAD_RULES` as `_answer_visit` does. `photo_url` per Global Constraints (our route only when `get_intake_photo_store().have([intake_id])` is true).
- [ ] **Step 4: Run** `pytest tests/test_my_photos.py -v` — Expected: PASS.
- [ ] **Step 5: Commit** `git add -A py-image-analysis && git commit -m "feat(intake): list a user's submitted photos incl. in-process"`

### Task 2: The route, schema and Postman entry

**Files:**
- Modify: `py-image-analysis/app/models/schemas.py` (add `MyPhoto`, `MyPhotosResponse` after `VisitPhotoCheck`)
- Modify: `py-image-analysis/app/api/v1/endpoints/intake.py` (add route after `visit_photo_saved`)
- Modify: `docs/postman/retailcrm-app-visit-photo-check.postman_collection.json` (new request "My photos" beside "My recent checks")
- Test: `py-image-analysis/tests/test_my_photos_api.py`

**Interfaces:**
- Consumes: `my_photos.list_for_user` (Task 1).
- Produces: `GET /api/v1/intake/mine?post_user=&since=&limit=` -> `MyPhotosResponse(items: List[MyPhoto])`; `MyPhoto` has the Task 1 item keys, `reasons: List[IntakeReason]`.

- [ ] **Step 1: Write failing API tests** (follow `tests/test_comparison_api.py` / `test_review_api.py` client style): `test_mine_returns_items` (200, shape has exactly the `MyPhoto` fields, no `answer`/`dealer_name`/`queue_state`), `test_mine_empty_post_user_is_400`, `test_mine_no_record_db_is_503`, `test_mine_unknown_user_is_empty_list`, `test_mine_default_window_is_seven_days` (a check 8 days old is absent).
- [ ] **Step 2: Run** `pytest tests/test_my_photos_api.py -v` — Expected: FAIL (404 route).
- [ ] **Step 3: Implement** `async def my_photos(post_user: str = Query(...), since: Optional[str] = None, limit: int = Query(50, ge=1, le=200)) -> MyPhotosResponse` in `intake.py`, running `list_for_user` through `run_in_threadpool`; default `since` = now minus 7 days in the same timestamp format `_now()` in `job_store.py` uses. Docstring states the status table and that it writes nothing. Add the Postman request mirroring "My recent checks" (same variables).
- [ ] **Step 4: Run** `pytest tests/test_my_photos.py tests/test_my_photos_api.py tests/test_visit_check.py -v` — Expected: PASS. Then run `pytest tests/test_intake_challenge.py -v` in isolation (suite is flaky on shared Postgres, per project notes) — Expected: PASS.
- [ ] **Step 5: Commit** `git add -A py-image-analysis docs && git commit -m "feat(api): GET /intake/mine slim photo list for the app"`
