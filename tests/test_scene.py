"""Tests for the scene probe that runs alongside every image embedding."""
import base64
import json

import httpx
import pytest

from app.core.gemini_client import GeminiAPIError
from app.core.vision_client import (
    PROMPT,
    GeminiVisionClient,
    SceneAnalysis,
    _thinking_config,
    build_schema,
)
from app.services.embedding_service import SCENE_ID_SUFFIX, scene_vector_id
from tests.conftest import ingest, make_image


def reconfigure(service, **overrides):
    """Run one service with different settings, without touching the global cache."""
    service.settings = service.settings.model_copy(update=overrides)
    return service


# --- ingestion --------------------------------------------------------------


def test_ingest_probes_the_scene_and_reports_it(client, fake_vision):
    result = ingest(client, make_image())

    assert len(fake_vision.calls) == 1
    scene = result["scene"]
    assert scene["status"] == "success"
    assert scene["people_count"] == 2
    assert scene["scene"] == "Building Construction"
    assert scene["construction_state"] == "Masonry"
    assert scene["equipment"] == ["concrete mixer"]
    assert scene["materials"] == ["bricks", "sand"]
    assert scene["activity_level"] == "Moderate"
    assert scene["ppe_observed"] == "Partially"


def test_scene_lands_on_the_image_vector_metadata(client, fake_store):
    result = ingest(client, make_image())

    metadata = fake_store.get(result["image_id"])
    assert metadata["people_count"] == 2
    assert metadata["scene"] == "Building Construction"
    assert metadata["construction_state"] == "Masonry"
    # Lists are comma-joined, not JSON-encoded, so a substring filter reads well.
    assert metadata["materials"] == "bricks, sand"


def test_scene_vector_goes_to_its_own_namespace(client, fake_store, fake_scene_store):
    """Regression: a text vector in the image namespace would surface in every
    image search and be scored against image-to-image thresholds."""
    result = ingest(client, make_image())
    image_id = result["image_id"]

    assert list(fake_store.records) == [image_id]
    assert list(fake_scene_store.records) == [scene_vector_id(image_id)]
    assert result["scene"]["indexed"] is True
    assert result["scene"]["scene_vector_id"] == image_id + SCENE_ID_SUFFIX


def test_scene_vector_carries_the_image_metadata(client, fake_scene_store):
    result = ingest(client, make_image(), metadata={"post_user": "u1", "dealer_id": "d9"})

    metadata = fake_scene_store.get(scene_vector_id(result["image_id"]))
    assert metadata["parent_image_id"] == result["image_id"]
    assert metadata["vector_type"] == "scene"
    # Carried across so a scene search can still be filtered by user or dealer.
    assert metadata["post_user"] == "u1"
    assert metadata["dealer_id"] == "d9"


def test_scene_text_is_what_gets_embedded(client, fake_gemini):
    ingest(client, make_image())

    text, task_type = fake_gemini.text_calls[-1]
    assert text == (
        "Scene: Building Construction. Construction state: Masonry. "
        "People visible: 2 people. Activity level: Moderate. PPE observed: Partially. "
        "Equipment: concrete mixer. Materials: bricks, sand. "
        "Workers laying brick on an unfinished two-storey structure."
    )
    assert task_type == "RETRIEVAL_DOCUMENT"


def test_scene_id_cannot_collide_with_an_image_id():
    """Image ids are validated against a pattern with no ":", so the suffix is safe."""
    from app.core.image_store import InvalidImageIdError, validate_image_id

    with pytest.raises(InvalidImageIdError):
        validate_image_id(scene_vector_id("img-abc"))


# --- failure is never fatal -------------------------------------------------


def test_probe_failure_still_stores_the_image(client, fake_vision, fake_store):
    fake_vision.fail_with = GeminiAPIError("Gemini API returned 429 for model 'x'", status_code=429)

    result = ingest(client, make_image())

    assert result["status"] == "success"
    assert fake_store.exists(result["image_id"])
    assert result["scene"]["status"] == "error"
    assert "429" in result["scene"]["message"]


def test_scene_embed_failure_still_stores_the_image(client, fake_gemini, fake_store, fake_scene_store):
    """The second embedContent call is the one that hits the daily cap first."""
    fake_gemini.fail_text_with = GeminiAPIError("quota exceeded", status_code=429)

    result = ingest(client, make_image())

    assert result["status"] == "success"
    assert fake_store.exists(result["image_id"])
    assert fake_scene_store.count() == 0
    # The description survives as metadata even though its vector did not.
    assert result["scene"]["status"] == "success"
    assert result["scene"]["indexed"] is False
    assert "not indexed" in result["scene"]["message"]


async def test_a_sparse_answer_still_produces_an_indexable_description(service, fake_vision, fake_scene_store):
    """Nothing recognisable in the frame still yields the labels, so there is
    always something to embed."""
    fake_vision.scene = SceneAnalysis(
        people_count=0, scene="Other", construction_state="Unknown", summary="",
        model="fake-vision",
    )

    result = await service.ingest_image(image_bytes=make_image(), mime_type="image/png")

    assert result.status == "success"
    assert result.scene.indexed is True
    assert fake_scene_store.count() == 1


# --- switches ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_disabled_skips_the_probe_entirely(service, fake_vision, fake_scene_store):
    reconfigure(service, scene_analysis_enabled=False)

    result = await service.ingest_image(image_bytes=make_image(), mime_type="image/png")

    assert result.status == "success"
    assert fake_vision.calls == []
    assert fake_scene_store.count() == 0
    assert result.scene.status == "disabled"


@pytest.mark.asyncio
async def test_metadata_only_mode_skips_the_second_embed(service, fake_gemini, fake_scene_store, fake_store):
    """SCENE_INDEX_TEXT=false keeps the description but not the extra API call."""
    reconfigure(service, scene_index_text=False)

    result = await service.ingest_image(image_bytes=make_image(), mime_type="image/png")

    assert result.scene.status == "success"
    assert result.scene.indexed is False
    assert fake_gemini.text_calls == []
    assert fake_scene_store.count() == 0
    assert fake_store.get(result.image_id)["people_count"] == 2


# --- lifecycle --------------------------------------------------------------


def test_delete_removes_the_scene_vector(client, fake_scene_store):
    result = ingest(client, make_image())
    assert fake_scene_store.count() == 1

    response = client.delete(f"/api/v1/images/{result['image_id']}")

    assert response.status_code == 200
    assert fake_scene_store.count() == 0


def test_clear_empties_both_namespaces(client, fake_store, fake_scene_store):
    ingest(client, make_image(colour=(1, 2, 3)))
    ingest(client, make_image(colour=(4, 5, 6)))

    response = client.delete("/api/v1/images?confirm=DELETE")

    assert response.status_code == 200
    body = response.json()
    assert body["deleted_embeddings"] == 2
    assert body["deleted_scene_embeddings"] == 2
    assert fake_store.count() == 0
    assert fake_scene_store.count() == 0


def test_stats_report_the_scene_namespace(client):
    ingest(client, make_image())

    body = client.get("/api/v1/stats").json()

    assert body["total_embeddings"] == 1
    assert body["total_scene_embeddings"] == 1


# --- scene search -----------------------------------------------------------


def test_scene_search_returns_the_image_id_not_the_scene_id(client, fake_scene_store):
    result = ingest(client, make_image())

    response = client.post("/api/v1/search/scene", data={"query": "brick structure", "top_k": 5})

    assert response.status_code == 200
    hits = response.json()["results"]
    assert [hit["image_id"] for hit in hits] == [result["image_id"]]
    assert hits[0]["metadata"]["vector_type"] == "scene"


def test_scene_search_does_not_see_image_vectors(client, fake_store):
    """The two namespaces stay apart: an image search must not return scenes,
    and a scene search must not return images."""
    ingest(client, make_image())

    scene_hits = client.post("/api/v1/search/scene", data={"query": "anything"}).json()["results"]
    image_hits = client.post("/api/v1/search/text", data={"query": "anything"}).json()["results"]

    assert all(hit["metadata"]["vector_type"] == "scene" for hit in scene_hits)
    assert all("vector_type" not in (hit["metadata"] or {}) for hit in image_hits)


# --- fraud check ------------------------------------------------------------


@pytest.fixture
def fraud_client(service):
    """The fraud route, wired to the same faked service as `client`."""
    from fastapi.testclient import TestClient

    from app.main import create_app
    from app.services.embedding_service import get_embedding_service
    from app.services.fraud_service import FraudDetectionService, get_fraud_service

    app = create_app()
    app.dependency_overrides[get_fraud_service] = lambda: FraudDetectionService(embedding_service=service)
    app.dependency_overrides[get_embedding_service] = lambda: service
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def test_fraud_check_reports_the_scene(fraud_client):
    response = fraud_client.post(
        "/api/v1/fraud/check",
        data={"post_user": "u1", "latitude": 22.5, "longitude": 88.3},
        files={"file": ("visit.png", make_image(), "image/png")},
    )

    assert response.status_code == 200
    assert response.json()["scene"]["people_count"] == 2


# --- the vision client itself -----------------------------------------------


def test_schema_covers_every_question_the_prompt_asks():
    schema = build_schema()

    assert schema["required"] == [
        "people_count", "scene", "construction_state", "summary",
        "equipment", "materials", "activity_level", "ppe_observed",
    ]
    assert schema["properties"]["people_count"]["type"] == "INTEGER"
    # Enums, so a near-miss like "Building construction" can never be returned
    # and then miss an exact-match Pinecone filter.
    assert "Building Construction" in schema["properties"]["scene"]["enum"]
    assert "Cannot Determine" in schema["properties"]["ppe_observed"]["enum"]
    # Every choice the prompt offers has to be answerable under the schema.
    for line in PROMPT.splitlines():
        option = line.strip().lstrip("- ").strip()
        if option in ("Site Preparation", "Road Paving", "Warehouse", "Partially"):
            assert any(option in prop.get("enum", []) for prop in schema["properties"].values())


def _parse(body):
    client = GeminiVisionClient.__new__(GeminiVisionClient)
    client.model = "fake-vision"
    return client._parse(body)


def _candidate(text, **extra):
    return {"candidates": [{"content": {"parts": [{"text": text}]}, **extra}]}


ANSWER = {
    "people_count": 3,
    "scene": "Road Construction",
    "construction_state": "Road Paving",
    "summary": "A crew paves a stretch of road.",
    "equipment": ["roller", "paver"],
    "materials": ["asphalt"],
    "activity_level": "High",
    "ppe_observed": "Yes",
}


def _answer(**overrides):
    return _candidate(json.dumps({**ANSWER, **overrides}))


def test_parse_reads_the_structured_answer():
    scene = _parse({
        **_answer(),
        "usageMetadata": {
            "totalTokenCount": 1580, "promptTokenCount": 1350,
            "candidatesTokenCount": 230, "thoughtsTokenCount": 0,
        },
    })
    assert scene.people_count == 3
    assert scene.scene == "Road Construction"
    assert scene.construction_state == "Road Paving"
    assert scene.summary == "A crew paves a stretch of road."
    assert scene.equipment == ["roller", "paver"]
    assert scene.materials == ["asphalt"]
    assert scene.activity_level == "High"
    assert scene.ppe_observed == "Yes"
    assert (scene.total_tokens, scene.prompt_tokens, scene.output_tokens) == (1580, 1350, 230)


def test_parse_snaps_a_near_miss_label_onto_the_allowed_set():
    """A value outside the enum would miss every exact-match metadata filter."""
    scene = _parse(_answer(scene="building construction", activity_level="medium"))

    assert scene.scene == "Building Construction"
    assert scene.activity_level == "None"


def test_parse_bounds_a_runaway_list():
    """Observed live: a model looped and emitted 700+ array entries of its own
    reasoning. Unbounded, that all lands in the metadata."""
    scene = _parse(_answer(equipment=["crane", "crane", "excavator"] + [f"item-{i}" for i in range(99)]))

    assert scene.equipment[:3] == ["crane", "excavator", "item-0"]
    assert len(scene.equipment) == 15


def test_parse_coerces_a_nonsense_people_count():
    scene = _parse(_answer(people_count=-4))
    assert scene.people_count == 0


def test_parse_rejects_a_truncated_answer():
    """Structured output should prevent this; MAX_TOKENS is how it still happens."""
    with pytest.raises(GeminiAPIError, match="malformed JSON"):
        _parse(_candidate('{"people_count": 3, "sce', finishReason="MAX_TOKENS"))


def test_parse_rejects_a_blocked_response():
    with pytest.raises(GeminiAPIError, match="SAFETY"):
        _parse({"candidates": [], "promptFeedback": {"blockReason": "SAFETY"}})


def test_parse_rejects_a_candidate_with_no_text():
    with pytest.raises(GeminiAPIError, match="no text part"):
        _parse({"candidates": [{"content": {"parts": []}, "finishReason": "MAX_TOKENS"}]})


async def test_request_payload_matches_the_shape_verified_against_the_live_model():
    """The probe is only as good as its payload, and the payload is not
    exercised by any other test -- everything above it uses a fake."""
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        seen["key"] = request.url.params.get("key")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=_answer())

    client = GeminiVisionClient()
    client.api_key = "SECRET-KEY-VALUE"
    client.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        await client.analyse_image(b"raw-png-bytes", mime_type="image/png")
    finally:
        await client.close()

    assert seen["path"].endswith(":generateContent")
    assert seen["key"] == "SECRET-KEY-VALUE"

    parts = seen["body"]["contents"][0]["parts"]
    assert base64.b64decode(parts[0]["inlineData"]["data"]) == b"raw-png-bytes"
    assert parts[0]["inlineData"]["mimeType"] == "image/png"
    assert parts[1]["text"] == PROMPT

    config = seen["body"]["generationConfig"]
    # Gemini 2.5 takes thinkingBudget; 3.x answers it with "400 Request contains
    # an invalid argument" and wants thinkingLevel instead.
    assert config["thinkingConfig"] == {"thinkingBudget": 0}
    assert config["responseMimeType"] == "application/json"
    assert config["responseSchema"]["properties"]["summary"] == {"type": "STRING"}


@pytest.mark.parametrize("setting,expected", [
    ("0", {"thinkingBudget": 0}),
    ("512", {"thinkingBudget": 512}),
    ("low", {"thinkingLevel": "LOW"}),
    ("", None),
])
async def test_thinking_setting_maps_onto_the_right_field(setting, expected):
    """One setting, two model families: 2.5 wants a budget, 3.x wants a level."""
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=_answer())

    client = GeminiVisionClient()
    client.thinking = _thinking_config(setting)
    client.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        await client.analyse_image(b"raw-png-bytes")
    finally:
        await client.close()

    assert seen["body"]["generationConfig"].get("thinkingConfig") == expected


async def test_vision_errors_never_contain_the_api_key():
    def handler(request):
        return httpx.Response(429, json={"error": {"message": "rate limited"}})

    client = GeminiVisionClient()
    client.api_key = "SECRET-KEY-VALUE"
    client.max_retries = 0
    client.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(GeminiAPIError) as exc:
            await client.analyse_image(b"raw-png-bytes")
    finally:
        await client.close()

    assert "SECRET-KEY-VALUE" not in str(exc.value)
    assert "key=" not in str(exc.value)


def test_scene_text_wording_matches_the_count():
    def text(count):
        return SceneAnalysis(count, "Other", "Unknown", "").to_text()

    assert "People visible: no people." in text(0)
    assert "People visible: 1 person." in text(1)
    assert "People visible: 5 people." in text(5)
