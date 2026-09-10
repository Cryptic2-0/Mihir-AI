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
    LEGACY_STAGES,
    OFF_LADDER,
    OFF_LADDER_ANSWERS,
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

    # **The enum and the off-ladder list are no longer the same set, and the
    # difference is the point rather than drift.** `OFF_LADDER` is two kinds of
    # value now:
    #
    #   OFF_LADDER_ANSWERS  the model may still give them, so they ARE in the enum
    #   LEGACY_STAGES       the model may no longer give them, so they are NOT --
    #                       re-adding one would put a retired question back in
    #                       front of the model -- but they still appear on rows
    #                       read before a rename and must be recognised here,
    #                       because a value this module refuses to know reads as
    #                       corrupt rather than as old.
    #
    # So the equality that used to hold is asserted against the answerable half,
    # and the legacy half is asserted to be deliberately absent. Between them they
    # buy what the single equality bought, and keep buying it across a rename.
    assert set(OFF_LADDER_ANSWERS) <= allowed
    assert set(LADDER) | set(OFF_LADDER_ANSWERS) == allowed
    assert not (set(LEGACY_STAGES) & allowed), (
        "a legacy rung is back in the questionnaire: the model would start "
        "answering a question that was retired"
    )
    assert set(OFF_LADDER) == set(OFF_LADDER_ANSWERS) | set(LEGACY_STAGES)


def test_the_ladder_is_in_the_order_the_work_happens():
    assert LADDER.index("not_started") < LADDER.index("excavation_foundation")
    assert LADDER.index("excavation_foundation") < LADDER.index("plinth")
    assert LADDER.index("plinth") < LADDER.index("structural_frame")
    assert LADDER.index("structural_frame") < LADDER.index("slab_cast")
    assert LADDER.index("slab_cast") < LADDER.index("plaster_finishing")
    assert LADDER.index("plaster_finishing") < LADDER.index("complete")
    assert STAGE_COUNT == len(LADDER) == 7


def test_the_renamed_rungs_are_gone_and_not_aliased():
    """The old spellings have no position, deliberately.

    `stage_model` could have aliased them on read. It does not -- see the note on
    LADDER -- so an image still carrying one is off the ladder until
    `scripts/rename_construction_stages.py` has rewritten it. That is the
    behaviour a half-migrated database has, and it is better than an invisible
    alias reporting a rung the photograph was never asked about.
    """
    # `roof_slab` joins them: it was a real answer, and after the rename it is
    # no longer a position. Nothing aliases it to `slab_cast`, deliberately --
    # see `stage_model.LEGACY_STAGES`.
    for old in ("walls_masonry", "roofing_slab", "plastering_finishing",
                "roof_slab"):
        assert old not in LADDER
        assert stage_index(old) is None
        assert not is_ladder_stage(old)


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
    assert stage_index("  Slab_Cast ") == LADDER.index("slab_cast")


def test_stage_label_is_for_reading():
    assert stage_label("slab_cast") == "slab cast"
    assert stage_label(None) == ""


def test_later_stage_prefers_the_more_advanced():
    assert later_stage("structural_frame", "slab_cast") == "slab_cast"
    assert later_stage("slab_cast", "structural_frame") == "slab_cast"
    assert later_stage("excavation_foundation", "plinth") == "plinth"
    assert later_stage("complete", "complete") == "complete"


def test_later_stage_ignores_off_ladder_values_rather_than_losing_the_other():
    """A `renovation` beside a real stage must not erase the real stage."""
    assert later_stage("renovation", "structural_frame") == "structural_frame"
    assert later_stage("structural_frame", "indeterminate") == "structural_frame"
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
        "excavation_foundation=12,plinth=24,structural_frame=45,"
        "slab_cast=68,plaster_finishing=90,complete=100"
    )
    assert model.configured is True
    assert model.basis == "stage_completion_pct"
    assert model.problems == []
    assert model.percent("slab_cast") == 68.0
    assert model.percent("complete") == 100.0
    # A stage left out of the setting has no percentage. That is not zero.
    assert model.percent("not_started") is None
    assert model.percent("renovation") is None


def test_a_partly_configured_model_is_still_configured():
    """One stage priced is enough to switch the basis; the rest stay None."""
    model = CompletionModel("complete=100")
    assert model.configured is True
    assert model.percent("complete") == 100.0
    assert model.percent("plinth") is None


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
    model = CompletionModel("structural_frame=60,slab_cast=40")
    assert any("backwards" in problem for problem in model.problems)
    # And the values are still served, because the caller was told.
    assert model.percent("slab_cast") == 40.0


def test_whitespace_and_empty_clauses_are_tolerated():
    model = CompletionModel(" complete = 100 , , plinth=24 ")
    assert model.percent("complete") == 100.0
    assert model.percent("plinth") == 24.0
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
