"""Tests for the scene probe that runs alongside every image embedding."""
import base64
import json

import httpx
import pytest

from app.core.gemini_client import GeminiAPIError
from app.core.image_fields import (
    BOOL_FIELDS,
    LIST_FIELDS,
    MAX_LIST_ITEMS,
    MODEL_FIELDS,
    TEXT_FIELDS,
)
from app.core.vision_client import (
    PROMPT,
    GeminiVisionClient,
    SceneAnalysis,
    _thinking_config,
    build_schema,
)
from tests.conftest import ingest, make_image


def gemini_vision_client():
    """A probe pinned to a Gemini model, whatever the configured default is.

    These tests fake the Gemini REST transport to check the payload and the retry
    ladder. The default vision model is a Claude one, and a Claude model is sent
    to the Claude adapter, never to that transport, so a client built on the
    default would bypass the fake and test nothing here.
    """
    client = GeminiVisionClient()
    client.model = "gemini-2.5-flash"
    return client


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
    assert scene["ppe_observed"] == ["helmet"]


def test_scene_lands_on_the_image_vector_metadata(client, fake_store):
    result = ingest(client, make_image())

    metadata = fake_store.get(result["image_id"])
    assert metadata["people_count"] == 2
    assert metadata["scene"] == "Building Construction"
    assert metadata["construction_state"] == "Masonry"
    # Lists are comma-joined, not JSON-encoded, so a substring filter reads well.
    assert metadata["materials"] == "bricks, sand"


def test_the_image_is_the_only_vector_an_ingest_writes(client, fake_store, fake_gemini):
    """The scene answers ride on the image vector's metadata; they are not a
    vector of their own any more, and nothing embeds text at all."""
    result = ingest(client, make_image())

    assert list(fake_store.records) == [result["image_id"]]
    assert len(fake_gemini.image_calls) == 1
    assert not hasattr(fake_gemini, "embed_text")


def test_the_description_is_recorded_even_though_nothing_embeds_it(client, fake_store):
    """`scene_text` is what the model wrote. It is worth keeping and exporting
    whether or not it is ever turned into a vector."""
    result = ingest(client, make_image())

    expected = (
        "Scene: Building Construction. Construction state: Masonry. "
        "People visible: 2 people. Activity level: Moderate. PPE observed: helmet. "
        "Equipment: concrete mixer. Materials: bricks, sand. "
        "Workers laying brick on an unfinished two-storey structure."
    )
    assert result["scene"]["scene_text"] == expected
    assert fake_store.get(result["image_id"])["scene_text"] == expected


# --- failure is never fatal -------------------------------------------------


def test_probe_failure_still_stores_the_image(client, fake_vision, fake_store):
    fake_vision.fail_with = GeminiAPIError("Gemini API returned 429 for model 'x'", status_code=429)

    result = ingest(client, make_image())

    assert result["status"] == "success"
    assert fake_store.exists(result["image_id"])
    assert result["scene"]["status"] == "error"
    assert "429" in result["scene"]["message"]


async def test_a_sparse_answer_still_produces_a_description(service, fake_vision):
    """Nothing recognisable in the frame still yields the labels, so the record
    is never blank."""
    fake_vision.scene = SceneAnalysis(
        people_count=0, scene="Other", construction_state="Unknown", summary="",
        model="fake-vision",
    )

    result = await service.ingest_image(image_bytes=make_image(), mime_type="image/png")

    assert result.status == "success"
    assert result.scene.status == "success"
    assert "Scene: Other." in result.scene.scene_text


# --- switches ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_disabled_skips_the_probe_entirely(service, fake_vision, fake_store):
    reconfigure(service, scene_analysis_enabled=False)

    result = await service.ingest_image(image_bytes=make_image(), mime_type="image/png")

    assert result.status == "success"
    assert fake_vision.calls == []
    assert result.scene.status == "disabled"
    # The image vector is still written; it is the scene that was skipped.
    assert fake_store.exists(result.image_id)


@pytest.mark.asyncio
async def test_the_probe_is_the_only_extra_call_an_ingest_makes(service, fake_gemini, fake_vision):
    """One `embedContent` and one `generateContent`. There used to be a second
    embed on the description, and the free tier's 1,000-a-day ceiling is why
    there is not: it halved how many images a day could be ingested."""
    await service.ingest_image(image_bytes=make_image(), mime_type="image/png")

    assert len(fake_gemini.image_calls) == 1
    assert len(fake_vision.calls) == 1


# --- lifecycle --------------------------------------------------------------


def test_delete_removes_the_image_vector(client, fake_store):
    result = ingest(client, make_image())
    assert fake_store.count() == 1

    response = client.delete(f"/api/v1/images/{result['image_id']}")

    assert response.status_code == 200
    assert fake_store.count() == 0


def test_clear_empties_the_namespace(client, fake_store):
    ingest(client, make_image(colour=(1, 2, 3)))
    ingest(client, make_image(colour=(4, 5, 6)))

    response = client.delete("/api/v1/images?confirm=DELETE")

    assert response.status_code == 200
    body = response.json()
    assert body["deleted_embeddings"] == 2
    # One namespace, so there is no second count to report and the field is gone.
    assert "deleted_scene_embeddings" not in body
    assert fake_store.count() == 0


def test_stats_report_the_one_namespace(client):
    ingest(client, make_image())

    body = client.get("/api/v1/stats").json()

    assert body["total_embeddings"] == 1
    assert "total_scene_embeddings" not in body


# --- search -----------------------------------------------------------------


@pytest.mark.parametrize("route", ["/api/v1/search/text", "/api/v1/search/scene"])
def test_the_text_search_routes_are_gone(client, route):
    """Both embedded a typed query, and nothing embeds text any more. A 404 is
    the honest answer; a route that quietly returned nothing would read as an
    empty corpus."""
    assert client.post(route, data={"query": "brick structure"}).status_code == 404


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

    # `required` on every field is the whole mechanism for killing presence
    # bias: it forces the key onto every answer, so a blank means blank rather
    # than "the model did not think this worth mentioning".
    assert schema["required"] == MODEL_FIELDS
    assert schema["propertyOrdering"] == MODEL_FIELDS
    assert set(schema["properties"]) == set(MODEL_FIELDS)

    # Enums, so a near-miss like "Dealer Shop" can never be returned and then
    # miss an exact-match metadata filter.
    assert "dealer_shop_exterior" in schema["properties"]["primary_subject"]["enum"]
    assert schema["properties"]["people_count"]["type"] == "INTEGER"
    assert schema["properties"]["steel_visible"]["type"] == "BOOLEAN"
    assert schema["properties"]["materials_present"]["type"] == "ARRAY"

    # A presence flag is never nullable: separating absent from unstated is its
    # entire job, and a null reintroduces the bias it exists to remove.
    for name in BOOL_FIELDS:
        assert "nullable" not in schema["properties"][name], name
    # Every place the model can emit free text is bounded *structurally*, in
    # the schema, not trimmed afterwards -- by then the tokens are spent and a
    # runaway has already cut the JSON off mid-string.
    assert schema["properties"]["signboard_text"]["maxLength"] == 200
    for name in TEXT_FIELDS:
        assert schema["properties"][name].get("maxLength"), name
    # Arrays need the count bounded as well as the items. A loop emitting
    # "bricks" over and over is schema-legal at every step: duplicates are valid
    # JSON and each item is in the enum. Only maxItems stops it.
    for name in LIST_FIELDS:
        assert schema["properties"][name].get("maxItems"), name

    # Every field the prompt lists has to be answerable under the schema.
    asked = {line[2:].split(":", 1)[0] for line in PROMPT.splitlines() if line.startswith("- ")}
    assert set(MODEL_FIELDS) <= asked


def _parse(body):
    client = GeminiVisionClient.__new__(GeminiVisionClient)
    client.model = "fake-vision"
    return client._parse(body)


def _candidate(text, **extra):
    return {"candidates": [{"content": {"parts": [{"text": text}]}, **extra}]}


ANSWER = {
    "primary_subject": "construction_site",
    "setting": "outdoor",
    "locale": "semi_urban",
    "subject_confidence": "high",
    "construction_present": True,
    "construction_stage": "structural_frame",
    "equipment_present": ["mixer", "ladder"],
    "work_activity": "active_work",
    "materials_present": ["tmt_bars_rods", "sand"],
    "steel_visible": True,
    "steel_form": "tmt_bars",
    "steel_quantity_band": "several_bundles",
    "text_present": True,
    "signboard_present": True,
    "signboard_text": "SHYAM STEEL DEALER",
    "brands_visible": ["Shyam Steel"],
    "own_brand_visible": True,
    "people_count": 3,
    "is_selfie": False,
    "faces_visible_count": 2,
    "people_activity": "working",
    "ppe_observed": ["helmet", "gloves"],
    "lighting_condition": "daylight_bright",
    "time_of_day_estimate": "midday",
    "sky_condition": "clear",
    "ground_surface": "soil_earth",
    "image_orientation": "landscape",
    "image_quality": "sharp",
    "exposure": "normal",
    "image_usable": True,
    "description": "A crew works on the frame of a two-storey building.",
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
    # The whole questionnaire is kept...
    assert scene.fields["primary_subject"] == "construction_site"
    assert scene.fields["steel_quantity_band"] == "several_bundles"
    assert scene.fields["own_brand_visible"] is True
    # ...and a field the answer left out still gets a value, because `required`
    # means a missing key is the model's mistake, not a third kind of answer.
    assert scene.fields["watermark_present"] is False
    assert scene.fields["watermark_text"] is None

    # The eight legacy names are aliases into it, not a second reading.
    assert scene.people_count == 3
    assert scene.scene == "construction_site"
    assert scene.construction_state == "structural_frame"
    assert scene.summary == "A crew works on the frame of a two-storey building."
    assert scene.equipment == ["mixer", "ladder"]
    assert scene.materials == ["tmt_bars_rods", "sand"]
    assert scene.activity_level == "active_work"
    assert scene.ppe_observed == ["helmet", "gloves"]
    assert (scene.total_tokens, scene.prompt_tokens, scene.output_tokens) == (1580, 1350, 230)


def test_parse_snaps_a_near_miss_label_onto_the_allowed_set():
    """A value outside the enum would miss every exact-match metadata filter."""
    scene = _parse(_answer(primary_subject="Construction_Site", ground_surface="tarmac"))

    assert scene.fields["primary_subject"] == "construction_site"
    # Unplaceable, and the field forbids null, so it lands on the honest end of
    # the scale rather than on a value that was never observed.
    assert scene.fields["ground_surface"] == "not_visible"


def test_parse_drops_an_item_that_is_not_in_the_enum():
    """An off-enum list item is unmatchable, which is worse than absent."""
    scene = _parse(_answer(materials_present=["bricks", "unicorns", "sand"]))

    assert scene.fields["materials_present"] == ["bricks", "sand"]


def test_parse_bounds_a_runaway_list():
    """Observed live: a model looped and emitted 700+ array entries of its own
    reasoning. Unbounded, that all lands in the metadata."""
    scene = _parse(_answer(brands_visible=["Tata", "Tata", "ACC"] + [f"item-{i}" for i in range(99)]))

    assert scene.fields["brands_visible"][:3] == ["Tata", "ACC", "item-0"]
    assert len(scene.fields["brands_visible"]) == MAX_LIST_ITEMS


def test_parse_never_lets_an_identifier_through_a_transcription():
    """The prompt asks for this. The prompt is an instruction, not a guarantee,
    and the answer is written to a CSV, a vector store and a flat file."""
    scene = _parse(_answer(
        signboard_text="KUNDAN TRADERS GSTIN No.-09EKPPK5854F1Z5 Mob. 9835000000",
    ))

    assert "09EKPPK5854F1Z5" not in scene.fields["signboard_text"]
    assert "9835000000" not in scene.fields["signboard_text"]
    assert "KUNDAN TRADERS" in scene.fields["signboard_text"]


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

    client = gemini_vision_client()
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
    # `build_prompt()`, not the module-level PROMPT: the client builds its prompt
    # when it is constructed, because the stage definitions are editable at runtime
    # and a publish has to reach the next photograph rather than the next deploy.
    # PROMPT is a snapshot taken at import, and asserting on it only held while
    # nothing could change underneath it.
    from app.core.image_fields import build_prompt

    assert parts[1]["text"] == build_prompt()

    config = seen["body"]["generationConfig"]
    # Gemini 2.5 takes thinkingBudget; 3.x answers it with "400 Request contains
    # an invalid argument" and wants thinkingLevel instead.
    assert config["thinkingConfig"] == {"thinkingBudget": 0}
    assert config["responseMimeType"] == "application/json"
    assert config["responseSchema"]["required"] == MODEL_FIELDS
    # The same picture has to produce the same row, or the answers cannot be
    # counted or compared across a re-run.
    assert config["temperature"] == 0.0
    # A ceiling, not a reservation: a call capped here that uses 1,343 tokens
    # bills 1,343. It exists so a long answer is never cut off mid-JSON.
    assert config["maxOutputTokens"] == 5000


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

    client = gemini_vision_client()
    client.thinking = _thinking_config(setting)
    client.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        await client.analyse_image(b"raw-png-bytes")
    finally:
        await client.close()

    assert seen["body"]["generationConfig"].get("thinkingConfig") == expected


async def test_a_truncated_answer_is_retried_hotter_and_the_waste_is_billed():
    """The one failure a different temperature is known to fix.

    At temperature 0 the decoder can fall into a repetition loop inside a free
    text field and run to the output cap, so the JSON is cut off. Measured on a
    live 50-image run: 5 images, each burning the full 10,000-token cap.
    """
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(body["generationConfig"]["temperature"])
        if len(calls) == 1:
            return httpx.Response(200, json={
                "candidates": [{"content": {"parts": [{"text": '{"primary_sub'}]},
                                "finishReason": "MAX_TOKENS"}],
                "usageMetadata": {"promptTokenCount": 2400, "candidatesTokenCount": 10000},
            })
        return httpx.Response(200, json={
            **_answer(),
            "usageMetadata": {"promptTokenCount": 2400, "candidatesTokenCount": 600},
        })

    client = gemini_vision_client()
    client.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        scene = await client.analyse_image(b"raw-png-bytes")
    finally:
        await client.close()

    assert calls == [0.0, 0.5]
    assert scene.fields["primary_subject"] == "construction_site"
    # Both attempts are on the bill. Google charges for the runaway whether or
    # not we could parse it, and a total that omits it understates the run.
    assert scene.prompt_tokens == 4800
    assert scene.output_tokens == 10600


async def test_a_probe_that_fails_every_rung_still_reports_what_it_spent():
    def handler(request):
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": '{"primary_sub'}]},
                            "finishReason": "MAX_TOKENS"}],
            "usageMetadata": {"promptTokenCount": 2400, "candidatesTokenCount": 10000},
        })

    client = gemini_vision_client()
    client.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(GeminiAPIError) as exc:
            await client.analyse_image(b"raw-png-bytes")
    finally:
        await client.close()

    # Both rungs tried, both answers thrown away, both answers paid for. This
    # body has no complete pair in it, so there is nothing to salvage either.
    assert exc.value.usage["candidatesTokenCount"] == 20000


async def test_an_answer_that_truncates_at_every_rung_is_salvaged_not_lost():
    """The fields come back in a fixed order, so an answer that died inside a
    transcription still has everything before it correctly filled in. Throwing
    fifty good fields away because the fifty-first ran long is the worse trade."""
    body = json.dumps(ANSWER)
    # Cut it off *inside* the value of `signboard_text`, which is where a
    # non-Latin transcription actually runs away.
    cut = body[:body.index('"signboard_text"') + len('"signboard_text": "SHYAM')]
    assert not cut.endswith('"')  # genuinely mid-string, not on a boundary

    def handler(request):
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": cut}]},
                            "finishReason": "MAX_TOKENS"}],
            "usageMetadata": {"promptTokenCount": 2400, "candidatesTokenCount": 2000},
        })

    client = gemini_vision_client()
    client.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        scene = await client.analyse_image(b"raw-png-bytes")
    finally:
        await client.close()

    assert scene.truncated is True
    assert scene.answer_temperature == 0.5
    # Everything written before the cut survived.
    assert scene.fields["primary_subject"] == "construction_site"
    assert scene.fields["materials_present"] == ["tmt_bars_rods", "sand"]
    assert scene.fields["steel_visible"] is True
    assert scene.fields["text_present"] is True
    # Everything after it was never written. A nullable field says so...
    assert scene.fields["signboard_text"] is None
    assert scene.fields["description"] is None
    # ...but a field that forbids null cannot, and falls back to its default.
    # `people_count` reads 0 here and a genuine empty photograph also reads 0,
    # which is precisely the presence bias this schema exists to remove. That
    # is why `truncated` is recorded: nothing downstream may count a partial
    # row's unwritten fields as observations.
    assert scene.fields["people_count"] == 0
    assert scene.truncated is True
    # Both attempts billed.
    assert scene.output_tokens == 4000


def test_salvage_gives_up_when_nothing_complete_survived():
    from app.core.image_fields import salvage_json

    assert salvage_json('{"primary_sub') is None
    assert salvage_json("") is None
    # A whole object needs no repair.
    assert salvage_json('{"a": 1}') == {"a": 1}
    # A cut inside a nested array drops that array, not the fields before it.
    assert salvage_json('{"a": 1, "b": ["x", "y') == {"a": 1}
    # A comma inside a string is not a field separator.
    assert salvage_json('{"a": "x, y", "b": "unfin') == {"a": "x, y"}
    # Nor is an escaped quote a string terminator.
    assert salvage_json('{"a": "he said \\"hi\\", ok", "b": "unfin') == {"a": 'he said "hi", ok'}


async def test_a_schema_the_model_rejects_is_retried_without_the_array_bound():
    """`maxItems` is documented on Gemini's Schema type but unverified against
    2.5-flash. If it were wrong, every ingest would 400 -- not just the images
    the bound protects -- so the client gives the bound up rather than the run."""
    seen = []

    def handler(request):
        schema = json.loads(request.content)["generationConfig"]["responseSchema"]
        seen.append("maxItems" in json.dumps(schema))
        if seen[-1]:
            return httpx.Response(400, json={"error": {"message": "Invalid JSON payload"}})
        return httpx.Response(200, json=_answer())

    client = gemini_vision_client()
    client.max_retries = 0
    client.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        scene = await client.analyse_image(b"raw-png-bytes")
    finally:
        await client.close()

    assert seen == [True, False]
    assert scene.fields["primary_subject"] == "construction_site"
    # Given up structurally, still enforced on the way in.
    assert client.schema["properties"]["brands_visible"].get("maxItems") is None
    runaway = _parse(_answer(brands_visible=[f"b{i}" for i in range(50)]))
    assert len(runaway.fields["brands_visible"]) == MAX_LIST_ITEMS


async def test_a_400_is_not_retried_hotter():
    """Only truncation is temperature's to fix; everything else is final."""
    calls = []

    def handler(request):
        calls.append(json.loads(request.content)["generationConfig"]["temperature"])
        return httpx.Response(400, json={"error": {"message": "invalid argument"}})

    client = gemini_vision_client()
    client.max_retries = 0
    client.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(GeminiAPIError):
            await client.analyse_image(b"raw-png-bytes")
    finally:
        await client.close()

    # Two calls, both at 0.0: the second is the schema fallback giving up
    # `maxItems`, not a hotter rung. A 400 that survives that is final.
    assert calls == [0.0, 0.0]


async def test_vision_errors_never_contain_the_api_key():
    def handler(request):
        return httpx.Response(429, json={"error": {"message": "rate limited"}})

    client = gemini_vision_client()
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
