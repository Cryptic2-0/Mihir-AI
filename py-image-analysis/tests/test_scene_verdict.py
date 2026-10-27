"""The seventeen answers that are read back rather than bought.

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
    anything, and `area_agreement`, which is a contradiction between the two by
    definition;
  * a field the row does not carry derives `indeterminate`, never a positive;
  * `no_earlier_photograph` is not `no_change` -- nothing to compare against is a
    different state from compared-and-unchanged, and only the second is a flag.

The construction stage itself is NOT here any more, and neither are the four
answers that hung off it -- the basis, the confidence, the indicators, the days
at that stage -- nor the floor level. They are `app/core/site_progress.py`'s, off
every photograph of a site rather than two, and tests/test_site_progress.py is
where they are pinned. `progress` stayed, because it is not a reading of the
building but one of the four grounds for review.
"""
import pytest

from app.core.scene_verdict import (
    DERIVED_FIELDS,
    derive,
    derive_area_agreement,
    derive_dealer_match,
    derive_progress,
)
from app.core.verdict_model import flags_for


def scene(**overrides):
    row = {
        "primary_subject": "building_under_construction",
        "subject_confidence": "high",
        "construction_present": True,
        "construction_stage": "structural_frame",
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


# --- quality is not on this layer at all -------------------------------------------


def test_an_unreadable_photograph_is_not_this_layer_s_business():
    """`quality_left`, `quality_right` and `quality_note` were derived here and are
    gone with the `blurry` flag they fed.

    Whether a photograph can be read is gate 1's question: the front door measures
    it, refuses what it cannot read, and stores the numbers on `image_intake`; the
    model's own sharpness answer is on `image_scenes.image_quality`. A third copy
    per comparison was work nobody read.
    """
    out = derive(scene(image_usable=False, image_quality="very_blurry"), scene())

    assert not [key for key in out if key.startswith("quality")]
    assert flags_for(out) == []


# --- has it moved on ---------------------------------------------------------------


def test_no_building_work_has_no_stage_to_have_moved_on_from():
    out = derive(scene(construction_present=False, construction_stage=None), {})

    assert out["progress"] == "not_a_construction_site"
    assert "Neither photograph shows building work." in out["summary"]


def test_a_missing_row_derives_indeterminate_and_never_a_finding():
    """Absence of an answer is not an answer."""
    out = derive({}, {})

    assert out["progress"] == "indeterminate"
    assert "not_progressing" not in [flag["key"] for flag in flags_for(out)]


def test_a_later_stage_on_a_later_date_is_progress():
    reading, note = derive_progress(
        scene(construction_stage="plinth"),
        scene(construction_stage="slab_cast"),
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
        scene(construction_stage="slab_cast"),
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


def test_a_stalled_site_is_read_but_raises_no_flag():
    """No progress is not a fraud. It is read, and counted on the Stage detection
    screen as "not on the priority list" -- see `app/core/site_priority.py`."""
    out = derive(scene(), scene(), left_date="2025-06-01", right_date="2025-08-01")

    assert out["progress"] == "no_change"
    assert "not_progressing" not in [flag["key"] for flag in flags_for(out)]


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


def test_the_distance_decides_whether_there_is_an_earlier_photograph():
    """The whole point: a pair that never shared a site is not read as no
    progress. Neither raises a flag: no progress is no longer one."""
    far = derive(
        scene(), scene(), left_date="2025-06-01", right_date="2025-08-01",
        distance_m=891_145.7,
    )
    near = derive(
        scene(), scene(), left_date="2025-06-01", right_date="2025-08-01", distance_m=12.0
    )

    assert far["progress"] == "no_earlier_photograph"
    assert near["progress"] == "no_change"
    for out in (far, near):
        assert "not_progressing" not in [flag["key"] for flag in flags_for(out)]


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


def test_the_distance_never_touches_what_the_frames_show():
    """`same_site` is read off what is in the pictures, and a reused photograph
    shows one place from two fixes -- which is the finding. A distance rule over
    that answer would erase exactly it."""
    out = derive(scene(), scene(), pair="same_place", distance_m=891_145.7)

    assert out["same_site"] == "same_site"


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


def test_no_protective_equipment_reaches_the_safety_reading_and_nothing_else():
    """`ppe_observed` empty is a definite negative, not a silence -- the
    questionnaire's note is "empty list when nobody is wearing any".

    **PPE is not a field of the verdict and raises nothing.** `ppe` and
    `ppe_note` were columns and both are gone, after the flag rule went: every
    finding this layer raises says "this record does not describe the visit it is
    filed against", and a helmetless crew says the opposite -- the visit happened
    as filed and the site is unsafe.

    What survives is `safety_compliance`, derived from the questionnaire's own
    `ppe_observed` one layer down. So the observation is not lost; it simply
    stopped being part of the fraud judgement.
    """
    out = derive(scene(ppe_observed=[]), scene(ppe_observed=[]))

    assert "ppe" not in out
    assert "ppe_note" not in out
    assert out["safety_compliance"] == "gaps_visible"
    assert [flag["key"] for flag in flags_for(out)] == []


def test_a_reference_with_no_helmets_does_not_flag_this_visit():
    """The field where reading the reference did the most damage: a helmetless
    crew photographed three months ago, by another field user, at another visit,
    put THIS visit in front of a reviewer for a gap that is not in its picture.

Read through `safety_compliance` now that `ppe` is not a field: the upload has
    a helmet and the reference has none, and the answer must be about the upload.
    """
    out = derive(scene(ppe_observed=["helmet"]), scene(ppe_observed=[]))

    assert out["safety_compliance"] == "no_gaps_visible"
    assert flags_for(out) == []


def test_nobody_at_work_is_not_a_gap_in_practice():
    out = derive(
        scene(people_count=0, people_activity=None, work_activity="no_workers"),
        {},
    )

    assert out["safety_compliance"] == "nobody_at_work"
    # No work to judge is not a gap in practice, so it raises nothing -- and
    # there is no PPE field left to carry a note about it either.
    assert "ppe_note" not in out
    assert flags_for(out) == []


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

    # Read through the safety answer, which is where a delimited `ppe_observed`
    # now lands: an unsplit string would be one truthy item and read as kit worn
    # either way, so the assertion that carries weight is the one that would
    # break if the string were treated as empty.
    assert out["safety_compliance"] == "no_gaps_visible"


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
        construction_stage="structural_frame", storeys_visible=2,
        people_count=2, people_activity="working", ppe_observed=["helmet"],
        work_activity="active_work", primary_subject="building_under_construction",
    )
    hostile = scene(
        image_quality="very_blurry", image_usable=False,
        construction_stage="slab_cast", storeys_visible=7,
        people_count=9, people_activity="working", ppe_observed=[],
        work_activity="idle", primary_subject="shop_exterior",
        equipment_present=["crane"], materials_present=["steel_sections"],
    )
    alone = derive(upload, {}, left_date="2025-08-01")
    beside = derive(upload, hostile, left_date="2025-08-01", right_date="2025-06-01")

    for name in (
        "structural_observations",
        "safety_compliance", "safety_observations",
        "site_activity", "workers_visible", "activity_note",
    ):
        assert beside[name] == alone[name], f"{name} was contaminated by the reference"

    # The one it IS allowed to reach, and it is a case of it doing its job: a
    # reference reading EARLIER on the ladder than the upload, on an earlier
    # date, is a site that went backwards.
    assert alone["progress"] == "no_earlier_photograph"
    assert beside["progress"] == "regressed"


def test_an_unfit_reference_raises_nothing():
    """It never was grounds for work -- a reference is evidence about the upload,
    not a thing being reviewed -- and now it is not even recorded here."""
    out = derive(scene(), scene(image_usable=False, image_quality="very_blurry"))

    assert not [key for key in out if key.startswith("quality")]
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


# --- same spot, and yet not the same place ----------------------------------------
#
# The inverse of `too_similar`. Everything worth pinning here is a way this could
# become a finding it has not earned, and there are three:
#
#   * ONE signal is not a finding. A low cosine on its own is the commonest thing
#     in this corpus -- two photographs of one frontage, from the gate and from
#     the road, read 0.80. Disagreeing questionnaires on their own are one shop
#     read from inside once and outside once.
#   * the capture conditions are admissible on a pair filed on ONE date only. A
#     morning and an evening photograph of one site disagree about the light, the
#     hour and the shadows, and are the same place.
#   * the distance runs the OPPOSITE way round from `progress`: closeness is the
#     premise here, so no fix means no finding.


def place(**overrides):
    """A shop frontage, read twice and consistently. Group A then Group B."""
    row = {
        "primary_subject": "dealer_shop_exterior",
        "setting": "outdoor",
        "locale": "urban",
        "structural_system": "rcc_frame",
        "footprint_band": "500_1500_sqft",
        "shop_name_text": "Sharma Steel",
        "signboard_text": "Sharma Steel Traders",
        "brands_visible": ["shyam"],
        "lighting_condition": "daylight_bright",
        "time_of_day_estimate": "morning",
        "sky_condition": "clear",
        "weather_signs": "dry",
        "ground_surface": "concrete",
        "vegetation_present": False,
        "shadows_visible": True,
    }
    row.update(overrides)
    return row


def elsewhere(**overrides):
    """Somewhere else entirely: every Group A reading opposed."""
    return place(
        primary_subject="construction_site",
        locale="rural",
        structural_system="load_bearing_masonry",
        footprint_band="over_10000_sqft",
        shop_name_text="",
        signboard_text="",
        brands_visible=["other"],
        **overrides,
    )


def test_two_photographs_at_one_spot_that_are_nothing_alike_disagree():
    """The finding this exists for: a visit whose photograph is of somewhere else.

    Thirty metres apart on the ground, 41% alike, and the two questionnaires
    disagree about what the place is. Two signals, so it is a finding.
    """
    reading, note = derive_area_agreement(
        place(), elsewhere(ground_surface="soil_earth"),
        left_date="2026-06-01", right_date="2026-06-01",
        similarity=0.41, distance_m=30.0,
    )
    assert reading == "disagrees"
    assert "30 m" in note and "41%" in note


def test_a_low_cosine_on_its_own_is_not_a_finding():
    """Two photographs of one frontage, one from the gate and one from the road,
    read 0.80. If a low score alone flagged, most of the table would."""
    reading, _ = derive_area_agreement(
        place(), place(), left_date="2026-06-01", right_date="2026-08-01",
        similarity=0.30, distance_m=30.0,
    )
    assert reading == "partly_agrees"


def test_disagreeing_questionnaires_on_their_own_are_not_a_finding():
    """At 93% alike this pair belongs to `too_similar`, not here. One shop read
    from inside once and outside once disagrees on fields and is one shop."""
    reading, _ = derive_area_agreement(
        place(), elsewhere(), left_date="2026-06-01", right_date="2026-08-01",
        similarity=0.93, distance_m=30.0,
    )
    assert reading == "partly_agrees"


def test_the_same_place_at_two_times_of_day_is_not_a_finding():
    """The obvious way this rule goes wrong, and the reason the capture conditions
    are admissible on a same-date pair only.

    A morning photograph and an evening photograph of ONE site, twenty metres
    apart, disagree on `lighting_condition`, `time_of_day_estimate` and
    `shadows_visible` -- three of the seven Section G fields -- and are the same
    place. Across two dates those readings are free to move, so the conditions are
    never even computed and the pair stands on the cosine and the place fields,
    which agree.
    """
    evening = place(
        lighting_condition="dusk_dawn", time_of_day_estimate="evening",
        shadows_visible=False,
    )
    out = derive(
        place(), evening, left_date="2026-06-01", right_date="2026-08-01",
        distance_m=20.0, similarity=0.78,
    )
    assert out["area_agreement"] in ("agrees", "partly_agrees")
    assert "too_different" not in [flag["key"] for flag in flags_for(out)]


def test_the_same_place_at_two_times_of_one_day_is_still_not_a_finding():
    """The harder half, and what pins the two-of-three rule.

    Filed on ONE date, so the conditions ARE admissible and three of them differ.
    It still must not read as a finding: the place fields agree and the cosine is
    high, so at most one signal out of three says otherwise.
    """
    evening = place(
        lighting_condition="dusk_dawn", time_of_day_estimate="evening",
        shadows_visible=False,
    )
    reading, _ = derive_area_agreement(
        place(), evening, left_date="2026-06-01", right_date="2026-06-01",
        similarity=0.78, distance_m=20.0,
    )
    assert reading in ("agrees", "partly_agrees")


def test_the_same_day_gate_is_what_stops_the_false_positive_at_a_higher_floor():
    """When the same-date gate actually earns its place, measured.

    A morning and an evening photograph of one site score 0.667 on the capture
    conditions -- `lighting_condition` and `time_of_day_estimate` differ, and the
    family maps absorb the rest. So at the shipped floor of 0.5 the conditions
    signal does not fire and the gate is belt and braces.

    Above 0.667 it is the only thing standing between this pair and a flag, and
    0.7 is inside the range `scripts/area_disagreement_report.py` may well
    recommend. Pinned here so that raising the floor cannot quietly start
    condemning genuine visits: with the two dates apart the conditions are
    inadmissible and the pair is safe at any floor.
    """
    evening = place(
        lighting_condition="dusk_dawn", time_of_day_estimate="evening",
        shadows_visible=False,
    )
    # Two dates: the conditions are never consulted, so the floor cannot bite.
    assert derive_area_agreement(
        place(), evening, left_date="2026-06-01", right_date="2026-08-01",
        similarity=0.78, distance_m=20.0, floor=0.7,
    )[0] == "agrees"

    # One date at the same floor: the conditions ARE consulted and do fire, which
    # is one signal of three. Still not a finding -- but this is the case the gate
    # exists to keep out of the two-signal count.
    assert derive_area_agreement(
        place(), evening, left_date="2026-06-01", right_date="2026-06-01",
        similarity=0.78, distance_m=20.0, floor=0.7,
    )[0] == "partly_agrees"


def test_a_pair_further_apart_than_a_site_is_not_one_area():
    """Not a finding, and the note has to say so rather than going quiet. Two
    photographs 891 km apart are not two photographs of one spot, so there is
    nothing here to disagree about."""
    reading, note = derive_area_agreement(
        place(), elsewhere(), similarity=0.2, distance_m=891_000.0,
    )
    assert reading == "not_one_area"
    assert "891 km" in note


def test_no_fix_between_the_two_is_not_a_finding():
    """**The polarity is the opposite of `derive_progress` and it is deliberate.**

    There the distance is a VETO on a finding that stands on its own two stages,
    so a missing distance lets the reading through. Here closeness IS the premise:
    with no fix there is no "same spot" to contradict, so there is no finding.
    Anyone making the two consistent will invert this rule.
    """
    reading, _ = derive_area_agreement(
        place(), elsewhere(), similarity=0.2, distance_m=None,
    )
    assert reading == "indeterminate"


def test_a_radius_of_zero_turns_the_area_reading_off_too():
    """The same escape hatch `progress` has, for an install whose fixes are not to
    be trusted at all."""
    reading, _ = derive_area_agreement(
        place(), elsewhere(), similarity=0.2, distance_m=30.0, radius_m=0,
    )
    assert reading == "indeterminate"


def test_a_missing_stored_reading_is_not_a_finding():
    """Absence of an answer is not an answer -- the rule this whole module holds."""
    assert derive_area_agreement(
        place(), {}, similarity=0.2, distance_m=30.0)[0] == "indeterminate"
    assert derive_area_agreement(
        {}, place(), similarity=0.2, distance_m=30.0)[0] == "indeterminate"


def test_a_shopfront_from_outside_and_inside_is_one_place():
    """`primary_subject` and `setting` are compared by family, not by equality: a
    photograph from the forecourt and one from under the awning are one place and
    two different words for it."""
    inside = place(primary_subject="dealer_shop_interior", setting="indoor",
                   ground_surface="indoor_floor", lighting_condition="indoor_artificial")
    reading, _ = derive_area_agreement(
        place(), inside, left_date="2026-06-01", right_date="2026-06-01",
        similarity=0.82, distance_m=10.0,
    )
    assert reading in ("agrees", "partly_agrees")


def test_a_cloud_passing_is_not_a_different_place():
    overcast = place(sky_condition="overcast", lighting_condition="daylight_overcast")
    reading, _ = derive_area_agreement(
        place(), overcast, left_date="2026-06-01", right_date="2026-06-01",
        similarity=0.88, distance_m=12.0,
    )
    assert reading == "agrees"


def test_adjacent_footprint_bands_agree():
    """A partial view reads one band low, so neighbouring bands are not a
    disagreement about what the place is."""
    bigger = place(footprint_band="1500_4000_sqft")
    reading, _ = derive_area_agreement(
        place(), bigger, left_date="2026-06-01", right_date="2026-06-01",
        similarity=0.86, distance_m=15.0,
    )
    assert reading == "agrees"


def test_a_field_neither_side_answers_drops_out():
    """Both sides silent on the board is not a disagreement about the board. A
    shop with no signboard would otherwise be evidence against itself."""
    blank = place(shop_name_text="", signboard_text="", brands_visible=[])
    other = place(shop_name_text="", signboard_text="", brands_visible=[])
    reading, _ = derive_area_agreement(
        blank, other, left_date="2026-06-01", right_date="2026-06-01",
        similarity=0.9, distance_m=20.0,
    )
    assert reading == "agrees"


def test_the_area_reading_reaches_the_row_and_the_summary():
    """Both halves land, and a finding is said in the paragraph a reviewer reads
    when they read nothing else."""
    out = derive(
        place(), elsewhere(ground_surface="soil_earth"),
        left_date="2026-06-01", right_date="2026-06-01",
        distance_m=30.0, similarity=0.41,
    )
    assert out["area_agreement"] == "disagrees"
    assert out["area_note"] and len(out["area_note"]) <= 240
    assert out["area_note"] in out["summary"]


def test_the_reading_is_indeterminate_with_no_reference_at_all():
    """A judgement that named no candidate has no pair, so there is nothing for the
    upload to be at the same spot AS."""
    out = derive(place(), {}, left_date="2026-06-01")
    assert out["area_agreement"] == "indeterminate"


def test_indeterminate_is_last_so_a_missing_answer_is_not_a_finding():
    """`_as_enum` falls back to the final member of a non-nullable enum. If a
    passing value sat last, an answer that omitted this field would read as
    `disagrees` -- a visit condemned by a missing key."""
    from app.core.verdict_model import AREA_READINGS, coerce

    assert AREA_READINGS[-1] == "indeterminate"
    assert coerce({})["area_agreement"] == "indeterminate"


# --- the whole questionnaire, and the dealer's other photographs -----------------


def test_identical_questionnaires_agree_completely():
    from app.core.scene_match import questionnaire_agreement

    got = questionnaire_agreement(scene(), scene())
    assert got.agreement == 1.0
    assert got.differing_fields == []


def test_a_field_either_side_could_not_settle_drops_out():
    """`indeterminate` and a missing key are silence, not disagreement."""
    from app.core.scene_match import questionnaire_agreement

    got = questionnaire_agreement(
        scene(image_quality="sharp"), scene(image_quality="indeterminate", storeys_visible=None)
    )
    assert got.agreement == 1.0
    assert "image_quality" not in got.matched_fields + got.differing_fields


def test_counts_within_one_agree_and_prose_is_never_compared():
    from app.core.scene_match import questionnaire_agreement

    got = questionnaire_agreement(
        scene(people_count=3, description="one thing"),
        scene(people_count=4, description="something else entirely"),
    )
    assert got.agreement == 1.0
    assert "description" not in got.matched_fields


def test_a_different_scene_names_what_differs():
    from app.core.scene_match import questionnaire_agreement

    got = questionnaire_agreement(scene(), scene(construction_stage="plinth", steel_visible=False))
    assert set(got.differing_fields) == {"construction_stage", "steel_visible"}
    assert 0.0 < got.agreement < 1.0


def test_no_dealer_photo_on_file_is_not_a_finding():
    got = derive_dealer_match(scene(), [])
    assert got.reading == "no_earlier_photograph"
    assert flags_for(got.fields()) == []


def test_both_signals_below_their_bars_is_too_different():
    other = {"primary_subject": "dealer_shop_interior", "construction_present": False,
             "work_activity": "no_workers", "steel_visible": False, "image_quality": "blurry"}
    got = derive_dealer_match(scene(), [(1, 0.5, other)], similarity_bar=0.75, scene_bar=0.70)
    assert got.reading == "too_different"
    assert got.closest == 1
    assert "too_different" in [flag["key"] for flag in flags_for(got.fields())]


@pytest.mark.parametrize("cosine, fields", [(0.9, {"primary_subject": "dealer_shop_interior"}),
                                            (0.5, None)])
def test_one_signal_alone_is_never_too_different(cosine, fields):
    got = derive_dealer_match(scene(), [(1, cosine, fields if fields is not None else scene())],
                              similarity_bar=0.75, scene_bar=0.70)
    assert got.reading == "matches"


def test_no_scene_reading_is_indeterminate_not_a_finding():
    got = derive_dealer_match(scene(), [(1, 0.4, {})], similarity_bar=0.75, scene_bar=0.70)
    assert got.reading == "indeterminate"


def test_the_best_of_each_signal_is_taken_over_every_photo():
    got = derive_dealer_match(
        scene(), [(1, 0.4, {"primary_subject": "vehicle"}), (2, 0.6, scene())],
        similarity_bar=0.75, scene_bar=0.70,
    )
    assert got.similarity == 0.6
    assert got.scene_agreement == 1.0
    assert got.closest == 2
    assert got.reading == "matches"


def test_the_building_checks_photo_links_are_not_scrubbed_as_phone_numbers():
    """An S3 name carries a ten-digit timestamp (SELFI_3768-1783433029-...), which the
    phone scrub reads as a number: scrubbed, the link points at nothing and the screen
    draws a broken photo. The model's own text is still scrubbed."""
    from app.core.verdict_model import coerce

    link = ("2026-06-18 https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/"
            "SELFI_3768-1783433029-1467.png")
    out = coerce({"dealer_compared": [link], "pair_reason": "Board reads 9876543210.",
                  "fraud_reasons": ["call 9876543210"]})

    assert out["dealer_compared"] == [link]
    assert "[phone]" in out["pair_reason"] and out["fraud_reasons"] == ["call [phone]"]
