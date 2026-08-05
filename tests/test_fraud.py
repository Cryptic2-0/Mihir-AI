"""Tests for the four-stage fraud check.

Similarity here is scripted rather than derived from real pixels: each image is
handed an explicit unit vector, so a test can put a pair at exactly 0.97 or
exactly 0.40 and assert which stage fires. That is the only way to test a
threshold without the assertion depending on what a real embedding model
happens to think of two synthetic PNGs.
"""
import math

import pytest
from fastapi.testclient import TestClient

from app.core.geo import bounding_box, haversine_m
from app.main import create_app
from app.services.embedding_service import EmbeddingService, get_embedding_service
from app.services.fraud_service import FraudDetectionService, get_fraud_service
from tests.conftest import EMBED_DIM, make_image

# A dealer in Odisha, taken from the sample data, so the latitude the
# longitude-scaling depends on is a realistic one.
LAT, LON = 21.534786, 84.734650


def unit(similarity: float, axis: int = 1):
    """A unit vector whose cosine against `base()` is exactly `similarity`.

    Two such vectors on *different* axes have cosine equal to the product of
    their similarities, which keeps every pairwise score in a test predictable.
    """
    vector = [0.0] * EMBED_DIM
    vector[0] = similarity
    vector[axis] = math.sqrt(max(0.0, 1.0 - similarity**2))
    return vector


def base():
    return unit(1.0)


class ScriptedGemini:
    """Returns the vector a test registered for a given set of image bytes."""

    def __init__(self):
        self.vectors = {}

    def register(self, image_bytes: bytes, vector):
        self.vectors[image_bytes] = list(vector)

    async def embed_image(self, image_bytes: bytes, mime_type: str = "image/jpeg", task_type: str = "RETRIEVAL_DOCUMENT"):
        return self.vectors[image_bytes]

    async def embed_text(self, text: str, task_type: str = "RETRIEVAL_QUERY"):
        # Only the scene description reaches this path; the fraud stages all
        # run off the image vector.
        return [float(len(text) % 7)] + [0.0] * (EMBED_DIM - 1)

    async def close(self):
        pass


@pytest.fixture
def scripted_gemini():
    return ScriptedGemini()


@pytest.fixture
def fraud_service(scripted_gemini, fake_store, image_store, fake_vision, fake_scene_store):
    embeddings = EmbeddingService(
        gemini_client=scripted_gemini,
        vector_store=fake_store,
        image_store=image_store,
        vision_client=fake_vision,
        scene_store=fake_scene_store,
    )
    return FraudDetectionService(embedding_service=embeddings), embeddings


@pytest.fixture
def fraud_client(fraud_service):
    fraud, embeddings = fraud_service
    app = create_app()
    app.dependency_overrides[get_fraud_service] = lambda: fraud
    app.dependency_overrides[get_embedding_service] = lambda: embeddings
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def seed(fake_store, image_id, vector, post_user, lat, lon, dealer_id="D1", timestamp="2026-07-01 09:00:00"):
    fake_store.upsert(
        ids=[image_id],
        embeddings=[list(vector)],
        metadatas=[{
            "post_user": post_user, "latitude": lat, "longitude": lon,
            "dealer_id": dealer_id, "entry_timestamp": timestamp, "has_gps": True,
        }],
    )


def offset(lat, lon, north_m=0.0, east_m=0.0):
    """Shift a coordinate by a distance in metres."""
    dlat = north_m / 111_320.0
    dlon = east_m / (111_320.0 * math.cos(math.radians(lat)))
    return lat + dlat, lon + dlon


def check(client, scripted_gemini, vector, post_user="4482", lat=LAT, lon=LON, colour=(10, 20, 30), store=True):
    image_bytes = make_image(colour=colour)
    scripted_gemini.register(image_bytes, vector)
    response = client.post(
        "/api/v1/fraud/check",
        data={"post_user": post_user, "latitude": lat, "longitude": lon, "store": str(store).lower()},
        files={"file": ("visit.png", image_bytes, "image/png")},
    )
    assert response.status_code == 200, response.text
    return response.json()


def codes(payload):
    return [f["code"] for f in payload["findings"]]


# --- geometry ---------------------------------------------------------------


def test_haversine_matches_known_distance():
    # One degree of latitude is ~111.2 km anywhere on the globe.
    assert haversine_m(0.0, 0.0, 1.0, 0.0) == pytest.approx(111_195, rel=0.001)


def test_bounding_box_covers_the_radius_at_this_latitude():
    min_lat, max_lat, min_lon, max_lon = bounding_box(LAT, LON, 100.0)
    # The edge midpoints sit at the radius; the corners are further out, which
    # is why the exact haversine check still runs afterwards.
    assert haversine_m(LAT, LON, max_lat, LON) == pytest.approx(100, rel=0.01)
    assert haversine_m(LAT, LON, LAT, max_lon) == pytest.approx(100, rel=0.01)
    assert min_lat < LAT < max_lat and min_lon < LON < max_lon
    assert haversine_m(LAT, LON, max_lat, max_lon) > 100


# --- stage 1: same user, same area ------------------------------------------


def test_duplicate_in_same_area_is_flagged_and_still_stored(fraud_client, scripted_gemini, fake_store):
    seed(fake_store, "prior", base(), post_user="4482", lat=LAT, lon=LON)
    before = fake_store.count()

    payload = check(fraud_client, scripted_gemini, unit(0.97))

    assert payload["verdict"] == "duplicate"
    assert codes(payload)[0] == "duplicate_same_area"
    # The verdict reports it; storage is no longer gated on the verdict.
    assert payload["stored"] is True and payload["indexed"] is True
    assert fake_store.count() == before + 1


def test_high_similarity_below_the_duplicate_cutoff_alerts_but_still_stores(fraud_client, scripted_gemini, fake_store):
    seed(fake_store, "prior", base(), post_user="4482", lat=LAT, lon=LON)

    payload = check(fraud_client, scripted_gemini, unit(0.92))

    assert payload["verdict"] == "alert"
    assert "reused_same_area" in codes(payload)
    assert payload["stored"] is True, "evidence of reuse still has to be kept"


def test_prior_visit_that_looks_nothing_alike_is_a_scene_mismatch(fraud_client, scripted_gemini, fake_store):
    seed(fake_store, "prior", base(), post_user="4482", lat=LAT, lon=LON)

    payload = check(fraud_client, scripted_gemini, unit(0.20))

    assert payload["verdict"] == "alert"
    assert "scene_mismatch" in codes(payload)


def test_stage_one_ignores_a_prior_visit_outside_the_radius(fraud_client, scripted_gemini, fake_store):
    far_lat, far_lon = offset(LAT, LON, north_m=400.0)
    seed(fake_store, "prior", base(), post_user="4482", lat=far_lat, lon=far_lon)

    payload = check(fraud_client, scripted_gemini, unit(0.97))

    assert "duplicate_same_area" not in codes(payload)
    assert payload["verdict"] != "duplicate"


def test_stage_one_ignores_another_users_visit_at_the_same_spot(fraud_client, scripted_gemini, fake_store):
    seed(fake_store, "prior", base(), post_user="9999", lat=LAT, lon=LON)

    payload = check(fraud_client, scripted_gemini, unit(0.97))

    assert "duplicate_same_area" not in codes(payload)


# --- stage 2: same user, elsewhere ------------------------------------------


def test_same_picture_reused_at_another_location_is_flagged(fraud_client, scripted_gemini, fake_store):
    far_lat, far_lon = offset(LAT, LON, north_m=12_000.0)
    seed(fake_store, "other-town", base(), post_user="4482", lat=far_lat, lon=far_lon, dealer_id="D9")

    payload = check(fraud_client, scripted_gemini, unit(0.97))

    assert "reused_elsewhere" in codes(payload)
    finding = next(f for f in payload["findings"] if f["code"] == "reused_elsewhere")
    assert finding["neighbours"][0]["image_id"] == "other-town"
    assert finding["neighbours"][0]["distance_m"] == pytest.approx(12_000, rel=0.01)


def test_a_visit_inside_the_same_area_does_not_also_count_as_elsewhere(fraud_client, scripted_gemini, fake_store):
    seed(fake_store, "prior", base(), post_user="4482", lat=LAT, lon=LON)

    payload = check(fraud_client, scripted_gemini, unit(0.97))

    assert "reused_elsewhere" not in codes(payload)


# --- stage 3: other users nearby --------------------------------------------


def test_another_user_with_the_same_picture_nearby_is_flagged(fraud_client, scripted_gemini, fake_store):
    near_lat, near_lon = offset(LAT, LON, east_m=300.0)
    seed(fake_store, "theirs", base(), post_user="1123", lat=near_lat, lon=near_lon)

    payload = check(fraud_client, scripted_gemini, unit(0.96))

    assert "shared_across_users" in codes(payload)
    finding = next(f for f in payload["findings"] if f["code"] == "shared_across_users")
    assert finding["neighbours"][0]["post_user"] == "1123"


def test_another_user_beyond_the_cross_user_radius_is_not_flagged_by_stage_three(fraud_client, scripted_gemini, fake_store):
    far_lat, far_lon = offset(LAT, LON, east_m=900.0)
    seed(fake_store, "theirs", base(), post_user="1123", lat=far_lat, lon=far_lon)

    payload = check(fraud_client, scripted_gemini, unit(0.96))

    assert "shared_across_users" not in codes(payload)


# --- stage 4: anywhere in the corpus ----------------------------------------


def test_near_duplicate_far_away_and_by_another_user_is_caught_by_the_last_stage(fraud_client, scripted_gemini, fake_store):
    far_lat, far_lon = offset(LAT, LON, north_m=50_000.0)
    seed(fake_store, "stranger", base(), post_user="1123", lat=far_lat, lon=far_lon)

    payload = check(fraud_client, scripted_gemini, unit(0.97))

    assert "global_near_duplicate" in codes(payload)
    assert payload["verdict"] == "alert"
    assert payload["stored"] is True


def test_stage_four_does_not_repeat_a_neighbour_an_earlier_stage_already_named(fraud_client, scripted_gemini, fake_store):
    seed(fake_store, "prior", base(), post_user="4482", lat=LAT, lon=LON)

    payload = check(fraud_client, scripted_gemini, unit(0.97))

    assert "global_near_duplicate" not in codes(payload)


# --- clean ------------------------------------------------------------------


def test_a_novel_image_is_clean_and_gets_indexed(fraud_client, scripted_gemini, fake_store):
    # 0.85 x 0.85 = 0.7225: unremarkable -- above the mismatch floor, well
    # below the reuse threshold. That band is what a normal second visit is.
    seed(fake_store, "prior", unit(0.85, axis=2), post_user="4482", lat=LAT, lon=LON)
    before = fake_store.count()

    payload = check(fraud_client, scripted_gemini, unit(0.85, axis=3))

    assert payload["verdict"] == "clean"
    assert payload["findings"] == []
    assert payload["stored"] is True and payload["indexed"] is True
    assert fake_store.count() == before + 1
    assert payload["stages_run"] == [
        "same_user_same_area", "same_user_elsewhere", "cross_user_same_area", "global_near_duplicate",
    ]


def test_an_empty_corpus_yields_no_findings(fraud_client, scripted_gemini):
    payload = check(fraud_client, scripted_gemini, base())

    assert payload["verdict"] == "clean"
    assert payload["findings"] == []


def test_store_false_runs_the_checks_without_indexing(fraud_client, scripted_gemini, fake_store):
    # 0.85 x 0.85 = 0.7225: unremarkable -- above the mismatch floor, well
    # below the reuse threshold. That band is what a normal second visit is.
    seed(fake_store, "prior", unit(0.85, axis=2), post_user="4482", lat=LAT, lon=LON)
    before = fake_store.count()

    payload = check(fraud_client, scripted_gemini, unit(0.85, axis=3), store=False)

    assert payload["verdict"] == "clean"
    assert payload["indexed"] is False
    assert fake_store.count() == before


# --- request validation -----------------------------------------------------


def test_findings_are_ordered_worst_first(fraud_client, scripted_gemini, fake_store):
    near_lat, near_lon = offset(LAT, LON, east_m=200.0)
    seed(fake_store, "prior", base(), post_user="4482", lat=LAT, lon=LON)
    seed(fake_store, "theirs", base(), post_user="1123", lat=near_lat, lon=near_lon)

    payload = check(fraud_client, scripted_gemini, unit(0.97))

    assert codes(payload)[0] == "duplicate_same_area"
    assert "shared_across_users" in codes(payload)


def test_an_out_of_range_latitude_is_rejected(fraud_client, scripted_gemini):
    image_bytes = make_image()
    scripted_gemini.register(image_bytes, base())
    response = fraud_client.post(
        "/api/v1/fraud/check",
        data={"post_user": "4482", "latitude": 95.0, "longitude": LON},
        files={"file": ("visit.png", image_bytes, "image/png")},
    )
    assert response.status_code == 422


def test_a_non_image_upload_is_rejected(fraud_client):
    response = fraud_client.post(
        "/api/v1/fraud/check",
        data={"post_user": "4482", "latitude": LAT, "longitude": LON},
        files={"file": ("notes.txt", b"not an image", "text/plain")},
    )
    assert response.status_code == 400
