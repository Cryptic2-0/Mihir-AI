"""The two reads the employee page added: a profile for ANY employee, and a paged rail.

`/history/fraud-employees/{emp_id}` carries the same profile but answers 404 for anybody
without an upheld ruling, so the page's header facts needed a route of their own. The
breakdown's `offset` is what makes "See all IHBs" a list that can be paged to the end.
Both run against fakes of the CRM; nothing here reads a live database.
"""
import pytest

from app.core.visit_db import VisitDatabaseError


class _Visits:
    def employee_profile(self, emp_id):
        if str(emp_id) == "1":
            return None
        return {"emp_id": str(emp_id), "name": "Ruhul Amin Sheikh", "code": "RAS-4666", "active": True,
                "state_id": 5, "state": "Bihar", "manager_id": "9", "joined": "2021-06-01 00:00:00"}

    def visits_by_counterpart(self, *, date_from=None, date_to=None, limit=None, emp_id=None, dealer_id=None):
        return [("D1", 50), ("D2", 40), ("D3", 30), ("D4", 20), ("D5", 10)]

    def visits_by_month(self, counterpart=None, date_from=None, date_to=None, emp_id=None, dealer_id=None):
        return [("2026-04", 3)]


class _Directory:
    def user_names(self, emp_ids):
        return {str(one): "Manager Name" for one in emp_ids}

    def dealer_names(self, dealer_ids):
        return {str(one): f"IHB {one}" for one in dealer_ids}


@pytest.fixture
def wired(client, monkeypatch):
    import app.api.v1.endpoints.history as module

    monkeypatch.setattr(module, "get_visit_db", lambda: _Visits())
    monkeypatch.setattr(module, "get_crm_directory", lambda: _Directory())
    return client, module


def test_the_profile_answers_for_an_employee_with_no_upheld_ruling(wired):
    client, _ = wired

    body = client.get("/api/v1/history/users/4666/profile").json()

    assert body == {
        "emp_id": "4666", "name": "Ruhul Amin Sheikh", "code": "RAS-4666", "active": True,
        "state": "Bihar", "manager": "Manager Name", "joined": "2021-06-01", "known": True,
    }


def test_an_employee_the_crm_has_no_row_for_is_empty_not_unknown(wired):
    client, _ = wired

    body = client.get("/api/v1/history/users/1/profile").json()

    assert body["known"] is True
    assert body["code"] is None and body["manager"] is None and body["joined"] is None


def test_a_crm_that_cannot_be_read_says_so_and_is_not_an_error(wired, monkeypatch):
    client, module = wired

    class Down(_Visits):
        def employee_profile(self, emp_id):
            raise VisitDatabaseError("connection refused")

    monkeypatch.setattr(module, "get_visit_db", lambda: Down())

    response = client.get("/api/v1/history/users/4666/profile")

    assert response.status_code == 200
    assert response.json()["known"] is False
    assert response.json()["code"] is None


def test_an_unnamed_manager_costs_only_the_manager(wired, monkeypatch):
    client, module = wired

    class NoNames(_Directory):
        def user_names(self, emp_ids):
            raise RuntimeError("directory down")

    monkeypatch.setattr(module, "get_crm_directory", lambda: NoNames())

    body = client.get("/api/v1/history/users/4666/profile").json()

    assert body["manager"] is None
    assert body["code"] == "RAS-4666" and body["state"] == "Bihar" and body["known"] is True


def test_the_breakdown_pages_through_the_counterparts(wired):
    client, _ = wired

    first = client.get("/api/v1/history/users/4666/breakdown?limit=2").json()
    second = client.get("/api/v1/history/users/4666/breakdown?limit=2&offset=2").json()
    last = client.get("/api/v1/history/users/4666/breakdown?limit=2&offset=4").json()

    assert [one["id"] for one in first["counterparts"]] == ["D1", "D2"]
    assert [one["id"] for one in second["counterparts"]] == ["D3", "D4"]
    assert [one["id"] for one in last["counterparts"]] == ["D5"]
    # The total and the tail line are those of the whole list, wherever the page is.
    assert first["counterpart_total"] == second["counterpart_total"] == 5
    assert (first["offset"], second["offset"]) == (0, 2)
    assert first["rest_visits"] == 60 and second["rest_visits"] == 10 and last["rest_visits"] == 0


def test_a_negative_offset_is_refused(wired):
    client, _ = wired

    assert client.get("/api/v1/history/users/4666/breakdown?offset=-1").status_code == 422
