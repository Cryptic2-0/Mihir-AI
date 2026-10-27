# Revalidation and implementation — 26 October 2026

The principal correctness findings in the [system review](2026-10-26-system-review.md) were required fixes. They were rechecked against the newer code before implementation. This patch addresses findings 1–10 and the repeated-URL case in finding 3. The original finding 11 needs qualification: indexed pgvector retrieval was already implemented after the reviewed commit. The isolated checkout includes the newer HNSW fix at `efa7979`; this patch does not replace that work.

Implementation is in `C:\Users\soumya.sarkar\AppData\Local\Temp\fraud-hardening-20261026`, on `fix/fraud-workflow-hardening`. Changes are uncommitted. The original checkout, its environment files, live databases, and intake processes were not modified by this remediation. The user's pre-existing Gemini/spend-meter edits were copied into the isolated checkout for compatibility and are not remediation changes.

## Confirmed fixes

| Finding | Implemented behavior | Main regression evidence |
|---|---|---|
| Missing backend authorization | Approval requests (review decide/reopen, pair approve/clear) verify the bearer token through the configured CAS profile endpoint. Only `ADMIN` and `SUPER_ADMIN` are allowed; other routes ask for no login (narrowed on 26 October, see below). Reviewer identity comes from CAS. Missing configuration/provider outage fails closed. | `tests/test_auth.py`, `tests/test_review_api.py` |
| Intake provider outage accepted as success | 429/503 stay failures; unavailable checks cannot mark the door answered or enqueue an accepted photo. Retries retain the already-paid scene/vector work. Caller metadata cannot manufacture an intake verdict. | `tests/test_intake_integrity.py`, `tests/test_ingest_async_safety.py` |
| Approval reused across visits | Reviews, durable verdicts, and floor readings use `(image_id, subject)`. A prior visit's approval cannot authorize another visit. Comparison/workflow screens propagate the exact subject; ambiguous comparison histories cannot silently select a review. | `tests/test_submission_review_stage.py`, `tests/test_comparison_api.py`, `tests/test_workflow_scope.py` |
| Repeated URL hidden from matching | A known CRM visit can retrieve earlier filings of the same immutable image from the submission ledger, including the identical URL on another account. Its own visit is excluded. Missing older metadata is not filled from the URL's latest visit. | `tests/test_filing_candidates.py` |
| Deferred content changes / custom IDs | Jobs retain the checked content hash. Workers use the stored original when available and otherwise verify downloaded bytes before reusing the intake decision. Custom image IDs are preserved. | `tests/test_intake_integrity.py`, `tests/test_step_intake.py` |
| Workflow approval writes a pair decision | The workflow decides the scoped photo review, requires a note, rereads the authoritative decision, refreshes the same filing, and advances only after success. Protected evidence images fetch with bearer credentials. | `workflowReview.test.js`, `EvidenceImage.test.jsx` |
| Zero-candidate stage dead end | Every successful verdict writes a submission record, including when there are no comparison pairs. Stage eligibility uses that record and its own review. | `tests/test_submission_review_stage.py` |
| Reversal leaves stage output visible | Approve, reject and reopen atomically enqueue distinct reconciliation events with the review update. Stage APIs check current eligibility before returning readings, including before pagination. | `tests/test_submission_review_stage.py`, `tests/test_stage_reading_pagination.py` |
| Failed review write loses work | Verdict workers fail/retry until the review and durable verdict are saved, preserving incurred cost. Failed stage-event insertion rolls back the human decision. | `tests/test_submission_review_stage.py` |
| Blocking ingest I/O | Synchronous database/history/CRM reads and lazy I/O initialization on the affected async paths run in worker threads. | `tests/test_ingest_async_safety.py`, `tests/test_stage_detection_api.py` |
| DNS check/use gap | Requests connect to validated numeric addresses, preserving HTTP Host and TLS hostname validation. Redirects are rechecked; one overall timeout bounds the download. | `tests/test_image_fetch_security.py` |

The stage list reads batches of keys for eligibility and fetches full JSON payloads only for the requested page. It still scans eligible keys to obtain an exact total across the two databases; this is not a claim of constant-time pagination at arbitrary scale.

## Validation

Tests use a disposable PostgreSQL 18 cluster on loopback port 55439, not the configured application databases. CRM and stage network hosts are deliberately invalid. Model and CAS calls are mocked; no paid model evaluation or live CAS login was performed.

- Final backend suite: **2,517 passed, 34 skipped, 17 deselected**, with one warning, in 295.53 seconds. The skipped tests require pgvector; live/provider tests were excluded. The run includes the latest committed vector changes at `efa7979`.
- Frontend: **90 tests passed**, 12 files. TypeScript and production build passed. The existing bundle-size warning remains (about 652 kB before gzip).
- Focused final backend checks: **108 passed**, covering watcher scheduling, repeated URLs, workflow scope, configuration, ingest queue and verdict routing.
- PostgreSQL integration covers scoped decisions, first-photo stage eligibility, migration preservation/idempotence, decision/event rollback, rejection/reopening and immediate stage hiding.
- The test-only watcher wait now observes completion instead of assuming 120 ms is sufficient on a machine also running intake. The retired PPE assertion was updated to the existing `safety_compliance` contract.

The old `2026-10-26-reproductions.py` remains historical evidence. It intentionally asserts the unsafe pre-fix behavior and is not an acceptance suite for this implementation.

Logs and the portable patch are in `C:\Users\soumya.sarkar\AppData\Local\Temp\fraud-hardening-artifacts-20261026`. `fraud-workflow-hardening.patch` excludes the pre-existing Gemini/spend-meter changes and original audit artifacts. A read-only `git apply --check` verifies applicability against the original checkout; the patch itself has not been applied there.

## Activation requirements

These changes are prepared, not activated in the running intake checkout. Activation changes intake's future error handling and introduces database migrations; it should occur after the current fill finishes or in an agreed maintenance window.

1. Apply/review the isolated changes while preserving concurrent work and the existing Gemini/spend-meter edits. The reviewed base is `efa7979`.
2. Set `CAS_PROFILE_URL` to this environment's full HTTPS CAS `/v1/profile/me` endpoint. The matching config-manager key is `py-image-analysis.v1.casProfileUrl`. Optional `CAS_CA_BUNDLE` / `py-image-analysis.v1.casCaBundle` selects a trusted CA file. Certificate verification stays enabled. Do not copy a token into configuration.
3. Run the idempotent migration against the intended record and stage databases with their normal deployment configuration:

   ```powershell
   python scripts/migrate_submission_scope.py --target record
   python scripts/migrate_submission_scope.py --target stage
   ```

   Historical reviews/readings retain `subject=''`; the migration does not invent visit identities or delete old records. It changes primary keys and takes database locks. Old binaries must not write concurrently during activation, because their `ON CONFLICT (image_id)` contract is superseded. Rolling back to old binaries requires a planned data migration, not simply restarting an old image.

4. Deploy backend and frontend together, retaining the normal queue switches and spending caps. Verify one real CAS admin login, one denied lower-role login, and a scoped review/reversal using nonproduction records before enabling normal processing.

No migration, configuration-manager write, deployment, live database write, process restart, or queue change was performed during this remediation.

## Applied to `dev`, evening of 26 October

The patch was applied onto `4497b4b` (one commit past its base; that commit touches only `scripts/fill_corpus.py`) and reviewed before committing. Changes on top of it:

- **A switched-off review queue holds, it does not retry.** The patch made the verdict step and the legacy worker retry whenever `_open_review` returned False. That function also returns False when `REVIEW_QUEUE_ENABLED` is off or there is no record database, where a retry can never succeed and each attempt pays the judge again. Only a failed write is retried now (`ingest_worker._reviews_kept`; test `test_with_the_review_queue_switched_off_a_flagged_photo_is_held_not_retried`).
- **Design documentation restored.** The patch removed about 260 lines of docstrings, most of them still true: why `reason` is a list, why a NULL decision is the queue, the CHAR(64) padding trap, the index-before-ALTER trap, why `indeterminate` passes the stage gate, why an errored door is neither refused nor accepted. They are back in `review_record.py`, `floor_stage_source.py`, `main_api._ingest_at_the_door`, `workflow_build.py` and `step_verdict.py`, rewritten for per-visit scope.
- **`released_by` label.** After the patch every visit is queued, so a held photograph re-filed as a new visit was labelled `scene_fill` ("the door was never asked") although the door was asked. It is labelled by what happened.

Checked: the pinned-address fetch downloads real S3 visit photos over HTTPS (TLS host check intact) and refuses loopback, metadata and private addresses; the patch's 23 test files pass on the stage test schema (560 passed; the one failure, `test_the_account_kind_label_never_waits_for_the_visit_database`, passes alone, as it has all session); the console's 90 tests and production build pass.

**Scope of the CAS check, narrowed the same evening at Soumya's instruction.** The patch put an administrator login on every `/api/*` and `/v1/*` route through a middleware, and the console refused non-administrators at sign-in. That was wider than asked: a CAS ADMIN or SUPER_ADMIN is required to DECIDE about a photo, nothing else. Now the four approval routes take `Depends(get_principal)` -- `POST /review/{image_id}`, `POST /review/{image_id}/reopen`, `POST` and `DELETE /compare/{comparison_id}/approve` -- and the reviewer on each is the CAS username. The middleware is gone, the console signs in any employee as before, and the Retail CRM app's path is untouched: it files visits into the CRM database, the feeder reads them, and no queue, intake route or read-only screen asks for a login. An unset `casProfileUrl` is a 503 on the approvals only. `tests/test_auth.py` pins the exact list of routes that ask.

## Assessment and remaining limits

The architecture can retain its durable queues, cached image analysis, deterministic copy checks and human review. The new separation between reusable image assets and visit-specific decisions repairs the central workflow flaw. This is a substantial correctness improvement, not a production accuracy or capacity certification.

- A stable visit identity is necessary for repeat-visit isolation. CRM paths supply `dh_id`; requests that omit it retain their existing URL/image fallback identity. Unknown historical filings cannot safely be reconstructed from a mutable URL alone. Repeated-URL detection in this patch uses the new durable ledger and cannot recover missing historical associations.
- The image-level pipeline summary remains an aggregate; scoped verdict/review records are authoritative for decisions. The legacy similarity-only `/fraud` decision path and the retired inline watcher used by benchmark tooling are not equivalent to the current queued verdict workflow.
- Long-running job heartbeat/attempt fencing, late upstream updates behind the ID cursor, embedding-space versioning, worker deployment separation and production load measurement remain architectural follow-ups from the original review. They were not silently folded into this remediation.
- Existing HNSW retrieval improvements are retained. PostgreSQL integration here lacks the pgvector extension, so extension-dependent tests remain skipped. Retrieval recall and filtered-search capacity require an environment with pgvector and representative data.
- Fraud accuracy, false-positive rates, tamper/AI-edit coverage, live provider behavior, Python 3.12 container compatibility and production failure recovery are not established by these local tests. Use a held-out, labeled visit evaluation before making those claims.
