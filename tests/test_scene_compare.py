"""Tests for scene-aware matching -- the second opinion on top of the pixels."""
import pytest

from app.core.scene_match import (
    SceneComparison,
    combined_score,
    compare_fields,
    jaccard,
    record_from_metadata,
)
from app.core.vision_client import SceneAnalysis

from tests.conftest import ingest, make_image

QUERY = {
    "people_count": 2,
    "scene": "Building Construction",
    "construction_state": "Masonry",
    "activity_level": "Moderate",
    "ppe_observed": ["helmet"],
    "equipment": ["concrete mixer"],
    "materials": ["bricks", "sand"],
}


def test_an_identical_record_agrees_on_everything():
    result = compare_fields(QUERY, dict(QUERY))
    assert result.agreement == 1.0
    assert result.differing_fields == []


def test_a_different_site_disagrees_on_the_labels():
    other = {**QUERY, "scene": "Road Construction", "construction_state": "Road Paving"}
    result = compare_fields(QUERY, other)

    assert "scene" in result.differing_fields
    assert "construction_state" in result.differing_fields
    assert "activity_level" in result.matched_fields
    assert 0 < result.agreement < 1


def test_a_missing_field_is_skipped_rather_than_counted_against_the_match():
    """A row written before a field existed must not drag its image down."""
    partial = {"scene": "Building Construction", "construction_state": "Masonry"}
    result = compare_fields(QUERY, partial)

    for skipped in ("activity_level", "equipment", "materials"):
        assert skipped not in result.matched_fields
        assert skipped not in result.differing_fields
    # Only the two recorded labels were comparable, and both agree.
    assert result.agreement == 1.0


def test_an_empty_list_is_compared_but_an_absent_one_is_not():
    """Absent and empty are different answers, and score differently."""
    absent = compare_fields(QUERY, {"scene": "Building Construction"})
    empty = compare_fields(QUERY, {"scene": "Building Construction", "equipment": []})

    assert "equipment" not in absent.differing_fields
    # The query has a mixer and this record says there is none: a disagreement.
    assert "equipment" in empty.differing_fields


def test_no_record_at_all_yields_no_agreement():
    assert compare_fields(QUERY, None).agreement is None


def test_two_empty_lists_agree():
    """"Neither picture has machinery in it" is agreement, not disagreement."""
    assert jaccard([], []) == 1.0


def test_list_overlap_is_case_insensitive():
    assert jaccard(["Bricks", "Sand"], ["bricks", "sand"]) == 1.0
    assert jaccard(["bricks"], ["bricks", "sand"]) == pytest.approx(0.5)


def test_people_count_has_to_be_equal():
    result = compare_fields(QUERY, {**QUERY, "people_count": 7})
    assert "people_count" in result.differing_fields


def test_with_no_scene_evidence_the_combined_score_is_the_image_score():
    """An un-probed image ranks exactly the way it always did."""
    assert combined_score(0.82, SceneComparison(), scene_weight=0.3) == 0.82


def test_zero_weight_restores_image_only_ranking():
    comparison = SceneComparison(scene_score=0.1, agreement=0.1)
    assert combined_score(0.82, comparison, scene_weight=0.0) == 0.82


def test_the_two_scene_signals_are_averaged_before_being_weighted():
    """One signal must not count twice, and a missing one must not penalise."""
    comparison = SceneComparison(scene_score=0.6, agreement=0.8)
    assert combined_score(1.0, comparison, 0.5) == pytest.approx(0.5 * 1.0 + 0.5 * 0.7)

    one_signal = SceneComparison(scene_score=0.7)
    assert combined_score(1.0, one_signal, 0.5) == pytest.approx(0.85)


def test_metadata_is_a_fallback_when_there_is_no_csv_row():
    rebuilt = record_from_metadata({
        "scene": "Warehouse",
        "construction_state": "Material Storage",
        "activity_level": "Low",
        "ppe_observed": [],
        "people_count": 1,
        "equipment": "",
        "materials": "sand, aggregate",
    })
    assert rebuilt["materials"] == ["sand", "aggregate"]
    assert rebuilt["equipment"] == []


def test_metadata_without_any_scene_fields_is_not_a_record():
    assert record_from_metadata({"filename": "a.png"}) is None


# --- through the API --------------------------------------------------------


def match(client, image_bytes, **data):
    response = client.post(
        "/api/v1/match",
        data={"store_query": "false", **data},
        files={"file": ("q.png", image_bytes, "image/png")},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_match_reports_the_query_scene_and_the_matched_scene(client):
    stored = make_image(colour=(90, 90, 90))
    ingest(client, stored, image_id="cmp-1")

    body = match(client, stored)
    assert body["query_scene"]["scene"] == "Building Construction"
    assert body["match"]["scene"]["scene"] == "Building Construction"
    assert body["match"]["scene"]["recorded"] is True
    assert body["ranked_by"] == "combined"


def test_match_scores_both_comparisons_separately(client):
    stored = make_image(colour=(91, 91, 91))
    ingest(client, stored, image_id="cmp-2")

    comparison = match(client, stored)["match"]["comparison"]
    assert comparison["image_score"] == pytest.approx(1.0)
    # Same canned answers on both sides, so every field agrees.
    assert comparison["agreement"] == 1.0
    assert comparison["scene_score"] is not None
    assert comparison["differing_fields"] == []


def test_score_stays_the_image_similarity_even_when_the_ranking_is_combined(client):
    """Filters and thresholds are calibrated on this number; it must not move."""
    stored = make_image(colour=(92, 92, 92))
    ingest(client, stored, image_id="cmp-3")

    ref = match(client, stored)["match"]
    assert ref["score"] == pytest.approx(ref["comparison"]["image_score"])


def test_turning_the_comparison_off_restores_the_old_response(client):
    stored = make_image(colour=(93, 93, 93))
    ingest(client, stored, image_id="cmp-4")

    body = match(client, stored, compare_scene="false")
    assert body["ranked_by"] == "image"
    assert body["query_scene"] is None
    assert body["match"]["comparison"] is None


def test_the_comparison_re_ranks_the_candidates(client, service, fake_vision):
    """The whole point: the image search chooses, the scene evidence orders.

    Two stored images, and a query whose pixels are closer to the one whose
    scene disagrees. With the scene weighted in, the agreeing one wins.
    """
    fake_vision.scene = SceneAnalysis(
        people_count=0, scene="Road Construction", construction_state="Road Paving",
        summary="Resurfacing a carriageway.", equipment=["roller"], materials=["asphalt"],
        activity_level="High", ppe_observed=["helmet"], model="fake-vision",
        prompt_tokens=800, output_tokens=100, thought_tokens=0,
    )
    ingest(client, make_image(colour=(200, 10, 10)), image_id="road")

    fake_vision.scene = SceneAnalysis(
        people_count=9, scene="Demolition", construction_state="Demolition",
        summary="A structure being taken down.", equipment=["breaker"], materials=["rubble"],
        activity_level="None", ppe_observed=[], model="fake-vision",
        prompt_tokens=800, output_tokens=100, thought_tokens=0,
    )
    ingest(client, make_image(colour=(201, 11, 11)), image_id="demo")

    # The query reads as road work, like "road" does.
    fake_vision.scene = SceneAnalysis(
        people_count=0, scene="Road Construction", construction_state="Road Paving",
        summary="Resurfacing a carriageway.", equipment=["roller"], materials=["asphalt"],
        activity_level="High", ppe_observed=["helmet"], model="fake-vision",
        prompt_tokens=800, output_tokens=100, thought_tokens=0,
    )
    service.settings = service.settings.model_copy(update={"match_scene_weight": 0.9})

    body = match(client, make_image(colour=(202, 12, 12)), alternatives="1")
    assert body["match"]["image_id"] == "road"
    assert body["match"]["comparison"]["agreement"] == 1.0
    assert body["alternatives"][0]["comparison"]["agreement"] < 1.0


def test_an_indexed_query_is_not_probed_twice(client, fake_vision):
    """The ingest already read the upload; paying for a second look is waste."""
    stored = make_image(colour=(94, 94, 94))
    fake_vision.calls.clear()

    body = match(client, stored, index_query="true", store_query="true")
    assert len(fake_vision.calls) == 1
    assert body["query_scene"] is not None


def test_match_reports_what_the_check_cost(client):
    stored = make_image(colour=(95, 95, 95))
    ingest(client, stored, image_id="cmp-5")

    usage = match(client, stored)["usage"]
    assert usage["vision_input_tokens"] == 803
    assert usage["image_embed_tokens"] > 0
    assert usage["cost_usd"] > 0


def test_a_scene_search_failure_leaves_the_match_intact(client, service, fake_gemini, gemini_error):
    """Scene evidence is an extra. Losing it must not lose the match."""
    stored = make_image(colour=(96, 96, 96))
    ingest(client, stored, image_id="cmp-6")
    fake_gemini.fail_text_with = gemini_error

    body = match(client, stored)
    assert body["match"]["image_id"] == "cmp-6"
    assert body["match"]["comparison"]["scene_score"] is None
    # The CSV row still supports the field-level half of the comparison.
    assert body["match"]["comparison"]["agreement"] == 1.0


def test_search_hits_carry_their_scene_record(client):
    stored = make_image(colour=(97, 97, 97))
    ingest(client, stored, image_id="cmp-7")

    response = client.post(
        "/api/v1/search/image",
        data={"top_k": "3"},
        files={"file": ("q.png", stored, "image/png")},
    )
    assert response.status_code == 200, response.text
    hit = response.json()["results"][0]
    assert hit["scene"]["construction_state"] == "Masonry"
