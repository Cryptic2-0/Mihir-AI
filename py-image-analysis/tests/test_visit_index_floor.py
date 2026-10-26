"""The date floor on the visit location index, against a real Postgres.

`visit_points` is filled from the CRM under the floor in force when it was built.
On stage the CRM rewrote `entry_timestamp` on 2026-10-13, so a floor on the filing
time let visits from 2023 on into the index, and the circle then bought and
judged them. A search must not hand the circle a visit dated before the floor,
whatever the table holds.

Runs on the test schema (`record_tables`); the CRM is stood in for.
"""
import pytest

from app.config import Settings
from app.core.geo import bounding_box
from app.core.visit_db import VisitDetail
from app.core.visit_index import STATE_TABLE, TABLE, VisitIndex

HERE = (22.5, 88.3)


def visit(dh_id, visit_date):
    return VisitDetail(
        source_url=f"https://x.invalid/{dh_id}.png", visit_date=visit_date,
        # What the stage CRM says for its older rows since the rewrite.
        entry_timestamp="2026-10-13 16:55:31",
        latitude=HERE[0], longitude=HERE[1], dealer_id="d1", post_user="7", location="",
        dh_id=dh_id,
    )


class Crm:
    """`dealerhistory` as the index reads it, with the old floor's leak in it."""

    def __init__(self, visits):
        self.visits = {one.dh_id: one for one in visits}

    def eligible_bounds(self):
        return min(self.visits), max(self.visits)

    def newest_dh_id(self):
        return max(self.visits)

    def eligible_between(self, after, upto):
        return [self.visits[key] for key in sorted(self.visits) if after < key <= upto]


@pytest.fixture
def index(record_tables):
    built = VisitIndex(
        db=record_tables,
        crm=Crm([visit(101, "2025-12-01"), visit(102, "2026-05-01"), visit(103, None),
                 visit(104, "2026-04-01")]),
        settings=Settings(record_db_host="db.example.com", account_type_id=10,
                          db_min_date="2026-04-01", visit_index_redis=False),
    )

    def empty():
        built.db.execute(f"DELETE FROM {TABLE}")
        built.db.execute(f"DELETE FROM {STATE_TABLE}")

    empty()
    yield built
    empty()


def test_a_search_returns_no_visit_dated_before_the_floor(index):
    index.build()
    found = index.visits_in_box(*bounding_box(HERE[0], HERE[1], 300.0))
    # 101 is dated before the floor and 103 carries no date: neither is inside it.
    # 104 is dated on the floor itself, which is inside. Newest first.
    assert [one.dh_id for one in found] == [104, 102]
