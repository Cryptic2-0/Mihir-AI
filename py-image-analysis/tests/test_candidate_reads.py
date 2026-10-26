"""Picked candidates with only a vector get their 59 answers read, best first, bounded."""
from types import SimpleNamespace

import pytest

from app.config import get_settings
from app.core.candidate_reads import read_unread
from app.core.candidates import Candidate, CandidateSet


class _Service:
    def __init__(self, fail=()):
        self.read = []
        self.fail = set(fail)

    async def ingest_image(self, image_bytes, mime_type, image_id=None, metadata=None,
                           with_scene=None, with_intake=None, history=False):
        link = metadata["source_url"]
        # History, not an upload: no door, and never on the upload funnel.
        assert with_scene is True and history is True
        if link in self.fail:
            raise RuntimeError("the vision model went away")
        self.read.append(link)
        return SimpleNamespace(status="success", usage=None)


class _Scenes:
    def get_many(self, ids):
        return {image_id: {"primary_subject": "building_under_construction",
                           "construction_present": True} for image_id in ids}


def _found(*unread, read=()):
    candidates = [Candidate(index=i + 1, source_url=f"s3://{name}.jpg", image_id=f"img_{name}")
                  for i, name in enumerate(unread)]
    for name in read:
        candidates.append(Candidate(index=len(candidates) + 1, source_url=f"s3://{name}.jpg",
                                    image_id=f"img_{name}", fields={"construction_present": True}))
    return CandidateSet(upload=Candidate(index=0, source_url="s3://up.jpg", image_id="img_up"),
                        candidates=candidates,
                        gaps=[f"{len(unread)} of the {len(candidates)} candidates have a vector but "
                              f"no questionnaire on file, so only their similarity is in front of "
                              f"the model"])


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    async def fetch(link):
        return b"bytes", "image/jpeg"

    monkeypatch.setattr("app.core.image_fetch.fetch_image", fetch)
    monkeypatch.setattr("app.core.uploads.validate_image", lambda data: None)


def _settings(reads=5):
    return get_settings().model_copy(update={"candidate_read_on_demand": reads})


async def test_unread_candidates_are_read_best_first_and_attached():
    found = _found("a", "b", read=["c"])
    service = _Service()
    await read_unread(found, settings=_settings(), service=service, scene_store=_Scenes())
    # In the order they stand, and never the one already read.
    assert service.read == ["s3://a.jpg", "s3://b.jpg"]
    assert all(one.read for one in found.candidates)
    assert found.candidates[0].fields["construction_present"] is True
    # The "vector but no questionnaire" gap is gone now that none is unread.
    assert not any("no questionnaire on file" in gap for gap in found.gaps)


async def test_the_number_read_is_bounded():
    found = _found("a", "b", "c")
    service = _Service()
    await read_unread(found, settings=_settings(reads=2), service=service, scene_store=_Scenes())
    assert service.read == ["s3://a.jpg", "s3://b.jpg"]
    assert any(gap.startswith("1 of the 3 candidates") for gap in found.gaps)


async def test_switched_off_nothing_is_read():
    found = _found("a")
    service = _Service()
    await read_unread(found, settings=_settings(reads=0), service=service, scene_store=_Scenes())
    assert service.read == [] and not found.candidates[0].read


async def test_a_ceiling_stops_reading_before_it_is_passed():
    found = _found("a", "b")
    service = _Service()
    await read_unread(found, settings=_settings(), service=service, scene_store=_Scenes(),
                      max_cost=0.001)
    assert service.read == []


async def test_the_dealers_own_photo_is_read_behind_ten_look_alikes():
    """Job 75: the dealer's only other photo stood 11th behind look-alikes from other
    accounts and was never read, so the questionnaire-based dealer reading came out
    indeterminate. Two of the slots are kept for the dealer's own photos; the spend
    is the same."""
    names = [f"other{n}" for n in range(10)] + ["own"]
    found = _found(*names)
    for one in found.candidates:
        one.same_dealer = one.image_id == "img_own"
    service = _Service()

    await read_unread(found, settings=_settings(reads=5), service=service, scene_store=_Scenes())

    assert len(service.read) == 5
    assert "s3://own.jpg" in service.read
    # The rest in the order they stand.
    assert [link for link in service.read if link != "s3://own.jpg"] == [
        "s3://other0.jpg", "s3://other1.jpg", "s3://other2.jpg", "s3://other3.jpg"]


async def test_at_most_two_slots_are_kept_for_the_dealer():
    names = ["x0", "x1", "x2", "own0", "own1", "own2", "own3"]
    found = _found(*names)
    for one in found.candidates:
        one.same_dealer = one.image_id.startswith("img_own")
    service = _Service()

    await read_unread(found, settings=_settings(reads=4), service=service, scene_store=_Scenes())

    assert service.read == ["s3://x0.jpg", "s3://x1.jpg", "s3://own0.jpg", "s3://own1.jpg"]


async def test_a_candidate_that_cannot_be_read_stays_as_it_was():
    found = _found("a", "b")
    service = _Service(fail={"s3://a.jpg"})
    await read_unread(found, settings=_settings(), service=service, scene_store=_Scenes())
    assert service.read == ["s3://b.jpg"]
    assert not found.candidates[0].read and found.candidates[1].read
    assert any(gap.startswith("1 of the 2 candidates") for gap in found.gaps)
