"""The CRM reads behind the fraud employee report: one visit's review, the employee, the IHBs.

Nothing here opens a socket: `db_with_rows` swaps the connection for a fake cursor that
records the statement it was handed. What is pinned is that every read is a primary-key
`IN (...)` (never a lookup by photo link, which is an unindexed scan of 3.3M rows) and
what each answer carries.
"""
from datetime import date, datetime

from tests.test_visit_db import db_with_rows


def test_visit_reviews_reads_by_primary_key_and_names_what_the_crm_reviewer_did():
    row = (5, date(2026, 4, 15), datetime(2026, 4, 15, 11, 42, 9), 2, 77,
           datetime(2026, 4, 18, 9, 0, 0), "Not a site photo", "<b>Discussion:</b>x")
    db, statements, _ = db_with_rows([row])

    found = db.visit_reviews([7, "5", "x", 5])

    sql, params = statements[0]
    assert "WHERE `dh_id` IN (%s, %s)" in sql and params == (5, 7)
    assert "selfieimage_s3" not in sql
    for column in ("selfie_status", "approve_by", "action_date", "action_remarks", "remarks"):
        assert f"`{column}`" in sql
    assert found == {5: {
        "visit_date": "2026-04-15", "entry_timestamp": "2026-04-15 11:42:09", "selfie_status": 2,
        "approve_by": "77", "action_date": "2026-04-18 09:00:00", "action_remarks": "Not a site photo",
        "remarks": "<b>Discussion:</b>x"}}


def test_visit_reviews_with_nothing_to_ask_asks_nothing():
    db, statements, _ = db_with_rows([])
    assert db.visit_reviews(["x", None, ""]) == {}
    assert statements == []


def test_employee_profile_is_one_employee_by_id():
    row = (3453, "Ekramul Haque", "EKR-3453", 1, 19, 9, date(2021, 6, 1), "West Bengal")
    db, statements, _ = db_with_rows([row])

    found = db.employee_profile("3453")

    sql, params = statements[0]
    assert "FROM `employee_tbl` e" in sql and "LEFT JOIN `state_tbl` s" in sql
    assert "e.`emp_id` = %s" in sql and params == (3453,)
    assert found == {"emp_id": "3453", "name": "Ekramul Haque", "code": "EKR-3453", "active": True,
                     "state_id": 19, "state": "West Bengal", "manager_id": "9", "joined": "2021-06-01"}


def test_employee_profile_is_none_for_no_row_or_a_bad_id():
    db, statements, _ = db_with_rows([])
    assert db.employee_profile("3453") is None
    assert db.employee_profile("abc") is None
    assert len(statements) == 1  # the bad id was never sent


def test_dealer_places_are_the_area_and_pin_by_dealer_id():
    db, statements, _ = db_with_rows([(233120949, "Kalyani", "741235")])

    found = db.dealer_places(["233120949", 233120949, "x"])

    sql, params = statements[0]
    assert "FROM `dealer_master`" in sql and "IN (%s)" in sql and params == (233120949,)
    assert found == {"233120949": {"area": "Kalyani", "pin_no": "741235"}}


def test_dealer_steel_sums_each_linked_project_once_and_reads_no_lifting():
    rows = [
        (233120949, 11, "40000"),
        (233120949, 12, "10000"),
        (233120949, 12, "10000"),   # the same project linked twice
        (233120950, 13, "not a number"),
    ]
    db, statements, _ = db_with_rows(rows)

    found = db.dealer_steel(["233120949", "233120950"])

    sql, _ = statements[0]
    assert "rec_project_account_tbl" in sql and "recomend_project_tbl" in sql and "JOIN" in sql
    # `actual_lifting` is 0 on every one of 60,000 projects sampled: an unused column whose unit
    # nobody can state, so it is not read.
    assert "actual_lifting" not in sql
    assert found["233120949"] == {"projects": 2, "required_kg": 50000.0}
    assert found["233120950"] == {"projects": 1, "required_kg": None}
