"""Saved decoy coordinates: up to ten named places a decoy can be filed at.

The store runs on the test schema (`record_tables`); the routes through the app.
"""
import pytest

from app.core.decoy_sites import MAX_SITES, TABLE, DecoySiteStore, DecoySitesFull


@pytest.fixture
def sites(record_tables):
    store = DecoySiteStore(record_tables)
    store.db  # noqa: B018 -- the table, in the test schema
    record_tables.execute(f"DELETE FROM {TABLE}")
    yield store
    record_tables.execute(f"DELETE FROM {TABLE}")


def test_a_saved_place_comes_back_in_the_order_it_was_added(sites):
    first = sites.add("Salt Lake", 22.5726, 88.3639)
    sites.add("  Howrah  ", 22.5958, 88.2636)

    listed = sites.all()
    assert [site["name"] for site in listed] == ["Salt Lake", "Howrah"]
    assert listed[0] == {**first, "latitude": 22.5726, "longitude": 88.3639}


def test_no_more_than_ten(sites):
    for n in range(MAX_SITES):
        sites.add(f"Site {n}", 22.0 + n / 100, 88.0)
    with pytest.raises(DecoySitesFull):
        sites.add("One too many", 23.0, 88.0)


@pytest.mark.parametrize("name, latitude, longitude", [
    ("", 22.5, 88.3), ("   ", 22.5, 88.3), ("Nowhere", 91.0, 88.3), ("Nowhere", 22.5, 181.0),
])
def test_a_place_without_a_name_or_off_the_globe_is_refused(sites, name, latitude, longitude):
    with pytest.raises(ValueError):
        sites.add(name, latitude, longitude)


def test_a_place_can_be_moved_renamed_and_removed(sites):
    site = sites.add("Salt Lake", 22.5726, 88.3639)

    moved = sites.update(site["site_id"], "Salt Lake, Sector V", 22.5765, 88.4318)
    assert (moved["name"], moved["latitude"]) == ("Salt Lake, Sector V", 22.5765)

    assert sites.remove(site["site_id"]) is True
    assert sites.all() == []
    assert sites.remove(site["site_id"]) is False


def test_the_routes_list_add_update_and_remove(sites, client):
    added = client.post("/api/v1/decoy/sites", json={"name": "Salt Lake", "latitude": 22.5726,
                                                     "longitude": 88.3639})
    assert added.status_code == 200
    site_id = added.json()["site_id"]

    listed = client.get("/api/v1/decoy/sites").json()
    assert listed["max"] == MAX_SITES and [s["name"] for s in listed["sites"]] == ["Salt Lake"]

    updated = client.put(f"/api/v1/decoy/sites/{site_id}",
                         json={"name": "Sector V", "latitude": 22.5765, "longitude": 88.4318})
    assert updated.status_code == 200 and updated.json()["name"] == "Sector V"

    assert client.delete(f"/api/v1/decoy/sites/{site_id}").status_code == 200
    assert client.get("/api/v1/decoy/sites").json()["sites"] == []
    assert client.delete(f"/api/v1/decoy/sites/{site_id}").status_code == 404


def test_the_routes_say_why_a_place_was_refused(sites, client):
    for n in range(MAX_SITES):
        sites.add(f"Site {n}", 22.0, 88.0)
    full = client.post("/api/v1/decoy/sites", json={"name": "Eleventh", "latitude": 22.0,
                                                    "longitude": 88.0})
    assert full.status_code == 400 and "10" in full.json()["detail"]

    sites.remove(sites.all()[0]["site_id"])
    off = client.post("/api/v1/decoy/sites", json={"name": "Pole", "latitude": 95.0,
                                                   "longitude": 88.0})
    assert off.status_code == 422 or off.status_code == 400
