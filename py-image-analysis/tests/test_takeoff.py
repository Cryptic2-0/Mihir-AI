"""The take-off: the questionnaire, the arithmetic and the refusals.

The arithmetic is the point of these tests. Every quantity this service reports
is a multiplication somebody may have to defend to a contractor, so the tests
check the numbers against hand-worked values rather than against themselves --
1200 sq ft is 111.48 m2 because 40 ft is 12.192 m, not because the code said so.

The refusal tests matter as much. A photograph, an illegible scan and an
undimensioned plan must all come back `estimable: false`, because the failure
this endpoint exists to avoid is a confident table of numbers resting on
nothing.
"""
import math

import pytest

from app.core.image_fields import coerce_with, enum, number, objects, schema_for, text, validate_against
from app.core.takeoff import (
    SQFT_PER_SQM,
    compute_areas,
    render_report,
    take_off,
    to_metres,
)
from app.core.takeoff_model import PROMPT, RESPONSE_SCHEMA, TAKEOFF_FIELDS, coerce, is_estimable, validate
from app.core.takeoff_rates import INDICATIVE, MIX_RATIOS, STANDARD, RateBook


# --- fixtures ------------------------------------------------------------------


def _room(name, length, width, units="feet", source="dimension_string", area=None, area_units=None):
    return {"name": name, "length": length, "width": width, "units": units,
            "area_stated": area, "area_units": area_units, "source": source}


def _reading(**overrides):
    """A dimensioned two-storey plan in feet, 40 x 30."""
    base = {
        "is_drawing": True, "drawing_type": "floor_plan", "drawing_confidence": "high",
        "legibility": "legible", "unclear_regions": [], "title_block_text": "GROUND FLOOR PLAN",
        "units_primary": "feet", "scale_stated": True, "scale_text": "1:100",
        "dimension_strings_present": True, "north_point_present": True,
        "overall_length": 40.0, "overall_width": 30.0, "overall_source": "dimension_string",
        "builtup_area_stated": None, "builtup_area_units": None,
        "storeys": 2, "floor_height": 10.0,
        "wall_thickness_external": 230.0, "wall_thickness_internal": 115.0,
        "rooms": [
            _room("LIVING", 15.0, 12.0),
            _room("BEDROOM 1", 12.0, 10.0),
            _room("KITCHEN", 10.0, 8.0),
            _room("TOILET 1", 7.0, 5.0),
        ],
        "openings": [
            {"kind": "door", "mark": "D1", "quantity": 4, "width": 3.0, "height": 7.0,
             "units": "feet", "source": "dimension_string"},
            {"kind": "window", "mark": "W1", "quantity": 5, "width": 4.0, "height": 4.0,
             "units": "feet", "source": "dimension_string"},
        ],
        "columns_shown": True, "column_count": 12, "column_size_text": "230x300",
        "beams_shown": True, "beam_size_text": "230x450",
        "slab_thickness_stated": 125.0, "foundation_shown": True,
        "foundation_type": "isolated_footing", "foundation_depth": 5.0,
        "staircase_shown": True, "reinforcement_schedule_present": False,
        "concrete_grade_stated": "M20", "steel_grade_stated": "Fe500",
        "notes": [], "summary": "Ground floor plan of a two-storey residence.",
    }
    base.update(overrides)
    return coerce(base)


@pytest.fixture
def rates():
    return RateBook("")


def _row(result, item):
    return next(row for row in result.quantities if row.item == item)


# --- the nested-object field kind ----------------------------------------------


def test_objects_kind_nests_a_schema_rather_than_flattening_it():
    spec = [objects("rooms", [text("name", max_len=10), number("length", null=True)], max_items=3)]
    node = schema_for(spec)["properties"]["rooms"]
    assert node["type"] == "ARRAY"
    assert node["items"]["type"] == "OBJECT"
    # The bound is what stops a repetition loop inside an array of objects, and
    # every repeat is schema-legal without it.
    assert node["maxItems"] == 3
    assert node["items"]["required"] == ["name", "length"]


def test_objects_kind_coerces_and_caps_its_entries():
    spec = [objects("rooms", [text("name", max_len=4), number("length", low=0, high=10, null=True)],
                    max_items=2)]
    out = coerce_with(spec, {"rooms": [
        {"name": "LIVINGROOM", "length": 99},
        {"name": "BED", "length": "3.5"},
        {"name": "DROPPED", "length": 1},
        "not an object",
    ]})
    assert len(out["rooms"]) == 2                 # capped
    assert out["rooms"][0]["name"] == "LIVI"      # max_len applied inside
    assert out["rooms"][0]["length"] == 10        # clamped inside
    assert out["rooms"][1]["length"] == 3.5       # string coerced inside


def test_objects_kind_reports_which_entry_was_wrong():
    spec = [objects("rooms", [enum("units", ["feet", "metres"], null=False)])]
    problems = validate_against(spec, {"rooms": [{"units": "feet"}, {"units": "cubits"}]})
    assert problems == ["rooms[1].units: off-enum 'cubits'"]


def test_the_questionnaire_still_builds_and_the_prompt_lists_the_nested_fields():
    assert len(RESPONSE_SCHEMA["properties"]) == len(TAKEOFF_FIELDS)
    assert RESPONSE_SCHEMA["propertyOrdering"] == TAKEOFF_FIELDS
    # The room sub-fields have to reach the prompt, or the model is asked for a
    # shape the schema demands and the instructions never describe.
    assert "dimension_string" in PROMPT
    assert "    - name:" in PROMPT


# --- unit conversion ------------------------------------------------------------


@pytest.mark.parametrize("value,units,expected", [
    (10.0, "feet", 3.048),
    (10.0, "metres", 10.0),
    (3000.0, "millimetres", 3.0),
    (12.0, "inches", 0.3048),
])
def test_lengths_convert_to_metres(value, units, expected):
    assert to_metres(value, units) == pytest.approx(expected, abs=1e-6)


def test_an_unmarked_unit_is_not_a_length():
    """A number nobody wrote a unit against is a digit, not a dimension.

    Returning None here is what stops a 12-metre room being filed as 12 feet,
    which is the error a take-off cannot recover from.
    """
    assert to_metres(12.0, "unmarked") is None
    assert to_metres(12.0, None) is None
    assert to_metres(None, "feet") is None


# --- areas ----------------------------------------------------------------------


def test_builtup_area_comes_off_the_overall_dimensions(rates):
    areas = compute_areas(_reading(), rates)
    # 40 ft x 30 ft = 12.192 m x 9.144 m = 111.484 m2 = 1200 sq ft exactly.
    assert areas.builtup_m2 == pytest.approx(111.4836, abs=1e-3)
    assert areas.builtup_sqft == pytest.approx(1200.0, abs=0.1)
    assert areas.builtup_measured is True
    assert areas.total_builtup_m2 == pytest.approx(222.967, abs=1e-2)


def test_a_stated_area_beats_the_overall_dimensions(rates):
    areas = compute_areas(
        _reading(builtup_area_stated=1500.0, builtup_area_units="sqft"), rates
    )
    assert areas.builtup_sqft == pytest.approx(1500.0, abs=0.1)
    assert "stated on the drawing" in areas.builtup_basis


def test_rooms_without_dimensions_are_carried_but_not_counted(rates):
    reading = _reading(rooms=[
        _room("LIVING", 15.0, 12.0),
        _room("STORE", None, None, units="unmarked", source="dimension_string"),
    ])
    areas = compute_areas(reading, rates)
    assert len(areas.rooms) == 2
    store = next(room for room in areas.rooms if room.name == "STORE")
    assert store.area_m2 is None
    assert store.measured is False
    # The carpet area is the rooms that could be measured, and only those.
    assert areas.carpet_m2 == pytest.approx(15 * 12 / SQFT_PER_SQM, abs=1e-3)


def test_a_room_dimensioned_in_unmarked_units_says_so_rather_than_guessing(rates):
    areas = compute_areas(
        _reading(rooms=[_room("HALL", 15.0, 12.0, units="unmarked")]), rates
    )
    assert areas.rooms[0].area_m2 is None
    assert any("unitless" in note for note in areas.notes)


def test_a_stated_room_area_is_used_when_the_sides_are_not_given(rates):
    areas = compute_areas(_reading(rooms=[
        _room("HALL", None, None, source="stated_area", area=200.0, area_units="sqft"),
    ]), rates)
    assert areas.rooms[0].area_m2 == pytest.approx(200 / SQFT_PER_SQM, abs=1e-3)
    assert areas.rooms[0].measured is True


def test_rooms_exceeding_the_builtup_area_are_reported_not_reconciled_away(rates):
    """Two readings of one building disagreeing is a finding, not a rounding."""
    areas = compute_areas(_reading(rooms=[_room("HALL", 50.0, 40.0)]), rates)
    assert areas.reconciliation is not None
    assert "more than the built-up area" in areas.reconciliation


def test_an_ordinary_carpet_ratio_reconciles_quietly(rates):
    # 252 + 168 + 156 + 120 + 144 = 840 sq ft, exactly 70% of 1200.
    areas = compute_areas(_reading(rooms=[
        _room("LIVING", 18.0, 14.0), _room("BEDROOM 1", 14.0, 12.0),
        _room("BEDROOM 2", 13.0, 12.0), _room("KITCHEN", 12.0, 10.0),
        _room("BEDROOM 3", 12.0, 12.0),
    ]), rates)
    assert "The two readings agree" in areas.reconciliation


def test_a_carpet_ratio_below_the_usual_band_is_not_called_ordinary(rates):
    """The message has to match the number it is describing.

    58% is not the 65-75% carpet ratio, and a reconciliation that says it is
    would talk a reviewer out of checking a plan whose rooms genuinely do not
    add up.
    """
    areas = compute_areas(_reading(rooms=[
        _room("LIVING", 18.0, 14.0), _room("BEDROOM 1", 14.0, 12.0),
        _room("BEDROOM 2", 13.0, 12.0), _room("KITCHEN", 12.0, 10.0),
    ]), rates)
    assert "below the usual 65-75%" in areas.reconciliation
    assert "The two readings agree" not in areas.reconciliation


def test_a_missing_storey_count_falls_to_one_and_says_so(rates):
    areas = compute_areas(_reading(storeys=None), rates)
    assert areas.storeys == 1
    assert areas.storeys_measured is False
    assert any("storey count" in note for note in areas.notes)


def test_a_missing_floor_height_is_assumed_and_flagged(rates):
    areas = compute_areas(_reading(floor_height=None), rates)
    assert areas.floor_height_m == rates["floor_height_m"]
    assert areas.floor_height_measured is False


# --- refusals -------------------------------------------------------------------


def test_a_photograph_is_refused_and_its_dimensions_are_cleared():
    """The rule that matters most, given what actually reaches this service.

    A census of all 2,083 ingested scenes found zero drawings and 905
    construction-site photographs. An image arriving here is far more likely to
    be a building than a plan of one, and a size eyeballed off a photograph
    would flow into a quantity exactly as a transcribed dimension would.
    """
    reading = _reading(is_drawing=False)
    assert reading["overall_length"] is None
    assert reading["rooms"] == []
    assert reading["openings"] == []
    assert reading["drawing_type"] == "not_a_drawing"

    result = take_off(reading)
    assert result.estimable is False
    assert result.quantities == []
    assert "not a construction drawing" in result.refusal


def test_an_illegible_drawing_is_refused():
    result = take_off(_reading(legibility="illegible"))
    assert result.estimable is False
    assert "could not be read" in result.refusal


def test_a_plan_with_no_dimensions_anywhere_is_refused():
    result = take_off(_reading(
        overall_length=None, overall_width=None, builtup_area_stated=None,
        dimension_strings_present=False,
        rooms=[_room("HALL", None, None, units="unmarked", source="not_measurable")],
    ))
    assert result.estimable is False
    assert "no dimension" in result.refusal
    assert result.totals() == {} or result.to_dict()["totals"] == {}


def test_is_estimable_needs_something_to_multiply():
    assert is_estimable(_reading()) is True
    assert is_estimable(_reading(is_drawing=False)) is False
    assert is_estimable(_reading(
        overall_length=None, overall_width=None, rooms=[],
    )) is False


# --- quantities: the arithmetic, checked by hand --------------------------------


def test_slab_volume_is_area_times_the_stated_thickness(rates):
    result = take_off(_reading(), rates)
    row = _row(result, "RCC slab concrete")
    # 222.967 m2 over two floors x 0.125 m.
    assert row.quantity == pytest.approx(222.967 * 0.125, abs=0.05)
    assert row.confidence == "high"          # measured area, stated thickness
    assert "125" in row.method


def test_an_assumed_slab_thickness_drops_the_confidence(rates):
    result = take_off(_reading(slab_thickness_stated=None), rates)
    row = _row(result, "RCC slab concrete")
    assert row.quantity == pytest.approx(222.967 * rates["slab_thickness_mm"] / 1000, abs=0.05)
    assert row.confidence == "medium"
    assert "assumed" in row.basis


def test_bricks_follow_from_the_brick_size_and_the_joint(rates):
    """500 modular bricks per cubic metre, derived rather than asserted."""
    result = take_off(_reading(), rates)
    masonry = _row(result, "Brick masonry")
    bricks = _row(result, "Bricks")
    assert bricks.quantity == pytest.approx(masonry.quantity * 500.0, rel=1e-6)


def test_steel_is_reported_per_member_and_never_as_a_measurement(rates):
    result = take_off(_reading(), rates)
    slab_concrete = _row(result, "RCC slab concrete").quantity
    slab_steel = _row(result, "Reinforcement steel -- slab")
    assert slab_steel.quantity == pytest.approx(slab_concrete * rates["steel_kg_per_m3_slab"])
    # The softest number in the estimate, and it has to say so on its own row.
    assert slab_steel.confidence == "low"
    assert "NOT a bar bending schedule" in slab_steel.basis
    members = {row.item for row in result.quantities if row.group == "steel"}
    assert members == {
        "Reinforcement steel -- slab", "Reinforcement steel -- beam",
        "Reinforcement steel -- column", "Reinforcement steel -- footing",
    }


def test_pcc_is_costed_as_lean_concrete_not_the_structural_grade(rates):
    """M20 under the floors would overstate the cement on the largest poor pour."""
    result = take_off(_reading(), rates)
    cement = _row(result, "Cement")
    assert "M10" in cement.basis
    assert "1:3:6" in cement.basis
    assert "1:1.5:3 (M20)" in cement.basis


def test_cement_follows_the_stated_grade(rates):
    lean = _row(take_off(_reading(concrete_grade_stated="M15"), rates), "Cement")
    rich = _row(take_off(_reading(concrete_grade_stated="M25"), rates), "Cement")
    assert rich.quantity > lean.quantity
    assert "M15" in lean.basis and "M25" in rich.basis


def test_an_unstated_grade_falls_back_to_m20_and_names_the_fallback(rates):
    grade, parts, basis = rates.mix(None)
    assert grade == "M20"
    assert parts == MIX_RATIOS["M20"]
    assert "no grade stated" in basis
    unknown = rates.mix("M-super")
    assert unknown[0] == "M20"
    assert "not recognised" in unknown[2]


def test_openings_are_deducted_from_the_masonry(rates):
    with_openings = _row(take_off(_reading(), rates), "Brick masonry").quantity
    without = _row(take_off(_reading(openings=[]), rates), "Brick masonry").quantity
    assert with_openings < without


def test_doors_are_counted_off_the_schedule_when_there_is_one(rates):
    result = take_off(_reading(), rates)
    doors = _row(result, "Doors")
    assert doors.quantity == 4
    assert doors.confidence == "high"
    assert doors.wastage_pct == 0        # nobody orders 4.2 doors
    assert _row(result, "Windows").quantity == 5


def test_doors_without_a_schedule_are_derived_and_marked_low(rates):
    result = take_off(_reading(openings=[]), rates)
    doors = _row(result, "Doors")
    assert doors.quantity == 4           # one per room
    assert doors.confidence == "low"
    assert "assumed one door per space" in doors.basis


def test_wet_rooms_are_found_by_name_and_drive_the_tiling_and_plumbing(rates):
    result = take_off(_reading(), rates)
    assert _row(result, "Wall tiling (dado)").quantity > 0
    assert _row(result, "Plumbing points").quantity > 0

    dry = take_off(_reading(rooms=[_room("LIVING", 15.0, 12.0)]), rates)
    assert not any(row.item == "Wall tiling (dado)" for row in dry.quantities)
    assert not any(row.item == "Plumbing points" for row in dry.quantities)


def test_an_area_does_not_grow_by_a_wastage_allowance(rates):
    """The tiles carry the cutting allowance; the floor they cover does not."""
    result = take_off(_reading(), rates)
    area = _row(result, "Floor area")
    tiles = _row(result, "Floor tiles")
    assert area.wastage_pct == 0
    assert area.final_quantity == pytest.approx(area.quantity)
    assert tiles.wastage_pct == rates["wastage_tiles"]
    assert tiles.final_quantity > tiles.quantity
    assert _row(result, "Paint area").wastage_pct == 0


def test_wastage_is_applied_to_the_materials(rates):
    result = take_off(_reading(), rates)
    for item, key in (("Cement", "wastage_cement"), ("Bricks", "wastage_bricks"),
                      ("Sand", "wastage_sand")):
        row = _row(result, item)
        assert row.wastage_pct == rates[key]
        assert row.final_quantity == pytest.approx(row.quantity * (1 + rates[key] / 100))


def test_the_weight_rows_are_the_same_material_restated(rates):
    """They must not read as an extra delivery, so the basis says which."""
    result = take_off(_reading(), rates)
    bags = _row(result, "Cement")
    kilos = _row(result, "Cement (weight)")
    assert kilos.quantity == pytest.approx(bags.quantity * rates["cement_bag_kg"])
    assert "not an additional quantity" in kilos.basis


def test_a_grossed_up_builtup_area_costs_every_quantity_a_band(rates):
    """Geometry governs: no constant can make a derived area a measured one."""
    derived = take_off(_reading(
        overall_length=None, overall_width=None, builtup_area_stated=None,
    ), rates)
    assert derived.estimable is True
    assert derived.areas.builtup_measured is False
    assert _row(derived, "RCC slab concrete").confidence == "medium"
    assert not derived.by_confidence()["high"]


# --- totals and confidence ------------------------------------------------------


def test_totals_are_summed_from_the_rows(rates):
    result = take_off(_reading(), rates)
    totals = result.totals()
    concrete = sum(row.final_quantity for row in result.quantities if row.group == "concrete")
    assert totals["concrete_m3"] == pytest.approx(concrete, abs=0.01)
    assert totals["steel_tonnes"] == pytest.approx(totals["steel_kg"] / 1000, abs=0.001)
    assert totals["bricks_nos"] > 0
    assert totals["cement_bags"] > 0


def test_the_estimate_lands_in_the_range_a_surveyor_would_expect(rates):
    """A guard on the whole chain, in the units the trade actually argues in.

    Not a test of any one formula -- a test that the formulas together do not
    produce something absurd. 2,400 sq ft of two-storey residential work is
    roughly 0.25-0.45 bags of cement and 2-4.5 kg of steel per square foot, and
    an estimate outside that has a broken multiplication in it somewhere.
    """
    result = take_off(_reading(), rates)
    totals = result.totals()
    sqft = result.areas.total_builtup_m2 * SQFT_PER_SQM
    assert sqft == pytest.approx(2400.0, abs=1.0)

    assert 0.25 <= totals["cement_bags"] / sqft <= 0.45
    assert 2.0 <= totals["steel_kg"] / sqft <= 4.5
    # RCC, excluding the lean bed, per m2 of floor.
    rcc = totals["concrete_m3"] - _row(result, "PCC (lean concrete) bed").final_quantity
    assert 0.20 <= rcc / result.areas.total_builtup_m2 <= 0.40


def test_confidence_bands_partition_the_quantities(rates):
    result = take_off(_reading(), rates)
    bands = result.by_confidence()
    assert sum(len(names) for names in bands.values()) == len(result.quantities)
    # The services allowances have no drawing behind them and must never climb.
    assert "Electrical conduit" in bands["low"]
    assert "Plumbing pipe" in bands["low"]


# --- the rate book ---------------------------------------------------------------


def test_every_rate_names_its_source(rates):
    for entry in rates.table():
        assert entry["basis"], f"{entry['key']} has no basis"
        assert entry["weight"] in ("standard", "convention", "indicative")


def test_the_steel_ratios_are_marked_indicative_not_standard(rates):
    """The one group that must never claim more than it is."""
    for member in ("slab", "beam", "column", "footing"):
        assert rates.rate(f"steel_kg_per_m3_{member}").weight == INDICATIVE
    assert rates.rate("cement_bag_kg").weight == STANDARD


def test_an_override_is_applied_and_records_the_default_it_replaced():
    book = RateBook('{"slab_thickness_mm": 150}')
    assert book["slab_thickness_mm"] == 150.0
    assert book.problems == []
    assert "default 125" in book.rate("slab_thickness_mm").basis
    assert book.table()[0]["key"] < book.table()[-1]["key"]   # sorted


def test_a_misspelt_rate_is_reported_rather_than_silently_ignored():
    book = RateBook('{"slab_thicknes_mm": 150}')
    assert book["slab_thickness_mm"] == 125.0
    assert any("not a known rate" in problem for problem in book.problems)


def test_bad_rate_values_are_refused_one_by_one():
    book = RateBook('{"slab_thickness_mm": "thick", "wastage_steel": -1, "cement_bag_kg": 25}')
    assert book["slab_thickness_mm"] == 125.0
    assert book["wastage_steel"] == 3.0
    assert book["cement_bag_kg"] == 25.0          # the valid one still lands
    assert len(book.problems) == 2


def test_malformed_rate_json_does_not_take_the_defaults_down():
    book = RateBook("{not json")
    assert book["cement_bag_kg"] == 50.0
    assert any("not valid JSON" in problem for problem in book.problems)


def test_an_unknown_material_falls_back_to_the_default_allowance(rates):
    assert rates.wastage("no_such_material").value == rates["wastage_default"]


# --- the report ------------------------------------------------------------------


def test_the_report_carries_all_eight_sections(rates):
    body = render_report(take_off(_reading(), rates), rates)
    for heading in ("A. Drawing Interpretation", "B. Dimensions Extracted",
                    "C. Area Calculation", "D. Construction Assumptions",
                    "E. Quantity Calculations", "F. Material Quantity Summary",
                    "G. Confidence/Accuracy Assessment",
                    "H. Missing Information Required"):
        assert heading in body


def test_the_report_never_claims_to_be_a_boq(rates):
    body = render_report(take_off(_reading(), rates), rates)
    assert "not a construction-ready bill of quantities" in body
    assert "bar bending schedules" in body


def test_a_refused_reading_still_reports_what_is_missing(rates):
    body = render_report(take_off(_reading(is_drawing=False), rates), rates)
    assert "No estimate produced" in body
    assert "H. Missing Information Required" in body
    # And no table of numbers standing on nothing.
    assert "F. Material Quantity Summary" not in body


def test_a_dimension_absent_from_the_sheet_is_printed_as_absent(rates):
    body = render_report(take_off(_reading(slab_thickness_stated=None), rates), rates)
    assert "| Slab thickness | *not on the drawing* |" in body


def test_the_report_and_the_json_come_off_one_object(rates):
    result = take_off(_reading(), rates)
    body = render_report(result, rates)
    payload = result.to_dict()
    # Every quantity in the JSON has a line in the report, by name.
    for row in payload["quantities"]:
        assert row["item"] in body


def test_to_dict_is_serialisable_and_keeps_the_reading(rates):
    payload = take_off(_reading(), rates).to_dict()
    assert payload["estimable"] is True
    assert payload["reading"]["drawing_type"] == "floor_plan"
    assert payload["areas"]["builtup_sqft"] == pytest.approx(1200.0, abs=0.1)
    assert payload["missing_for_boq"]
    assert all(math.isfinite(row["quantity"]) for row in payload["quantities"])


# --- coercion rules --------------------------------------------------------------


def test_a_room_claiming_a_dimension_string_with_no_dimension_is_corrected():
    reading = coerce({
        "is_drawing": True, "rooms": [
            {"name": "HALL", "length": None, "width": None, "units": "feet",
             "area_stated": None, "area_units": None, "source": "dimension_string"},
        ],
    })
    assert reading["rooms"][0]["source"] == "not_measurable"


def test_a_room_with_only_a_stated_area_is_relabelled_stated_area():
    reading = coerce({
        "is_drawing": True, "rooms": [
            {"name": "HALL", "length": None, "width": None, "units": "feet",
             "area_stated": 120.0, "area_units": "sqft", "source": "dimension_string"},
        ],
    })
    assert reading["rooms"][0]["source"] == "stated_area"


def test_area_units_are_dropped_when_there_is_no_area():
    assert coerce({"is_drawing": True, "builtup_area_stated": None,
                   "builtup_area_units": "sqft"})["builtup_area_units"] is None


def test_a_foundation_that_is_not_shown_carries_no_type_or_depth():
    reading = coerce({"is_drawing": True, "foundation_shown": False,
                      "foundation_type": "raft", "foundation_depth": 5.0})
    assert reading["foundation_type"] is None
    assert reading["foundation_depth"] is None


def test_the_questionnaire_validates_a_well_formed_answer():
    assert validate(_reading()) == []


# --- the endpoint ----------------------------------------------------------------


def _enable(monkeypatch):
    """Turn the route on without giving it anything real to call."""
    from app.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "takeoff_enabled", True, raising=False)
    monkeypatch.setattr(settings, "takeoff_max_cost", 0.0, raising=False)


def _stub_reading(monkeypatch, fields):
    from app.core.takeoff_client import DrawingReading

    async def fake_read(data, mime_type="image/jpeg"):
        return DrawingReading(fields=fields, model="stub-model")

    monkeypatch.setattr("app.api.v1.endpoints.takeoff.read_drawing", fake_read)


def test_the_route_is_off_by_default(client):
    """Off unless somebody turns it on: no drawing has ever reached ingestion."""
    from tests.conftest import make_image

    response = client.post(
        "/api/v1/takeoff", files={"file": ("plan.png", make_image(), "image/png")}
    )
    assert response.status_code == 503
    assert "TAKEOFF_ENABLED" in response.json()["detail"]


def test_the_rates_are_readable_without_spending_anything(client):
    response = client.get("/api/v1/takeoff/rates")
    assert response.status_code == 200
    body = response.json()
    assert body["problems"] == []
    assert body["configured"] is False
    assert {"cement_bag_kg", "steel_kg_per_m3_slab"} <= {r["key"] for r in body["rates"]}
    assert body["mixes"]["M20"] == [1.0, 1.5, 3.0]


def test_a_drawing_returns_an_estimate_and_a_report(client, monkeypatch):
    from tests.conftest import make_image

    _enable(monkeypatch)
    _stub_reading(monkeypatch, _reading())
    response = client.post(
        "/api/v1/takeoff", files={"file": ("plan.png", make_image(), "image/png")}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["estimable"] is True
    assert body["refusal"] is None
    assert body["model"] == "stub-model"
    assert body["areas"]["builtup_sqft"] == pytest.approx(1200.0, abs=0.1)
    assert body["totals"]["cement_bags"] > 0
    assert "F. Material Quantity Summary" in body["report_markdown"]
    assert body["not_a_boq"].startswith("This is a preliminary estimate")
    assert body["missing_for_boq"]


def test_the_report_can_be_left_out(client, monkeypatch):
    from tests.conftest import make_image

    _enable(monkeypatch)
    _stub_reading(monkeypatch, _reading())
    response = client.post(
        "/api/v1/takeoff?report=false",
        files={"file": ("plan.png", make_image(), "image/png")},
    )
    assert response.json()["report_markdown"] is None


def test_a_photograph_posted_here_is_refused_with_no_quantities(client, monkeypatch):
    from tests.conftest import make_image

    _enable(monkeypatch)
    _stub_reading(monkeypatch, _reading(is_drawing=False))
    response = client.post(
        "/api/v1/takeoff", files={"file": ("site.png", make_image(), "image/png")}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["estimable"] is False
    assert body["quantities"] == []
    assert body["totals"] == {}
    assert "not a construction drawing" in body["refusal"]
    # The disclaimer is on every response, including the ones that refused.
    assert body["not_a_boq"]


def test_a_cost_ceiling_refuses_before_the_call_is_made(client, monkeypatch):
    from tests.conftest import make_image

    _enable(monkeypatch)

    async def never(*args, **kwargs):
        raise AssertionError("the model was called despite the ceiling")

    monkeypatch.setattr("app.api.v1.endpoints.takeoff.read_drawing", never)
    response = client.post(
        "/api/v1/takeoff?max_cost=0.0001",
        files={"file": ("plan.png", make_image(), "image/png")},
    )
    assert response.status_code == 402
    assert "ceiling" in response.json()["detail"]


def test_a_file_that_is_not_an_image_is_rejected_before_anything_is_spent(client, monkeypatch):
    _enable(monkeypatch)

    async def never(*args, **kwargs):
        raise AssertionError("the model was called on a non-image")

    monkeypatch.setattr("app.api.v1.endpoints.takeoff.read_drawing", never)
    response = client.post(
        "/api/v1/takeoff", files={"file": ("plan.pdf", b"%PDF-1.4 not an image", "image/png")}
    )
    assert response.status_code == 400


def test_a_model_failure_becomes_a_502(client, monkeypatch):
    from tests.conftest import make_image
    from app.core.gemini_client import GeminiAPIError

    _enable(monkeypatch)

    async def boom(*args, **kwargs):
        raise GeminiAPIError("Gemini API returned 503 for model 'x'", status_code=503)

    monkeypatch.setattr("app.api.v1.endpoints.takeoff.read_drawing", boom)
    response = client.post(
        "/api/v1/takeoff", files={"file": ("plan.png", make_image(), "image/png")}
    )
    assert response.status_code == 502
