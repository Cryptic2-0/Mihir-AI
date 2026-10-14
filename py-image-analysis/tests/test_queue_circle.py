"""The queue route compares against the circle round the visit, without buying anything."""
import pytest

from app.config import get_settings
from app.core import ingest_worker
from app.core.candidates import Candidate, CandidateSet
from app.core.dealer_area import AreaSearchError
from app.core.ingest_worker import check_fraud
from app.core.judgement import unavailable


class _Report:
    """Stands in for an `AreaReport` naming one neighbour."""

    neighbours = ["s3://next-door.jpg"]


@pytest.fixture
def wired(monkeypatch):
    """`check_fraud` with every database and model call replaced; records what
    `plan_area` was asked and what `gather` was handed."""
    seen = {"planned": [], "report": "never called"}

    async def fix_for(link):
        return seen.get("fix", (22.5726, 88.3639))

    def plan_area(dealer, radius, top_k, **kwargs):
        seen["planned"].append(dict(dealer=dealer, radius=radius, **kwargs))
        if seen.get("plan_error"):
            raise seen["plan_error"]
        return _Report()

    def gather(link, image_id, **kwargs):
        seen["report"] = kwargs.get("report")
        return CandidateSet(upload=Candidate(index=0, source_url=link, image_id=image_id))

    async def judge_upload(found, settings=None):
        return unavailable("there is nothing to judge")

    monkeypatch.setattr(ingest_worker, "_fix_for", fix_for)
    monkeypatch.setattr(ingest_worker, "plan_area", plan_area)
    monkeypatch.setattr(ingest_worker, "rank_area", lambda report: report)
    monkeypatch.setattr(ingest_worker, "gather", gather)
    monkeypatch.setattr(ingest_worker, "judge_upload", judge_upload)
    monkeypatch.setattr(ingest_worker, "record_db_enabled", lambda *_: False)
    return seen


async def test_the_circle_round_the_visit_reaches_gather(wired):
    await check_fraud("img_1", source_url="s3://visit.jpg", dealer_id="D1", settings=get_settings())
    assert isinstance(wired["report"], _Report)
    planned = wired["planned"][0]
    assert planned["dealer"] == "D1" and planned["reference_url"] == "s3://visit.jpg"
    # Free: the queue route never embeds what the circle is missing.
    assert planned["allow_embed"] is False
    assert planned["latitude"] == 22.5726 and planned["sort_by"] == "distance"


async def test_an_area_that_cannot_be_read_is_no_circle_not_a_failed_check(wired):
    wired["plan_error"] = AreaSearchError("the link is not one of this dealer's visits")
    found = await check_fraud("img_1", source_url="s3://visit.jpg", dealer_id="D1",
                              settings=get_settings())
    assert wired["report"] is None and found.image_id == "img_1"


@pytest.mark.parametrize("link, dealer, fix", [
    ("s3://visit.jpg", "D1", (None, None)),
    ("s3://visit.jpg", "", (22.5, 88.3)),
    ("", "D1", (22.5, 88.3)),
])
async def test_nothing_to_centre_it_on_draws_no_circle(wired, link, dealer, fix):
    wired["fix"] = fix
    await check_fraud("img_1", source_url=link, dealer_id=dealer, settings=get_settings())
    assert wired["planned"] == [] and wired["report"] is None
