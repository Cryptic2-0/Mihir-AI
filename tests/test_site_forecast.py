"""The four-stage site reading, and the forecast built on it.

Two things are tested here that nothing else can catch. The first is that
mapping-then-voting really does differ from voting-then-mapping, because if it
did not the extra code would be waste. The second is every path by which the
forecast could report a number it has no business reporting -- a refusal with
durations attached, a range that is one number, a completion that lands before
the stage it has to pass through first.
"""
from __future__ import annotations

import pytest

from app.core.forecast_model import PROGRESS_STATUSES, coerce, validate
from app.core.scope_model import Scope
from app.core.site_forecast import (
    Forecast,
    SiteBrief,
    build_brief,
    forecast_key,
    observed_pace,
    unavailable,
)
from app.core.site_progress import (
    SiteCluster,
    StageObservation,
    consolidate,
    consolidate_slots,
    days_in_current_slot,
    observed_slot_days,
    scope_for,
    slot_timeline,
)


def observation(
    identifier: str,
    day: str,
    stage: str,
    *,
    weight: float = 1.0,
    system: str = "rcc_frame",
    band: str = "500_1500_sqft",
    storeys=None,
    **extra,
) -> StageObservation:
    one = StageObservation(
        image_id=identifier,
        source_url=f"https://example.invalid/{identifier}.jpg",
        visit_day=day,
        stage=stage,
        weight=weight,
    )
    one.structural_system = system
    one.footprint_band = band
    one.storeys_planned = storeys
    for name, value in extra.items():
        setattr(one, name, value)
    return one


# --- slot-first voting ---------------------------------------------------------


def test_mapping_then_voting_beats_voting_then_mapping():
    """The measurement quoted in `consolidate_slots`'s docstring.

    Nine photographs of one RCC frame, five reading `structural_frame` and four
    `slab_cast`. Both rungs are the structural work under that scope -- the slab
    is cast with the skeleton it sits on -- so the photographs never disagreed,
    and rung-first reports a 5-4 split anyway.
    """
    observations = [
        observation(f"f{i}", "2026-03-01", "structural_frame", system="rcc_frame")
        for i in range(5)
    ] + [
        observation(f"w{i}", "2026-03-01", "slab_cast", system="rcc_frame")
        for i in range(4)
    ]
    scope = scope_for(observations)

    rung = consolidate(observations, half_life_days=None)
    slot = consolidate_slots(observations, scope, half_life_days=None)

    assert rung.stage == "structural_frame"
    assert rung.confidence == pytest.approx(5 / 9, abs=1e-4)
    assert slot.slot == "structure"
    assert slot.confidence == pytest.approx(1.0)
    assert slot.votes == {"structure": pytest.approx(9.0)}


def test_the_same_photographs_read_differently_under_a_frame():
    """The scope, not the pixels, is what moves the answer.

    The slab is the only rung this is still true of. `slab_cast` was the
    other and the rung is gone: raising load-bearing walls IS `structural_frame`
    on the current ladder, and infill between standing frames is not a rung.
    """
    def build(system):
        obs = [observation(f"a{i}", "2026-03-01", "slab_cast", system=system) for i in range(3)]
        return consolidate_slots(obs, scope_for(obs))

    assert build("load_bearing_masonry").slot == "envelope"
    assert build("rcc_frame").slot == "structure"


def test_a_renovation_photograph_gets_no_stage():
    """The refusal now rides on the recorded stage itself, not on a project
    category: `renovation` is one of the two rungs with no position, so the
    photograph never becomes a counted observation in the first place.
    """
    one = observation("r1", "2026-03-01", "renovation")
    assert one.counted is False
    reading = consolidate_slots([one], scope_for([one]))
    assert reading.slot is None
    assert reading.count == 4


def test_a_stage_with_no_position_leaves_the_reading_empty():
    """Weight without a mappable rung -- the path where votes come back empty."""
    one = observation("i1", "2026-03-01", "slab_cast")
    one.stage = "indeterminate"
    reading = consolidate_slots([one], Scope())
    assert reading.slot is None


def test_no_counted_photograph_gives_no_stage_but_still_says_there_are_four():
    observations = [observation("x", "2026-03-01", "slab_cast", weight=0.0)]
    reading = consolidate_slots(observations, Scope())
    assert reading.slot is None
    assert reading.count == 4
    assert "could vote" in reading.note


def test_recency_decay_lets_the_newer_photograph_win():
    # Load-bearing, so the slab reads `envelope`. Under an RCC frame it reads
    # `structure` -- the slab is cast with the skeleton -- and no rung on the
    # current ladder maps to `envelope` at all. See SLOT_RUNGS.
    observations = [
        observation("old1", "2026-01-01", "slab_cast", system="load_bearing_masonry"),
        observation("old2", "2026-01-01", "slab_cast", system="load_bearing_masonry"),
        observation("new", "2026-06-01", "plaster_finishing", system="load_bearing_masonry"),
    ]
    scope = scope_for(observations)
    assert consolidate_slots(observations, scope, half_life_days=None).slot == "envelope"
    assert consolidate_slots(observations, scope, half_life_days=15).slot == "finishing"


def test_a_tie_goes_to_the_later_slot():
    observations = [
        observation("a", "2026-03-01", "slab_cast"),
        observation("b", "2026-03-01", "plaster_finishing"),
    ]
    scope = scope_for(observations)
    assert consolidate_slots(observations, scope, half_life_days=None).slot == "finishing"


# --- the timeline and the measured pace ----------------------------------------


def _history():
    # Load-bearing throughout, so this history walks substructure -> structure ->
    # envelope. Under an RCC frame the slab is `structure` and the walk would
    # stop there: no rung on the current ladder maps to `envelope` under a frame.
    return [
        observation("a", "2026-04-02", "excavation_foundation", system="load_bearing_masonry"),
        observation("b", "2026-05-18", "structural_frame", system="load_bearing_masonry"),
        observation("c", "2026-07-06", "structural_frame", system="load_bearing_masonry"),
        observation("d", "2026-08-11", "slab_cast", system="load_bearing_masonry"),
    ]


def test_the_slot_timeline_is_monotonic():
    observations = _history()
    points = slot_timeline(observations, scope_for(observations))
    assert [p.day for p in points] == ["2026-04-02", "2026-05-18", "2026-07-06", "2026-08-11"]
    assert [p.reached for p in points] == [
        "substructure", "structure", "structure", "envelope",
    ]


def test_observed_spans_count_only_stages_the_site_was_seen_to_leave():
    """The current stage is still running; its elapsed time is not a duration."""
    observations = _history()
    points = slot_timeline(observations, scope_for(observations))
    spans = observed_slot_days(points)
    assert spans == {"substructure": 46, "structure": 85}
    assert "envelope" not in spans


def test_a_site_photographed_once_has_no_measured_pace():
    observations = [observation("a", "2026-04-02", "slab_cast")]
    points = slot_timeline(observations, scope_for(observations))
    assert observed_slot_days(points) == {}


def test_days_in_current_slot_is_measured_to_the_last_visit():
    observations = _history() + [
        observation("e", "2026-09-20", "slab_cast", system="load_bearing_masonry")
    ]
    points = slot_timeline(observations, scope_for(observations))
    assert days_in_current_slot(points) == 40


# --- the brief -----------------------------------------------------------------


def _cluster():
    observations = _history()
    cluster = SiteCluster(site_id="900-1", dealer_id="900", index=1, details=[])
    cluster.observations = observations
    cluster.reading = consolidate(observations, half_life_days=30)
    cluster.scope = scope_for(observations)
    cluster.slot_reading = consolidate_slots(observations, cluster.scope, half_life_days=30)
    cluster.slot_points = slot_timeline(observations, cluster.scope)
    cluster.days_in_slot = days_in_current_slot(cluster.slot_points)
    cluster.slot_days_observed = observed_slot_days(cluster.slot_points)
    cluster.first_visit, cluster.last_visit, cluster.visits = "2026-04-02", "2026-08-11", 4
    return cluster


def test_the_brief_states_the_size_and_the_stage_as_settled():
    brief = build_brief(_cluster())
    body = brief.render()
    assert "do not revisit" in body
    assert "HOW BIG THE PROJECT IS" in body
    assert "gross built area" in body
    assert "envelope" in body
    assert "next stage          finishing" in body


def test_the_brief_names_every_stage_the_completion_estimate_must_cover():
    """The model is asked for time to FINISH, so what remains cannot be implied."""
    body = build_brief(_cluster()).render()
    assert "STILL TO DO         finishing" in body
    assert "EVERY stage listed under STILL TO DO" in body


def test_the_brief_shouts_when_the_size_could_not_be_read():
    observations = [observation("u", "2026-03-01", "slab_cast", band="indeterminate")]
    cluster = SiteCluster(site_id="900-5", dealer_id="900", index=5, details=[])
    cluster.observations = observations
    cluster.reading = consolidate(observations)
    cluster.scope = scope_for(observations)
    cluster.slot_reading = consolidate_slots(observations, cluster.scope)
    body = build_brief(cluster).render()
    assert "INDETERMINATE" in body
    assert "Do not assume a small project" in body


def test_the_brief_marks_the_measured_spans_as_lower_bounds():
    """The model must not read them as exact, and there must be no dangling note."""
    body = build_brief(_cluster()).render()
    assert "LOWER BOUNDS" in body
    assert "see note" not in body


def test_the_brief_never_supplies_a_date_to_count_from_but_the_last_visit():
    body = build_brief(_cluster()).render()
    assert "last visit          2026-08-11" in body
    assert "not to today" in body


def test_a_site_with_no_stage_is_refused_before_any_call():
    cluster = SiteCluster(site_id="900-2", dealer_id="900", index=2, details=[])
    cluster.scope = Scope()
    assert build_brief(cluster).assessable is False


def test_a_site_of_only_renovation_photographs_is_refused_before_any_call():
    observations = [observation("r", "2026-03-01", "renovation")]
    cluster = SiteCluster(site_id="900-3", dealer_id="900", index=3, details=[])
    cluster.observations = observations
    cluster.reading = consolidate(observations)
    cluster.scope = scope_for(observations)
    cluster.slot_reading = consolidate_slots(observations, cluster.scope)
    assert build_brief(cluster).assessable is False


def test_an_unread_size_is_NOT_a_refusal():
    """A duration for a site of unknown size is a wide range with a stated
    reason, which beats silence. Only a missing STAGE stops the call.
    """
    observations = [observation("u", "2026-03-01", "slab_cast", band="indeterminate")]
    cluster = SiteCluster(site_id="900-4", dealer_id="900", index=4, details=[])
    cluster.observations = observations
    cluster.reading = consolidate(observations)
    cluster.scope = scope_for(observations)
    cluster.slot_reading = consolidate_slots(observations, cluster.scope)
    brief = build_brief(cluster)
    assert cluster.scope.size == "indeterminate"
    assert brief.assessable is True
    assert "Do not assume a small project" in brief.render()


def test_the_key_ignores_things_that_cannot_move_a_duration():
    """A fourth photograph of an unchanged slab must not buy a fresh forecast."""
    cluster = _cluster()
    before = forecast_key(build_brief(cluster))
    cluster.reading.images_counted += 1
    cluster.reading.indicators.formwork_images += 1
    assert forecast_key(build_brief(cluster)) == before


def test_the_key_moves_when_the_stage_moves():
    cluster = _cluster()
    before = forecast_key(build_brief(cluster))
    cluster.slot_reading.slot = "finishing"
    assert forecast_key(build_brief(cluster)) != before


# --- the answer's guard rails ---------------------------------------------------


def _answer(**overrides):
    body = {
        "progress_status": "slow",
        "forecast_confidence": "medium",
        "limiting_factor": "project_size",
        "days_to_completion_low": 90,
        "days_to_completion_high": 150,
        "days_to_next_stage_low": 20,
        "days_to_next_stage_high": 40,
        "expected_days_this_stage": 30,
        "expected_days_remaining_work": 120,
        "evidence_used": ["current_stage", "project_size"],
        "next_stage_works": "Plaster and floors.",
        "completion_note": "Assumes finishing is funded and the monsoon does not stop work.",
        "reason": "Walls have been up since July with no workers in the last two visits.",
    }
    body.update(overrides)
    return body


def test_a_well_formed_answer_survives_untouched():
    out = coerce(_answer())
    assert validate(out) == []
    assert out["days_to_next_stage_low"] == 20
    assert out["days_to_completion_high"] == 150


def test_a_refusal_cannot_carry_durations():
    """The worst available shape: `not_assessable` beside "14 to 21 days"."""
    out = coerce(_answer(progress_status="not_assessable"))
    assert out["days_to_next_stage_low"] is None
    assert out["days_to_next_stage_high"] is None
    assert out["days_to_completion_low"] is None
    assert out["days_to_completion_high"] is None
    # The yardstick survives: what the stage typically takes is still a fact.
    assert out["expected_days_this_stage"] == 30


@pytest.mark.parametrize(
    "missing,low,high",
    [
        ("days_to_next_stage_low", "days_to_next_stage_low", "days_to_next_stage_high"),
        ("days_to_next_stage_high", "days_to_next_stage_low", "days_to_next_stage_high"),
        ("days_to_completion_low", "days_to_completion_low", "days_to_completion_high"),
        ("days_to_completion_high", "days_to_completion_low", "days_to_completion_high"),
    ],
)
def test_half_a_range_is_dropped_entirely(missing, low, high):
    """A low with no high would render as a point estimate."""
    out = coerce(_answer(**{missing: None}))
    assert out[low] is None
    assert out[high] is None


def test_a_reversed_range_is_transposed():
    out = coerce(_answer(days_to_next_stage_low=40, days_to_next_stage_high=20))
    assert (out["days_to_next_stage_low"], out["days_to_next_stage_high"]) == (20, 40)


def test_completion_cannot_land_before_the_next_stage():
    out = coerce(_answer(days_to_completion_low=5, days_to_completion_high=9))
    assert out["days_to_completion_low"] >= out["days_to_next_stage_high"]
    assert out["days_to_completion_high"] >= out["days_to_next_stage_low"]


def test_remaining_work_cannot_be_shorter_than_the_current_stage():
    """Remaining work includes this stage's tail, so it cannot undercut it."""
    out = coerce(_answer(expected_days_this_stage=60, expected_days_remaining_work=20))
    assert out["expected_days_remaining_work"] == 60


def test_a_completion_note_with_no_completion_estimate_is_dropped():
    out = coerce(_answer(progress_status="not_assessable"))
    assert out["days_to_completion_low"] is None
    assert out["completion_note"] is None


def test_an_out_of_enum_status_does_not_survive():
    out = coerce(_answer(progress_status="catastrophic"))
    assert out["progress_status"] in PROGRESS_STATUSES or out["progress_status"] is None


def test_negative_days_are_clamped():
    out = coerce(_answer(days_to_next_stage_low=-10, days_to_next_stage_high=5))
    assert out["days_to_next_stage_low"] >= 0


# --- the arithmetic set against the model ----------------------------------------


def test_no_measured_history_means_no_disagreement_reported():
    brief = SiteBrief(site_id="s", slot_days_observed={})
    assert observed_pace(brief, 30) is None


def test_no_yardstick_means_no_disagreement_reported():
    brief = SiteBrief(site_id="s", slot_days_observed={"structure": 80})
    assert observed_pace(brief, None) is None
    assert observed_pace(brief, 0) is None


def test_a_site_far_slower_than_the_yardstick_is_reported():
    brief = SiteBrief(site_id="s", slot_days_observed={"substructure": 90, "structure": 110})
    note = observed_pace(brief, 30)
    assert note and "more than twice" in note


def test_a_site_far_faster_than_the_yardstick_is_reported():
    """A site building faster than typical is a thing worth noticing too."""
    brief = SiteBrief(site_id="s", slot_days_observed={"structure": 10})
    note = observed_pace(brief, 60)
    assert note and "less than half" in note


def test_agreement_within_a_factor_of_two_is_silent():
    brief = SiteBrief(site_id="s", slot_days_observed={"structure": 40})
    assert observed_pace(brief, 30) is None


# --- the response shape ------------------------------------------------------------


def test_an_unavailable_forecast_carries_its_reason_and_no_numbers():
    forecast = unavailable("900-1", "No stage could be read.")
    body = forecast.to_dict()
    assert body["available"] is False
    assert body["reason_unavailable"] == "No stage could be read."
    assert body["days_to_next_stage"] is None
    assert body["flagged"] is False


def test_durations_render_as_ranges_and_never_as_bare_numbers():
    forecast = Forecast(
        site_id="s", available=True,
        days_to_completion_low=90, days_to_completion_high=150,
    )
    body = forecast.to_dict()
    assert body["days_to_completion"] == {"low": 90, "high": 150}
    assert body["days_to_next_stage"] is None


def test_the_forecast_echoes_the_size_and_stage_it_was_made_against():
    """A duration must never be readable without the two facts behind it."""
    forecast = Forecast(
        site_id="s", available=True, size="large", stage="structure",
        stages_remaining=["envelope", "finishing"],
        days_to_completion_low=200, days_to_completion_high=320,
    )
    body = forecast.to_dict()
    assert body["size"] == "large"
    assert body["stage"] == "structure"
    assert body["stages_remaining"] == ["envelope", "finishing"]


@pytest.mark.parametrize(
    "status,flagged",
    [("on_track", False), ("slow", True), ("stalled", True), ("not_assessable", False)],
)
def test_only_a_real_delay_is_flagged(status, flagged):
    """`not_assessable` is a finding about the evidence, not about the site."""
    assert Forecast(site_id="s", progress_status=status).flagged is flagged


def test_the_basis_disclaimer_is_stated_in_code_not_by_the_model():
    forecast = Forecast(site_id="s")
    assert "not a construction programme" in forecast.basis
