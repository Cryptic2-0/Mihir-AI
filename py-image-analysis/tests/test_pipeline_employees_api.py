"""GET /api/v1/pipeline/employees: the funnel per employee, for the list PDFs."""
import pytest

from app.core.pipeline_record import STATE_CLOSED, STATE_HELD, TABLE, PipelineStore


@pytest.fixture()
def wired(record_tables, monkeypatch):
    store = PipelineStore(record_tables)
    record_tables.execute(f"DELETE FROM {TABLE}")
    monkeypatch.setattr("app.api.v1.endpoints.pipeline.get_pipeline_store", lambda: store)
    monkeypatch.setattr("app.api.v1.endpoints.pipeline.record_db_enabled", lambda: True)
    yield store
    record_tables.execute(f"DELETE FROM {TABLE}")


def test_each_employee_gets_their_own_funnel(client, wired):
    wired.mark("img-1", STATE_HELD, post_user="7")
    wired.mark("img-2", STATE_CLOSED, post_user="7")
    wired.mark("img-3", STATE_HELD, post_user="8")

    body = client.get("/api/v1/pipeline/employees?users=7,8,7,99").json()
    assert set(body["employees"]) == {"7", "8", "99"}
    assert body["employees"]["7"]["total"] == 2
    assert body["employees"]["7"]["closed"] == 1
    assert body["employees"]["8"]["held"] == 1
    assert body["employees"]["99"]["total"] == 0


def test_it_is_not_read_as_a_photograph_called_employees(client, wired):
    assert client.get("/api/v1/pipeline/employees").status_code == 200


def test_too_many_employees_is_refused(client, wired):
    users = ",".join(str(n) for n in range(501))
    assert client.get(f"/api/v1/pipeline/employees?users={users}").status_code == 400
