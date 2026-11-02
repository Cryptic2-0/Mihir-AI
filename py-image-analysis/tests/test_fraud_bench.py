"""The fraud bench's pure parts: which cases it builds, how each is scored, the edits."""
import importlib.util
import io
from pathlib import Path

import pytest
from PIL import Image

_PATH = Path(__file__).resolve().parents[1] / "scripts" / "fraud_bench.py"
_SPEC = importlib.util.spec_from_file_location("fraud_bench", _PATH)
bench = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(bench)


def _account(number):
    dealer = f"D{number}"
    return {"dealer_id": dealer, "visits": [
        {"source_url": f"s3://{dealer}/{visit}.jpg", "dealer_id": dealer, "post_user": "U1",
         "visit_date": f"2026-0{visit + 5}-01", "latitude": 22.5, "longitude": 88.3, "location": ""}
        for visit in range(4)
    ]}


def _built():
    accounts = [_account(number) for number in range(90)]
    donors = [_account(number) for number in range(900, 912)]
    return bench.build_cases(accounts, donors), accounts, donors


def test_the_cases_come_in_the_numbers_asked_for():
    cases, _, _ = _built()
    counted = {}
    for case in cases:
        counted[case["kind"]] = counted.get(case["kind"], 0) + 1
    assert counted == bench.COUNTS
    assert len({case["key"] for case in cases}) == len(cases)


def test_no_account_is_the_target_of_two_cases():
    cases, _, _ = _built()
    targets = [case["target"] for case in cases]
    sources = [case["source"] for case in cases if case["source"]]
    assert len(set(targets)) == len(targets)
    assert not set(targets) & set(sources)


def test_a_case_photograph_is_never_one_the_corpus_already_holds_by_accident():
    """A kept-back fourth visit is only ever a control, and a donor's photograph
    only ever a different building -- so nothing is in the corpus that should not be."""
    cases, accounts, donors = _built()
    seeded = {visit["source_url"] for account in accounts for visit in account["visits"][:3]}
    for case in cases:
        photo = case["link"] or case["base_url"]
        if case["kind"] == "control":
            assert photo not in seeded and photo.endswith("/3.jpg")
        elif case["kind"] == "different_building":
            assert photo not in seeded and case["source"].startswith("D9")
        else:
            assert photo in seeded


def test_a_case_is_filed_as_its_target_accounts_kept_back_visit():
    cases, accounts, _ = _built()
    by_dealer = {account["dealer_id"]: account for account in accounts}
    for case in cases:
        assert case["filed_as"]["dealer_id"] == case["target"]
        assert case["filed_as"]["visit_date"] == by_dealer[case["target"]]["visits"][3]["visit_date"]


def test_every_edit_is_used():
    cases, _, _ = _built()
    assert {case["edit"] for case in cases if case["kind"] == "own_edited"} == set(bench.EDITS)


def test_too_few_accounts_is_said_rather_than_half_built():
    with pytest.raises(ValueError):
        bench.build_cases([_account(1)], [])


def _verdict(*fired):
    return {"verdict": "suspected" if fired else "no_evidence",
            "rules": [{"id": rule_id, "outcome": outcome} for rule_id, outcome in fired]}


def test_scoring():
    control = {"expect": None}
    assert bench.score(control, _verdict(("nothing_to_compare", "note")))["passed"] is True
    flagged = bench.score(control, _verdict(("different_building", "suspected")))
    assert flagged["passed"] is False and "different_building" in flagged["why"]

    copy = {"expect": "edited_copy_own_photo"}
    assert bench.score(copy, _verdict(("edited_copy_own_photo", "suspected")))["passed"] is True
    missed = bench.score(copy, _verdict(("different_building", "suspected")))
    assert missed["passed"] is False and "fired: different_building" in missed["why"]
    assert bench.score(copy, None) == {"passed": False, "why": "no verdict was logged"}


def test_summarise_counts_passes_per_kind():
    cases = [{"kind": "control", "result": {"passed": True}},
             {"kind": "control", "result": {"passed": False}},
             {"kind": "own_edited"}]
    assert bench.summarise(cases) == {"control": {"run": 2, "passed": 1}}


class _Switches:
    def __init__(self, **states):
        self.states = states

    def state(self, step):
        return self.states.get(step, {"enabled": False, "source": "config-manager"})


def test_the_bench_runs_only_with_every_queue_switched_off():
    off = _Switches()
    assert bench.queues_on(off) == []
    bench.refuse_unless_queues_off(off)  # no exit

    on = _Switches(verdict={"enabled": True, "source": "config-manager"},
                   stage={"enabled": False, "source": "unreachable"})
    assert bench.queues_on(on) == ["verdict", "stage"]
    with pytest.raises(SystemExit) as refused:
        bench.refuse_unless_queues_off(on)
    assert "verdict, stage" in str(refused.value.code)
    assert "queueVerdictEnabled" in str(refused.value.code)


def test_the_bench_drops_the_waiting_jobs_of_its_own_decoys(record_tables):
    from app.core.job_store import JobStore

    jobs = JobStore(record_tables)
    jobs.add("intake", subject="dh:900000001", dh_id=900000001)
    jobs.add("intake", subject="dh:900000002", dh_id=900000002)
    jobs.add("intake", subject="dh:5", dh_id=5)  # a real visit: not the bench's
    cases = [{"key": "a", "dh_id": 900000001, "source_url": "x"},
             {"key": "b", "dh_id": 900000002}, {"key": "c"}]

    assert bench.drop_queued(cases, jobs) == 2
    left = record_tables.select("SELECT subject FROM pipeline_jobs", [])
    assert [row["subject"] for row in left] == ["dh:5"]
    assert bench.drop_queued([{"key": "unfiled"}], jobs) == 0


@pytest.mark.parametrize("kind", [None, *bench.EDITS])
def test_each_edit_makes_new_bytes_of_a_readable_photograph(kind):
    out = io.BytesIO()
    Image.new("RGB", (640, 480), (40, 90, 160)).save(out, format="JPEG")
    edited = bench.edit_photo(out.getvalue(), kind, seed=3)
    picture = Image.open(io.BytesIO(edited))
    assert picture.format == "JPEG"
    if kind == "turn":
        assert picture.size == (480, 640)
    elif kind == "crop":
        assert picture.size[0] < 640
    else:
        assert picture.size == (640, 480)


# --- one case through the steps the queues run ------------------------------------


def _decoy(dh_id=900000007):
    from app.core.visit_db import VisitDetail

    return VisitDetail(source_url=f"decoy://{dh_id}", dh_id=dh_id, dealer_id="D7",
                       post_user="U7", visit_date="2026-10-01", latitude=22.5,
                       longitude=88.3, location="Kolkata")


def test_a_case_is_the_intake_job_the_feeder_would_queue():
    job = bench.job_for(_decoy())
    assert (job["subject"], job["dh_id"], job["source_url"]) == (
        "dh:900000007", 900000007, "decoy://900000007")
    assert (job["dealer_id"], job["post_user"], job["image_id"]) == ("D7", "U7", "")
    assert job["meta"] == {"visit_date": "2026-10-01", "latitude": 22.5, "longitude": 88.3,
                           "location": "Kolkata", "source": "decoy"}


async def test_a_case_runs_through_intake_then_the_verdict():
    from app.core.steps import StepResult

    asked = []

    async def intake(job):
        asked.append(("intake", job["image_id"]))
        return StepResult("verdict", "queued_fraud", image_id="img-7", cost_usd=0.002)

    async def verdict(job):
        asked.append(("verdict", job["image_id"]))
        return StepResult(None, "in_review", image_id="img-7", cost_usd=0.003,
                          note="it came back fraud")

    outcome = await bench.run_case(_decoy(), intake=intake, verdict=verdict)

    assert asked == [("intake", ""), ("verdict", "img-7")]
    assert outcome == {"status": "done", "state": "in_review", "message": "it came back fraud",
                       "cost_usd": pytest.approx(0.005)}


async def test_a_case_the_door_refused_is_held_and_not_judged():
    from app.core.steps import StepResult

    async def intake(job):
        return StepResult(None, "held", image_id="", cost_usd=0.001, note="a selfie")

    async def verdict(job):
        raise AssertionError("a refused photo is never judged")

    outcome = await bench.run_case(_decoy(), intake=intake, verdict=verdict)

    assert outcome == {"status": "held", "state": "held", "message": "a selfie",
                       "cost_usd": 0.001}


async def test_a_case_that_fails_keeps_what_it_spent():
    from app.core.steps import StepFailure, StepResult

    async def intake(job):
        return StepResult("verdict", "queued_fraud", image_id="img-7", cost_usd=0.002)

    async def verdict(job):
        error = StepFailure("the judge did not answer")
        error.cost_usd = 0.001
        raise error

    outcome = await bench.run_case(_decoy(), intake=intake, verdict=verdict)

    assert outcome["status"] == "failed"
    assert "the judge did not answer" in outcome["message"]
    assert outcome["cost_usd"] == pytest.approx(0.003)
