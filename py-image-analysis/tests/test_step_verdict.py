"""The verdict step: the failures it retries, and the one write it must not repeat.

Gemini cannot be made to answer 500 or 429 on demand, so those two paths run the
real check with a stand-in judge client. Everything a real answer decides is
proved live, in tests_live/test_verdict_live.py.
"""
import pytest

from app.config import get_settings
from app.core import fraud_check, step_verdict
from app.core.candidates import Candidate, CandidateSet
from app.core.comparison import Comparison
from app.core.gemini_client import GeminiAPIError
from app.core.fraud_check import FraudCheck
from app.core.pipeline_record import TABLE as PIPELINE_TABLE
from app.core.pipeline_record import PipelineStore
from app.core.review_record import TABLE as REVIEW_TABLE
from app.core.review_record import ReviewStore
from app.core.steps import RateLimited, StepFailure

UPLOAD = "https://example.invalid/visit.jpg"
EARLIER = "https://example.invalid/earlier.jpg"


def _job(**meta):
    return {
        "job_id": 7, "step": "verdict", "subject": "dh:900000001", "image_id": "img-upload",
        "dh_id": 900000001, "source_url": UPLOAD, "dealer_id": "D1", "post_user": "U1",
        "state": "running", "attempts": 1,
        "meta": {"visit_date": "2026-10-01", "latitude": None, "longitude": None,
                 "source": "test", **meta},
    }


def _read(**fields):
    return {"image_usable": True, "primary_subject": "building_under_construction", **fields}


def _one_earlier_photo(link, image_id, **kwargs):
    """What `gather` hands back: the upload and one earlier photo with its 59 answers."""
    return CandidateSet(
        upload=Candidate(index=0, source_url=link, image_id=image_id, dealer_id="D1",
                         visit_date="2026-10-01", fields=_read()),
        candidates=[Candidate(index=1, source_url=EARLIER, image_id="img-earlier",
                              buckets=["same_dealer"], similarity=0.81, same_dealer=True,
                              dealer_id="D1", visit_date="2026-09-01", fields=_read())],
    )


class _NoJobRow:
    """The job store for a job that exists only as a dict here: nothing is running
    under its id, so nothing is kept and the run counts its cost as it always has."""

    def __init__(self):
        self.kept = []

    def remember(self, job_id, key, value, *, cost_usd=0.0, started_at=None):
        self.kept.append((job_id, key, value, cost_usd))
        return False


@pytest.fixture(autouse=True)
def job_rows(monkeypatch):
    """No test here writes to the job table unless it hands the step its own store."""
    rows = _NoJobRow()
    monkeypatch.setattr(step_verdict, "get_job_store", lambda: rows)
    return rows


@pytest.fixture(autouse=True)
def visit_row_has_no_fix(monkeypatch):
    """A job with no position of its own reads its visit row's fix from the CRM.

    That is `step_verdict._fix_for`, and every test here is about something else, so
    it answers "no fix" without touching a database. The test about the fallback
    patches `_fix_for` itself, after this.
    """
    async def no_fix(link):
        return None, None

    monkeypatch.setattr(step_verdict, "_fix_for", no_fix)


@pytest.fixture
def writes(monkeypatch):
    """Every write the step could make, recorded instead of made."""
    seen = {"marks": [], "reviews": [], "saved": [], "judged": 0, "verdicts": []}

    class Verdicts:
        def put(self, record):
            seen["verdicts"].append(record)
            return record

    monkeypatch.setattr(step_verdict, "SubmissionVerdictStore", Verdicts)

    class Pipeline:
        def mark(self, image_id, state, **fields):
            seen["marks"].append((image_id, state))
            return {}

    class Reviews:
        def open(self, record):
            seen["reviews"].append(record)
            return dict(record)

        def get(self, image_id, subject=""):
            return None  # nobody has ruled on it yet

    def compare(left, right, dealer_id=None, **kwargs):
        return Comparison(left_url=left, right_url=right, similarity=0.81,
                          verdict="close", band="close", dealer_id=dealer_id)

    def save(result, reviewer=None, note=None):
        seen["saved"].append(result.right_url)
        return {}

    monkeypatch.setattr(step_verdict, "get_pipeline_store", lambda: Pipeline())
    monkeypatch.setattr(fraud_check, "get_review_store", lambda: Reviews())
    monkeypatch.setattr(fraud_check, "compare_pair", compare)
    monkeypatch.setattr(fraud_check, "save_comparison", save)
    # The judge's own lookups read the configured database; nothing here needs them.
    monkeypatch.setattr("app.core.judgement._door_selfie", lambda *a, **k: False)
    monkeypatch.setattr("app.core.judgement._ai_shape", lambda *a, **k: False)
    return seen


def _judge_failing_with(monkeypatch, status):
    class Judge:
        async def judge(self, brief):
            raise GeminiAPIError(f"Gemini API returned {status}", status_code=status)

    monkeypatch.setattr("app.core.judgement.get_judge_client", lambda: Judge())
    monkeypatch.setattr(fraud_check, "gather", _one_earlier_photo)
    return get_settings().model_copy(update={"judge_enabled": True, "gemini_api_key": "test-key"})


async def test_a_read_error_is_retried(writes, monkeypatch):
    def gather(link, image_id, **kwargs):
        found = CandidateSet(upload=Candidate(index=0, source_url=link, image_id=image_id))
        found.read_errors.append("The corpus-wide match search failed: VectorStoreError: down")
        return found

    async def judge(found, **kwargs):
        writes["judged"] += 1
        raise AssertionError("a check that could not read its candidates must not be judged")

    monkeypatch.setattr(fraud_check, "gather", gather)
    monkeypatch.setattr(fraud_check, "judge_upload", judge)

    with pytest.raises(StepFailure, match="match search failed") as raised:
        await step_verdict.run_verdict(_job())
    assert not isinstance(raised.value, RateLimited)
    assert writes["judged"] == 0
    assert writes["marks"] == [] and writes["reviews"] == [] and writes["saved"] == []


async def test_a_failed_judge_is_retried(writes, monkeypatch):
    settings = _judge_failing_with(monkeypatch, 500)

    with pytest.raises(StepFailure, match="500") as raised:
        await step_verdict.run_verdict(_job(), settings=settings)
    assert not isinstance(raised.value, RateLimited)
    # Nothing is routed, opened or saved on a run that will be made again.
    assert writes["marks"] == [] and writes["reviews"] == [] and writes["saved"] == []


async def test_a_rate_limited_judge_waits(writes, monkeypatch):
    settings = _judge_failing_with(monkeypatch, 429)

    with pytest.raises(RateLimited) as raised:
        await step_verdict.run_verdict(_job(), settings=settings)
    assert raised.value.wait_s == 60.0
    assert writes["marks"] == [] and writes["reviews"] == [] and writes["saved"] == []


def _circle_that_spends(monkeypatch, usd):
    """A circle that bought embeds for `usd` and drew nothing."""
    from app.core.costing import Usage

    async def circle(answer, link, dealer, latitude, longitude, allowance, budget, *args):
        budget.spent_usage = budget.spent_usage + Usage(image_embed_tokens=258, estimated=False)
        assert budget.spent > 0
        usd.append(budget.spent)
        return None

    monkeypatch.setattr(fraud_check, "_circle", circle)


async def test_an_unexpected_error_after_paid_embeds_carries_their_cost(writes, monkeypatch):
    spent = []
    _circle_that_spends(monkeypatch, spent)

    def gather(*args, **kwargs):
        raise RuntimeError("a bug in the candidate scan")

    monkeypatch.setattr(fraud_check, "gather", gather)

    with pytest.raises(RuntimeError) as raised:
        await step_verdict.run_verdict(_job(**_AT))
    assert raised.value.cost_usd == pytest.approx(spent[0])
    assert raised.value.cost_usd > 0


def test_the_failed_verdict_job_records_that_cost(writes, monkeypatch, record_tables):
    """Seen by the daily cap: the worker reads `cost_usd` off any exception."""
    import asyncio

    from app.core.job_store import JobStore
    from app.core.queue_worker import QueueWorker

    class On:
        def enabled(self, step):
            return True

        def cap_inr(self, step):
            return None

    spent = []
    _circle_that_spends(monkeypatch, spent)

    def gather(*args, **kwargs):
        raise RuntimeError("a bug in the candidate scan")

    monkeypatch.setattr(fraud_check, "gather", gather)
    store = JobStore(db=record_tables)
    job = store.add("verdict", subject="dh:900000001", image_id="img-upload",
                    dh_id=900000001, source_url=UPLOAD, dealer_id="D1",
                    meta={"visit_date": "2026-10-01", **_AT})
    worker = QueueWorker("verdict", step_verdict.run_verdict, store=store, switches=On(),
                         settings=get_settings(), boundary=lambda: "2000-01-01 00:00:00")

    assert asyncio.run(worker.tick()) == "retry"
    assert store.get(job["job_id"])["cost_usd"] == pytest.approx(spent[0])


async def test_a_retry_buys_no_embeds_of_its_own(monkeypatch):
    """The first run had the allowance; a re-run (it carries the last error) judges
    against what the corpus already holds."""
    allowances = []

    async def check(image_id, **kwargs):
        allowances.append(kwargs["embed_allowance"])
        return FraudCheck(image_id=image_id, message="nothing came back flagged")

    monkeypatch.setattr(step_verdict, "check_fraud", check)
    monkeypatch.setattr(step_verdict, "_mark", lambda *a, **k: None)
    settings = get_settings().model_copy(update={"auto_watcher_max_embeds": 7})

    await step_verdict.run_verdict({**_job(), "last_error": ""}, settings=settings)
    await step_verdict.run_verdict({**_job(), "last_error": "rate limited"}, settings=settings)

    assert allowances == [7, 0]


@pytest.fixture
def head_office(record_tables, monkeypatch):
    """The review queue and the pipeline cursor on the test schema."""
    reviews = ReviewStore(record_tables)
    reviews.db  # noqa: B018 -- creates the table, in production's own order
    pipeline = PipelineStore(record_tables)
    pipeline.db  # noqa: B018
    for table in (REVIEW_TABLE, PIPELINE_TABLE):
        record_tables.execute(f"DELETE FROM {table}")
    monkeypatch.setattr(fraud_check, "get_review_store", lambda: reviews)
    monkeypatch.setattr(step_verdict, "get_pipeline_store", lambda: pipeline)
    yield record_tables
    for table in (REVIEW_TABLE, PIPELINE_TABLE):
        record_tables.execute(f"DELETE FROM {table}")


async def test_rerun_does_not_open_a_second_review(head_office, monkeypatch):
    async def flagged(image_id, **kwargs):
        return FraudCheck(image_id=image_id, source_url=kwargs.get("source_url", ""),
                          answered=True, fraud="fraud", cost_usd=0.0021,
                          message="it came back fraud")

    monkeypatch.setattr(step_verdict, "check_fraud", flagged)
    job = _job(released_by="challenge")

    first = await step_verdict.run_verdict(job)
    second = await step_verdict.run_verdict(job)

    for result in (first, second):
        assert (result.next_step, result.pipeline_state) == (None, "in_review")
        assert result.image_id == "img-upload" and result.cost_usd == 0.0021
    rows = head_office.select(f"SELECT image_id, reason FROM {REVIEW_TABLE}")
    assert len(rows) == 1
    assert set(rows[0]["reason"].split("; ")) == {"challenge", "fraud"}
    cursor = head_office.select(f"SELECT state, dh_id, released FROM {PIPELINE_TABLE}")
    assert [(row["state"], row["dh_id"], row["released"]) for row in cursor] == [
        ("in_review", 900000001, 1)
    ]


@pytest.mark.parametrize("approved, state", [(True, "cleared"), (False, "closed")])
async def test_a_review_decided_before_the_verdict_ran_is_left_decided(
        head_office, monkeypatch, approved, state):
    """Head office can rule on a challenge before its verdict job runs. The verdict
    must not reopen that review nor put the photo back at `in_review`, where it
    would stick: an approval has already queued the stage job."""
    reviews = fraud_check.get_review_store()
    pipeline = step_verdict.get_pipeline_store()
    reviews.open({"image_id": "img-upload", "subject": _job()["subject"], "reason": ["challenge"],
                  "comparison_id": "", "intake_id": ""})
    reviews.decide("img-upload", subject=_job()["subject"], approved=approved, reviewer="head office",
                   note="looked at the site")
    pipeline.mark("img-upload", state)

    async def flagged(image_id, **kwargs):
        return FraudCheck(image_id=image_id, answered=True, fraud="fraud", cost_usd=0.002,
                          message="it came back fraud")

    monkeypatch.setattr(step_verdict, "check_fraud", flagged)

    result = await step_verdict.run_verdict(_job(released_by="challenge"))

    assert (result.next_step, result.pipeline_state, result.cost_usd) == ("stage" if approved else None, state, 0.002)
    row = reviews.get("img-upload", _job()["subject"])
    assert row["decision"] is approved and row["reasons"] == ["challenge"]
    assert pipeline.get("img-upload")["state"] == state


# --- a paid judgement is kept on the job, and a retry reuses it --------------------


class _On:
    def enabled(self, step):
        return True

    def cap_inr(self, step):
        return None


def _queued(store):
    """The verdict job on the test schema, claimed as a worker claims it."""
    job = store.add("verdict", subject="dh:900000001", image_id="img-upload",
                    dh_id=900000001, source_url=UPLOAD, dealer_id="D1",
                    meta={"visit_date": "2026-10-01", **_AT})
    claimed = store.claim("verdict")
    assert claimed["job_id"] == job["job_id"]
    return claimed


async def _clean(image_id, **kwargs):
    return FraudCheck(image_id=image_id, answered=True, cost_usd=0.003,
                      message="nothing came back flagged")


async def test_a_paid_judgement_is_kept_on_the_job_before_routing(
        writes, monkeypatch, record_tables):
    from app.core.job_store import JobStore

    class Down:
        def put(self, record):
            raise RuntimeError("submission_verdicts is down")

    monkeypatch.setattr(step_verdict, "check_fraud", _clean)
    monkeypatch.setattr(step_verdict, "SubmissionVerdictStore", Down)
    store = JobStore(db=record_tables)
    job = _queued(store)

    with pytest.raises(StepFailure, match="could not be saved") as raised:
        await step_verdict.run_verdict(job, store=store)

    row = store.get(job["job_id"])
    assert row["meta"]["fraud_check"]["cost_usd"] == 0.003
    assert row["meta"]["fraud_check"]["image_id"] == "img-upload"
    # Counted once, when it was spent: the failure carries none of it again.
    assert row["cost_usd"] == pytest.approx(0.003)
    assert raised.value.cost_usd == 0.0
    # The worker hands this dict's meta to the next step's job: left untouched.
    assert "fraud_check" not in job["meta"]


async def test_a_retry_reuses_the_kept_judgement(writes, monkeypatch, job_rows):
    from dataclasses import asdict

    calls = []

    async def check(image_id, **kwargs):
        calls.append(image_id)
        raise AssertionError("a judgement already paid for must not be bought again")

    monkeypatch.setattr(step_verdict, "check_fraud", check)
    kept = asdict(FraudCheck(image_id="img-upload", source_url=UPLOAD, answered=True,
                             fraud="fraud", cost_usd=0.003, message="it came back fraud"))
    # A key from another build of the check is ignored, never fatal.
    kept["from_a_newer_build"] = True

    result = await step_verdict.run_verdict(_job(fraud_check=kept))

    assert calls == []
    assert (result.next_step, result.pipeline_state) == (None, "in_review")
    assert result.cost_usd == 0.0 and "it came back fraud" in result.note
    assert len(writes["reviews"]) == 1
    assert [v["state"] for v in writes["verdicts"]] == ["in_review"]
    assert writes["verdicts"][0]["fraud"] == "fraud"
    assert job_rows.kept == []  # nothing new to keep


async def test_a_failed_judge_stores_nothing(writes, monkeypatch, record_tables):
    from app.core.job_store import JobStore

    async def failed(image_id, **kwargs):
        return FraudCheck(image_id=image_id, asked=True, judge_failed=True, cost_usd=0.001,
                          message="Gemini API returned 500")

    monkeypatch.setattr(step_verdict, "check_fraud", failed)
    store = JobStore(db=record_tables)
    job = _queued(store)

    with pytest.raises(StepFailure, match="500") as raised:
        await step_verdict.run_verdict(job, store=store)

    row = store.get(job["job_id"])
    assert "fraud_check" not in row["meta"]
    # Nothing kept, so the failure still carries what it spent, as it always has.
    assert row["cost_usd"] == 0.0 and raised.value.cost_usd == 0.001


async def test_a_cancelled_run_after_the_judge_reuses_it(writes, monkeypatch, record_tables):
    """A deploy stopping the worker after the judge answered: the job is handed back,
    claimed again, and routed on the judgement it already paid for."""
    import asyncio

    from app.core.job_store import JobStore
    from app.core.queue_worker import QueueWorker

    calls = []

    async def check(image_id, **kwargs):
        calls.append(image_id)
        return await _clean(image_id, **kwargs)

    loop = asyncio.get_running_loop()
    running = {}
    lookups = []

    def decided(*args, **kwargs):
        lookups.append(args[0])
        if len(lookups) == 1:
            # The first run is stopped at the first await after the judge.
            loop.call_soon_threadsafe(running["task"].cancel)
        return None

    store = JobStore(db=record_tables)
    monkeypatch.setattr(step_verdict, "get_job_store", lambda: store)
    monkeypatch.setattr(step_verdict, "check_fraud", check)
    monkeypatch.setattr(step_verdict, "_decided_review", decided)
    monkeypatch.setattr(step_verdict, "_mark", lambda *a, **k: None)
    job = store.add("verdict", subject="dh:900000001", image_id="img-upload",
                    dh_id=900000001, source_url=UPLOAD, dealer_id="D1",
                    meta={"visit_date": "2026-10-01", **_AT})
    worker = QueueWorker("verdict", step_verdict.run_verdict, store=store, switches=_On(),
                         settings=get_settings(), boundary=lambda: "2000-01-01 00:00:00")

    running["task"] = asyncio.ensure_future(worker.tick())
    with pytest.raises(asyncio.CancelledError):
        await running["task"]
    handed_back = store.get(job["job_id"])
    assert handed_back["state"] == "waiting" and handed_back["attempts"] == 0
    assert handed_back["meta"]["fraud_check"]["cost_usd"] == 0.003

    assert await worker.tick() == "done"

    assert calls == ["img-upload"]  # one judge call in total
    assert len(lookups) == 2
    done = store.get(job["job_id"])
    assert (done["state"], done["attempts"], done["outcome"]) == ("done", 0, "cleared")
    assert done["cost_usd"] == pytest.approx(0.003)
    # The stage job starts from the visit's meta, not the verdict's kept answer.
    stage = store.pending_for("stage", "dh:900000001")
    assert stage is not None and "fraud_check" not in stage["meta"]
    assert stage["meta"]["visit_date"] == "2026-10-01"


# --- no comparison row kept is not a finished check -------------------------------


async def test_candidates_with_no_comparison_row_saved_are_retried(writes, monkeypatch):
    """Without a pair row the stage gate never passes the photo, so it must not be
    cleared and forgotten."""
    def save(result, reviewer=None, note=None):
        raise RuntimeError("image_comparisons is down")

    monkeypatch.setattr(fraud_check, "gather", _one_earlier_photo)
    monkeypatch.setattr(fraud_check, "save_comparison", save)
    settings = get_settings().model_copy(update={"judge_enabled": False})

    with pytest.raises(StepFailure, match="no comparison row could be saved"):
        await step_verdict.run_verdict(_job(), settings=settings)
    assert writes["marks"] == [] and writes["reviews"] == []


async def test_no_candidates_is_thin_evidence_not_a_failure(writes, monkeypatch):
    def gather(link, image_id, **kwargs):
        return CandidateSet(upload=Candidate(index=0, source_url=link, image_id=image_id))

    monkeypatch.setattr(fraud_check, "gather", gather)
    settings = get_settings().model_copy(update={"judge_enabled": False})

    result = await step_verdict.run_verdict(_job(), settings=settings)
    assert result.pipeline_state == "cleared" and writes["saved"] == []


async def test_with_the_review_queue_switched_off_a_flagged_photo_is_held_not_retried(
        writes, monkeypatch):
    """REVIEW_QUEUE_ENABLED off means nothing is reviewed, not that a flagged photo
    goes round the queue again: every retry pays the judge, and none can succeed."""
    async def flagged(image_id, **kwargs):
        return FraudCheck(image_id=image_id, answered=True, fraud="fraud")

    monkeypatch.setattr(step_verdict, "check_fraud", flagged)
    settings = get_settings().model_copy(update={"review_queue_enabled": False})

    result = await step_verdict.run_verdict(_job(), settings=settings)

    assert result.pipeline_state == "in_review" and result.next_step is None
    assert writes["reviews"] == []
    assert [v["state"] for v in writes["verdicts"]] == ["in_review"]


async def test_the_record_writes_run_off_the_event_loop(writes, monkeypatch):
    """A record-database pool wait (up to 20 s) must not stall every worker."""
    import threading

    loop_thread = threading.get_ident()
    threads = []
    monkeypatch.setattr(step_verdict, "_mark", lambda *a, **k: threads.append(
        threading.get_ident()))
    monkeypatch.setattr(step_verdict, "_open_review", lambda *a, **k: threads.append(
        threading.get_ident()) or True)
    monkeypatch.setattr(step_verdict, "_decided_review", lambda *a, **k: threads.append(
        threading.get_ident()))

    async def flagged(image_id, **kwargs):
        return FraudCheck(image_id=image_id, answered=True, fraud="fraud")

    monkeypatch.setattr(step_verdict, "check_fraud", flagged)
    await step_verdict.run_verdict(_job())

    assert len(threads) == 3 and loop_thread not in threads


# --- no test here asks the CRM for a visit row ------------------------------------


async def test_a_job_with_no_position_never_reaches_the_visit_database(monkeypatch):
    """`_job()` carries no coordinates, so the step would read the visit row's fix from
    the CRM. Every test here runs with `_fix_for` stood in (`visit_row_has_no_fix`), so
    none depends on a visit database being up -- or on the suite's blanket refusal of one.
    """
    asked = []

    def visit_db():
        asked.append("get_visit_db")
        raise RuntimeError("the CRM is down")

    async def check(image_id, **kwargs):
        return FraudCheck(image_id=image_id, message="nothing came back flagged")

    monkeypatch.setattr("app.core.visit_db.get_visit_db", visit_db)
    monkeypatch.setattr(step_verdict, "check_fraud", check)
    monkeypatch.setattr(step_verdict, "_mark", lambda *a, **k: None)

    await step_verdict.run_verdict(_job())

    assert asked == []


# --- a job with no position borrows its visit row's fix ----------------------------


async def test_a_job_with_no_position_is_judged_at_its_visit_rows_fix(monkeypatch):
    asked, judged_at = [], []

    async def fix_for(link):
        asked.append(link)
        return 22.5726, 88.3639

    async def check(image_id, **kwargs):
        judged_at.append((kwargs["latitude"], kwargs["longitude"]))
        return FraudCheck(image_id=image_id, message="nothing came back flagged")

    monkeypatch.setattr(step_verdict, "_fix_for", fix_for)
    monkeypatch.setattr(step_verdict, "check_fraud", check)
    monkeypatch.setattr(step_verdict, "_mark", lambda *a, **k: None)
    monkeypatch.setattr(step_verdict, "_decided_review", lambda *a, **k: None)

    await step_verdict.run_verdict(_job())                      # no position on the job
    await step_verdict.run_verdict(_job(latitude=19.0, longitude=72.8))

    assert asked == [UPLOAD]
    assert judged_at == [(22.5726, 88.3639), (19.0, 72.8)]


# --- the ceiling refusing the paid verdict -----------------------------------------


def _ceiling_settings():
    # A ceiling the verdict's worst case can never fit under.
    return get_settings().model_copy(update={
        "judge_enabled": True, "gemini_api_key": "test-key",
        "auto_watcher_max_cost_per_upload": 0.0000001,
    })


def _no_paid_call(monkeypatch, writes):
    async def judge(found, **kwargs):
        writes["judged"] += 1
        raise AssertionError("the ceiling refused the judge; no paid call may be made")

    def client():
        writes["judged"] += 1
        raise AssertionError("no paid call may be made")

    monkeypatch.setattr(fraud_check, "judge_upload", judge)
    monkeypatch.setattr("app.core.judgement.get_judge_client", client)


async def test_a_ceiling_refusal_still_catches_a_copy_from_another_account(
        writes, monkeypatch):
    def gather(link, image_id, **kwargs):
        found = _one_earlier_photo(link, image_id)
        found.candidates[0].same_image = True
        found.candidates[0].dealer_id = "D2"
        found.candidates[0].same_dealer = False
        return found

    monkeypatch.setattr(fraud_check, "gather", gather)
    _no_paid_call(monkeypatch, writes)

    result = await step_verdict.run_verdict(_job(), settings=_ceiling_settings())

    assert (result.next_step, result.pipeline_state) == (None, "in_review")
    # Settled by the copy rule, not by the refusal fallback.
    assert "cost ceiling refused" not in result.note
    assert writes["judged"] == 0
    assert writes["marks"] == [("img-upload", "in_review")]
    assert len(writes["reviews"]) == 1


async def test_a_ceiling_refusal_with_no_copy_goes_to_head_office_never_cleared(
        writes, monkeypatch):
    monkeypatch.setattr(fraud_check, "gather", _one_earlier_photo)
    _no_paid_call(monkeypatch, writes)

    result = await step_verdict.run_verdict(_job(), settings=_ceiling_settings())

    assert (result.next_step, result.pipeline_state) == (None, "in_review")
    assert "the per-upload cost ceiling refused the judge" in result.note
    assert writes["judged"] == 0
    assert writes["marks"] == [("img-upload", "in_review")]
    assert len(writes["reviews"]) == 1


# --- the circle: a failed read retries, thin evidence is done ------------------------


def _circle_raises(monkeypatch, error):
    def plan_area(*args, **kwargs):
        raise error

    monkeypatch.setattr(fraud_check, "plan_area", plan_area)
    monkeypatch.setattr(fraud_check, "gather", _one_earlier_photo)


_AT = {"latitude": 22.5726, "longitude": 88.3639}


async def test_a_circle_read_error_is_retried(writes, monkeypatch):
    from app.core.dealer_area import AreaReadError

    _circle_raises(monkeypatch, AreaReadError("CRM down"))
    with pytest.raises(StepFailure, match="circle could not be read"):
        await step_verdict.run_verdict(_job(**_AT), settings=get_settings())
    assert writes["marks"] == [] and writes["reviews"] == []


async def test_an_unexpected_circle_failure_is_retried(writes, monkeypatch):
    _circle_raises(monkeypatch, ValueError("bug in the scoring"))
    with pytest.raises(StepFailure, match="ValueError"):
        await step_verdict.run_verdict(_job(**_AT), settings=get_settings())
    assert writes["marks"] == []


async def test_a_plain_area_search_error_is_thin_evidence_not_a_failure(
        writes, monkeypatch):
    from app.core.dealer_area import AreaSearchError

    _circle_raises(monkeypatch, AreaSearchError("no visits nearby"))
    settings = get_settings().model_copy(update={"judge_enabled": False})
    result = await step_verdict.run_verdict(_job(**_AT), settings=settings)
    assert result.pipeline_state == "cleared"
    assert "no circle could be drawn" in result.note


# --- a kept judgement that cannot be used is judged again, never stuck -------------


def _counting_judge(monkeypatch):
    calls = []

    async def check(image_id, **kwargs):
        calls.append(image_id)
        return FraudCheck(image_id=image_id, answered=True, cost_usd=0.003,
                          message="nothing came back flagged")

    monkeypatch.setattr(step_verdict, "check_fraud", check)
    return calls


def _kept_for(image_id="img-upload", **fields):
    from dataclasses import asdict

    return asdict(FraudCheck(image_id=image_id, source_url=UPLOAD, answered=True,
                             cost_usd=0.003, message="kept", **fields))


async def test_a_malformed_kept_judgement_is_judged_again(writes, monkeypatch):
    calls = _counting_judge(monkeypatch)
    kept = _kept_for()
    kept["fraud"] = None  # rebuilds, but `.flagged` cannot read it

    result = await step_verdict.run_verdict(_job(fraud_check=kept))

    assert calls == ["img-upload"]
    assert (result.next_step, result.pipeline_state) == ("stage", "cleared")


async def test_a_kept_judgement_for_another_photo_is_ignored(writes, monkeypatch):
    calls = _counting_judge(monkeypatch)

    result = await step_verdict.run_verdict(
        _job(fraud_check=_kept_for(image_id="img-someone-else", fraud="fraud")))

    assert calls == ["img-upload"]
    assert result.pipeline_state == "cleared"


async def test_an_old_kept_judgement_is_still_reused(writes, monkeypatch):
    calls = _counting_judge(monkeypatch)
    kept = _kept_for(fraud="fraud")
    kept["kept_at"] = "2020-01-01T00:00:00"  # any age, or none at all

    result = await step_verdict.run_verdict(_job(fraud_check=kept))

    assert calls == []
    assert result.pipeline_state == "in_review"


async def test_a_failed_remember_still_routes_and_carries_the_cost(writes, monkeypatch):
    calls = _counting_judge(monkeypatch)

    class Broken:
        def remember(self, *args, **kwargs):
            raise RuntimeError("job table is down")

    result = await step_verdict.run_verdict(_job(), store=Broken())

    assert calls == ["img-upload"]
    assert result.pipeline_state == "cleared"
    assert result.cost_usd == pytest.approx(0.003)


# --- the judgement is kept on the run's own claim, and its cost counted once -------


def _claimed_worker(store, monkeypatch, judge):
    """A verdict worker on the test schema, the judge stood in for, and the job queued."""
    from app.core.queue_worker import QueueWorker

    monkeypatch.setattr(step_verdict, "get_job_store", lambda: store)
    monkeypatch.setattr(step_verdict, "check_fraud", judge)
    job = store.add("verdict", subject="dh:900000001", image_id="img-upload",
                    dh_id=900000001, source_url=UPLOAD, dealer_id="D1",
                    meta={"visit_date": "2026-10-01", **_AT})
    worker = QueueWorker("verdict", step_verdict.run_verdict, store=store, switches=_On(),
                         settings=get_settings(), boundary=lambda: "2000-01-01 00:00:00")
    return worker, job


async def test_the_judgement_is_kept_under_the_runs_claim_and_counted_once(
        writes, monkeypatch, record_tables):
    from app.core.job_store import JobStore

    store = JobStore(db=record_tables)
    asked = []
    real = store.remember

    def remember(job_id, key, value, **kwargs):
        asked.append(kwargs.get("started_at"))
        return real(job_id, key, value, **kwargs)

    monkeypatch.setattr(store, "remember", remember)
    worker, job = _claimed_worker(store, monkeypatch, _clean)

    assert await worker.tick() == "done"

    row = store.get(job["job_id"])
    assert asked == [row["started_at"]] and row["started_at"]
    assert row["meta"]["fraud_check"]["cost_usd"] == 0.003
    # On the row when `remember` kept it; the finish adds nothing more.
    assert row["state"] == "done" and row["cost_usd"] == pytest.approx(0.003)


@pytest.mark.parametrize("routing", ["finishes", "fails"])
async def test_a_judgement_paid_on_a_lost_claim_is_counted_once_and_not_kept(
        writes, monkeypatch, record_tables, routing):
    """The job was swept as stale and claimed by another process while this run
    waited on the judge. The money is spent, so it is counted -- once, by the
    store -- and the answer is not written into the new holder's job. The finish
    or failure that follows must not count it a second time."""
    from datetime import datetime, timedelta

    from app.core.job_store import JobStore

    now = [datetime(2026, 10, 15, 12, 0, 0)]
    store = JobStore(db=record_tables, clock=lambda: now[0].strftime("%Y-%m-%d %H:%M:%S"))
    holder = {}

    async def judge(image_id, **kwargs):
        now[0] += timedelta(seconds=901)
        assert store.release_stale(900) == 1
        holder["row"] = store.claim("verdict")
        return await _clean(image_id, **kwargs)

    if routing == "fails":
        class Down:
            def put(self, record):
                raise RuntimeError("submission_verdicts is down")

        monkeypatch.setattr(step_verdict, "SubmissionVerdictStore", Down)
    worker, job = _claimed_worker(store, monkeypatch, judge)

    assert await worker.tick() == ("done" if routing == "finishes" else "retry")

    row = store.get(job["job_id"])
    assert row["state"] == "running" and row["started_at"] == holder["row"]["started_at"]
    assert "fraud_check" not in row["meta"]
    assert row["cost_usd"] == pytest.approx(0.003)


async def test_a_remember_fenced_out_leaves_no_cost_to_carry(writes, monkeypatch):
    _counting_judge(monkeypatch)

    class Fenced:
        def __init__(self):
            self.asked = []

        def remember(self, job_id, key, value, *, cost_usd=0.0, started_at=None):
            self.asked.append(started_at)
            return False  # the claim is gone; the store has counted the cost

    store = Fenced()
    result = await step_verdict.run_verdict(
        {**_job(), "started_at": "2026-10-15 12:00:00"}, store=store)

    assert store.asked == ["2026-10-15 12:00:00"]
    assert result.pipeline_state == "cleared" and result.cost_usd == 0.0
