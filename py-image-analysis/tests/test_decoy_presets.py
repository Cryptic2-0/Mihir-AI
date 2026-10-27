"""The Decoy screen's two lists: ten decoy employees and ten decoy IHBs.

The stores run on the test schema (`record_tables`); the routes through the app.
"""
from types import SimpleNamespace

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


class _Crm:
    """The CRM, in memory: IHB accounts with their own stored point, and employees.

    233100002 is stored at 0,0 -- an account with no point -- so it has no place.
    """

    ihbs = {"233154296": ("Vijay Sharma", 22.50, 88.30, "Account address"),
            "233100001": ("Rakesh Sharma", 23.10, 87.90, ""),
            "233100002": ("Anil Das", 0.0, 0.0, "")}
    users = [(4013, "Mitradeep Mahto", 699), (4049, "Sachin Kumar", 642)]

    def dealers_matching(self, text, limit):
        hits = [key for key in sorted(self.ihbs, reverse=True)
                if (key.startswith(text) if text.isdigit() else text.lower() in self.ihbs[key][0].lower())]
        return [SimpleNamespace(dealer_id=key, dealer_name=self.ihbs[key][0]) for key in hits][:limit]

    def dealer_profiles(self, ids):
        return {key: SimpleNamespace(latitude=self.ihbs[key][1], longitude=self.ihbs[key][2],
                                     location=self.ihbs[key][3])
                for key in ids if key in self.ihbs}

    def users_matching(self, text, limit):
        return [SimpleNamespace(emp_id=emp, name=name, visits=visits) for emp, name, visits in self.users
                if (str(emp).startswith(text) if text.isdigit() else text.lower() in name.lower())][:limit]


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


@pytest.fixture
def visits(record_tables, monkeypatch):
    """233154296 visited twice (it moved); the others never since the date floor."""
    monkeypatch.setattr(decoy_presets, "_crm", lambda: _Crm())
    record_tables.ensure_table(visit_index.TABLE, visit_index.CREATE_TABLE_SQL)
    record_tables.execute(f"DELETE FROM {visit_index.TABLE}")
    record_tables.execute_many(
        f"INSERT INTO {visit_index.TABLE} (dh_id, source_url, visit_date, latitude, longitude, "
        "dealer_id, post_user, location) VALUES (%s, %s, %s, %s, %s, '233154296', '4049', %s)",
        [(900001, "https://example.invalid/1.png", "2026-08-22", 22.50, 88.30, "Old address"),
         (900002, "https://example.invalid/2.png", "2026-10-03", 22.57, 88.36, "Salt Lake")])
    yield record_tables
    record_tables.execute(f"DELETE FROM {visit_index.TABLE}")


def test_a_real_ihb_fills_in_from_its_latest_visit_else_its_own_point(visits):
    found = decoy_presets.suggest_ihb("233154296", db=visits)
    assert (found["latitude"], found["longitude"], found["location"]) == (22.57, 88.36, "Salt Lake")
    own = decoy_presets.suggest_ihb("233100001", db=visits)
    assert (own["latitude"], own["longitude"]) == (23.10, 87.90)
    assert decoy_presets.suggest_ihb("233100002", db=visits) is None  # stored at 0,0
    assert decoy_presets.suggest_ihb("999", db=visits) is None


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


def test_a_suggestion_for_an_unknown_ihb_is_a_404(ihbs, visits, client):
    assert client.get("/api/v1/decoy/ihbs/suggest/999").status_code == 404


# --- any real IHB or employee, from the whole CRM ------------------------------------


def test_any_ihb_account_is_offered_at_its_latest_visit_else_its_own_point(visits):
    assert decoy_presets.search_real_ihbs("2331", db=visits) == [
        {"dealer_id": "233154296", "name": "Vijay Sharma", "latitude": 22.57, "longitude": 88.36,
         "location": "Salt Lake", "visits": 2},
        # Never visited since the date floor, so its own point in the CRM.
        {"dealer_id": "233100001", "name": "Rakesh Sharma", "latitude": 23.10, "longitude": 87.90,
         "location": "", "visits": 0},
    ]


def test_an_ihb_is_found_by_name_and_one_with_no_place_is_left_out(visits):
    assert [one["dealer_id"] for one in decoy_presets.search_real_ihbs("sharma", db=visits)]         == ["233154296", "233100001"]
    assert decoy_presets.search_real_ihbs("anil", db=visits) == []
    assert decoy_presets.search_real_ihbs("  ", db=visits) == []


def test_any_employee_is_offered_most_active_first(visits):
    assert decoy_presets.search_real_employees("40") == [
        {"post_user": "4013", "name": "Mitradeep Mahto", "visits": 699},
        {"post_user": "4049", "name": "Sachin Kumar", "visits": 642},
    ]
    assert [one["post_user"] for one in decoy_presets.search_real_employees("sachin")] == ["4049"]


def test_the_real_routes_answer_in_the_shape_the_form_sends_back(visits, client):
    ihbs = client.get("/api/v1/decoy/real/ihbs", params={"q": "233154", "limit": 5})
    employees = client.get("/api/v1/decoy/real/employees", params={"q": "sachin"})
    nobody = client.get("/api/v1/decoy/real/employees", params={"q": "999"})

    assert ihbs.status_code == 200 and employees.status_code == 200
    assert ihbs.json()["ihbs"] == [{"dealer_id": "233154296", "name": "Vijay Sharma",
                                    "latitude": 22.57, "longitude": 88.36,
                                    "location": "Salt Lake", "visits": 2}]
    assert employees.json()["employees"] == [{"post_user": "4049", "name": "Sachin Kumar", "visits": 642}]
    assert nobody.json()["employees"] == [] and "999" in nobody.json()["message"]
    assert client.get("/api/v1/decoy/real/ihbs", params={"q": ""}).status_code == 422
