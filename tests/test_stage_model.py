"""The construction-stage ladder, and the completion model that ships empty.

The point most of these tests defend is the refusal: `STAGE_COMPLETION_PCT` is
blank by default, so `completion_pct` is None and `completion_basis` is
`unconfigured`. A regression that filled in a plausible default would still
return sensible-looking numbers, and the only thing that would show it is a test
that asserts on the absence.
"""
import pytest

from app.core import stage_model
from app.core.stage_model import (
    LADDER,
    OFF_LADDER,
    STAGE_COUNT,
    CompletionModel,
    is_ladder_stage,
    later_stage,
    stage_index,
    stage_label,
)
from app.core.image_fields import FIELD_BY_NAME


def test_ladder_is_a_subset_of_the_questionnaire_enum():
    """A stage that cannot be observed can never be reported.

    `construction_stage` in app/core/image_fields.py is the closed set every
    image in the corpus was asked against. A value on this ladder and not in
    that enum would be a rung nothing can ever land on.
    """
    allowed = set(FIELD_BY_NAME["construction_stage"]["values"])
    assert set(LADDER) <= allowed
    assert set(OFF_LADDER) <= allowed
    # And between them they account for the whole enum, so no observed value is
    # silently unhandled.
    assert set(LADDER) | set(OFF_LADDER) == allowed


def test_the_ladder_is_in_the_order_the_work_happens():
    assert LADDER.index("excavation_foundation") < LADDER.index("structural_frame")
    assert LADDER.index("structural_frame") < LADDER.index("walls_masonry")
    assert LADDER.index("walls_masonry") < LADDER.index("roofing_slab")
    assert LADDER.index("roofing_slab") < LADDER.index("plastering_finishing")
    assert LADDER.index("plastering_finishing") < LADDER.index("complete")
    assert STAGE_COUNT == len(LADDER) == 7


@pytest.mark.parametrize("stage", ["renovation", "indeterminate", None, "", "nonsense"])
def test_off_ladder_values_have_no_position(stage):
    """Four different reasons, one answer: it cannot be ordered.

    `renovation` is work on a building that already stands -- a renovated house
    is not 40% of a house -- and `indeterminate` is the model saying it cannot
    tell. Giving either an index would put both on a progress bar.
    """
    assert stage_index(stage) is None
    assert not is_ladder_stage(stage)


def test_not_started_is_a_stage_and_zero_is_not_none():
    """`not_started` is an answer, and index 0 is not the same as no index."""
    assert stage_index("not_started") == 0
    assert is_ladder_stage("not_started")


def test_stage_index_is_case_and_space_tolerant():
    assert stage_index("  Roofing_Slab ") == LADDER.index("roofing_slab")


def test_stage_label_is_for_reading():
    assert stage_label("roofing_slab") == "roofing slab"
    assert stage_label(None) == ""


def test_later_stage_prefers_the_more_advanced():
    assert later_stage("walls_masonry", "roofing_slab") == "roofing_slab"
    assert later_stage("roofing_slab", "walls_masonry") == "roofing_slab"
    assert later_stage("complete", "complete") == "complete"


def test_later_stage_ignores_off_ladder_values_rather_than_losing_the_other():
    """A `renovation` beside a real stage must not erase the real stage."""
    assert later_stage("renovation", "walls_masonry") == "walls_masonry"
    assert later_stage("walls_masonry", "indeterminate") == "walls_masonry"
    assert later_stage("renovation", None) is None
    assert later_stage(None, None) is None


# --- the completion model -----------------------------------------------------


def test_blank_is_the_default_and_reports_nothing():
    """The shipped state. No percentage, and it says why rather than guessing."""
    model = CompletionModel("")
    assert model.configured is False
    assert model.basis == "unconfigured"
    assert model.problems == []
    for stage in LADDER:
        assert model.percent(stage) is None
    # Every rung is still listed -- the table is what tells a caller the
    # percentages are absent, so it must not be empty.
    rows = model.table()
    assert [row["stage"] for row in rows] == list(LADDER)
    assert all(row["completion_pct"] is None for row in rows)


def test_a_configured_model_answers():
    model = CompletionModel(
        "excavation_foundation=12,structural_frame=35,walls_masonry=55,"
        "roofing_slab=72,plastering_finishing=90,complete=100"
    )
    assert model.configured is True
    assert model.basis == "stage_completion_pct"
    assert model.problems == []
    assert model.percent("roofing_slab") == 72.0
    assert model.percent("complete") == 100.0
    # A stage left out of the setting has no percentage. That is not zero.
    assert model.percent("not_started") is None
    assert model.percent("renovation") is None


def test_a_partly_configured_model_is_still_configured():
    """One stage priced is enough to switch the basis; the rest stay None."""
    model = CompletionModel("complete=100")
    assert model.configured is True
    assert model.percent("complete") == 100.0
    assert model.percent("walls_masonry") is None


@pytest.mark.parametrize(
    "raw,complaint",
    [
        ("scaffolding=40", "not a stage"),
        ("complete=lots", "not a number"),
        ("complete=140", "not a percentage"),
        ("complete=-5", "not a percentage"),
    ],
)
def test_a_bad_setting_is_reported_not_raised(raw, complaint):
    """A typo in one setting must not take the whole route down."""
    model = CompletionModel(raw)
    assert model.problems, f"expected a complaint about {raw!r}"
    assert complaint in " ".join(model.problems)


def test_percentages_running_backwards_are_flagged():
    """Progress that goes backwards along the ladder is a typo, not a discovery.

    Reported rather than corrected: which of the two numbers is wrong is not
    ours to decide, and silently swapping them would hide a setting nobody meant
    to write.
    """
    model = CompletionModel("walls_masonry=60,roofing_slab=40")
    assert any("backwards" in problem for problem in model.problems)
    # And the values are still served, because the caller was told.
    assert model.percent("roofing_slab") == 40.0


def test_whitespace_and_empty_clauses_are_tolerated():
    model = CompletionModel(" complete = 100 , , walls_masonry=55 ")
    assert model.percent("complete") == 100.0
    assert model.percent("walls_masonry") == 55.0
    assert model.problems == []


def test_the_cached_model_can_be_reset(monkeypatch):
    """Tests and a config change both need the process-wide cache dropped."""
    stage_model.reset_completion_model()
    assert stage_model.completion_model().configured is False

    from app.config import Settings, get_settings

    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: Settings(stage_completion_pct="complete=100"),
    )
    stage_model.reset_completion_model()
    assert stage_model.completion_model().percent("complete") == 100.0

    monkeypatch.undo()
    stage_model.reset_completion_model()
    assert stage_model.completion_model().configured is False
    get_settings  # referenced so the import is not mistaken for unused
