# Reupload Status Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Report reupload attempts, remaining attempts and deadline per visit on `/intake/mine`, and add `GET /intake/visit/{dh_id}/previous` for pre-filling the reupload screen.

**Architecture:** Derive everything from existing records: a visit's attempts are its distinct photo links across intake jobs (not challenge-released) and intake checks; the clock starts at the visit's first refusal. Pure read; the Node upload routes are untouched.

**Tech Stack:** FastAPI, Pydantic, Postgres via `app.core.record_db`, pytest (venv at `py-image-analysis/venv`, run `venv/Scripts/python.exe -m pytest`).

**Spec:** `docs/superpowers/specs/2026-11-02-reupload-status-design.md`

## Global Constraints

- Settings in `app/config.py`: `reupload_max_attempts: int = 3`, `reupload_window_minutes: int = 60` (env `REUPLOAD_MAX_ATTEMPTS`, `REUPLOAD_WINDOW_MINUTES`). Also in config-manager (Soumya's call, 2026-11-02): add `"REUPLOAD_MAX_ATTEMPTS": "reuploadMaxAttempts"` and `"REUPLOAD_WINDOW_MINUTES": "reuploadWindowMinutes"` to `CONFIG_KEYS` in `app/core/config_manager.py` AND a row each in `setup/db_scripts/global_config.sql` (values 3 and 60), as that file's comment requires. The in-code defaults stay as the fallback when a key is missing. `tests/test_config_manager.py` must stay green (it checks every `CONFIG_KEYS` name is a real Settings field).
- `used` = distinct photo links - 1 (never negative); the clock starts at the earliest refused check's `checked_at` for the `dh_id`.
- `allowed` = latest state is `refused` AND `remaining > 0` AND now < `deadline`.
- No writes, no model calls, no change to existing response shapes except the additive `reupload` key on `MyPhoto`.
- Commits: one line, conventional, no AI attribution (user CLAUDE.md); push `dev` to remote `uzi-image-analysis` after each; stage only own files.

## Review Focus

- Visit never refused: `deadline` null, `allowed` false, `used` 0.
- Same link filed twice: counts once.
- Challenge-released job (`meta.released_by == "challenge"`) does not add an attempt.
- Window expired with attempts left: `allowed` false.
- `/previous` for a visit with no earlier attempt and for an unknown visit (404).

---

### Task 1: Settings and the reupload computation

**Files:**
- Modify: `py-image-analysis/app/config.py` (two settings near `visit_check_wait_s`), `py-image-analysis/app/core/config_manager.py` (two `CONFIG_KEYS` rows), `py-image-analysis/setup/db_scripts/global_config.sql` (two value rows), `py-image-analysis/app/core/job_store.py` (add `photo_links_for_dh`)
- Create: `py-image-analysis/app/core/reupload.py`
- Test: `py-image-analysis/tests/test_reupload.py`

**Interfaces:**
- Produces: `JobStore.photo_links_for_dh(step: str, dh_id: int) -> List[str]` — distinct non-blank `source_url`s of that step's jobs for the visit, excluding challenge-released jobs.
- Produces: `reupload.reupload_state(dh_id: int, state: str, jobs, intakes, settings, now: Optional[datetime] = None) -> Dict[str, Any]` with keys `is_reupload: bool, used: int, max: int, remaining: int, deadline: Optional[str], allowed: bool`. `state` is the visit's current state from `visit_status`.

- [ ] **Step 1: Write failing tests** (reuse `check`, `jobs` from `tests/test_visit_check.py`, `queue` pattern from `tests/test_my_photos.py`; pass `now=` explicitly): `test_never_refused_has_no_deadline` (job only -> `used 0, deadline None, allowed False`); `test_first_refusal_starts_the_clock_and_allows_reupload` (refused check at T, now = T+10min, one link -> `used 0, remaining 3, deadline == T+60min, allowed True, is_reupload False`); `test_second_photo_is_a_reupload_and_uses_one` (two links -> `used 1, remaining 2, is_reupload True`); `test_same_link_twice_counts_once`; `test_challenge_released_job_is_not_an_attempt`; `test_three_reuploads_leave_none` (4 links, state `refused` -> `remaining 0, allowed False`); `test_window_expired_is_not_allowed` (now = T+61min, attempts left -> `allowed False`); `test_accepted_is_not_allowed`.
- [ ] **Step 2: Run** `venv/Scripts/python.exe -m pytest tests/test_reupload.py -q` — Expected: FAIL (module not found).
- [ ] **Step 3: Implement** the two settings, `photo_links_for_dh` (SELECT DISTINCT `source_url` over `pipeline_jobs` for the step and `dh_id`, filtering `meta` in Python as `latest_for_dh` does) and `reupload_state`: links = union of job links and `intakes.all(dh_id=dh_id, limit=200)` `source_url`s (blank ignored); first refusal = min `checked_at` among rows with `verdict == "reupload"`; deadline = that + `reupload_window_minutes`, formatted `%Y-%m-%d %H:%M:%S`.
- [ ] **Step 4: Run** the same command — Expected: PASS.
- [ ] **Step 5: Commit** `git add <own files> && git commit -m "feat(intake): reupload attempts and deadline from existing records"`

### Task 2: `/mine` block, previous-attempt route, docs

**Files:**
- Modify: `py-image-analysis/app/core/my_photos.py` (add `reupload` to each item), `py-image-analysis/app/models/schemas.py` (`ReuploadInfo`, `MyPhoto.reupload`, `PreviousAttempt`), `py-image-analysis/app/api/v1/endpoints/intake.py` (route), `docs/app-handover-my-photos.md`, `docs/postman/retailcrm-app-visit-photo-check.postman_collection.json`
- Test: `py-image-analysis/tests/test_my_photos.py` (extend), `py-image-analysis/tests/test_reupload_api.py`

**Interfaces:**
- Consumes: `reupload_state` (Task 1); `get_visit_db().filed_between(dh_id - 1, dh_id, 1)` -> `VisitDetail` (as `_saved_visit` uses it); `names_for(rows)` for the dealer name.
- Produces: `GET /api/v1/intake/visit/{dh_id}/previous` -> `PreviousAttempt(dh_id, attempt: int, dealer_id, dealer_name, visit_date, location, latitude, longitude, remarks, photo_url, reasons: List[IntakeReason], reupload: ReuploadInfo)`; `previous` fields are null when the visit has had no earlier attempt.

- [ ] **Step 1: Write failing tests:** extend `test_my_photos.py` — every item has a `reupload` dict with the six keys; a refused item inside the window has `allowed True`. New `test_reupload_api.py` (client style of `tests/test_my_photos_api.py`, CRM faked via `monkeypatch` of `get_visit_db`): `test_previous_returns_visit_details_and_reasons`, `test_previous_for_unknown_visit_is_404`, `test_previous_with_no_earlier_attempt_has_null_photo_and_no_reasons`, `test_previous_needs_the_record_db_503`, `test_previous_carries_the_same_reupload_block_as_mine`.
- [ ] **Step 2: Run** `venv/Scripts/python.exe -m pytest tests/test_my_photos.py tests/test_reupload_api.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement** the models, the `reupload` key in `my_photos._item` (call `reupload_state` with the item's state; settings from `get_settings()`), and the route (404 when the CRM has no visit, 503 without record db; `attempt` = `used + 1`; photo and reasons from the visit's latest refused check, else null). Update the handover doc (new section 5b with the block and the previous call, plus the limits) and add a Postman request with tests.
- [ ] **Step 4: Run** `venv/Scripts/python.exe -m pytest tests/test_reupload.py tests/test_my_photos.py tests/test_my_photos_api.py tests/test_reupload_api.py tests/test_visit_check.py tests/test_job_store.py tests/test_db_errors.py -q` — Expected: PASS.
- [ ] **Step 5: Commit** one line, push `dev`.
