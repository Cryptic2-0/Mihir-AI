"""The seven progress and brand routes, over the test tables and a fake visit DB.

`get_record_db` is pinned to the throwaway test database in a fixture here and
that is not a convenience: the routes resolve it themselves rather than taking it
as a dependency, so an unpinned test would read whatever `RECORD_DB_HOST` points
at. A suite that can be aimed at the real database by an unset environment
variable eventually will be.
"""
import pytest

from app.core.scene_record import join_list
from app.core.visit_db import DealerProfile, VisitDatabaseError, VisitDetail

CENTRE_LAT, CENTRE_LON = 26.015341, 89.970726


@pytest.fixture(autouse=True)
def pinned_record_db(monkeypatch, record_db):
    """Every route in this file reads the test tables or nothing at all."""
    if record_db is None:
        pytest.skip("No record database; see tests/conftest.py::record_tables")
    monkeypatch.setattr("app.core.record_db.get_record_db", lambda: record_db)
    return record_db


class FakeVisitDb:
    def __init__(self, visits=(), profile=None, error=None):
        self._visits = list(visits)
        self._profile = profile
        self._error = error

    def site_visits(self, dealer_id, date_from=None, date_to=None, limit=0):
        if self._error:
            raise self._error
        return list(self._visits)

    def dealer_profiles(self, dealer_ids):
        wanted = list(dealer_ids)
        if self._profile is None or not wanted:
            return {}
        return {wanted[0]: self._profile}


class FakeUrlStore:
    def __init__(self, mapping=None):
        self._mapping = dict(mapping or {})

    def image_ids_for_urls(self, urls):
        return {url: self._mapping[url] for url in urls if url in self._mapping}


class FakeSceneStore:
    def __init__(self, records=None):
        self._records = dict(records or {})

    def get_many(self, image_ids):
        return {i: self._records[i] for i in image_ids if i in self._records}


def wire(monkeypatch, visits=(), profile=None, ids=None, records=None, error=None):
    """Point both endpoint modules and `read_dealer` at fakes."""
    fake_db = FakeVisitDb(visits, profile, error)
    for module in ("progress", "brands"):
        monkeypatch.setattr(
            f"app.api.v1.endpoints.{module}.get_visit_db", lambda: fake_db, raising=False
        )
    monkeypatch.setattr(
        "app.core.url_record.get_url_record_store", lambda: FakeUrlStore(ids)
    )
    monkeypatch.setattr(
        "app.core.scene_record.get_scene_record_store", lambda: FakeSceneStore(records)
    )
    return fake_db


def visit(url, day="2026-08-01", lat=CENTRE_LAT, lon=CENTRE_LON, selfie_status=1, remarks=None):
    return VisitDetail(
        source_url=url, visit_date=day, entry_timestamp=f"{day} 09:00:00",
        latitude=lat, longitude=lon, dealer_id="233150871", post_user="U1",
        selfie_status=selfie_status, remarks=remarks,
    )


def scene_row(stage="structural_frame", brands=()):
    return {
        "construction_stage": stage,
        "construction_present": True,
        "subject_confidence": "high",
        "image_quality": "sharp",
        "image_usable": True,
        "formwork_present": False,
        "scaffolding_present": False,
        "storeys_visible": 2,
        "work_activity": "no_workers",
        "equipment_present": [],
        "materials_present": ["tmt_bars_rods"],
        "brands_visible": join_list(list(brands)),
    }


# --- GET /progress/stages -----------------------------------------------------


def test_stages_lists_the_ladder_and_admits_the_model_is_unconfigured(client):
    """The route a caller should read first, and the refusal it reports."""
    body = client.get("/api/v1/progress/stages").json()
    assert [row["stage"] for row in body["stages"]] == [
        "not_started", "excavation_foundation", "plinth", "structural_frame",
        "slab_cast", "plaster_finishing", "complete",
    ]
    assert body["stage_count"] == 7
    # The ANSWERABLE half only. A caller builds its stage filter off this list,
    # so a value the model can no longer give must not appear in it.
    assert body["off_ladder"] == ["renovation", "indeterminate"]
    # ...and the retired rungs are served apart, for filtering HISTORY. They are
    # deliberately not aliased forward to `slab_cast`: the rename cannot recover
    # the roof/floor distinction, because `roof_slab` never held it. All four old
    # spellings are listed since stages became rows -- each is a registry entry of
    # its own, so a finding stored under any of them still resolves to a stage.
    assert body["legacy_stages"] == [
        "roof_slab", "walls_masonry", "roofing_slab", "plastering_finishing",
    ]
    assert not set(body["legacy_stages"]) & set(body["off_ladder"])
    assert "roof_slab" not in [row["stage"] for row in body["stages"]]
    assert body["completion_configured"] is False
    assert body["completion_basis"] == "unconfigured"
    assert all(row["completion_pct"] is None for row in body["stages"])
    assert body["problems"] == []


def test_stages_publishes_the_weighting_behind_every_reading(client):
    """The vote is only auditable if the weights are on the wire."""
    body = client.get("/api/v1/progress/stages").json()
    assert body["confidence_weights"] == {"high": 1.0, "medium": 0.6, "low": 0.3}
    assert body["quality_weights"]["sharp"] == 1.0
    assert "selfie_rejected" in body["drop_reasons"]
    assert "not_ingested" in body["drop_reasons"]
    assert "no_scene_record" in body["drop_reasons"]


def test_stages_needs_no_database_at_all(client, monkeypatch):
    monkeypatch.setattr(
        "app.api.v1.endpoints.progress.get_visit_db",
        lambda: (_ for _ in ()).throw(VisitDatabaseError("no DB_HOST")),
    )
    assert client.get("/api/v1/progress/stages").status_code == 200


# --- GET /progress/dealer -----------------------------------------------------


def test_dealer_progress_answers_with_a_stage_and_a_timeline(client, monkeypatch):
    wire(
        monkeypatch,
        visits=[
            visit("u1", day="2026-06-18"),
            visit("u2", day="2026-06-22"),
            visit("u3", day="2026-08-18"),
        ],
        profile=DealerProfile(
            dealer_id="233150871", dealer_name="REZZAK", account_title="IHB OWNER",
            account_type_id=10, dealer_type="Inactive", pin_no="783335",
        ),
        ids={"u1": "i1", "u2": "i2", "u3": "i3"},
        records={
            "i1": scene_row("excavation_foundation"),
            "i2": scene_row("structural_frame"),
            "i3": scene_row("structural_frame"),
        },
    )
    response = client.get("/api/v1/progress/dealer", params={"dealer_id": "233150871"})
    assert response.status_code == 200
    body = response.json()

    assert body["profile"]["account_title"] == "IHB OWNER"
    assert body["visits_read"] == 3
    assert body["images_read"] == 3
    assert len(body["sites"]) == 1

    site = body["sites"][0]
    assert site["site_id"] == "233150871-1"
    assert site["index"] == 1
    assert site["first_visit"] == "2026-06-18"
    assert site["last_visit"] == "2026-08-18"
    assert site["days_in_stage"] == 57

    reading = site["reading"]
    assert reading["stage"] == "structural_frame"
    # 3, not 2: `plinth` sits between the foundation and the frame on the current
    # ladder. See app/core/stage_model.LADDER.
    assert reading["stage_index"] == 3
    assert reading["stage_count"] == 7
    assert reading["images_counted"] == 3
    assert reading["completion_pct"] is None
    assert reading["completion_basis"] == "unconfigured"
    assert reading["indicators"]["storeys_max"] == 2
    assert reading["indicators"]["materials"] == {"tmt_bars_rods": 3}

    assert [point["day"] for point in site["timeline"]] == [
        "2026-06-18", "2026-06-22", "2026-08-18"
    ]
    assert [point["reached"] for point in site["timeline"]] == [
        "excavation_foundation", "structural_frame", "structural_frame"
    ]


def test_the_timeline_can_be_left_out_for_a_list_screen(client, monkeypatch):
    wire(monkeypatch, visits=[visit("u1")], ids={"u1": "i1"}, records={"i1": scene_row()})
    body = client.get(
        "/api/v1/progress/dealer", params={"dealer_id": "233150871", "timeline": "false"}
    ).json()
    assert body["sites"][0]["timeline"] == []
    assert body["sites"][0]["reading"]["stage"] == "structural_frame"


def test_a_rejected_selfie_is_reported_as_the_reason_not_hidden(client, monkeypatch):
    wire(
        monkeypatch,
        visits=[visit("u1", selfie_status=2)],
        ids={"u1": "i1"},
        records={"i1": scene_row("slab_cast")},
    )
    reading = client.get(
        "/api/v1/progress/dealer", params={"dealer_id": "233150871"}
    ).json()["sites"][0]["reading"]
    assert reading["stage"] is None
    assert reading["dropped"]["selfie_rejected"] == 1
    assert "rejected" in reading["message"]


def test_the_radius_and_the_half_life_are_request_parameters(client, monkeypatch):
    far_lat = CENTRE_LAT + 900 / 111_320.0
    wire(
        monkeypatch,
        visits=[visit("u1"), visit("u2", lat=far_lat)],
        ids={"u1": "i1", "u2": "i2"},
        records={"i1": scene_row(), "i2": scene_row("slab_cast")},
    )
    wide = client.get(
        "/api/v1/progress/dealer",
        params={"dealer_id": "233150871", "cluster_radius_m": 2000},
    ).json()
    assert len(wide["sites"]) == 1
    assert wide["cluster_radius_m"] == 2000.0

    tight = client.get(
        "/api/v1/progress/dealer",
        params={"dealer_id": "233150871", "cluster_radius_m": 150},
    ).json()
    assert len(tight["sites"]) == 2


def test_a_malformed_date_is_a_400(client, monkeypatch):
    wire(monkeypatch)
    response = client.get(
        "/api/v1/progress/dealer",
        params={"dealer_id": "233150871", "date_from": "last-tuesday"},
    )
    assert response.status_code == 400
    assert "YYYY-MM-DD" in response.json()["detail"]


def test_no_visit_database_configured_is_a_503(client, monkeypatch):
    """The service is fine; the screen can say so and fall back."""
    monkeypatch.setattr(
        "app.api.v1.endpoints.progress.get_visit_db",
        lambda: (_ for _ in ()).throw(VisitDatabaseError("DB_HOST is not set")),
    )
    response = client.get("/api/v1/progress/dealer", params={"dealer_id": "1"})
    assert response.status_code == 503
    assert "DB_HOST" in response.json()["detail"]


def test_a_failed_visit_query_is_a_502_not_a_503(client, monkeypatch):
    """A different thing for a caller to retry than a missing configuration."""
    wire(monkeypatch, error=VisitDatabaseError("Query failed: lost connection"))
    response = client.get("/api/v1/progress/dealer", params={"dealer_id": "233150871"})
    assert response.status_code == 502


def test_an_account_with_no_visits_is_a_200_with_a_reason(client, monkeypatch):
    """Not a 404: "this account has no visits" is an answer."""
    wire(monkeypatch, visits=[])
    body = client.get("/api/v1/progress/dealer", params={"dealer_id": "233150871"}).json()
    assert body["sites"] == []
    assert body["visits_read"] == 0
    assert "No visit is logged" in body["message"]


# --- GET /progress/dealers ----------------------------------------------------


def test_several_accounts_in_one_request(client, monkeypatch):
    wire(monkeypatch, visits=[visit("u1")], ids={"u1": "i1"}, records={"i1": scene_row()})
    body = client.get(
        "/api/v1/progress/dealers", params=[("dealer_id", "1"), ("dealer_id", "2")]
    ).json()
    assert [row["dealer_id"] for row in body] == ["1", "2"]
    assert all(row["sites"][0]["reading"]["stage"] == "structural_frame" for row in body)
    # The timeline is off by default here.
    assert body[0]["sites"][0]["timeline"] == []


def test_a_repeated_account_is_asked_for_once(client, monkeypatch):
    wire(monkeypatch, visits=[visit("u1")], ids={"u1": "i1"}, records={"i1": scene_row()})
    body = client.get(
        "/api/v1/progress/dealers",
        params=[("dealer_id", "1"), ("dealer_id", "1"), ("dealer_id", "2")],
    ).json()
    assert [row["dealer_id"] for row in body] == ["1", "2"]


def test_too_many_accounts_is_refused_rather_than_served_slowly(client, monkeypatch):
    wire(monkeypatch)
    response = client.get(
        "/api/v1/progress/dealers",
        params=[("dealer_id", str(n)) for n in range(60)],
    )
    assert response.status_code == 400
    assert "PROGRESS_MAX_DEALERS" in response.json()["detail"]


def test_one_account_failing_does_not_drop_it_from_the_list(client, monkeypatch):
    """A row that silently vanished is worse than one that says why."""
    wire(monkeypatch, error=VisitDatabaseError("Query failed: lost connection"))
    body = client.get(
        "/api/v1/progress/dealers", params=[("dealer_id", "1"), ("dealer_id", "2")]
    ).json()
    assert len(body) == 2
    assert all("Could not be read" in row["message"] for row in body)


def test_no_accounts_at_all_is_a_422_from_the_signature(client, monkeypatch):
    wire(monkeypatch)
    assert client.get("/api/v1/progress/dealers").status_code == 422


# --- GET /progress/summary ----------------------------------------------------


def _put(store, image_id, stage, created="2026-08-01 09:00:00"):
    store.put({
        "image_id": image_id,
        "created_at": created,
        "construction_stage": stage or "",
        "construction_present": bool(stage),
        "scene": "construction_site",
        "primary_subject": "construction_site",
    })


def test_summary_reports_the_mix_and_which_denominator_it_used(client, scene_records):
    _put(scene_records, "i1", "structural_frame")
    _put(scene_records, "i2", "structural_frame")
    _put(scene_records, "i3", "slab_cast")
    _put(scene_records, "i4", None)

    body = client.get("/api/v1/progress/summary").json()
    assert body["images"] == 4
    assert body["on_ladder_images"] == 3
    assert body["counts"] == "images"
    by_stage = {row["stage"]: row for row in body["stages"]}
    assert by_stage["structural_frame"]["images"] == 2
    assert by_stage["structural_frame"]["share"] == pytest.approx(2 / 3)
    assert body["completion_configured"] is False


def test_summary_never_touches_the_visit_database(client, scene_records, monkeypatch):
    """The whole reason it exists: the same answer per account is 450,000 lookups."""
    monkeypatch.setattr(
        "app.api.v1.endpoints.progress.get_visit_db",
        lambda: (_ for _ in ()).throw(AssertionError("the summary must not read MySQL")),
    )
    _put(scene_records, "i1", "slab_cast")
    assert client.get("/api/v1/progress/summary").status_code == 200


def test_summary_on_an_empty_corpus(client, scene_records):
    body = client.get("/api/v1/progress/summary").json()
    assert body["images"] == 0
    assert all(row["share"] == 0.0 for row in body["stages"])


# --- GET /brands/* ------------------------------------------------------------


def test_the_catalogue_states_its_provenance(client):
    body = client.get("/api/v1/brands/catalog").json()
    assert body["categories"] == ["own", "steel", "cement", "building", "incidental"]
    assert set(body["sources"]) == {"corpus", "declared", "questionnaire", "trade"}
    keys = {row["key"] for row in body["brands"]}
    assert "shyam_steel" in keys and "shyam_century" in keys
    assert "tmt" in body["generic_words"]


def test_the_catalogue_needs_no_database(client, monkeypatch):
    monkeypatch.setattr(
        "app.core.record_db.get_record_db",
        lambda: (_ for _ in ()).throw(AssertionError("no database needed")),
    )
    assert client.get("/api/v1/brands/catalog").status_code == 200


def _put_brands(store, image_id, brands, own=False, created="2026-08-01 09:00:00"):
    store.put({
        "image_id": image_id,
        "created_at": created,
        "brands_visible": join_list(list(brands)),
        "own_brand_visible": own,
        "text_present": True,
        "scene": "dealer_shop_exterior",
        "primary_subject": "dealer_shop_exterior",
    })


def test_the_rollup_folds_the_spellings_and_names_the_tail(client, scene_records):
    _put_brands(scene_records, "i1", ["SHYAM STEEL"], own=True)
    _put_brands(scene_records, "i2", ["Shyam Steel"], own=True)
    _put_brands(scene_records, "i3", ["TATA TISCON"])
    _put_brands(scene_records, "i4", ["TOPCEM"])

    body = client.get("/api/v1/brands/rollup").json()
    assert body["images"] == 4
    assert body["images_with_brand"] == 3
    counts = {row["key"]: row["images"] for row in body["brands"]}
    assert counts["shyam_steel"] == 2
    assert counts["tata"] == 1
    assert body["unmatched"] == [{"text": "TOPCEM", "images": 1}]
    assert body["categories"]["own"] == 2
    assert body["truncated"] is False


def test_the_rollup_takes_a_window_and_a_subject(client, scene_records):
    _put_brands(scene_records, "i1", ["SHYAM STEEL"], own=True, created="2026-07-01 09:00:00")
    _put_brands(scene_records, "i2", ["UltraTech"], created="2026-08-01 09:00:00")
    body = client.get("/api/v1/brands/rollup", params={"date_from": "2026-08-01"}).json()
    assert body["images"] == 1
    assert [row["key"] for row in body["brands"]] == ["ultratech"]
    assert body["date_from"] == "2026-08-01"


def test_the_rollup_rejects_a_malformed_date(client):
    response = client.get("/api/v1/brands/rollup", params={"date_from": "August"})
    assert response.status_code == 400


def test_brands_by_dealer_compares_declared_with_observed(client, monkeypatch):
    wire(
        monkeypatch,
        visits=[visit("u1"), visit("u2")],
        profile=DealerProfile(
            dealer_id="D1", dealer_name="A Dealer", account_title="Dealer",
            other_brand="tata then shyam",
        ),
        ids={"u1": "i1", "u2": "i2"},
        records={
            "i1": scene_row(brands=["SHYAM STEEL"]),
            "i2": scene_row(brands=["UltraTech"]),
        },
    )
    body = client.get("/api/v1/brands/dealer", params={"dealer_id": "D1"}).json()
    assert body["declared_text"] == "tata then shyam"
    assert {row["key"] for row in body["declared"]} == {"tata", "shyam_steel"}
    assert body["agreed"] == ["Shyam Steel"]
    assert body["declared_not_seen"] == ["Tata Tiscon"]
    assert body["seen_not_declared"] == ["UltraTech"]
    assert body["images"] == 2


def test_brands_by_dealer_needs_a_visit_database(client, monkeypatch):
    monkeypatch.setattr(
        "app.api.v1.endpoints.brands.get_visit_db",
        lambda: (_ for _ in ()).throw(VisitDatabaseError("DB_HOST is not set")),
    )
    assert client.get("/api/v1/brands/dealer", params={"dealer_id": "D1"}).status_code == 503
