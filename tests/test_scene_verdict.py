"""The eighteen answers that are read back rather than bought.

Every one of these is a property of ONE image and was written to `image_scenes`
by the fifty-five-field questionnaire at ingest. Layer three used to pay a model
to derive them again, per pair, up to fifteen times an upload, from photographs
it re-uploaded per pair. Output tokens bill at 8.3x input, so this was not a
rounding error on the bill -- it was the bill.

What is worth pinning down is not the arithmetic but the four rules that make
the arithmetic honest, because every one of them is a way a derived field could
quietly become a finding it has not earned:

  * **the verdict is about the upload, and the reference is not on trial.** Every
    observation reads the first argument. The reference reaches two answers and
    no others: `progress`, which needs an earlier picture of the site to mean
    anything, and `stage_confidence`, which it can only lower;
  * a field the row does not carry derives `indeterminate`, never a positive;
  * `no_earlier_photograph` is not `no_change` -- nothing to compare against is a
    different state from compared-and-unchanged, and only the second is a flag;
  * `floor_level` stays null, because a building of visible height is not a floor
    number and 0 is the ground floor.
"""
import pytest

from app.core.scene_verdict import (
    DERIVED_FIELDS,
    derive,
    derive_progress,
    derive_quality,
    stage_days,
    stage_days_from_row,
)
from app.core.verdict_model import flags_for


def scene(**overrides):
    row = {
        "primary_subject": "building_under_construction",
        "subject_confidence": "high",
        "construction_present": True,
        "construction_stage": "walls_masonry",
        "storeys_visible": 2,
        "work_activity": "active_work",
        "people_count": 3,
        "people_activity": "working",
        "ppe_observed": ["helmet"],
        "equipment_present": ["mixer"],
        "materials_present": ["bricks"],
        "steel_visible": True,
        "steel_form": "tmt_bars",
        "image_quality": "sharp",
        "image_usable": True,
    }
    row.update(overrides)
    return row


# --- quality ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "row,expected",
    [
        ({"image_quality": "sharp", "image_usable": True}, "fit"),
        ({"image_quality": "slightly_soft", "image_usable": True}, "fit"),
        ({"image_quality": "blurry", "image_usable": True}, "marginal"),
        ({"image_quality": "very_blurry", "image_usable": True}, "unfit"),
        ({}, "indeterminate"),
        (None, "indeterminate"),
    ],
)
def test_quality_maps_off_the_stored_reading(row, expected):
    assert derive_quality(row) == expected


def test_unusable_beats_sharp():
    """A tack-sharp photograph of the inside of a pocket is unfit, not marginal.
    `image_usable` is false "only when there is genuinely nothing to judge",
    which is exactly what `unfit` means here."""
    assert derive_quality({"image_quality": "sharp", "image_usable": False}) == "unfit"


def test_an_unfit_photograph_raises_the_blurry_flag():
    """One of the four reasons a row reaches a worklist, and it now comes from
    the stored questionnaire for nothing."""
    out = derive(scene(image_usable=False), scene())

    assert out["quality_left"] == "unfit"
    assert "blurry" in [flag["key"] for flag in flags_for(out)]


def test_both_fit_leaves_the_note_null():
    """A sentence about nothing would read as a complaint about the pictures."""
    assert derive(scene(), scene())["quality_note"] is None


# --- the stage --------------------------------------------------------------------


def test_the_stage_is_the_uploads_own_reading():
    """Never the reference's, even when the reference is the newer of the two.

    It used to take the newer, on the argument that the question is what the site
    is AT. But the reference belongs to another visit, so that reported a stage
    nobody photographed here, on a row a reviewer reads as being about here.
    Whether the site moved on is `progress`'s question, and it has both readings.
    """
    out = derive(
        scene(construction_stage="excavation_foundation"),
        scene(construction_stage="roofing_slab"),
        left_date="2025-06-01",
        right_date="2025-08-01",
    )

    assert out["stage"] == "excavation_foundation"
    assert out["stage_basis"] == "first_photograph"


def test_a_reference_with_no_reading_does_not_take_the_stage_away():
    out = derive(scene(construction_stage="roofing_slab"), {})

    assert out["stage"] == "roofing_slab"
    assert out["stage_basis"] == "first_photograph"


def test_no_building_work_is_not_a_stage():
    out = derive(scene(construction_present=False, construction_stage=None), {})

    assert out["stage"] == "not_a_construction_site"
    assert out["indicators"] == []
    assert out["progress"] == "not_a_construction_site"


def test_a_missing_row_derives_indeterminate_and_no_confidence():
    """Absence of an answer is not an answer."""
    out = derive({}, {})

    assert out["stage"] == "indeterminate"
    assert out["stage_basis"] == "no_visual_evidence"
    assert out["stage_confidence"] == 0.0


def test_disagreeing_stages_halve_the_confidence():
    """A number that stayed high while the evidence contradicted itself would be
    reporting agreement that is not there."""
    agreed = derive(scene(), scene(), left_date="2025-06-01", right_date="2025-08-01")
    split = derive(
        scene(construction_stage="excavation_foundation"),
        scene(construction_stage="roofing_slab"),
        left_date="2025-06-01",
        right_date="2025-08-01",
    )

    assert split["stage_confidence"] == pytest.approx(agreed["stage_confidence"] / 2)


def test_the_confidence_ceiling_is_below_one():
    """It is inherited from `subject_confidence`, which answers a different
    question, so a stage read off it is at best as good as that reading."""
    assert derive(scene(subject_confidence="high"), scene())["stage_confidence"] <= 0.8


# --- has it moved on ---------------------------------------------------------------


def test_a_later_stage_on_a_later_date_is_progress():
    reading, note = derive_progress(
        scene(construction_stage="walls_masonry"),
        scene(construction_stage="roofing_slab"),
        "2025-06-01",
        "2025-08-01",
    )

    assert reading == "progressed"
    assert "2025-06-01" in note and "2025-08-01" in note


def test_the_same_stage_on_two_dates_is_no_change():
    reading, _note = derive_progress(scene(), scene(), "2025-06-01", "2025-08-01")

    assert reading == "no_change"


def test_an_earlier_stage_on_a_later_date_is_regression():
    """Usually a photograph of somewhere else filed against the visit, which is
    why it flags at all."""
    reading, note = derive_progress(
        scene(construction_stage="roofing_slab"),
        scene(construction_stage="excavation_foundation"),
        "2025-06-01",
        "2025-08-01",
    )

    assert reading == "regressed"
    assert "EARLIER on" in note


def test_one_sided_evidence_is_no_earlier_photograph_and_never_no_change():
    """Nothing to compare against is a different state from compared and
    unchanged, and only the second is a finding. Getting this wrong would flag
    the first photograph of every new site."""
    reading, note = derive_progress(scene(), {}, "2025-06-01", "2025-08-01")

    assert reading == "no_earlier_photograph"
    assert "not a finding" in note


def test_two_stages_and_no_dates_cannot_be_ordered():
    reading, _note = derive_progress(scene(), scene(), None, None)

    assert reading == "indeterminate"


def test_a_stalled_site_raises_the_not_progressing_flag():
    out = derive(scene(), scene(), left_date="2025-06-01", right_date="2025-08-01")

    assert "not_progressing" in [flag["key"] for flag in flags_for(out)]


def test_no_earlier_photograph_raises_nothing():
    out = derive(scene(), {}, left_date="2025-06-01", right_date="2025-08-01")

    assert flags_for(out) == [] or "not_progressing" not in [
        flag["key"] for flag in flags_for(out)
    ]


# --- and the reference has to be a photograph OF THIS SITE --------------------------
#
# The bug this section exists for: two houses eight hundred kilometres apart, both
# read `structural_frame`, derived `no_change` off a rung they happened to share
# and put the visit on a reviewer's worklist under "the site is no further on than
# the earlier photographs of it". There were no earlier photographs of it.


def test_a_reference_from_another_district_is_not_an_earlier_photograph_of_this_site():
    reading, note = derive_progress(
        scene(), scene(), "2025-06-01", "2025-08-01", distance_m=891_145.7
    )

    assert reading == "no_earlier_photograph"
    assert "891 km" in note and "not a finding" in note


def test_the_distance_does_not_reach_the_flag():
    """The whole point: `not_progressing` stops firing on pairs that never shared
    a site. It is the flag the reviewer sees, so it is the one pinned here."""
    far = derive(
        scene(), scene(), left_date="2025-06-01", right_date="2025-08-01",
        distance_m=891_145.7,
    )
    near = derive(
        scene(), scene(), left_date="2025-06-01", right_date="2025-08-01", distance_m=12.0
    )

    assert "not_progressing" not in [flag["key"] for flag in flags_for(far)]
    assert "not_progressing" in [flag["key"] for flag in flags_for(near)]


def test_a_pair_inside_the_radius_is_still_one_site():
    """Photographs of one building are taken from the gate, the road and inside
    it. A guard that split those would flag nothing at all."""
    reading, _note = derive_progress(
        scene(), scene(), "2025-06-01", "2025-08-01", distance_m=90.0
    )

    assert reading == "no_change"


def test_no_distance_is_not_a_distance_of_zero_and_not_a_veto():
    """A visit logged without a GPS fix is a real row. 'We do not know how far
    apart these were' must not read as either answer."""
    reading, _note = derive_progress(scene(), scene(), "2025-06-01", "2025-08-01")

    assert reading == "no_change"


def test_the_distance_gate_is_off_at_a_radius_of_zero():
    reading, _note = derive_progress(
        scene(), scene(), "2025-06-01", "2025-08-01", distance_m=891_145.7, radius_m=0.0
    )

    assert reading == "no_change"


def test_days_at_a_stage_are_not_counted_against_somewhere_else():
    """The same rule for the duration: a gap measured against a photograph of
    another building is a number about a building nobody asked about."""
    assert stage_days(
        scene(), scene(), "2025-08-01", "2025-06-01", distance_m=891_145.7
    ) is None
    assert stage_days(scene(), scene(), "2025-08-01", "2025-06-01", distance_m=12.0) == 61


def test_the_distance_never_touches_what_the_frames_show():
    """`same_site` is read off what is in the pictures, and a reused photograph
    shows one place from two fixes -- which is the finding. A distance rule over
    that answer would erase exactly it."""
    out = derive(scene(), scene(), pair="same_place", distance_m=891_145.7)

    assert out["same_site"] == "same_site"


# --- how long it has been at that stage ----------------------------------------------
#
# A duration for the UPLOAD's stage, which is the only stage on the row. Every
# number is a lower bound, and null is returned wherever the pair cannot say --
# a 0 standing in for "cannot tell" would read as "the stage changed today".


def test_the_same_stage_on_two_dates_is_the_gap_between_them():
    assert stage_days(scene(), scene(), "2025-06-01", "2025-08-01") == 61


def test_the_order_of_the_two_does_not_change_the_gap():
    """It is a duration, so it is the distance between two dates and never a
    signed difference. The reference is very often the newer of the two."""
    assert stage_days(scene(), scene(), "2025-08-01", "2025-06-01") == 61


def test_arriving_at_the_stage_between_the_visits_is_zero_and_not_null():
    """The earlier photograph showed a lower rung, so the site reached this stage
    somewhere in the gap. 0 days and counting is the honest reading, and it is a
    real answer rather than the absence of one."""
    assert (
        stage_days(
            scene(construction_stage="roofing_slab"),
            scene(construction_stage="walls_masonry"),
            "2025-08-01",
            "2025-06-01",
        )
        == 0
    )


def test_a_newer_reference_at_another_stage_gives_no_duration():
    """The upload's stage has been left behind, so how long the site has been at
    it is a question about the past and not about now."""
    assert (
        stage_days(
            scene(construction_stage="walls_masonry"),
            scene(construction_stage="roofing_slab"),
            "2025-06-01",
            "2025-08-01",
        )
        is None
    )


def test_a_regression_gives_no_duration():
    """The later photograph reads EARLIER on the ladder, which usually means it
    is of somewhere else -- so it is not evidence about how long this site has
    been at anything."""
    assert (
        stage_days(
            scene(construction_stage="walls_masonry"),
            scene(construction_stage="roofing_slab"),
            "2025-08-01",
            "2025-06-01",
        )
        is None
    )


@pytest.mark.parametrize(
    "upload,reference,left,right",
    [
        # One side carries no rung at all.
        (scene(), {}, "2025-06-01", "2025-08-01"),
        # The upload is not on the ladder, so there is no rung to time.
        (scene(construction_present=False, construction_stage=None), scene(),
         "2025-06-01", "2025-08-01"),
        # One day, so there is no gap to measure.
        (scene(), scene(), "2025-06-01", "2025-06-01"),
        # No dates.
        (scene(), scene(), None, None),
        # A date this service did not write.
        (scene(), scene(), "2025-06-01", "not a date"),
    ],
)
def test_a_pair_that_cannot_say_returns_null(upload, reference, left, right):
    assert stage_days(upload, reference, left, right) is None


def test_the_duration_rides_on_the_derived_row():
    out = derive(scene(), scene(), left_date="2025-06-01", right_date="2025-08-01")

    assert out["stage_days"] == 61
    # And it raises nothing on its own: the flag is `progress`'s, and a duration
    # is not a delay finding -- no expected duration for any stage exists here.
    assert "stage_days" not in [flag["key"] for flag in flags_for(out)]


def test_a_stalled_row_saved_before_the_column_answers_from_its_own_columns():
    """`no_change` means both photographs read the same rung on two dates, and
    `days_apart` is that gap. So this is the rule reconstructed, not a guess."""
    assert stage_days_from_row(
        {"stage_days": None, "progress": "no_change", "stage": "walls_masonry",
         "days_apart": 61}
    ) == 61


def test_a_stored_duration_is_never_overwritten():
    """A row written since the column exists has had the whole rule applied,
    including its deliberate nulls."""
    assert stage_days_from_row(
        {"stage_days": 4, "progress": "no_change", "stage": "walls_masonry",
         "days_apart": 61}
    ) == 4


@pytest.mark.parametrize(
    "row",
    [
        # A progression needs the reference's own rung to know which of the two
        # is later, and a stored row does not carry it.
        {"progress": "progressed", "stage": "walls_masonry", "days_apart": 61},
        {"progress": "regressed", "stage": "walls_masonry", "days_apart": 61},
        {"progress": "no_earlier_photograph", "stage": "walls_masonry", "days_apart": 61},
        # Unchanged, but at nothing on the ladder.
        {"progress": "no_change", "stage": "renovation", "days_apart": 61},
        # A row from before the question was asked at all.
        {"progress": "", "stage": "", "days_apart": None},
    ],
)
def test_an_old_row_that_cannot_say_stays_null(row):
    assert stage_days_from_row(row) is None


# --- the floor level ---------------------------------------------------------------


def test_the_floor_level_is_always_null_and_says_why():
    """`storeys_visible` is how tall the building is. Reading a level off it
    means assuming the work is at the top, which is an inference to fill a field.
    0 is the ground floor and has a name, so a wrong 0 would file every roadside
    photograph on the ground floor."""
    out = derive(scene(storeys_visible=4), scene())

    assert out["floor_level"] is None
    assert "4 storeys are visible" in out["floor_level_note"]
    assert "not the level the work is at" in out["floor_level_note"]


# --- people, activity, protective equipment ------------------------------------------


def test_workers_are_counted_only_where_somebody_is_working():
    """The field's own rule: null "when you cannot tell them apart from
    bystanders", and a row recording people posing has said exactly that."""
    working = derive(scene(people_count=5, people_activity="working"), {})
    posing = derive(scene(people_count=5, people_activity="posing_for_camera"), {})

    assert working["workers_visible"] == 5
    assert posing["workers_visible"] is None


def test_the_references_workforce_is_not_counted():
    """This used to take the larger of the two, which is the clearest version of
    the bug: it reported a workforce for this visit that was photographed at
    another one."""
    out = derive(
        scene(people_count=3, people_activity="working"),
        scene(people_count=9, people_activity="working"),
    )

    assert out["workers_visible"] == 3


def test_no_protective_equipment_where_work_is_going_on_is_a_finding():
    """`ppe_observed` empty is a definite negative, not a silence -- the
    questionnaire's note is "empty list when nobody is wearing any"."""
    out = derive(scene(ppe_observed=[]), scene(ppe_observed=[]))

    assert out["ppe"] == "not_worn"
    assert out["safety_compliance"] == "gaps_visible"
    assert "no_ppe" in [flag["key"] for flag in flags_for(out)]


def test_a_reference_with_no_helmets_does_not_flag_this_visit():
    """The field where reading the reference did the most damage: a helmetless
    crew photographed three months ago, by another field user, at another visit,
    put THIS visit in front of a reviewer for a gap that is not in its picture.

    `partly_worn` is still in the enum and still flags -- a stored row may carry
    it -- but nothing derives it any more, because a single questionnaire's
    `ppe_observed` is either empty or it is not.
    """
    out = derive(scene(ppe_observed=["helmet"]), scene(ppe_observed=[]))

    assert out["ppe"] == "worn"
    assert flags_for(out) == []


def test_nobody_at_work_is_not_a_gap_in_practice():
    out = derive(
        scene(people_count=0, people_activity=None, work_activity="no_workers"),
        {},
    )

    assert out["ppe"] == "nobody_at_work"
    assert out["ppe_note"] is None
    assert "no_ppe" not in [flag["key"] for flag in flags_for(out)]


def test_the_activity_is_the_uploads_own():
    """It used to take the busiest reading across both, which is true of two
    pictures of one visit and wrong here: an idle shopfront filed today reported
    `active_work` because somebody was working in a photograph from March."""
    out = derive(scene(work_activity="no_workers"), scene(work_activity="active_work"))

    assert out["site_activity"] == "no_workers"


def test_nothing_is_written_about_who_anybody_is():
    """The layer-two rule holds: describe practice and activity, identify
    nobody. Nothing here reads a face count or a gender, and nothing may."""
    out = derive(
        scene(primary_person_gender="female", faces_visible_count=2),
        scene(primary_person_gender="male"),
    )
    written = " ".join(str(value) for value in out.values())

    assert "female" not in written and "male" not in written


# --- how the lists are stored --------------------------------------------------------


def test_a_list_flattened_into_a_string_reads_back_as_a_list():
    """`image_scenes` stores list fields delimited, so a row read back is a
    string where a fresh answer is a list, and one function has to take both."""
    out = derive(scene(ppe_observed="helmet|boots"), scene(ppe_observed="helmet|boots"))

    assert out["ppe"] == "worn"
    assert "boots" in out["ppe_note"]


# --- the shape ------------------------------------------------------------------------


def test_every_declared_field_is_answered():
    """`verdict_model` asserts at import that ASKED + DERIVED covers the row.
    This is the other half: DERIVED_FIELDS must not promise a field `derive`
    forgets to fill."""
    out = derive({}, {})

    assert set(out) == set(DERIVED_FIELDS)


# --- the reference is not on trial -----------------------------------------------


def test_the_worst_possible_reference_changes_nothing_but_progress():
    """**The load-bearing test of this module.**

    A reference that is unreadable, at a different stage, of a different subject,
    with nine helmetless workers and seven storeys -- and none of it may reach a
    single field of the row, because the row is about the upload. Everything here
    used to leak, and each leak was a flag on the wrong visit.
    """
    upload = scene(
        image_quality="sharp", image_usable=True,
        construction_stage="walls_masonry", storeys_visible=2,
        people_count=2, people_activity="working", ppe_observed=["helmet"],
        work_activity="active_work", primary_subject="building_under_construction",
    )
    hostile = scene(
        image_quality="very_blurry", image_usable=False,
        construction_stage="roofing_slab", storeys_visible=7,
        people_count=9, people_activity="working", ppe_observed=[],
        work_activity="idle", primary_subject="shop_exterior",
        equipment_present=["crane"], materials_present=["steel_sections"],
    )
    alone = derive(upload, {}, left_date="2025-08-01")
    beside = derive(upload, hostile, left_date="2025-08-01", right_date="2025-06-01")

    for name in (
        "quality_left", "quality_note", "stage", "stage_basis", "indicators",
        "floor_level", "floor_level_note", "structural_observations",
        "safety_compliance", "ppe", "ppe_note", "safety_observations",
        "site_activity", "workers_visible", "activity_note",
    ):
        assert beside[name] == alone[name], f"{name} was contaminated by the reference"

    # The two it IS allowed to reach, and both are cases of it doing its job.
    assert alone["progress"] == "no_earlier_photograph"
    assert beside["progress"] == "regressed"
    assert beside["stage_confidence"] < alone["stage_confidence"]


def test_an_unfit_reference_is_recorded_but_raises_nothing():
    """Still derived and still stored, so a reviewer opening the row can see it.
    Simply not grounds for work: `FLAG_RULES` reads `quality_left` alone."""
    out = derive(scene(), scene(image_usable=False, image_quality="very_blurry"))

    assert out["quality_right"] == "unfit"
    assert out["quality_note"] is None, "the note is about the upload"
    assert flags_for(out) == []


def test_the_summary_is_about_this_photograph():
    """The reference appears only through the model's one sentence, which is
    where a statement about another photograph belongs -- as the evidence for a
    finding, never as a description of this one."""
    out = derive(
        scene(primary_subject="building_under_construction"),
        scene(primary_subject="shop_exterior"),
    )

    assert out["summary"].startswith("This photograph was read as building under construction.")
    assert "shop exterior" not in out["summary"]


def test_the_summary_carries_the_models_one_sentence():
    """The paragraph is assembled, so it is free and deterministic and cannot
    claim to have seen something that is not on the row -- but the one thing
    that was actually judged has to survive into it."""
    out = derive(scene(), scene(), reason="Filed against two accounts 21 days apart.")

    assert "Filed against two accounts 21 days apart." in out["summary"]
    assert len(out["summary"]) <= 600
