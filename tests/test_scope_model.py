"""How big the project is, and which of four stages it is at.

The tests that matter here are the ones where being wrong is silent. A size
computed from an unread footprint, or a stage mapped through the wrong table,
does not raise and does not look odd in one response -- it comes back as a
plausible answer, and then a duration gets built on it.
"""
from __future__ import annotations

import pytest

from app.core.scope_model import (
    FOOTPRINT_BANDS,
    FOOTPRINT_SQFT,
    SIZE_CLASSES,
    SLOTS,
    SLOT_COUNT,
    SLOT_RUNGS,
    STRUCTURAL_SYSTEMS,
    Scope,
    consolidate_scope,
    gross_area_sqft,
    is_slot,
    later_slot,
    next_slot,
    remaining_slots,
    size_class,
    slot_for_rung,
    slot_index,
    slot_position,
    works_for,
)
from app.core.stage_model import LADDER


# --- the tables are consistent with each other --------------------------------


def test_every_ladder_rung_has_a_stage_in_every_system():
    """A rung with no stage in some table is an image that silently stops voting."""
    for system, table in SLOT_RUNGS.items():
        missing = [rung for rung in LADDER if rung not in table]
        assert not missing, f"{system} has no stage for {missing}"


def test_every_mapped_stage_is_a_real_stage():
    for system, table in SLOT_RUNGS.items():
        for rung, slot in table.items():
            assert slot in SLOTS, f"{system}:{rung} maps to {slot!r}, which is not a stage"


def test_there_are_exactly_four_stages():
    assert SLOT_COUNT == 4
    assert SLOTS == ("substructure", "structure", "envelope", "finishing")


def test_the_questionnaire_and_this_module_offer_the_same_vocabulary():
    """A value the questionnaire can produce and this module has not heard of
    falls silently to the `indeterminate` table, which is the bad direction."""
    from app.core.image_fields import FIELD_BY_NAME

    assert tuple(FIELD_BY_NAME["structural_system"]["values"]) == STRUCTURAL_SYSTEMS
    assert tuple(FIELD_BY_NAME["footprint_band"]["values"]) == FOOTPRINT_BANDS

    priced = tuple(band for band in FOOTPRINT_BANDS if band != "indeterminate")
    assert set(priced) == set(FOOTPRINT_SQFT), (
        "every footprint band except indeterminate needs an area in FOOTPRINT_SQFT"
    )


def test_project_type_is_no_longer_asked():
    """Scope is a size. A taxonomy of building kinds is not scope, and asking
    for one would spend output tokens on every image to answer nothing."""
    from app.core.image_fields import MODEL_FIELDS

    assert "project_type" not in MODEL_FIELDS


def test_the_scope_fields_are_on_the_questionnaire():
    from app.core.image_fields import MODEL_FIELDS

    for name in ("footprint_band", "storeys_planned", "structural_system"):
        assert name in MODEL_FIELDS


# --- scope is a size ------------------------------------------------------------


def test_the_largest_band_uses_its_floor_so_the_area_is_a_lower_bound():
    """A midpoint for an open-ended band would be an invented ceiling."""
    assert FOOTPRINT_SQFT["over_4000_sqft"] == 4000.0
    assert gross_area_sqft("over_4000_sqft", 1) == 4000.0


def test_storeys_multiply_the_footprint():
    """The whole point of asking for both: a duration scales with how much
    building there is, and four floors is four times the work of one."""
    assert gross_area_sqft("500_1500_sqft", 1) == 1000.0
    assert gross_area_sqft("500_1500_sqft", 4) == 4000.0


def test_an_unread_storey_count_biases_the_area_down():
    """One storey, not unknown -- an unread count must not inflate a project."""
    assert gross_area_sqft("500_1500_sqft", None) == gross_area_sqft("500_1500_sqft", 1)


def test_an_unread_footprint_stays_indeterminate_rather_than_becoming_small():
    """The one that would be quietly wrong, because it would produce a
    confident duration for a project nobody has measured."""
    assert gross_area_sqft("indeterminate", 3) is None
    assert size_class("indeterminate", 3) == "indeterminate"
    assert size_class(None, None) == "indeterminate"


@pytest.mark.parametrize(
    "band,storeys,expected",
    [
        ("under_500_sqft", 1, "small"),
        ("500_1500_sqft", 1, "small"),
        ("500_1500_sqft", 2, "medium"),
        ("1500_4000_sqft", 1, "medium"),
        ("1500_4000_sqft", 3, "large"),
        ("over_4000_sqft", 2, "large"),
    ],
)
def test_size_bucketing(band, storeys, expected):
    assert size_class(band, storeys) == expected
    assert expected in SIZE_CLASSES


def test_storeys_are_clamped_against_a_negative_or_zero_count():
    assert gross_area_sqft("500_1500_sqft", 0) == 1000.0
    assert gross_area_sqft("500_1500_sqft", -3) == 1000.0


def test_the_thresholds_can_be_overridden():
    assert size_class("500_1500_sqft", 1, thresholds=(500.0, 900.0)) == "large"


# --- the stage, and the one thing that changes how it is read --------------------


def test_the_slab_is_envelope_on_masonry_and_structure_on_a_frame():
    """The single fact `structural_system` is carried for.

    It is the only divergence between the four tables now. `walls_masonry` was
    the other one -- structure under masonry, envelope under a frame -- and the
    rung no longer exists: raising load-bearing walls IS `structural_frame`, and
    infill between standing frames is not a rung at all.
    """
    assert slot_for_rung("slab_cast", "load_bearing_masonry") == "envelope"
    assert slot_for_rung("slab_cast", "steel_frame") == "envelope"
    assert slot_for_rung("slab_cast", "rcc_frame") == "structure"


def test_every_other_rung_reads_the_same_under_every_system():
    """Only the slab may diverge. A second divergence is a decision, not a typo,
    and it has to be made in `SLOT_RUNGS` deliberately rather than appear."""
    for rung in LADDER:
        if rung == "slab_cast":
            continue
        answers = {
            slot_for_rung(rung, system)
            for system in ("load_bearing_masonry", "rcc_frame", "steel_frame", "indeterminate")
        }
        assert len(answers) == 1, f"{rung} reads differently per system: {answers}"


def test_the_plinth_is_substructure_everywhere():
    """The rung added with the current ladder. Below the floor under any system."""
    for system in ("load_bearing_masonry", "rcc_frame", "steel_frame", "indeterminate"):
        assert slot_for_rung("plinth", system) == "substructure"


def test_an_unread_system_falls_back_to_the_ladders_own_order():
    """What every image ingested before these fields existed will use, so it
    must assert nothing about what the walls are doing."""
    generic = [slot_for_rung(rung, "indeterminate") for rung in LADDER]
    assert generic == [SLOTS[i] for i in (0, 0, 0, 1, 2, 3, 3)]
    positions = [slot_index(slot) for slot in generic]
    assert positions == sorted(positions), "the fallback must not reorder the ladder"


@pytest.mark.parametrize("system", ["", None, "reinforced_mud", "RCC_FRAME "])
def test_an_unknown_system_does_not_raise(system):
    assert slot_for_rung("structural_frame", system) in SLOTS


def test_the_system_is_read_case_and_space_insensitively():
    assert slot_for_rung("  SLAB_CAST ", "  RCC_Frame ") == "structure"


@pytest.mark.parametrize("rung", ["renovation", "indeterminate", None, "", "nonsense"])
def test_a_rung_with_no_position_gets_no_stage(rung):
    """`stage_model`'s refusal, inherited: a repainted house is not 75% built."""
    assert slot_for_rung(rung, "rcc_frame") is None


# --- position among the four ------------------------------------------------------


def test_a_position_names_what_is_left_to_do():
    """What the completion estimate covers, so it is stated rather than inferred."""
    position = slot_position("structure", "rcc_frame")
    assert position.index == 1
    assert position.count == 4
    assert position.next == "envelope"
    assert position.remaining == ("envelope", "finishing")


def test_the_last_stage_has_nothing_after_it():
    position = slot_position("finishing", "rcc_frame")
    assert position.next is None
    assert position.remaining == ()
    assert position.fraction == 1.0
    assert "last stage" in position.note


def test_no_stage_read_reports_no_position():
    position = slot_position(None)
    assert position.slot is None
    assert position.index is None
    assert position.fraction is None
    assert "No stage" in position.note


def test_an_off_enum_stage_reports_no_position():
    assert slot_position("roofing").index is None


def test_works_are_stated_for_every_stage_of_every_system():
    """`works` is what lets a field officer check a reading. It cannot be blank."""
    for system in STRUCTURAL_SYSTEMS:
        for slot in SLOTS:
            assert works_for(slot, system), f"{system}:{slot} has no description"


def test_later_slot_picks_the_further_one_and_ignores_nothings():
    assert later_slot("structure", "finishing") == "finishing"
    assert later_slot("finishing", "structure") == "finishing"
    assert later_slot(None, "structure") == "structure"
    assert later_slot("structure", None) == "structure"
    assert later_slot(None, None) is None


def test_next_and_remaining_agree_with_each_other():
    for slot in SLOTS:
        rest = remaining_slots(slot)
        assert next_slot(slot) == (rest[0] if rest else None)


def test_is_slot_rejects_a_rung():
    assert is_slot("structure") is True
    assert is_slot("slab_cast") is False


# --- consolidating several photographs ---------------------------------------------


def _reading(weight=1.0, **fields):
    base = {
        "footprint_band": "500_1500_sqft",
        "storeys_planned": None,
        "structural_system": "rcc_frame",
        "weight": weight,
    }
    base.update(fields)
    return base


def test_nothing_to_read_leaves_the_size_unknown_and_says_so():
    scope = consolidate_scope([])
    assert scope.size == "indeterminate"
    assert scope.known is False
    assert scope.images_counted == 0
    assert "unread" in scope.message


def test_zero_weight_readings_do_not_vote():
    scope = consolidate_scope([_reading(weight=0.0)])
    assert scope.images_counted == 0
    assert scope.known is False


def test_indeterminate_never_outvotes_a_committed_footprint():
    """A close-up that could not judge the footprint is one photograph
    abstaining, not evidence that the building has no size."""
    readings = [
        _reading(footprint_band="indeterminate"),
        _reading(footprint_band="indeterminate"),
        _reading(footprint_band="1500_4000_sqft"),
    ]
    scope = consolidate_scope(readings)
    assert scope.footprint_band == "1500_4000_sqft"
    assert scope.votes["footprint_band"]["indeterminate"] == 2.0
    assert scope.footprint_agreement == pytest.approx(1 / 3)


def test_the_size_is_unknown_only_when_no_photograph_could_judge_it():
    scope = consolidate_scope([_reading(footprint_band="indeterminate")])
    assert scope.size == "indeterminate"
    assert scope.known is False


def test_storeys_take_the_maximum_rather_than_a_vote():
    """A close-up sees two floors of a four-floor building and is not wrong."""
    readings = [
        _reading(storeys_planned=2),
        _reading(storeys_planned=2),
        _reading(storeys_planned=4),
    ]
    assert consolidate_scope(readings).storeys_planned == 4


def test_the_heavier_photograph_carries_the_footprint():
    readings = [
        _reading(weight=0.2, footprint_band="under_500_sqft"),
        _reading(weight=1.0, footprint_band="over_4000_sqft"),
    ]
    assert consolidate_scope(readings).footprint_band == "over_4000_sqft"


def test_a_weak_footprint_agreement_is_called_out_in_the_message():
    """The size is the shaky half of this reading and the message must say so."""
    readings = [
        _reading(footprint_band="under_500_sqft"),
        _reading(footprint_band="1500_4000_sqft"),
        _reading(footprint_band="over_4000_sqft"),
    ]
    scope = consolidate_scope(readings)
    assert scope.footprint_agreement < 0.5
    assert "weak" in scope.message


def test_the_scope_dict_is_json_shaped():
    scope = consolidate_scope([_reading(storeys_planned=2)])
    body = scope.to_dict()
    assert body["size"] == "medium"
    assert body["gross_area_sqft"] == 2000.0
    assert body["known"] is True
    assert isinstance(body["votes"]["footprint_band"], dict)
    assert "project_type" not in body


def test_a_default_scope_is_usable_without_any_readings():
    """`SiteCluster` defaults one, and it must not explode on a response."""
    scope = Scope()
    assert scope.known is False
    assert scope.to_dict()["size"] == "indeterminate"
    assert scope.structural_system == "indeterminate"
