# App Photo Check Through the CRM Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Retail CRM app visit photo is filed through the existing Node backend, our pipeline picks it up from `dealerhistory`, and the employee sees the entry check's answer in the app with a CHALLENGE option for a refusal.

**Architecture:** The app files IHB OWNER visits the normal way (`history_version_v7_1` then `createFollowUp_v4`, which puts the photo in `dealerhistory.selfieimage_s3`). Our feeder queues the visit for intake as it does today, now also catching photos that land after their visit row. The app asks `GET /api/v1/intake/visit/{dh_id}` for the answer after submitting, and lists the employee's recent checks from `GET /api/v1/intake?post_user=`; a refusal is challenged through the existing `POST /api/v1/intake/{intake_id}/challenge`, which already releases a feeder-held photo onto the verdict queue.

**Tech Stack:** FastAPI + Postgres record DB + CRM MySQL (py-image-analysis); Flutter + Riverpod + `http` (ssmlretailcrm).

**Spec:** Decided in conversation on 2026-10-28 (option 2: "the app asks us about its `dh_id`"); the decisions are recorded under Global Constraints.

## Global Constraints

- `node-retail-app` is not changed. The photo enters the CRM only through `createFollowUp_v4`.
- The app no longer calls `POST /api/v1/intake` and no longer re-files a visit; only CHALLENGE goes back to the employee, no retake.
- The queue order is unchanged: an app visit waits its turn like any other.
- Feeder look-back: `AUTO_WATCHER_LOOKBACK` = 500 `dh_id`s behind the read position, never behind the position this process started from or "Start from now" moved to; 0 turns it off.
- Visit lookup states, exactly: `not_seen`, `checking`, `accepted`, `refused`, `failed`.
- After submit the app polls the visit lookup every 5 s for at most 60 s, then says the answer will appear under Photo checks. DONE is always available; the check never blocks the visit.
- Photo checks list: the signed-in employee's checks of the last 7 days, newest first, at most 50.
- Tests never touch the live stage tables (conftest schema `uzi_test`).
- py-image-analysis commits go to `dev` and are pushed to `uzi-image-analysis`; app commits go to `dev_soumi_v1` on `origin`. One-line commit messages, no AI attribution.

## Review Focus

1. A photo whose bytes were already checked under another visit writes no new `image_intake` row (the verdict is reused), so a lookup by `dh_id` alone finds nothing; the lookup must follow the intake job's `image_id` and still answer `refused`/`accepted`.
2. The API restarting while a visit is still waiting for its photo: the look-back floor resets to the restart position, so that visit can be missed. Accepted and documented in the feeder docstring.
3. Our API down or slow while the status page polls: the page must stop polling, say so, and let the employee leave with DONE; the visit is already filed.
4. Challenging twice, or opening an already-challenged refusal from the list: the page shows "Challenge sent" and no CHALLENGE button.
5. Rows of other account types near an IHB visit: the look-back must apply the same account filter as the forward read and never queue them.

---

### Task 1: Feeder catches photos that land after their visit row

**Files:**
- Modify: `py-image-analysis/app/core/feeder.py` (`_poll_sync`, `skip_to_now`, new `_late_photos`)
- Modify: `py-image-analysis/app/core/visit_db.py` (new `filed_between` beside `new_since`)
- Modify: `py-image-analysis/app/core/decoy_db.py` (same method)
- Modify: `py-image-analysis/app/core/job_store.py` (`known_subjects`, index)
- Modify: `py-image-analysis/app/config.py` (`auto_watcher_lookback: int = 500`)
- Modify: `py-image-analysis/scripts/postgres_init.sql` (index)
- Test: `py-image-analysis/tests/test_feeder.py`, `py-image-analysis/tests/test_job_store.py`

**Interfaces:**
- Produces: `VisitDatabase.filed_between(low: int, high: int, limit: int = 500) -> List[VisitDetail]` and `DecoyStore.filed_between(...)`: rows with a photo, `low < dh_id <= high`, oldest first, `DB_MIN_DATE` floor applied.
- Produces: `JobStore.known_subjects(step: str, subjects: List[str]) -> Set[str]`: subjects with a job of that step in any state. Backed by `CREATE INDEX IF NOT EXISTS pipeline_jobs_subject ON pipeline_jobs (step, subject)`.

- [ ] **Step 1: Write the failing tests**
  - `test_feeder.py::test_a_photo_filed_after_its_visit_is_fed_on_a_later_poll`: CRM has 101 (no photo) and 102 (photo); poll feeds 102; give 101 a photo; next poll adds one intake job with `dh_id == 101`.
  - `::test_the_look_back_queues_a_visit_once`: two polls after 101 gains its photo add it once.
  - `::test_the_look_back_never_reaches_behind_start_from_now`: rows 50-99 with photos, first poll sets position 99; later polls add nothing for them.
  - `::test_the_look_back_applies_the_account_filter`: a late row of another account type is not queued.
  - `::test_look_back_zero_turns_it_off`.
  - `test_job_store.py::test_known_subjects_counts_every_state`: waiting, done and failed subjects come back; an unknown one does not.
- [ ] **Step 2: Run** `venv/Scripts/python.exe -m pytest tests/test_feeder.py tests/test_job_store.py -q`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.** In `_poll_sync`, before the forward read, call `_late_photos(source, db, old_position)`: read `filed_between(max(floor, old_position - lookback), old_position, lookback)`, drop subjects `known_subjects` returns, apply `visits_of_kind` (not for `decoy`), and add the rest exactly as the forward read does without moving the position. The floor is a per-source dict set on the first poll of the process and by `skip_to_now`.
- [ ] **Step 4: Run** the same command. Expected: PASS. Then run the whole suite.
- [ ] **Step 5: Commit** `fix(feeder): queue visits whose photo lands after the visit row`

### Task 2: Visit lookup by `dh_id` and the employee filter

**Files:**
- Modify: `py-image-analysis/app/core/intake_record.py` (`_where`, `all`, `matching` gain `dh_id`, `post_user`; index on `post_user`)
- Modify: `py-image-analysis/app/core/job_store.py` (`latest_for_dh`; index on `dh_id`)
- Create: `py-image-analysis/app/core/visit_check.py` (`visit_status`)
- Modify: `py-image-analysis/app/api/v1/endpoints/intake.py` (`GET /visit/{dh_id}`, two list filters)
- Modify: `py-image-analysis/app/models/schemas.py` (`VisitPhotoCheck`)
- Modify: `py-image-analysis/scripts/postgres_init.sql`, both Postman collections in `docs/postman/`
- Test: `py-image-analysis/tests/test_visit_check.py`

**Interfaces:**
- Produces: `JobStore.latest_for_dh(step: str, dh_id: int) -> Optional[Dict]`.
- Produces: `visit_status(dh_id: int, jobs, intakes) -> Dict` with keys `state`, `ahead`, `row` (an `image_intake` row or None), `message`.
- Produces: `GET /api/v1/intake/visit/{dh_id}` returning `VisitPhotoCheck {dh_id, state, ahead, message, reasons: List[IntakeReason], check: Optional[IntakeCheck]}`. `reasons` carries the employee wording from `REUPLOAD_RULES`; `check` carries `intake_id`, `source_url`, the model's answers and the challenge fields.
- Produces: `GET /api/v1/intake?post_user=<emp_id>&dh_id=<n>` filters.

- [ ] **Step 1: Write the failing tests** in `test_visit_check.py`: `not_seen` with no job and no check; `checking` with `ahead == 2` for a waiting job behind two others; `refused` for a done job whose image's latest check is `reupload`, carrying that row's `intake_id`; `accepted` for an `accept` check; `failed` for a failed job; a check written under the app's own `dh_id` with no job answers from the check; Review Focus 1: a done job whose image was checked under a different `dh_id` still answers `refused`; the route returns the reasons' wording and `challenged` true after a challenge; `GET /intake?post_user=` returns only that employee's rows.
- [ ] **Step 2: Run** `venv/Scripts/python.exe -m pytest tests/test_visit_check.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.** Job first (newest intake job for the `dh_id`): waiting/running → `checking`; failed → `failed`; done → the latest check of the job's `image_id`, falling back to the latest check with this `dh_id`. No job → the latest check with this `dh_id`, else `not_seen`. A check's verdict decides `accepted`/`refused`; a done job with no check uses its outcome (`held`, `rejected_local` → refused; `queued_fraud` → accepted).
- [ ] **Step 4: Run** the tests, then the whole suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat(intake): look up a CRM visit's photo check by dh_id`, then push `dev`.

### Task 3: App files IHB visits normally and shows the answer afterwards

**Files (ssmlretailcrm):**
- Modify: `lib/shared/constants/api_constants.dart` (`PhotoCheckApiConstants.intakeVisitUrl(dhId)`)
- Modify: `lib/features/visit_plan/data/services/photo_check_service.dart` (drop `checkPhoto`, `lookupIntakeId`; add `visitCheck`, `myChecks`; `challenge` takes an `intakeId`)
- Modify: `lib/features/visit_plan/state/visit_submit/tmt_visit_submit_provider.dart` (drop the file-first branch and its helpers; IHB visits return the filed `dh_id`)
- Modify: `lib/features/visit_plan/presentation/screens/photo_check_result_page.dart` (becomes the polling status page)
- Modify: `lib/features/visit_plan/presentation/screens/tmt_visit_submit_page.dart` (`_runSubmit` opens the status page, then the usual result dialog)

**Interfaces:**
- Produces: `PhotoCheckService.visitCheck(String dhId) -> Future<VisitPhotoCheck>`; `VisitPhotoCheck {state, message, ahead, result: PhotoCheckResult?}`; `state` is one of the five server states plus `unreachable`.
- Produces: `PhotoCheckResult.fromCheck(Map check, List reasons)`, with `intakeId`, `photoUrl`, `challenged`, `challengeReason`, `dhId`, `dealerName`, `checkedAt` added.
- Produces: `PhotoCheckResultPage({required String dhId, String accountTitle, String dealerId, String imageBase64, PhotoCheckResult? initialResult})`.

- [ ] **Step 1:** Re-read the three app files and the page's call sites (no Flutter SDK on this machine, so no compile; every symbol is checked by hand against its definition).
- [ ] **Step 2:** Implement the service and constants changes.
- [ ] **Step 3:** Replace the file-first branch: an IHB OWNER visit goes through `NetworkManager.submitTmtVisit` like every other visit, and the provider returns `ReturnValue(model: FiledVisit(dhId))`.
- [ ] **Step 4:** Rework the page: polls every 5 s for at most 60 s; accepted shows the steps and the site status; refused shows the steps and CHALLENGE; challenged shows "Challenge sent"; unreachable/timeout explains and offers CHECK AGAIN; DONE always.
- [ ] **Step 5:** `grep` the app for every removed symbol (`checkPhoto`, `lookupIntakeId`, `retakePhotoAndCheck`, `recheckPhoto`, `finishFiledVisit`, `discardRefusedPhoto`, `PhotoCheckPageAction`) and confirm no call site is left.
- [ ] **Step 6: Commit** `feat(visit): check the IHB site picture after the visit is filed`

### Task 4: Photo checks list in the side menu

**Files (ssmlretailcrm):**
- Create: `lib/features/visit_plan/presentation/screens/photo_checks_page.dart`
- Modify: `lib/shared/utils/PageNavigator.dart` (`NavigationPage.PHOTO_CHECKS`)
- Modify: `lib/features/sideMenuBar/state/menu_state_provider.dart` (TMT menu item "Photo checks")

**Interfaces:**
- Consumes: `PhotoCheckService.myChecks(String empId) -> Future<List<PhotoCheckResult>?>`, `PhotoCheckResultPage(dhId:, initialResult:)`.

- [ ] **Step 1:** Implement the list: pull to refresh, a row per check (account, date, Accepted / Refused / Challenged, the refusal reason), tap opens the status page for that `dh_id`, empty and error states.
- [ ] **Step 2:** Add the menu item and route; `grep` that the new enum value has a `case`.
- [ ] **Step 3: Commit** `feat(visit): list recent site picture checks with challenge`, then push `dev_soumi_v1`.
