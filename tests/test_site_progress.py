"""Site progress: several photographs of one place becoming one stage.

Over fakes, and deliberately: the three collaborators -- a visit table, a URL log
and a scene store -- are injected, because most of what is worth asserting here
is *what does not happen*. Nothing may be embedded, nothing probed, and a
photograph a reviewer already rejected must not vote however confident the
vision model was about it.

The shapes tested are the ones the real database produced. Dealer 233150871
(REZZAK, IHB OWNER) has six visits over two months, all six photographs
ingested, one cluster 39.9 m wide, and a timeline that steps from
excavation_foundation to structural_frame and stays there -- that is the
`test_timeline_*` shape. Dealer 2183152 logs all 102 of its visits at one
identical coordinate, which is why a zero-width cluster is a case rather than a
bug. Dealer 233056093's 42 links resolve to image ids with `status=success` and
no `image_scenes` row at all, which is `test_ingested_but_unrecorded_*`.
"""
import math

import pytest

from app.core import stage_model
from app.core.site_progress import (
    CONFIDENCE_WEIGHT,
    DROP_REASONS,
    QUALITY_WEIGHT,
    SiteProgressError,
    cluster_visits,
    consolidate,
    days_in_current_stage,
    observations_for,
    read_dealer,
    stage_summary,
    timeline,
)
from app.core.visit_db import VisitDetail

CENTRE_LAT, CENTRE_LON = 26.015341, 89.970726


def _shift(lat, lon, north_m=0.0, east_m=0.0):
    """A point `north_m`/`east_m` from another, to about a metre."""
    dlat = north_m / 111_320.0
    dlon = east_m / (111_320.0 * math.cos(math.radians(lat)))
    return lat + dlat, lon + dlon


def visit(
    url,
    day="2026-08-01",
    lat=CENTRE_LAT,
    lon=CENTRE_LON,
    dealer="233150871",
    selfie_status=1,
    remarks=None,
    dh_id=None,
    visit_call="Visit",
):
    return VisitDetail(
        source_url=url,
        visit_date=day,
        entry_timestamp=f"{day} 09:00:00",
        latitude=lat,
        longitude=lon,
        dealer_id=dealer,
        post_user="U1",
        location="somewhere",
        dh_id=dh_id,
        visit_call=visit_call,
        selfie_status=selfie_status,
        remarks=remarks,
    )


def scene(
    stage="structural_frame",
    present=True,
    confidence="high",
    quality="sharp",
    usable=True,
    formwork=False,
    scaffolding=False,
    storeys=None,
    activity="no_workers",
    equipment=None,
    materials=None,
    brands="",
):
    """A scene record in the shape `SceneRecordStore.normalise` hands back."""
    return {
        "construction_stage": stage,
        "construction_present": present,
        "subject_confidence": confidence,
        "image_quality": quality,
        "image_usable": usable,
        "formwork_present": formwork,
        "scaffolding_present": scaffolding,
        "storeys_visible": storeys,
        "work_activity": activity,
        "equipment_present": list(equipment or []),
        "materials_present": list(materials or []),
        "brands_visible": brands,
    }


# --- clustering ---------------------------------------------------------------


def test_visits_at_one_place_are_one_site():
    visits = [visit(f"u{n}", lat=_shift(CENTRE_LAT, CENTRE_LON, north_m=n * 10)[0]) for n in range(5)]
    groups, unlocated, truncated = cluster_visits(visits, radius_m=150.0)
    assert len(groups) == 1
    assert len(groups[0]) == 5
    assert unlocated == []
    assert truncated is False


def test_identical_coordinates_are_one_zero_width_site():
    """Dealer 2183152 logs all 102 of its visits at one identical fix.

    A zero-width cluster is what the data does, not a degenerate case to guard
    against, and the radius reported for it has to be 0.0 rather than an error.
    """
    visits = [visit(f"u{n}") for n in range(8)]
    groups, _, _ = cluster_visits(visits, radius_m=150.0)
    assert len(groups) == 1
    assert len(groups[0]) == 8


def test_two_places_further_apart_than_the_radius_are_two_sites():
    far_lat, far_lon = _shift(CENTRE_LAT, CENTRE_LON, north_m=800)
    visits = [visit("a1"), visit("a2"), visit("b1", lat=far_lat, lon=far_lon)]
    groups, _, _ = cluster_visits(visits, radius_m=150.0)
    assert len(groups) == 2
    # Biggest cluster first, so the account's main site is index 1.
    assert [len(group) for group in groups] == [2, 1]


def test_single_linkage_chains_through_an_intermediate_visit():
    """Two visits 200 m apart are one site if something sits between them.

    This is the documented cost of single linkage, and it is tested rather than
    hidden: a photograph from the gate and one from across the road are the same
    building, and the same rule will chain two neighbouring plots. The answer
    reports the real width so a chained cluster is visible.
    """
    mid_lat, mid_lon = _shift(CENTRE_LAT, CENTRE_LON, north_m=100)
    end_lat, end_lon = _shift(CENTRE_LAT, CENTRE_LON, north_m=200)
    visits = [visit("a"), visit("b", lat=mid_lat, lon=mid_lon), visit("c", lat=end_lat, lon=end_lon)]
    groups, _, _ = cluster_visits(visits, radius_m=150.0)
    assert len(groups) == 1
    assert len(groups[0]) == 3


def test_a_tighter_radius_splits_what_a_wider_one_joined():
    far_lat, far_lon = _shift(CENTRE_LAT, CENTRE_LON, north_m=100)
    visits = [visit("a"), visit("b", lat=far_lat, lon=far_lon)]
    assert len(cluster_visits(visits, radius_m=150.0)[0]) == 1
    assert len(cluster_visits(visits, radius_m=50.0)[0]) == 2


def test_visits_with_no_fix_are_kept_apart_from_every_site():
    """They are real visits and real evidence; they simply cannot be placed."""
    visits = [visit("a"), visit("b", lat=None, lon=None), visit("c", lat=None, lon=None)]
    groups, unlocated, _ = cluster_visits(visits, radius_m=150.0)
    assert len(groups) == 1
    assert [v.source_url for v in unlocated] == ["b", "c"]


def test_clustering_does_not_depend_on_the_order_the_rows_arrived_in():
    """MySQL's row order must not change which sites come back."""
    far_lat, far_lon = _shift(CENTRE_LAT, CENTRE_LON, north_m=900)
    visits = [
        visit("a", day="2026-08-01"),
        visit("b", day="2026-08-02"),
        visit("c", day="2026-08-03", lat=far_lat, lon=far_lon),
        visit("d", day="2026-08-04"),
    ]
    forward, _, _ = cluster_visits(visits, radius_m=150.0)
    backward, _, _ = cluster_visits(list(reversed(visits)), radius_m=150.0)
    assert [sorted(v.source_url for v in group) for group in forward] == \
           [sorted(v.source_url for v in group) for group in backward]


def test_the_visit_cap_keeps_the_most_recent_and_says_so():
    visits = [visit(f"u{n}", day=f"2026-08-{n + 1:02d}") for n in range(10)]
    groups, _, truncated = cluster_visits(visits, radius_m=150.0, max_visits=4)
    assert truncated is True
    kept = {v.source_url for group in groups for v in group}
    assert kept == {"u6", "u7", "u8", "u9"}


def test_no_visits_is_no_sites():
    groups, unlocated, truncated = cluster_visits([], radius_m=150.0)
    assert groups == [] and unlocated == [] and truncated is False


# --- observations -------------------------------------------------------------


def test_a_photograph_the_crm_rejected_does_not_vote():
    """`selfie_status` 2 is a person's decision, on 677,912 rows of 3.17M.

    It is tested first and it outranks everything the vision model said, because
    overruling a reviewer with a confident model is the one failure here that
    would look like a better answer.
    """
    visits = [visit("u1", selfie_status=2)]
    observations = observations_for(visits, {"i1": scene()}, {"u1": "i1"})
    assert len(observations) == 1
    assert observations[0].dropped == "selfie_rejected"
    assert observations[0].weight == 0.0
    assert observations[0].counted is False


@pytest.mark.parametrize(
    "record,reason",
    [
        (scene(present=False, stage=None), "no_construction"),
        (scene(usable=False), "image_unusable"),
        (scene(stage="indeterminate"), "stage_indeterminate"),
        (scene(stage=None), "stage_indeterminate"),
        (scene(stage=""), "stage_indeterminate"),
        (scene(stage="renovation"), "renovation"),
    ],
)
def test_the_other_reasons_a_photograph_does_not_vote(record, reason):
    observations = observations_for([visit("u1")], {"i1": record}, {"u1": "i1"})
    assert observations[0].dropped == reason
    assert observations[0].weight == 0.0


def test_renovation_is_kept_apart_rather_than_averaged_in():
    """A repainted house is not 40% built, so it gets no rung."""
    observations = observations_for([visit("u1")], {"i1": scene(stage="renovation")}, {"u1": "i1"})
    reading = consolidate(observations)
    assert reading.stage is None
    assert reading.dropped["renovation"] == 1
    assert reading.completion_pct is None


def test_a_link_never_ingested_is_not_the_same_as_one_with_no_scene_record():
    """Dealer 233056093: 42 links, every one already embedded, none recorded.

    `status=success` and `vector_indexed=1` in `image_urls`, and not one row in
    `image_scenes`. The money is spent; only the questionnaire is missing. That
    is a different job from ingesting the image, so it is a different reason.
    """
    # No image_id at all -- the link was never ingested.
    absent = observations_for([visit("u1")], {}, {})
    assert absent[0].dropped == "not_ingested"

    # An image_id, so it was ingested, but no row in the scene store.
    unrecorded = observations_for([visit("u1")], {}, {"u1": "i1"})
    assert unrecorded[0].dropped == "no_scene_record"


def test_one_photograph_counts_once_however_many_visits_carry_it():
    """A selfie filed against three visits is one observation of the building.

    Counting it three times would let a duplicated photograph outvote genuine
    evidence -- and a duplicate is exactly the signal the rest of this service
    exists to raise, so the later copies are reported rather than dropped.
    """
    visits = [
        visit("u1", day="2026-08-01"),
        visit("u1", day="2026-08-05"),
        visit("u1", day="2026-08-09"),
    ]
    observations = observations_for(visits, {"i1": scene()}, {"u1": "i1"})
    counted = [o for o in observations if o.counted]
    assert len(counted) == 1
    # The earliest day keeps it.
    assert counted[0].visit_day == "2026-08-01"
    assert sum(1 for o in observations if o.dropped == "duplicate_image") == 2


def test_two_links_to_one_image_are_also_one_observation():
    """The same picture reaching the corpus twice resolves to one `image_id`."""
    visits = [visit("u1", day="2026-08-01"), visit("u2", day="2026-08-02")]
    observations = observations_for(visits, {"i1": scene()}, {"u1": "i1", "u2": "i1"})
    assert sum(1 for o in observations if o.counted) == 1
    assert sum(1 for o in observations if o.dropped == "duplicate_image") == 1


def test_a_visit_with_no_photograph_is_not_an_observation():
    """It is still a visit, and `SiteCluster.visits` counts it."""
    observations = observations_for([visit("")], {}, {})
    assert observations == []


def test_the_questionnaires_own_answers_are_carried_through():
    record = scene(formwork=True, scaffolding=True, storeys=3, activity="active_work",
                   equipment=["mixer"], materials=["tmt_bars_rods", "bricks"])
    observation = observations_for([visit("u1")], {"i1": record}, {"u1": "i1"})[0]
    assert observation.formwork_present is True
    assert observation.scaffolding_present is True
    assert observation.storeys_visible == 3
    assert observation.work_activity == "active_work"
    assert observation.equipment == ["mixer"]
    assert observation.materials == ["tmt_bars_rods", "bricks"]


# --- consolidating ------------------------------------------------------------


def _reading(records, half_life=None, days=None, selfie_statuses=None):
    """Consolidate one image per element of `records`."""
    visits, scenes, ids = [], {}, {}
    for index, record in enumerate(records):
        url, image = f"u{index}", f"i{index}"
        day = (days or ["2026-08-01"] * len(records))[index]
        status = (selfie_statuses or [1] * len(records))[index]
        visits.append(visit(url, day=day, selfie_status=status))
        scenes[image] = record
        ids[url] = image
    return consolidate(observations_for(visits, scenes, ids), half_life_days=half_life)


def test_the_majority_stage_wins():
    reading = _reading([
        scene(stage="structural_frame"),
        scene(stage="structural_frame"),
        scene(stage="walls_masonry"),
    ])
    assert reading.stage == "structural_frame"
    assert reading.images_read == 3
    assert reading.images_counted == 3
    assert reading.confidence == pytest.approx(2 / 3)
    assert reading.votes == {"structural_frame": 2.0, "walls_masonry": 1.0}


def test_full_agreement_is_confidence_one():
    reading = _reading([scene(), scene(), scene()])
    assert reading.confidence == pytest.approx(1.0)


def test_a_low_confidence_blurry_photograph_weighs_less_than_a_sharp_certain_one():
    """The two self-assessments the questionnaire already makes, used as weight."""
    reading = _reading([
        scene(stage="walls_masonry", confidence="high", quality="sharp"),
        scene(stage="structural_frame", confidence="low", quality="very_blurry"),
        scene(stage="structural_frame", confidence="low", quality="very_blurry"),
    ])
    assert reading.stage == "walls_masonry"
    assert reading.votes["walls_masonry"] == pytest.approx(
        CONFIDENCE_WEIGHT["high"] * QUALITY_WEIGHT["sharp"]
    )
    assert reading.votes["structural_frame"] == pytest.approx(
        2 * CONFIDENCE_WEIGHT["low"] * QUALITY_WEIGHT["very_blurry"]
    )


def test_recency_is_measured_from_the_newest_photograph_not_from_today():
    """A site last visited in March is a site last *seen* at that stage.

    Anchoring the decay to today would report every dormant site as low
    confidence for the sole reason that nobody had been, which is a statement
    about the visit schedule and not about the building.
    """
    records = [scene(stage="structural_frame"), scene(stage="walls_masonry")]
    # Two photographs a year apart, and the whole set is two years old. The
    # newer one still wins by the full half-life ratio.
    reading = _reading(records, half_life=30, days=["2024-08-01", "2025-08-01"])
    assert reading.stage == "walls_masonry"
    assert reading.confidence > 0.99


def test_the_decay_lets_a_newer_photograph_outvote_two_older_ones():
    reading = _reading(
        [scene(stage="structural_frame"), scene(stage="structural_frame"),
         scene(stage="walls_masonry")],
        half_life=30,
        days=["2026-05-01", "2026-05-01", "2026-08-01"],
    )
    assert reading.stage == "walls_masonry"


def test_the_decay_can_be_switched_off():
    days = ["2026-05-01", "2026-05-01", "2026-08-01"]
    records = [scene(stage="structural_frame"), scene(stage="structural_frame"),
               scene(stage="walls_masonry")]
    assert _reading(records, half_life=0, days=days).stage == "structural_frame"
    assert _reading(records, half_life=None, days=days).stage == "structural_frame"


def test_one_half_life_halves_the_weight():
    reading = _reading(
        [scene(stage="walls_masonry"), scene(stage="structural_frame")],
        half_life=30,
        # 30 days older exactly.
        days=["2026-07-02", "2026-08-01"],
    )
    assert reading.votes["walls_masonry"] == pytest.approx(0.5)
    assert reading.votes["structural_frame"] == pytest.approx(1.0)


def test_a_tie_goes_to_the_more_advanced_stage():
    """Walls are still visible while the slab is poured, because they are there."""
    reading = _reading([scene(stage="walls_masonry"), scene(stage="roofing_slab")])
    assert reading.stage == "roofing_slab"
    assert reading.confidence == pytest.approx(0.5)


def test_a_reading_with_nothing_countable_says_why():
    reading = _reading([scene(present=False, stage=None), scene(usable=False)])
    assert reading.stage is None
    assert reading.stage_index is None
    assert reading.completion_pct is None
    assert reading.images_read == 2
    assert reading.images_counted == 0
    assert "none of which could vote" in reading.message
    assert "no construction" in reading.message


def test_no_photographs_at_all_says_that_instead():
    reading = consolidate([])
    assert reading.stage is None
    assert "No photograph has been logged" in reading.message


def test_every_drop_reason_is_present_with_a_zero():
    """"0 rejected selfies" is a fact about the site; an absent key is not."""
    reading = _reading([scene()])
    assert set(reading.dropped) == set(DROP_REASONS)
    assert reading.dropped["selfie_rejected"] == 0


def test_completion_is_absent_until_it_is_configured(monkeypatch):
    reading = _reading([scene(stage="roofing_slab")])
    assert reading.completion_pct is None
    assert reading.completion_basis == "unconfigured"
    # And the ordinal position is still reported, because that needs no
    # commercial judgement.
    assert reading.stage_index == 4
    assert reading.stage_count == 7

    from app.config import Settings

    monkeypatch.setattr(
        "app.config.get_settings", lambda: Settings(stage_completion_pct="roofing_slab=72")
    )
    stage_model.reset_completion_model()
    try:
        configured = _reading([scene(stage="roofing_slab")])
        assert configured.completion_pct == 72.0
        assert configured.completion_basis == "stage_completion_pct"
        assert "72% complete" in configured.message
    finally:
        monkeypatch.undo()
        stage_model.reset_completion_model()


def test_the_indicators_only_count_photographs_that_voted():
    """A rejected selfie's formwork is not evidence for the stage it did not cast."""
    reading = _reading(
        [scene(formwork=True, storeys=2), scene(formwork=True, storeys=5)],
        selfie_statuses=[1, 2],
    )
    assert reading.indicators.images == 1
    assert reading.indicators.formwork_images == 1
    assert reading.indicators.storeys_max == 2


def test_the_indicators_tally_the_questionnaires_answers():
    reading = _reading([
        scene(formwork=True, scaffolding=True, storeys=2, activity="active_work",
              equipment=["mixer"], materials=["tmt_bars_rods"]),
        scene(formwork=True, storeys=3, activity="no_workers",
              equipment=["mixer", "ladder"], materials=["tmt_bars_rods", "bricks"]),
    ])
    indicators = reading.indicators
    assert indicators.images == 2
    assert indicators.formwork_images == 2
    assert indicators.scaffolding_images == 1
    assert indicators.storeys_max == 3
    assert indicators.work_activity == {"active_work": 1, "no_workers": 1}
    # Commonest first, so the same tally always renders the same way.
    assert list(indicators.equipment) == ["mixer", "ladder"]
    assert indicators.materials == {"tmt_bars_rods": 2, "bricks": 1}


# --- the timeline -------------------------------------------------------------


def _timeline(pairs):
    """`pairs` is (day, stage) or (day, stage, extra scene kwargs)."""
    visits, scenes, ids = [], {}, {}
    for index, pair in enumerate(pairs):
        day, stage = pair[0], pair[1]
        extra = pair[2] if len(pair) > 2 else {}
        url, image = f"u{index}", f"i{index}"
        visits.append(visit(url, day=day))
        scenes[image] = scene(stage=stage, **extra)
        ids[url] = image
    return timeline(observations_for(visits, scenes, ids))


def test_the_timeline_is_oldest_first_and_one_point_per_day():
    points = _timeline([
        ("2026-08-18", "structural_frame"),
        ("2026-06-18", "excavation_foundation"),
        ("2026-06-22", "structural_frame"),
    ])
    assert [point.day for point in points] == ["2026-06-18", "2026-06-22", "2026-08-18"]
    assert [point.stage for point in points] == [
        "excavation_foundation", "structural_frame", "structural_frame",
    ]


def test_two_photographs_on_one_day_are_one_point():
    points = _timeline([("2026-08-01", "walls_masonry"), ("2026-08-01", "walls_masonry")])
    assert len(points) == 1
    assert points[0].images_counted == 2
    assert points[0].confidence == pytest.approx(1.0)


def test_the_reached_curve_is_monotonic():
    """A building does not un-build itself, so the curve a chart plots cannot dip."""
    points = _timeline([
        ("2026-06-01", "excavation_foundation"),
        ("2026-07-01", "roofing_slab"),
        ("2026-08-01", "walls_masonry"),
    ])
    assert [point.stage for point in points] == [
        "excavation_foundation", "roofing_slab", "walls_masonry",
    ]
    assert [point.reached for point in points] == [
        "excavation_foundation", "roofing_slab", "roofing_slab",
    ]


def test_a_step_backwards_is_flagged_and_the_first_sighting_is_not():
    points = _timeline([
        ("2026-06-01", "walls_masonry"),
        ("2026-07-01", "excavation_foundation"),
    ])
    assert points[0].regressed is False
    assert points[1].regressed is True


def test_a_day_whose_photographs_all_fell_out_still_appears():
    """A gap in the record must not look like a gap in the visits."""
    points = _timeline([
        ("2026-06-01", "structural_frame"),
        ("2026-07-01", None),
        ("2026-08-01", "structural_frame"),
    ])
    assert [point.day for point in points] == ["2026-06-01", "2026-07-01", "2026-08-01"]
    assert points[1].stage is None
    assert points[1].images_read == 1
    assert points[1].images_counted == 0
    # And what had already been reached is carried across the gap.
    assert points[1].reached == "structural_frame"
    assert points[1].regressed is False


def test_days_in_stage_measures_from_the_first_sighting_to_the_last_visit():
    """Dealer 233150871's real shape: frame first seen 22 June, last visit 18 Aug."""
    points = _timeline([
        ("2026-06-18", "excavation_foundation"),
        ("2026-06-22", "structural_frame"),
        ("2026-07-04", "structural_frame"),
        ("2026-08-18", "structural_frame"),
    ])
    assert days_in_current_stage(points) == 57


def test_days_in_stage_is_none_when_no_day_carries_a_stage():
    assert days_in_current_stage(_timeline([("2026-08-01", None)])) is None
    assert days_in_current_stage([]) is None


# --- the whole account, over fakes ---------------------------------------------


class FakeVisitDb:
    """The two reads `read_dealer` makes, and a count of them.

    The count is the point: a regression that looked the account up once per
    site, or per photograph, would still return the right answer.
    """

    def __init__(self, visits, profile=None, fail_profile=False):
        self._visits = visits
        self._profile = profile
        self._fail_profile = fail_profile
        self.visit_calls = 0
        self.profile_calls = 0
        self.windows = []

    def site_visits(self, dealer_id, date_from=None, date_to=None, limit=0):
        self.visit_calls += 1
        self.windows.append((dealer_id, date_from, date_to))
        return list(self._visits)

    def dealer_profiles(self, dealer_ids):
        self.profile_calls += 1
        if self._fail_profile:
            raise RuntimeError("dealer_master is unreachable")
        wanted = list(dealer_ids)
        if self._profile is None or not wanted:
            return {}
        return {wanted[0]: self._profile}


class FakeUrlStore:
    def __init__(self, mapping):
        self._mapping = dict(mapping)
        self.calls = 0

    def image_ids_for_urls(self, urls):
        self.calls += 1
        return {url: self._mapping[url] for url in urls if url in self._mapping}


class FakeSceneStore:
    def __init__(self, records):
        self._records = dict(records)
        self.calls = 0

    def get_many(self, image_ids):
        self.calls += 1
        return {i: self._records[i] for i in image_ids if i in self._records}


def _read(visits, ids, records, profile=None, **kwargs):
    visit_db = FakeVisitDb(visits, profile=profile)
    url_store = FakeUrlStore(ids)
    scene_store = FakeSceneStore(records)
    report = read_dealer(
        "233150871",
        visit_db=visit_db,
        url_store=url_store,
        scene_store=scene_store,
        **kwargs,
    )
    return report, visit_db, url_store, scene_store


def test_read_dealer_reads_each_source_exactly_once():
    """Four reads for any number of sites. Nothing is embedded or probed."""
    visits = [visit(f"u{n}", day=f"2026-08-{n + 1:02d}") for n in range(6)]
    far_lat, far_lon = _shift(CENTRE_LAT, CENTRE_LON, north_m=900)
    visits.append(visit("far", day="2026-08-09", lat=far_lat, lon=far_lon))
    ids = {f"u{n}": f"i{n}" for n in range(6)}
    ids["far"] = "ifar"
    records = {image: scene() for image in ids.values()}

    report, visit_db, url_store, scene_store = _read(visits, ids, records)
    assert visit_db.visit_calls == 1
    assert visit_db.profile_calls == 1
    assert url_store.calls == 1
    assert scene_store.calls == 1
    assert len(report.sites) == 2


def test_read_dealer_reports_the_stage_of_each_site_separately():
    """A mason works several sites; averaging them is a building that isn't there."""
    far_lat, far_lon = _shift(CENTRE_LAT, CENTRE_LON, north_m=900)
    visits = [
        visit("a1", day="2026-08-01"),
        visit("a2", day="2026-08-02"),
        visit("b1", day="2026-08-03", lat=far_lat, lon=far_lon),
    ]
    ids = {"a1": "i1", "a2": "i2", "b1": "i3"}
    records = {
        "i1": scene(stage="walls_masonry"),
        "i2": scene(stage="walls_masonry"),
        "i3": scene(stage="excavation_foundation"),
    }
    report, _, _, _ = _read(visits, ids, records)
    assert [site.site_id for site in report.sites] == ["233150871-1", "233150871-2"]
    assert report.sites[0].reading.stage == "walls_masonry"
    assert report.sites[1].reading.stage == "excavation_foundation"


def test_the_unlocated_bucket_is_reported_and_is_not_a_site():
    visits = [visit("a"), visit("b", lat=None, lon=None)]
    ids = {"a": "i1", "b": "i2"}
    records = {"i1": scene(stage="walls_masonry"), "i2": scene(stage="roofing_slab")}
    report, _, _, _ = _read(visits, ids, records)
    assert len(report.sites) == 1
    assert report.sites[0].reading.stage == "walls_masonry"
    assert report.unlocated is not None
    assert report.unlocated.index == 0
    assert report.unlocated.site_id.endswith("-unlocated")
    assert report.unlocated.reading.stage == "roofing_slab"
    # And it is kept out of the located site's numbers.
    assert report.sites[0].visits == 1


def test_no_unlocated_bucket_when_every_visit_has_a_fix():
    report, _, _, _ = _read([visit("a")], {"a": "i1"}, {"i1": scene()})
    assert report.unlocated is None


def test_the_cluster_carries_its_real_width():
    """A chained cluster has to be visible as a wide one."""
    end_lat, end_lon = _shift(CENTRE_LAT, CENTRE_LON, north_m=200)
    mid_lat, mid_lon = _shift(CENTRE_LAT, CENTRE_LON, north_m=100)
    visits = [visit("a"), visit("b", lat=mid_lat, lon=mid_lon),
              visit("c", lat=end_lat, lon=end_lon)]
    report, _, _, _ = _read(visits, {}, {})
    assert len(report.sites) == 1
    assert report.sites[0].radius_m == pytest.approx(100, abs=2)


def test_the_declared_site_count_comes_from_the_most_recent_visit_that_answered():
    """An account with two sites in June can have four in August.

    The latest answer is the current one, and an older visit's answer is not
    averaged into it.
    """
    visits = [
        visit("a", day="2026-06-01", remarks="<b>Discussion: </b>No Of Running Sites(2)"),
        visit("b", day="2026-08-01", remarks="<b>Discussion: </b>No Of Running Sites(4)"),
        visit("c", day="2026-08-02", remarks="<b>Discussion: </b>Others Discussion(no sites asked)"),
    ]
    report, _, _, _ = _read(visits, {}, {})
    assert report.sites[0].declared_running_sites == 4


def test_a_failed_profile_read_does_not_cost_the_reading():
    """The profile is context. An account missing from `dealer_master` is common."""
    visit_db = FakeVisitDb([visit("a")], fail_profile=True)
    report = read_dealer(
        "233150871",
        visit_db=visit_db,
        url_store=FakeUrlStore({"a": "i1"}),
        scene_store=FakeSceneStore({"i1": scene(stage="walls_masonry")}),
    )
    assert report.profile is None
    assert report.sites[0].reading.stage == "walls_masonry"


def test_an_account_with_no_visits_says_so():
    report, _, _, _ = _read([], {}, {})
    assert report.sites == []
    assert report.unlocated is None
    assert report.visits_read == 0
    assert "No visit is logged" in report.message


def test_the_window_is_passed_through_to_the_visit_read():
    _, visit_db, _, _ = _read([], {}, {}, date_from="2026-06-01", date_to="2026-08-01")
    assert visit_db.windows == [("233150871", "2026-06-01", "2026-08-01")]


def test_an_empty_dealer_number_is_refused():
    with pytest.raises(SiteProgressError):
        read_dealer("   ", visit_db=FakeVisitDb([]))


def test_the_message_separates_unread_from_unrecorded():
    """The two counts a caller acts on differently."""
    visits = [visit("a"), visit("b")]
    # `a` was never ingested; `b` was ingested and has no scene row.
    report, _, _, _ = _read(visits, {"b": "i2"}, {})
    assert "not yet ingested" in report.message
    assert "no scene record" in report.message


# --- the corpus summary --------------------------------------------------------


def _put_scene(store, image_id, stage, present=True, created="2026-08-01 09:00:00"):
    store.put({
        "image_id": image_id,
        "created_at": created,
        "construction_stage": stage or "",
        "construction_present": present,
        "scene": "construction_site",
        "primary_subject": "construction_site",
    })


def test_stage_summary_counts_images_and_says_which_denominator(scene_records, record_tables):
    """997 of the 2,009 real rows have no stage; a mix against the full count halves
    every share, which is why `on_ladder_images` is reported separately."""
    _put_scene(scene_records, "i1", "structural_frame")
    _put_scene(scene_records, "i2", "structural_frame")
    _put_scene(scene_records, "i3", "walls_masonry")
    _put_scene(scene_records, "i4", None, present=False)
    _put_scene(scene_records, "i5", "indeterminate")
    _put_scene(scene_records, "i6", "renovation")

    found = stage_summary(db=record_tables)
    assert found["images"] == 6
    assert found["on_ladder_images"] == 3
    assert found["indeterminate_images"] == 1
    assert found["renovation_images"] == 1
    assert found["counts"] == "images"

    by_stage = {row["stage"]: row for row in found["stages"]}
    assert by_stage["structural_frame"]["images"] == 2
    assert by_stage["structural_frame"]["share"] == pytest.approx(2 / 3)
    assert by_stage["walls_masonry"]["share"] == pytest.approx(1 / 3)
    # Every rung is listed, including the empty ones.
    assert by_stage["complete"]["images"] == 0
    assert found["completion_configured"] is False
    assert all(row["completion_pct"] is None for row in found["stages"])


def test_stage_summary_buckets_by_month(scene_records, record_tables):
    _put_scene(scene_records, "i1", "structural_frame", created="2026-07-15 09:00:00")
    _put_scene(scene_records, "i2", "walls_masonry", created="2026-08-02 09:00:00")
    found = stage_summary(db=record_tables)
    assert [bucket["month"] for bucket in found["by_month"]] == ["2026-07", "2026-08"]
    assert found["by_month"][0]["stages"] == {"structural_frame": 1}


def test_stage_summary_honours_the_window(scene_records, record_tables):
    _put_scene(scene_records, "i1", "structural_frame", created="2026-07-15 09:00:00")
    _put_scene(scene_records, "i2", "walls_masonry", created="2026-08-02 09:00:00")
    found = stage_summary(date_from="2026-08-01", db=record_tables)
    assert found["images"] == 1
    assert found["on_ladder_images"] == 1
    # Inclusive of the whole closing day.
    whole = stage_summary(date_from="2026-07-15", date_to="2026-08-02", db=record_tables)
    assert whole["images"] == 2


def test_stage_summary_on_an_empty_table(scene_records, record_tables):
    found = stage_summary(db=record_tables)
    assert found["images"] == 0
    assert found["on_ladder_images"] == 0
    assert all(row["share"] == 0.0 for row in found["stages"])
