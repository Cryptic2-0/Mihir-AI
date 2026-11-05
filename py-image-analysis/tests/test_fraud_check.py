"""The one fraud check, and the circle it draws, over fakes.

`app/core/fraud_check.py` is the verdict step's check. These pin what the circle
buys: the allowance bounds it, a neighbour on another kind of account is never
paid for, and the upload's own link is never bought twice. They used to be tested
through the old inline watcher, which called the same `look_nearby`.
"""
import pytest

from app.config import Settings
from app.core import fraud_check
from app.core.budget import Budget
from app.core.dealer_area import AreaReport
from app.core.visit_db import VisitDetail

UPLOAD = "s3://new.jpg"


def test_the_verdict_step_reads_the_one_check():
    """The step and the check are one copy: nothing is imported from a second module."""
    from app.core import step_verdict

    assert step_verdict.check_fraud is fraud_check.check_fraud
    assert step_verdict.FraudCheck is fraud_check.FraudCheck
    for name in ("_open_review", "_decided_review", "_fix_for", "_reviews_kept"):
        assert getattr(step_verdict, name) is getattr(fraud_check, name)


@pytest.fixture
def circle(monkeypatch):
    """`look_nearby` with the area search and the embeds faked.

    `seen["missing"]` is what the next circle reports as unread; `seen["attempted"]`
    is what the embed step was asked to buy.
    """
    seen = {"missing": [], "attempted": None}

    def plan(dealer_id, radius, top_k, **kwargs):
        report = AreaReport(dealer_id=dealer_id, radius_m=radius, top_k=top_k)
        report.in_radius = len(seen["missing"])
        report.missing_links = list(seen["missing"])
        return report

    async def embed(report, max_cost, concurrency=1, budget=None):
        seen["attempted"] = list(report.missing_links)
        report.embedded = len(report.missing_links)

    monkeypatch.setattr(fraud_check, "plan_area", plan)
    monkeypatch.setattr(fraud_check, "score_candidates", lambda report: report)
    monkeypatch.setattr(fraud_check, "rank_area", lambda report: report)
    monkeypatch.setitem(__import__("sys").modules, "app.core.area_embed",
                        type("m", (), {"embed_missing": embed}))
    return seen


async def _look(allowance, account_type_id=0, skip_link=""):
    settings = Settings(auto_watcher_max_neighbours=15)
    return await fraud_check.look_nearby(
        UPLOAD, "D1", 22.5726, 88.3639,
        budget=Budget(1.0, settings), allowance=allowance, radius_m=300.0,
        settings=settings, account_type_id=account_type_id, foreign_reference=True,
        skip_link=skip_link,
    )


async def test_the_embed_allowance_bounds_what_one_circle_buys(circle):
    """A bound on time, which the cost ceiling is not: each unread neighbour is a
    download and a vision probe. What the allowance leaves unread is counted."""
    circle["missing"] = [f"s3://m{i}.jpg" for i in range(40)]

    report = await _look(allowance=6)

    assert len(circle["attempted"]) == 6
    assert report.embed_skipped == 34


async def test_no_allowance_buys_nothing_and_counts_what_is_missing(circle):
    circle["missing"] = ["s3://a.jpg", "s3://b.jpg"]

    report = await _look(allowance=0)

    assert circle["attempted"] is None
    assert report.embed_skipped == 2


async def test_the_circle_does_not_pay_for_another_kinds_neighbours(circle, monkeypatch):
    """The filter that saves money: a neighbour on a shop counter would be paid for
    and then dropped from the verdict by `candidates.gather` anyway."""
    owners = {"s3://ihb1.jpg": "IHB1", "s3://shop.jpg": "SHOP1", "s3://ihb2.jpg": "IHB2"}

    class CircleDb:
        def details_for_urls(self, urls):
            return {link: VisitDetail(source_url=link, dealer_id=owners[link])
                    for link in urls if link in owners}

        def dealers_of_kind(self, dealer_ids, account_type_id):
            return {one for one in dealer_ids if one.startswith("IHB")}

    monkeypatch.setattr("app.core.visit_db.get_visit_db", lambda: CircleDb())
    circle["missing"] = list(owners)

    await _look(allowance=10, account_type_id=10)

    assert circle["attempted"] == ["s3://ihb1.jpg", "s3://ihb2.jpg"]


async def test_a_lookup_that_fails_keeps_every_neighbour(circle, monkeypatch):
    """A filter that silently emptied the circle whenever the CRM blinked would look
    like a quiet circle; better to buy one neighbour too many."""
    def unreachable():
        raise RuntimeError("CRM down")

    monkeypatch.setattr("app.core.visit_db.get_visit_db", unreachable)
    circle["missing"] = ["s3://a.jpg", "s3://b.jpg"]

    await _look(allowance=10, account_type_id=10)

    assert circle["attempted"] == ["s3://a.jpg", "s3://b.jpg"]


async def test_the_uploads_own_link_is_never_bought_again(circle):
    """Intake already described the upload; the circle reads it back instead."""
    circle["missing"] = [UPLOAD, "s3://a.jpg"]

    await _look(allowance=10, skip_link=UPLOAD)

    assert circle["attempted"] == ["s3://a.jpg"]


def _gathered(monkeypatch, *, gaps=(), dropped_unread=0):
    """`check_fraud` with the circle and the judge faked, and `gather` returning no
    candidates but the notes it is being asked to carry."""
    from app.core.candidates import Candidate, CandidateSet
    from app.core.judgement import unavailable

    async def no_circle(*args, **kwargs):
        return None

    def gather(link, image_id, **kwargs):
        return CandidateSet(
            upload=Candidate(index=0, source_url=link, image_id=image_id),
            gaps=list(gaps), dropped_unread=dropped_unread,
        )

    async def judge_upload(found, settings=None):
        return unavailable("there is nothing to judge")

    monkeypatch.setattr(fraud_check, "_circle", no_circle)
    monkeypatch.setattr(fraud_check, "gather", gather)
    monkeypatch.setattr(fraud_check, "judge_upload", judge_upload)
    monkeypatch.setattr(fraud_check, "record_db_enabled", lambda *_: False)


async def _check_with_gathered():
    return await fraud_check.check_fraud(
        "img_1", source_url=UPLOAD, dealer_id="D1", latitude=22.5726, longitude=88.3639,
        settings=Settings(auto_watcher_max_neighbours=15),
    )


async def test_the_candidate_notes_reach_the_verdict_record(monkeypatch):
    note = ("2 photograph(s) were picked and then left out because their account is not "
            "of the kind this check looks at (account_type_id 10)")
    _gathered(monkeypatch, gaps=[note])

    answer = await _check_with_gathered()

    assert note in answer.gaps
    assert answer.message.count(note) == 1


async def test_the_unread_note_is_not_said_twice(monkeypatch):
    note = ("3 photograph(s) picked out of the visit table have never been read into the "
            "corpus, so they carry no vector and no questionnaire and were left out rather "
            "than paid for")
    _gathered(monkeypatch, gaps=[note], dropped_unread=3)

    answer = await _check_with_gathered()

    assert answer.message.count("never been read into the corpus") == 1
