"""The Decoy screen filing into the CRM itself (app/core/decoy_crm.py).

The CRM is a fake here, always: a test that reached the real `dealerhistory`
would write visits into the CRM. Our own table runs on the test schema.
"""
import asyncio
import io
from types import SimpleNamespace

import pytest
from PIL import Image

from app.core import decoy_crm, visit_index
from app.core.decoy_crm import TABLE, DecoyCrmError, DecoyCrmStore, photo_link, upload_id_of
from app.core.job_store import CREATE_TABLE_SQL as JOBS_DDL
from app.core.job_store import TABLE as JOBS
from app.core.submission_verdict import CREATE_TABLE_SQL as VERDICTS_DDL
from app.core.submission_verdict import TABLE as VERDICTS

BASE = "https://py-image-analysis.api.stage.example"


def _jpeg() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (64, 48), (120, 90, 60)).save(out, "JPEG")
    return out.getvalue()


class _Crm:
    """`dealerhistory` and its two lookups, in memory."""

    account_kind = 10

    def __init__(self):
        self.ihbs = {"233120949"}
        self.employees = {4014}
        self.rows = {}
        self.next_dh_id = 14111209
        self.fail = False

    def dealers_of_kind(self, ids, kind):
        return {one for one in ids if one in self.ihbs}

    def field_user(self, emp_id):
        return object() if emp_id in self.employees else None

    def dealer_profiles(self, ids):
        # The account's own stored point, for one never visited since the floor.
        return {one: SimpleNamespace(latitude=25.5, longitude=87.5, location="Own point")
                for one in ids if one in self.ihbs}

    def insert_visit(self, **row):
        if self.fail:
            raise RuntimeError("the CRM said no")
        dh_id, self.next_dh_id = self.next_dh_id, self.next_dh_id + 1
        self.rows[dh_id] = row
        return dh_id

    def delete_visit(self, dh_id, link):
        if self.rows.get(dh_id, {}).get("link") != link:
            return False
        del self.rows[dh_id]
        return True


class _Jobs:
    def __init__(self):
        self.dropped = []

    def drop_waiting(self, subjects):
        self.dropped += subjects
        return len(subjects)


@pytest.fixture
def crm():
    return _Crm()


@pytest.fixture
def store(record_tables, crm):
    record_tables.ensure_table(TABLE, decoy_crm.CREATE_TABLE_SQL)
    record_tables.execute(f"DELETE FROM {TABLE}")
    yield DecoyCrmStore(db=record_tables, crm=crm, jobs=_Jobs())
    record_tables.execute(f"DELETE FROM {TABLE}")


def _file(store, **changes):
    fields = {"photo": _jpeg(), "photo_mime": "image/jpeg", "dealer_id": "233120949",
              "post_user": "4014", "visit_date": "2026-10-20", "latitude": 26.0906,
              "longitude": 87.9386, "location": "Purnia", "note": "demo", "base_url": BASE}
    return store.file(**{**fields, **changes})


def test_a_filed_decoy_is_a_crm_visit_linking_to_our_photo(store, crm):
    row = _file(store)

    visit = crm.rows[row["crm_dh_id"]]
    assert row["crm_dh_id"] == 14111209
    assert row["photo_url"] == f"{BASE}/api/v1/decoy/crm/{row['id']}/photo" == visit["link"]
    assert visit == {"dealer_id": "233120949", "post_user": "4014", "visit_date": "2026-10-20",
                     "latitude": 26.0906, "longitude": 87.9386, "location": "Purnia",
                     "link": row["photo_url"],
                     "remarks": "<b>Discussion:&nbsp;</b>Others Discussion(Decoy test: demo)"}
    assert store.all() == [row] and store.count() == 1


def test_the_pipeline_reads_the_photo_from_the_row_for_that_exact_link_only(store):
    row = _file(store)

    assert store.photo_for_link(row["photo_url"])[1] == "image/jpeg"
    assert store.photo_for_link(row["photo_url"])[0] == store.photo(row["id"])[0]
    # The same path on another host is somebody else's link: fetched, not served.
    assert store.photo_for_link(photo_link("https://elsewhere.example", row["id"])) is None
    assert upload_id_of("https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI_1.png") is None


def test_fetch_image_serves_our_link_out_of_the_row(store, monkeypatch):
    from app.core.image_fetch import fetch_image

    row = _file(store)
    monkeypatch.setattr(decoy_crm, "get_decoy_crm_store", lambda: store)
    data, mime = asyncio.run(fetch_image(row["photo_url"]))
    assert (data, mime) == store.photo(row["id"])


def test_without_a_place_it_files_at_the_ihbs_latest_visit(store, crm, record_tables):
    record_tables.ensure_table(visit_index.TABLE, visit_index.CREATE_TABLE_SQL)
    record_tables.execute(f"DELETE FROM {visit_index.TABLE}")
    record_tables.execute(
        f"INSERT INTO {visit_index.TABLE} (dh_id, source_url, visit_date, latitude, longitude, "
        "dealer_id, post_user, location) VALUES (900003, 'https://example.invalid/3.png', "
        "'2026-10-04', 26.1, 87.9, '233120949', '4014', 'Purnia')")
    try:
        row = _file(store, latitude=None, longitude=None, location="")
        assert (row["latitude"], row["longitude"], row["location"]) == (26.1, 87.9, "Purnia")
    finally:
        record_tables.execute(f"DELETE FROM {visit_index.TABLE}")


def test_an_ihb_never_visited_since_the_floor_is_filed_at_its_own_point(store, record_tables):
    record_tables.ensure_table(visit_index.TABLE, visit_index.CREATE_TABLE_SQL)
    record_tables.execute(f"DELETE FROM {visit_index.TABLE}")
    row = _file(store, latitude=None, longitude=None, location="")
    assert (row["latitude"], row["longitude"], row["location"]) == (25.5, 87.5, "Own point")


@pytest.mark.parametrize("changes, said", [
    ({"dealer_id": "999000001"}, "not an IHB account"),
    ({"post_user": "9900001"}, "no field employee"),
    ({"dealer_id": "Purnia"}, "Choose the IHB"),
    ({"visit_date": "2026-03-31"}, "below the date floor"),
    ({"visit_date": "2999-01-01"}, "future"),
    ({"visit_date": "20/10/2026"}, "not a date"),
    ({"latitude": 91.0}, "Latitude"),
])
def test_what_the_crm_would_never_feed_is_refused_and_nothing_is_written(store, crm, changes, said):
    with pytest.raises(DecoyCrmError, match=said):
        _file(store, **changes)
    assert crm.rows == {} and store.count() == 0


def test_a_crm_that_refuses_the_row_leaves_nothing_of_ours_behind(store, crm):
    crm.fail = True
    with pytest.raises(RuntimeError):
        _file(store)
    assert store.count() == 0


def test_removing_takes_the_visit_back_out_of_the_crm_and_the_index(store, crm, record_tables):
    row = _file(store)
    record_tables.ensure_table(visit_index.TABLE, visit_index.CREATE_TABLE_SQL)
    record_tables.execute(
        f"INSERT INTO {visit_index.TABLE} (dh_id, source_url, latitude, longitude, dealer_id) "
        "VALUES (%s, %s, 26.0906, 87.9386, '233120949')", (row["crm_dh_id"], row["photo_url"]))

    assert store.remove(row["id"]) is True
    assert crm.rows == {} and store.count() == 0
    assert store.jobs.dropped == [f"dh:{row['crm_dh_id']}"]
    assert record_tables.select(f"SELECT count(*) AS n FROM {visit_index.TABLE} WHERE dh_id = %s",
                                (row["crm_dh_id"],))[0]["n"] == 0
    assert store.remove(row["id"]) is False


def test_outcomes_are_the_latest_job_and_the_verdict(store, record_tables):
    row = _file(store)
    dh_id = row["crm_dh_id"]
    record_tables.ensure_table(JOBS, JOBS_DDL)
    record_tables.ensure_table(VERDICTS, VERDICTS_DDL)
    record_tables.execute(f"DELETE FROM {JOBS} WHERE dh_id = %s", (dh_id,))
    record_tables.execute(f"DELETE FROM {VERDICTS} WHERE dh_id = %s", (dh_id,))
    try:
        record_tables.execute(
            f"INSERT INTO {JOBS} (step, subject, dh_id, state, outcome) VALUES "
            "('intake', %s, %s, 'done', 'queued_fraud'), ('verdict', %s, %s, 'done', 'in_review')",
            (f"dh:{dh_id}", dh_id, f"dh:{dh_id}-v", dh_id))
        record_tables.execute(
            f"INSERT INTO {VERDICTS} (image_id, subject, state, fraud, dh_id) "
            "VALUES ('img-1', %s, 'in_review', 'suspected', %s)", (f"dh:{dh_id}", dh_id))

        assert store.outcomes([dh_id, None]) == {dh_id: {
            "step": "verdict", "state": "done", "outcome": "in_review", "error": "",
            "verdict_state": "in_review", "fraud": "suspected"}}
    finally:
        record_tables.execute(f"DELETE FROM {JOBS} WHERE dh_id = %s", (dh_id,))
        record_tables.execute(f"DELETE FROM {VERDICTS} WHERE dh_id = %s", (dh_id,))


# --- the routes -----------------------------------------------------------------------


@pytest.fixture
def routed(store, monkeypatch):
    from app.api.v1.endpoints import decoy
    from app.config import get_settings

    monkeypatch.setattr(decoy, "get_decoy_crm_store", lambda: store)
    monkeypatch.setattr(get_settings(), "db_host", "crm.invalid", raising=False)
    monkeypatch.setattr(get_settings(), "public_base_url", BASE, raising=False)
    return store


def test_the_routes_file_list_serve_and_remove(routed, crm, client):
    filed = client.post("/api/v1/decoy/crm",
                        data={"dealer_id": "233120949", "post_user": "4014", "visit_date": "2026-10-20",
                              "latitude": "26.0906", "longitude": "87.9386", "note": "demo"},
                        files={"file": ("site.jpg", _jpeg(), "image/jpeg")})
    assert filed.status_code == 200, filed.text
    upload = filed.json()["upload"]
    assert upload["crm_dh_id"] == 14111209 and "visit 14111209" in filed.json()["message"]
    assert upload["photo_url"] == f"{BASE}/api/v1/decoy/crm/{upload['id']}/photo"

    listed = client.get("/api/v1/decoy/crm").json()
    assert listed["total"] == 1 and listed["uploads"][0]["crm_dh_id"] == 14111209

    photo = client.get(f"/api/v1/decoy/crm/{upload['id']}/photo")
    assert photo.status_code == 200 and photo.headers["content-type"] == "image/jpeg"

    assert client.delete(f"/api/v1/decoy/crm/{upload['id']}").json()["total"] == 0
    assert crm.rows == {}
    assert client.delete(f"/api/v1/decoy/crm/{upload['id']}").status_code == 404


def test_the_route_refuses_a_made_up_ihb_with_the_reason(routed, crm, client):
    refused = client.post("/api/v1/decoy/crm",
                          data={"dealer_id": "999000001", "post_user": "4014"},
                          files={"file": ("site.jpg", _jpeg(), "image/jpeg")})
    assert refused.status_code == 400 and "not an IHB account" in refused.json()["detail"]
    assert crm.rows == {}
