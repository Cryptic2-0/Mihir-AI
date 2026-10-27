"""The Decoy screen's two lists: ten decoy employees and ten decoy IHBs.

The stores run on the test schema (`record_tables`); the routes through the app.
"""
import pytest

from app.core import decoy_presets, visit_index
from app.core.decoy_presets import (
    EMPLOYEE_TABLE,
    IHB_TABLE,
    MAX_PRESETS,
    DecoyEmployeeStore,
    DecoyIhbStore,
    DecoyPresetsFull,
)


@pytest.fixture
def ihbs(record_tables):
    store = DecoyIhbStore(record_tables)
    store.db  # noqa: B018 -- the table, in the test schema
    record_tables.execute(f"DELETE FROM {IHB_TABLE}")
    yield store
    record_tables.execute(f"DELETE FROM {IHB_TABLE}")


@pytest.fixture
def employees(record_tables):
    store = DecoyEmployeeStore(record_tables)
    store.db  # noqa: B018
    record_tables.execute(f"DELETE FROM {EMPLOYEE_TABLE}")
    yield store
    record_tables.execute(f"DELETE FROM {EMPLOYEE_TABLE}")


def test_an_ihb_is_an_account_at_a_place(ihbs):
    saved = ihbs.add("233154296", "Vijay Ji", 22.5726, 88.3639, "Salt Lake")

    assert ihbs.all() == [saved]
    assert saved == {"id": saved["id"], "dealer_id": "233154296", "name": "Vijay Ji",
                     "latitude": 22.5726, "longitude": 88.3639, "location": "Salt Lake"}


def test_an_employee_is_an_id_and_a_name(employees):
    saved = employees.add(" 4049 ", "Sachin Kumar")
    assert employees.all() == [{"id": saved["id"], "post_user": "4049", "name": "Sachin Kumar"}]


def test_each_list_holds_ten(ihbs, employees):
    for n in range(MAX_PRESETS):
        ihbs.add(f"2331000{n:02d}", "", 22.0, 88.0, "")
        employees.add(f"40{n:02d}", "")
    with pytest.raises(DecoyPresetsFull):
        ihbs.add("233199999", "", 22.0, 88.0, "")
    with pytest.raises(DecoyPresetsFull):
        employees.add("4999", "")


def test_the_same_account_or_employee_is_not_saved_twice(ihbs, employees):
    ihbs.add("233154296", "", 22.5, 88.3, "")
    employees.add("4049", "")
    with pytest.raises(ValueError):
        ihbs.add("233154296", "again", 22.6, 88.4, "")
    with pytest.raises(ValueError):
        employees.add("4049", "again")


@pytest.mark.parametrize("dealer_id, latitude, longitude", [
    ("", 22.5, 88.3), ("233154296", 91.0, 88.3), ("233154296", 22.5, 181.0),
])
def test_an_ihb_without_an_account_or_off_the_globe_is_refused(ihbs, dealer_id, latitude, longitude):
    with pytest.raises(ValueError):
        ihbs.add(dealer_id, "", latitude, longitude, "")


def test_removing_one_frees_its_slot(ihbs, employees):
    ihb = ihbs.add("233154296", "", 22.5, 88.3, "")
    employee = employees.add("4049", "")
    assert ihbs.remove(ihb["id"]) and employees.remove(employee["id"])
    assert ihbs.all() == [] and employees.all() == []
    assert ihbs.remove(ihb["id"]) is False


def test_a_real_ihb_fills_in_from_its_latest_visit(record_tables):
    record_tables.ensure_table(visit_index.TABLE, visit_index.CREATE_TABLE_SQL)
    record_tables.execute(f"DELETE FROM {visit_index.TABLE}")
    record_tables.execute_many(
        f"INSERT INTO {visit_index.TABLE} (dh_id, source_url, visit_date, latitude, longitude, "
        "dealer_id, post_user, location) VALUES (%s, %s, %s, %s, %s, '233154296', '4049', %s)",
        [(900001, "https://example.invalid/1.png", "2026-08-22", 22.50, 88.30, "Old address"),
         (900002, "https://example.invalid/2.png", "2026-10-03", 22.57, 88.36, "Salt Lake")])
    try:
        found = decoy_presets.suggest_ihb("233154296", db=record_tables)
        assert (found["latitude"], found["longitude"], found["location"]) == (22.57, 88.36, "Salt Lake")
        assert decoy_presets.suggest_ihb("999", db=record_tables) is None
    finally:
        record_tables.execute(f"DELETE FROM {visit_index.TABLE}")


def test_the_routes_list_add_and_remove_both_lists(ihbs, employees, client):
    ihb = client.post("/api/v1/decoy/ihbs", json={"dealer_id": "233154296", "name": "Vijay Ji",
                                                  "latitude": 22.5726, "longitude": 88.3639,
                                                  "location": "Salt Lake"})
    employee = client.post("/api/v1/decoy/employees", json={"post_user": "4049", "name": "Sachin"})
    assert ihb.status_code == 200 and employee.status_code == 200

    listed = client.get("/api/v1/decoy/ihbs").json()
    assert listed["max"] == MAX_PRESETS and [i["dealer_id"] for i in listed["ihbs"]] == ["233154296"]
    assert [e["post_user"] for e in client.get("/api/v1/decoy/employees").json()["employees"]] == ["4049"]

    assert client.delete(f"/api/v1/decoy/ihbs/{ihb.json()['id']}").status_code == 200
    assert client.delete(f"/api/v1/decoy/employees/{employee.json()['id']}").status_code == 200
    assert client.delete(f"/api/v1/decoy/ihbs/{ihb.json()['id']}").status_code == 404


def test_the_routes_refuse_an_eleventh_with_the_reason(ihbs, client):
    for n in range(MAX_PRESETS):
        ihbs.add(f"2331000{n:02d}", "", 22.0, 88.0, "")
    full = client.post("/api/v1/decoy/ihbs", json={"dealer_id": "233199999", "latitude": 22.0,
                                                   "longitude": 88.0})
    assert full.status_code == 400 and "10" in full.json()["detail"]


def test_a_suggestion_for_an_unknown_ihb_is_a_404(ihbs, client):
    assert client.get("/api/v1/decoy/ihbs/suggest/999").status_code == 404


# --- a real IHB or employee, from the visit index ----------------------------------


class _Directory:
    """The CRM directory's names, for the two searches."""

    dealers = {"233154296": "Vijay Sharma", "233100001": "Rakesh Sharma", "233100002": "Anil Das"}
    users = {"4049": "Sachin Kumar", "4013": "Mitradeep Mahto"}

    def search_dealers(self, text, limit):
        return [{"dealer_id": k, "dealer_name": v} for k, v in self.dealers.items()
                if text.lower() in v.lower()][:limit]

    def search_users(self, text, limit):
        return [{"emp_id": k, "name": v} for k, v in self.users.items()
                if text.lower() in v.lower()][:limit]

    def dealer_names(self, keys):
        return {k: self.dealers[k] for k in keys if k in self.dealers}

    def user_names(self, keys):
        return {k: self.users[k] for k in keys if k in self.users}


@pytest.fixture
def real_visits(record_tables, monkeypatch):
    """Three IHB accounts' visits: 233154296 twice (moved), 233100001 once by 4013."""
    from app.core import crm_directory

    monkeypatch.setattr(crm_directory, "get_crm_directory", lambda: _Directory())
    record_tables.ensure_table(visit_index.TABLE, visit_index.CREATE_TABLE_SQL)
    record_tables.execute(f"DELETE FROM {visit_index.TABLE}")
    record_tables.execute_many(
        f"INSERT INTO {visit_index.TABLE} (dh_id, source_url, visit_date, latitude, longitude, "
        "dealer_id, post_user, location) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        [(900001, "https://example.invalid/1.png", "2026-08-22", 22.50, 88.30, "233154296", "4049",
          "Old address"),
         (900002, "https://example.invalid/2.png", "2026-10-03", 22.57, 88.36, "233154296", "4049",
          "Salt Lake"),
         (900003, "https://example.invalid/3.png", "2026-10-04", 23.10, 87.90, "233100001", "4013",
          "")])
    yield record_tables
    record_tables.execute(f"DELETE FROM {visit_index.TABLE}")


def test_real_ihbs_are_busiest_first_at_the_place_of_their_latest_visit(real_visits):
    found = decoy_presets.search_real_ihbs("2331", db=real_visits)

    assert found == [
        {"dealer_id": "233154296", "name": "Vijay Sharma", "latitude": 22.57, "longitude": 88.36,
         "location": "Salt Lake", "visits": 2},
        {"dealer_id": "233100001", "name": "Rakesh Sharma", "latitude": 23.10, "longitude": 87.90,
         "location": "", "visits": 1},
    ]


def test_a_real_ihb_is_found_by_name_but_only_with_a_visit(real_visits):
    # Anil Das is in the directory but files no IHB visit: not something a real
    # upload could be filed under.
    assert [one["dealer_id"] for one in decoy_presets.search_real_ihbs("sharma", db=real_visits)] \
        == ["233154296", "233100001"]
    assert decoy_presets.search_real_ihbs("anil", db=real_visits) == []
    assert decoy_presets.search_real_ihbs("999", db=real_visits) == []


def test_real_employees_are_the_ones_who_file_ihb_visits(real_visits):
    assert decoy_presets.search_real_employees("40", db=real_visits) == [
        {"post_user": "4049", "name": "Sachin Kumar", "visits": 2},
        {"post_user": "4013", "name": "Mitradeep Mahto", "visits": 1},
    ]
    assert [one["post_user"] for one in decoy_presets.search_real_employees("mahto", db=real_visits)] \
        == ["4013"]
    assert decoy_presets.search_real_employees("  ", db=real_visits) == []


def test_the_real_routes_answer_in_the_shape_the_form_sends_back(real_visits, client):
    ihbs = client.get("/api/v1/decoy/real/ihbs", params={"q": "233154", "limit": 5})
    employees = client.get("/api/v1/decoy/real/employees", params={"q": "sachin"})
    nobody = client.get("/api/v1/decoy/real/employees", params={"q": "999"})

    assert ihbs.status_code == 200 and employees.status_code == 200
    assert ihbs.json()["ihbs"][0] == {"dealer_id": "233154296", "name": "Vijay Sharma",
                                      "latitude": 22.57, "longitude": 88.36,
                                      "location": "Salt Lake", "visits": 2}
    assert employees.json()["employees"] == [{"post_user": "4049", "name": "Sachin Kumar", "visits": 2}]
    assert nobody.json()["employees"] == [] and "999" in nobody.json()["message"]
    assert client.get("/api/v1/decoy/real/ihbs", params={"q": ""}).status_code == 422
