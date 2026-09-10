"""Nothing is ever bought twice for the same photograph.

`image_id` is a hash of the bytes, so a picture arriving under a second S3 link
resolves to the id it already has. In this corpus that is not an edge case --
finding photographs filed more than once is what the service is for -- so the
common path has to be the free one.

Three outcomes, and each is a different bill:

    vector + scene held   nothing is called at all.        $0
    vector held, no scene the probe runs, the embed does not.
    neither held          the ordinary ingest.             $0.002828

The middle one is the reason this is not simply an `exists()` check. An image
whose probe failed, or was refused by the quality gate, or was ingested before
the questionnaire existed, has a vector and no answers -- and the fix for that
must not re-buy the vector it already has, least of all against a free tier that
allows a thousand embeddings a day.
"""
import pytest

from app.core.image_id import content_id
from tests.conftest import make_image


@pytest.fixture
def picture():
    return make_image(colour=(12, 90, 200))


async def _ingest(service, image_bytes, **kwargs):
    return await service.ingest_image(
        image_bytes=image_bytes, mime_type="image/png", **kwargs
    )


# --- the whole image is already here ------------------------------------------


@pytest.mark.anyio
async def test_the_same_bytes_a_second_time_call_nothing(service, fake_gemini, fake_vision, picture):
    first = await _ingest(service, picture)
    assert first.status == "success"
    assert first.reused is False
    assert len(fake_gemini.image_calls) == 1
    assert len(fake_vision.calls) == 1

    second = await _ingest(service, picture)

    assert second.status == "success"
    assert second.reused is True
    assert second.embedded is False
    # The whole point: neither endpoint was touched the second time.
    assert len(fake_gemini.image_calls) == 1
    assert len(fake_vision.calls) == 1


@pytest.mark.anyio
async def test_a_reused_ingest_is_billed_at_zero(service, picture):
    await _ingest(service, picture)
    again = await _ingest(service, picture)

    assert again.usage.total_tokens == 0
    assert again.usage.cost_usd == 0.0
    # A genuine zero rather than a missing figure: `estimated` false says the
    # number came from what was actually called, and nothing was.
    assert again.usage.estimated is False


@pytest.mark.anyio
async def test_the_second_link_still_resolves_to_the_first_id(service, picture):
    first = await _ingest(service, picture, metadata={"source_url": "https://s3/one.jpg"})
    second = await _ingest(service, picture, metadata={"source_url": "https://s3/two.jpg"})

    assert second.image_id == first.image_id == content_id(picture)


@pytest.mark.anyio
async def test_the_stored_questionnaire_comes_back_on_a_reused_result(service, picture, scene_records):
    await _ingest(service, picture)
    again = await _ingest(service, picture)

    assert again.scene is not None
    # "reused" and not "success": the answers are real, and a reader has to be
    # able to tell that this ingest did not buy them.
    assert again.scene.status == "reused"
    assert again.scene.recorded is True
    assert again.scene.scene == "Building Construction"


@pytest.mark.anyio
async def test_a_different_picture_is_still_ingested(service, fake_gemini, picture):
    await _ingest(service, picture)
    await _ingest(service, make_image(colour=(200, 30, 30)))

    assert len(fake_gemini.image_calls) == 2


# --- only half of it is here ---------------------------------------------------


@pytest.mark.anyio
async def test_a_vector_with_no_scene_probes_without_embedding_again(
    service, fake_gemini, fake_vision, picture
):
    """The half-ingested image: fill in what is missing, re-buy nothing."""
    vector_only = await _ingest(service, picture, with_scene=False)
    assert vector_only.status == "success"
    assert len(fake_gemini.image_calls) == 1
    assert fake_vision.calls == []

    filled = await _ingest(service, picture)

    assert filled.status == "success"
    assert filled.reused is False       # work was done...
    assert filled.embedded is False     # ...but not the embedding
    assert len(fake_gemini.image_calls) == 1, "the vector was already stored"
    assert len(fake_vision.calls) == 1, "the missing questionnaire was bought"


@pytest.mark.anyio
async def test_filling_in_the_scene_is_billed_for_the_probe_only(service, picture):
    await _ingest(service, picture, with_scene=False)
    filled = await _ingest(service, picture)

    assert filled.usage.vision_input_tokens > 0
    assert filled.usage.image_embed_tokens == 0


@pytest.mark.anyio
async def test_a_vector_only_ingest_of_a_held_image_calls_nothing(service, fake_gemini, picture):
    await _ingest(service, picture, with_scene=False)
    again = await _ingest(service, picture, with_scene=False)

    assert again.reused is True
    assert len(fake_gemini.image_calls) == 1


@pytest.mark.anyio
async def test_the_refreshed_row_keeps_the_original_vector(service, fake_store, picture):
    await _ingest(service, picture, with_scene=False)
    before = list(fake_store.records[content_id(picture)][0])

    await _ingest(service, picture)
    after = fake_store.records[content_id(picture)]

    assert list(after[0]) == before, "the stored vector must not be rewritten"
    assert after[1].get("scene_status") == "success", "its metadata must carry the new scene"


# --- when the store cannot be asked --------------------------------------------


@pytest.mark.anyio
async def test_an_index_that_will_not_answer_falls_back_to_ingesting(
    monkeypatch, service, fake_gemini, picture
):
    """Being unable to tell must cost money, never an image.

    One duplicate ingest is recoverable; an image silently never indexed is
    not, so the lookup failing has to mean "go and do the work".
    """
    await _ingest(service, picture)

    def refuse(_doc_id):
        raise RuntimeError("the index is unreachable")

    monkeypatch.setattr(service.store, "get", refuse)
    again = await _ingest(service, picture)

    assert again.status == "success"
    assert again.reused is False
    assert len(fake_gemini.image_calls) == 2
