**Image analysis and fraud detection review — 26 October 2026**

The system has a useful foundation, but I would not approve it as a dependable production fraud-control pipeline yet. Image matching combines content hashes, local pixel alignment, embeddings, contextual evidence, configurable rules, and human review. The main problems are how decisions, failures, and repeated submissions move between those layers. Several ordinary situations produce incorrect approvals, missing work, or stale construction readings.

Reviewed working tree: commit `3ee5821`, including the existing uncommitted Gemini/spend-meter changes. No application code, settings, live records, or deployment was changed by this review. The added files are this report and the isolated reproduction probes beside it.

**Verification results**

| Check | Result | Meaning |
|---|---|---|
| Python suite with record, CRM, and stage hosts isolated | **1,927 passed, 1 failed, 473 skipped, 17 deselected** | Good unit coverage; not a clean suite and not database integration coverage |
| Frontend tests | **68 passed across 10 files** | Existing component/helper coverage passes |
| Frontend production build | **Passed, native exit code 0** | TypeScript check and Vite build succeed; main JS chunk is about 648 kB before gzip |
| Python dependency consistency | **Passed** | `pip check` reports no conflicts; installed versions match `requirements.txt` |
| Focused audit probes | **10 reproduced cases** | Passing probes demonstrate the problematic current behavior; they are not acceptance tests |
| PostgreSQL integration / deployment | **Not verified** | Docker CLI is installed, but its local engine is unavailable; live infrastructure was not used as a test target |
| Paid model evaluation | **Not run** | Existing repository evidence was examined; no fresh accuracy claim is made |

The first broader run had two failures: the PPE assertion and an account-kind background-thread test. The latter passed in isolation and in the full rerun with the CRM host explicitly isolated. Treat it as a test-isolation/concurrency concern rather than a confirmed product regression. The stable failure is `tests/test_judgement.py:367`: it expects `ppe == "not_worn"`, although `verdict_model.py:365` explicitly retires that field and derives safety through `safety_compliance`. Update that test to the current contract; do not restore a retired field just to make it green.

Tests ran on the installed Python **3.14.6** and Node **24.18.1**. The Dockerfile uses Python **3.12**, so the passing local checks do not establish container-build compatibility. Fraud-module JavaScript also has `checkJs: false`; a successful TypeScript build does not validate every JSX API contract.

**Prioritized findings**

1. **P1 — Sensitive API actions have no application authentication or authorization.** [review.py:694](../../py-image-analysis/app/api/v1/endpoints/review.py#L694), [main.py:249](../../py-image-analysis/app/main.py#L249), [images.py:174](../../py-image-analysis/app/api/v1/endpoints/images.py#L174). A request without an Authorization header reaches the review mutation and returns HTTP 200 in the isolated probe. Reviewer identity is caller-supplied. Rule publication, queue controls, and destructive image operations similarly lack an authorization dependency. Frontend token attachment does not enforce access on the server. Add server-side identity verification and role/ownership checks, and derive the reviewer from that identity. An external gateway could reduce exposure, but its enforcement was not established from this checkout; direct access to this app remains unprotected.

2. **P1 — Intake outages pass the gate and are not retried as intake failures.** [intake_gate.py:160](../../py-image-analysis/app/core/intake_gate.py#L160), [embedding_service.py:678](../../py-image-analysis/app/services/embedding_service.py#L678), [main_api.py:421](../../py-image-analysis/app/api/v1/main_api.py#L421). An intake 429 or 503 becomes `IntakeResult(status="error", verdict=None)`. Ingest only tests `reupload_required`, so it returns success; the probes reproduced `status="success", rate_limited=False` for both errors. Deferred ingest also sets `door_answered=True` after an error, causing the worker to skip the gate. Keep unavailable distinct from accepted and rejected; retry 429/temporary failures, and only set `door_answered` after a valid decision or an explicit authorized override. The existing test `test_a_failed_check_lets_the_image_through` currently enshrines this unsafe behavior.

3. **P1 — An old approval for an image can clear a new fraudulent visit.** [step_verdict.py:129](../../py-image-analysis/app/core/step_verdict.py#L129), [review_record.py:726](../../py-image-analysis/app/core/review_record.py#L726). Jobs identify visits, but review decisions identify only the image hash. Reusing previously approved bytes on another account finds the old approval; `run_verdict` returns `cleared` even when the new check says `fraud`, with no new review. This was reproduced. Keep deduplicated image assets keyed by content hash, but key submissions, verdicts, approvals, and pipeline state by a visit/submission ID. An approval for one filing must not authorize future filings of that asset. Related: `candidates.py:348` removes the query URL entirely, so multiple visits reusing the exact same URL cannot be represented as distinct candidates by that path.

4. **P1 — Deferred jobs trust the previous decision after downloading different bytes.** [step_intake.py:48](../../py-image-analysis/app/core/step_intake.py#L48), [step_intake.py:60](../../py-image-analysis/app/core/step_intake.py#L60), [main_api.py:431](../../py-image-analysis/app/api/v1/main_api.py#L431). The request checks one download and queues its image ID. The worker fetches the URL again, never compares the new content hash with the checked content, and passes `with_intake=False` when `door_answered` is set. The probe supplied different bytes and reproduced this bypass. Persist an immutable object/version and expected content hash; verify it in the worker and recheck or hold changed content. This also makes delayed execution and expiring URLs predictable. The worker currently also ignores the supplied custom image ID when calling `ingest_image`, so deferred custom-ID behavior differs from synchronous ingest.

5. **P1 — Workflow-page approvals write the wrong decision record.** [WorkflowPage.jsx:754](../../react-image-analysis/src/modules/fraud/pages/WorkflowPage.jsx#L754), [compare.py:1128](../../py-image-analysis/app/api/v1/endpoints/compare.py#L1128), [floor_stage_source.py:180](../../py-image-analysis/app/core/floor_stage_source.py#L180). “HO approves it” calls the pair-approval endpoint, which updates `image_approvals`; the queue's open `image_reviews` row remains undecided and continues vetoing stage detection. A pair-endpoint probe confirms it does not invoke the photo-review decision. The screen also calls `settle(true)` after a failed write. Use `decideReview` for a queued photo review, require its note, refresh authoritative workflow state, and advance only after the decision succeeds. Preserve pair approvals as a separate operation when no photo review is involved.

6. **P1 — A valid first photo with no comparison candidates cannot produce its stage reading.** [step_verdict.py:138](../../py-image-analysis/app/core/step_verdict.py#L138), [floor_stage_source.py:145](../../py-image-analysis/app/core/floor_stage_source.py#L145), [step_stage.py:43](../../py-image-analysis/app/core/step_stage.py#L43). Verdict clears the photo and queues stage, but the stage eligibility query starts from `image_comparisons`. Zero candidates means zero comparison rows. Stage finishes normally with zero readings and no retry. This was reproduced; an HO approval without a comparison has the same structural limitation. Store a durable submission-level verdict even when no pair exists, and derive stage eligibility from it plus the review decision. Pair evidence should be optional.

7. **P1 — Reopening or rejecting a photo review leaves an existing stage reading active.** [review.py:770](../../py-image-analysis/app/api/v1/endpoints/review.py#L770), [review.py:878](../../py-image-analysis/app/api/v1/endpoints/review.py#L878), [stage_detection.py:318](../../py-image-analysis/app/api/v1/endpoints/stage_detection.py#L318). Only approvals enqueue stage work. Reopen and rejection update review/pipeline state without calling the available `refresh_for_image` reconciliation or scheduling a revocation. The focused probe confirms neither operation triggers stage work. Floor-reading endpoints continue reading persisted rows, and background catch-up adds missing rows rather than retracting invalid ones. Enqueue a durable stage reconciliation for every eligibility-changing decision, including reopening, and exclude revoked readings while reconciliation is pending.

8. **P1 — A failed review creation is marked finished with no reviewer work item.** [step_verdict.py:155](../../py-image-analysis/app/core/step_verdict.py#L155), [queue_worker.py:233](../../py-image-analysis/app/core/queue_worker.py#L233). `_open_review` can fail, but the verdict step returns a normal `StepResult(None, "in_review")`; the worker finishes the job. The photo is then absent from the review queue and has no automatic retry. Reproduced with a failed review write. Raise `StepFailure` until the idempotent review row exists, or commit the review and queue transition atomically. Similarly, `_add_stage_job` at `review.py:799` suppresses enqueue failures after approval; a transactional outbox would make both transitions recoverable.

9. **P1 — Synchronous database work still blocks the API event loop during ingest.** [embedding_service.py:428](../../py-image-analysis/app/services/embedding_service.py#L428), [embedding_service.py:839](../../py-image-analysis/app/services/embedding_service.py#L839), [intake_reuse.py:499](../../py-image-analysis/app/core/intake_reuse.py#L499). Release/history reads, intake recording, and some CRM identity reads are called directly from async functions. A simulated 200 ms release lookup delayed a 10 ms heartbeat to about 202 ms. Real connection/pool/query waits can last seconds, blocking health checks and other queues in the same process. Move all synchronous I/O to bounded thread work or an async database layer; isolate the workers from the API process. FastAPI does not automatically offload directly called utility functions: [official concurrency documentation](https://fastapi.tiangolo.com/async/#other-utility-functions).

10. **P1 — URL protection has a DNS check/use gap.** [image_fetch.py:95](../../py-image-analysis/app/core/image_fetch.py#L95), [image_fetch.py:192](../../py-image-analysis/app/core/image_fetch.py#L192), [image_fetch.py:199](../../py-image-analysis/app/core/image_fetch.py#L199). The guard resolves and validates addresses, then HTTPX independently connects using the hostname. A changed DNS answer can therefore direct the later request to an address that was not checked. The default host allowlist is empty. This is a source-level security finding, not a live exploit test. Enforce trusted source hosts, connect only to validated addresses while preserving hostname/TLS validation, reapply protection on redirects, and enforce network egress restrictions. See [OWASP SSRF prevention guidance](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html).

11. **P2 — Corpus search transfers every vector to Python for every search.** [vector_store_pg.py:429](../../py-image-analysis/app/core/vector_store_pg.py#L429), [vector_store_pg.py:473](../../py-image-analysis/app/core/vector_store_pg.py#L473). Batching bounds peak memory but does not reduce database traffic or total work. At 1536 float32 dimensions, 100,000 vectors mean **614.4 MB of raw vector data per full search**, excluding metadata/protocol overhead; 132,000 mean about **811 MB**. Several fraud paths perform multiple searches. Move retrieval into PostgreSQL/indexed vector search, retain exact verification for shortlisted evidence, and measure retrieval recall as well as latency. The existing [pgvector plan](../pgvector_plan.md) recognizes this gap, but the inspected implementation still scans. No production latency estimate was measured in this review.

**Architecture assessment**

The durable PostgreSQL job table, atomic `SKIP LOCKED` claims, bounded retry count, distinct rate-limit handling, versioned verdict rules, metadata-rich evidence, and local copy checks are good choices. Separate intake/verdict/stage queues also prevent one queue's serial job from being the only path through the system. These foundations can be retained.

The central design change should separate **image assets** from **visit submissions**. An image hash is suitable for caching expensive analysis. It is insufficient as the identity of an approval, a fraud accusation, or a construction-progress observation. A practical model is `image_asset -> visit_submission -> verdict_run -> review_decision`, with stage eligibility derived from the submission's current decision. Preserve decision history rather than allowing a later filing to reuse or overwrite the earlier filing's workflow state.

Decision changes should atomically write durable follow-up work. Use an outbox or a database transaction for the review/pipeline/job portion; make stage materialization and revocation idempotent. Require explicit outcomes such as `accepted`, `rejected`, `unavailable`, and `insufficient_evidence`. A missing answer must not become acceptance merely because it is not rejection.

Further operational risks identified in the code:

| Situation | Current limitation | Required hardening |
|---|---|---|
| A job runs longer than 900 seconds | `job_store.py:456` reclaims rows by initial `started_at`; other step workers run this sweep, and there is no per-job heartbeat/claim token | Heartbeats, attempt ownership/fencing, and bounded total runtime; prevent an old attempt from finishing a newer claim |
| A deployment overlaps an old process | `queue_lease.py:46` lets a new process take the process lease; already-running work is not fenced | Treat the process lease as scheduling coordination, not sufficient ownership protection for individual jobs |
| A source row receives its image later or commits out of ID order | `visit_db.py:2161` / `feeder.py:219` advance only by `dh_id` | Establish an immutable append-only upstream contract, or use update/event cursors plus an overlap/reconciliation window |
| The review table cannot be prepared/read | `floor_stage_source.py:294` falls back to a query without the review veto when `_ensure_reviews` fails | Fail stage eligibility closed and retry rather than removing a control during an outage |
| The embedding model changes but vector width stays the same | Vector rows/search filter by namespace and dimension, not embedding model/version | Version the embedding space and preprocessing contract; refuse mixed-space search or re-embed explicitly |
| API load, workers, maintenance, and CRM timeouts overlap | They share the API process and small pools | Separate worker deployment, bounded concurrency, queue age/lag alerts, pool metrics, and failure/retry dashboards |
| Callers use legacy `/fraud` versus queued verdicts | The legacy service still uses similarity thresholds directly while the queue uses copy checks and verdict rules | Route both through the same decision service or explicitly retire the legacy decision endpoint |

These are source-derived risks; multi-process crash recovery, delayed source updates, and production load were not exercised against a database in this review.

**Image-analysis and fraud-quality assessment**

The copy-detection design is substantially stronger than cosine similarity alone. Exact hashing catches unchanged files, local alignment checks edited copies, several candidate sources reduce dependence on geographic proximity, and deterministic rules keep the model from owning every decision. The code also distinguishes missing evidence in several responses and has protections against model truncation and malformed output.

That does not establish dependable fraud accuracy. Repository measurements in [near_copy.md](../near_copy.md) report 594/600 edited copies and zero false matches in the documented comparison sets, but explicitly say the earlier tuning/validation photos were not held out. The later 358 honest-pair evaluation and five AI edits provide additional, limited evidence. These are recorded past measurements, not results rerun in this audit.

The [tamper evaluation](../tamper_check.md) records missed AI edits and stamp alterations. `tamper_check_enabled` and `tamper_ask_model` default to false (`config.py:510` and `:515`), and the AI-picture-shape rule defaults to disabled. The system therefore must not be described as a general detector of AI-generated imagery, arbitrary editing, forged timestamps, or whether a person genuinely visited the site. A convincing new photograph of the wrong place and a copied photograph are different detection problems.

Before making an accuracy commitment, evaluate the **complete workflow**, including candidate retrieval, on separately labeled visits split by site/account and time. Include new sites, same-view legitimate repeat visits, shared banners, low light, blur, rotations/crops/compression, screenshots, changed timestamps, missing GPS, cross-account reuse, and originals absent from the corpus. Report precision/recall by fraud type, false accusations per 1,000 genuine visits, abstention rate, review workload, retrieval recall, and latency/cost. Treat fixed confidence values and similarity scores as evidence scores until calibrated. Evaluation in deployment-like conditions is also the emphasis of [NIST AI RMF Measure 2](https://airc.nist.gov/airmf-resources/airmf/5-sec-core/).

**Workflow coverage and limits**

| Workflow or variation | Review result |
|---|---|
| Ordinary ingestion, matching, rules, local image checks | Extensive existing unit coverage passes |
| Corrupt/oversized images, model truncation, retries | Existing suites inspected/run; live provider behavior not exercised |
| Intake 429/503 | Confirmed gate bypass; finding 2 |
| URL content changes between request and worker | Confirmed unchecked payload; finding 4 |
| Same photo filed again after approval | Confirmed old approval wins; finding 3 |
| First/new-site photo without candidates | Confirmed stage dead end; finding 6 |
| Fraud flagged while review creation fails | Confirmed no automatic retry; finding 8 |
| Approve from Workflow screen | Pair decision does not settle photo review; finding 5 |
| Reopen/reject an already staged photo | Confirmed no revocation scheduled; finding 7 |
| Missing coordinates or unread historical photos | Code can continue with gaps; downstream must distinguish lack of evidence from proof of a genuine visit |
| Restart, lease loss, long jobs, real SQL schemas, concurrent writes | Integration coverage remains outstanding |
| Large corpus / burst traffic | Full scan is confirmed; load capacity is not established |

The first remediation pass should address authentication, intake fail-open behavior, submission identity, and payload integrity. Next fix the review/stage transitions and retry boundaries together, with database-backed end-to-end tests for approval, reversal, repeated filings, and zero-candidate uploads. Then separate worker execution and replace full-corpus transfer before scaling the corpus. Image-model tuning should follow these correctness fixes so its evaluation measures the system users will actually run.

The companion [reproduction probes](2026-10-26-reproductions.py) use mocked external dependencies and make no paid model calls. They deliberately assert the current problematic outcomes. Run from the repository root with:

```powershell
& .\py-image-analysis\venv\Scripts\python.exe -m pytest `
  docs/audits/2026-10-26-reproductions.py --rootdir . `
  -o python_files=2026-10-26-reproductions.py -q -s
```

This audit provides concrete reasons to withhold a production-readiness sign-off. It does not claim exhaustive proof that every possible input, deployment, or workflow is safe.

