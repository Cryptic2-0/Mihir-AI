"""The two CRM reads the visit location index is built from.

The index (app/core/visit_index.py) is our own copy of every visit the location
search may return. These are the reads that fill it, and what matters is that
they select exactly what `visits_in_box` selects -- a photograph, a position,
the date floor and the account kind -- walking the table by its primary key,
`dh_id`, so a chunk is a range read and never a scan.

Nothing here opens a socket; `_connect` is replaced, as in tests/test_visit_db.py.
"""
from tests.test_visit_db import db_with_rows


def test_the_bounds_are_the_first_eligible_visit_and_the_newest_row():
    db, statements, _ = db_with_rows([(13159149, 14111206)])
    assert db.eligible_bounds() == (13159149, 14111206)


def test_an_empty_table_has_no_bounds():
    db, _, _ = db_with_rows([(None, None)])
    assert db.eligible_bounds() == (None, None)


def test_a_chunk_is_a_primary_key_range_with_the_search_filters():
    row = (501, "https://x.invalid/a.png", "2026-10-01", "2026-10-01 10:00:00",
           "22.5", "88.3", "233120077", "7", "KOLKATA")
    db, statements, _ = db_with_rows([row], db_min_date="2025-06-01", account_type_id=10)
    found = db.eligible_between(500, 520)

    sql, params = statements[0]
    assert "`dh_id` > %s AND `dh_id` <= %s" in sql
    assert "ORDER BY `dh_id`" in sql
    # The same three narrowings as the location search: a link, the floor, the kind.
    assert "`selfieimage_s3` <> ''" in sql
    assert "`entry_timestamp` >= %s" in sql
    assert "account_type_id" in sql
    assert params[:2] == (500, 520)

    assert len(found) == 1
    visit = found[0]
    assert (visit.dh_id, visit.source_url, visit.dealer_id, visit.post_user) == (
        501, "https://x.invalid/a.png", "233120077", "7")
    assert (visit.latitude, visit.longitude) == (22.5, 88.3)


def test_a_row_without_a_position_is_left_out():
    rows = [
        (501, "https://x.invalid/a.png", "2026-10-01", "2026-10-01 10:00:00", "0", "0", "1", "7", ""),
        (502, "https://x.invalid/b.png", "2026-10-01", "2026-10-01 10:00:00", "", "", "1", "7", ""),
        (503, "https://x.invalid/c.png", "2026-10-01", "2026-10-01 10:00:00", "22.5", "88.3", "1", "7", ""),
    ]
    db, _, _ = db_with_rows(rows)
    assert [visit.dh_id for visit in db.eligible_between(500, 520)] == [503]
