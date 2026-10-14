"""A site with no progress over a long stretch is not on the priority list."""
from app.core.site_priority import NOT_ON_PRIORITY_LIST, points_from_readings, priority_of

SETTINGS = {"days": 60, "visits": 3}


def _days(*pairs):
    """(day offset from 1 June 2026, stage index) -> dated points."""
    from datetime import date, timedelta

    start = date(2026, 6, 1)
    return [((start + timedelta(days=offset)).isoformat(), index) for offset, index in pairs]


def test_three_visits_over_seventy_days_at_one_stage_is_not_on_the_list():
    found = priority_of(_days((0, 2), (35, 2), (70, 2)), **SETTINGS)
    assert found["label"] == NOT_ON_PRIORITY_LIST
    assert (found["visits_at_stage"], found["days_at_stage"]) == (3, 70)
    assert found["stage_since"] == "2026-06-01"


def test_three_visits_over_twenty_days_are_too_soon_to_say():
    assert priority_of(_days((0, 2), (10, 2), (20, 2)), **SETTINGS)["label"] == ""


def test_two_visits_over_ninety_days_are_too_few_to_say():
    found = priority_of(_days((0, 2), (90, 2)), **SETTINGS)
    assert found["label"] == "" and found["days_at_stage"] == 90


def test_a_later_stage_starts_the_count_again():
    reset = priority_of(_days((0, 2), (35, 2), (70, 3)), **SETTINGS)
    assert reset["label"] == "" and reset["visits_at_stage"] == 1
    stalled_again = priority_of(_days((0, 2), (30, 3), (70, 3), (100, 3)), **SETTINGS)
    assert stalled_again["label"] == NOT_ON_PRIORITY_LIST
    assert stalled_again["stage_since"] == "2026-07-01"


def test_a_regression_is_no_progress():
    """A visit reading an EARLIER stage is usually another corner of the site; the
    building has not un-built itself, and it has not moved on either."""
    found = priority_of(_days((0, 3), (35, 1), (70, 3)), **SETTINGS)
    assert found["label"] == NOT_ON_PRIORITY_LIST and found["visits_at_stage"] == 3


def test_unread_visits_neither_count_nor_reset():
    found = priority_of(_days((0, 2), (20, None), (35, 2), (70, 2)), **SETTINGS)
    assert found["visits_at_stage"] == 3 and found["label"] == NOT_ON_PRIORITY_LIST


def test_nothing_read_says_nothing():
    assert priority_of([], **SETTINGS) == {
        "label": "", "visits_at_stage": 0, "days_at_stage": 0, "stage_since": None, "stage": None,
    }


def test_two_photographs_of_one_visit_are_one_visit_at_its_furthest_stage():
    found = priority_of(_days((0, 2), (0, 3), (35, 3), (70, 3)), **SETTINGS)
    assert found["visits_at_stage"] == 3 and found["stage_since"] == "2026-06-01"


def test_floor_readings_become_dated_points():
    from app.core.stage_model import ladder, stage_index

    first, second = ladder()[1], ladder()[2]
    readings = [
        {"visit_date": "2026-06-01 10:30:00", "headline_stage": first},
        {"visit_date": "2026-07-01", "headline_stage": second},
        {"visit_date": None, "headline_stage": second},
        {"visit_date": "2026-08-01", "headline_stage": "indeterminate"},
    ]
    points = points_from_readings(readings)
    assert points == [("2026-06-01", stage_index(first)), ("2026-07-01", stage_index(second)),
                      ("2026-08-01", None)]


class _Readings:
    def __init__(self, history):
        self.history = history
        self.asked = []

    def stage_history(self, dealer_ids):
        self.asked.append(list(dealer_ids))
        return self.history


def test_the_stage_detection_rows_carry_their_sites_label(monkeypatch):
    from app.api.v1.endpoints.stage_detection import _with_priority
    from app.core.stage_model import ladder
    from app.core.verdict_rules import STARTING_RULE_SET

    stage = ladder()[2]
    monkeypatch.setattr("app.core.verdict_rule_store.active_rule_set",
                        lambda settings=None: (STARTING_RULE_SET, None, ""))
    store = _Readings({"D1": [{"visit_date": day, "headline_stage": stage}
                              for day in ("2026-06-01", "2026-07-05", "2026-08-10")]})
    rows = _with_priority(store, [{"dealer_id": "D1"}, {"dealer_id": "D2"}])
    assert rows[0]["priority"]["label"] == NOT_ON_PRIORITY_LIST
    assert rows[1]["priority"] is None
    assert store.asked == [["D1", "D2"]]


def test_the_two_numbers_are_the_rule_sets():
    from app.core.site_priority import settings_of

    assert settings_of(None) == {"days": 60, "visits": 3}
    assert settings_of({"settings": {"no_progress_days": 90, "no_progress_visits": 4}}) == \
        {"days": 90, "visits": 4}


def test_a_store_that_fails_leaves_the_rows_unlabelled():
    from app.api.v1.endpoints.stage_detection import _with_priority

    class Broken:
        def stage_history(self, dealer_ids):
            raise RuntimeError("the stage database went away")

    assert _with_priority(Broken(), [{"dealer_id": "D1"}]) == [{"dealer_id": "D1"}]
